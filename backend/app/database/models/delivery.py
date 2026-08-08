from sqlalchemy import (
    Boolean,
    ForeignKey,
    Integer,
    UniqueConstraint,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)

from app.database.base import Base
from app.database.mixins import (
    IDMixin,
    TimestampMixin,
)


class Delivery(IDMixin, TimestampMixin, Base):
    """
    Represents a single delivery (ball) in an innings.
    """

    __tablename__ = "deliveries"

    __table_args__ = (
        UniqueConstraint(
            "innings_id",
            "ball_number",
            name="uq_innings_ball_number",
        ),
    )

    innings_id: Mapped[int] = mapped_column(
        ForeignKey("innings.id"),
        nullable=False,
        index=True,
    )

    batter_id: Mapped[int] = mapped_column(
        ForeignKey("players.id"),
        nullable=False,
        index=True,
    )

    bowler_id: Mapped[int] = mapped_column(
        ForeignKey("players.id"),
        nullable=False,
        index=True,
    )

    non_striker_id: Mapped[int] = mapped_column(
        ForeignKey("players.id"),
        nullable=False,
        index=True,
    )

    ball_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        index=True,
    )

    over_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        index=True,
    )

    ball_in_over: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    batter_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    wide_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    noball_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    bye_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    legbye_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    penalty_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    total_runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    is_legal_delivery: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    innings = relationship(
        "Innings",
        back_populates="deliveries",
    )

    batter = relationship(
        "Player",
        foreign_keys=[batter_id],
        back_populates="batting_deliveries",
    )

    bowler = relationship(
        "Player",
        foreign_keys=[bowler_id],
        back_populates="bowling_deliveries",
    )

    non_striker = relationship(
        "Player",
        foreign_keys=[non_striker_id],
        back_populates="non_striker_deliveries",
    )

    wickets = relationship(
        "DeliveryWicket",
        back_populates="delivery",
        cascade="all, delete-orphan",
    )