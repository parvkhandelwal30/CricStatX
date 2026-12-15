"""Synchronous SQLAlchemy session helpers and read-only enforcement for API requests."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings


class ReadOnlyDatabaseViolationError(RuntimeError):
    """Raised when an API read-only session attempts to flush mutations or commit."""


def _reject_readonly_flush(session: Session, _flush_context: object, _instances: object) -> None:
    if session.new or session.dirty or session.deleted:
        raise ReadOnlyDatabaseViolationError(
            "Write operations (flush of pending changes) are forbidden on read-only API sessions."
        )


def _reject_readonly_commit(_session: Session) -> None:
    raise ReadOnlyDatabaseViolationError(
        "Commit operations are forbidden on read-only API sessions."
    )


def get_session_dialect_name(session: Session) -> str:
    """Safely return the bound SQLAlchemy dialect name (or empty string if unbound)."""

    bind = getattr(session, "bind", None)
    if bind is None and isinstance(session, Session):
        try:
            bind = session.get_bind()
        except Exception:
            bind = None
    if bind is None:
        return ""
    dialect = getattr(bind, "dialect", None)
    return str(getattr(dialect, "name", "") or "").lower()


def enforce_readonly_transaction(
    session: Session,
    *,
    statement_timeout_ms: int = 0,
) -> bool:
    """
    Apply transaction-scoped read-only safety guarantees before the first query:

    - Attach per-session ORM ``before_flush`` and ``before_commit`` write guards
      (without mutating global SQLAlchemy Session or Engine state).
    - On PostgreSQL backends, execute ``SET TRANSACTION READ ONLY`` (and
      ``SET LOCAL statement_timeout`` when configured), which applies strictly to
      the active transaction and automatically clears on rollback without leaking
      into pooled connections.
    - Non-PostgreSQL backends (such as SQLite in tests) skip PostgreSQL-only
      transaction SQL rather than setting connection-wide PRAGMAs.

    Returns ``True`` when PostgreSQL database-level ``SET TRANSACTION READ ONLY``
    was executed, otherwise ``False``.
    """

    if isinstance(session, Session):
        if not event.contains(session, "before_flush", _reject_readonly_flush):
            event.listen(session, "before_flush", _reject_readonly_flush)
        if not event.contains(session, "before_commit", _reject_readonly_commit):
            event.listen(session, "before_commit", _reject_readonly_commit)

    if get_session_dialect_name(session) != "postgresql":
        return False

    session.execute(text("SET TRANSACTION READ ONLY"))
    if isinstance(statement_timeout_ms, int) and not isinstance(
        statement_timeout_ms, bool
    ) and statement_timeout_ms > 0:
        session.execute(
            text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        )
    return True


def resolve_session_factory(
    app_settings: Settings,
    explicit_factory: sessionmaker[Session] | None = None,
) -> tuple[sessionmaker[Session], Engine | None]:
    """
    Return the session factory to use for API requests alongside any newly
    constructed engine owned by the application lifecycle.

    Reuses the existing ``app.database.session.SessionLocal`` whenever settings
    match the shared database engine configuration so no unnecessary second
    engine is created.
    """

    if explicit_factory is not None:
        return explicit_factory, None

    from app.database.config import settings as database_config_settings
    from app.database.session import SessionLocal

    if (
        app_settings.database_url == database_config_settings.database_url
        and app_settings.db_pool_pre_ping
        and not app_settings.db_echo
    ):
        return SessionLocal, None

    custom_engine = create_engine(
        app_settings.database_url,
        echo=app_settings.db_echo,
        future=True,
        pool_pre_ping=app_settings.db_pool_pre_ping,
    )
    custom_factory = sessionmaker(
        bind=custom_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    return custom_factory, custom_engine


def check_database_readiness(session: Session) -> None:
    """Execute minimal read-only connectivity probe ``SELECT 1``."""

    session.execute(text("SELECT 1")).scalar_one()
