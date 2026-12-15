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
        Retrieve the first matching player by full name.

        Use ``list_by_full_name`` when multiple players may share a name.
        """
        with self.session.no_autoflush:
            return self.session.scalar(
                select(Player)
                .where(Player.full_name == full_name)
                .order_by(Player.id)
                .limit(1)
            )

    def list_by_full_name(
        self,
        full_name: str,
    ) -> list[Player]:
        """
        Retrieve all players matching a full name.
        """

        with self.session.no_autoflush:
            return list(
                self.session.scalars(
                    select(Player)
                    .where(Player.full_name == full_name)
                    .order_by(Player.id)
                )
            )

    def get_by_source_id(
        self,
        source_id: str,
    ) -> Player | None:
        """
        Retrieve a player by source ID.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Player).where(
                    Player.source_id == source_id
                )
            )

    def exists_by_full_name(
        self,
        full_name: str,
    ) -> bool:
        """
        Check whether at least one player exists with the given full name.
        """

        with self.session.no_autoflush:
            return (
                self.session.scalar(
                    select(Player.id)
                    .where(Player.full_name == full_name)
                    .limit(1)
                )
                is not None
            )

    def exists_by_source_id(
        self,
        source_id: str,
    ) -> bool:
        """
        Check whether a player exists by source ID.
        """

        return (
            self.get_by_source_id(source_id)
            is not None
        )

    def get_or_create(
        self,
        full_name: str,
        source_id: str,
    ) -> Player:

        # ---------------------------------------------------------
        # Check database
        # ---------------------------------------------------------

        player = self.get_by_source_id(
            source_id,
        )

        if player is not None:
            return player

        # ---------------------------------------------------------
        # Check pending SQLAlchemy objects
        # ---------------------------------------------------------

        for entity in self.session.new:

            if not isinstance(entity, Player):
                continue

            if entity.source_id == source_id:
                return entity

        # ---------------------------------------------------------
        # Create new player
        # ---------------------------------------------------------

        player = Player(
            full_name=full_name,
            source_id=source_id,
        )

        self.create(player)

        # Player ID/source identity must be available
        # for subsequent operations.
        self.session.flush(
            [player],
        )

        return player   