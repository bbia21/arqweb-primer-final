# Guía para la evidencia EX-B-E1 (VM)

Todas las capturas tienen que mostrar el prompt `admins@librecloset` o `admins@cna-node1`.
Se corre en **VM-1**, desde la raíz del repo (`~/arqweb-primer-final`).

## 0. Desplegar notify-svc y el receptor

```bash
cd ~/arqweb-primer-final
python3 examen/integrar.py
cd cna && make up && cd ..
docker --context cna-node1 compose -p vm2 -f cna/deploy/vm2/docker-compose.yml \
  --env-file cna/deploy/vm2/.env --profile examen up -d --build receptor
curl -sk https://api.librecloset.arqweb.test/v2/subscriptions ; echo
```

## 1. Medición (EX-B-E1-1 y EX-B-E1-2)

```bash
bash examen/e1.sh suscribir          # captura EX-B-E1-1: alta con id (tapá el secreto)
bash examen/e1.sh editar 10          # 10 ediciones en el monolito -> 10 eventos closet.outfit.updated
sleep 5
bash examen/e1.sh resumen            # captura EX-B-E1-2: 10 delivered, firma OK, latencia p50/p95
docker --context cna-node1 logs --tail 10 vm2-receptor-1   # opcional: firma verificada por el receptor
```

## 2. Escenario de falla (EX-B-E1-3 y EX-B-E1-4)

```bash
bash examen/e1.sh receptor-stop      # anotá la hora
bash examen/e1.sh editar 5           # 5 ediciones con el receptor caído
sleep 60                             # el receptor queda detenido 60 s
bash examen/e1.sh resumen            # captura EX-B-E1-3: las 5 con sus intentos (fallaron por conexión)
bash examen/e1.sh receptor-start
bash examen/e1.sh redrive            # reenvía las que se quedaron sin intentos
sleep 5
bash examen/e1.sh resumen            # captura EX-B-E1-4: las 15 delivered, con intentos y redrives
```

Con la política de 5 intentos (1+2+4+8 s), un receptor caído 60 s agota los reintentos: las entregas
pasan a `failed` y van a `notify.dlq`. Al volver, `redrive` las reenvía y quedan `delivered` sin duplicar
ninguna. Eso es lo que hay que explicar en el texto de la evidencia.

## 3. Métricas y logs (opcional, suma a R5)

```bash
curl -s http://192.168.56.11:8006/metrics | grep -E '^notify_(deliveries_total|delivery_latency_seconds_(count|sum))'
docker --context cna-node1 logs --tail 5 vm2-notify-svc-1
```

Guardá las capturas en `examen/evidencias/` como `EX-B-E1-1.png`, `EX-B-E1-2.png`, etc.
