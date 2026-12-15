"""Consolidated application settings for API, database, logging, and CORS."""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from functools import lru_cache
import ipaddress
import json
from pathlib import Path
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BeforeValidator, Field, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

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
DEFAULT_DEV_ALLOWED_HOSTS: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "testserver",
)
DEFAULT_HSTS_MAX_AGE_SECONDS = 31_536_000
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_DNS_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class Environment(str, Enum):
    """Runtime environment profile controlling safety validation defaults."""

    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


def _split_sequence_items(value: Any) -> list[str]:
    """Split comma-separated strings, JSON arrays, or sequences into stripped items."""

    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError("JSON configuration list must decode to a list.")
            items: Sequence[Any] = parsed
        else:
            items = raw.split(",")
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        items = value
    else:
        raise ValueError("Value must be a sequence or comma-separated string.")

    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("Each configured item must be a string.")
        cleaned = item.strip()
        if not cleaned:
            raise ValueError("Configured sequence items must not be empty.")
        result.append(cleaned)
    return result


def _parse_str_tuple(value: Any) -> tuple[str, ...]:
    """Parse comma-separated strings, JSON arrays, or sequences into stripped tuples."""

    normalized: list[str] = []
    for item in _split_sequence_items(value):
        cleaned = item.rstrip("/")
        if not cleaned:
            raise ValueError("Configured sequence items must not be empty.")
        normalized.append(cleaned)
    return tuple(normalized)


def _is_valid_dns_hostname(hostname: str) -> bool:
    """Validate an ASCII DNS hostname without ports or trailing/empty labels."""

    if not hostname or len(hostname) > 253:
        return False
    labels = hostname.split(".")
    if any(not _DNS_LABEL_PATTERN.fullmatch(label) for label in labels):
        return False
    # Disallow all-numeric TLDs so invalid IPv4 addresses (e.g. 999.0.0.1) fail closed.
    return not labels[-1].isdigit()


def _parse_allowed_hosts(value: Any) -> tuple[str, ...]:
    """Parse and validate Host header allowlist entries."""

    normalized: list[str] = []
    for item in _split_sequence_items(value):
        cleaned = item.lower()
        if (
            any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
            or "://" in cleaned
            or "/" in cleaned
            or "\\" in cleaned
            or "@" in cleaned
            or "?" in cleaned
            or "#" in cleaned
        ):
            raise ValueError(
                f"Invalid ALLOWED_HOSTS entry '{item}'. Expected bare hostname or IP without scheme, userinfo, or path."
            )
        if ":" in cleaned:
            raise ValueError(
                f"Invalid ALLOWED_HOSTS entry '{item}'. Ports and ':' delimiters are not supported in ALLOWED_HOSTS."
            )
        if cleaned == "*":
            canonical = cleaned
        elif "*" in cleaned:
            if (
                not cleaned.startswith("*.")
                or "*" in cleaned[1:]
                or not _is_valid_dns_hostname(cleaned[2:])
            ):
                raise ValueError(
                    f"Invalid wildcard ALLOWED_HOSTS entry '{item}'. Expected '*' or '*.example.com'."
                )
            canonical = cleaned
        else:
            try:
                canonical = str(ipaddress.IPv4Address(cleaned))
            except ValueError as exc:
                if not _is_valid_dns_hostname(cleaned):
                    raise ValueError(
                        f"Invalid ALLOWED_HOSTS entry '{item}'. Expected a valid DNS hostname or IPv4 address."
                    ) from exc
                canonical = cleaned
        if canonical not in normalized:
            normalized.append(canonical)
    return tuple(normalized)


def _parse_trusted_proxies(value: Any) -> tuple[str, ...]:
    """Parse and validate trusted reverse-proxy IPs and strict CIDR networks."""

    normalized: list[str] = []
    for item in _split_sequence_items(value):
        if item == "*":
            raise ValueError(
                "Wildcard '*' proxy trust is forbidden; configure explicit IP addresses or CIDRs."
            )
        try:
            if "/" in item:
                canonical = str(ipaddress.ip_network(item, strict=True))
            else:
                canonical = str(ipaddress.ip_address(item))
        except ValueError as exc:
            raise ValueError(
                f"Invalid TRUSTED_PROXIES entry '{item}'. Expected an IP address or strict CIDR network."
            ) from exc
        if canonical not in normalized:
            normalized.append(canonical)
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


