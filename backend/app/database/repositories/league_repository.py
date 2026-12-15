from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.league import League
from app.database.repositories.base_repository import BaseRepository


class LeagueRepository(BaseRepository[League]):
    """
    Repository for League entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=League,
        )

    def get_by_name(
        self,
        name: str,
    ) -> League | None:
        """
        Retrieve a league by name.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(League).where(
                    League.name == name
                )
            )

    def exists_by_name(
        self,
        name: str,
    ) -> bool:
        """
        Check whether a league exists.
        """

        return (
            self.get_by_name(name)
            is not None
        )

    def get_or_create(
        self,
        name: str,
    ) -> League:
        """
        Retrieve an existing league or create a new one.
        """

        league = self.get_by_name(name)

        if league is not None:
            return league

        league = League(
            name=name,
        )

        self.create(league)

        # League ID is required immediately by SeasonRepository.
        self.session.flush(
            [league],
        )

        return league