from datetime import date

from sqlalchemy import Date, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.enums import OutcomeMethod, ResultType, TossDecision
from app.database.mixins import IDMixin, TimestampMixin


class Match(IDMixin, TimestampMixin, Base):
    """
    Represents a single cricket match.
    """

    __tablename__ = "matches"
    
    source_id: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
    )

    season_id: Mapped[int] = mapped_column(
        ForeignKey("seasons.id"),
        nullable=False,
        index=True,
    )

    venue_id: Mapped[int] = mapped_column(
        ForeignKey("venues.id"),
        nullable=False,
        index=True,
    )

    team1_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id"),
        nullable=False,
        index=True,
    )

    team2_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id"),
        nullable=False,
        index=True,
    )

    match_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        index=True,
    )

    match_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    toss_winner_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id"),
        nullable=False,
        index=True,
    )

    toss_decision: Mapped[TossDecision] = mapped_column(
        Enum(
            TossDecision,
            name="toss_decision_enum",
        ),
        nullable=False,
    )

    winner_id: Mapped[int | None] = mapped_column(
        ForeignKey("teams.id"),
        nullable=True,
        index=True,
    )

    result_type: Mapped[ResultType | None] = mapped_column(
        Enum(
            ResultType,
            name="result_type_enum",
        ),
        nullable=True,
    )

    result_margin: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    outcome_method: Mapped[OutcomeMethod | None] = mapped_column(
        Enum(
            OutcomeMethod,
            name="outcome_method_enum",
            values_callable=lambda enum: [e.value for e in enum],
        ),
        nullable=True,
    )

    player_of_match_id: Mapped[int | None] = mapped_column(
        ForeignKey("players.id"),
        nullable=True,
        index=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    season = relationship(
        "Season",
        back_populates="matches",
    )

    venue = relationship(
        "Venue",
        back_populates="matches",   
    )

    team1 = relationship(
        "Team",
        foreign_keys=[team1_id],
        back_populates="team1_matches",
    )

    team2 = relationship(
        "Team",
        foreign_keys=[team2_id],
        back_populates="team2_matches",
    )

    toss_winner = relationship(
        "Team",
        foreign_keys=[toss_winner_id],
        back_populates="toss_wins",
    )

    winner = relationship(
        "Team",
        foreign_keys=[winner_id],
        back_populates="match_wins",
    )

    player_of_match = relationship(
        "Player",
        foreign_keys=[player_of_match_id],
    )

    innings = relationship(
        "Innings",
        back_populates="match",
        cascade="all, delete-orphan",
    )