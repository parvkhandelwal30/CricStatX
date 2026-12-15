from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models.match import Match
from app.database.session import SessionLocal
from app.etl.context import ETLContext
from app.etl.loader.match_loader import MatchLoader
from app.etl.logging.logger import logger
from app.etl.models.import_report import ImportResult, ImportStatus


class ImportService:
    """
    Coordinates the single-match CricStatX ETL pipeline.

    ImportService owns the database session and transaction for one
    match import. MatchLoader performs the ETL stages, while this
    service is responsible for committing a newly imported match or
    rolling back a failed import. Skipped matches do not commit.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session] = SessionLocal,
    ) -> None:
        self._session_factory = session_factory

    def import_match_with_result(
        self,
        file_path: Path,
    ) -> ImportResult:
        """
        Import a single Cricsheet match atomically and return an
        explicit ``ImportResult``.

        Matches already present by ``source_id`` return
        ``ImportStatus.SKIPPED`` without committing an empty transaction.
        """
        logger.info("=" * 60)
        logger.info("Starting match import")
        logger.info("File: %s", file_path)
        logger.info("=" * 60)

        session = self._session_factory()

        try:
            context = ETLContext(session)
            loader = MatchLoader(context)

            result = loader.load_with_result(file_path)

            if result.status == ImportStatus.SKIPPED:
                logger.info(
                    "Match already exists (source_id=%s); skipped.",
                    result.match.source_id,
                )
                logger.info("=" * 60)
                return result

            session.commit()

            logger.info("✓ Match transaction committed")
            logger.info("=" * 60)
            logger.info("Match import completed successfully")
            logger.info("=" * 60)

            return result

        except Exception:
            session.rollback()

            logger.exception(
                "Match import failed. Transaction rolled back."
            )

            raise

        finally:
            session.close()

    def import_match(
        self,
        file_path: Path,
    ) -> Match:
        """
        Import a single Cricsheet match atomically.

        Preserved for callers expecting ``Match`` directly.
        """
        return self.import_match_with_result(file_path).match