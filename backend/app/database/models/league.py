from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class League(IDMixin, TimestampMixin, Base):
    """
    Represents a cricket league or tournament.
    """

    __tablename__ = "leagues"

    name: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False,
        index=True,
    )

    # ---------------------------------------------------------
    # Relationships
    # ---------------------------------------------------------

    seasons = relationship(
        "Season",
        back_populates="league",
        cascade="all, delete-orphan",
    )