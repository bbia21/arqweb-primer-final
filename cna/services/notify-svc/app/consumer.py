"""Consume todos los eventos de la plataforma (cola notify.q) y crea una entrega por suscriptor.

El mensaje se confirma (ack) recién cuando las entregas quedaron guardadas en Redis.
"""
import asyncio
import json
import logging

import aio_pika

from .logic import matches
from .observability import request_id_var

log = logging.getLogger("consumer")


class Consumer:
    def __init__(self, settings, store):
        self.s = settings
        self.store = store
        self.connection = None
        self.channel = None
        self.connected = False

    async def start(self) -> None:
        while True:
            try:
                self.connection = await aio_pika.connect_robust(self.s.amqp_url)
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("RabbitMQ no disponible (%s), reintentando", exc)
                await asyncio.sleep(2)
        self.connection.reconnect_callbacks.add(lambda *_: setattr(self, "connected", True))
        self.connection.close_callbacks.add(lambda *_: setattr(self, "connected", False))
        self.channel = await self.connection.channel()
        await self.channel.set_qos(prefetch_count=20)
        if self.s.declare_exchange:
            exchange = await self.channel.declare_exchange(self.s.exchange, aio_pika.ExchangeType.TOPIC, durable=True)
        else:
            exchange = await self.channel.get_exchange(self.s.exchange, ensure=False)
        await self.channel.declare_queue(self.s.dlq, durable=True)
        queue = await self.channel.declare_queue(self.s.queue, durable=True, arguments={"x-queue-type": "quorum"})
        for key in self.s.bindings:
            await queue.bind(exchange, routing_key=key)
        await queue.consume(self.handle)
        self.connected = True
        log.info("consumiendo de %s (%s)", self.s.queue, ", ".join(self.s.bindings))

    async def publish_dlq(self, payload: dict) -> None:
        if not self.channel:
            return
        await self.channel.default_exchange.publish(
            aio_pika.Message(json.dumps(payload).encode(), content_type="application/json",
                             delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                             headers={"x-delivery-id": payload["delivery_id"]}),
            routing_key=self.s.dlq,
        )

    async def handle(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        token = request_id_var.set(str((message.headers or {}).get("x-request-id") or "-"))
        try:
            body = message.body.decode()
            event = json.loads(body)
            if not isinstance(event, dict) or not event.get("event_id") or not event.get("type"):
                raise ValueError("sobre de evento inválido")
        except (ValueError, UnicodeDecodeError) as exc:
            log.error("evento inválido: %s", exc)
            await self.publish_dlq({"delivery_id": "-", "error": str(exc), "raw": message.body.decode(errors="replace")})
            await message.ack()
            request_id_var.reset(token)
            return
        try:
            created = 0
            for sub in await self.store.list_subscriptions(with_secret=False):
                if matches(sub["events"], event["type"]):
                    did, new = await self.store.create_delivery(sub, event, body)
                    created += int(new)
                    log.info("entrega creada" if new else "evento duplicado: entrega ya existente",
                             extra={"extra_fields": {"event_id": event["event_id"], "subscription_id": sub["id"],
                                                     "delivery_id": did, "event_type": event["type"]}})
            await message.ack()
        except Exception as exc:  # noqa: BLE001
            log.error("no se pudo registrar el evento, se reintenta: %s", exc,
                      extra={"extra_fields": {"event_id": event.get("event_id")}})
            await message.nack(requeue=True)
            await asyncio.sleep(1)
        finally:
            request_id_var.reset(token)

    async def close(self) -> None:
        if self.connection:
            await self.connection.close()
