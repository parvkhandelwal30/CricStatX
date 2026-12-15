from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.team import Team
from app.database.repositories.base_repository import BaseRepository


class TeamRepository(BaseRepository[Team]):
    """
    Repository for Team entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Team,
        )

    def get_by_full_name(
        self,
        full_name: str,
    ) -> Team | None:
        """
        Retrieve a team by its full name.
        """
        
        with self.session.no_autoflush:
            return self.session.scalar(
                select(Team).where(
                    Team.full_name == full_name
                )
            )

    def exists_by_full_name(
        self,
        full_name: str,
    ) -> bool:
        """
        Check whether a team exists.
        """

        return self.get_by_full_name(full_name) is not None

    def get_or_create(
        self,
        full_name: str,
    ) -> Team:
        """
        Retrieve an existing team or create a new one.
        """

        team = self.get_by_full_name(
            full_name,
        )

        if team is not None:
            return team

        team = Team(
            full_name=full_name,
        )

        self.create(team)

        self.session.flush(
            [team],
        )

        return team