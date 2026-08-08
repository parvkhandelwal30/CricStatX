from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class DeliveryFielder(IDMixin, TimestampMixin, Base):
    """
    Represents a fielder involved in a wicket.
    """

    __tablename__ = "delivery_fielders"

    delivery_wicket_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_wickets.id"),
        nullable=False,
        index=True,
    )

    fielder_id: Mapped[int] = mapped_column(
        ForeignKey("players.id"),
        nullable=False,
        index=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    delivery_wicket = relationship(
        "DeliveryWicket",
        back_populates="fielders",
    )

    player = relationship(
        "Player",
        foreign_keys=[fielder_id],
        back_populates="fielding_events",
    )
    