# Formato de la petición saliente (webhook)

notify-svc envía a cada suscriptor un **POST** a su `target_url`.

## Cabeceras

| Cabecera | Ejemplo | Para qué |
| --- | --- | --- |
| `Content-Type` | `application/json` | |
| `X-Event-Id` | `3aca39bb-916b-48e0-abde-e3f859055e61` | Id del evento. **Deduplicar por este valor** (la entrega es al menos una vez) |
| `X-Event-Type` | `closet.outfit.updated` | Tipo de evento |
| `X-Timestamp` | `1764544087` | Segundos Unix en que se firmó este intento |
| `X-Signature` | `sha256=5f0c…e9` | `HMAC-SHA256(secret, X-Timestamp + "." + cuerpo)` en hexadecimal |
| `X-Subscription-Id` | `eef5749e-…` | Suscripción que originó la entrega |
| `X-Delivery-Id` | `493d3d78…` | Id de la entrega (igual en todos los intentos) |
| `X-Delivery-Attempt` | `2` | Número de intento dentro del ciclo actual (1 a 5; vuelve a 1 después de un redrive) |
| `X-Request-ID` | `…` | Correlación con los logs de la plataforma |

## Cuerpo

El sobre del evento tal como circula en el broker (ver `cna/contracts/events.asyncapi.yaml`):

```json
{
  "event_id": "3aca39bb-916b-48e0-abde-e3f859055e61",
  "type": "closet.outfit.updated",
  "version": "1",
  "occurred_at": "2026-11-30T22:15:00Z",
  "request_id": "f1c2…",
  "payload": { "id": 7, "name": "Facu examen" },
  "previous": { "id": 7, "name": "Facu examn" }
}
```

El cuerpo es idéntico en todos los intentos; cambian `X-Timestamp`, `X-Signature` y `X-Delivery-Attempt`.

## Cómo verificar la firma (suscriptor)

```python
import hmac, hashlib, time

def verificar(secret, headers, cuerpo: bytes, tolerancia=300):
    ts = headers["X-Timestamp"]
    if abs(time.time() - int(ts)) > tolerancia:      # evita reutilizar una petición vieja
        return False
    esperado = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, headers["X-Signature"])
```

Se firma el **cuerpo crudo** (bytes recibidos), no un JSON re-serializado.

## Respuesta esperada del suscriptor

| Respuesta | Qué hace notify-svc |
| --- | --- |
| 2xx | Entrega `delivered` |
| 5xx, 429, timeout (3 s) o error de conexión | Reintenta a los 1, 2, 4 y 8 s (máximo 5 intentos) |
| Otro 4xx (o 3xx) | Entrega `failed` sin reintentos; va a `notify.dlq` |
| Firma inválida | El suscriptor debería responder **401**: notify-svc lo toma como 4xx definitivo y no reintenta |

Si el suscriptor tarda más de 3 s, notify-svc corta el intento y lo reintenta aunque el suscriptor
lo haya terminado de procesar: puede recibir el mismo evento más de una vez, y por eso deduplica por
`X-Event-Id`.
