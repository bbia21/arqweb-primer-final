"""Reglas puras de notify-svc: firma, clasificación de respuestas y reintentos.

No hacen E/S, así se prueban sin red (make examen-test).
"""
import fnmatch
import hashlib
import hmac
from urllib.parse import urlparse

# Resultado de un intento
DELIVERED = "delivered"
RETRY = "retry"
FAILED = "failed"
# Estado de una entrega
PENDING = "pending"


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """X-Signature: sha256=<HMAC-SHA256(secret, timestamp + "." + cuerpo)> en hexadecimal."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    """Verificación en tiempo constante (la usa el receptor; se documenta para los suscriptores)."""
    return hmac.compare_digest(sign(secret, timestamp, body), signature or "")


def classify(status_code: int | None) -> str:
    """Qué hacer con la respuesta de un intento.

    2xx            -> entregado
    5xx, 429       -> reintentar
    None           -> timeout o error de conexión: reintentar
    otro 4xx o 3xx -> falla definitiva (el suscriptor rechazó el mensaje; reintentar no cambia nada)
    """
    if status_code is None:
        return RETRY
    if 200 <= status_code < 300:
        return DELIVERED
    if status_code == 429 or status_code >= 500:
        return RETRY
    return FAILED


def decide(result: str, attempts: int, max_attempts: int) -> str:
    """Estado de la entrega después de `attempts` intentos."""
    if result == DELIVERED:
        return DELIVERED
    if result == RETRY and attempts < max_attempts:
        return PENDING
    return FAILED


def next_delay(attempts: int, backoff: list[float]) -> float:
    """Espera antes del intento número attempts+1 (backoff exponencial: 1, 2, 4, 8, 16 s)."""
    if not backoff:
        return 0.0
    return backoff[min(attempts - 1, len(backoff) - 1)]


def matches(patterns: list[str], event_type: str) -> bool:
    """Un suscriptor recibe un tipo si coincide con algún patrón (admite * : closet.outfit.*)."""
    return any(fnmatch.fnmatchcase(event_type, p) for p in patterns)


def delivery_id(subscription_id: str, event_id: str) -> str:
    """Id determinista: el mismo evento para el mismo suscriptor es siempre la misma entrega.

    Es lo que impide que un evento duplicado (reentrega del broker) genere una segunda entrega.
    """
    return hashlib.sha256(f"{subscription_id}:{event_id}".encode()).hexdigest()[:32]


class InvalidSubscription(ValueError):
    pass


def validate_subscription(payload: dict) -> tuple[str, list[str]]:
    if not isinstance(payload, dict):
        raise InvalidSubscription("el cuerpo tiene que ser un objeto JSON")
    target = payload.get("target_url")
    events = payload.get("events")
    if not isinstance(target, str) or urlparse(target).scheme not in ("http", "https") or not urlparse(target).netloc:
        raise InvalidSubscription("target_url tiene que ser una URL http(s) absoluta")
    if not isinstance(events, list) or not events or not all(isinstance(e, str) and e.strip() for e in events):
        raise InvalidSubscription("events tiene que ser una lista no vacía de tipos de evento")
    if len(events) > 50:
        raise InvalidSubscription("events admite como máximo 50 tipos")
    return target, [e.strip() for e in events]
