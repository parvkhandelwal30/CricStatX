from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import subprocess
import sys
import unittest
from unittest.mock import MagicMock
from urllib.parse import unquote, urlsplit

import anyio
from fastapi import Depends, Query, Request
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.api.errors import InvalidAnalyticsScopeError, ResourceNotFoundError
from app.api.middleware import resolve_request_id
from app.core.database import (
    ReadOnlyDatabaseViolationError,
    enforce_readonly_transaction,
)
from app.core.logging import API_LOGGER_NAME, configure_logging, sanitize_log_text
from app.core.settings import DEFAULT_DEV_DATABASE_URL, Environment, Settings
from app.database.config import DatabaseSettings
from app.database.models.league import League
from app.main import create_app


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
        self, url: str, *, headers: dict[str, str] | None = None
    ) -> _ASGIResponse:
        return self.request("GET", url, headers=headers)

    def options(
        self, url: str, *, headers: dict[str, str] | None = None
    ) -> _ASGIResponse:
        return self.request("OPTIONS", url, headers=headers)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> _ASGIResponse:
        parsed = urlsplit(url)
        raw_headers: list[tuple[bytes, bytes]] = [
            (b"host", b"testserver"),
        ]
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
            "scheme": "http",
            "path": decoded_path,
            "raw_path": raw_path_bytes,
            "query_string": parsed.query.encode("ascii"),
            "root_path": "",
            "headers": raw_headers,
            "client": ("127.0.0.1", 50000),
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
        )
        self.assertEqual(prod_default_cors.cors_origins, ())

        prod_explicit_cors = Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            DATABASE_URL="postgresql+psycopg://prod:pw@db:5432/cric",
            CORS_ORIGINS="https://app.cricstatx.com/, https://analytics.cricstatx.com",
        )
        self.assertEqual(
            prod_explicit_cors.cors_origins,
            ("https://app.cricstatx.com", "https://analytics.cricstatx.com"),
        )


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


if __name__ == "__main__":
    unittest.main()
