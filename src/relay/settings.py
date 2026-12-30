from typing import Annotated, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RELAY_", env_file=".env", extra="ignore")

    # Has a password in it, so it's a secret: printing the settings doesn't show it.
    database_url: SecretStr
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")
    max_event_bytes: int = Field(default=262_144, ge=1_024, le=10_485_760)

    # Seconds to wait after each failed try, so ten tries over about three days. The Standard
    # Webhooks example schedule.
    retry_delays: tuple[Annotated[float, Field(ge=0)], ...] = Field(
        default=(5, 300, 1_800, 7_200, 18_000, 36_000, 50_400, 72_000, 86_400), min_length=1
    )
    # A try is cut off after this, however slowly the receiver answers.
    send_timeout: float = Field(default=15, gt=0)
    # How long a worker may keep a delivery before it's taken to be dead.
    send_lease: float = Field(default=60, gt=0)
    # How long a delivery may wait in Redis before it's queued again.
    queue_lease: float = Field(default=120, gt=0)
    queue_limit: int = Field(default=1_000, ge=1)
    batch: int = Field(default=100, ge=1)
    poll_seconds: float = Field(default=0.5, gt=0)

    @property
    def max_attempts(self) -> int:
        return len(self.retry_delays) + 1

    @model_validator(mode="after")
    def _lease_outlives_the_try(self) -> Self:
        if self.send_lease < 2 * self.send_timeout:
            raise ValueError("send_lease must be at least twice send_timeout")
        return self

    @field_validator("database_url")
    @classmethod
    def _psycopg(cls, value: SecretStr) -> SecretStr:
        scheme, separator, rest = value.get_secret_value().partition("://")
        if not separator or scheme not in ("postgresql", "postgres", "postgresql+psycopg"):
            raise ValueError("must start with postgresql://")
        return SecretStr(f"postgresql+psycopg://{rest}")
