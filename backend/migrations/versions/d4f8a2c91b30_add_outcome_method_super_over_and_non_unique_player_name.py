"""add outcome_method, is_super_over, and non-unique player full_name

Revision ID: d4f8a2c91b30
Revises: c1ed8bd6b517
Create Date: 2026-12-14 02:18:00.000000

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "d4f8a2c91b30"
down_revision: Union[str, Sequence[str], None] = "c1ed8bd6b517"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OUTCOME_METHOD_VALUES = ("DLS", "D/L", "VJD")
OUTCOME_METHOD_ENUM_NAME = "outcome_method_enum"


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()

    outcome_method_enum = postgresql.ENUM(
        *OUTCOME_METHOD_VALUES,
        name=OUTCOME_METHOD_ENUM_NAME,
    )
    outcome_method_enum.create(bind, checkfirst=True)

    op.add_column(
        "matches",
        sa.Column(
            "outcome_method",
            postgresql.ENUM(
                *OUTCOME_METHOD_VALUES,
                name=OUTCOME_METHOD_ENUM_NAME,
                create_type=False,
            ),
            nullable=True,
        ),
    )

    op.add_column(
        "innings",
        sa.Column(
            "is_super_over",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.drop_index(op.f("ix_players_full_name"), table_name="players")
    op.create_index(
        op.f("ix_players_full_name"),
        "players",
        ["full_name"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    bind = op.get_bind()

    if not context.is_offline_mode():
        duplicate_names = (
            bind.execute(
                sa.text(
                    "SELECT full_name FROM players "
                    "GROUP BY full_name "
                    "HAVING COUNT(*) > 1 "
                    "ORDER BY full_name"
                )
            )
            .scalars()
            .all()
        )
        if duplicate_names:
            sample = ", ".join(duplicate_names[:10])
            raise RuntimeError(
                "Cannot downgrade: duplicate players.full_name values exist "
                f"({sample}). Resolve duplicates before restoring unique "
                "ix_players_full_name."
            )

    op.drop_index(op.f("ix_players_full_name"), table_name="players")
    op.create_index(
        op.f("ix_players_full_name"),
        "players",
        ["full_name"],
        unique=True,
    )

    op.drop_column("innings", "is_super_over")
    op.drop_column("matches", "outcome_method")

    outcome_method_enum = postgresql.ENUM(
        *OUTCOME_METHOD_VALUES,
        name=OUTCOME_METHOD_ENUM_NAME,
    )
    outcome_method_enum.drop(bind, checkfirst=True)
