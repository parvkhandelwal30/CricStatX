from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import unquote, urlsplit

import anyio
from fastapi import Depends, Query, Request
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
import uvicorn.config
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
import yaml

from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.api.errors import InvalidAnalyticsScopeError, ResourceNotFoundError
from app.api.middleware import DEFAULT_PERMISSIONS_POLICY, resolve_request_id
from app.core.database import (
    ReadOnlyDatabaseViolationError,
    enforce_readonly_transaction,
)
from app.core.logging import API_LOGGER_NAME, configure_logging, sanitize_log_text
from app.core.rate_limit import (
    TOKEN_BUCKET_LUA_SCRIPT,
    CircuitBreakingRateLimiter,
    CircuitState,
    InMemoryRateLimiterBackend,
    RateLimitBackendUnavailableError,
    RateLimitDecision,
    RateLimitTier,
    RedisRateLimiterBackend,
    RouteRateLimitClassifier,
    extract_client_identity,
)
from app.core.settings import DEFAULT_DEV_DATABASE_URL, Environment, Settings
from app.database.base import Base
from app.database.config import DatabaseSettings
from app.database.models.league import League
from app.main import create_app
from app.schemas.analytics.v1.common import ErrorResponse


@dataclass(frozen=True)
class _ASGIResponse:
    status_code: int
    headers: dict[str, str]
    raw_headers: list[tuple[str, str]]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def json(self) -> object:
        return json.loads(self.text)


class _CaseInsensitiveHeaders(dict):
    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        super().__init__()
        self._lower_map: dict[str, str] = {}
        for key, value in pairs:
            self[key] = value
            self._lower_map[key.lower()] = value

    def get(self, key: str, default: str | None = None) -> str | None:  # type: ignore[override]
        return self._lower_map.get(key.lower(), default)

    def __getitem__(self, key: str) -> str:
        if key.lower() in self._lower_map:
            return self._lower_map[key.lower()]
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            return key.lower() in self._lower_map
        return False


class _ASGITestClient:
    """
    Minimal anyio-backed ASGI 3 client avoiding external TestClient optional
    dependencies (``httpx``/``httpx2``) while exercising real FastAPI routing,
    middleware, CORS, exception handlers, and lifespan hooks.
    """

    def __init__(self, app: object) -> None:
        self.app = app

    def __enter__(self) -> _ASGITestClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        client: tuple[str, int] = ("127.0.0.1", 50000),
        scheme: str = "http",
        include_default_host: bool = True,
    ) -> _ASGIResponse:
        return self.request(
            "GET",
            url,
            headers=headers,
            client=client,
            scheme=scheme,
            include_default_host=include_default_host,
        )

    def options(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        client: tuple[str, int] = ("127.0.0.1", 50000),
        scheme: str = "http",
    ) -> _ASGIResponse:
        return self.request(
            "OPTIONS", url, headers=headers, client=client, scheme=scheme
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        client: tuple[str, int] = ("127.0.0.1", 50000),
        scheme: str = "http",
        include_default_host: bool = True,
    ) -> _ASGIResponse:
        parsed = urlsplit(url)
        raw_headers: list[tuple[bytes, bytes]] = []
        has_host_header = bool(
            headers and any(k.lower() == "host" for k in headers.keys())
        )
        if include_default_host and not has_host_header:
            raw_headers.append((b"host", b"testserver"))
        if headers:
            for k, v in headers.items():
                raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))

        decoded_path = unquote(parsed.path or "/")
        raw_path_bytes = (parsed.path or "/").encode("ascii")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": scheme,
            "path": decoded_path,
            "raw_path": raw_path_bytes,
            "query_string": parsed.query.encode("ascii"),
            "root_path": "",
            "headers": raw_headers,
            "client": client,
            "server": ("testserver", 80),
        }

        status_code = 500
        resp_header_pairs: list[tuple[str, str]] = []
        chunks: list[bytes] = []
        sent_body = False

        async def _receive() -> dict[str, object]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def _send(message: dict[str, object]) -> None:
            nonlocal status_code
            msg_type = message["type"]
            if msg_type == "http.response.start":
                status_code = int(message["status"])  # type: ignore[arg-type]
                for raw_k, raw_v in message.get("headers", ()):  # type: ignore[assignment]
                    resp_header_pairs.append(
                        (raw_k.decode("latin-1"), raw_v.decode("latin-1"))
                    )
            elif msg_type == "http.response.body":
                chunks.append(bytes(message.get("body", b"")))  # type: ignore[arg-type]

        async def _invoke() -> None:
            await self.app(scope, _receive, _send)  # type: ignore[misc]

        anyio.run(_invoke)
        return _ASGIResponse(
            status_code=status_code,
            headers=_CaseInsensitiveHeaders(resp_header_pairs),
            raw_headers=resp_header_pairs,
            content=b"".join(chunks),
        )


def _run_lifespan(app: object) -> list[str]:
    events: list[str] = []
    inbound = iter(
        [
            {"type": "lifespan.startup"},
            {"type": "lifespan.shutdown"},
        ]
    )

    async def _receive() -> dict[str, object]:
        return next(inbound)

    async def _send(message: dict[str, object]) -> None:
        events.append(str(message["type"]))

    async def _invoke() -> None:
        await app({"type": "lifespan", "asgi": {"version": "3.0"}}, _receive, _send)  # type: ignore[misc]

    anyio.run(_invoke)
    return events


def _make_sqlite_session_factory() -> tuple[object, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    return engine, sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def _make_dev_settings(**overrides: object) -> Settings:
    params: dict[str, object] = {
        "_env_file": None,
        "environment": Environment.DEVELOPMENT,
        "log_json": True,
        "log_level": "INFO",
    }
    params.update(overrides)
    return Settings(**params)  # type: ignore[arg-type]


class _ListLogHandler(logging.Handler):
    def __init__(self, formatter: logging.Formatter) -> None:
        super().__init__()
        self.setFormatter(formatter)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


class ConfigurationTests(unittest.TestCase):
    def test_importing_settings_and_main_has_no_prints_or_db_connections(self) -> None:
        code = (
            "import socket\n"
            "orig_connect = socket.socket.connect\n"
            "def fail_connect(*args, **kwargs):\n"
            "    raise AssertionError('Unexpected network/DB connection on import')\n"
            "socket.socket.connect = fail_connect\n"
            "try:\n"
            "    import app.core.settings\n"
            "    import app.main\n"
            "    assert hasattr(app.core.settings.settings, 'DATABASE_URL')\n"
            "    assert hasattr(app.core.settings.settings, 'database_url')\n"
            "finally:\n"
            "    socket.socket.connect = orig_connect\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            msg=f"stderr={completed.stderr}",
        )
        self.assertEqual(completed.stdout.strip(), "")

    def test_database_url_backward_compatibility_and_secret_non_repr(self) -> None:
        upper_settings = Settings(
            _env_file=None,
            DATABASE_URL="postgresql+psycopg://etl_user:super_secret@db:5432/cric",
        )
        self.assertEqual(
            upper_settings.DATABASE_URL,
            "postgresql+psycopg://etl_user:super_secret@db:5432/cric",
        )
        self.assertEqual(
            upper_settings.database_url,
            "postgresql+psycopg://etl_user:super_secret@db:5432/cric",
        )
        self.assertNotIn("super_secret", repr(upper_settings))

        lower_settings = Settings(
            _env_file=None,
            database_url="postgresql+psycopg://app_user:another_pw@db:5432/cric",
        )
        self.assertEqual(lower_settings.DATABASE_URL, lower_settings.database_url)

        db_compat = DatabaseSettings()
        self.assertTrue(isinstance(db_compat.database_url, str) and db_compat.database_url)

    def test_production_and_cors_validation_invariants(self) -> None:
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, environment=Environment.PRODUCTION)

        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                environment=Environment.PRODUCTION,
                DATABASE_URL=DEFAULT_DEV_DATABASE_URL,
            )

        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                environment=Environment.PRODUCTION,
                DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
                CORS_ORIGINS="*",
            )

        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                environment=Environment.DEVELOPMENT,
                cors_origins="*",
                cors_allow_credentials=True,
            )

        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                environment=Environment.PRODUCTION,
                DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
                db_echo=True,
            )

        prod_default_cors = Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
            ALLOWED_HOSTS="api.cricstatx.com",
            ENABLE_RATE_LIMITING=True,
            RATE_LIMIT_BACKEND="redis",
            REDIS_URL="redis://redis:6379/0",
        )
        self.assertEqual(prod_default_cors.cors_origins, ())
        self.assertEqual(prod_default_cors.allowed_hosts, ("api.cricstatx.com",))

        prod_explicit_cors = Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
            ALLOWED_HOSTS="api.cricstatx.com",
            ENABLE_RATE_LIMITING=True,
            RATE_LIMIT_BACKEND="redis",
            REDIS_URL="redis://redis:6379/0",
            CORS_ORIGINS="https://app.cricstatx.com/, https://analytics.cricstatx.com",
        )
        self.assertEqual(
            prod_explicit_cors.cors_origins,
            ("https://app.cricstatx.com", "https://analytics.cricstatx.com"),
        )

    def test_security_settings_validation_and_env_parsing(self) -> None:
        dev_defaults = Settings(_env_file=None)
        self.assertEqual(
            dev_defaults.allowed_hosts, ("localhost", "127.0.0.1", "testserver")
        )
        self.assertEqual(dev_defaults.trusted_proxies, ())
        self.assertFalse(dev_defaults.enable_proxy_headers)
        self.assertFalse(dev_defaults.enable_hsts)
        self.assertEqual(dev_defaults.hsts_max_age_seconds, 31_536_000)

        # Production requires explicit non-wildcard ALLOWED_HOSTS.
        with self.assertRaises(ValidationError):
            Settings(
                _env_file=None,
                environment=Environment.PRODUCTION,
                DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
            )
        for bad_prod_hosts in ("*", "*.cricstatx.com", "api.cricstatx.com,*", ""):
            with self.assertRaises(ValidationError):
                Settings(
                    _env_file=None,
                    environment=Environment.PRODUCTION,
                    DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
                    ALLOWED_HOSTS=bad_prod_hosts,
                )

        # Invalid host formats rejected across environments.
        for bad_host in (
            "https://api.cricstatx.com",
            "api.cricstatx.com/v1",
            "api.cricstatx.com:8000",
            "127.0.0.1:8000",
            "[::1]",
            "user@api.cricstatx.com",
            "api.cricstatx.com?x=1",
            "api.cricstatx.com#frag",
            "-bad.cricstatx.com",
            "bad-.cricstatx.com",
            "bad..cricstatx.com",
            ".leadingdot.com",
            "trailingdot.com.",
            f"{'a' * 64}.com",
            "999.0.0.1",
            "127.0.0",
            "bad host",
            "foo*bar.com",
            "api.*.com",
            "*.",
            "*.127.0.0.1",
            "*.-bad.com",
            "",
            "api.cricstatx.com,",
        ):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, ALLOWED_HOSTS=bad_host)

        # Trusted proxies accept IPs/strict CIDRs and reject wildcards/hostnames/non-strict CIDRs.
        valid_proxy_cfg = Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
            ALLOWED_HOSTS="api.cricstatx.com, analytics.cricstatx.com",
            TRUSTED_PROXIES="127.0.0.1, 10.0.0.0/8, ::1, fd00::/8",
            ENABLE_PROXY_HEADERS=True,
            ENABLE_HSTS=True,
            HSTS_MAX_AGE_SECONDS=86400,
            ENABLE_RATE_LIMITING=True,
            RATE_LIMIT_BACKEND="redis",
            REDIS_URL="redis://:redis_secret@redis:6379/0",
        )
        self.assertEqual(
            valid_proxy_cfg.allowed_hosts,
            ("api.cricstatx.com", "analytics.cricstatx.com"),
        )
        self.assertEqual(
            valid_proxy_cfg.trusted_proxies,
            ("127.0.0.1", "10.0.0.0/8", "::1", "fd00::/8"),
        )
        self.assertTrue(valid_proxy_cfg.enable_proxy_headers)
        self.assertTrue(valid_proxy_cfg.enable_hsts)
        self.assertEqual(valid_proxy_cfg.hsts_max_age_seconds, 86400)
        self.assertNotIn("pw", repr(valid_proxy_cfg))

        for bad_proxy in ("*", "10.0.0.0/8,*", "proxy.internal", "10.0.0.1/24", "999.0.0.1"):
            with self.assertRaises(ValidationError):
                Settings(
                    _env_file=None,
                    environment=Environment.PRODUCTION,
                    DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
                    ALLOWED_HOSTS="api.cricstatx.com",
                    TRUSTED_PROXIES=bad_proxy,
                )

        # Proxy headers enabled without trusted proxies fails closed.
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, ENABLE_PROXY_HEADERS=True)

        # HSTS enabled requires positive max-age.
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, ENABLE_HSTS=True, HSTS_MAX_AGE_SECONDS=0)

        # Comma-separated OS env vars must parse cleanly via EnvSettingsSource (NoDecode).
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "DATABASE_URL": "postgresql+psycopg://prod:secret_env_pw@db:5432/cric",
                "ALLOWED_HOSTS": "api.cricstatx.com, edge.cricstatx.com",
                "TRUSTED_PROXIES": "10.0.0.0/8, 192.168.1.10",
                "ENABLE_PROXY_HEADERS": "true",
                "ENABLE_HSTS": "true",
                "HSTS_MAX_AGE_SECONDS": "63072000",
                "ENABLE_RATE_LIMITING": "true",
                "RATE_LIMIT_BACKEND": "redis",
                "REDIS_URL": "rediss://default:redis_env_secret@redis:6380/0",
            },
            clear=False,
        ):
            env_settings = Settings(_env_file=None)
            self.assertEqual(
                env_settings.allowed_hosts,
                ("api.cricstatx.com", "edge.cricstatx.com"),
            )
            self.assertEqual(
                env_settings.trusted_proxies, ("10.0.0.0/8", "192.168.1.10")
            )
            self.assertTrue(env_settings.enable_proxy_headers)
            self.assertTrue(env_settings.enable_hsts)
            self.assertEqual(env_settings.hsts_max_age_seconds, 63_072_000)
            self.assertTrue(env_settings.enable_rate_limiting)
            self.assertEqual(env_settings.rate_limit_backend, "redis")
            self.assertNotIn("secret_env_pw", repr(env_settings))
            self.assertNotIn("redis_env_secret", repr(env_settings))


