# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""message destinations send at run time and select a set; fixed local file names

Revision ID: b9d4e2f7a6c1
Revises: a7c3e9f2b5d1
Create Date: 2026-12-07 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "b9d4e2f7a6c1"
down_revision: str | None = "a7c3e9f2b5d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_LOCAL = "{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg"


def upgrade() -> None:
    with op.batch_alter_table("destinations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "message_image", sa.String(length=10), nullable=False, server_default="latest"
            )
        )
        batch_op.add_column(sa.Column("message_wait_since", sa.DateTime(), nullable=True))
    with op.batch_alter_table("camera_destinations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("message_variant_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_camera_destinations_message_variant_id",
            "camera_variants",
            ["message_variant_id"],
            ["id"],
            ondelete="SET NULL",
        )
    # Email and Telegram destinations no longer queue one image per capture.
    # Remove the old per-capture rows: the next run queues the newest image.
    op.execute(
        "DELETE FROM transfers WHERE status IN ('pending', 'superseded') AND destination_id IN "
        "(SELECT id FROM destinations WHERE protocol IN ('email', 'telegram'))"
    )
    with op.batch_alter_table("cameras", schema=None) as batch_op:
        batch_op.drop_column("local_filename_template")
    with op.batch_alter_table("camera_variants", schema=None) as batch_op:
        batch_op.drop_column("local_filename_template")


def downgrade() -> None:
    with op.batch_alter_table("camera_variants", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "local_filename_template",
                sa.String(length=500),
                nullable=False,
                server_default=DEFAULT_LOCAL,
            )
        )
    with op.batch_alter_table("cameras", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "local_filename_template",
                sa.String(length=500),
                nullable=False,
                server_default=DEFAULT_LOCAL,
            )
        )
    with op.batch_alter_table("camera_destinations", schema=None) as batch_op:
        batch_op.drop_constraint("fk_camera_destinations_message_variant_id", type_="foreignkey")
        batch_op.drop_column("message_variant_id")
    with op.batch_alter_table("destinations", schema=None) as batch_op:
        batch_op.drop_column("message_wait_since")
        batch_op.drop_column("message_image")
