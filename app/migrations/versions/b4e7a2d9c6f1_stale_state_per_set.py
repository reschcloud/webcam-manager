# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""count unchanged images for each parameter set

Revision ID: b4e7a2d9c6f1
Revises: a1d5c8f3e2b7
Create Date: 2026-12-23 11:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "b4e7a2d9c6f1"
down_revision: str | None = "a1d5c8f3e2b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("camera_variants", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("is_stale", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("last_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("identical_count", sa.Integer(), nullable=False, server_default="0")
        )
    # With one set, the state of the camera is the state of the set. With more sets, the counter
    # of the camera mixed the images of all sets: start again.
    op.execute(
        "UPDATE camera_variants SET "
        "is_stale = (SELECT is_stale FROM cameras WHERE cameras.id = camera_id), "
        "last_sha256 = (SELECT last_sha256 FROM cameras WHERE cameras.id = camera_id), "
        "identical_count = (SELECT identical_count FROM cameras WHERE cameras.id = camera_id) "
        "WHERE camera_id IN "
        "(SELECT camera_id FROM camera_variants GROUP BY camera_id HAVING COUNT(*) = 1)"
    )


def downgrade() -> None:
    with op.batch_alter_table("camera_variants", schema=None) as batch_op:
        batch_op.drop_column("identical_count")
        batch_op.drop_column("last_sha256")
        batch_op.drop_column("is_stale")