class ApplicationFactoryAndHealthTests(unittest.TestCase):
    def test_multiple_app_instances_openapi_and_no_analytics_routes(self) -> None:
        engine_a, factory_a = _make_sqlite_session_factory()
        engine_b, factory_b = _make_sqlite_session_factory()
        try:
            app_a = create_app(
                _make_dev_settings(app_name="App A", api_v1_prefix="/api/v1"),
                session_factory=factory_a,
            )
            app_b = create_app(
                _make_dev_settings(app_name="App B", api_v1_prefix="/api/v1"),
                session_factory=factory_b,
            )
            self.assertIsNot(app_a, app_b)
            self.assertEqual(app_a.title, "App A")
            self.assertEqual(app_b.title, "App B")

            spec = app_a.openapi()
            spec_b = app_b.openapi()
            paths = set(spec["paths"].keys())
            expected_paths = {
                "/api/v1/health",
                "/api/v1/health/ready",
                "/api/v1/matches/{match_id}/analytics",
                "/api/v1/matches/by-source/{match_source_id}/analytics",
                "/api/v1/matches/{match_id}/partnerships",
                "/api/v1/matches/by-source/{match_source_id}/partnerships",
                "/api/v1/innings/{innings_id}/analytics",
                "/api/v1/analytics/batting",
                "/api/v1/players/{player_id}/analytics/batting",
                "/api/v1/analytics/bowling",
                "/api/v1/players/{player_id}/analytics/bowling",
                "/api/v1/analytics/fielding",
                "/api/v1/players/{player_id}/analytics/fielding",
            }
            self.assertEqual(paths, expected_paths)
            self.assertEqual(set(spec_b["paths"].keys()), expected_paths)
            self.assertIn("calculation_version", spec["info"]["description"])

            # Verify OpenAPI documentation completeness across health & analytics routes.
            self.assertIn("503", spec["paths"]["/api/v1/health/ready"]["get"]["responses"])
            batting_params = {
                p["name"]: p
                for p in spec["paths"]["/api/v1/analytics/batting"]["get"]["parameters"]
            }
            self.assertIn("description", batting_params["limit"])
            self.assertIn("description", batting_params["super_over_filter"])
            self.assertEqual(batting_params["limit"]["schema"]["maximum"], 500)
            self.assertEqual(
                batting_params["offset"]["schema"]["maximum"], 2_147_483_647
            )

            # Dependency overrides on app_a must never leak to app_b.
            app_a.dependency_overrides[get_analytics_service] = (
                lambda: MatchAnalyticsService(calculation_version="override-a")
            )
            self.assertEqual(app_b.dependency_overrides, {})
            app_a.dependency_overrides.clear()

            # Repeated create_app() calls must not duplicate managed handlers.
            api_logger = logging.getLogger(API_LOGGER_NAME)
            managed = [
                h
                for h in api_logger.handlers
                if getattr(h, "_cricstatx_api_managed_handler", False)
            ]
            self.assertEqual(len(managed), 1)

            # Lifespan startup/shutdown completes without DB and disposes owned_engine.
            mock_engine = MagicMock()
            app_a.state.owned_engine = mock_engine
            lifespan_events = _run_lifespan(app_a)
            self.assertEqual(
                lifespan_events,
                ["lifespan.startup.complete", "lifespan.shutdown.complete"],
            )
            mock_engine.dispose.assert_called_once()
            self.assertIsNone(app_a.state.owned_engine)
        finally:
            engine_a.dispose()  # type: ignore[attr-defined]
            engine_b.dispose()  # type: ignore[attr-defined]

    def test_liveness_does_not_require_database(self) -> None:
        def _broken_factory():
            raise AssertionError("Liveness must not acquire a DB session.")

        app = create_app(_make_dev_settings(), session_factory=_broken_factory)  # type: ignore[arg-type]
        with _ASGITestClient(app) as client:
            resp = client.get("/api/v1/health")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"status": "ok", "service": "cricstatx-api", "version": "0.1.0"},
        )
        self.assertIn("X-Request-ID", resp.headers)
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

    def test_readiness_returns_200_when_db_ok_and_503_when_db_fails(self) -> None:
        engine, factory = _make_sqlite_session_factory()
        try:
            app = create_app(_make_dev_settings(), session_factory=factory)
            with _ASGITestClient(app) as client:
                ok_resp = client.get(
                    "/api/v1/health/ready",
                    headers={"X-Request-ID": "ready-check-01"},
                )
            self.assertEqual(ok_resp.status_code, 200)
            self.assertEqual(ok_resp.json(), {"status": "ready", "database": "reachable"})
            self.assertEqual(ok_resp.headers["X-Request-ID"], "ready-check-01")
        finally:
            engine.dispose()  # type: ignore[attr-defined]

        # Readiness database failure -> safe 503 with ErrorResponse and no credentials
        broken_session = MagicMock()
        broken_session.bind = None
        broken_session.execute.side_effect = OperationalError(
            "SELECT 1",
            {},
            Exception("postgresql+psycopg://postgres:secret_pw@127.0.0.1:5432/cricstatx"),
        )
        broken_factory = MagicMock(return_value=broken_session)
        app_down = create_app(_make_dev_settings(), session_factory=broken_factory)
        with _ASGITestClient(app_down) as client:
            fail_resp = client.get(
                "/api/v1/health/ready",
                headers={"X-Request-ID": "ready-fail-01"},
            )

        self.assertEqual(fail_resp.status_code, 503)
        body = fail_resp.json()
        assert isinstance(body, dict)
        self.assertEqual(body["code"], "DATABASE_UNAVAILABLE")
        self.assertEqual(body["status"], 503)
        self.assertEqual(body["request_id"], "ready-fail-01")
        self.assertNotIn("secret_pw", fail_resp.text)
        self.assertNotIn("SELECT 1", fail_resp.text)
        broken_session.rollback.assert_called_once()
        broken_session.close.assert_called_once()
        broken_session.commit.assert_not_called()


