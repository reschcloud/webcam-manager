# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""snapshot captured_at index and notification retry counter

Revision ID: e3a7c9b1f4d2
Revises: d8e2b6c4a1f9
Create Date: 2026-12-03 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "e3a7c9b1f4d2"
down_revision: str | None = "d8e2b6c4a1f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_snapshots_captured_at", "snapshots", ["captured_at"], unique=False)
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("notify_attempts", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_column("notify_attempts")
    op.drop_index("ix_snapshots_captured_at", table_name="snapshots")
