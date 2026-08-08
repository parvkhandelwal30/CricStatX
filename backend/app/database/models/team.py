from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Team(IDMixin, TimestampMixin, Base):
    """
    Represents a cricket team.

    Only `full_name` is required because it is the only field
    guaranteed to be present in every Cricsheet match file.
    """

    __tablename__ = "teams"

    full_name: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False,
        index=True,
    )

    short_name: Mapped[str | None] = mapped_column(
        String(20),
        unique=True,
        nullable=True,
    )

    city: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    country: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    batting_innings = relationship(
        "Innings",
        foreign_keys="Innings.batting_team_id",
        back_populates="batting_team",
    )

    bowling_innings = relationship(
        "Innings",
        foreign_keys="Innings.bowling_team_id",
        back_populates="bowling_team",
    )

    team1_matches = relationship(
        "Match",
        foreign_keys="Match.team1_id",
        back_populates="team1",
    )

    team2_matches = relationship(
        "Match",
        foreign_keys="Match.team2_id",
        back_populates="team2",
    )

    toss_wins = relationship(
        "Match",
        foreign_keys="Match.toss_winner_id",
        back_populates="toss_winner",
    )

    match_wins = relationship(
        "Match",
        foreign_keys="Match.winner_id",
        back_populates="winner",
    )