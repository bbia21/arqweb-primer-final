"""Pruebas de punta a punta de la variante B (T1–T4 y R5).

Corren contra compose.e2e.yml: los eventos se publican en el broker como lo haría el event-bridge,
las suscripciones se crean por el gateway (HTTPS) y el receptor falso registra lo que recibe.
Los valores (respuestas del receptor, demoras) se pueden cambiar por variables de entorno.
"""
import hashlib
import hmac
import json
import os
import subprocess
import time
import uuid

import httpx
import pika
import pytest

GATEWAY = os.getenv("GATEWAY_URL", "https://localhost:8443")
RECEIVER = os.getenv("RECEIVER_URL", "http://localhost:9000")
RECEIVER_INTERNAL = os.getenv("RECEIVER_INTERNAL_URL", "http://receptor:8080")
NOTIFY = os.getenv("NOTIFY_URL", "http://localhost:8006")
AMQP = os.getenv("AMQP_URL", "amqp://examen:examen@localhost:5672/%2F")
RABBIT_API = os.getenv("RABBIT_API", "http://localhost:15672")
COMPOSE = os.getenv("COMPOSE", "docker compose -f examen/compose.e2e.yml -p examen").split()
BACKOFF = [float(x) for x in os.getenv("BACKOFF_SECONDS", "1,2,4,8,16").split(",")]
T2_RESPONSES = [int(x) for x in os.getenv("T2_RESPONSES", "500,500,200").split(",")]
T3_STATUS = int(os.getenv("T3_STATUS", "400"))
SLOW_SECONDS = float(os.getenv("SLOW_SECONDS", "10"))
# Entregas acumuladas en el suscriptor lento: más que el tope global de intentos simultáneos (50)
SLOW_BACKLOG = int(os.getenv("SLOW_BACKLOG", "60"))

gw = httpx.Client(base_url=GATEWAY, verify=False, timeout=10)
rx = httpx.Client(base_url=RECEIVER, timeout=10)


def wait_until(pred, timeout, interval=0.2, msg="condición"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = pred()
        except (httpx.HTTPError, OSError, KeyError, ValueError) as exc:   # reiniciándose, 429 o 503
            last = exc
        if last and not isinstance(last, Exception):
            return last
        time.sleep(interval)
    raise AssertionError(f"no se cumplió '{msg}' en {timeout} s (último valor: {last!r})")


def publish(event_type, payload=None, event_id=None):
    envelope = {
        "event_id": event_id or str(uuid.uuid4()), "type": event_type, "version": "1",
        "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "request_id": str(uuid.uuid4()),
        "payload": payload or {"id": 1, "name": "outfit de prueba"},
    }
    conn = pika.BlockingConnection(pika.URLParameters(AMQP))
    ch = conn.channel()
    ch.basic_publish("closet.events", event_type, json.dumps(envelope).encode(),
                     pika.BasicProperties(content_type="application/json", delivery_mode=2, type=event_type,
                                          message_id=envelope["event_id"],
                                          headers={"x-request-id": envelope["request_id"]}))
    conn.close()
    return envelope


def subscribe(name, events, plan=None):
    rx.post(f"/_control/{name}", json=plan or {})
    r = gw.post("/v2/subscriptions", json={"target_url": f"{RECEIVER_INTERNAL}/hooks/{name}", "events": events})
    assert r.status_code == 201, r.text
    sub = r.json()
    if plan is not None and "secret" not in plan:
        rx.post(f"/_control/{name}", json={**plan, "secret": sub["secret"]})
    return sub


def received(name):
    return rx.get(f"/_requests/{name}").json()["requests"]


def deliveries(sid):
    return gw.get(f"/v2/subscriptions/{sid}/deliveries").json()["deliveries"]


def delivery_status(sid, event_id, wanted):
    for d in deliveries(sid):
        if d["event_id"] == event_id and d["status"] in wanted:
            return d
    return None


def expected_signature(secret, ts, body: bytes):
    return "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()


def unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="session", autouse=True)
def ready():
    wait_until(lambda: httpx.get(f"{NOTIFY}/readyz", timeout=3).status_code == 200, 60, msg="notify-svc listo")


