# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""count expired images of a destination between two events

Revision ID: a1d5c8f3e2b7
Revises: c8e4f1a2d9b3
Create Date: 2026-12-23 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "a1d5c8f3e2b7"
down_revision: str | None = "c8e4f1a2d9b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("destinations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("expired_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("expired_reported_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("destinations", schema=None) as batch_op:
        batch_op.drop_column("expired_reported_at")
        batch_op.drop_column("expired_count")
