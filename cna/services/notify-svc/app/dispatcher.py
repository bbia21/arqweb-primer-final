"""Envío de webhooks: un planificador toma las entregas vencidas y lanza cada intento en su propia
tarea. Hay un tope global de intentos simultáneos y otro por suscriptor: un suscriptor lento ocupa
como máximo max_per_subscriber lugares y no puede demorar a los demás aunque acumule entregas (R3).
"""
import asyncio
import json
import logging
import time

import httpx
from collections import defaultdict

from prometheus_client import Counter, Gauge, Histogram

from .logic import DELIVERED, FAILED, PENDING, classify, decide, next_delay, sign

log = logging.getLogger("dispatcher")

DELIVERIES = Counter(
    "notify_deliveries_total",
    "Intentos de entrega por resultado: delivered y failed cierran una entrega, retry es un intento "
    "fallido que se va a repetir (delivered + failed = entregas terminadas)",
    ["result"],
)
LATENCY = Histogram(
    "notify_delivery_latency_seconds",
    "Tiempo desde que notify-svc recibe el evento hasta que el suscriptor lo confirma (2xx)",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 120),
)
ATTEMPT_DURATION = Histogram(
    "notify_attempt_duration_seconds",
    "Duración de cada petición HTTP al suscriptor",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5),
)
PENDING_GAUGE = Gauge("notify_pending_deliveries", "Entregas esperando un intento")


class Dispatcher:
    def __init__(self, store, http: httpx.AsyncClient, settings, publish_dlq):
        self.store = store
        self.http = http
        self.s = settings
        self.publish_dlq = publish_dlq
        self.sem = asyncio.Semaphore(settings.max_concurrency)
        self.inflight: set[str] = set()
        self.per_sub: dict[str, int] = defaultdict(int)
        self.max_per_sub = getattr(settings, "max_per_subscriber", settings.max_concurrency)
        self.tasks: set[asyncio.Task] = set()

    async def run(self) -> None:
        while True:
            try:
                due = await self.store.claim_due(time.time(), self.s.lease_seconds)
                for did in due:
                    if did in self.inflight:
                        continue
                    self.inflight.add(did)
                    task = asyncio.create_task(self.attempt(did))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                PENDING_GAUGE.set(await self.store.pending_count())
            except Exception as exc:  # noqa: BLE001
                log.error("planificador: %s", exc)
            await asyncio.sleep(self.s.scheduler_interval_seconds)

    async def attempt(self, did: str) -> None:
        try:
            d = await self.store.get_delivery(did)
            if not d or d["status"] != PENDING:
                await self.store.unschedule(did)
                return
            sid = d["subscription_id"]
            # Límite por suscriptor: si ya tiene sus lugares ocupados, la entrega se posterga sin
            # contar un intento y el lugar global queda libre para los demás suscriptores.
            if self.per_sub[sid] >= self.max_per_sub:
                await self.store.reschedule(did, time.time() + 0.25)
                return
            self.per_sub[sid] += 1
            try:
                async with self.sem:
                    await self._attempt(did)
            finally:
                self.per_sub[sid] -= 1
                if self.per_sub[sid] <= 0:
                    del self.per_sub[sid]
        finally:
            self.inflight.discard(did)

    async def _attempt(self, did: str) -> None:
        d = await self.store.get_delivery(did)
        if not d or d["status"] != PENDING:
            # Ya entregada o fallida: nunca se vuelve a enviar (R4)
            await self.store.unschedule(did)
            return
        ctx = {"event_id": d["event_id"], "subscription_id": d["subscription_id"],
               "delivery_id": did, "event_type": d["event_type"]}
        sub = await self.store.get_subscription(d["subscription_id"], with_secret=True)
        attempts = int(d["attempts"]) + 1
        if not sub:
            await self.store.record(did, FAILED, attempts - 1, None, "subscription_deleted", count_attempt=False)
            DELIVERIES.labels(result=FAILED).inc()
            log.warning("suscripción dada de baja: entrega descartada", extra={"extra_fields": ctx})
            return

        body = d["body"].encode()
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "notify-svc/1.0",
            "X-Event-Id": d["event_id"],
            "X-Event-Type": d["event_type"],
            "X-Timestamp": timestamp,
            "X-Signature": sign(sub["secret"], timestamp, body),
            "X-Subscription-Id": sub["id"],
            "X-Delivery-Id": did,
            "X-Delivery-Attempt": str(attempts),
        }
        if d.get("request_id"):
            headers["X-Request-ID"] = d["request_id"]

        status_code, error = None, ""
        start = time.perf_counter()
        try:
            resp = await self.http.post(sub["target_url"], content=body, headers=headers,
                                        timeout=self.s.attempt_timeout_seconds)
            status_code = resp.status_code
        except httpx.TimeoutException:
            error = "timeout"
        except httpx.HTTPError as exc:
            error = type(exc).__name__
        duration = time.perf_counter() - start
        ATTEMPT_DURATION.observe(duration)

        result = classify(status_code)
        outcome = decide(result, attempts, self.s.max_attempts)
        fields = {**ctx, "attempt": attempts, "status_code": status_code, "error": error or None,
                  "result": outcome, "duration_ms": round(duration * 1000, 1)}

        if outcome == DELIVERED:
            latency = time.time() - float(d["created_at"])
            LATENCY.observe(latency)
            DELIVERIES.labels(result=DELIVERED).inc()
            await self.store.record(did, DELIVERED, attempts, status_code, "", latency=latency)
            log.info("entrega confirmada", extra={"extra_fields": {**fields, "latency_ms": round(latency * 1000, 1)}})
        elif outcome == PENDING:
            delay = next_delay(attempts, self.s.backoff)
            DELIVERIES.labels(result="retry").inc()
            await self.store.record(did, PENDING, attempts, status_code, error, next_attempt_at=time.time() + delay)
            log.warning("intento fallido, se reintenta", extra={"extra_fields": {**fields, "retry_in_s": delay}})
        else:
            DELIVERIES.labels(result=FAILED).inc()
            await self.store.record(did, FAILED, attempts, status_code, error)
            log.error("entrega fallida, enviada a la DLQ", extra={"extra_fields": fields})
            await self.publish_dlq({
                "delivery_id": did, "subscription_id": sub["id"], "event_id": d["event_id"],
                "event_type": d["event_type"], "attempts": attempts, "last_status_code": status_code,
                "last_error": error or None, "failed_at": time.time(), "body": json.loads(d["body"]),
            })
