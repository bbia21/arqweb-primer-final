#!/usr/bin/env bash
# make examen-e2e: levanta el entorno del CI, corre T1–T4 y R5, y escribe resultados/verificacion.json.
# Termina con código 0 solo si todas las pruebas pasan.
set -u
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
cd "$RAIZ"
mkdir -p resultados
COMPOSE=(docker compose -f examen/compose.e2e.yml -p examen)

# Certificado autofirmado para el gateway del CI (no se versiona)
if [ ! -f examen/gateway/certs/tls.crt ]; then
  mkdir -p examen/gateway/certs
  openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj "/CN=api.librecloset.arqweb.test" \
    -addext "subjectAltName=DNS:api.librecloset.arqweb.test,DNS:localhost" \
    -keyout examen/gateway/certs/tls.key -out examen/gateway/certs/tls.crt 2>/dev/null
  chmod 644 examen/gateway/certs/tls.key
fi

echo "==> Levantando el entorno e2e"
if ! "${COMPOSE[@]}" up -d --build --wait --wait-timeout 180; then
  "${COMPOSE[@]}" ps
  "${COMPOSE[@]}" logs --no-color > resultados/logs-e2e.txt 2>&1
  python3 -c 'import json;print(json.dumps([{"id":f"R{i}","resultado":"falla","detalle":"el entorno e2e no levantó"} for i in range(1,6)],indent=2))' > resultados/verificacion.json
  "${COMPOSE[@]}" down -v
  exit 1
fi

echo "==> Pruebas T1–T4 y R5"
python -m pytest examen/e2e -v -p no:cacheprovider --junitxml=resultados/junit-e2e.xml
rc=$?

python examen/e2e/a_verificacion.py resultados/junit-e2e.xml > resultados/verificacion.json || true
cat resultados/verificacion.json
"${COMPOSE[@]}" logs --no-color > resultados/logs-e2e.txt 2>&1
"${COMPOSE[@]}" down -v
exit $rc
