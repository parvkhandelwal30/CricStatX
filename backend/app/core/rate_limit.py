"""Token-bucket rate-limiting backends, circuit breaker, and route/client classification."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import ipaddress
import logging
import math
import re
import threading
import time
from typing import Any, Literal, Protocol

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.logging import API_LOGGER_NAME, sanitize_log_text
from app.core.settings import Settings

_logger = logging.getLogger(API_LOGGER_NAME)

TOKEN_BUCKET_LUA_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local window_seconds = tonumber(ARGV[2])
local ttl_seconds = tonumber(ARGV[3])

local time_parts = redis.call('TIME')
local now = tonumber(time_parts[1]) + (tonumber(time_parts[2]) / 1000000.0)
local rate = capacity / window_seconds

local data = redis.call('HMGET', key, 'tokens', 'last_refill')
local tokens = tonumber(data[1])
local last_refill = tonumber(data[2])

if tokens == nil or last_refill == nil then
    tokens = capacity
    last_refill = now
else
    local elapsed = now - last_refill
    if elapsed > 0 then
        tokens = tokens + elapsed * rate
    end
    tokens = math.min(capacity, tokens)
    last_refill = now
end

local allowed = 0
local retry_after = 0
if tokens >= 1.0 then
    allowed = 1
    tokens = tokens - 1.0
else
    local deficit = 1.0 - tokens
    retry_after = math.max(1, math.ceil(deficit / rate))
end

local remaining = math.max(0, math.floor(tokens))
local reset_after = 0
if tokens < capacity then
    reset_after = math.ceil((capacity - tokens) / rate)
end
local reset_epoch = math.ceil(now + reset_after)

redis.call('HSET', key, 'tokens', string.format('%.6f', tokens), 'last_refill', string.format('%.6f', last_refill))
redis.call('EXPIRE', key, ttl_seconds)

return {allowed, remaining, retry_after, reset_epoch}
"""


class RateLimitTier(str, Enum):
    """Explicit endpoint quota tiers matching analytics query cost profiles."""

    EXEMPT = "exempt"
    LIVENESS = "liveness"
    READINESS = "readiness"
    CORPUS = "corpus"
    ENTITY = "entity"
    DEFAULT = "default"