def _normalize_lower_str(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    return value


def _validate_redis_url(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("redis_url must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("redis_url must not be empty or whitespace.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("redis_url must not contain whitespace or control characters.")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"redis", "rediss"}:
        raise ValueError("redis_url must use the 'redis://' or 'rediss://' scheme.")
    if not parsed.hostname:
        raise ValueError("redis_url must include a valid hostname.")
    return cleaned


def _validate_redis_key_prefix(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("redis_key_prefix must be a string.")
    cleaned = value.strip()
    if not cleaned or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        raise ValueError(
            "redis_key_prefix must be a non-empty string without whitespace or control characters."
        )
    return cleaned


CorsSequence = Annotated[tuple[str, ...], BeforeValidator(_parse_str_tuple)]
HostSequence = Annotated[
    tuple[str, ...], NoDecode, BeforeValidator(_parse_allowed_hosts)
]
ProxySequence = Annotated[
    tuple[str, ...], NoDecode, BeforeValidator(_parse_trusted_proxies)
]
LogLevelStr = Annotated[str, BeforeValidator(_validate_log_level)]
ApiPrefixStr = Annotated[str, BeforeValidator(_validate_api_prefix)]
DatabaseUrlStr = Annotated[str, BeforeValidator(_validate_database_url)]
RedisUrlStr = Annotated[str | None, BeforeValidator(_validate_redis_url)]
RedisKeyPrefixStr = Annotated[str, BeforeValidator(_validate_redis_key_prefix)]
RateLimitBackendLiteral = Annotated[
    Literal["memory", "redis"], BeforeValidator(_normalize_lower_str)
]
RateLimitFailureModeLiteral = Annotated[
    Literal["hybrid_fallback", "fail_closed", "fail_open"],
    BeforeValidator(_normalize_lower_str),
]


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
    cors_expose_headers: CorsSequence = (
        "X-Request-ID",
        "X-Process-Time-Ms",
        "Retry-After",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
    )

    allowed_hosts: HostSequence = Field(
        default=DEFAULT_DEV_ALLOWED_HOSTS,
        validation_alias=AliasChoices("ALLOWED_HOSTS", "allowed_hosts"),
    )
    trusted_proxies: ProxySequence = Field(
        default=(),
        validation_alias=AliasChoices("TRUSTED_PROXIES", "trusted_proxies"),
    )
    enable_proxy_headers: bool = Field(
        default=False,
        validation_alias=AliasChoices("ENABLE_PROXY_HEADERS", "enable_proxy_headers"),
    )
    enable_hsts: bool = Field(
        default=False,
        validation_alias=AliasChoices("ENABLE_HSTS", "enable_hsts"),
    )
    hsts_max_age_seconds: int = Field(
        default=DEFAULT_HSTS_MAX_AGE_SECONDS,
        ge=0,
        validation_alias=AliasChoices("HSTS_MAX_AGE_SECONDS", "hsts_max_age_seconds"),
    )

    enable_rate_limiting: bool = Field(
        default=False,
        validation_alias=AliasChoices("ENABLE_RATE_LIMITING", "enable_rate_limiting"),
    )
    rate_limit_backend: RateLimitBackendLiteral = Field(
        default="memory",
        validation_alias=AliasChoices("RATE_LIMIT_BACKEND", "rate_limit_backend"),
    )
    redis_url: RedisUrlStr = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices("REDIS_URL", "redis_url"),
    )
    redis_key_prefix: RedisKeyPrefixStr = Field(
        default="cricstatx:rl",
        validation_alias=AliasChoices("REDIS_KEY_PREFIX", "redis_key_prefix"),
    )
    redis_socket_timeout_seconds: float = Field(
        default=0.1,
        gt=0.0,
        le=5.0,
        validation_alias=AliasChoices(
            "REDIS_SOCKET_TIMEOUT_SECONDS", "redis_socket_timeout_seconds"
        ),
    )
    rate_limit_failure_mode: RateLimitFailureModeLiteral = Field(
        default="hybrid_fallback",
        validation_alias=AliasChoices(
            "RATE_LIMIT_FAILURE_MODE", "rate_limit_failure_mode"
        ),
    )
    rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=86_400,
        validation_alias=AliasChoices(
            "RATE_LIMIT_WINDOW_SECONDS", "rate_limit_window_seconds"
        ),
    )
    rate_limit_corpus_limit: int = Field(
        default=30,
        ge=1,
        le=100_000,
        validation_alias=AliasChoices(
            "RATE_LIMIT_CORPUS_LIMIT", "rate_limit_corpus_limit"
        ),
    )
    rate_limit_entity_limit: int = Field(
        default=60,
        ge=1,
        le=100_000,
        validation_alias=AliasChoices(
            "RATE_LIMIT_ENTITY_LIMIT", "rate_limit_entity_limit"
        ),
    )
    rate_limit_default_limit: int = Field(
        default=120,
        ge=1,
        le=100_000,
        validation_alias=AliasChoices(
            "RATE_LIMIT_DEFAULT_LIMIT", "rate_limit_default_limit"
        ),
    )
    rate_limit_readiness_limit: int = Field(
        default=120,
        ge=1,
        le=100_000,
        validation_alias=AliasChoices(
            "RATE_LIMIT_READINESS_LIMIT", "rate_limit_readiness_limit"
        ),
    )
    rate_limit_ipv6_prefix: int = Field(
        default=64,
        ge=1,
        le=128,
        validation_alias=AliasChoices(
            "RATE_LIMIT_IPV6_PREFIX", "rate_limit_ipv6_prefix"
        ),
    )
    rate_limit_cb_failure_threshold: int = Field(
        default=3,
        ge=1,
        le=100,
        validation_alias=AliasChoices(
            "RATE_LIMIT_CB_FAILURE_THRESHOLD", "rate_limit_cb_failure_threshold"
        ),
    )
    rate_limit_cb_recovery_seconds: float = Field(
        default=15.0,
        gt=0.0,
        le=3600.0,
        validation_alias=AliasChoices(
            "RATE_LIMIT_CB_RECOVERY_SECONDS", "rate_limit_cb_recovery_seconds"
        ),
    )
    rate_limit_fallback_ratio: float = Field(
        default=0.25,
        gt=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "RATE_LIMIT_FALLBACK_RATIO", "rate_limit_fallback_ratio"
        ),
    )
    rate_limit_memory_max_keys: int = Field(
        default=10_000,
        ge=1,
        le=1_000_000,
        validation_alias=AliasChoices(
            "RATE_LIMIT_MEMORY_MAX_KEYS", "rate_limit_memory_max_keys"
        ),
    )
    rate_limit_memory_key_ttl_seconds: int = Field(
        default=300,
        ge=1,
        le=86_400,
        validation_alias=AliasChoices(
            "RATE_LIMIT_MEMORY_KEY_TTL_SECONDS", "rate_limit_memory_key_ttl_seconds"
        ),
    )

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

        if not self.allowed_hosts:
            raise ValueError("ALLOWED_HOSTS must contain at least one allowed host.")

        if self.enable_proxy_headers and not self.trusted_proxies:
            raise ValueError(
                "ENABLE_PROXY_HEADERS=True requires at least one validated IP or CIDR in TRUSTED_PROXIES."
            )

        if self.enable_hsts and self.hsts_max_age_seconds <= 0:
            raise ValueError(
                "ENABLE_HSTS=True requires HSTS_MAX_AGE_SECONDS to be greater than 0."
            )

        if self.rate_limit_backend == "redis" and self.redis_url is None:
            raise ValueError("RATE_LIMIT_BACKEND='redis' requires REDIS_URL.")

        if self.is_production:
            if (
                "database_url" not in self.model_fields_set
                or self.database_url == DEFAULT_DEV_DATABASE_URL
            ):
                raise ValueError(
                    "Production environment requires an explicit non-default DATABASE_URL."
                )
            if "allowed_hosts" not in self.model_fields_set:
                raise ValueError(
                    "Production environment requires explicit ALLOWED_HOSTS."
                )
            if any("*" in host for host in self.allowed_hosts):
                raise ValueError(
                    "Wildcard hosts ('*' or '*.domain') are forbidden in ALLOWED_HOSTS in production."
                )
            if "cors_origins" not in self.model_fields_set:
                object.__setattr__(self, "cors_origins", ())
            if "*" in self.cors_origins:
                raise ValueError(
                    "Wildcard '*' CORS origins are forbidden in production."
                )
            if self.db_echo:
                raise ValueError("db_echo must remain False in production.")
            if not self.enable_rate_limiting:
                raise ValueError(
                    "Production environment requires ENABLE_RATE_LIMITING=True."
                )
            if self.rate_limit_backend != "redis":
                raise ValueError(
                    "Production environment requires RATE_LIMIT_BACKEND='redis' (memory-only limiting is forbidden)."
                )
            if self.redis_url is None:
                raise ValueError(
                    "Production environment requires an explicit valid REDIS_URL."
                )
            if self.rate_limit_failure_mode == "fail_open":
                raise ValueError(
                    "Production environment forbids RATE_LIMIT_FAILURE_MODE='fail_open'."
                )

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached application settings singleton."""

    return Settings()


settings = get_settings()
