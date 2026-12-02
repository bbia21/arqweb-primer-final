"""Persistencia de notify-svc en Redis (con AOF en la VM).

Claves:
  notify:subs                      set con los ids de las suscripciones
  notify:sub:<id>                  hash: id, target_url, events (JSON), secret, created_at
  notify:delivery:<delivery_id>    hash con el estado de cada entrega y el cuerpo a enviar
  notify:sub:<id>:deliveries       zset de entregas por suscripción (score = creación)
  notify:schedule                  zset de entregas pendientes (score = cuándo toca el próximo intento)

Los reintentos pendientes viven en Redis, no en memoria: sobreviven a un reinicio de notify-svc (R4).
"""
import json
import secrets
import time
import uuid

import redis.asyncio as redis

from .logic import DELIVERED, FAILED, PENDING, delivery_id

SUBS = "notify:subs"
SCHEDULE = "notify:schedule"


def sub_key(sid: str) -> str:
    return f"notify:sub:{sid}"


def deliveries_key(sid: str) -> str:
    return f"notify:sub:{sid}:deliveries"


def delivery_key(did: str) -> str:
    return f"notify:delivery:{did}"


# Crea la entrega solo si no existe (idempotencia ante eventos duplicados) y la agenda para ya.
CREATE_DELIVERY = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 3))
redis.call('ZADD', KEYS[2], ARGV[1], ARGV[2])
redis.call('ZADD', KEYS[3], ARGV[1], ARGV[2])
return 1
"""

# Toma las entregas vencidas y les pone un "préstamo" (lease): si el proceso muere a mitad del
# intento, la entrega vuelve a estar disponible cuando vence el préstamo.
CLAIM_DUE = """
local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[3]))
for _, id in ipairs(ids) do redis.call('ZADD', KEYS[1], 'XX', ARGV[2], id) end
return ids
"""


class Store:
    def __init__(self, client: redis.Redis):
        self.r = client
        self._create = client.register_script(CREATE_DELIVERY)
        self._claim = client.register_script(CLAIM_DUE)

    async def ping(self) -> bool:
        try:
            return bool(await self.r.ping())
        except Exception:  # noqa: BLE001
            return False

    # ---------- suscripciones ----------
    async def create_subscription(self, target_url: str, events: list[str]) -> dict:
        sid = str(uuid.uuid4())
        sub = {
            "id": sid,
            "target_url": target_url,
            "events": json.dumps(events),
            "secret": secrets.token_hex(32),
            "created_at": f"{time.time():.3f}",
        }
        async with self.r.pipeline(transaction=True) as p:
            p.hset(sub_key(sid), mapping=sub)
            p.sadd(SUBS, sid)
            await p.execute()
        return self._sub_out(sub, with_secret=True)

    async def get_subscription(self, sid: str, with_secret: bool = False) -> dict | None:
        raw = await self.r.hgetall(sub_key(sid))
        return self._sub_out(raw, with_secret) if raw else None

    async def list_subscriptions(self, with_secret: bool = False) -> list[dict]:
        ids = sorted(await self.r.smembers(SUBS))
        out = []
        for sid in ids:
            sub = await self.get_subscription(sid, with_secret)
            if sub:
                out.append(sub)
        return sorted(out, key=lambda s: s["created_at"])

    async def delete_subscription(self, sid: str) -> bool:
        async with self.r.pipeline(transaction=True) as p:
            p.delete(sub_key(sid))
            p.srem(SUBS, sid)
            deleted, _ = await p.execute()
        return bool(deleted)

    @staticmethod
    def _sub_out(raw: dict, with_secret: bool) -> dict:
        sub = {
            "id": raw["id"],
            "target_url": raw["target_url"],
            "events": json.loads(raw["events"]),
            "created_at": float(raw["created_at"]),
        }
        if with_secret:
            sub["secret"] = raw["secret"]
        return sub

    # ---------- entregas ----------
    async def create_delivery(self, sub: dict, event: dict, body: str, now: float | None = None) -> tuple[str, bool]:
        """Devuelve (delivery_id, creada). creada=False si ya existía (evento duplicado)."""
        now = time.time() if now is None else now
        did = delivery_id(sub["id"], event["event_id"])
        fields = {
            "delivery_id": did,
            "subscription_id": sub["id"],
            "event_id": event["event_id"],
            "event_type": event.get("type", ""),
            "request_id": event.get("request_id") or "",
            "status": PENDING,
            "attempts": 0,
            "total_attempts": 0,
            "last_status_code": "",
            "last_error": "",
            "created_at": f"{now:.3f}",
            "updated_at": f"{now:.3f}",
            "next_attempt_at": f"{now:.3f}",
            "delivered_at": "",
            "latency_seconds": "",
            "redrives": 0,
            "body": body,
        }
        flat = [x for kv in fields.items() for x in (kv[0], str(kv[1]))]
        created = await self._create(
            keys=[delivery_key(did), deliveries_key(sub["id"]), SCHEDULE],
            args=[f"{now:.3f}", did, *flat],
        )
        return did, bool(created)

    async def claim_due(self, now: float, lease_seconds: float, limit: int = 50) -> list[str]:
        return list(await self._claim(keys=[SCHEDULE], args=[f"{now:.3f}", f"{now + lease_seconds:.3f}", limit]))

    async def get_delivery(self, did: str) -> dict | None:
        raw = await self.r.hgetall(delivery_key(did))
        return raw or None

    async def record(self, did: str, status: str, attempts: int, status_code: int | None, error: str,
                     next_attempt_at: float | None = None, latency: float | None = None,
                     count_attempt: bool = True) -> None:
        """Guarda el resultado de un intento. total_attempts acumula todos los intentos, también los
        anteriores a un redrive, para que el historial no se pierda."""
        now = time.time()
        fields = {
            "status": status,
            "attempts": attempts,
            "last_status_code": "" if status_code is None else status_code,
            "last_error": error or "",
            "updated_at": f"{now:.3f}",
            "next_attempt_at": "" if next_attempt_at is None else f"{next_attempt_at:.3f}",
        }
        if status == DELIVERED:
            fields["delivered_at"] = f"{now:.3f}"
            fields["latency_seconds"] = "" if latency is None else f"{latency:.3f}"
        async with self.r.pipeline(transaction=True) as p:
            p.hset(delivery_key(did), mapping={k: str(v) for k, v in fields.items()})
            if count_attempt:
                p.hincrby(delivery_key(did), "total_attempts", 1)
            if status == PENDING and next_attempt_at is not None:
                p.zadd(SCHEDULE, {did: next_attempt_at})
            else:
                p.zrem(SCHEDULE, did)
            await p.execute()

    async def redrive(self, sid: str, now: float | None = None) -> list[str]:
        """Vuelve a poner en cola las entregas fallidas por errores transitorios (5xx, 429, timeout).

        Se usa después de que un suscriptor estuvo caído más tiempo que la ventana de reintentos.
        Un 4xx definitivo no se reenvía, y una entrega delivered nunca se toca.
        attempts vuelve a 0 (empieza un ciclo nuevo de 5 intentos), pero total_attempts conserva
        los intentos anteriores y redrives cuenta cuántas veces se reenvió.
        """
        now = time.time() if now is None else now
        redriven = []
        for did in await self.r.zrange(deliveries_key(sid), 0, -1):
            d = await self.get_delivery(did)
            if not d or d["status"] != FAILED or d.get("last_error") == "subscription_deleted":
                continue
            code = d.get("last_status_code")
            if code not in ("", None) and int(code) != 429 and int(code) < 500:
                continue
            async with self.r.pipeline(transaction=True) as p:
                p.hset(delivery_key(did), mapping={"status": PENDING, "attempts": "0",
                                                   "redrives": str(int(d.get("redrives") or 0) + 1),
                                                   "next_attempt_at": f"{now:.3f}", "updated_at": f"{now:.3f}"})
                p.zadd(SCHEDULE, {did: now})
                await p.execute()
            redriven.append(did)
        return redriven

    async def reschedule(self, did: str, when: float) -> None:
        """Posterga una entrega sin contar un intento (la usa el límite por suscriptor)."""
        await self.r.zadd(SCHEDULE, {did: when}, xx=True)

    async def unschedule(self, did: str) -> None:
        await self.r.zrem(SCHEDULE, did)

    async def pending_count(self) -> int:
        return int(await self.r.zcard(SCHEDULE))

    async def list_deliveries(self, sid: str, limit: int = 100) -> list[dict]:
        ids = await self.r.zrevrange(deliveries_key(sid), 0, limit - 1)
        out = []
        for did in ids:
            d = await self.get_delivery(did)
            if d:
                out.append(self.delivery_out(d))
        return out

    @staticmethod
    def delivery_out(d: dict) -> dict:
        def num(v, cast=float):
            return cast(v) if v not in (None, "") else None
        return {
            "delivery_id": d["delivery_id"],
            "subscription_id": d["subscription_id"],
            "event_id": d["event_id"],
            "event_type": d["event_type"],
            "status": d["status"],
            "attempts": int(d["attempts"]),
            "total_attempts": int(d.get("total_attempts") or d["attempts"]),
            "last_status_code": num(d.get("last_status_code"), int),
            "last_error": d.get("last_error") or None,
            "created_at": num(d.get("created_at")),
            "updated_at": num(d.get("updated_at")),
            "next_attempt_at": num(d.get("next_attempt_at")) if d["status"] == PENDING else None,
            "delivered_at": num(d.get("delivered_at")),
            "latency_seconds": num(d.get("latency_seconds")),
            "redrives": int(d.get("redrives") or 0),
        }


__all__ = ["Store", "DELIVERED", "FAILED", "PENDING"]
