"""Pruebas unitarias de las reglas de entrega (sin red)."""
import hashlib
import hmac

import pytest

from app.logic import (DELIVERED, FAILED, PENDING, RETRY, InvalidSubscription, classify, decide, delivery_id,
                       matches, next_delay, sign, validate_subscription, verify)


def test_firma_es_hmac_sha256_de_timestamp_punto_cuerpo():
    body = b'{"event_id":"e1"}'
    esperado = hmac.new(b"secreto", b"1700000000." + body, hashlib.sha256).hexdigest()
    assert sign("secreto", "1700000000", body) == "sha256=" + esperado


def test_firma_alterada_o_cuerpo_alterado_no_verifica():
    firma = sign("s", "1", b"hola")
    assert verify("s", "1", b"hola", firma)
    assert not verify("s", "1", b"hola!", firma)       # cuerpo alterado
    assert not verify("s", "2", b"hola", firma)        # timestamp alterado
    assert not verify("otro", "1", b"hola", firma)     # secreto distinto
    assert not verify("s", "1", b"hola", firma[:-1] + ("0" if firma[-1] != "0" else "1"))


@pytest.mark.parametrize("code,esperado", [
    (200, DELIVERED), (204, DELIVERED), (500, RETRY), (503, RETRY), (429, RETRY), (None, RETRY),
    (400, FAILED), (401, FAILED), (404, FAILED), (410, FAILED), (301, FAILED),
])
def test_clasificacion_de_respuestas(code, esperado):
    assert classify(code) == esperado


def test_se_reintenta_hasta_el_maximo_y_despues_falla():
    assert decide(RETRY, 1, 5) == PENDING
    assert decide(RETRY, 4, 5) == PENDING
    assert decide(RETRY, 5, 5) == FAILED
    assert decide(FAILED, 1, 5) == FAILED      # 4xx: un solo intento
    assert decide(DELIVERED, 3, 5) == DELIVERED


def test_backoff_exponencial_1_2_4_8_16():
    backoff = [1, 2, 4, 8, 16]
    assert [next_delay(n, backoff) for n in range(1, 7)] == [1, 2, 4, 8, 16, 16]


def test_coincidencia_de_tipos_de_evento():
    assert matches(["closet.outfit.updated"], "closet.outfit.updated")
    assert matches(["closet.outfit.*"], "closet.outfit.deleted")
    assert matches(["*"], "stats.outfit.worn")
    assert not matches(["closet.outfit.*"], "closet.calendar.updated")


def test_id_de_entrega_determinista_por_evento_y_suscriptor():
    assert delivery_id("s1", "e1") == delivery_id("s1", "e1")
    assert delivery_id("s1", "e1") != delivery_id("s2", "e1")
    assert delivery_id("s1", "e1") != delivery_id("s1", "e2")


@pytest.mark.parametrize("payload", [
    {}, {"target_url": "ftp://x/y", "events": ["a"]}, {"target_url": "http://x", "events": []},
    {"target_url": "noesurl", "events": ["a"]}, {"target_url": "http://x", "events": "a"},
])
def test_suscripcion_invalida(payload):
    with pytest.raises(InvalidSubscription):
        validate_subscription(payload)