class DatabaseDependencyAndReadOnlyTests(unittest.TestCase):
    def test_session_lifecycle_rollback_close_and_no_commit(self) -> None:
        fake_session = MagicMock()
        fake_session.bind = None
        fake_session.execute.return_value.scalar_one.return_value = 1
        factory = MagicMock(return_value=fake_session)

        app = create_app(_make_dev_settings(), session_factory=factory)
        with _ASGITestClient(app) as client:
            resp = client.get("/api/v1/health/ready")
            self.assertEqual(resp.status_code, 200)

        fake_session.commit.assert_not_called()
        fake_session.rollback.assert_called_once()
        fake_session.close.assert_called_once()

    def test_exception_during_request_still_rolls_back_and_closes_session(self) -> None:
        fake_session = MagicMock()
        fake_session.bind = None
        factory = MagicMock(return_value=fake_session)

        app = create_app(_make_dev_settings(), session_factory=factory)

        @app.get("/_test/crash")
        def _crash(db: Session = Depends(get_db)) -> dict[str, str]:
            _ = db
            raise RuntimeError("boom postgres://u:secret_pw@h/db")

        with _ASGITestClient(app) as client:
            resp = client.get("/_test/crash", headers={"X-Request-ID": "crash-01"})

        self.assertEqual(resp.status_code, 500)
        body = resp.json()
        assert isinstance(body, dict)
        self.assertEqual(body["code"], "INTERNAL_SERVER_ERROR")
        self.assertEqual(body["request_id"], "crash-01")
        self.assertEqual(resp.headers["X-Request-ID"], "crash-01")
        self.assertNotIn("secret_pw", resp.text)
        self.assertNotIn("boom", resp.text)
        fake_session.commit.assert_not_called()
        fake_session.rollback.assert_called_once()
        fake_session.close.assert_called_once()

    def test_postgresql_enforces_transaction_readonly_and_statement_timeout(self) -> None:
        pg_session = MagicMock()
        pg_session.bind.dialect.name = "postgresql"

        enforced = enforce_readonly_transaction(
            pg_session,
            statement_timeout_ms=12_500,
        )
        self.assertTrue(enforced)
        executed_sql = [call.args[0].text for call in pg_session.execute.call_args_list]
        self.assertEqual(
            executed_sql,
            [
                "SET TRANSACTION READ ONLY",
                "SET LOCAL statement_timeout = 12500",
            ],
        )

    def test_sqlite_blocks_orm_writes_without_running_pg_transaction_sql(self) -> None:
        engine, factory = _make_sqlite_session_factory()
        try:
            with factory() as session:
                enforced = enforce_readonly_transaction(session, statement_timeout_ms=5000)
                self.assertFalse(enforced)

                session.add(League(name="Blocked Write"))
                with self.assertRaises(ReadOnlyDatabaseViolationError):
                    session.flush()
                session.rollback()

                with self.assertRaises(ReadOnlyDatabaseViolationError):
                    session.commit()
        finally:
            engine.dispose()  # type: ignore[attr-defined]

    def test_resolve_session_factory_reuses_default_or_owns_custom_engine(self) -> None:
        from app.core.database import resolve_session_factory
        from app.database.config import settings as db_config_settings
        from app.database.session import SessionLocal

        dev_settings = _make_dev_settings(database_url=db_config_settings.database_url)
        factory_default, owned_default = resolve_session_factory(dev_settings, None)
        self.assertIs(factory_default, SessionLocal)
        self.assertIsNone(owned_default)

        custom_settings = _make_dev_settings(database_url="sqlite://")
        factory_custom, owned_custom = resolve_session_factory(custom_settings, None)
        self.assertIsNot(factory_custom, SessionLocal)
        self.assertIsNotNone(owned_custom)
        assert owned_custom is not None
        owned_custom.dispose()

    def test_analytics_service_is_fresh_stateless_and_sessions_are_request_scoped(
        self,
    ) -> None:
        engine, factory = _make_sqlite_session_factory()
        try:
            created_sessions: list[Session] = []
            closed_ids: list[int] = []
            rolled_back_ids: list[int] = []

            def _tracked_factory() -> Session:
                sess = factory()
                created_sessions.append(sess)
                orig_rollback = sess.rollback
                orig_close = sess.close

                def _track_rollback() -> None:
                    rolled_back_ids.append(id(sess))
                    orig_rollback()

                def _track_close() -> None:
                    closed_ids.append(id(sess))
                    orig_close()

                sess.rollback = _track_rollback  # type: ignore[method-assign]
                sess.close = _track_close  # type: ignore[method-assign]
                return sess

            app = create_app(_make_dev_settings(), session_factory=_tracked_factory)  # type: ignore[arg-type]
            self.assertFalse(hasattr(app.state, "match_analytics_service"))

            observed_services: list[MatchAnalyticsService] = []
            observed_sessions: list[tuple[int, int]] = []

            @app.get("/_test/svc")
            def _svc(
                db_primary: Session = Depends(get_db),
                db_secondary: Session = Depends(get_db),
                service: MatchAnalyticsService = Depends(get_analytics_service),
                service_again: MatchAnalyticsService = Depends(get_analytics_service),
            ) -> dict[str, bool]:
                observed_services.append(service)
                observed_sessions.append((id(db_primary), id(db_secondary)))
                return {
                    "same_db_in_request": db_primary is db_secondary,
                    "same_service_in_request": service is service_again,
                }

            with _ASGITestClient(app) as client:
                r1 = client.get("/_test/svc")
                r2 = client.get("/_test/svc")

            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(
                r1.json(),
                {"same_db_in_request": True, "same_service_in_request": True},
            )
            self.assertEqual(
                r2.json(),
                {"same_db_in_request": True, "same_service_in_request": True},
            )

            # Distinct service instances across requests and zero Session state held.
            self.assertEqual(len(observed_services), 2)
            self.assertIsNot(observed_services[0], observed_services[1])
            for svc in observed_services:
                self.assertFalse(hasattr(svc, "session"))
                self.assertFalse(hasattr(svc, "_session"))
                self.assertFalse(
                    any(isinstance(v, Session) for v in svc.__dict__.values())
                )

            # Distinct sessions across requests, each rolled back and closed.
            self.assertEqual(len(created_sessions), 2)
            self.assertIsNot(created_sessions[0], created_sessions[1])
            self.assertEqual(
                observed_sessions[0],
                (id(created_sessions[0]), id(created_sessions[0])),
            )
            self.assertEqual(
                observed_sessions[1],
                (id(created_sessions[1]), id(created_sessions[1])),
            )
            self.assertEqual(rolled_back_ids, [id(s) for s in created_sessions])
            self.assertEqual(closed_ids, [id(s) for s in created_sessions])
        finally:
            engine.dispose()  # type: ignore[attr-defined]

    def test_dependency_overrides_remain_supported(self) -> None:
        app = create_app(_make_dev_settings())
        override_service = MatchAnalyticsService(calculation_version="9.9.9-test")
        override_session = MagicMock()
        override_session.bind = None

        app.dependency_overrides[get_db] = lambda: override_session
        app.dependency_overrides[get_analytics_service] = lambda: override_service

        @app.get("/_test/override")
        def _override(
            db: Session = Depends(get_db),
            service: MatchAnalyticsService = Depends(get_analytics_service),
        ) -> dict[str, object]:
            return {
                "is_override_db": db is override_session,
                "calc_version": service.calculation_version,
            }

        with _ASGITestClient(app) as client:
            resp = client.get("/_test/override")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"is_override_db": True, "calc_version": "9.9.9-test"},
        )


