# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .util import utcnow


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    auth_type: Mapped[str] = mapped_column(String(20), default="none", nullable=False)
    username: Mapped[str | None] = mapped_column(String(255))
    password_enc: Mapped[str | None] = mapped_column(Text)
    token_enc: Mapped[str | None] = mapped_column(Text)
    auth_param_name: Mapped[str | None] = mapped_column(String(120))
    extra_headers: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)

    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    interval_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    offset_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    random_offset_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active_from: Mapped[str | None] = mapped_column(String(5))
    active_until: Mapped[str | None] = mapped_column(String(5))

    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    muted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failure_threshold: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    recovery_threshold: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    stale_threshold: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    fallback_mode: Mapped[str] = mapped_column(String(20), default="every_slot", nullable=False)
    fallback_image: Mapped[str | None] = mapped_column(String(500))
    keep_local_after_upload: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consecutive_successes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_offline: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    recovering: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_sha256: Mapped[str | None] = mapped_column(String(64))
    identical_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    destination_links: Mapped[list[CameraDestination]] = relationship(
        back_populates="camera", cascade="all, delete-orphan", passive_deletes=True, lazy="selectin"
    )
    variants: Mapped[list[CameraVariant]] = relationship(
        back_populates="camera",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="CameraVariant.id",
    )
    snapshots: Mapped[list[Snapshot]] = relationship(
        back_populates="camera", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def enabled_links(self) -> list[CameraDestination]:
        return [
            link for link in self.destination_links if link.enabled and link.destination.enabled
        ]

    @property
    def enabled_variants(self) -> list[CameraVariant]:
        return [variant for variant in self.variants if variant.enabled]

    @property
    def primary_variant(self) -> CameraVariant | None:
        """The first active set. It gives the preview; "Capture now" and messages use it too."""
        return next((variant for variant in self.variants if variant.enabled), None)


class CameraVariant(Base):
    __tablename__ = "camera_variants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    interval_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    offset_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    random_offset_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active_from: Mapped[str | None] = mapped_column(String(5))
    active_until: Mapped[str | None] = mapped_column(String(5))
    archive_filename_template: Mapped[str | None] = mapped_column(String(500))
    latest_filename: Mapped[str | None] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Unchanged images are counted for each set (the camera columns: camera without sets).
    is_stale: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    last_sha256: Mapped[str | None] = mapped_column(String(64))
    identical_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    camera: Mapped[Camera] = relationship(back_populates="variants")
    snapshots: Mapped[list[Snapshot]] = relationship(back_populates="variant")


class Destination(Base):
    __tablename__ = "destinations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    protocol: Mapped[str] = mapped_column(String(10), nullable=False)
    ftps_mode: Mapped[str] = mapped_column(String(10), default="explicit", nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=21, nullable=False)
    username: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    auth_type: Mapped[str] = mapped_column(String(10), default="password", nullable=False)
    password_enc: Mapped[str | None] = mapped_column(Text)
    private_key_enc: Mapped[str | None] = mapped_column(Text)
    key_passphrase_enc: Mapped[str | None] = mapped_column(Text)

    base_dir: Mapped[str] = mapped_column(String(1000), default="/", nullable=False)
    passive: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    strict_host_key: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    host_key_fingerprint: Mapped[str | None] = mapped_column(String(200))
    atomic_upload: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Email addresses or Telegram chat IDs of a message destination. If empty, the destination
    # uses the recipients of the notifications.
    recipients: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)

    upload_mode: Mapped[str] = mapped_column(String(20), default="immediate", nullable=False)
    upload_interval_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    # Crontab expression (5 fields, WCM_TZ) for the upload_mode "schedule".
    upload_schedule: Mapped[str] = mapped_column(
        String(200), default="", server_default="", nullable=False
    )
    # Email and Telegram on an interval or a schedule: "latest" sends the newest image of each
    # camera at the run time. "next" sends the first image after the run time.
    message_image: Mapped[str] = mapped_column(
        String(10), default="latest", server_default="latest", nullable=False
    )
    # Run time of the open "next" run. The first capture of each camera after this time goes to
    # the destination.
    message_wait_since: Mapped[datetime | None] = mapped_column(DateTime)
    max_batch_size: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_age_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    failure_threshold: Mapped[int] = mapped_column(Integer, default=2, nullable=False)

    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_offline: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    # Expired images that no event reported yet, and the time of the last such event.
    expired_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    expired_reported_at: Mapped[datetime | None] = mapped_column(DateTime)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    camera_links: Mapped[list[CameraDestination]] = relationship(
        back_populates="destination", cascade="all, delete-orphan", passive_deletes=True
    )
    transfers: Mapped[list[Transfer]] = relationship(
        back_populates="destination", cascade="all, delete-orphan", passive_deletes=True
    )


