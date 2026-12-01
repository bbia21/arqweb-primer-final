"""notify-svc: webhooks salientes firmados (Primer Final, variante B).

API (a través del gateway):
  POST   /v2/subscriptions                    alta; el secreto se muestra solo en esta respuesta
  GET    /v2/subscriptions                    lista sin secretos
  GET    /v2/subscriptions/{id}               una suscripción, sin secreto
  DELETE /v2/subscriptions/{id}               baja
  GET    /v2/subscriptions/{id}/deliveries    entregas con estado, intentos y último código HTTP
  POST   /v2/subscriptions/{id}/redrive       vuelve a encolar las entregas fallidas por errores transitorios
"""
import asyncio
from contextlib import asynccontextmanager

import httpx
import redis.asyncio as redis
from fastapi import Body, FastAPI, Query, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .config import settings
from .consumer import Consumer
from .dispatcher import Dispatcher
from .logic import InvalidSubscription, validate_subscription
from .observability import RequestContextMiddleware, setup_logging
from .store import Store
from .tracing import setup_tracing

log = setup_logging(settings.service_name)
setup_tracing(settings.service_name)


def _error(code: int, error: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error": error, "detail": detail})


def create_app(store: Store | None = None, start_background: bool = True) -> FastAPI:
    state: dict = {"store": store}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = []
        if state["store"] is None:
            state["store"] = Store(redis.from_url(settings.redis_url, decode_responses=True))
        if start_background:
            state["consumer"] = Consumer(settings, state["store"])
            state["http"] = httpx.AsyncClient(follow_redirects=False)
            dispatcher = Dispatcher(state["store"], state["http"], settings, state["consumer"].publish_dlq)
            tasks = [asyncio.create_task(state["consumer"].start()), asyncio.create_task(dispatcher.run())]
        log.info("notify-svc iniciado")
        yield
        for t in tasks:
            t.cancel()
        if "consumer" in state:
            await state["consumer"].close()
        if "http" in state:
            await state["http"].aclose()

    app = FastAPI(title="notify-svc", version="1.0.0", lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz():
        redis_ok = await state["store"].ping() if state["store"] else False
        broker_ok = bool(state.get("consumer") and state["consumer"].connected) or not start_background
        ready = redis_ok and broker_ok
        return JSONResponse(status_code=200 if ready else 503,
                            content={"status": "ready" if ready else "not_ready", "store": redis_ok, "broker": broker_ok})

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v2/subscriptions", status_code=201)
    async def create_subscription(payload: dict = Body(...)):
        try:
            target, events = validate_subscription(payload)
        except InvalidSubscription as exc:
            return _error(422, "invalid_subscription", str(exc))
        sub = await state["store"].create_subscription(target, events)
        log.info("suscripción creada", extra={"extra_fields": {"subscription_id": sub["id"], "events": events}})
        return JSONResponse(status_code=201, content=sub, headers={"Location": f"/v2/subscriptions/{sub['id']}"})

    @app.get("/v2/subscriptions")
    async def list_subscriptions():
        subs = await state["store"].list_subscriptions(with_secret=False)
        return {"count": len(subs), "subscriptions": subs}

    @app.get("/v2/subscriptions/{sid}")
    async def get_subscription(sid: str):
        sub = await state["store"].get_subscription(sid)
        return sub if sub else _error(404, "not_found", "no existe esa suscripción")

    @app.delete("/v2/subscriptions/{sid}", status_code=204)
    async def delete_subscription(sid: str):
        if not await state["store"].delete_subscription(sid):
            return _error(404, "not_found", "no existe esa suscripción")
        log.info("suscripción dada de baja", extra={"extra_fields": {"subscription_id": sid}})
        return Response(status_code=204)

    @app.get("/v2/subscriptions/{sid}/deliveries")
    async def list_deliveries(sid: str, limit: int = Query(default=100, ge=1, le=500)):
        deliveries = await state["store"].list_deliveries(sid, limit)
        if not deliveries and not await state["store"].get_subscription(sid):
            return _error(404, "not_found", "no existe esa suscripción")
        return {"subscription_id": sid, "count": len(deliveries), "deliveries": deliveries}

    @app.post("/v2/subscriptions/{sid}/redrive")
    async def redrive(sid: str):
        if not await state["store"].get_subscription(sid):
            return _error(404, "not_found", "no existe esa suscripción")
        ids = await state["store"].redrive(sid)
        log.info("entregas fallidas reenviadas", extra={"extra_fields": {"subscription_id": sid, "count": len(ids)}})
        return JSONResponse(status_code=202, content={"subscription_id": sid, "redriven": len(ids), "delivery_ids": ids})

    return app


app = create_app()
