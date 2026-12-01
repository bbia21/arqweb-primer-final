"""Integra notify-svc al despliegue del TP II (VM). Es idempotente: se puede correr más de una vez.

Uso, desde la raíz del repo:  python3 examen/integrar.py
Modifica: compose de VM-2, gateway de VM-1, usuarios de RabbitMQ, up.sh, Prometheus, .env.example
y el Makefile de la raíz (incluye examen/examen.mk).
"""
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CNA = RAIZ / "cna"
cambios = []


def editar(ruta: Path, marca: str, funcion):
    texto = ruta.read_text()
    if marca in texto:
        print(f"  ya estaba: {ruta.relative_to(RAIZ)}")
        return
    nuevo = funcion(texto)
    if nuevo == texto:
        raise SystemExit(f"ERROR: no encontré dónde insertar en {ruta.relative_to(RAIZ)}")
    ruta.write_text(nuevo)
    cambios.append(str(ruta.relative_to(RAIZ)))
    print(f"  modificado: {ruta.relative_to(RAIZ)}")


COMPOSE_NOTIFY = '''
  # ---------- notify-svc: webhooks salientes firmados (Primer Final, variante B) ----------
  notify-db:
    image: redis:7.4-alpine
    restart: unless-stopped
    # AOF: los reintentos pendientes y el registro de entregas sobreviven a un reinicio (R4)
    command: ["redis-server", "--appendonly", "yes"]
    volumes:
      - notifydata:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10
    deploy:
      resources:
        limits:
          memory: 64M

  notify-svc:
    build: ../../services/notify-svc
    image: notify-svc:${IMAGE_TAG:-1.0.0}
    restart: unless-stopped
    environment:
      OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318   # trazas a Jaeger (stack obs)
      REDIS_URL: redis://notify-db:6379/0
      AMQP_URL: "amqp://${RABBIT_NOTIFY_USER:-notify}:${RABBIT_NOTIFY_PASSWORD}@rabbitmq:5672/"
      DECLARE_EXCHANGE: "false"
    ports:
      - "8006:8000"
    read_only: true
    tmpfs:
      - /tmp
    deploy: *small

  # Receptor de prueba para la evidencia EX-B-E1 (no es parte del producto)
  receptor:
    build: ../../../examen/receptor
    image: receptor-webhooks:${IMAGE_TAG:-1.0.0}
    restart: unless-stopped
    profiles: ["examen"]
    environment:
      RECEIVER_STATE: /data/estado.json   # lo recibido sobrevive a detener el receptor
    volumes:
      - receptordata:/data
    ports:
      - "9000:8080"
    deploy:
      resources:
        limits:
          memory: 96M
'''


def compose(t):
    i = t.find("\nvolumes:\n")
    if i < 0:
        return t
    t = t[:i] + "\n" + COMPOSE_NOTIFY.rstrip("\n") + "\n" + t[i:]
    return t.rstrip("\n") + "\n  notifydata:\n  receptordata:\n"


def gateway(t):
    linea = "upstream stats_svc"
    i = t.find(linea)
    if i < 0:
        return t
    fin = t.find("\n", i) + 1
    return t[:fin] + "upstream notify_svc  { server 192.168.56.11:8006; keepalive 8; }\n" + t[fin:]


def usuarios(t):
    nueva = ("# notify-svc: declara y lee notify.q, la enlaza a closet.events y publica en notify.dlq\n"
             "user \"${RABBIT_NOTIFY_USER:-notify}\" \"$RABBIT_NOTIFY_PASSWORD\" "
             "'^notify\\.(q|dlq)$' '^(notify\\.(q|dlq)|amq\\.default)$' '^(notify\\.q|closet\\.events)$'\n\n")
    return t.replace("ctl list_permissions", nueva + "ctl list_permissions", 1)


def upsh(t):
    t = t.replace('asegurar "$VM2/.env" RABBIT_STATS_PASSWORD "$(rand)"\n',
                  'asegurar "$VM2/.env" RABBIT_STATS_PASSWORD "$(rand)"\n'
                  'asegurar "$VM2/.env" RABBIT_NOTIFY_USER notify\n'
                  'asegurar "$VM2/.env" RABBIT_NOTIFY_PASSWORD "$(rand)"\n', 1)
    t = t.replace("build calendar-svc wear-stats-svc weather-svc", "build calendar-svc wear-stats-svc weather-svc notify-svc", 1)
    t = t.replace("printf '    S3  /v2/weather",
                  "printf '    B   /v2/subscriptions        -> %s\\n' \"$(api /v2/subscriptions)\"\nprintf '    S3  /v2/weather", 1)
    return t


def prometheus(t):
    bloque = ("  - job_name: notify-svc\n    dns_sd_configs:\n      - names: [notify-svc]\n"
              "        type: A\n        port: 8000\n        refresh_interval: 10s\n\n")
    return t.replace("  - job_name: event-bridge", bloque + "  - job_name: event-bridge", 1)


def envexample(t):
    return t.rstrip("\n") + "\n\n# notify-svc (Primer Final, variante B)\nRABBIT_NOTIFY_USER=notify\nRABBIT_NOTIFY_PASSWORD=\n"


print("Integrando notify-svc:")
editar(CNA / "deploy/vm2/docker-compose.yml", "notify-svc:", compose)
editar(CNA / "deploy/vm1/nginx/api-librecloset", "upstream notify_svc", gateway)
editar(CNA / "deploy/rabbitmq/init-users.sh", "RABBIT_NOTIFY_PASSWORD", usuarios)
editar(CNA / "deploy/up.sh", "RABBIT_NOTIFY_PASSWORD", upsh)
editar(CNA / "observability/prometheus/prometheus.yml", "job_name: notify-svc", prometheus)
editar(CNA / "deploy/vm2/.env.example", "RABBIT_NOTIFY_PASSWORD", envexample)

makefile = RAIZ / "Makefile"
if not makefile.exists():
    makefile.write_text("# Makefile de la raíz: objetivos del Primer Final (el del TP II está en cna/Makefile)\n"
                        "include examen/examen.mk\n")
    cambios.append("Makefile")
    print("  creado: Makefile")
else:
    editar(makefile, "examen/examen.mk", lambda t: t.rstrip("\n") + "\n\ninclude examen/examen.mk\n")

gitignore = RAIZ / ".gitignore"
texto = gitignore.read_text() if gitignore.exists() else ""
if "resultados/" not in texto:
    gitignore.write_text(texto.rstrip("\n") + ("\n" if texto else "") + "# Primer Final\nresultados/\nexamen/gateway/certs/\n")
    cambios.append(".gitignore")
    print("  modificado: .gitignore")

print(f"\nListo. Archivos tocados: {len(cambios)}")
