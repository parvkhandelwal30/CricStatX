from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.player import Player
from app.database.repositories.base_repository import BaseRepository


class PlayerRepository(BaseRepository[Player]):
    """
    Repository for Player entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Player,
        )

    def get_by_full_name(
        self,
        full_name: str,
    ) -> Player | None:
        """
        Retrieve a player by full name.
        """

        return self.session.scalar(
            select(Player).where(
                Player.full_name == full_name
            )
        )

    def get_by_cricsheet_id(
        self,
        cricsheet_id: str,
    ) -> Player | None:
        """
        Retrieve a player by Cricsheet ID.
        """

        return self.session.scalar(
            select(Player).where(
                Player.cricsheet_id == cricsheet_id
            )
        )

    def exists_by_full_name(
        self,
        full_name: str,
    ) -> bool:
        """
        Check whether a player exists.
        """

        return self.get_by_full_name(full_name) is not None

    def get_or_create(
        self,
        full_name: str,
        cricsheet_id: str | None = None,
    ) -> Player:
        """
        Retrieve an existing player or create a new one.
        """

        if cricsheet_id:
            player = self.get_by_cricsheet_id(cricsheet_id)
            if player is not None:
                return player

        player = self.get_by_full_name(full_name)

        if player is not None:
            if (
                cricsheet_id is not None
                and player.cricsheet_id is None
            ):
                player.cricsheet_id = cricsheet_id

            return player

        player = Player(
            full_name=full_name,
            cricsheet_id=cricsheet_id,
        )

        self.create(player)

        return player