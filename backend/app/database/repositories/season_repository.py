from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.season import Season
from app.database.repositories.base_repository import BaseRepository


class SeasonRepository(BaseRepository[Season]):
    """
    Repository for Season entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Season,
        )

    def get_by_league_and_year(
        self,
        league_id: int,
        year: int,
    ) -> Season | None:
        """
        Retrieve a season by league and year.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Season).where(
                    Season.league_id == league_id,
                    Season.year == year,
                )
            )

    def exists(
        self,
        league_id: int,
        year: int,
    ) -> bool:
        """
        Check whether a season exists.
        """

        return (
            self.get_by_league_and_year(
                league_id,
                year,
            )
            is not None
        )

    def get_or_create(
        self,
        league_id: int,
        year: int,
    ) -> Season:
        """
        Retrieve an existing season or create a new one.
        """

        season = self.get_by_league_and_year(
            league_id,
            year,
        )

        if season is not None:
            return season

        season = Season(
            league_id=league_id,
            year=year,
        )

        self.create(season)

        return season