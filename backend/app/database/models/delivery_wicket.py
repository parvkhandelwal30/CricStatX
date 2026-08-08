from sqlalchemy import Boolean, Enum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.enums import DismissalKind
from app.database.mixins import IDMixin, TimestampMixin


class DeliveryWicket(IDMixin, TimestampMixin, Base):
    """
    Represents a wicket that occurred on a delivery.
    """

    __tablename__ = "delivery_wickets"

    delivery_id: Mapped[int] = mapped_column(
        ForeignKey("deliveries.id"),
        nullable=False,
        index=True,
    )

    player_out_id: Mapped[int] = mapped_column(
        ForeignKey("players.id"),
        nullable=False,
        index=True,
    )

    dismissal_kind: Mapped[DismissalKind] = mapped_column(
        Enum(
            DismissalKind,
            name="dismissal_kind_enum",
            values_callable=lambda enum: [e.value for e in enum],
        ),
        nullable=False,
    )

    is_bowler_wicket: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    delivery = relationship(
        "Delivery",
        back_populates="wickets",
    )

    player_out = relationship(
        "Player",
        foreign_keys=[player_out_id],
        back_populates="wickets",
    )

    fielders = relationship(
        "DeliveryFielder",
        back_populates="delivery_wicket",
        cascade="all, delete-orphan",
    )