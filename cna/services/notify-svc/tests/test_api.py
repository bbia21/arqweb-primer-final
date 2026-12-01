"""Pruebas de la API de suscripciones (R1) y del registro de entregas (R4), con Redis falso."""
import asyncio


def crear(client, url="http://receptor:8080/hooks/a", events=("closet.outfit.updated",)):
    return client.post("/v2/subscriptions", json={"target_url": url, "events": list(events)})


def test_alta_devuelve_201_con_id_y_secreto(client):
    r = crear(client)
    assert r.status_code == 201
    body = r.json()
    assert body["id"] and len(body["secret"]) == 64
    assert r.headers["Location"] == f"/v2/subscriptions/{body['id']}"


def test_el_secreto_se_muestra_una_sola_vez(client):
    sid = crear(client).json()["id"]
    listado = client.get("/v2/subscriptions").json()
    assert listado["count"] == 1
    assert "secret" not in listado["subscriptions"][0]
    assert "secret" not in client.get(f"/v2/subscriptions/{sid}").json()


def test_baja_de_una_suscripcion(client):
    sid = crear(client).json()["id"]
    assert client.delete(f"/v2/subscriptions/{sid}").status_code == 204
    assert client.get("/v2/subscriptions").json()["count"] == 0
    assert client.delete(f"/v2/subscriptions/{sid}").status_code == 404


def test_validacion_422(client):
    r = client.post("/v2/subscriptions", json={"target_url": "x", "events": []})
    assert r.status_code == 422 and r.json()["error"] == "invalid_subscription"


def test_entregas_de_una_suscripcion_inexistente_404(client):
    assert client.get("/v2/subscriptions/no-existe/deliveries").status_code == 404


def test_evento_duplicado_no_crea_otra_entrega(client, store):
    sid = crear(client).json()["id"]
    sub = asyncio.run(store.get_subscription(sid))
    evento = {"event_id": "e-1", "type": "closet.outfit.updated"}
    d1, nueva1 = asyncio.run(store.create_delivery(sub, evento, '{"event_id":"e-1"}'))
    d2, nueva2 = asyncio.run(store.create_delivery(sub, evento, '{"event_id":"e-1"}'))
    assert d1 == d2 and nueva1 and not nueva2
    r = client.get(f"/v2/subscriptions/{sid}/deliveries").json()
    assert r["count"] == 1
    assert r["deliveries"][0]["status"] == "pending" and r["deliveries"][0]["attempts"] == 0
