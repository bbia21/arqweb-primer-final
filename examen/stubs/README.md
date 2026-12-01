# Stubs

La variante B no necesita un stub del monolito: notify-svc solo consume eventos del broker.
En el CI los eventos se publican directamente en `closet.events`, con el mismo sobre que produce el
event-bridge (ver `examen/e2e/test_e2e.py`, función `publish`). El receptor falso de webhooks está en
`examen/receptor/`.