class CameraDestination(Base):
    __tablename__ = "camera_destinations"

    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )
    destination_id: Mapped[int] = mapped_column(
        ForeignKey("destinations.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    remote_dir_template: Mapped[str] = mapped_column(
        String(1000), default="{camera_slug}", nullable=False
    )
    archive_filename_template: Mapped[str | None] = mapped_column(String(500))
    latest_filename: Mapped[str | None] = mapped_column(String(255))
    # Email/Telegram: the parameter set whose images the destination sends. None (or a
    # set that is not active) means the first active set.
    message_variant_id: Mapped[int | None] = mapped_column(
        ForeignKey("camera_variants.id", ondelete="SET NULL")
    )

    camera: Mapped[Camera] = relationship(back_populates="destination_links")
    message_variant: Mapped[CameraVariant | None] = relationship(lazy="selectin")
    destination: Mapped[Destination] = relationship(back_populates="camera_links", lazy="selectin")


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), index=True, nullable=False
    )
    variant_id: Mapped[int | None] = mapped_column(
        ForeignKey("camera_variants.id", ondelete="SET NULL"), index=True
    )
    slot_at: Mapped[datetime] = mapped_column(DateTime, index=True, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, index=True, nullable=False
    )
    trigger: Mapped[str] = mapped_column(String(10), default="scheduled", nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))
    local_path: Mapped[str | None] = mapped_column(String(2000))
    error: Mapped[str | None] = mapped_column(Text)

    camera: Mapped[Camera] = relationship(back_populates="snapshots")
    variant: Mapped[CameraVariant | None] = relationship(back_populates="snapshots")
    transfers: Mapped[list[Transfer]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (Index("ix_snapshots_camera_slot", "camera_id", "slot_at"),)


class Transfer(Base):
    __tablename__ = "transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    destination_id: Mapped[int] = mapped_column(
        ForeignKey("destinations.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    remote_path: Mapped[str] = mapped_column(String(2000), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    age_anchor: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)

    snapshot: Mapped[Snapshot] = relationship(back_populates="transfers")
    destination: Mapped[Destination] = relationship(back_populates="transfers")

    __table_args__ = (
        Index("ix_transfers_due", "destination_id", "status", "next_attempt_at"),
        Index("ix_transfers_status", "status"),
    )


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[int | None] = mapped_column(
        ForeignKey("cameras.id", ondelete="SET NULL"), index=True
    )
    destination_id: Mapped[int | None] = mapped_column(
        ForeignKey("destinations.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    # English text (notifications, events from before 0.7). message_id/message_params let
    # the GUI show the event in the viewer's language (app/eventtext.py, ADR 0034).
    message: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_params: Mapped[str | None] = mapped_column(Text, nullable=True)
    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notify_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # JSON list of the recipients that need no more attempts, only between two attempts.
    notify_done: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, index=True, nullable=False
    )


class CameraStatHourly(Base):
    __tablename__ = "camera_stats_hourly"

    camera_id: Mapped[int] = mapped_column(
        ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )
    hour: Mapped[datetime] = mapped_column(DateTime, primary_key=True, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ok: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stale: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_duration_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)


class DestinationStatHourly(Base):
    __tablename__ = "destination_stats_hourly"

    destination_id: Mapped[int] = mapped_column(
        ForeignKey("destinations.id", ondelete="CASCADE"), primary_key=True
    )
    hour: Mapped[datetime] = mapped_column(DateTime, primary_key=True, index=True)
    ok: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Passkey(Base):
    """A passkey of the admin. It is valid only for the domain ``rp_id`` (ADR 0046)."""

    __tablename__ = "passkeys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    rp_id: Mapped[str] = mapped_column(String(255), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(1400), unique=True, nullable=False)
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)


__all__ = [
    "Camera",
    "CameraDestination",
    "CameraStatHourly",
    "Destination",
    "DestinationStatHourly",
    "Event",
    "Passkey",
    "Setting",
    "Snapshot",
    "Transfer",
]