# ---------------------------------------------------------------- T1 (R1 y R2)
def test_t1_api_de_suscripciones_por_el_gateway():
    """R1: alta 201 con id y secreto (una sola vez), listado sin secreto, baja."""
    r = gw.post("/v2/subscriptions", json={"target_url": f"{RECEIVER_INTERNAL}/hooks/x", "events": ["closet.outfit.updated"]})
    assert r.status_code == 201
    assert r.headers.get("x-request-id"), "la respuesta pasó por el gateway"
    assert r.headers.get("strict-transport-security"), "con la misma configuración de seguridad que la VM"
    sub = r.json()
    assert sub["id"] and len(sub["secret"]) == 64

    listado = gw.get("/v2/subscriptions").json()
    assert any(s["id"] == sub["id"] for s in listado["subscriptions"])
    assert all("secret" not in s for s in listado["subscriptions"]), "el listado no muestra secretos"
    assert "secret" not in gw.get(f"/v2/subscriptions/{sub['id']}").json()

    assert gw.delete(f"/v2/subscriptions/{sub['id']}").status_code == 204
    assert all(s["id"] != sub["id"] for s in gw.get("/v2/subscriptions").json()["subscriptions"])
    assert gw.delete(f"/v2/subscriptions/{sub['id']}").status_code == 404
    assert gw.post("/v2/subscriptions", json={"target_url": "x", "events": []}).status_code == 422


def test_t1_firma_hmac_valida_y_firma_alterada_se_detecta():
    """R2: POST JSON con X-Event-Id, X-Timestamp y X-Signature = HMAC-SHA256(secret, ts + '.' + cuerpo)."""
    name = unique("t1")
    sub = subscribe(name, ["closet.outfit.updated"], plan={})
    ev = publish("closet.outfit.updated", {"id": 7, "name": "editado"})
    reqs = wait_until(lambda: [q for q in received(name) if q["event_id"] == ev["event_id"]], 10, msg="entrega recibida")
    q = reqs[0]
    body = q["body"].encode()
    assert json.loads(body)["event_id"] == ev["event_id"]
    assert q["signature"] == expected_signature(sub["secret"], q["timestamp"], body)
    assert q["signature_valid"] is True, "el receptor recalculó el HMAC y coincide"
    assert q["status_returned"] == 200
    # Se reenvía al receptor la misma entrega alterada: cuerpo cambiado, timestamp cambiado y firma
    # hecha con otro secreto. El receptor recalcula el HMAC, la marca inválida y responde 401.
    ts = q["timestamp"]
    alteradas = [
        (body + b" ", ts, q["signature"]),
        (body, str(int(ts) + 1), q["signature"]),
        (body, ts, expected_signature("otro-secreto", ts, body)),
    ]
    for cuerpo, marca, firma in alteradas:
        r = rx.post(f"/hooks/{name}", content=cuerpo, headers={
            "Content-Type": "application/json", "X-Event-Id": ev["event_id"], "X-Timestamp": marca,
            "X-Signature": firma})
        assert r.status_code == 401, "el receptor rechaza la firma alterada"
        ultima = received(name)[-1]
        assert ultima["signature_valid"] is False and ultima["status_returned"] == 401
    reqs = received(name)
    # Dada de baja, ya no recibe nada
    gw.delete(f"/v2/subscriptions/{sub['id']}")
    publish("closet.outfit.updated")
    time.sleep(2)
    assert len(received(name)) == len(reqs)


# ---------------------------------------------------------------- T2 (R3)
def test_t2_500_500_200_son_tres_intentos_y_queda_delivered():
    name, etype = unique("t2"), unique("closet.t2")
    sub = subscribe(name, [etype], plan={"responses": T2_RESPONSES})
    ev = publish(etype)
    esperados = T2_RESPONSES.index(200) + 1
    timeout = sum(BACKOFF[: esperados - 1]) + 15
    d = wait_until(lambda: delivery_status(sub["id"], ev["event_id"], {"delivered", "failed"}), timeout, msg="entrega terminada")
    assert d["status"] == "delivered"
    assert d["attempts"] == esperados and d["last_status_code"] == 200
    assert len(received(name)) == esperados
    # Los intentos respetan el backoff exponencial (con margen de 0,5 s)
    tiempos = [q["received_at"] for q in received(name)]
    for i in range(1, len(tiempos)):
        assert tiempos[i] - tiempos[i - 1] >= BACKOFF[i - 1] - 0.5


# ---------------------------------------------------------------- T3 (R3)
def dlq_messages():
    r = httpx.get(f"{RABBIT_API}/api/queues/%2F/notify.dlq", auth=("examen", "examen"), timeout=5)
    return r.json().get("messages", 0) if r.status_code == 200 else 0


