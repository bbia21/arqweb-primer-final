"""Receptor de webhooks para el CI y para la evidencia en la VM.

- POST /hooks/{nombre}          recibe una entrega: la guarda, verifica la firma si conoce el secreto
                                y responde lo que diga su "guion" (por defecto 200). Si conoce el
                                secreto y la firma no coincide, la rechaza con 401.
- POST /_control/{nombre}       configura el guion: {"responses":[500,500,200], "delay_seconds":0, "secret":"..."}
- GET  /_requests/{nombre}      entregas recibidas por ese nombre
- DELETE /_requests/{nombre}    borra lo recibido por ese nombre
- POST /_reset                  borra todo

Cada entrega se escribe en stdout como una línea JSON (sirve de evidencia: firma OK / inválida).
"""
import asyncio
import hashlib
import hmac
import json
import os
import time

from fastapi import FastAPI, Request, Response

app = FastAPI(title="receptor-webhooks")
PLANS: dict[str, dict] = {}
RECEIVED: dict[str, list] = {}
DEFAULT_SECRET = os.getenv("RECEIVER_SECRET", "")
# En la VM el estado se guarda en un volumen: así sobrevive cuando se detiene el receptor (E1)
STATE_FILE = os.getenv("RECEIVER_STATE", "")


def save() -> None:
    if STATE_FILE:
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump({"plans": PLANS, "received": RECEIVED}, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)


if STATE_FILE and os.path.exists(STATE_FILE):
    with open(STATE_FILE) as f:
        _estado = json.load(f)
    PLANS.update(_estado.get("plans", {}))
    RECEIVED.update(_estado.get("received", {}))


def expected_signature(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.post("/_control/{name}")
async def control(name: str, plan: dict):
    PLANS[name] = {"responses": list(plan.get("responses", [])), "delay_seconds": float(plan.get("delay_seconds", 0)),
                   "secret": plan.get("secret", "")}
    save()
    return {"name": name, **PLANS[name]}


@app.get("/_requests/{name}")
async def requests_of(name: str):
    return {"name": name, "count": len(RECEIVED.get(name, [])), "requests": RECEIVED.get(name, [])}


@app.delete("/_requests/{name}")
async def clear_requests(name: str):
    RECEIVED.pop(name, None)
    save()
    return {"name": name, "count": 0}


@app.post("/_reset")
async def reset():
    PLANS.clear()
    RECEIVED.clear()
    save()
    return {"ok": True}


@app.post("/hooks/{name}")
async def hook(name: str, request: Request):
    received_at = time.time()
    body = await request.body()
    plan = PLANS.setdefault(name, {"responses": [], "delay_seconds": 0.0, "secret": ""})
    secret = plan.get("secret") or DEFAULT_SECRET
    ts = request.headers.get("x-timestamp", "")
    sig = request.headers.get("x-signature", "")
    valid = hmac.compare_digest(expected_signature(secret, ts, body), sig) if secret else None
    if valid is False:
        status = 401                     # firma alterada: se rechaza sin consumir el guion
    else:
        status = plan["responses"].pop(0) if plan["responses"] else 200
    entry = {
        "name": name, "received_at": received_at, "status_returned": status,
        "event_id": request.headers.get("x-event-id"), "event_type": request.headers.get("x-event-type"),
        "subscription_id": request.headers.get("x-subscription-id"),
        "attempt": request.headers.get("x-delivery-attempt"), "timestamp": ts, "signature": sig,
        "signature_valid": valid, "body": body.decode(errors="replace"),
    }
    RECEIVED.setdefault(name, []).append(entry)
    save()
    print(json.dumps({k: v for k, v in entry.items() if k != "body"}), flush=True)
    if plan["delay_seconds"] and status != 401:
        await asyncio.sleep(plan["delay_seconds"])
    return Response(status_code=status, content=json.dumps({"received": True}), media_type="application/json")