class ErrorHandlingMiddlewareAndLoggingTests(unittest.TestCase):
    def test_error_mapping_request_id_propagation_and_sanitization(self) -> None:
        engine, factory = _make_sqlite_session_factory()
        try:
            app = create_app(_make_dev_settings(), session_factory=factory)

            @app.get("/_test/items")
            def _items(limit: int = Query(ge=1)) -> dict[str, int]:
                return {"limit": limit}

            @app.get("/_test/not-found")
            def _not_found() -> dict[str, str]:
                raise ResourceNotFoundError("Player 999 was not found.")

            @app.get("/_test/invalid-scope")
            def _invalid_scope() -> dict[str, str]:
                raise InvalidAnalyticsScopeError("over_end must be >= over_start")

            @app.get("/_test/db-down")
            def _db_down() -> dict[str, str]:
                raise OperationalError(
                    "SELECT * FROM matches WHERE secret = 1",
                    {},
                    Exception("postgresql://user:top_secret@pg:5432/prod"),
                )

            with _ASGITestClient(app) as client:
                val_resp = client.get(
                    "/_test/items?limit=0",
                    headers={"X-Request-ID": "val-err.422"},
                )
                self.assertEqual(val_resp.status_code, 422)
                self.assertEqual(val_resp.headers["X-Request-ID"], "val-err.422")
                val_json = val_resp.json()
                assert isinstance(val_json, dict)
                self.assertEqual(val_json["code"], "VALIDATION_ERROR")
                self.assertEqual(val_json["request_id"], "val-err.422")
                self.assertEqual(val_json["details"][0]["field"], "limit")

                nf_resp = client.get(
                    "/_test/not-found", headers={"X-Request-ID": "nf-404"}
                )
                self.assertEqual(nf_resp.status_code, 404)
                nf_json = nf_resp.json()
                assert isinstance(nf_json, dict)
                self.assertEqual(nf_json["code"], "RESOURCE_NOT_FOUND")
                self.assertEqual(nf_json["request_id"], "nf-404")

                unknown_route = client.get("/api/v1/does-not-exist")
                self.assertEqual(unknown_route.status_code, 404)
                unknown_json = unknown_route.json()
                assert isinstance(unknown_json, dict)
                self.assertEqual(unknown_json["code"], "RESOURCE_NOT_FOUND")
                self.assertEqual(
                    unknown_json["request_id"],
                    unknown_route.headers["X-Request-ID"],
                )

                scope_resp = client.get("/_test/invalid-scope")
                self.assertEqual(scope_resp.status_code, 422)
                scope_json = scope_resp.json()
                assert isinstance(scope_json, dict)
                self.assertEqual(scope_json["code"], "INVALID_ANALYTICS_SCOPE")

                db_resp = client.get(
                    "/_test/db-down", headers={"X-Request-ID": "db-503"}
                )
                self.assertEqual(db_resp.status_code, 503)
                db_json = db_resp.json()
                assert isinstance(db_json, dict)
                self.assertEqual(db_json["code"], "DATABASE_UNAVAILABLE")
                self.assertEqual(db_json["request_id"], "db-503")
                self.assertNotIn("top_secret", db_resp.text)
                self.assertNotIn("SELECT *", db_resp.text)

            # Extended database and read-only failure modes
            @app.get("/_test/stmt-timeout")
            def _stmt_timeout() -> dict[str, str]:
                raise OperationalError(
                    "SELECT * FROM deliveries",
                    {},
                    Exception("canceling statement due to statement timeout postgresql://u:pw@h/d"),
                )

            @app.get("/_test/interface-err")
            def _iface_err() -> dict[str, str]:
                raise InterfaceError("conn closed", {}, Exception("db://u:pw@h/d"))

            @app.get("/_test/dbapi-invalidated")
            def _dbapi_inv() -> dict[str, str]:
                raise DBAPIError(
                    "SELECT 1", {}, Exception("lost conn"), connection_invalidated=True
                )

            @app.get("/_test/dbapi-tx-fail")
            def _dbapi_tx() -> dict[str, str]:
                raise DBAPIError(
                    "SELECT 1", {}, Exception("tx aborted"), connection_invalidated=False
                )

            @app.get("/_test/readonly-violation")
            def _ro_violation() -> dict[str, str]:
                raise ReadOnlyDatabaseViolationError("Attempted write in GET")

            with _ASGITestClient(app) as client:
                for path, expected_status, expected_code in (
                    ("/_test/stmt-timeout", 503, "DATABASE_UNAVAILABLE"),
                    ("/_test/interface-err", 503, "DATABASE_UNAVAILABLE"),
                    ("/_test/dbapi-invalidated", 503, "DATABASE_UNAVAILABLE"),
                    ("/_test/dbapi-tx-fail", 500, "DATABASE_ERROR"),
                    ("/_test/readonly-violation", 500, "INTERNAL_SERVER_ERROR"),
                ):
                    with self.subTest(path=path):
                        r = client.get(path, headers={"X-Request-ID": "err-probe-1"})
                        self.assertEqual(r.status_code, expected_status)
                        self.assertEqual(r.headers["X-Request-ID"], "err-probe-1")
                        self.assertEqual(
                            r.headers.get("X-Content-Type-Options"), "nosniff"
                        )
                        body = r.json()
                        assert isinstance(body, dict)
                        self.assertEqual(body["code"], expected_code)
                        self.assertEqual(body["request_id"], "err-probe-1")
                        self.assertNotIn("SELECT", r.text)
                        self.assertNotIn("pw@", r.text)
                        self.assertNotIn("Attempted write", r.text)
        finally:
            engine.dispose()  # type: ignore[attr-defined]

    def test_malformed_request_ids_rejected_and_access_logs_omit_query_and_body(self) -> None:
        self.assertEqual(resolve_request_id("valid-id_1.0"), "valid-id_1.0")
        for bad in ("", "   ", "bad\nid", "bad id", "a" * 65, "<script>alert(1)</script>"):
            generated = resolve_request_id(bad)
            self.assertNotEqual(generated, bad)
            self.assertRegex(generated, r"^[0-9a-f]{32}$")

        app = create_app(_make_dev_settings())
        api_logger = configure_logging("INFO", json_logs=True)
        existing_formatter = api_logger.handlers[0].formatter
        assert existing_formatter is not None
        memory_handler = _ListLogHandler(existing_formatter)
        api_logger.addHandler(memory_handler)

        try:
            @app.post("/_test/echo-check")
            def _post_check(_req: Request) -> dict[str, bool]:
                return {"ok": True}

            with _ASGITestClient(app) as client:
                resp = client.get(
                    "/api/v1/health?token=secret_query_token_123",
                    headers={"X-Request-ID": "bad\r\ninjected"},
                )
                post_resp = client.request(
                    "POST",
                    "/_test/echo-check",
                    headers={"Content-Type": "application/json"},
                    body=b'{"secret_body_field":"never_log_body_secret"}',
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(post_resp.status_code, 200)
            req_id = resp.headers["X-Request-ID"]
            self.assertRegex(req_id, r"^[0-9a-f]{32}$")
            self.assertIn("X-Process-Time-Ms", resp.headers)

            joined_logs = "\n".join(memory_handler.records)
            self.assertNotIn("secret_query_token_123", joined_logs)
            self.assertNotIn("never_log_body_secret", joined_logs)
            self.assertNotIn("injected", joined_logs)

            parsed_records = [json.loads(line) for line in memory_handler.records]
            http_events = [r for r in parsed_records if r.get("event") == "http_request"]
            self.assertEqual(len(http_events), 2)
            self.assertEqual(http_events[0]["method"], "GET")
            self.assertEqual(http_events[0]["path"], "/api/v1/health")
            self.assertEqual(http_events[0]["status_code"], 200)
            self.assertEqual(http_events[0]["request_id"], req_id)
            self.assertIn("duration_ms", http_events[0])
        finally:
            api_logger.removeHandler(memory_handler)

    def test_sanitize_log_text_redacts_connection_passwords(self) -> None:
        raw = "Failed connecting postgresql+psycopg://admin:MyS3cret!@localhost:5432/db"
        redacted = sanitize_log_text(raw)
        self.assertNotIn("MyS3cret!", redacted)
        self.assertIn("postgresql+psycopg://admin:***@localhost:5432/db", redacted)


class CorsBaselineTests(unittest.TestCase):
    def test_cors_allows_configured_origin_and_blocks_disallowed_origin(self) -> None:
        app = create_app(
            _make_dev_settings(cors_origins=("http://localhost:3000",)),
        )
        with _ASGITestClient(app) as client:
            allowed = client.get(
                "/api/v1/health",
                headers={"Origin": "http://localhost:3000"},
            )
            self.assertEqual(
                allowed.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )

            preflight = client.options(
                "/api/v1/health",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "GET",
                },
            )
            self.assertEqual(preflight.status_code, 200)
            self.assertEqual(
                preflight.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )

            disallowed = client.get(
                "/api/v1/health",
                headers={"Origin": "https://evil.example"},
            )
            self.assertIsNone(disallowed.headers.get("access-control-allow-origin"))

            @app.get("/_test/unhandled-500")
            def _boom() -> dict[str, str]:
                raise RuntimeError("secret_internal_trace")

            # Unhandled 500 must retain CORS headers for allowed origin and omit for disallowed,
            # while always retaining X-Request-ID and X-Content-Type-Options.
            err_allowed = client.get(
                "/_test/unhandled-500",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-Request-ID": "cors-500-ok",
                },
            )
            self.assertEqual(err_allowed.status_code, 500)
            self.assertEqual(
                err_allowed.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )
            self.assertEqual(err_allowed.headers.get("X-Request-ID"), "cors-500-ok")
            self.assertEqual(
                err_allowed.headers.get("X-Content-Type-Options"), "nosniff"
            )
            self.assertNotIn("secret_internal_trace", err_allowed.text)

            err_disallowed = client.get(
                "/_test/unhandled-500",
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(err_disallowed.status_code, 500)
            self.assertIsNone(
                err_disallowed.headers.get("access-control-allow-origin")
            )
            self.assertIn("X-Request-ID", err_disallowed.headers)
            self.assertEqual(
                err_disallowed.headers.get("X-Content-Type-Options"), "nosniff"
            )


class SecurityPerimeterTests(unittest.TestCase):
    def _assert_baseline_security_headers(
        self, headers: dict[str, str], *, expected_request_id: str | None = None
    ) -> None:
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(
            headers.get("Permissions-Policy"), DEFAULT_PERMISSIONS_POLICY
        )
        self.assertIn("X-Process-Time-Ms", headers)
        self.assertIn("X-Request-ID", headers)
        if expected_request_id is not None:
            self.assertEqual(headers.get("X-Request-ID"), expected_request_id)

    def test_host_header_validation_and_localhost_testserver_compatibility(self) -> None:
        dev_app = create_app(_make_dev_settings())
        with _ASGITestClient(dev_app) as client:
            for host in ("testserver", "localhost:8000", "127.0.0.1:8000"):
                resp = client.get(
                    "/api/v1/health",
                    headers={"Host": host, "X-Request-ID": "host-ok-1"},
                )
                self.assertEqual(resp.status_code, 200)
                self._assert_baseline_security_headers(
                    resp.headers, expected_request_id="host-ok-1"
                )

            rejected = client.get(
                "/api/v1/health",
                headers={
                    "Host": "evil.example",
                    "Origin": "http://localhost:3000",
                    "X-Request-ID": "host-bad-1",
                },
            )
            self.assertEqual(rejected.status_code, 400)
            self.assertEqual(rejected.text, "Invalid host header")
            self._assert_baseline_security_headers(
                rejected.headers, expected_request_id="host-bad-1"
            )
            self.assertIsNone(rejected.headers.get("access-control-allow-origin"))

        prod_like = create_app(
            Settings(
                _env_file=None,
                environment=Environment.PRODUCTION,
                DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
                ALLOWED_HOSTS="api.cricstatx.com",
                ENABLE_RATE_LIMITING=True,
                RATE_LIMIT_BACKEND="redis",
                REDIS_URL="redis://redis:6379/0",
                LOG_LEVEL="WARNING",
            )
        )
        with _ASGITestClient(prod_like) as client:
            ok_resp = client.get(
                "/api/v1/health",
                headers={"Host": "api.cricstatx.com"},
            )
            self.assertEqual(ok_resp.status_code, 200)
            self._assert_baseline_security_headers(ok_resp.headers)

            # DNS host comparison is case-insensitive, including valid ports.
            upper_resp = client.get(
                "/api/v1/health",
                headers={"Host": "API.CricStatX.com:443"},
            )
            self.assertEqual(upper_resp.status_code, 200)
            self._assert_baseline_security_headers(upper_resp.headers)

            # Malformed ports, userinfo, and missing Host header fail closed with 400.
            for bad_headers in (
                {"Host": "api.cricstatx.com:badport"},
                {"Host": "api.cricstatx.com:99999"},
                {"Host": "api.cricstatx.com:80:90"},
                {"Host": "user@api.cricstatx.com"},
            ):
                malformed_resp = client.get("/api/v1/health", headers=bad_headers)
                self.assertEqual(malformed_resp.status_code, 400)
                self.assertEqual(malformed_resp.text, "Invalid host header")
                self._assert_baseline_security_headers(malformed_resp.headers)

            missing_host = client.get("/api/v1/health", include_default_host=False)
            self.assertEqual(missing_host.status_code, 400)
            self.assertEqual(missing_host.text, "Invalid host header")
            self._assert_baseline_security_headers(missing_host.headers)

            bad_resp = client.get(
                "/api/v1/health",
                headers={"Host": "testserver"},
            )
            self.assertEqual(bad_resp.status_code, 400)
            self._assert_baseline_security_headers(bad_resp.headers)

        # www_redirect=False prevents 307 redirects for bare domains when www.* is allowed.
        www_only_app = create_app(
            _make_dev_settings(allowed_hosts=("www.cricstatx.com",))
        )
        with _ASGITestClient(www_only_app) as client:
            bare_resp = client.get(
                "/api/v1/health",
                headers={"Host": "cricstatx.com", "X-Request-ID": "no-www-redir"},
            )
            self.assertEqual(bare_resp.status_code, 400)
            self.assertEqual(bare_resp.text, "Invalid host header")
            self.assertIsNone(bare_resp.headers.get("location"))
            self._assert_baseline_security_headers(
                bare_resp.headers, expected_request_id="no-www-redir"
            )

            www_upper_resp = client.get(
                "/api/v1/health",
                headers={"Host": "WWW.CricStatX.COM"},
            )
            self.assertEqual(www_upper_resp.status_code, 200)

    def test_proxy_headers_trust_and_spoofing_protection(self) -> None:
        def _register_probe(app: object) -> None:
            @app.get("/_test/proxy-probe")  # type: ignore[attr-defined]
            def _probe(request: Request) -> dict[str, object]:
                return {
                    "client_host": request.client.host if request.client else None,
                    "scheme": request.url.scheme,
                }

        # When proxy headers are disabled, even loopback X-Forwarded-* headers are ignored.
        no_proxy_app = create_app(
            _make_dev_settings(enable_proxy_headers=False, enable_hsts=True)
        )
        _register_probe(no_proxy_app)
        with _ASGITestClient(no_proxy_app) as client:
            resp = client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "203.0.113.10",
                    "X-Forwarded-Proto": "https",
                },
                client=("127.0.0.1", 50000),
                scheme="http",
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(
                resp.json(),
                {"client_host": "127.0.0.1", "scheme": "http"},
            )
            self.assertNotIn("Strict-Transport-Security", resp.headers)

        # When proxy headers are enabled for 10.0.0.0/8 only:
        proxy_app = create_app(
            _make_dev_settings(
                enable_proxy_headers=True,
                trusted_proxies=("10.0.0.0/8",),
                enable_hsts=True,
                hsts_max_age_seconds=86400,
            )
        )
        _register_probe(proxy_app)
        with _ASGITestClient(proxy_app) as client:
            # Untrusted client spoofing X-Forwarded-For / X-Forwarded-Proto must be ignored.
            spoofed = client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "203.0.113.99",
                    "X-Forwarded-Proto": "https",
                },
                client=("198.51.100.5", 43210),
                scheme="http",
            )
            self.assertEqual(spoofed.status_code, 200)
            self.assertEqual(
                spoofed.json(),
                {"client_host": "198.51.100.5", "scheme": "http"},
            )
            self.assertNotIn("Strict-Transport-Security", spoofed.headers)

            # Trusted proxy CIDR rewrites client (skipping trusted hops) & scheme for HSTS.
            proxied = client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "203.0.113.10, 10.0.0.5",
                    "X-Forwarded-Proto": "https",
                },
                client=("10.20.30.40", 43210),
                scheme="http",
            )
            self.assertEqual(proxied.status_code, 200)
            self.assertEqual(
                proxied.json(),
                {"client_host": "203.0.113.10", "scheme": "https"},
            )
            self.assertEqual(
                proxied.headers.get("Strict-Transport-Security"),
                "max-age=86400",
            )
            self._assert_baseline_security_headers(proxied.headers)

    def test_uvicorn_no_proxy_headers_and_staging_compose_contract(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]

        # 1. Dockerfile must launch Uvicorn with --no-proxy-headers so outer proxy trust is disabled.
        dockerfile_text = (repo_root / "docker" / "backend" / "DockerFile").read_text(
            encoding="utf-8"
        )
        cmd_lines = [
            line.strip()
            for line in dockerfile_text.splitlines()
            if line.strip().startswith('CMD ["uvicorn"')
        ]
        self.assertEqual(len(cmd_lines), 1)
        self.assertIn('"--no-proxy-headers"', cmd_lines[0])
        self.assertNotIn("FORWARDED_ALLOW_IPS", dockerfile_text)

        # 2. Uvicorn Config(proxy_headers=False) must NOT wrap the app in Uvicorn's ProxyHeadersMiddleware.
        def _register_probe(app: object) -> None:
            @app.get("/_test/proxy-probe")  # type: ignore[attr-defined]
            def _probe(request: Request) -> dict[str, object]:
                return {
                    "client_host": request.client.host if request.client else None,
                    "scheme": request.url.scheme,
                }

        disabled_app = create_app(
            _make_dev_settings(enable_proxy_headers=False, enable_hsts=True)
        )
        _register_probe(disabled_app)
        cfg_disabled = uvicorn.config.Config(
            app=disabled_app,
            host="0.0.0.0",
            port=8000,
            proxy_headers=False,
        )
        cfg_disabled.load()
        self.assertIs(cfg_disabled.loaded_app, disabled_app)
        self.assertNotIsInstance(cfg_disabled.loaded_app, ProxyHeadersMiddleware)
        with _ASGITestClient(cfg_disabled.loaded_app) as client:
            loopback_spoof = client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "203.0.113.55",
                    "X-Forwarded-Proto": "https",
                },
                client=("127.0.0.1", 50000),
                scheme="http",
            )
            self.assertEqual(loopback_spoof.status_code, 200)
            self.assertEqual(
                loopback_spoof.json(),
                {"client_host": "127.0.0.1", "scheme": "http"},
            )
            self.assertNotIn("Strict-Transport-Security", loopback_spoof.headers)

        # Even with Uvicorn proxy_headers=False, app-level ProxyHeadersMiddleware still functions.
        enabled_app = create_app(
            _make_dev_settings(
                enable_proxy_headers=True,
                trusted_proxies=("127.0.0.1",),
                enable_hsts=True,
                hsts_max_age_seconds=3600,
            )
        )
        _register_probe(enabled_app)
        cfg_enabled = uvicorn.config.Config(
            app=enabled_app,
            host="0.0.0.0",
            port=8000,
            proxy_headers=False,
        )
        cfg_enabled.load()
        self.assertIs(cfg_enabled.loaded_app, enabled_app)
        with _ASGITestClient(cfg_enabled.loaded_app) as client:
            trusted_req = client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "198.51.100.25",
                    "X-Forwarded-Proto": "https",
                },
                client=("127.0.0.1", 50000),
                scheme="http",
            )
            self.assertEqual(trusted_req.status_code, 200)
            self.assertEqual(
                trusted_req.json(),
                {"client_host": "198.51.100.25", "scheme": "https"},
            )
            self.assertEqual(
                trusted_req.headers.get("Strict-Transport-Security"),
                "max-age=3600",
            )

        # 3. Staging Compose must require ALLOWED_HOSTS and align healthcheck Host with it.
        compose_data = yaml.safe_load(
            (repo_root / "docker-compose.staging.yml").read_text(encoding="utf-8")
        )
        api_service = compose_data["services"]["api"]
        api_env = api_service["environment"]
        self.assertIn("ALLOWED_HOSTS", api_env)
        self.assertRegex(api_env["ALLOWED_HOSTS"], r"^\$\{ALLOWED_HOSTS:\?.*\}$")
        self.assertNotIn("localhost", api_env["ALLOWED_HOSTS"])
        self.assertEqual(
            api_env["API_HEALTHCHECK_HOST"], "${API_HEALTHCHECK_HOST:-127.0.0.1}"
        )
        self.assertEqual(api_service["ports"], ["127.0.0.1:${API_PORT:-8000}:8000"])
        healthcheck_cmd = " ".join(api_service["healthcheck"]["test"])
        self.assertIn("127.0.0.1:8000/api/v1/health", healthcheck_cmd)
        self.assertIn("API_HEALTHCHECK_HOST", healthcheck_cmd)

        # 4. Staging Compose must include authenticated internal Redis without published ports.
        redis_service = compose_data["services"]["redis"]
        self.assertEqual(redis_service["image"], "redis:7.4-alpine")
        self.assertNotIn("ports", redis_service)
        self.assertRegex(
            redis_service["environment"]["REDIS_PASSWORD"],
            r"^\$\{REDIS_PASSWORD:\?.*\}$",
        )
        redis_cmd = " ".join(redis_service["command"])
        self.assertIn("requirepass", redis_cmd)
        self.assertIn("maxmemory-policy noeviction", redis_cmd)
        self.assertEqual(
            api_service["depends_on"]["redis"]["condition"], "service_healthy"
        )
        self.assertEqual(api_env["ENABLE_RATE_LIMITING"], "true")
        self.assertEqual(api_env["RATE_LIMIT_BACKEND"], "redis")
        self.assertIn("@redis:6379/0", api_env["REDIS_URL"])
        self.assertRegex(api_env["REDIS_URL"], r"\$\{REDIS_PASSWORD:\?.*\}")

    def test_staging_compose_credential_validation_policy(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        compose_data = yaml.safe_load(
            (repo_root / "docker-compose.staging.yml").read_text(encoding="utf-8")
        )
        pg_service = compose_data["services"]["postgres"]
        redis_service = compose_data["services"]["redis"]
        api_service = compose_data["services"]["api"]

        # Required interpolation preserved for missing POSTGRES_PASSWORD and REDIS_PASSWORD.
        self.assertRegex(
            pg_service["environment"]["POSTGRES_PASSWORD"],
            r"^\$\{POSTGRES_PASSWORD:\?.*\}$",
        )
        self.assertRegex(
            redis_service["environment"]["REDIS_PASSWORD"],
            r"^\$\{REDIS_PASSWORD:\?.*\}$",
        )
        self.assertRegex(
            api_service["environment"]["DATABASE_URL"],
            r"\$\{POSTGRES_PASSWORD:\?.*\}",
        )
        self.assertRegex(
            api_service["environment"]["REDIS_URL"],
            r"\$\{REDIS_PASSWORD:\?.*\}",
        )

        # Postgres and Redis commands validate length >= 32 and [A-Za-z0-9._~-] before startup.
        pg_script = pg_service["command"][2].replace("$$", "$")
        redis_script = redis_service["command"][2].replace("$$", "$")
        api_script = api_service["command"][2].replace("$$", "$")
        self.assertIn("tr -d 'A-Za-z0-9._~-'", pg_script)
        self.assertIn("-lt 32", pg_script)
        self.assertIn("exec docker-entrypoint.sh postgres", pg_script)
        self.assertLess(pg_script.index("exit 1"), pg_script.index("exec docker-entrypoint.sh"))

        self.assertIn("tr -d 'A-Za-z0-9._~-'", redis_script)
        self.assertIn("-lt 32", redis_script)
        self.assertIn("exec redis-server /tmp/redis.conf", redis_script)
        self.assertNotIn("--requirepass", redis_script)
        self.assertLess(redis_script.index("exit 1"), redis_script.index("/tmp/redis.conf"))

        # API command preserves --no-proxy-headers after Python credential validation.
        self.assertIn(
            "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-proxy-headers",
            api_script,
        )
        py_marker_start = api_script.index("python - <<'PY'\n") + len("python - <<'PY'\n")
        py_marker_end = api_script.index("\nPY\n")
        import textwrap

        api_py_preflight = textwrap.dedent(
            api_script[py_marker_start:py_marker_end]
        )

        # Valid 32+ char URL-safe passwords pass API preflight, URL parsing, and production Settings.
        valid_pg_pw = "PgValid_32PlusChars.0123456789~-"
        valid_redis_pw = "RdValid_32PlusChars.0123456789~-"
        db_url = f"postgresql+psycopg://cricstatx_staging:{valid_pg_pw}@postgres:5432/cricstatx_staging"
        rd_url = f"redis://:{valid_redis_pw}@redis:6379/0"

        parsed_db = urlsplit(db_url)
        parsed_rd = urlsplit(rd_url)
        self.assertEqual(parsed_db.hostname, "postgres")
        self.assertEqual(parsed_db.port, 5432)
        self.assertEqual(parsed_db.password, valid_pg_pw)
        self.assertEqual(parsed_rd.hostname, "redis")
        self.assertEqual(parsed_rd.port, 6379)
        self.assertEqual(parsed_rd.password, valid_redis_pw)

        prod_settings = Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            DATABASE_URL=db_url,
            ALLOWED_HOSTS="api.staging.example.com,127.0.0.1",
            ENABLE_RATE_LIMITING=True,
            RATE_LIMIT_BACKEND="redis",
            REDIS_URL=rd_url,
        )
        self.assertNotIn(valid_pg_pw, repr(prod_settings))
        self.assertNotIn(valid_redis_pw, repr(prod_settings))

        ok_res = subprocess.run(
            [sys.executable, "-c", api_py_preflight],
            env={**os.environ, "DATABASE_URL": db_url, "REDIS_URL": rd_url},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok_res.returncode, 0, msg=ok_res.stderr)

        # Invalid passwords (short, reserved URL chars, whitespace, quotes, newlines) fail closed with no secret leak.
        invalid_passwords = (
            "short_pw",
            "a" * 31,
            "Abcdefghijklmnopqrstuvwx@z0123456",
            "Abcdefghijklmnopqrstuvwx/z0123456",
            "Abcdefghijklmnopqrstuvwx:z0123456",
            "Abcdefghijklmnopqrstuvwx#z0123456",
            "Abcdefghijklmnopqrstuvwx?z0123456",
            "Abcdefghijklmnopqrstuvwx z0123456",
            "Abcdefghijklmnopqrstuvwx\tz0123456",
            'Abcdefghijklmnopqrstuvwx"z0123456',
            "Abcdefghijklmnopqrstuvwx'z0123456",
            "Abcdefghijklmnopqrstuvwx\nz0123456",
            "Abcdefghijklmnopqrstuvwxy01234567\n",
        )
        for bad_pw in invalid_passwords:
            bad_db_res = subprocess.run(
                [sys.executable, "-c", api_py_preflight],
                env={
                    **os.environ,
                    "DATABASE_URL": f"postgresql+psycopg://cricstatx_staging:{bad_pw}@postgres:5432/cricstatx_staging",
                    "REDIS_URL": rd_url,
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_db_res.returncode, 0, msg=f"Accepted bad pg pw: {bad_pw!r}")
            self.assertEqual(bad_db_res.stdout, "")
            self.assertIn("DATABASE_URL", bad_db_res.stderr)
            self.assertNotIn(bad_pw.strip(), bad_db_res.stderr)

            bad_rd_res = subprocess.run(
                [sys.executable, "-c", api_py_preflight],
                env={
                    **os.environ,
                    "DATABASE_URL": db_url,
                    "REDIS_URL": f"redis://:{bad_pw}@redis:6379/0",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_rd_res.returncode, 0, msg=f"Accepted bad redis pw: {bad_pw!r}")
            self.assertEqual(bad_rd_res.stdout, "")
            self.assertIn("REDIS_URL", bad_rd_res.stderr)
            self.assertNotIn(bad_pw.strip(), bad_rd_res.stderr)

    def test_hsts_direct_https_vs_http_and_enabled_vs_disabled(self) -> None:
        hsts_off_app = create_app(_make_dev_settings(enable_hsts=False))
        with _ASGITestClient(hsts_off_app) as client:
            https_no_hsts = client.get("/api/v1/health", scheme="https")
            self.assertEqual(https_no_hsts.status_code, 200)
            self.assertNotIn("Strict-Transport-Security", https_no_hsts.headers)

        hsts_on_app = create_app(
            _make_dev_settings(enable_hsts=True, hsts_max_age_seconds=31_536_000)
        )
        with _ASGITestClient(hsts_on_app) as client:
            http_resp = client.get("/api/v1/health", scheme="http")
            self.assertEqual(http_resp.status_code, 200)
            self.assertNotIn("Strict-Transport-Security", http_resp.headers)

            https_resp = client.get("/api/v1/health", scheme="https")
            self.assertEqual(https_resp.status_code, 200)
            self.assertEqual(
                https_resp.headers.get("Strict-Transport-Security"),
                "max-age=31536000",
            )

    def test_security_headers_present_across_error_and_cors_responses(self) -> None:
        def _failing_factory():
            session = MagicMock(spec=Session)
            session.execute.side_effect = OperationalError("SELECT 1", {}, Exception("down"))
            return session

        app = create_app(
            _make_dev_settings(
                cors_origins=("http://localhost:3000",),
                enable_hsts=True,
                hsts_max_age_seconds=3600,
            ),
            session_factory=_failing_factory,  # type: ignore[arg-type]
        )

        @app.get("/_test/raise-500")
        def _raise_500() -> dict[str, str]:
            raise RuntimeError("boom_secret")

        @app.get("/_test/query-int")
        def _query_int(value: int = Query(...)) -> dict[str, int]:
            return {"value": value}

        with _ASGITestClient(app) as client:
            # 200 CORS preflight retains CORS + security headers.
            preflight = client.options(
                "/api/v1/health",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "GET",
                    "X-Request-ID": "preflight-sec-1",
                },
                scheme="https",
            )
            self.assertEqual(preflight.status_code, 200)
            self.assertEqual(
                preflight.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )
            self.assertEqual(
                preflight.headers.get("Strict-Transport-Security"),
                "max-age=3600",
            )
            self._assert_baseline_security_headers(
                preflight.headers, expected_request_id="preflight-sec-1"
            )

            # 404, 422, 500, 503 all emit baseline security headers & preserve X-Request-ID.
            for url, expected_status, req_id in (
                ("/api/v1/nonexistent-route", 404, "err-404"),
                ("/_test/query-int?value=not-an-int", 422, "err-422"),
                ("/_test/raise-500", 500, "err-500"),
                ("/api/v1/health/ready", 503, "err-503"),
            ):
                err_resp = client.get(
                    url,
                    headers={
                        "Origin": "http://localhost:3000",
                        "X-Request-ID": req_id,
                    },
                )
                self.assertEqual(err_resp.status_code, expected_status)
                self.assertEqual(
                    err_resp.headers.get("access-control-allow-origin"),
                    "http://localhost:3000",
                )
                self._assert_baseline_security_headers(
                    err_resp.headers, expected_request_id=req_id
                )
                self.assertNotIn("Strict-Transport-Security", err_resp.headers)


class _FakeClock:
    def __init__(self, initial: float = 1_000.0) -> None:
        self.value = initial

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> float:
        self.value += seconds
        return self.value


class _SharedFakeRedisStore:
    """In-memory server-state simulator executing exact Lua token-bucket semantics."""

    def __init__(self, clock: _FakeClock) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self.buckets: dict[str, tuple[float, float, float]] = {}
        self.last_ttl_seconds: int | None = None
        self.eval_calls = 0
        self.ping_calls = 0
        self.fail_eval_with: Exception | None = None
        self.fail_ping_with: Exception | None = None
        self.ping_returns: bool = True

    def execute_lua(
        self, key: str, limit: int, window_seconds: int, ttl_seconds: int
    ) -> list[int]:
        with self._lock:
            self.eval_calls += 1
            if self.fail_eval_with is not None:
                raise self.fail_eval_with
            now = self.clock()
            rate = limit / float(window_seconds)
            existing = self.buckets.get(key)
            if existing is None or existing[2] <= now:
                tokens = float(limit)
                last_refill = now
            else:
                tokens, last_refill, _ = existing
                elapsed = max(0.0, now - last_refill)
                tokens = min(float(limit), tokens + elapsed * rate)
                last_refill = now

            allowed = 0
            retry_after = 0
            if tokens >= 1.0:
                allowed = 1
                tokens -= 1.0
            else:
                retry_after = max(1, math.ceil((1.0 - tokens) / rate))

            remaining = max(0, math.floor(tokens))
            reset_after = (
                math.ceil((float(limit) - tokens) / rate)
                if tokens < float(limit)
                else 0
            )
            reset_epoch = math.ceil(now + reset_after)
            self.buckets[key] = (tokens, last_refill, now + float(ttl_seconds))
            self.last_ttl_seconds = ttl_seconds
            return [allowed, remaining, retry_after, reset_epoch]


class _FakeAsyncRedisClient:
    def __init__(self, store: _SharedFakeRedisStore) -> None:
        self.store = store
        self.registered_scripts: list[str] = []

    def register_script(self, script_text: str):
        self.registered_scripts.append(script_text)

        async def _run(*, keys: list[str], args: list[int]) -> list[int]:
            return self.store.execute_lua(
                keys[0], int(args[0]), int(args[1]), int(args[2])
            )

        return _run

    async def ping(self) -> bool:
        self.store.ping_calls += 1
        if self.store.fail_ping_with is not None:
            raise self.store.fail_ping_with
        return self.store.ping_returns


class RateLimitingTests(unittest.TestCase):
    def test_production_rate_limit_settings_and_redis_secret_redaction(self) -> None:
        dev_defaults = Settings(_env_file=None)
        self.assertFalse(dev_defaults.enable_rate_limiting)
        self.assertEqual(dev_defaults.rate_limit_backend, "memory")
        self.assertIsNone(dev_defaults.redis_url)
        self.assertEqual(dev_defaults.redis_socket_timeout_seconds, 0.1)
        self.assertEqual(dev_defaults.rate_limit_failure_mode, "hybrid_fallback")
        self.assertEqual(dev_defaults.rate_limit_corpus_limit, 30)
        self.assertEqual(dev_defaults.rate_limit_entity_limit, 60)
        self.assertEqual(dev_defaults.rate_limit_default_limit, 120)
        self.assertEqual(dev_defaults.rate_limit_readiness_limit, 120)
        self.assertEqual(dev_defaults.rate_limit_ipv6_prefix, 64)

        base_prod_kwargs: dict[str, object] = {
            "_env_file": None,
            "environment": Environment.PRODUCTION,
            "DATABASE_URL": "postgresql+psycopg://prod:pw@db:5432/cric",
            "ALLOWED_HOSTS": "api.cricstatx.com",
        }
        # Production requires rate limiting, redis backend, valid REDIS_URL, and forbids fail_open.
        for bad_overrides in (
            {"ENABLE_RATE_LIMITING": False},
            {"ENABLE_RATE_LIMITING": True, "RATE_LIMIT_BACKEND": "memory"},
            {"ENABLE_RATE_LIMITING": True, "RATE_LIMIT_BACKEND": "redis"},
            {
                "ENABLE_RATE_LIMITING": True,
                "RATE_LIMIT_BACKEND": "redis",
                "REDIS_URL": "http://redis:6379/0",
            },
            {
                "ENABLE_RATE_LIMITING": True,
                "RATE_LIMIT_BACKEND": "redis",
                "REDIS_URL": "redis://redis:6379/0",
                "RATE_LIMIT_FAILURE_MODE": "fail_open",
            },
        ):
            with self.assertRaises(ValidationError):
                Settings(**{**base_prod_kwargs, **bad_overrides})  # type: ignore[arg-type]

        # Secret redaction for both user:pass and :pass Redis URLs in repr and log sanitizer.
        secret_cfg = Settings(
            _env_file=None,
            REDIS_URL="rediss://:TopSecretRedisPw!@redis.internal:6380/1",
        )
        self.assertNotIn("TopSecretRedisPw!", repr(secret_cfg))
        self.assertEqual(
            sanitize_log_text("Error connecting redis://:MyRedisSecret@redis:6379/0"),
            "Error connecting redis://:***@redis:6379/0",
        )
        self.assertEqual(
            sanitize_log_text(
                "Error connecting rediss://svc_user:MyRedisSecret@redis:6380/0"
            ),
            "Error connecting rediss://svc_user:***@redis:6380/0",
        )

    def test_in_memory_token_bucket_refill_concurrency_and_bounded_eviction(self) -> None:
        clock = _FakeClock(100.0)
        backend = InMemoryRateLimiterBackend(
            max_keys=3,
            key_ttl_seconds=10,
            clock=clock,
            wall_clock=clock,
        )

        async def _exercise_refill() -> None:
            # Capacity 3 over 6 seconds -> 0.5 tokens/sec (2s per token).
            d1 = await backend.consume("client-a", limit=3, window_seconds=6)
            d2 = await backend.consume("client-a", limit=3, window_seconds=6)
            d3 = await backend.consume("client-a", limit=3, window_seconds=6)
            d4 = await backend.consume("client-a", limit=3, window_seconds=6)
            self.assertTrue(d1.allowed and d2.allowed and d3.allowed)
            self.assertEqual((d1.remaining, d2.remaining, d3.remaining), (2, 1, 0))
            self.assertFalse(d4.allowed)
            self.assertEqual(d4.remaining, 0)
            self.assertEqual(d4.retry_after_seconds, 2)

            clock.advance(2.0)
            d5 = await backend.consume("client-a", limit=3, window_seconds=6)
            d6 = await backend.consume("client-a", limit=3, window_seconds=6)
            self.assertTrue(d5.allowed)
            self.assertFalse(d6.allowed)

            # Bounded capacity (max_keys=3) evicts oldest keys without unbounded growth.
            await backend.consume("client-b", limit=3, window_seconds=6)
            await backend.consume("client-c", limit=3, window_seconds=6)
            await backend.consume("client-d", limit=3, window_seconds=6)
            self.assertEqual(backend.current_key_count(), 3)

            # Expiry removes stale keys cleanly.
            clock.advance(10.5)
            self.assertEqual(backend.current_key_count(), 0)

        anyio.run(_exercise_refill)

        # Concurrent requests must never exceed the configured token limit.
        conc_backend = InMemoryRateLimiterBackend(max_keys=100, key_ttl_seconds=60)

        def _hit(_i: int) -> bool:
            return anyio.run(conc_backend.consume, "burst-client", 5, 60).allowed

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(_hit, range(20)))
        self.assertEqual(sum(1 for ok in results if ok), 5)
        self.assertEqual(sum(1 for ok in results if not ok), 15)

    def test_redis_lua_semantics_and_shared_quota_across_app_instances(self) -> None:
        clock = _FakeClock(2_000.0)
        store = _SharedFakeRedisStore(clock)
        _, factory = _make_sqlite_session_factory()
        app_1 = create_app(
            _make_dev_settings(
                enable_rate_limiting=True,
                rate_limit_backend="redis",
                redis_url="redis://:secret_pw@redis:6379/0",
                rate_limit_readiness_limit=2,
                rate_limit_window_seconds=10,
            ),
            session_factory=factory,
            rate_limit_backend=RedisRateLimiterBackend(
                key_prefix="shared:rl", client=_FakeAsyncRedisClient(store)
            ),
        )
        app_2 = create_app(
            _make_dev_settings(
                enable_rate_limiting=True,
                rate_limit_backend="redis",
                redis_url="redis://:secret_pw@redis:6379/0",
                rate_limit_readiness_limit=2,
                rate_limit_window_seconds=10,
            ),
            session_factory=factory,
            rate_limit_backend=RedisRateLimiterBackend(
                key_prefix="shared:rl", client=_FakeAsyncRedisClient(store)
            ),
        )
        with _ASGITestClient(app_1) as c1, _ASGITestClient(app_2) as c2:
            res_1 = c1.get("/api/v1/health/ready", client=("203.0.113.10", 1111))
            res_2 = c2.get("/api/v1/health/ready", client=("203.0.113.10", 2222))
            res_3 = c1.get("/api/v1/health/ready", client=("203.0.113.10", 3333))
            self.assertEqual(res_1.status_code, 200)
            self.assertEqual(res_2.status_code, 200)
            self.assertEqual(res_3.status_code, 429)
            self.assertIn("redis.call('TIME')", TOKEN_BUCKET_LUA_SCRIPT)
            self.assertGreaterEqual(store.last_ttl_seconds or 0, 60)

        # Verify Lua script enforces capacity unconditionally even at zero elapsed time when limit shrinks.
        self.assertIn("tokens = math.min(capacity, tokens)", TOKEN_BUCKET_LUA_SCRIPT)
        shrink_store = _SharedFakeRedisStore(clock)
        shrink_backend = RedisRateLimiterBackend(
            key_prefix="shrink:rl", client=_FakeAsyncRedisClient(shrink_store)
        )

        async def _verify_shrink_clamp() -> None:
            d_high = await shrink_backend.consume("same-client", limit=10, window_seconds=60)
            self.assertTrue(d_high.allowed)
            self.assertEqual(d_high.remaining, 9)
            # Zero elapsed time, reduced capacity=3 -> existing 9.0 tokens clamp to 3.0 before consuming 1.
            d_low_1 = await shrink_backend.consume("same-client", limit=3, window_seconds=60)
            d_low_2 = await shrink_backend.consume("same-client", limit=3, window_seconds=60)
            d_low_3 = await shrink_backend.consume("same-client", limit=3, window_seconds=60)
            d_low_4 = await shrink_backend.consume("same-client", limit=3, window_seconds=60)
            self.assertEqual(
                (d_low_1.remaining, d_low_2.remaining, d_low_3.remaining),
                (2, 1, 0),
            )
            self.assertTrue(d_low_1.allowed and d_low_2.allowed and d_low_3.allowed)
            self.assertFalse(d_low_4.allowed)

        anyio.run(_verify_shrink_clamp)

        # Also verify RedisRateLimiterBackend.consume preserves credentials redaction on failure.
        store.fail_eval_with = RedisConnectionError(
            "Error contacting redis://:SuperSecretPass@redis:6379/0"
        )
        direct_backend = RedisRateLimiterBackend(
            redis_url="redis://:SuperSecretPass@redis:6379/0",
            key_prefix="err:rl",
            client=_FakeAsyncRedisClient(store),
        )
        with self.assertRaises(Exception) as exc_ctx:
            anyio.run(direct_backend.consume, "k", 2, 10)
        self.assertNotIn("SuperSecretPass", str(exc_ctx.exception))

    def test_circuit_breaker_transitions_recovery_and_fallback_failure_503(self) -> None:
        clock = _FakeClock(500.0)
        store = _SharedFakeRedisStore(clock)
        redis_client = _FakeAsyncRedisClient(store)
        primary = RedisRateLimiterBackend(key_prefix="cb:rl", client=redis_client)
        fallback = InMemoryRateLimiterBackend(
            max_keys=50, key_ttl_seconds=60, clock=clock, wall_clock=clock
        )
        cb = CircuitBreakingRateLimiter(
            primary=primary,
            fallback=fallback,
            failure_threshold=2,
            recovery_seconds=10.0,
            fallback_ratio=0.25,
            failure_mode="hybrid_fallback",
            clock=clock,
            wall_clock=clock,
        )

        async def _exercise_cb() -> None:
            # Closed initially.
            self.assertEqual(cb.state, CircuitState.CLOSED)
            ok = await cb.consume("corpus:ipv4:1.2.3.4", limit=8, window_seconds=60)
            self.assertTrue(ok.allowed and not ok.degraded)

            # Force Redis timeouts: 2 failures trip CLOSED -> OPEN; conservative fallback limit = floor(8 * 0.25) = 2.
            store.fail_eval_with = RedisTimeoutError("timed out")
            d1 = await cb.consume("corpus:ipv4:1.2.3.4", limit=8, window_seconds=60)
            self.assertEqual(cb.state, CircuitState.CLOSED)
            self.assertTrue(d1.degraded and d1.limit == 2 and d1.allowed)

            d2 = await cb.consume("corpus:ipv4:1.2.3.4", limit=8, window_seconds=60)
            self.assertEqual(cb.state, CircuitState.OPEN)
            self.assertTrue(d2.degraded and d2.limit == 2 and d2.allowed)

            # While OPEN, subsequent requests bypass Redis (eval_calls unchanged) and hit fallback cap (limit=2 -> 3rd denied).
            evals_before_open = store.eval_calls
            d3 = await cb.consume("corpus:ipv4:1.2.3.4", limit=8, window_seconds=60)
            self.assertFalse(d3.allowed)
            self.assertTrue(d3.degraded)
            self.assertEqual(store.eval_calls, evals_before_open)

            # Advance past recovery_seconds; failed health probe returns HALF_OPEN -> OPEN.
            clock.advance(11.0)
            store.fail_ping_with = RedisConnectionError("still down")
            d4 = await cb.consume("corpus:ipv4:1.2.3.4", limit=8, window_seconds=60)
            self.assertEqual(cb.state, CircuitState.OPEN)
            self.assertEqual(store.ping_calls, 1)
            self.assertTrue(d4.degraded)

            # Single-flight probe concurrency: only 1 probe hits Redis when OPEN expires.
            clock.advance(11.0)
            store.fail_ping_with = None
            store.fail_eval_with = None
            probe_gate = threading.Event()
            release_probe = threading.Event()
            orig_ping = primary.health_check

            async def _slow_ping() -> bool:
                probe_gate.set()
                while not release_probe.is_set():
                    await anyio.sleep(0.001)
                return await orig_ping()

            primary.health_check = _slow_ping  # type: ignore[method-assign]
            ping_calls_before = store.ping_calls
            results: list[object] = []

            async def _probe_caller() -> None:
                results.append(
                    await cb.consume("corpus:ipv4:9.9.9.9", limit=8, window_seconds=60)
                )

            async def _peer_caller() -> None:
                while not probe_gate.is_set():
                    await anyio.sleep(0.001)
                peer_res = await cb.consume(
                    "corpus:ipv4:8.8.8.8", limit=8, window_seconds=60
                )
                self.assertEqual(cb.state, CircuitState.HALF_OPEN)
                self.assertTrue(peer_res.degraded)
                results.append(peer_res)
                release_probe.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_probe_caller)
                tg.start_soon(_peer_caller)

            self.assertEqual(store.ping_calls - ping_calls_before, 1)
            self.assertEqual(cb.state, CircuitState.CLOSED)
            recovered = await cb.consume("corpus:ipv4:7.7.7.7", limit=8, window_seconds=60)
            self.assertFalse(recovered.degraded)
            self.assertEqual(recovered.limit, 8)

        anyio.run(_exercise_cb)

        # If both Redis AND fallback fail under hybrid_fallback, return sanitized HTTP 503.
        broken_fallback = MagicMock()
        broken_fallback.consume.side_effect = RuntimeError("memory_store_corrupt")
        broken_primary = RedisRateLimiterBackend(key_prefix="cb:rl", client=redis_client)
        store.fail_eval_with = RedisConnectionError("redis://:SecretFallbackPw@redis:6379/0")
        hybrid_broken_app = create_app(
            _make_dev_settings(
                cors_origins=("http://localhost:3000",),
                enable_rate_limiting=True,
                rate_limit_backend="redis",
                redis_url="redis://:SecretFallbackPw@redis:6379/0",
                rate_limit_failure_mode="hybrid_fallback",
            ),
            rate_limit_backend=broken_primary,
        )
        hybrid_broken_app.state.rate_limiter.backend.fallback = broken_fallback
        with _ASGITestClient(hybrid_broken_app) as client:
            resp = client.get(
                "/api/v1/health/ready",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-Request-ID": "rl-503-req",
                },
            )
            self.assertEqual(resp.status_code, 503)
            self.assertNotIn("SecretFallbackPw", resp.text)
            payload = ErrorResponse.model_validate(resp.json())
            self.assertEqual(payload.code, "SERVICE_UNAVAILABLE")
            self.assertEqual(payload.request_id, "rl-503-req")
            self.assertEqual(
                resp.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )

    def test_circuit_breaker_generation_guard_ignores_stale_completions(self) -> None:
        clock = _FakeClock(900.0)

        class _ScriptedPrimaryBackend:
            def __init__(self) -> None:
                self.stale_started = threading.Event()
                self.release_stale = threading.Event()
                self.stale_should_fail = True
                self.next_should_fail = False
                self.healthy = True

            async def consume(
                self, key: str, limit: int, window_seconds: int
            ) -> RateLimitDecision:
                if key == "stale-key":
                    self.stale_started.set()
                    while not self.release_stale.is_set():
                        await anyio.sleep(0.001)
                    if self.stale_should_fail:
                        raise RateLimitBackendUnavailableError("stale failure")
                    return RateLimitDecision(
                        allowed=True,
                        limit=limit,
                        remaining=limit - 1,
                        retry_after_seconds=0,
                        reset_epoch_seconds=int(clock() + window_seconds),
                    )
                if self.next_should_fail:
                    raise RateLimitBackendUnavailableError("fast failure")
                return RateLimitDecision(
                    allowed=True,
                    limit=limit,
                    remaining=limit - 1,
                    retry_after_seconds=0,
                    reset_epoch_seconds=int(clock() + window_seconds),
                )

            async def health_check(self) -> bool:
                return self.healthy

            async def close(self) -> None:
                return None

        # Scenario 1: Stale CLOSED failure arriving after OPEN -> HALF_OPEN -> CLOSED recovery
        # must NOT increment consecutive failures or reopen the recovered circuit (threshold=1).
        primary_a = _ScriptedPrimaryBackend()
        cb_a = CircuitBreakingRateLimiter(
            primary=primary_a,
            fallback=InMemoryRateLimiterBackend(clock=clock, wall_clock=clock),
            failure_threshold=1,
            recovery_seconds=5.0,
            fallback_ratio=0.5,
            failure_mode="hybrid_fallback",
            clock=clock,
            wall_clock=clock,
        )

        async def _verify_stale_failure_ignored() -> None:
            async def _run_stale() -> RateLimitDecision:
                return await cb_a.consume("stale-key", limit=8, window_seconds=60)

            async def _trip_and_recover() -> None:
                while not primary_a.stale_started.is_set():
                    await anyio.sleep(0.001)
                primary_a.next_should_fail = True
                degraded = await cb_a.consume("other-key", limit=8, window_seconds=60)
                self.assertEqual(cb_a.state, CircuitState.OPEN)
                self.assertTrue(degraded.degraded)

                clock.advance(6.0)
                primary_a.next_should_fail = False
                recovered = await cb_a.consume("probe-key", limit=8, window_seconds=60)
                self.assertEqual(cb_a.state, CircuitState.CLOSED)
                self.assertFalse(recovered.degraded)
                primary_a.release_stale.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_run_stale)
                tg.start_soon(_trip_and_recover)

            self.assertEqual(cb_a.state, CircuitState.CLOSED)
            self.assertEqual(cb_a._consecutive_failures, 0)
            after = await cb_a.consume("fresh-key", limit=8, window_seconds=60)
            self.assertFalse(after.degraded)

        anyio.run(_verify_stale_failure_ignored)

        # Scenario 2: Stale CLOSED success arriving after CLOSED -> OPEN must NOT close the circuit.
        primary_b = _ScriptedPrimaryBackend()
        primary_b.stale_should_fail = False
        cb_b = CircuitBreakingRateLimiter(
            primary=primary_b,
            fallback=InMemoryRateLimiterBackend(clock=clock, wall_clock=clock),
            failure_threshold=1,
            recovery_seconds=5.0,
            fallback_ratio=0.5,
            failure_mode="hybrid_fallback",
            clock=clock,
            wall_clock=clock,
        )

        async def _verify_stale_success_ignored() -> None:
            async def _run_stale_ok() -> RateLimitDecision:
                return await cb_b.consume("stale-key", limit=8, window_seconds=60)

            async def _trip_open() -> None:
                while not primary_b.stale_started.is_set():
                    await anyio.sleep(0.001)
                primary_b.next_should_fail = True
                degraded = await cb_b.consume("other-key", limit=8, window_seconds=60)
                self.assertEqual(cb_b.state, CircuitState.OPEN)
                self.assertTrue(degraded.degraded)
                primary_b.release_stale.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_run_stale_ok)
                tg.start_soon(_trip_open)

            self.assertEqual(cb_b.state, CircuitState.OPEN)

        anyio.run(_verify_stale_success_ignored)

    def test_unexpected_limiter_exception_normalized_to_sanitized_503_with_cors(self) -> None:
        class _ExplodingBackend:
            def __init__(self, *, should_explode: bool = True) -> None:
                self.should_explode = should_explode

            async def consume(
                self, key: str, limit: int, window_seconds: int
            ) -> RateLimitDecision:
                if self.should_explode:
                    raise RuntimeError(
                        "unexpected failure redis://:TopSecretErrPw@redis:6379/0"
                    )
                return RateLimitDecision(
                    allowed=True,
                    limit=limit,
                    remaining=limit - 1,
                    retry_after_seconds=0,
                    reset_epoch_seconds=1_800_000_000,
                )

            async def health_check(self) -> bool:
                return False

            async def close(self) -> None:
                return None

        _, base_factory = _make_sqlite_session_factory()
        session_calls = 0

        def _spy_factory() -> Session:
            nonlocal session_calls
            session_calls += 1
            return base_factory()

        exploding_backend = _ExplodingBackend(should_explode=True)
        app = create_app(
            _make_dev_settings(
                cors_origins=("http://localhost:3000",),
                enable_rate_limiting=True,
                rate_limit_backend="memory",
            ),
            session_factory=_spy_factory,  # type: ignore[arg-type]
            rate_limit_backend=exploding_backend,
        )

        @app.get("/_test/downstream-boom")
        def _downstream_boom() -> dict[str, str]:
            raise RuntimeError("downstream_secret_stack")

        with _ASGITestClient(app) as client:
            resp = client.get(
                "/api/v1/health/ready",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-Request-ID": "unexp-503-id",
                },
            )
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(session_calls, 0)
            self.assertNotIn("TopSecretErrPw", resp.text)
            self.assertNotIn("RuntimeError", resp.text)
            payload = ErrorResponse.model_validate(resp.json())
            self.assertEqual(payload.code, "SERVICE_UNAVAILABLE")
            self.assertEqual(payload.status, 503)
            self.assertEqual(payload.request_id, "unexp-503-id")
            self.assertEqual(
                resp.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )
            self.assertEqual(resp.headers.get("X-Request-ID"), "unexp-503-id")
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")

            # Allowed downstream route exceptions must still propagate to InnerErrorSafetyMiddleware (500), not 503.
            exploding_backend.should_explode = False
            downstream_resp = client.get(
                "/_test/downstream-boom",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-Request-ID": "down-500-id",
                },
            )
            self.assertEqual(downstream_resp.status_code, 500)
            self.assertEqual(
                downstream_resp.headers.get("access-control-allow-origin"),
                "http://localhost:3000",
            )
            self.assertIn("X-RateLimit-Limit", downstream_resp.headers)
            self.assertNotIn("downstream_secret_stack", downstream_resp.text)

    def test_client_identity_canonicalization_and_spoofed_header_resistance(self) -> None:
        self.assertEqual(extract_client_identity("203.0.113.5"), "ipv4:203.0.113.5")
        self.assertEqual(
            extract_client_identity("2001:db8:abcd:0012::1", ipv6_prefix=64),
            "ipv6:2001:db8:abcd:12::/64",
        )
        self.assertEqual(
            extract_client_identity("2001:db8:abcd:0012::ff99", ipv6_prefix=64),
            "ipv6:2001:db8:abcd:12::/64",
        )
        self.assertEqual(extract_client_identity(None), "unknown")
        self.assertEqual(extract_client_identity("not-an-ip"), "unknown")

        _, factory = _make_sqlite_session_factory()
        # With enable_proxy_headers=False, spoofed X-Forwarded-For / X-Real-IP are ignored.
        direct_app = create_app(
            _make_dev_settings(
                enable_proxy_headers=False,
                enable_rate_limiting=True,
                rate_limit_readiness_limit=1,
            ),
            session_factory=factory,
        )
        with _ASGITestClient(direct_app) as client:
            r1 = client.get(
                "/api/v1/health/ready",
                headers={"X-Forwarded-For": "198.51.100.1", "X-Real-IP": "198.51.100.2"},
                client=("203.0.113.20", 40000),
            )
            r2 = client.get(
                "/api/v1/health/ready",
                headers={"X-Forwarded-For": "198.51.100.99", "X-Real-IP": "198.51.100.98"},
                client=("203.0.113.20", 40001),
            )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 429)

        # With trusted proxy enabled, distinct downstream clients get isolated buckets while untrusted peers cannot spoof.
        proxied_app = create_app(
            _make_dev_settings(
                enable_proxy_headers=True,
                trusted_proxies=("10.0.0.0/8",),
                enable_rate_limiting=True,
                rate_limit_readiness_limit=1,
            ),
            session_factory=factory,
        )
        with _ASGITestClient(proxied_app) as client:
            c_a = client.get(
                "/api/v1/health/ready",
                headers={"X-Forwarded-For": "198.51.100.10"},
                client=("10.0.0.5", 50000),
            )
            c_b = client.get(
                "/api/v1/health/ready",
                headers={"X-Forwarded-For": "198.51.100.11"},
                client=("10.0.0.5", 50001),
            )
            c_a_second = client.get(
                "/api/v1/health/ready",
                headers={"X-Forwarded-For": "198.51.100.10"},
                client=("10.0.0.5", 50002),
            )
            self.assertEqual(c_a.status_code, 200)
            self.assertEqual(c_b.status_code, 200)
            self.assertEqual(c_a_second.status_code, 429)

    def test_route_classification_exemptions_strict_429_and_no_db_session_on_block(self) -> None:
        classifier = RouteRateLimitClassifier(api_v1_prefix="/api/v1")
        self.assertEqual(
            classifier.classify("OPTIONS", "/api/v1/analytics/batting").exempt, True
        )
        self.assertEqual(
            classifier.classify("GET", "/api/v1/health").tier, RateLimitTier.LIVENESS
        )
        self.assertEqual(
            classifier.classify("GET", "/api/v1/health").exempt, True
        )
        self.assertEqual(
            classifier.classify("GET", "/api/v1/health/ready").tier,
            RateLimitTier.READINESS,
        )
        for corpus_path in (
            "/api/v1/analytics/batting",
            "/api/v1/analytics/bowling",
            "/api/v1/analytics/fielding",
        ):
            self.assertEqual(
                classifier.classify("GET", corpus_path).tier, RateLimitTier.CORPUS
            )
        for entity_path in (
            "/api/v1/matches/123/analytics",
            "/api/v1/matches/by-source/335982/analytics",
            "/api/v1/matches/123/partnerships",
            "/api/v1/matches/by-source/335982/partnerships",
            "/api/v1/innings/55/analytics",
            "/api/v1/players/7/analytics/batting",
            "/api/v1/players/7/analytics/bowling",
            "/api/v1/players/7/analytics/fielding",
        ):
            self.assertEqual(
                classifier.classify("GET", entity_path).tier, RateLimitTier.ENTITY
            )
        for default_path in (
            "/api/v1/matches/123/extra",
            "/api/v1/analytics/unknown",
            "/openapi.json",
            "/docs",
        ):
            self.assertEqual(
                classifier.classify("GET", default_path).tier, RateLimitTier.DEFAULT
            )

        engine, base_factory = _make_sqlite_session_factory()
        Base.metadata.create_all(engine)  # type: ignore[arg-type]
        session_calls = 0

        def _counting_factory() -> Session:
            nonlocal session_calls
            session_calls += 1
            return base_factory()

        app = create_app(
            _make_dev_settings(
                cors_origins=("http://localhost:3000",),
                enable_rate_limiting=True,
                rate_limit_backend="memory",
                rate_limit_corpus_limit=2,
                rate_limit_entity_limit=4,
                rate_limit_window_seconds=60,
            ),
            session_factory=_counting_factory,  # type: ignore[arg-type]
        )

        try:
            with _ASGITestClient(app) as client:
                r1 = client.get(
                    "/api/v1/analytics/batting",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "rl-ok-1"},
                )
                r2 = client.get(
                    "/api/v1/analytics/batting",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "rl-ok-2"},
                )
                r3 = client.get(
                    "/api/v1/analytics/batting",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "rl-429-1"},
                )
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r1.headers.get("X-RateLimit-Limit"), "2")
                self.assertEqual(r1.headers.get("X-RateLimit-Remaining"), "1")
                self.assertEqual(r2.headers.get("X-RateLimit-Remaining"), "0")
                self.assertIn("X-RateLimit-Reset", r1.headers)

                # 3rd corpus request is blocked BEFORE get_db() runs.
                self.assertEqual(r3.status_code, 429)
                self.assertEqual(session_calls, 2)
                self.assertGreaterEqual(int(r3.headers.get("Retry-After", "0")), 1)
                self.assertEqual(r3.headers.get("X-RateLimit-Limit"), "2")
                self.assertEqual(r3.headers.get("X-RateLimit-Remaining"), "0")
                self.assertIn("X-RateLimit-Reset", r3.headers)
                self.assertEqual(
                    r3.headers.get("access-control-allow-origin"),
                    "http://localhost:3000",
                )
                self.assertEqual(r3.headers.get("X-Request-ID"), "rl-429-1")
                self.assertEqual(r3.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(r3.headers.get("X-Frame-Options"), "DENY")
                err = ErrorResponse.model_validate(r3.json())
                self.assertEqual(err.code, "RATE_LIMIT_EXCEEDED")
                self.assertEqual(err.status, 429)
                self.assertEqual(err.request_id, "rl-429-1")

                # Liveness and OPTIONS preflights remain exempt even while corpus quota is depleted.
                for _ in range(5):
                    health = client.get("/api/v1/health")
                    self.assertEqual(health.status_code, 200)
                    self.assertNotIn("X-RateLimit-Limit", health.headers)

                preflight = client.options(
                    "/api/v1/analytics/batting",
                    headers={
                        "Origin": "http://localhost:3000",
                        "Access-Control-Request-Method": "GET",
                    },
                )
                self.assertEqual(preflight.status_code, 200)
                self.assertEqual(
                    preflight.headers.get("access-control-allow-origin"),
                    "http://localhost:3000",
                )
        finally:
            engine.dispose()  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
