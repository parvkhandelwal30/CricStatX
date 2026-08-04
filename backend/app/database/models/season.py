from sqlalchemy import ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Season(IDMixin, TimestampMixin, Base):
    __tablename__ = "seasons"

    league_id: Mapped[int] = mapped_column(
        ForeignKey("leagues.id"),
        nullable=False,
    )

    year: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    league = relationship(
        "League",
        back_populates="seasons",
    )