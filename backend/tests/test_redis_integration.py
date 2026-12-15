"""Live Redis integration tests for CricStatX rate-limiting infrastructure."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
import socket
import time
import unittest
from urllib.parse import unquote, urlsplit
import uuid

import anyio
import redis
import redis.asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.rate_limit import (
    CircuitState,
    RedisRateLimiterBackend,
    RateLimitBackendUnavailableError,
)
from app.core.settings import Environment, Settings
from app.database.base import Base
from app.main import create_app
from app.schemas.analytics.v1.common import ErrorResponse

DEFAULT_TEST_REDIS_URL = "redis://:cricstatx_test_redis_pw@127.0.0.1:16379/0"


def _is_live_redis_required() -> bool:
    return (
        os.environ.get("CRICSTATX_REQUIRE_LIVE_REDIS") == "1"
        or os.environ.get("CI") == "true"
        or os.environ.get("GITHUB_ACTIONS") == "true"
        or "CRICSTATX_TEST_REDIS_URL" in os.environ
    )


def _resolve_test_redis_url() -> str:
    return os.environ.get("CRICSTATX_TEST_REDIS_URL", DEFAULT_TEST_REDIS_URL)


@dataclass(frozen=True)
class _AsyncASGIResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def json(self) -> object:
        return json.loads(self.text)


async def _async_asgi_get(
    app: object,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    client: tuple[str, int] = ("203.0.113.10", 50000),
    scheme: str = "http",
) -> _AsyncASGIResponse:
    parsed = urlsplit(url)
    raw_headers: list[tuple[bytes, bytes]] = []
    if not (headers and any(k.lower() == "host" for k in headers)):
        raw_headers.append((b"host", b"testserver"))
    if headers:
        for k, v in headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": scheme,
        "path": unquote(parsed.path or "/"),
        "raw_path": (parsed.path or "/").encode("ascii"),
        "query_string": parsed.query.encode("ascii"),
        "root_path": "",
        "headers": raw_headers,
        "client": client,
        "server": ("testserver", 80),
    }

    status_code = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []
    sent_body = False

    async def _receive() -> dict[str, object]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, object]) -> None:
        nonlocal status_code
        msg_type = message["type"]
        if msg_type == "http.response.start":
            status_code = int(message["status"])  # type: ignore[arg-type]
            for raw_k, raw_v in message.get("headers", ()):  # type: ignore[assignment]
                resp_headers[raw_k.decode("latin-1").lower()] = raw_v.decode("latin-1")
        elif msg_type == "http.response.body":
            chunks.append(bytes(message.get("body", b"")))  # type: ignore[arg-type]

    await app(scope, _receive, _send)  # type: ignore[misc]
    return _AsyncASGIResponse(
        status_code=status_code,
        headers=resp_headers,
        content=b"".join(chunks),
    )


async def _async_shutdown_lifespan(app: object) -> list[str]:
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

    await app({"type": "lifespan", "asgi": {"version": "3.0"}}, _receive, _send)  # type: ignore[misc]
    return events


class _LocalTcpForwarder:
    """Async TCP forwarder proxying loopback connections to live Redis for outage/recovery tests."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = target_port
        self.port: int = 0
        self._server: asyncio.AbstractServer | None = None
        self._active_writers: set[asyncio.StreamWriter] = set()

    async def start(self, *, fixed_port: int = 0) -> int:
        async def _pipe(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                while True:
                    chunk = await reader.read(4096)
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
            except (OSError, asyncio.CancelledError):
                pass
            finally:
                try:
                    writer.close()
                except Exception:
                    pass

        async def _handle(
            client_reader: asyncio.StreamReader,
            client_writer: asyncio.StreamWriter,
        ) -> None:
            self._active_writers.add(client_writer)
            upstream_writer: asyncio.StreamWriter | None = None
            try:
                upstream_reader, upstream_writer = await asyncio.open_connection(
                    self.target_host, self.target_port
                )
                self._active_writers.add(upstream_writer)
                await asyncio.gather(
                    _pipe(client_reader, upstream_writer),
                    _pipe(upstream_reader, client_writer),
                    return_exceptions=True,
                )
            except OSError:
                try:
                    client_writer.close()
                except Exception:
                    pass
            finally:
                self._active_writers.discard(client_writer)
                if upstream_writer is not None:
                    self._active_writers.discard(upstream_writer)

        self._server = await asyncio.start_server(
            _handle, host="127.0.0.1", port=fixed_port
        )
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def stop(self) -> None:
        for writer in list(self._active_writers):
            try:
                writer.close()
            except Exception:
                pass
        self._active_writers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None


class LiveRedisRateLimiterIntegrationTests(unittest.TestCase):
    """Integration suite executing against an actual Redis 7+ instance."""

    redis_url: str
    sync_client: redis.Redis  # type: ignore[type-arg]

    def setUp(self) -> None:
        self.redis_url = _resolve_test_redis_url()
        try:
            self.sync_client = redis.Redis.from_url(
                self.redis_url,
                socket_timeout=1.0,
                socket_connect_timeout=1.0,
                decode_responses=False,
            )
            pong = self.sync_client.ping()
            if not pong:
                raise AssertionError("Redis PING returned falsy.")
        except (RedisError, OSError, AssertionError) as exc:
            try:
                self.sync_client.close()
            except Exception:
                pass
            if _is_live_redis_required():
                raise AssertionError(
                    f"Live Redis server is required for integration tests but unavailable ({type(exc).__name__})."
                ) from exc
            self.skipTest(
                f"Live Redis server unavailable for optional local run ({type(exc).__name__})."
            )

        self.addCleanup(self.sync_client.close)
        self.test_prefix = f"cricstatx:it:{uuid.uuid4().hex}"
        self.addCleanup(self._cleanup_test_keys)

    def _cleanup_test_keys(self) -> None:
        try:
            keys = list(self.sync_client.scan_iter(match=f"{self.test_prefix}:*"))
            if keys:
                self.sync_client.delete(*keys)
        except Exception:
            pass

    def _make_settings(self, **overrides: object) -> Settings:
        base: dict[str, object] = {
            "_env_file": None,
            "environment": Environment.TEST,
            "log_json": True,
            "log_level": "WARNING",
            "enable_rate_limiting": True,
            "rate_limit_backend": "redis",
            "redis_url": self.redis_url,
            "redis_key_prefix": self.test_prefix,
            "redis_socket_timeout_seconds": 0.5,
        }
        base.update(overrides)
        return Settings(**base)  # type: ignore[arg-type]

    def test_lua_token_bucket_refill_capacity_clamping_retry_reset_and_ttl(
        self,
    ) -> None:
        backend = RedisRateLimiterBackend(
            redis_url=self.redis_url,
            key_prefix=self.test_prefix,
            socket_timeout_seconds=0.5,
        )

        async def _scenario() -> None:
            try:
                self.assertTrue(await backend.health_check())
                now_before = int(time.time())

                # Capacity 2 over 2 seconds -> 1 token/sec.
                d1 = await backend.consume("refill-key", limit=2, window_seconds=2)
                d2 = await backend.consume("refill-key", limit=2, window_seconds=2)
                d3 = await backend.consume("refill-key", limit=2, window_seconds=2)
                self.assertTrue(d1.allowed and d2.allowed)
                self.assertEqual((d1.remaining, d2.remaining), (1, 0))
                self.assertFalse(d3.allowed)
                self.assertEqual(d3.remaining, 0)
                self.assertGreaterEqual(d3.retry_after_seconds, 1)
                self.assertGreaterEqual(d3.reset_epoch_seconds, now_before)

                # Verify TTL applied atomically in Redis (max(window * 2, 60)).
                ttl = self.sync_client.ttl(f"{self.test_prefix}:refill-key")
                self.assertGreater(ttl, 0)
                self.assertLessEqual(ttl, 60)

                # Wait slightly > 1s for 1 token refill against real Redis TIME.
                await asyncio.sleep(1.15)
                d4 = await backend.consume("refill-key", limit=2, window_seconds=2)
                self.assertTrue(d4.allowed)

                # Reduced-capacity clamping on an existing Redis hash key.
                c_high = await backend.consume("clamp-key", limit=10, window_seconds=60)
                self.assertTrue(c_high.allowed)
                self.assertEqual(c_high.remaining, 9)

                c_low_1 = await backend.consume("clamp-key", limit=3, window_seconds=60)
                c_low_2 = await backend.consume("clamp-key", limit=3, window_seconds=60)
                c_low_3 = await backend.consume("clamp-key", limit=3, window_seconds=60)
                c_low_4 = await backend.consume("clamp-key", limit=3, window_seconds=60)
                self.assertTrue(c_low_1.allowed and c_low_2.allowed and c_low_3.allowed)
                self.assertEqual(
                    (c_low_1.remaining, c_low_2.remaining, c_low_3.remaining),
                    (2, 1, 0),
                )
                self.assertFalse(c_low_4.allowed)
            finally:
                await backend.close()

        anyio.run(_scenario)

    def test_atomic_concurrent_consumption_against_live_redis(self) -> None:
        backend = RedisRateLimiterBackend(
            redis_url=self.redis_url,
            key_prefix=self.test_prefix,
            socket_timeout_seconds=1.0,
        )

        async def _scenario() -> None:
            try:
                decisions: list[bool] = []

                async def _worker() -> None:
                    res = await backend.consume(
                        "concurrent-client", limit=5, window_seconds=60
                    )
                    decisions.append(res.allowed)

                async with anyio.create_task_group() as tg:
                    for _ in range(15):
                        tg.start_soon(_worker)

                self.assertEqual(sum(1 for ok in decisions if ok), 5)
                self.assertEqual(sum(1 for ok in decisions if not ok), 10)
            finally:
                await backend.close()

        anyio.run(_scenario)

    def test_two_independent_app_instances_share_live_redis_quota_and_lifespan_closes_pool(
        self,
    ) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        session_factory = sessionmaker(
            bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
        )

        cfg = self._make_settings(
            cors_origins=("http://localhost:3000",),
            rate_limit_readiness_limit=2,
            rate_limit_window_seconds=60,
        )
        app_a = create_app(cfg, session_factory=session_factory)
        app_b = create_app(cfg, session_factory=session_factory)

        async def _scenario() -> None:
            try:
                r1 = await _async_asgi_get(
                    app_a,
                    "/api/v1/health/ready",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "it-1"},
                    client=("198.51.100.42", 1001),
                )
                r2 = await _async_asgi_get(
                    app_b,
                    "/api/v1/health/ready",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "it-2"},
                    client=("198.51.100.42", 1002),
                )
                r3 = await _async_asgi_get(
                    app_a,
                    "/api/v1/health/ready",
                    headers={"Origin": "http://localhost:3000", "X-Request-ID": "it-429"},
                    client=("198.51.100.42", 1003),
                )
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r3.status_code, 429)
                self.assertEqual(r3.headers.get("x-ratelimit-limit"), "2")
                self.assertEqual(r3.headers.get("x-ratelimit-remaining"), "0")
                self.assertGreaterEqual(int(r3.headers.get("retry-after", "0")), 1)
                self.assertEqual(
                    r3.headers.get("access-control-allow-origin"),
                    "http://localhost:3000",
                )
                err = ErrorResponse.model_validate(r3.json())
                self.assertEqual(err.code, "RATE_LIMIT_EXCEEDED")
                self.assertEqual(err.request_id, "it-429")
            finally:
                events_a = await _async_shutdown_lifespan(app_a)
                events_b = await _async_shutdown_lifespan(app_b)
                self.assertEqual(
                    events_a, ["lifespan.startup.complete", "lifespan.shutdown.complete"]
                )
                self.assertEqual(
                    events_b, ["lifespan.startup.complete", "lifespan.shutdown.complete"]
                )
                self.assertIsNone(app_a.state.rate_limiter.backend.primary._client)
                self.assertIsNone(app_b.state.rate_limiter.backend.primary._client)

        anyio.run(_scenario)

    def test_auth_timeouts_and_tls_connection_configuration(self) -> None:
        parsed = urlsplit(self.redis_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6379

        # Wrong password and unauthenticated URLs fail cleanly without leaking secrets.
        bad_auth_url = f"redis://:WrongRedisSecret999@{host}:{port}/0"
        no_auth_url = f"redis://{host}:{port}/0"

        # Silent TCP listener triggers socket_timeout cleanly.
        silent_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        silent_srv.bind(("127.0.0.1", 0))
        silent_srv.listen(1)
        silent_port = int(silent_srv.getsockname()[1])
        self.addCleanup(silent_srv.close)

        async def _scenario() -> None:
            for invalid_url in (bad_auth_url, no_auth_url):
                bad_backend = RedisRateLimiterBackend(
                    redis_url=invalid_url,
                    key_prefix=self.test_prefix,
                    socket_timeout_seconds=0.3,
                )
                try:
                    self.assertFalse(await bad_backend.health_check())
                    with self.assertRaises(RateLimitBackendUnavailableError) as ctx:
                        await bad_backend.consume("auth-test", limit=5, window_seconds=60)
                    self.assertNotIn("WrongRedisSecret999", str(ctx.exception))
                finally:
                    await bad_backend.close()

            # Verify timeout configuration bounds latency on unresponsive sockets.
            timeout_backend = RedisRateLimiterBackend(
                redis_url=f"redis://:SilentSecret@{host}:{silent_port}/0",
                key_prefix=self.test_prefix,
                socket_timeout_seconds=0.08,
            )
            try:
                started = time.monotonic()
                with self.assertRaises(RateLimitBackendUnavailableError) as t_ctx:
                    await timeout_backend.consume("timeout-test", limit=5, window_seconds=60)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 1.5)
                self.assertNotIn("SilentSecret", str(t_ctx.exception))
                client, _ = timeout_backend._get_client_and_script()
                kwargs = client.connection_pool.connection_kwargs
                self.assertEqual(kwargs["socket_timeout"], 0.08)
                self.assertEqual(kwargs["socket_connect_timeout"], 0.08)
                self.assertFalse(kwargs["retry_on_timeout"])
            finally:
                await timeout_backend.close()

            # Verify rediss:// TLS URL initializes SSLConnection cleanly and fails safe on non-TLS port.
            tls_url = f"rediss://:TlsSecretPw@{host}:{port}/0"
            tls_settings = self._make_settings(redis_url=tls_url)
            self.assertNotIn("TlsSecretPw", repr(tls_settings))
            tls_backend = RedisRateLimiterBackend(
                redis_url=tls_url,
                key_prefix=self.test_prefix,
                socket_timeout_seconds=0.2,
            )
            try:
                tls_client, _ = tls_backend._get_client_and_script()
                self.assertIs(
                    tls_client.connection_pool.connection_class,
                    aioredis.connection.SSLConnection,
                )
                with self.assertRaises(RateLimitBackendUnavailableError) as tls_ctx:
                    await tls_backend.consume("tls-test", limit=5, window_seconds=60)
                self.assertNotIn("TlsSecretPw", str(tls_ctx.exception))
            finally:
                await tls_backend.close()

        anyio.run(_scenario)

    def test_outage_circuit_breaker_fallback_and_automatic_recovery_against_live_redis(
        self,
    ) -> None:
        parsed = urlsplit(self.redis_url)
        target_host = parsed.hostname or "127.0.0.1"
        target_port = parsed.port or 6379
        password_part = f":{parsed.password}@" if parsed.password else ""
        db_part = parsed.path or "/0"

        async def _scenario() -> None:
            forwarder = _LocalTcpForwarder(target_host, target_port)
            proxy_port = await forwarder.start()
            proxied_url = f"redis://{password_part}127.0.0.1:{proxy_port}{db_part}"

            app = create_app(
                self._make_settings(
                    redis_url=proxied_url,
                    rate_limit_corpus_limit=8,
                    rate_limit_default_limit=8,
                    rate_limit_cb_failure_threshold=2,
                    rate_limit_cb_recovery_seconds=0.25,
                    rate_limit_fallback_ratio=0.25,
                    rate_limit_failure_mode="hybrid_fallback",
                )
            )
            cb = app.state.rate_limiter.backend

            try:
                # 1. Healthy baseline via forwarder -> real Redis (CLOSED, full limit=8).
                ok = await _async_asgi_get(app, "/api/v1/unknown-route")
                self.assertEqual(ok.status_code, 404)
                self.assertEqual(ok.headers.get("x-ratelimit-limit"), "8")
                self.assertEqual(cb.state, CircuitState.CLOSED)

                # 2. Simulate Redis outage -> 2 failures trip CLOSED -> OPEN with conservative fallback limit=2.
                await forwarder.stop()
                fb1 = await _async_asgi_get(
                    app, "/api/v1/unknown-route", client=("198.51.100.77", 1)
                )
                fb2 = await _async_asgi_get(
                    app, "/api/v1/unknown-route", client=("198.51.100.77", 2)
                )
                self.assertEqual(cb.state, CircuitState.OPEN)
                self.assertEqual(fb1.status_code, 404)
                self.assertEqual(fb1.headers.get("x-ratelimit-limit"), "2")
                self.assertEqual(fb2.headers.get("x-ratelimit-limit"), "2")

                fb3 = await _async_asgi_get(
                    app, "/api/v1/unknown-route", client=("198.51.100.77", 3)
                )
                self.assertEqual(fb3.status_code, 429)
                self.assertEqual(fb3.headers.get("x-ratelimit-limit"), "2")

                # 3. Restore Redis connectivity on the same port -> HALF_OPEN probe recovers -> CLOSED automatically.
                await forwarder.start(fixed_port=proxy_port)
                await asyncio.sleep(0.3)

                rec = await _async_asgi_get(
                    app, "/api/v1/unknown-route", client=("198.51.100.77", 4)
                )
                self.assertEqual(cb.state, CircuitState.CLOSED)
                self.assertEqual(rec.status_code, 404)
                self.assertEqual(rec.headers.get("x-ratelimit-limit"), "8")
            finally:
                await forwarder.stop()
                await _async_shutdown_lifespan(app)

        anyio.run(_scenario)


if __name__ == "__main__":
    unittest.main()
