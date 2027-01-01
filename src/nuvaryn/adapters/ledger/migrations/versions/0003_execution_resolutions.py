"""execution_resolutions

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-31 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "execution_resolutions",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "execution_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("resolution", sa.Text(), nullable=False),
        sa.Column("decider", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "resolution IN ('applied', 'not_applied', 'abandoned')",
            name=op.f("ck_execution_resolutions_resolution"),
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["executions.id"],
            name=op.f("fk_execution_resolutions_execution_id_executions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_execution_resolutions")),
    )
    op.create_index(
        op.f("ix_execution_resolutions_execution_id"), "execution_resolutions", ["execution_id"]
    )
    op.create_index(
        "ix_approvals_approved_work_item",
        "approvals",
        ["work_item_id"],
        sqlite_where=sa.text("state = 'approved'"),
        postgresql_where=sa.text("state = 'approved'"),
    )
    # The latest resolution of each execution is all that was kept. It covers the attempts that
    # had started by then. Its reason was overwritten by later attempts, so it is not copied.
    op.execute(
        """
        INSERT INTO execution_resolutions
            (execution_id, attempt_no, resolution, decider, resolved_at)
        SELECT x.id,
               COALESCE((SELECT MAX(t.attempt_no) FROM execution_attempts t
                         WHERE t.execution_id = x.id AND t.started_at <= x.resolved_at), 0),
               x.resolution, x.resolved_by, x.resolved_at
        FROM executions x
        WHERE x.resolution IS NOT NULL
          AND x.resolved_by IS NOT NULL AND x.resolved_at IS NOT NULL
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_approvals_approved_work_item", table_name="approvals")
    op.drop_table("execution_resolutions")
