# Primer Final – Examen Práctico Individual · Arquitectura WEB


| Dato | Valor |
| --- | --- |
| Estudiante | Bianca María Esther Benítez Prieto |
| Variante | **B – Webhooks salientes firmados (notify-svc)** |
| Equipo de origen | Equipo 3 – repositorio `bbia21/tp-arqweb-equipo03` |
| Commit base | `4da644fb6a08de3a8bad42b6c76556483bb0e80c` (último de `main` antes de T0) |
| Rama | `Primer-Final-CNA` · etiqueta `examen-final` |

## Qué se agregó

- **notify-svc** (`cna/services/notify-svc`, Python/FastAPI): consume todos los eventos de la plataforma
  desde la cola `notify.q` y los entrega por HTTP a cada suscriptor, firmados con HMAC-SHA256, con
  reintentos con backoff exponencial y registro de cada entrega. Almacén propio: Redis con AOF.
- API a través del gateway (`https://api.librecloset.arqweb.test/v2/subscriptions`): alta (con secreto
  que se muestra una sola vez), listado, baja, entregas por suscripción y reenvío de fallidas (redrive).
- Diseño: `examen/adr/ADR-011-entrega-de-webhooks.md`, `examen/contratos/` (OpenAPI y formato del
  webhook), `examen/diagramas/entrega-con-reintentos.mmd`.
- Pruebas: unitarias y de contrato (`make examen-test`) y de punta a punta T1–T4 + R5 (`make examen-e2e`),
  con un receptor falso (`examen/receptor`), en el workflow `.github/workflows/examen.yml`.

## Estado de los requisitos

| Req. | Estado | Dónde se prueba |
| --- | --- | --- |
| R1 API de suscripciones por el gateway | completo | T1 (`test_t1_api_de_suscripciones_por_el_gateway`) |
| R2 Entrega firmada (X-Event-Id, X-Timestamp, X-Signature) | completo | T1 (`test_t1_firma_hmac_...`) |
| R3 Reintentos 1-2-4-8-16 s, 4xx sin reintento, DLQ, aislamiento | completo | T2 y T3 |
| R4 Registro de entregas, reintentos que sobreviven al reinicio, sin duplicados | completo | T4 |
| R5 `notify_deliveries_total{result}`, `notify_delivery_latency_seconds`, logs con `event_id` y `subscription_id` | completo | `test_r5_...` |

## Cómo ejecutar

**CI / local (sin la VM):**

```bash
pip install -r cna/services/notify-svc/requirements.txt -r cna/services/notify-svc/requirements-dev.txt -r examen/e2e/requirements.txt
make examen-test     # unitarias y de contrato
make examen-e2e      # levanta broker + notify-svc + receptor + gateway con docker compose y corre T1–T4
```

Resultados en `resultados/` (`junit-*.xml`, `verificacion.json`).

**En la VM (despliegue completo del TP II + notify-svc):**

```bash
python3 examen/integrar.py      # agrega notify-svc al compose, gateway, RabbitMQ, Prometheus y up.sh
cd cna && make up
```

## Decisiones tomadas

- - Entrega **al menos una vez** con idempotencia por `event_id` (id de entrega determinista); el suscriptor
  deduplica por `X-Event-Id` (ADR-011).
- Reintentos guardados en Redis (sorted set por hora del próximo intento) con *lease*, para que
  sobrevivan a un reinicio sin depender de la memoria.
- Un intento por tarea asíncrona con timeout de 3 s: un suscriptor lento no frena a los demás.
- 5 intentos = esperas de 1, 2, 4 y 8 s (el 16 queda si se sube `MAX_ATTEMPTS`).
- `POST /v2/subscriptions/{id}/redrive` para reenviar las entregas que fallaron mientras un suscriptor
  estuvo caído más que la ventana de reintentos (escenario de falla de E1).
- En el CI no hace falta stub del monolito: los eventos se publican en el broker con el mismo sobre
  que produce el event-bridge.

## Limitaciones conocidas

- Posible duplicado si notify-svc muere entre el 2xx del suscriptor y el registro de `delivered`
  (inherente a "al menos una vez").
- El secreto se guarda en claro en Redis porque hace falta para firmar.
- No se valida `target_url` contra direcciones internas (riesgo de SSRF).
- Sin garantía de orden entre eventos de un mismo suscriptor cuando hay reintentos.
- En la evidencia E1, las ediciones se hicieron  con `examen/e1.sh editar`,
  que actualiza el nombre de los outfits en la base del monolito; el event-bridge los captura igual por CDC.

## Evidencia operativa (Parte 4)

Ver `examen/evidencias/` (capturas `EX-B-E1-*`) y la tabla de mediciones:

| Medición | Valor |
| --- | --- |
| Entregas firmadas y verificadas (10 ediciciones) | 10 / 10 |
| Latencia p50 / p95 | 94 ms / 193 ms |
| Receptor detenido | 60 s, 5 ediciones |
| Intentos de cada una antes del reenvío | 5 intentos cada una (esperas de 1, 2, 4 y 8 s), terminaron en failed |
| Resultado final de las 5 | delivered tras redrive, firma OK, sin duplicados (15/15 en total) |


Las 5 entregas que se recuperaron aparecen con unos 7 minutos de latencia. Eso no significa que el servicio haya sido lento: la latencia se cuenta desde que se editó el outfit, y esos minutos son el tiempo que el receptor estuvo apagado más lo que tardé en hacer el redrive. Con el receptor funcionando, las entregas tardaron 94 ms (p50) y 193 ms (p95).
