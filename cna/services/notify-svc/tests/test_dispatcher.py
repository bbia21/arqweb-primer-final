"""Pruebas del despachador con un receptor simulado (httpx.MockTransport): sin red."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx

from app.dispatcher import Dispatcher
from app.logic import verify


def settings(**kw):
    base = dict(attempt_timeout_seconds=1.0, backoff=[0, 0, 0, 0, 0], max_attempts=5,
                lease_seconds=5, scheduler_interval_seconds=0.01, max_concurrency=10)
    base.update(kw)
    return SimpleNamespace(**base)


async def preparar(store, respuestas, url="http://receptor/hooks/a"):
    sub = await store.create_subscription(url, ["closet.outfit.updated"])
    evento = {"event_id": "ev-1", "type": "closet.outfit.updated"}
    did, _ = await store.create_delivery(sub, evento, json.dumps(evento))
    recibidas = []

    def handler(request: httpx.Request):
        recibidas.append(request)
        code = respuestas.pop(0) if respuestas else 200
        return httpx.Response(code)

    return sub, did, recibidas, httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def procesar(disp, store, did, max_rondas=20):
    for _ in range(max_rondas):
        for d in await store.claim_due(time.time() + 100, 5):
            await disp.attempt(d)
        if (await store.get_delivery(did))["status"] != "pending":
            return


def test_500_500_200_son_tres_intentos_y_queda_delivered(store):
    async def run():
        sub, did, recibidas, http = await preparar(store, [500, 500, 200])
        dlq = []
        disp = Dispatcher(store, http, settings(), lambda p: dlq.append(p) or asyncio.sleep(0))
        await procesar(disp, store, did)
        d = store.delivery_out(await store.get_delivery(did))
        assert d["status"] == "delivered" and d["attempts"] == 3 and d["last_status_code"] == 200
        assert len(recibidas) == 3 and not dlq
        # Cada intento va firmado y la firma verifica con el secreto de la suscripción
        req = recibidas[-1]
        assert verify(sub["secret"], req.headers["X-Timestamp"], req.content, req.headers["X-Signature"])
        assert req.headers["X-Event-Id"] == "ev-1"
    asyncio.run(run())


def test_400_un_solo_intento_failed_y_va_a_la_dlq(store):
    async def run():
        _, did, recibidas, http = await preparar(store, [400])
        dlq = []

        async def publish(p):
            dlq.append(p)
        disp = Dispatcher(store, http, settings(), publish)
        await procesar(disp, store, did)
        d = store.delivery_out(await store.get_delivery(did))
        assert d["status"] == "failed" and d["attempts"] == 1 and len(recibidas) == 1
        assert dlq and dlq[0]["delivery_id"] == did
    asyncio.run(run())


def test_agotados_los_intentos_queda_failed(store):
    async def run():
        _, did, recibidas, http = await preparar(store, [503] * 10)

        async def publish(p):
            pass
        disp = Dispatcher(store, http, settings(max_attempts=5), publish)
        await procesar(disp, store, did)
        d = store.delivery_out(await store.get_delivery(did))
        assert d["status"] == "failed" and d["attempts"] == 5 and len(recibidas) == 5
    asyncio.run(run())


def test_una_entrega_ya_confirmada_no_se_reenvia(store):
    async def run():
        _, did, recibidas, http = await preparar(store, [200])

        async def publish(p):
            pass
        disp = Dispatcher(store, http, settings(), publish)
        await procesar(disp, store, did)
        await disp.attempt(did)            # aunque se intente de nuevo (p. ej. tras un reinicio)
        assert len(recibidas) == 1
    asyncio.run(run())


def test_redrive_reenvia_las_fallidas_por_caida_pero_no_un_4xx(store):
    async def run():
        sub, did, recibidas, http = await preparar(store, [503] * 5 + [200])

        async def publish(p):
            pass
        disp = Dispatcher(store, http, settings(max_attempts=5), publish)
        await procesar(disp, store, did)
        assert (await store.get_delivery(did))["status"] == "failed"
        assert await store.redrive(sub["id"]) == [did]
        await procesar(disp, store, did)
        d = store.delivery_out(await store.get_delivery(did))
        assert d["status"] == "delivered" and d["redrives"] == 1 and len(recibidas) == 6
        assert await store.redrive(sub["id"]) == []          # una entregada no se reenvía

        _, did4, _, http4 = await preparar(store, [400], url="http://receptor/hooks/b")
        disp4 = Dispatcher(store, http4, settings(), publish)
        await procesar(disp4, store, did4)
        sub4 = (await store.get_delivery(did4))["subscription_id"]
        assert await store.redrive(sub4) == []               # un 4xx definitivo no se reenvía
    asyncio.run(run())
