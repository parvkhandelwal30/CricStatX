from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.innings import Innings
from app.database.repositories.base_repository import BaseRepository


class InningsRepository(BaseRepository[Innings]):
    """
    Repository for Innings entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Innings,
        )

    def get_by_match_and_number(
        self,
        match_id: int,
        innings_number: int,
    ) -> Innings | None:
        """
        Retrieve an innings by match and innings number.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Innings).where(
                    Innings.match_id == match_id,
                    Innings.innings_number == innings_number,
                )
            )

    def exists(
        self,
        match_id: int,
        innings_number: int,
    ) -> bool:
        """
        Check whether an innings exists.
        """

        return (
            self.get_by_match_and_number(
                match_id,
                innings_number,
            )
            is not None
        )

    def get_or_create(
        self,
        innings: Innings,
    ) -> Innings:
        """
        Retrieve an existing innings or create a new one.
        """

        existing = self.get_by_match_and_number(
            match_id=innings.match_id,
            innings_number=innings.innings_number,
        )

        if existing is not None:
            return existing

        self.create(innings)

        return innings