class CircuitState(str, Enum):
    """Process-local circuit-breaker states guarding primary Redis calls."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class RateLimitBackendUnavailableError(RuntimeError):
    """Raised when rate-limiting cannot safely evaluate or fall back."""


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of a single token-bucket check-and-consume evaluation."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int
    reset_epoch_seconds: int
    degraded: bool = False


@dataclass(frozen=True)
class RateLimitRouteClassification:
    """Classified quota tier and exempt status for an incoming HTTP method/path."""

    tier: RateLimitTier
    exempt: bool


class RateLimiterBackend(Protocol):
    """Backend protocol for single-key atomic token-bucket rate limiting."""

    async def consume(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision: ...

    async def health_check(self) -> bool: ...

    async def close(self) -> None: ...


@dataclass
class _MemoryBucket:
    tokens: float
    last_refill: float
    expires_at: float


class InMemoryRateLimiterBackend:
    """
    Thread-safe, bounded-memory token-bucket rate limiter for tests, local
    development, and degraded circuit-breaker fallback.
    """

    def __init__(
        self,
        *,
        max_keys: int = 10_000,
        key_ttl_seconds: int = 300,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1.")
        if key_ttl_seconds < 1:
            raise ValueError("key_ttl_seconds must be >= 1.")
        self.max_keys = max_keys
        self.key_ttl_seconds = key_ttl_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, _MemoryBucket] = OrderedDict()

    def _evict_expired(self, now: float) -> None:
        expired_keys = [
            bucket_key
            for bucket_key, bucket in self._buckets.items()
            if bucket.expires_at <= now
        ]
        for bucket_key in expired_keys:
            self._buckets.pop(bucket_key, None)

    async def consume(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be >= 1.")

        rate = limit / float(window_seconds)
        with self._lock:
            now = self._clock()
            now_wall = self._wall_clock()
            bucket = self._buckets.get(key)
            if bucket is not None and bucket.expires_at <= now:
                self._buckets.pop(key, None)
                bucket = None

            if bucket is None:
                # Sweep expired keys before enforcing LRU capacity bound.
                self._evict_expired(now)
                while len(self._buckets) >= self.max_keys:
                    self._buckets.popitem(last=False)
                tokens = float(limit)
                last_refill = now
            else:
                elapsed = max(0.0, now - bucket.last_refill)
                tokens = min(float(limit), bucket.tokens + elapsed * rate)
                last_refill = now

            if tokens >= 1.0:
                tokens -= 1.0
                allowed = True
                retry_after = 0
            else:
                allowed = False
                deficit = 1.0 - tokens
                retry_after = max(1, math.ceil(deficit / rate))

            remaining = max(0, math.floor(tokens))
            reset_after = (
                math.ceil((float(limit) - tokens) / rate)
                if tokens < float(limit)
                else 0
            )
            reset_epoch = math.ceil(now_wall + reset_after)

            self._buckets[key] = _MemoryBucket(
                tokens=tokens,
                last_refill=last_refill,
                expires_at=now + float(self.key_ttl_seconds),
            )
            self._buckets.move_to_end(key, last=True)

            return RateLimitDecision(
                allowed=allowed,
                limit=limit,
                remaining=remaining,
                retry_after_seconds=retry_after,
                reset_epoch_seconds=reset_epoch,
            )

    def current_key_count(self) -> int:
        """Return currently retained key count after pruning expired buckets."""

        with self._lock:
            self._evict_expired(self._clock())
            return len(self._buckets)

    async def health_check(self) -> bool:
        return True

    async def close(self) -> None:
        with self._lock:
            self._buckets.clear()


class RedisRateLimiterBackend:
    """
    Shared Redis-backed atomic token-bucket rate limiter using a server-side
    Lua script and strict socket/connection timeouts.
    """

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        key_prefix: str = "cricstatx:rl",
        socket_timeout_seconds: float = 0.1,
        client: Any = None,
    ) -> None:
        if client is None and not redis_url:
            raise ValueError("Either redis_url or an explicit client is required.")
        self._redis_url = redis_url
        self.key_prefix = key_prefix
        self.socket_timeout_seconds = socket_timeout_seconds
        self._explicit_client = client is not None
        self._client: Any = client
        self._script: Any = None

    def _get_client_and_script(self) -> tuple[Any, Any]:
        if self._client is None:
            assert self._redis_url is not None
            self._client = aioredis.Redis.from_url(
                self._redis_url,
                socket_timeout=self.socket_timeout_seconds,
                socket_connect_timeout=self.socket_timeout_seconds,
                retry_on_timeout=False,
                health_check_interval=30,
                decode_responses=False,
            )
        if self._script is None:
            self._script = self._client.register_script(TOKEN_BUCKET_LUA_SCRIPT)
        return self._client, self._script

    async def consume(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be >= 1.")

        full_key = f"{self.key_prefix}:{key}"
        ttl_seconds = max(window_seconds * 2, 60)
        try:
            _, script = self._get_client_and_script()
            raw_result = await script(
                keys=[full_key],
                args=[limit, window_seconds, ttl_seconds],
            )
            allowed_int, remaining_int, retry_after_int, reset_epoch_int = (
                int(raw_result[0]),
                int(raw_result[1]),
                int(raw_result[2]),
                int(raw_result[3]),
            )
        except (RedisError, OSError, TimeoutError, ValueError, TypeError, IndexError) as exc:
            _logger.warning(
                "Redis rate-limit consume failed: %s",
                sanitize_log_text(type(exc).__name__),
                extra={
                    "event": "rate_limit_redis_error",
                    "error_code": "REDIS_RATE_LIMIT_ERROR",
                },
            )
            raise RateLimitBackendUnavailableError(
                "Primary Redis rate-limiter backend failed."
            ) from exc

        return RateLimitDecision(
            allowed=allowed_int == 1,
            limit=limit,
            remaining=max(0, remaining_int),
            retry_after_seconds=max(1, retry_after_int) if allowed_int != 1 else 0,
            reset_epoch_seconds=reset_epoch_int,
        )

    async def health_check(self) -> bool:
        try:
            client, _ = self._get_client_and_script()
            return bool(await client.ping())
        except (RedisError, OSError, TimeoutError) as exc:
            _logger.warning(
                "Redis rate-limit health probe failed: %s",
                sanitize_log_text(type(exc).__name__),
                extra={
                    "event": "rate_limit_redis_probe_failed",
                    "error_code": "REDIS_HEALTH_PROBE_FAILED",
                },
            )
            return False

    async def close(self) -> None:
        if self._client is not None and not self._explicit_client:
            close_fn = getattr(self._client, "aclose", None)
            if callable(close_fn):
                await close_fn()
            else:
                await self._client.close()
            self._client = None
            self._script = None


class CircuitBreakingRateLimiter:
    """
    Process-local circuit breaker coordinating primary Redis rate limiting,
    single-flight HALF_OPEN recovery probes, and conservative local fallback.
    """

    def __init__(
        self,
        *,
        primary: RateLimiterBackend,
        fallback: RateLimiterBackend | None,
        failure_threshold: int = 3,
        recovery_seconds: float = 15.0,
        fallback_ratio: float = 0.25,
        failure_mode: Literal[
            "hybrid_fallback", "fail_closed", "fail_open"
        ] = "hybrid_fallback",
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self.fallback_ratio = fallback_ratio
        self.failure_mode = failure_mode
        self._clock = clock
        self._wall_clock = wall_clock

        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._generation = 0
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    def _begin_call(self) -> tuple[Literal["primary", "probe", "degraded"], int]:
        with self._lock:
            if self._state == CircuitState.CLOSED:
                return "primary", self._generation
            if self._state == CircuitState.OPEN:
                now = self._clock()
                if (
                    self._opened_at is not None
                    and (now - self._opened_at) >= self.recovery_seconds
                    and not self._probe_in_flight
                ):
                    self._state = CircuitState.HALF_OPEN
                    self._probe_in_flight = True
                    self._generation += 1
                    _logger.info(
                        "Rate-limit circuit breaker transitioning OPEN -> HALF_OPEN for Redis probe",
                        extra={
                            "event": "rate_limit_circuit_transition",
                            "circuit_state": CircuitState.HALF_OPEN.value,
                        },
                    )
                    return "probe", self._generation
                return "degraded", self._generation
            # HALF_OPEN: only the single in-flight probe touches Redis; peers use degraded path.
            return "degraded", self._generation

    def _record_primary_success(self, captured_generation: int) -> None:
        with self._lock:
            if captured_generation != self._generation:
                return
            prev_state = self._state
            self._consecutive_failures = 0
            self._opened_at = None
            self._probe_in_flight = False
            if prev_state != CircuitState.CLOSED:
                self._state = CircuitState.CLOSED
                self._generation += 1
                _logger.info(
                    "Rate-limit circuit breaker recovered -> CLOSED",
                    extra={
                        "event": "rate_limit_circuit_transition",
                        "circuit_state": CircuitState.CLOSED.value,
                    },
                )

    def _record_primary_failure(
        self, *, from_probe: bool, captured_generation: int
    ) -> None:
        with self._lock:
            if captured_generation != self._generation:
                return
            now = self._clock()
            if from_probe:
                self._probe_in_flight = False
                self._state = CircuitState.OPEN
                self._opened_at = now
                self._consecutive_failures = self.failure_threshold
                self._generation += 1
                _logger.warning(
                    "Rate-limit Redis recovery probe failed; circuit HALF_OPEN -> OPEN",
                    extra={
                        "event": "rate_limit_circuit_transition",
                        "circuit_state": CircuitState.OPEN.value,
                    },
                )
                return

            self._consecutive_failures += 1
            if (
                self._state == CircuitState.CLOSED
                and self._consecutive_failures >= self.failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = now
                self._generation += 1
                _logger.warning(
                    "Rate-limit Redis consecutive failure threshold reached; circuit CLOSED -> OPEN",
                    extra={
                        "event": "rate_limit_circuit_transition",
                        "circuit_state": CircuitState.OPEN.value,
                    },
                )

    def _release_probe_on_abort(self, captured_generation: int) -> None:
        with self._lock:
            if captured_generation != self._generation:
                return
            if self._probe_in_flight:
                self._probe_in_flight = False
                if self._state == CircuitState.HALF_OPEN:
                    self._state = CircuitState.OPEN
                    self._opened_at = self._clock()
                    self._generation += 1

    async def _execute_degraded(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        if self.failure_mode == "fail_closed":
            raise RateLimitBackendUnavailableError(
                "Primary rate-limiting backend unavailable under fail_closed policy."
            )
        if self.failure_mode == "fail_open":
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=limit,
                retry_after_seconds=0,
                reset_epoch_seconds=math.ceil(self._wall_clock() + window_seconds),
                degraded=True,
            )

        # Approved hybrid fallback: conservative process-local bounded quota.
        if self.fallback is None:
            raise RateLimitBackendUnavailableError(
                "No fallback rate-limiter backend configured."
            )
        conservative_limit = max(1, math.floor(limit * self.fallback_ratio))
        try:
            decision = await self.fallback.consume(
                key, conservative_limit, window_seconds
            )
        except Exception as exc:
            _logger.error(
                "Degraded fallback rate limiter failed; failing closed with 503",
                extra={
                    "event": "rate_limit_fallback_error",
                    "error_code": "RATE_LIMIT_UNAVAILABLE",
                },
            )
            raise RateLimitBackendUnavailableError(
                "Rate-limiting fallback backend failed."
            ) from exc

        return RateLimitDecision(
            allowed=decision.allowed,
            limit=decision.limit,
            remaining=decision.remaining,
            retry_after_seconds=decision.retry_after_seconds,
            reset_epoch_seconds=decision.reset_epoch_seconds,
            degraded=True,
        )

    async def consume(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        mode, captured_generation = self._begin_call()
        if mode == "degraded":
            return await self._execute_degraded(key, limit, window_seconds)

        is_probe = mode == "probe"
        try:
            if is_probe:
                healthy = await self.primary.health_check()
                if not healthy:
                    self._record_primary_failure(
                        from_probe=True, captured_generation=captured_generation
                    )
                    return await self._execute_degraded(key, limit, window_seconds)
            decision = await self.primary.consume(key, limit, window_seconds)
        except RateLimitBackendUnavailableError:
            self._record_primary_failure(
                from_probe=is_probe, captured_generation=captured_generation
            )
            return await self._execute_degraded(key, limit, window_seconds)
        except BaseException:
            if is_probe:
                self._release_probe_on_abort(captured_generation)
            raise

        self._record_primary_success(captured_generation)
        return decision

    async def close(self) -> None:
        try:
            await self.primary.close()
        finally:
            if self.fallback is not None:
                await self.fallback.close()


def extract_client_identity(
    client_host: str | None,
    *,
    ipv6_prefix: int = 64,
) -> str:
    """
    Canonicalize trusted peer IP identity into stable rate-limit buckets.

    Never reads raw ``X-Forwarded-For`` or ``X-Real-IP`` headers; assumes
    ``ProxyHeadersMiddleware`` has already resolved ``request.client.host``.
    """

    if not client_host:
        return "unknown"
    candidate = client_host.strip()
    if not candidate:
        return "unknown"
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv4Address):
        return f"ipv4:{addr}"
    network = ipaddress.ip_network(f"{addr}/{ipv6_prefix}", strict=False)
    return f"ipv6:{network}"


class RouteRateLimitClassifier:
    """Explicit method/path classifier mapping v1 endpoints to quota tiers."""

    def __init__(self, *, api_v1_prefix: str = "/api/v1") -> None:
        prefix = api_v1_prefix.rstrip("/")
        escaped_prefix = re.escape(prefix)
        self._liveness_path = f"{prefix}/health"
        self._readiness_path = f"{prefix}/health/ready"
        self._corpus_paths = frozenset(
            {
                f"{prefix}/analytics/batting",
                f"{prefix}/analytics/bowling",
                f"{prefix}/analytics/fielding",
            }
        )
        self._entity_patterns = (
            re.compile(rf"^{escaped_prefix}/matches/[^/]+/analytics$"),
            re.compile(rf"^{escaped_prefix}/matches/by-source/[^/]+/analytics$"),
            re.compile(rf"^{escaped_prefix}/matches/[^/]+/partnerships$"),
            re.compile(rf"^{escaped_prefix}/matches/by-source/[^/]+/partnerships$"),
            re.compile(rf"^{escaped_prefix}/innings/[^/]+/analytics$"),
            re.compile(
                rf"^{escaped_prefix}/players/[^/]+/analytics/(?:batting|bowling|fielding)$"
            ),
        )

    def classify(self, method: str, path: str) -> RateLimitRouteClassification:
        upper_method = method.upper()
        if upper_method == "OPTIONS":
            return RateLimitRouteClassification(tier=RateLimitTier.EXEMPT, exempt=True)
        if upper_method in ("GET", "HEAD"):
            if path == self._liveness_path:
                return RateLimitRouteClassification(
                    tier=RateLimitTier.LIVENESS, exempt=True
                )
            if path == self._readiness_path:
                return RateLimitRouteClassification(
                    tier=RateLimitTier.READINESS, exempt=False
                )
            if path in self._corpus_paths:
                return RateLimitRouteClassification(
                    tier=RateLimitTier.CORPUS, exempt=False
                )
            if any(pattern.fullmatch(path) for pattern in self._entity_patterns):
                return RateLimitRouteClassification(
                    tier=RateLimitTier.ENTITY, exempt=False
                )
        return RateLimitRouteClassification(tier=RateLimitTier.DEFAULT, exempt=False)


class AppRateLimiter:
    """High-level rate-limit evaluator wiring route policy, client identity, and backend."""

    def __init__(
        self,
        *,
        app_settings: Settings,
        backend: RateLimiterBackend | CircuitBreakingRateLimiter,
    ) -> None:
        self.settings = app_settings
        self.backend = backend
        self.classifier = RouteRateLimitClassifier(
            api_v1_prefix=app_settings.api_v1_prefix
        )
        self._tier_limits: dict[RateLimitTier, int] = {
            RateLimitTier.CORPUS: app_settings.rate_limit_corpus_limit,
            RateLimitTier.ENTITY: app_settings.rate_limit_entity_limit,
            RateLimitTier.READINESS: app_settings.rate_limit_readiness_limit,
            RateLimitTier.DEFAULT: app_settings.rate_limit_default_limit,
        }

    def classify(self, method: str, path: str) -> RateLimitRouteClassification:
        return self.classifier.classify(method, path)

    def limit_for_tier(self, tier: RateLimitTier) -> int:
        return self._tier_limits.get(tier, self.settings.rate_limit_default_limit)

    async def evaluate(
        self,
        *,
        method: str,
        path: str,
        client_host: str | None,
    ) -> tuple[RateLimitRouteClassification, RateLimitDecision | None]:
        classification = self.classifier.classify(method, path)
        if classification.exempt:
            return classification, None

        identity = extract_client_identity(
            client_host, ipv6_prefix=self.settings.rate_limit_ipv6_prefix
        )
        bucket_key = f"{classification.tier.value}:{identity}"
        limit = self.limit_for_tier(classification.tier)
        decision = await self.backend.consume(
            bucket_key,
            limit,
            self.settings.rate_limit_window_seconds,
        )
        return classification, decision

    async def close(self) -> None:
        await self.backend.close()


def build_rate_limiter_from_settings(
    app_settings: Settings,
    *,
    primary_backend: RateLimiterBackend | None = None,
    fallback_backend: RateLimiterBackend | None = None,
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
) -> AppRateLimiter | None:
    """Construct the configured ``AppRateLimiter`` when rate limiting is enabled."""

    if not app_settings.enable_rate_limiting:
        return None

    if primary_backend is not None:
        backend: RateLimiterBackend | CircuitBreakingRateLimiter
        if app_settings.rate_limit_backend == "redis":
            resolved_fallback = (
                fallback_backend
                if fallback_backend is not None
                else InMemoryRateLimiterBackend(
                    max_keys=app_settings.rate_limit_memory_max_keys,
                    key_ttl_seconds=app_settings.rate_limit_memory_key_ttl_seconds,
                    clock=clock,
                    wall_clock=wall_clock,
                )
            )
            backend = CircuitBreakingRateLimiter(
                primary=primary_backend,
                fallback=resolved_fallback,
                failure_threshold=app_settings.rate_limit_cb_failure_threshold,
                recovery_seconds=app_settings.rate_limit_cb_recovery_seconds,
                fallback_ratio=app_settings.rate_limit_fallback_ratio,
                failure_mode=app_settings.rate_limit_failure_mode,
                clock=clock,
                wall_clock=wall_clock,
            )
        else:
            backend = primary_backend
        return AppRateLimiter(app_settings=app_settings, backend=backend)

    if app_settings.rate_limit_backend == "memory":
        memory_backend = InMemoryRateLimiterBackend(
            max_keys=app_settings.rate_limit_memory_max_keys,
            key_ttl_seconds=app_settings.rate_limit_memory_key_ttl_seconds,
            clock=clock,
            wall_clock=wall_clock,
        )
        return AppRateLimiter(app_settings=app_settings, backend=memory_backend)

    redis_primary = RedisRateLimiterBackend(
        redis_url=app_settings.redis_url,
        key_prefix=app_settings.redis_key_prefix,
        socket_timeout_seconds=app_settings.redis_socket_timeout_seconds,
    )
    resolved_fallback = (
        fallback_backend
        if fallback_backend is not None
        else InMemoryRateLimiterBackend(
            max_keys=app_settings.rate_limit_memory_max_keys,
            key_ttl_seconds=app_settings.rate_limit_memory_key_ttl_seconds,
            clock=clock,
            wall_clock=wall_clock,
        )
    )
    cb_backend = CircuitBreakingRateLimiter(
        primary=redis_primary,
        fallback=resolved_fallback,
        failure_threshold=app_settings.rate_limit_cb_failure_threshold,
        recovery_seconds=app_settings.rate_limit_cb_recovery_seconds,
        fallback_ratio=app_settings.rate_limit_fallback_ratio,
        failure_mode=app_settings.rate_limit_failure_mode,
        clock=clock,
        wall_clock=wall_clock,
    )
    return AppRateLimiter(app_settings=app_settings, backend=cb_backend)
