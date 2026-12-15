"""
Request-scoped read-only database and stateless analytics service dependencies.

Route integration contract:
    Route handlers must inject both ``db: Session = Depends(get_db)`` and
    ``service: MatchAnalyticsService = Depends(get_analytics_service)``, then
    pass ``db`` explicitly to service methods. ``get_db`` uses FastAPI's
    default per-request dependency caching so multiple ``Depends(get_db)``
    injections within one request resolve to the same read-only ``Session``.
"""

from __future__ import annotations

from collections.abc import Iterator
import logging

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from app.analytics.services.match_service import MatchAnalyticsService
from app.core.database import enforce_readonly_transaction, resolve_session_factory
from app.core.logging import API_LOGGER_NAME
from app.core.settings import Settings, get_settings

_logger = logging.getLogger(API_LOGGER_NAME)


def get_app_settings(request: Request) -> Settings:
    """Resolve application settings bound to app state, falling back to cached settings."""

    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


def _resolve_request_session_factory(
    request: Request,
    app_settings: Settings,
) -> sessionmaker[Session]:
    state_factory = getattr(request.app.state, "session_factory", None)
    if state_factory is not None:
        return state_factory
    factory, owned_engine = resolve_session_factory(app_settings, None)
    request.app.state.session_factory = factory
    if owned_engine is not None:
        request.app.state.owned_engine = owned_engine
    return factory


def get_db(
    request: Request,
    app_settings: Settings = Depends(get_app_settings),
) -> Iterator[Session]:
    """
    Yield a request-scoped read-only synchronous SQLAlchemy session.

    Guarantees:
    - Applies transaction-scoped read-only safety before the first query.
    - Never commits read-only API transactions.
    - Rolls back uncommitted work and reliably closes the session on teardown.
    """

    session_factory = _resolve_request_session_factory(request, app_settings)
    session = session_factory()
    try:
        enforce_readonly_transaction(
            session,
            statement_timeout_ms=app_settings.db_statement_timeout_ms,
        )
        yield session
    finally:
        try:
            session.rollback()
        except Exception:
            _logger.warning(
                "Error rolling back read-only API database session during teardown.",
                exc_info=True,
            )
        finally:
            session.close()


def get_analytics_service() -> MatchAnalyticsService:
    """
    Construct a fresh stateless ``MatchAnalyticsService`` per request.

    ``MatchAnalyticsService`` accepts only configuration dependencies and holds no
    database ``Session``; callers must inject ``db: Session = Depends(get_db)``
    separately and pass it to each service method call.
    """

    return MatchAnalyticsService()
