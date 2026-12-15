"""Consolidated application settings for API, database, logging, and CORS."""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Any

from pydantic import AliasChoices, BeforeValidator, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[3]
DEFAULT_DEV_DATABASE_URL = (
    "postgresql+psycopg://postgres:postgres@localhost:5432/cricstatx"
)
DEFAULT_DEV_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class Environment(str, Enum):
    """Runtime environment profile controlling safety validation defaults."""

    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


def _parse_str_tuple(value: Any) -> tuple[str, ...]:
    """Parse comma-separated strings, JSON arrays, or sequences into stripped tuples."""

    if value is None:
        return ()
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return ()
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError("JSON origin list must decode to a list.")
            items: Sequence[Any] = parsed
        else:
            items = raw.split(",")
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        items = value
    else:
        raise ValueError("Value must be a sequence or comma-separated string.")

    normalized: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("Each configured item must be a string.")
        cleaned = item.strip().rstrip("/")
        if not cleaned:
            raise ValueError("Configured sequence items must not be empty.")
        normalized.append(cleaned)
    return tuple(normalized)


def _validate_log_level(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("log_level must be a string.")
    normalized = value.strip().upper()
    if normalized not in VALID_LOG_LEVELS:
        raise ValueError(
            f"Unsupported log_level '{value}'. Expected one of {sorted(VALID_LOG_LEVELS)}."
        )
    return normalized


def _validate_api_prefix(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("api_v1_prefix must be a string.")
    cleaned = value.strip().rstrip("/")
    if not cleaned or not cleaned.startswith("/"):
        raise ValueError("api_v1_prefix must start with '/' and not be empty.")
    return cleaned


def _validate_database_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("database_url must be a non-empty connection string.")
    return value.strip()


CorsSequence = Annotated[tuple[str, ...], BeforeValidator(_parse_str_tuple)]
LogLevelStr = Annotated[str, BeforeValidator(_validate_log_level)]
ApiPrefixStr = Annotated[str, BeforeValidator(_validate_api_prefix)]
DatabaseUrlStr = Annotated[str, BeforeValidator(_validate_database_url)]


class Settings(BaseSettings):
    """
    Application configuration loaded from environment variables and root ``.env``.

    Supports both ``DATABASE_URL`` (used by Alembic) and ``database_url``
    (used by database/ETL configuration) without importing database engines at
    configuration load time.
    """

    app_name: str = "CricStatX API"
    app_description: str = (
        "Read-only cricket analytics and intelligence API (version v1). "
        "API version v1 is independent of analytics `calculation_version` and "
        "`ruleset_version` provenance attributes. Analytics metrics expose explicit "
        "`exact`, `estimated`, or `withheld` quality descriptors and fail closed on "
        "unknown competition rulesets rather than substituting unverified defaults."
    )
    app_version: str = "0.1.0"
    api_v1_prefix: ApiPrefixStr = "/api/v1"

    environment: Environment = Field(
        default=Environment.DEVELOPMENT,
        validation_alias=AliasChoices(
            "ENVIRONMENT", "APP_ENV", "CRICSTATX_ENV", "environment"
        ),
    )

    database_url: DatabaseUrlStr = Field(
        default=DEFAULT_DEV_DATABASE_URL,
        repr=False,
        validation_alias=AliasChoices("DATABASE_URL", "database_url"),
    )
    db_pool_pre_ping: bool = True
    db_echo: bool = False
    db_statement_timeout_ms: int = Field(
        default=15_000,
        ge=0,
        le=300_000,
        description=(
            "PostgreSQL transaction-scoped statement timeout (`SET LOCAL statement_timeout`) "
            "in milliseconds applied to API read transactions (0 disables)."
        ),
    )

    # Server/deployment timeout configuration knob; synchronous SQLAlchemy DB-driver
    # worker threads are bounded at the database layer via `db_statement_timeout_ms`
    # rather than forcibly interrupted at the ASGI middleware layer.
    request_timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    log_level: LogLevelStr = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL", "log_level"),
    )
    log_json: bool = Field(
        default=True,
        validation_alias=AliasChoices("LOG_JSON", "log_json"),
    )

    cors_origins: CorsSequence = Field(
        default=DEFAULT_DEV_CORS_ORIGINS,
        validation_alias=AliasChoices("CORS_ORIGINS", "cors_origins"),
    )
    cors_allow_credentials: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "CORS_ALLOW_CREDENTIALS", "cors_allow_credentials"
        ),
    )
    cors_allow_methods: CorsSequence = ("GET", "HEAD", "OPTIONS")
    cors_allow_headers: CorsSequence = ("Accept", "Content-Type", "X-Request-ID")
    cors_expose_headers: CorsSequence = ("X-Request-ID", "X-Process-Time-Ms")

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @property
    def DATABASE_URL(self) -> str:
        """Backward-compatible uppercase alias for Alembic and CLI callers."""
        return self.database_url

    @property
    def is_production(self) -> bool:
        return self.environment == Environment.PRODUCTION

    @model_validator(mode="after")
    def _validate_environment_and_cors(self) -> Settings:
        for origin in self.cors_origins:
            if origin != "*" and not (
                origin.startswith("http://") or origin.startswith("https://")
            ):
                raise ValueError(
                    f"CORS origin '{origin}' must start with 'http://' or 'https://'."
                )

        if self.cors_allow_credentials:
            if "*" in self.cors_origins:
                raise ValueError(
                    "Wildcard '*' in cors_origins cannot be combined with cors_allow_credentials=True."
                )
            if "*" in self.cors_allow_methods or "*" in self.cors_allow_headers:
                raise ValueError(
                    "Wildcard '*' methods or headers cannot be combined with cors_allow_credentials=True."
                )

        if self.is_production:
            if (
                "database_url" not in self.model_fields_set
                or self.database_url == DEFAULT_DEV_DATABASE_URL
            ):
                raise ValueError(
                    "Production environment requires an explicit non-default DATABASE_URL."
                )
            if "cors_origins" not in self.model_fields_set:
                object.__setattr__(self, "cors_origins", ())
            if "*" in self.cors_origins:
                raise ValueError(
                    "Wildcard '*' CORS origins are forbidden in production."
                )
            if self.db_echo:
                raise ValueError("db_echo must remain False in production.")

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached application settings singleton."""

    return Settings()


settings = get_settings()
