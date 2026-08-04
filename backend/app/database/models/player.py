from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.database.mixins import IDMixin, TimestampMixin


class Player(Base, IDMixin, TimestampMixin):
    __tablename__ = "players"

    full_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    cricsheet_id: Mapped[str] = mapped_column(
        String(8),
        unique=True,
        nullable=True,
        index=True,
    )