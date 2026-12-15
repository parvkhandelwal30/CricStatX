from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.match import Match
from app.database.repositories.base_repository import BaseRepository


class MatchRepository(BaseRepository[Match]):
    """
    Repository for Match entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Match,
        )

    def get_by_source_id(
        self,
        source_id: str,
    ) -> Match | None:
        """
        Retrieve a match by its source ID.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Match).where(
                    Match.source_id == source_id,
                )
            )

    def get_by_season_and_match_number(
        self,
        season_id: int,
        match_number: int,
    ) -> Match | None:
        """
        Retrieve a match by resolved season ID and match number.

        Intended for explicit lookups with persisted IDs; not used for
        automatic match deduplication.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Match).where(
                    Match.season_id == season_id,
                    Match.match_number == match_number,
                )
            )

    def get_by_date_and_teams(
        self,
        match_date: date,
        team1_id: int,
        team2_id: int,
    ) -> Match | None:
        """
        Retrieve a match using its date and resolved participating team IDs.

        Intended for explicit lookups with persisted IDs; not used for
        automatic match deduplication.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Match).where(
                    Match.match_date == match_date,
                    Match.team1_id == team1_id,
                    Match.team2_id == team2_id,
                )
            )

    def get_or_create(
        self,
        match: Match,
        *,
        check_database: bool = True,
    ) -> Match:
        """
        Retrieve an existing match by authoritative ``source_id`` or
        stage a new one in the session.

        Secondary lookups by date, teams, or season/match_number are
        deliberately not used for automatic merging. Pass
        ``check_database=False`` only when the caller has already verified
        that ``match.source_id`` is absent from the database.
        """

        existing_match: Match | None = None

        for entity in self.session.new:
            if (
                isinstance(entity, Match)
                and entity.source_id == match.source_id
            ):
                existing_match = entity
                break

        if existing_match is None and check_database:
            existing_match = self.get_by_source_id(
                match.source_id,
            )

        if existing_match is not None:
            if match is not existing_match and match in self.session:
                self.session.expunge(match)
            return existing_match

        self.create(match)

        return match