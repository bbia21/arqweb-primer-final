"""Prueba de contrato: el OpenAPI del examen y la API implementada coinciden (rutas, métodos, códigos).

También valida respuestas reales contra los esquemas del contrato (campos requeridos).
"""
from pathlib import Path

import pytest
import yaml

from app.main import create_app

CONTRATO = Path(__file__).resolve().parents[4] / "examen" / "contratos" / "notify-svc.openapi.yaml"


@pytest.fixture(scope="module")
def contrato():
    if not CONTRATO.exists():
        pytest.skip("contrato no encontrado (el servicio se está probando fuera del repo)")
    return yaml.safe_load(CONTRATO.read_text())


def operaciones(spec):
    return {(path, method) for path, item in spec["paths"].items()
            for method in item if method in ("get", "post", "put", "patch", "delete")}


def test_las_rutas_del_contrato_existen_en_el_servicio(contrato):
    app = create_app(start_background=False)
    implementadas = {(r.path.replace("{sid}", "{id}"), m.lower())
                     for r in app.routes if hasattr(r, "methods") for m in r.methods}
    faltan = operaciones(contrato) - implementadas
    assert not faltan, f"en el contrato pero no implementadas: {faltan}"


def requeridos(spec, ref):
    schema = spec["components"]["schemas"][ref.split("/")[-1]]
    if "allOf" in schema:
        out = set()
        for parte in schema["allOf"]:
            out |= requeridos(spec, parte["$ref"]) if "$ref" in parte else set(parte.get("required", []))
        return out
    return set(schema.get("required", []))


def test_respuestas_reales_cumplen_el_contrato(contrato, client):
    alta = client.post("/v2/subscriptions", json={"target_url": "http://r/h", "events": ["a.b"]})
    assert alta.status_code == 201
    assert requeridos(contrato, "SubscriptionCreated") <= set(alta.json())
    sid = alta.json()["id"]
    assert requeridos(contrato, "SubscriptionList") <= set(client.get("/v2/subscriptions").json())
    assert requeridos(contrato, "Subscription") <= set(client.get(f"/v2/subscriptions/{sid}").json())
    assert requeridos(contrato, "DeliveryList") <= set(client.get(f"/v2/subscriptions/{sid}/deliveries").json())
    error = client.get("/v2/subscriptions/no-existe")
    assert error.status_code == 404 and requeridos(contrato, "Error") <= set(error.json())
