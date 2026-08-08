from sqlalchemy import ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Season(IDMixin, TimestampMixin, Base):
    """
    Represents a season of a cricket league.
    """

    __tablename__ = "seasons"

    __table_args__ = (
        UniqueConstraint(
            "league_id",
            "year",
            name="uq_season_league_year",
        ),
    )

    league_id: Mapped[int] = mapped_column(
        ForeignKey("leagues.id"),
        nullable=False,
        index=True,
    )

    year: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        index=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    league = relationship(
        "League",
        back_populates="seasons",
    )

    matches = relationship(
        "Match",
        back_populates="season",
    )