# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""camera parameter sets

Revision ID: d8e2b6c4a1f9
Revises: c4f1a9d2e7b8
Create Date: 2026-12-03 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "d8e2b6c4a1f9"
down_revision: str | None = "c4f1a9d2e7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "camera_variants",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column(
            "camera_id",
            sa.Integer(),
            sa.ForeignKey("cameras.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("url", sa.String(length=2000), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("offset_seconds", sa.Integer(), nullable=False),
        sa.Column("random_offset_seconds", sa.Integer(), nullable=False),
        sa.Column("active_from", sa.String(length=5), nullable=True),
        sa.Column("active_until", sa.String(length=5), nullable=True),
        sa.Column("local_filename_template", sa.String(length=500), nullable=False),
        sa.Column("archive_filename_template", sa.String(length=500), nullable=True),
        sa.Column("latest_filename", sa.String(length=255), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        op.f("ix_camera_variants_camera_id"), "camera_variants", ["camera_id"], unique=False
    )

    with op.batch_alter_table("snapshots", schema=None) as batch_op:
        batch_op.add_column(sa.Column("variant_id", sa.Integer(), nullable=True))
        batch_op.create_index(op.f("ix_snapshots_variant_id"), ["variant_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_snapshots_variant_id_camera_variants",
            "camera_variants",
            ["variant_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.execute(
        """
        INSERT INTO camera_variants (
            camera_id, name, url, interval_seconds, offset_seconds,
            random_offset_seconds, active_from, active_until,
            local_filename_template, archive_filename_template, latest_filename,
            enabled, created_at, updated_at
        )
        SELECT
            id, 'Default', url, interval_seconds, offset_seconds,
            random_offset_seconds, active_from, active_until,
            local_filename_template, NULL, NULL,
            enabled, created_at, updated_at
        FROM cameras
        """
    )
    op.execute(
        """
        UPDATE snapshots
        SET variant_id = (
            SELECT id FROM camera_variants
            WHERE camera_variants.camera_id = snapshots.camera_id
            ORDER BY camera_variants.id
            LIMIT 1
        )
        WHERE variant_id IS NULL
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("snapshots", schema=None) as batch_op:
        batch_op.drop_constraint("fk_snapshots_variant_id_camera_variants", type_="foreignkey")
        batch_op.drop_index(op.f("ix_snapshots_variant_id"))
        batch_op.drop_column("variant_id")

    op.drop_index(op.f("ix_camera_variants_camera_id"), table_name="camera_variants")
    op.drop_table("camera_variants")
