#!/usr/bin/env bash
# Ayuda para la evidencia EX-B-E1 en la VM. Se corre en VM-1, desde la raíz del repo.
#   bash examen/e1.sh suscribir            crea la suscripción del receptor a closet.outfit.updated
#   bash examen/e1.sh editar 10            edita 10 outfits en la base del monolito (10 eventos)
#   bash examen/e1.sh resumen              tabla de entregas: estado, intentos, código, latencia y firma
#   bash examen/e1.sh receptor-stop|start  detiene / vuelve a levantar el receptor
#   bash examen/e1.sh redrive              reenvía las entregas que fallaron mientras el receptor estaba caído
set -euo pipefail
API=https://api.librecloset.arqweb.test
RX=http://192.168.56.11:9000
N2=(docker --context cna-node1)
SUB=/tmp/e1-suscripcion.json        # contiene el secreto: fuera del repo
cmd="${1:-}"

case "$cmd" in
  suscribir)
    curl -sk -X POST "$API/v2/subscriptions" -H 'Content-Type: application/json' \
      -d '{"target_url":"http://receptor:8080/hooks/e1","events":["closet.outfit.updated"]}' > "$SUB"
    python3 -c "import json;d=json.load(open('$SUB'));print('suscripción:', d['id'])"
    SECRET=$(python3 -c "import json;print(json.load(open('$SUB'))['secret'])")
    curl -s -X POST "$RX/_control/e1" -H 'Content-Type: application/json' -d "{\"secret\":\"$SECRET\"}" >/dev/null
    echo "el receptor ya conoce el secreto y verifica cada firma"
    ;;
  editar)
    n="${2:-10}"
    ids=($(docker exec closet-postgres psql -U closet -d closet -tAc "SELECT id FROM outfit ORDER BY id"))
    [ "${#ids[@]}" -gt 0 ] || { echo "no hay outfits en el monolito"; exit 1; }
    for i in $(seq 1 "$n"); do
      id=${ids[$(( (i - 1) % ${#ids[@]} ))]}
      docker exec closet-postgres psql -U closet -d closet -tAqc \
        "UPDATE outfit SET name = regexp_replace(name, ' \[e1-[0-9]+\]$', '') || ' [e1-$(date +%s)-$i]' WHERE id = $id"
      echo "$(date +%T) editado outfit $id"
      sleep 0.3
    done
    ;;
  resumen)
    id=$(python3 -c "import json;print(json.load(open('$SUB'))['id'])")
    curl -sk "$API/v2/subscriptions/$id/deliveries" > /tmp/e1-entregas.json
    curl -s --max-time 3 "$RX/_requests/e1" > /tmp/e1-recibidas.json || echo '{"requests":[]}' > /tmp/e1-recibidas.json
    python3 - <<'PY'
import json, statistics
ent = json.load(open("/tmp/e1-entregas.json"))["deliveries"]
rec = json.load(open("/tmp/e1-recibidas.json"))["requests"]
firma = {}
for r in rec:
    firma.setdefault(r["event_id"], []).append(r["signature_valid"])
print(f"{'event_id':38} {'estado':10} {'int.':>4} {'HTTP':>4} {'latencia ms':>12}  firma")
lat = []
for d in sorted(ent, key=lambda x: x["created_at"] or 0):
    l = d["latency_seconds"]
    if l is not None:
        lat.append(l * 1000)
    f = firma.get(d["event_id"], [])
    estado_firma = "OK" if f and all(f) else ("INVÁLIDA" if f else "-")
    print(f"{d['event_id']:38} {d['status']:10} {d['attempts']:>4} {str(d['last_status_code'] or '-'):>4} "
          f"{(f'{l*1000:.0f}' if l is not None else '-'):>12}  {estado_firma}")
print(f"\nentregas: {len(ent)}  delivered: {sum(d['status']=='delivered' for d in ent)}  "
      f"failed: {sum(d['status']=='failed' for d in ent)}  pendientes: {sum(d['status']=='pending' for d in ent)}")
if lat:
    lat.sort()
    p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))]
    print(f"latencia ms  p50: {statistics.median(lat):.0f}  p95: {p95:.0f}  máx: {max(lat):.0f}")
PY
    ;;
  receptor-stop)  "${N2[@]}" stop vm2-receptor-1 && echo "$(date +%T) receptor detenido" ;;
  receptor-start) "${N2[@]}" start vm2-receptor-1 && echo "$(date +%T) receptor levantado" ;;
  redrive)
    id=$(python3 -c "import json;print(json.load(open('$SUB'))['id'])")
    curl -sk -X POST "$API/v2/subscriptions/$id/redrive"; echo
    ;;
  *) sed -n '2,8p' "$0"; exit 1 ;;
esac
