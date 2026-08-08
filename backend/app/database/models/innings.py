from sqlalchemy import ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Innings(IDMixin, TimestampMixin, Base):
    """
    Represents a single innings within a cricket match.
    """

    __tablename__ = "innings"

    __table_args__ = (
        UniqueConstraint(
            "match_id",
            "innings_number",
            name="uq_match_innings_number",
        ),
    )

    match_id: Mapped[int] = mapped_column(
        ForeignKey("matches.id"),
        nullable=False,
        index=True,
    )

    innings_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    batting_team_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id"),
        nullable=False,
        index=True,
    )

    bowling_team_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id"),
        nullable=False,
        index=True,
    )

    runs: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    wickets: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    balls: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    match = relationship(
        "Match",
        back_populates="innings",
    )

    batting_team = relationship(
        "Team",
        foreign_keys=[batting_team_id],
        back_populates="batting_innings",
    )

    bowling_team = relationship(
        "Team",
        foreign_keys=[bowling_team_id],
        back_populates="bowling_innings",
    )

    deliveries = relationship(
        "Delivery",
        back_populates="innings",
        cascade="all, delete-orphan",
    )