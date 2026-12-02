"""Configuración de notify-svc, solo por variables de entorno (Twelve-Factor, factor III)."""
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    service_name: str = "notify-svc"
    redis_url: str = "redis://notify-db:6379/0"
    amqp_url: str = "amqp://notify:notify@rabbitmq:5672/"
    exchange: str = "closet.events"
    queue: str = "notify.q"
    # Claves de ruteo que se escuchan (separadas por coma): todos los eventos de la plataforma
    binding_keys: str = "closet.#,stats.#"
    dlq: str = "notify.dlq"
    # En la VM el exchange lo crea setup-topology (el usuario notify no puede declararlo);
    # en el CI no hay event-bridge, así que notify-svc lo declara.
    declare_exchange: bool = False

    # Política de entrega (ADR-011)
    attempt_timeout_seconds: float = 3.0
    backoff_seconds: str = "1,2,4,8,16"
    max_attempts: int = 5
    # Si notify-svc muere a mitad de un intento, la entrega vuelve a estar disponible
    # cuando vence este plazo (mayor que el timeout de un intento).
    lease_seconds: float = 10.0
    scheduler_interval_seconds: float = 0.2
    max_concurrency: int = 50
    # Intentos simultáneos por suscriptor: uno lento no puede ocupar todo max_concurrency (R3)
    max_per_subscriber: int = 5

    @property
    def backoff(self) -> list[float]:
        return [float(x) for x in self.backoff_seconds.split(",") if x.strip()]

    @property
    def bindings(self) -> list[str]:
        return [x.strip() for x in self.binding_keys.split(",") if x.strip()]


settings = Settings()
