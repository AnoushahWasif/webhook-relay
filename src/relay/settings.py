from ipaddress import IPv4Network, IPv6Network
from typing import Annotated, Any, Self

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RELAY_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,  # a mistyped password or key would end up in the logs
    )

    # Has a password in it, so it's a secret: printing the settings doesn't show it.
    database_url: SecretStr
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")
    # Encrypts the endpoints' signing secrets. Kept out of the database on purpose.
    secret_key: SecretStr
    # Networks requests may go to even though they aren't public, separated by commas. For local
    # receivers: everyone with an account can reach what is listed here.
    allowed_networks: Annotated[tuple[IPv4Network | IPv6Network, ...], NoDecode] = ()
    max_event_bytes: int = Field(default=262_144, ge=1_024, le=10_485_760)

    # Requests per second for each account and API process, and how many may come at once.
    request_rate: float = Field(default=50, gt=0)
    request_burst: int = Field(default=100, ge=1)
    # Every event is sent to each of them.
    max_endpoints: int = Field(default=20, ge=1)

    # Seconds to wait after each failed try, so ten tries over about three days. The Standard
    # Webhooks example schedule.
    retry_delays: tuple[Annotated[float, Field(ge=0)], ...] = Field(
        default=(5, 300, 1_800, 7_200, 18_000, 36_000, 50_400, 72_000, 86_400), min_length=1
    )
    # An endpoint is turned off when nothing has arrived for this long. Five days.
    turn_off_after: float = Field(default=432_000, gt=0)
    # A try is cut off after this, however slowly the receiver answers.
    send_timeout: float = Field(default=15, gt=0)
    # How long a worker may keep a delivery before it's taken to be dead.
    send_lease: float = Field(default=60, gt=0)
    # How long a delivery may wait in Redis before it's queued again.
    queue_lease: float = Field(default=120, gt=0)
    queue_limit: int = Field(default=1_000, ge=1)
    batch: int = Field(default=100, ge=1)
    poll_seconds: float = Field(default=0.1, gt=0)

    # How many deliveries one endpoint, and one account, may have handed out at a time. With more
    # workers than account_limit, an account whose receivers all hang can't hold up the others.
    endpoint_limit: int = Field(default=4, ge=1)
    account_limit: int = Field(default=8, ge=1)

    @property
    def max_attempts(self) -> int:
        return len(self.retry_delays) + 1

    @model_validator(mode="after")
    def _lease_outlives_the_try(self) -> Self:
        if self.send_lease < 2 * self.send_timeout:
            raise ValueError("send_lease must be at least twice send_timeout")
        return self

    @field_validator("allowed_networks", mode="before")
    @classmethod
    def _split(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("secret_key")
    @classmethod
    def _usable(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value())
        except ValueError:
            raise ValueError("must be 32 random bytes in URL-safe base64") from None
        return value

    @field_validator("database_url")
    @classmethod
    def _psycopg(cls, value: SecretStr) -> SecretStr:
        scheme, separator, rest = value.get_secret_value().partition("://")
        if not separator or scheme not in ("postgresql", "postgres", "postgresql+psycopg"):
            raise ValueError("must start with postgresql://")
        return SecretStr(f"postgresql+psycopg://{rest}")
