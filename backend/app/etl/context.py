from __future__ import annotations

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.database.models.player import Player

from app.database.repositories.innings_repository import InningsRepository
from app.database.repositories.league_repository import LeagueRepository
from app.database.repositories.match_repository import MatchRepository
from app.database.repositories.player_repository import PlayerRepository
from app.database.repositories.season_repository import SeasonRepository
from app.database.repositories.team_repository import TeamRepository
from app.database.repositories.venue_repository import VenueRepository
from app.etl.logging import logger


class ETLContext:
    """
    Execution context for a single ETL import.

    The context owns the SQLAlchemy session, exposes the project
    logger, and provides repository instances that share the same
    database session.

    The context does not contain business logic or manage
    transactions.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        self._session = session
        self.logger = logger
        self._player_cache: dict[str, Player] = {}

        self._create_repositories()

    def _create_repositories(
        self,
    ) -> None:
        """
        Create repository instances for the current ETL execution.
        """

        self.leagues = LeagueRepository(self._session)
        self.seasons = SeasonRepository(self._session)
        self.teams = TeamRepository(self._session)
        self.players = PlayerRepository(self._session)
        self.venues = VenueRepository(self._session)
        self.matches = MatchRepository(self._session)
        self.innings = InningsRepository(self._session)

    def resolve_player(
        self,
        full_name: str,
        source_id: str | None,
    ) -> Player:
        """
        Resolve a player within the current ETL context, caching by source_id.

        Bypasses caching when source_id is missing or empty, and verifies that
        any cached ORM instance remains bound to this context's session.
        """

        if not source_id:
            return self.players.get_or_create(
                full_name=full_name,
                source_id=source_id,  # type: ignore[arg-type]
            )

        cached = self._player_cache.get(source_id)
        if cached is not None:
            if sa_inspect(cached).session is self._session:
                return cached
            self._player_cache.pop(source_id, None)

        player = self.players.get_or_create(
            full_name=full_name,
            source_id=source_id,
        )
        self._player_cache[source_id] = player
        return player