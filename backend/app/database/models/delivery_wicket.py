from sqlalchemy import Enum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin
from app.enums.dismissal_kind import DismissalKind

class DeliveryWicket(IDMixin, TimestampMixin, Base):
    __tablename__ = "delivery_wickets"

    is_bowler_wicket: Mapped[bool] = mapped_column(
        nullable=False,
    )
    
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

    delivery: Mapped["Delivery"] = relationship(
        "Delivery",
        back_populates="wickets",
    )   

    player_out: Mapped["Player"] = relationship(
        "Player",
        foreign_keys=[player_out_id],
    )

    fielders: Mapped[list["DeliveryFielder"]] = relationship(
        "DeliveryFielder",
        back_populates="delivery_wicket",
        cascade="all, delete-orphan",
    )