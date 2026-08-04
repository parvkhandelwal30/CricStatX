from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin



class Team(IDMixin, TimestampMixin, Base):
    __tablename__ = "teams"

    short_name: Mapped[str] = mapped_column(
        String(10),
        unique=True,
        nullable=False,
    )

    full_name: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False,
    )

    city: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    country: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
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