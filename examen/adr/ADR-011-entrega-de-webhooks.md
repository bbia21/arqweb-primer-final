# ADR-011: Entrega de webhooks: garantías y política de reintentos

**Estatus:** Aceptado · **Variante:** B (notify-svc) · **Relacionado:** ADR-007 (broker), ADR-010 (idempotencia)

## Contexto

Sistemas externos quieren enterarse de los cambios de Libre Closet (outfits editados, calendario,
usos) sin consultar la API cada tanto. notify-svc recibe los eventos del broker y los reenvía por HTTP
a cada suscriptor. Los suscriptores son servicios ajenos: pueden estar caídos, ser lentos o rechazar
mensajes, y la plataforma no controla su disponibilidad.

## Decisión

1. **Entrega "al menos una vez"** por suscriptor, con idempotencia de nuestro lado:
   - El mensaje del broker se confirma (`ack`) recién cuando las entregas quedaron guardadas en Redis
     (con AOF). Si notify-svc muere antes, RabbitMQ reentrega el evento.
   - Cada entrega tiene un id determinista `sha256(subscription_id:event_id)`: un evento duplicado no
     crea una segunda entrega, y una entrega en `delivered` nunca se vuelve a enviar.
   - El suscriptor recibe `X-Event-Id` para descartar el único duplicado posible (ver Consecuencias).
2. **Reintentos con backoff exponencial**: esperas de 1, 2, 4, 8 y 16 s con un máximo de 5 intentos
   (con 5 intentos se usan las esperas 1, 2, 4 y 8; el 16 queda para `MAX_ATTEMPTS` mayor).
   Se reintenta ante 5xx, 429, timeout de 3 s o error de conexión. Un 4xx distinto de 429 (y un 3xx)
   es definitivo: el suscriptor rechazó el mensaje y reintentar no cambia nada.
   Agotados los intentos, la entrega queda `failed` y se publica en la cola `notify.dlq`.
   La ventana total de reintentos es corta (unos 15 s más los timeouts). Si un suscriptor está caído
   más tiempo, sus entregas terminan en `failed`, y al volver se reenvían con
   `POST /v2/subscriptions/{id}/redrive`, que solo toma las fallidas por errores transitorios.
3. **Reintentos persistentes**: las entregas pendientes viven en un *sorted set* de Redis ordenado por
   la hora del próximo intento, no en memoria. Para tomar una entrega se le pone un "préstamo"
   (lease) de 10 s: si el proceso muere a mitad del intento, la entrega vuelve a estar disponible
   al vencer el préstamo.
4. **Aislamiento entre suscriptores**: cada intento corre en su propia tarea asíncrona, con un timeout
   de 3 s, un tope global de 50 intentos simultáneos y un tope de **5 por suscriptor**. Si un suscriptor
   ya tiene sus 5 lugares ocupados, sus otras entregas se postergan sin gastar intentos, así un
   suscriptor lento no puede llenar los 50 lugares aunque acumule muchas entregas.
5. **Firma**: `X-Signature: sha256=HMAC-SHA256(secret, X-Timestamp + "." + cuerpo)`. El secreto se
   genera al dar de alta la suscripción (32 bytes aleatorios) y se muestra una sola vez.

## Alternativas descartadas

| Alternativa | Por qué se descartó |
| --- | --- |
| Entrega "como máximo una vez" (un solo intento, sin reintentos) | Un corte de red de segundos haría perder eventos; el requisito R3 pide reintentos |
| "Exactamente una vez" | No existe con HTTP: si el suscriptor procesa y la respuesta se pierde, no hay forma de saberlo. Se logra el efecto con idempotencia (X-Event-Id) |
| Reintentar con colas de espera en RabbitMQ (una cola por nivel de espera con TTL y *dead-letter exchange* que vuelve a `notify.q`) | Funciona sin plugins, pero son 4 o 5 colas más que declarar y dar permisos; el número de intento viaja en cabeceras y consultar el estado de una entrega (R4) obliga igual a guardarla aparte. El *sorted set* da las esperas y el registro en un solo lugar |
| Una cola de RabbitMQ por suscriptor | Aísla bien, pero crear y borrar colas por API complica permisos y la limpieza; el *sorted set* resuelve el aislamiento con un solo consumidor |
| Guardar entregas en PostgreSQL | Funciona, pero agrega otra base; Redis con AOF ya se usa en S2 y alcanza para esta carga |
| Pausar a un suscriptor caído (*circuit breaker*) en vez de gastarle los 5 intentos en unos 15 s | Es lo mejor para caídas largas: las entregas esperarían sin fallar y saldrían solas al volver. Se descartó por tiempo; en su lugar hay un `redrive` manual. Es la primera mejora pendiente |

## Consecuencias

**Positivas**
- Una caída del suscriptor o un reinicio de notify-svc no hace perder entregas: quedan registradas
  con estado, intentos (también los anteriores a un redrive) y último código HTTP. La excepción es una
  caída de la máquina de Redis: el AOF se guarda a disco cada segundo (`everysec`) y el broker ya
  recibió el `ack`, así que se puede perder hasta un segundo de entregas recién creadas.
- Un suscriptor caído o lento no afecta a los demás.

**Negativas**
- **Duplicado posible**: si notify-svc muere justo después de que el suscriptor respondió 2xx y antes de
  guardar `delivered`, al volver reintenta y el suscriptor recibe el mismo evento dos veces. Por eso el
  suscriptor tiene que deduplicar por `X-Event-Id`. Es el costo de "al menos una vez".
- El secreto se guarda en Redis en claro, porque hace falta para firmar; quien lea Redis puede firmar
  mensajes. Se mitiga con la red interna y sin puertos de Redis publicados.
- `target_url` es libre: un usuario podría apuntar a servicios internos (SSRF). Fuera de alcance del
  examen; mitigación futura: lista de dominios permitidos o bloquear rangos privados.
- El orden de entrega entre eventos de un mismo suscriptor no está garantizado cuando hay reintentos.
- Un suscriptor que tarda más de 3 s recibe el mismo evento varias veces (se corta el intento y se
  reintenta aunque lo haya procesado). Es correcto con "al menos una vez", pero le exige deduplicar.
- La ventana de reintentos es corta: si el suscriptor está caído más de unos 15 s, sus entregas quedan
  `failed` y hay que hacer el `redrive` a mano (ver la alternativa del *circuit breaker*).
- No hay retención: las entregas, con su cuerpo, quedan en Redis indefinidamente. Hace falta borrar las
  terminadas después de un plazo (por ejemplo 7 días) antes de que Redis llegue a su límite de memoria.
- La API de suscripciones no tiene autenticación: cualquiera que llegue al gateway puede listar, dar de
  baja o reenviar suscripciones ajenas. Se resolvería con tokens por cliente (variante C).
- El límite por suscriptor está probado con 60 entregas atrasadas del suscriptor lento. Con más de
  unas 250 vencidas a la vez, el planificador (50 por vuelta, cada 0,2 s) puede demorar más de 1 s la
  entrega a otro suscriptor; se resolvería tomando las entregas de forma equitativa por suscriptor.
- La DLQ conserva los mensajes de entregas que después se recuperaron con redrive: sirve como
  registro de fallos, no como lista de pendientes (el estado real está en /deliveries).