def test_t3_un_4xx_no_se_reintenta_y_va_a_la_dlq():
    name, etype = unique("t3"), unique("closet.t3")
    antes = dlq_messages()
    sub = subscribe(name, [etype], plan={"responses": [T3_STATUS]})
    ev = publish(etype)
    d = wait_until(lambda: delivery_status(sub["id"], ev["event_id"], {"delivered", "failed"}), 10, msg="entrega terminada")
    assert d["status"] == "failed" and d["attempts"] == 1 and d["last_status_code"] == T3_STATUS
    time.sleep(BACKOFF[0] + 1.5)
    assert len(received(name)) == 1, "no hubo reintentos"
    wait_until(lambda: dlq_messages() > antes, 15, interval=1, msg="mensaje en notify.dlq")


def test_t3_un_suscriptor_lento_no_demora_a_los_demas():
    """El lento tarda SLOW_SECONDS y acumula SLOW_BACKLOG entregas (más que el tope global de 50
    intentos simultáneos); aun así el suscriptor rápido recibe cada evento en 1 s o menos."""
    lento, rapido = unique("lento"), unique("rapido")
    solo_lento, ambos = unique("closet.t3lento"), unique("closet.t3b")
    sub_lento = subscribe(lento, [solo_lento, ambos], plan={"delay_seconds": SLOW_SECONDS})
    subscribe(rapido, [ambos], plan={})
    try:
        for _ in range(SLOW_BACKLOG):
            publish(solo_lento)
        wait_until(lambda: received(lento), 10, msg="el lento empezó a recibir")
        for i in range(3):
            t0 = time.time()
            ev = publish(ambos)
            q = wait_until(lambda: [x for x in received(rapido) if x["event_id"] == ev["event_id"]],
                           SLOW_SECONDS, interval=0.05, msg="entrega al suscriptor rápido")[0]
            demora = q["received_at"] - t0
            assert demora <= 1.0, f"evento {i + 1}: el rápido recibió a los {demora:.2f} s"
    finally:
        gw.delete(f"/v2/subscriptions/{sub_lento['id']}")   # corta los reintentos del lento


# ---------------------------------------------------------------- T4 (R4)
def compose(*args):
    subprocess.run([*COMPOSE, *args], check=True, capture_output=True)


def test_t4_reinicio_con_reintento_pendiente_completa_sin_duplicar():
    name, etype = unique("t4"), unique("closet.t4")
    sub = subscribe(name, [etype], plan={"responses": [500, 500, 500, 200]})
    ev = publish(etype)
    wait_until(lambda: received(name), 10, msg="primer intento")
    assert delivery_status(sub["id"], ev["event_id"], {"pending"}), "queda esperando el reintento"

    compose("kill", "notify-svc")          # caída abrupta con el reintento pendiente
    compose("start", "notify-svc")
    wait_until(lambda: httpx.get(f"{NOTIFY}/readyz", timeout=3).status_code == 200, 60, msg="notify-svc de vuelta")

    d = wait_until(lambda: delivery_status(sub["id"], ev["event_id"], {"delivered", "failed"}), 60, msg="entrega terminada")
    assert d["status"] == "delivered"
    # Retomó desde donde estaba: el receptor recibió exactamente los 4 intentos del guion
    # (500, 500, 500, 200) y ninguno más. Si el kill cortó un intento a mitad de camino, ese intento
    # no llegó a registrarse, por eso attempts puede ser 3 o 4; nunca vuelve a cero.
    assert len(received(name)) == 4
    assert d["attempts"] == d["total_attempts"] and d["attempts"] in (3, 4), d
    exitos = [q for q in received(name) if 200 <= q["status_returned"] < 300]
    assert len(exitos) == 1

    # El mismo event_id otra vez (reentrega del broker): no se entrega con éxito de nuevo
    publish(etype, ev["payload"], event_id=ev["event_id"])
    time.sleep(3)
    exitos = [q for q in received(name) if 200 <= q["status_returned"] < 300]
    assert len(exitos) == 1
    assert len([x for x in deliveries(sub["id"]) if x["event_id"] == ev["event_id"]]) == 1


# ---------------------------------------------------------------- R5
def test_r5_metricas_y_logs_con_event_id_y_subscription_id():
    metrics = httpx.get(f"{NOTIFY}/metrics", timeout=5).text
    assert 'notify_deliveries_total{result="delivered"}' in metrics
    assert "notify_delivery_latency_seconds_bucket" in metrics
    logs = subprocess.run([*COMPOSE, "logs", "--no-color", "--no-log-prefix", "notify-svc"],
                          capture_output=True, text=True).stdout
    intentos = []
    for line in logs.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if "attempt" in entry:
            intentos.append(entry)
    assert intentos, "hay líneas de log por intento"
    assert all(e.get("event_id") and e.get("subscription_id") for e in intentos)
