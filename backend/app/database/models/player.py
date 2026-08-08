from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Player(IDMixin, TimestampMixin, Base):
    """
    Represents a cricket player.
    """

    __tablename__ = "players"

    full_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        unique=True,
        index=True,
    )

    cricsheet_id: Mapped[str | None] = mapped_column(
        String(8),
        unique=True,
        nullable=True,
        index=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    player_of_the_match = relationship(
        "Match",
        foreign_keys="Match.player_of_match_id",
        back_populates="player_of_match",
    )

    batting_deliveries = relationship(
        "Delivery",
        foreign_keys="Delivery.batter_id",
        back_populates="batter",
    )

    bowling_deliveries = relationship(
        "Delivery",
        foreign_keys="Delivery.bowler_id",
        back_populates="bowler",
    )

    non_striker_deliveries = relationship(
        "Delivery",
        foreign_keys="Delivery.non_striker_id",
        back_populates="non_striker",
    )

    wickets = relationship(
        "DeliveryWicket",
        foreign_keys="DeliveryWicket.player_out_id",
        back_populates="player_out",
    )

    fielding_events = relationship(
        "DeliveryFielder",
        foreign_keys="DeliveryFielder.fielder_id",
        back_populates="player",
    )