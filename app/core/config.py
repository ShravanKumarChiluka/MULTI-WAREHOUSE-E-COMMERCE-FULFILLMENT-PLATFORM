from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Rockfort Fulfillment Platform"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://fulfillment:fulfillment@postgres:5432/fulfillment"
    alembic_database_url: str | None = None
    jwt_secret: str = "change-me-in-local-env-only"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    rabbitmq_url: str = "amqp://fulfillment:fulfillment@rabbitmq:5672/"
    redis_url: str = "redis://redis:6379/0"
    rabbitmq_exchange: str = "fulfillment.events"
    rabbitmq_queue: str = "fulfillment.worker.orders"
    rabbitmq_retry_queue: str = "fulfillment.worker.orders.retry"
    rabbitmq_retry_exchange: str = "fulfillment.events.retry"
    rabbitmq_dlq: str = "fulfillment.worker.orders.dlq"
    rabbitmq_dlx: str = "fulfillment.events.dlx"
    outbox_poll_interval_seconds: float = 0.5
    outbox_batch_size: int = 50
    worker_max_attempts: int = 3
    worker_retry_delay_ms: int = 250
    webhook_hmac_secret: str = "replace-with-local-webhook-hmac-secret"
    reservation_ttl_seconds: int = 900
    expiry_poll_interval_seconds: float = 5.0

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def sync_database_url(self) -> str:
        url = self.alembic_database_url or self.database_url
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
