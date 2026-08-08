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

    def get_by_season_and_match_number(
        self,
        season_id: int,
        match_number: int,
    ) -> Match | None:
        """
        Retrieve a match by season and match number.
        """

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
        Retrieve a match using its date and participating teams.
        """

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
    ) -> Match:
        """
        Retrieve an existing match or create a new one.
        """

        existing_match = None

        if match.match_number is not None:
            existing_match = self.get_by_season_and_match_number(
                season_id=match.season_id,
                match_number=match.match_number,
            )

        if existing_match is None:
            existing_match = self.get_by_date_and_teams(
                match_date=match.match_date,
                team1_id=match.team1_id,
                team2_id=match.team2_id,
            )

        if existing_match is not None:
            return existing_match

        self.create(match)

        return match