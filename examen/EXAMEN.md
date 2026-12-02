# Primer Final – Examen Práctico Individual · Arquitectura WEB


| Dato | Valor |
| --- | --- |
| Estudiante | Bianca María Esther Benítez Prieto |
| Variante | **B – Webhooks salientes firmados (notify-svc)** |
| Equipo de origen | Equipo 3 – repositorio `bbia21/tp-arqweb-equipo03` |
| Commit base | `4da644fb6a08de3a8bad42b6c76556483bb0e80c` (último de `main` antes de T0) |
| Rama | `Primer-Final-CNA` · etiqueta `examen-final` |
| CI | [workflow `examen.yml`](https://github.com/bbia21/arqweb-primer-final/actions/workflows/examen.yml) (el run de la etiqueta `examen-final`) |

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
- Despliegue en la VM: notify-svc, su Redis y el receptor de prueba en el compose de VM-2; la ruta
  `/v2/subscriptions` en el gateway de VM-1 (`cna/deploy/vm1/nginx/api-routes/notify.conf`, el mismo
  archivo que monta el gateway del CI); el usuario `notify` en RabbitMQ y el job en Prometheus.

## Estado de los requisitos

| Req. | Estado | Dónde se prueba |
| --- | --- | --- |
| R1 API de suscripciones por el gateway | completo | T1 (`test_t1_api_de_suscripciones_por_el_gateway`) |
| R2 Entrega firmada (X-Event-Id, X-Timestamp, X-Signature) | completo | T1 (`test_t1_firma_hmac_valida_y_firma_alterada_se_detecta`: el receptor rechaza con 401 una firma alterada) |
| R3 Reintentos con backoff (1, 2, 4 y 8 s; máximo 5 intentos), 4xx sin reintento, DLQ, aislamiento | completo | T2 y T3 (el suscriptor lento acumula 60 entregas, más que el tope global) |
| R4 Registro de entregas, reintentos que sobreviven al reinicio, sin duplicados | completo | T4 |
| R5 `notify_deliveries_total{result}`, `notify_delivery_latency_seconds`, logs con `event_id` y `subscription_id` | completo | `test_r5_...` |

## Cómo ejecutar

**CI / local (sin la VM):**

```bash
pip install -r cna/services/notify-svc/requirements.txt -r cna/services/notify-svc/requirements-dev.txt -r examen/e2e/requirements.txt
make examen-test     # unitarias y de contrato
make examen-e2e      # levanta broker + notify-svc + receptor + gateway con docker compose y corre T1–T4
```

Resultados en `resultados/` (`junit-*.xml`, `verificacion.json`). Los valores de las pruebas se pueden
cambiar por variables de entorno (`T2_RESPONSES`, `T3_STATUS`, `SLOW_SECONDS`, `SLOW_BACKLOG`, `BACKOFF_SECONDS`).

**En la VM (despliegue completo del TP II + notify-svc):**

```bash
cd cna && make up && cd ..
docker --context cna-node1 compose -p vm2 -f cna/deploy/vm2/docker-compose.yml \
  --env-file cna/deploy/vm2/.env --profile examen up -d --build receptor
```

## Decisiones tomadas

- Entrega **al menos una vez** con idempotencia por `event_id` (id de entrega determinista); el suscriptor
  deduplica por `X-Event-Id` (ADR-011).
- Reintentos guardados en Redis (sorted set por hora del próximo intento) con *lease*, para que
  sobrevivan a un reinicio sin depender de la memoria.
- Un intento por tarea asíncrona con timeout de 3 s, un tope global de 50 intentos simultáneos y un
  tope de 5 por suscriptor: un suscriptor lento no frena a los demás aunque acumule muchas entregas.
- 5 intentos = esperas de 1, 2, 4 y 8 s. La espera de 16 s de la consigna solo se usaría con un sexto
  intento; se respetó el máximo de 5 intentos (`MAX_ATTEMPTS` y `BACKOFF_SECONDS` son configurables).
- `POST /v2/subscriptions/{id}/redrive` para reenviar las entregas que fallaron mientras un suscriptor
  estuvo caído más que la ventana de reintentos (escenario de falla de E1). El redrive empieza un ciclo
  nuevo de 5 intentos, pero `total_attempts` conserva todos los intentos y `redrives` cuenta los reenvíos.
- La latencia (`notify_delivery_latency_seconds` y `latency_seconds`) se mide desde que notify-svc recibe
  el evento del broker hasta el 2xx del suscriptor. No incluye el CDC del event-bridge.
- En el CI no hace falta stub del monolito: los eventos se publican en el broker con el mismo sobre
  que produce el event-bridge.

## Limitaciones conocidas

- Posible duplicado si notify-svc muere entre el 2xx del suscriptor y el registro de `delivered`
  (inherente a "al menos una vez"). También recibe duplicados un suscriptor que tarda más de 3 s.
- Un suscriptor caído más de unos 15 s agota los intentos y hay que hacer el redrive a mano; la mejora
  sería pausar al suscriptor (*circuit breaker*) hasta que vuelva.
- La API de suscripciones no tiene autenticación: cualquiera que llegue al gateway puede listar, dar de
  baja o hacer redrive de suscripciones ajenas.
- No hay retención: las entregas terminadas quedan en Redis indefinidamente.
- Redis guarda el AOF cada segundo: si se cae la máquina se puede perder hasta un segundo de entregas.
- El secreto se guarda en claro en Redis porque hace falta para firmar.
- No se valida `target_url` contra direcciones internas (riesgo de SSRF).
- Sin garantía de orden entre eventos de un mismo suscriptor cuando hay reintentos.
- En la evidencia E1, las ediciones se hicieron con `examen/e1.sh editar`, que actualiza el nombre de
  outfits distintos en la base del monolito (no se toca su código); el event-bridge las captura por CDC
  igual que una edición desde la interfaz.
- El límite por suscriptor está probado con 60 entregas atrasadas del suscriptor lento. Con más de
  unas 250 vencidas a la vez, el planificador (50 por vuelta, cada 0,2 s) puede demorar más de 1 s la
  entrega a otro suscriptor; se resolvería tomando las entregas de forma equitativa por suscriptor.
- La DLQ conserva los mensajes de entregas que después se recuperaron con redrive: sirve como
  registro de fallos, no como lista de pendientes (el estado real está en /deliveries).

## Evidencia operativa (Parte 4)

Procedimiento (VM-1, con `examen/e1.sh`):

1. `suscribir`: alta de la suscripción del receptor de VM-2 a `closet.outfit.updated`; el receptor
   recibe el secreto y verifica la firma de cada entrega.
2. `editar 10` y `resumen`: 10 ediciones de 10 outfits distintos y la tabla de entregas (medición).
3. `caida 60 5`: el receptor queda detenido 60 s y en ese lapso se editan 5 outfits más; después
   `resumen` y `dlq` muestran las 5 en `failed` con sus intentos y en la DLQ.
4. `redrive` y `resumen`: las 5 se completan; la tabla muestra los intentos totales y los redrives.

Capturas en `examen/evidencias/` (`EX-B-E1-*`, con el prompt de la VM):

| Medición | Valor |
| --- | --- |
| Entregas firmadas y verificadas (10 ediciones de 10 outfits) | 10 / 10 delivered, 1 intento cada una, firma OK |
| Latencia p50 / p95 (funcionamiento normal) | 44 ms / 214 ms (máx. 214 ms) |
| Receptor detenido | 61 s (de 23:03:20 a 23:04:20), 5 ediciones |
| Intentos de cada una con el receptor caído | 5 intentos (esperas de 1, 2, 4 y 8 s) → `failed`; `notify.dlq` con 10 mensajes (estos 5 más 5 de la prueba del 30/11) |
| Resultado final de las 5 | redrive a las 23:08:13 → 15 / 15 delivered; cada una con 6 intentos totales (5 fallidos + 1 exitoso) y 1 redrive, firma OK, sin duplicados en el receptor |

Las 5 ediciones con el receptor caído son segundas ediciones de los outfits 1 a 5 (la base tiene 10
outfits); cada edición genera un evento con su propio `event_id`, así que son 5 entregas nuevas.

Las entregas recuperadas tienen unos 290 s de latencia porque se mide desde que notify-svc recibió el
evento hasta el 2xx, y eso incluye el tiempo con el receptor apagado y hasta el redrive. No es demora
del servicio: con el receptor funcionando, las entregas tardaron 44 ms (p50) y 214 ms (p95).
