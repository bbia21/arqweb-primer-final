#!/usr/bin/env bash
# Procedimiento de la evidencia EX-B-E1 en la VM. Se corre en VM-1, desde la raíz del repo.
#   bash examen/e1.sh suscribir            da de baja suscripciones anteriores del receptor, limpia lo
#                                          recibido y crea la suscripción a closet.outfit.updated
#   bash examen/e1.sh editar 10            edita 10 outfits distintos en la base del monolito (10 eventos)
#   bash examen/e1.sh resumen              tabla de entregas: estado, intentos, redrives, código, latencia y firma
#   bash examen/e1.sh caida 60 5           detiene el receptor 60 s, edita 5 outfits mientras está caído
#                                          y lo vuelve a levantar, con la hora de cada paso
#   bash examen/e1.sh dlq                  mensajes en la cola notify.dlq
#   bash examen/e1.sh redrive              reenvía las entregas que fallaron mientras el receptor estaba caído
#   bash examen/e1.sh receptor-stop|start  detiene / levanta el receptor a mano
set -euo pipefail
API=https://api.librecloset.arqweb.test
RX=http://192.168.56.11:9000
N2=(docker --context cna-node1)
SUB=/tmp/e1-suscripcion.json        # contiene el secreto: fuera del repo
cmd="${1:-}"

sub_id() { python3 -c "import json;print(json.load(open('$SUB'))['id'])"; }

editar() {
  local n="$1"
  local ids
  ids=($(docker exec closet-postgres psql -U closet -d closet -tAc "SELECT id FROM outfit ORDER BY id"))
  [ "${#ids[@]}" -gt 0 ] || { echo "no hay outfits en el monolito"; exit 1; }
  # Recorre los outfits a partir del siguiente al último editado, así cada edición cae en otro outfit
  local desde=0
  [ -f /tmp/e1-ultimo ] && desde=$(cat /tmp/e1-ultimo)
  [ "$(( desde + n ))" -le "${#ids[@]}" ] || echo "aviso: hay ${#ids[@]} outfits, algunos se van a repetir"
  for i in $(seq 1 "$n"); do
    local pos=$(( (desde + i - 1) % ${#ids[@]} ))
    local id=${ids[$pos]}
    docker exec closet-postgres psql -U closet -d closet -tAqc \
      "UPDATE outfit SET name = regexp_replace(name, ' \[e1-[0-9-]+\]$', '') || ' [e1-$(date +%s)-$i]' WHERE id = $id"
    echo "$(date +%T) editado outfit $id"
    echo $(( pos + 1 )) > /tmp/e1-ultimo
    sleep 0.3
  done
}

dlq_count() {
  "${N2[@]}" exec vm2-rabbitmq-1 rabbitmqctl list_queues -q name messages 2>/dev/null | awk '$1=="notify.dlq"{print $2}'
}

case "$cmd" in
  suscribir)
    # Suscripciones anteriores al mismo receptor: se dan de baja para no recibir entregas duplicadas
    curl -sk "$API/v2/subscriptions" | python3 -c "
import json,sys
for s in json.load(sys.stdin)['subscriptions']:
    if s['target_url'].endswith('/hooks/e1'): print(s['id'])" | while read -r old; do
      curl -sk -X DELETE "$API/v2/subscriptions/$old" >/dev/null && echo "baja de la suscripción anterior $old"
    done
    curl -s -X DELETE "$RX/_requests/e1" >/dev/null
    rm -f /tmp/e1-ultimo
    curl -sk -X POST "$API/v2/subscriptions" -H 'Content-Type: application/json' \
      -d '{"target_url":"http://receptor:8080/hooks/e1","events":["closet.outfit.updated"]}' > "$SUB"
    echo "suscripción: $(sub_id)"
    SECRET=$(python3 -c "import json;print(json.load(open('$SUB'))['secret'])")
    curl -s -X POST "$RX/_control/e1" -H 'Content-Type: application/json' -d "{\"secret\":\"$SECRET\"}" >/dev/null
    echo "el receptor ya conoce el secreto y verifica cada firma"
    ;;
  editar)
    editar "${2:-10}"
    ;;
  caida)
    seg="${2:-60}"; n="${3:-5}"
    inicio=$(date +%s)
    "${N2[@]}" stop vm2-receptor-1 >/dev/null && echo "$(date +%T) receptor detenido"
    editar "$n"
    resto=$(( seg - ($(date +%s) - inicio) ))
    [ "$resto" -gt 0 ] && { echo "esperando ${resto} s con el receptor caído..."; sleep "$resto"; }
    "${N2[@]}" start vm2-receptor-1 >/dev/null && echo "$(date +%T) receptor levantado"
    echo "receptor caído durante $(( $(date +%s) - inicio )) s"
    ;;
  resumen)
    id=$(sub_id)
    curl -sk "$API/v2/subscriptions/$id/deliveries" > /tmp/e1-entregas.json
    curl -s --max-time 3 "$RX/_requests/e1" > /tmp/e1-recibidas.json || echo '{"requests":[]}' > /tmp/e1-recibidas.json
    python3 - <<'PY'
import json, statistics
ent = json.load(open("/tmp/e1-entregas.json"))["deliveries"]
rec = json.load(open("/tmp/e1-recibidas.json"))["requests"]
firma, exitos = {}, {}
for r in rec:
    firma.setdefault(r["event_id"], []).append(r["signature_valid"])
    if 200 <= r["status_returned"] < 300:
        exitos[r["event_id"]] = exitos.get(r["event_id"], 0) + 1
print(f"{'event_id':38} {'estado':10} {'int.':>4} {'redrive':>7} {'HTTP':>4} {'latencia ms':>12}  firma  recibido 2xx")
lat = []
for d in sorted(ent, key=lambda x: x["created_at"] or 0):
    l = d["latency_seconds"]
    if l is not None:
        lat.append(l * 1000)
    f = firma.get(d["event_id"], [])
    estado_firma = "OK" if f and all(f) else ("INVÁLIDA" if f else "-")
    total = d.get("total_attempts", d["attempts"])
    print(f"{d['event_id']:38} {d['status']:10} {total:>4} {d.get('redrives', 0):>7} "
          f"{str(d['last_status_code'] or '-'):>4} {(f'{l*1000:.0f}' if l is not None else '-'):>12}  "
          f"{estado_firma:5}  {exitos.get(d['event_id'], 0):>3}")
print(f"\nentregas: {len(ent)}  delivered: {sum(d['status']=='delivered' for d in ent)}  "
      f"failed: {sum(d['status']=='failed' for d in ent)}  pendientes: {sum(d['status']=='pending' for d in ent)}  "
      f"duplicados en el receptor: {sum(1 for v in exitos.values() if v > 1)}")
if lat:
    lat.sort()
    p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))]
    print(f"latencia ms  p50: {statistics.median(lat):.0f}  p95: {p95:.0f}  máx: {max(lat):.0f}")
print("int. = intentos totales (incluye los anteriores a un redrive)")
PY
    ;;
  dlq)
    echo "mensajes en notify.dlq: $(dlq_count)"
    ;;
  receptor-stop)  "${N2[@]}" stop vm2-receptor-1 && echo "$(date +%T) receptor detenido" ;;
  receptor-start) "${N2[@]}" start vm2-receptor-1 && echo "$(date +%T) receptor levantado" ;;
  redrive)
    curl -sk -X POST "$API/v2/subscriptions/$(sub_id)/redrive"; echo
    echo "$(date +%T) redrive pedido"
    ;;
  *) sed -n '2,12p' "$0"; exit 1 ;;
esac
