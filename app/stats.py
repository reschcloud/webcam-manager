# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import i18n, storage, tlscheck
from .config import Settings
from .i18n import t
from .models import (
    Camera,
    CameraStatHourly,
    Destination,
    DestinationStatHourly,
    Event,
    Snapshot,
    Transfer,
)
from .util import utcnow

WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}


def _hour(when: datetime) -> datetime:
    return when.replace(minute=0, second=0, microsecond=0)


def add_camera_stat(
    db: Session, camera_id: int, when: datetime, status: str, duration_ms: int
) -> None:
    hour = _hour(when)
    row = db.get(CameraStatHourly, (camera_id, hour))
    if row is None:
        row = CameraStatHourly(
            camera_id=camera_id,
            hour=hour,
            attempts=0,
            ok=0,
            failed=0,
            stale=0,
            avg_duration_ms=0.0,
        )
        db.add(row)
    previous_attempts = row.attempts
    row.attempts += 1
    if status == "ok":
        row.ok += 1
    elif status == "stale":
        row.stale += 1
    else:
        row.failed += 1
    row.avg_duration_ms = (row.avg_duration_ms * previous_attempts + max(0, duration_ms)) / max(
        1, row.attempts
    )


def add_destination_stat(
    db: Session,
    destination_id: int,
    when: datetime,
    ok: int,
    failed: int,
    bytes_uploaded: int,
) -> None:
    hour = _hour(when)
    row = db.get(DestinationStatHourly, (destination_id, hour))
    if row is None:
        row = DestinationStatHourly(
            destination_id=destination_id, hour=hour, ok=0, failed=0, bytes=0
        )
        db.add(row)
    row.ok += ok
    row.failed += failed
    row.bytes += max(0, bytes_uploaded)


def latest_snapshot(db: Session, camera_id: int) -> Snapshot | None:
    """The newest good capture. The local file can be deleted."""
    return db.scalars(
        select(Snapshot)
        .where(Snapshot.camera_id == camera_id, Snapshot.status.in_(("ok", "stale")))
        .order_by(Snapshot.captured_at.desc(), Snapshot.id.desc())
        .limit(1)
    ).first()


def next_run_for(camera_id: int):
    from .scheduler import next_run_for as _next_run

    return _next_run(camera_id)


def _availability(bucket: dict[str, int]) -> float | None:
    attempts = bucket["attempts"]
    if not attempts:
        return None
    return round(bucket["ok"] * 100 / attempts, 1)


def dashboard(db: Session, settings: Settings) -> dict:
    """All data for the dashboard: the general state and the list of problems."""
    now = utcnow()
    since = now - WINDOWS["24h"]
    buckets: dict[int, dict[str, int]] = defaultdict(lambda: {"attempts": 0, "ok": 0})
    for row in db.scalars(select(CameraStatHourly).where(CameraStatHourly.hour >= since)):
        bucket = buckets[row.camera_id]
        bucket["attempts"] += row.attempts
        bucket["ok"] += row.ok

    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    destinations = db.scalars(select(Destination).order_by(Destination.name)).all()
    queue = _queue_state(db)
    disk = storage.disk_usage(settings)
    disk_low = disk["free"] < storage.disk_low_threshold(disk["total"])

    camera_rows = [
        {
            "camera": camera,
            "availability": _availability(buckets[camera.id]),
            "latest": latest_snapshot(db, camera.id),
        }
        for camera in cameras
    ]

    issues: list[dict] = []
    for camera in cameras:
        if not camera.enabled:
            continue
        href = f"/cameras/{camera.id}/edit"
        if camera.is_offline:
            issues.append(_issue("error", t("Offline"), camera.name, camera.last_error, href))
        elif camera.is_stale:
            issues.append(
                _issue("warn", t("Unchanged"), camera.name, t("The image does not change"), href)
            )
    for destination in destinations:
        if destination.enabled and destination.is_offline:
            issues.append(
                _issue(
                    "error",
                    t("Offline"),
                    destination.name,
                    destination.last_error,
                    f"/destinations/{destination.id}/edit",
                    public_name=t("Destination"),
                )
            )
    if queue["failed"]:
        issues.append(
            _issue(
                "warn",
                t("Failed"),
                t("{count} image(s) for destinations", count=queue["failed"]),
                t("Open the destination to send them again"),
                "/destinations",
            )
        )
    if disk_low:
        from .util import human_bytes

        issues.append(
            _issue(
                "error",
                t("Disk low"),
                t("Data disk"),
                t("{size} free. Keep the images for fewer days", size=human_bytes(disk["free"])),
                "/settings",
            )
        )
    expiry = tlscheck.served_expiry()
    if expiry is not None and tlscheck.expires_soon(now):
        expired = expiry <= now
        issues.append(
            _issue(
                "error" if expired else "warn",
                t("Certificate"),
                t("TLS certificate expired") if expired else t("TLS certificate expires soon"),
                t(
                    "Valid until {date}. Renew it, then restart the container",
                    date=i18n.date_short(expiry),
                ),
                "/",
            )
        )
    issues.sort(key=lambda item: 0 if item["tone"] == "error" else 1)
    worst = "error" if any(i["tone"] == "error" for i in issues) else ("warn" if issues else "ok")

    return {
        "cameras": camera_rows,
        "destinations_total": len(destinations),
        "issues": issues,
        "worst_tone": worst,
        "events": db.scalars(select(Event).order_by(Event.created_at.desc()).limit(5)).all(),
        "queue": queue,
        "disk": disk,
    }


def _issue(
    tone: str, label: str, name: str, detail: str | None, href: str, public_name: str | None = None
) -> dict:
    """One line of the issue list. Without a session, the dashboard shows only the label and
    `public_name`: no names of destinations, no sizes (ADR 0029).
    """
    return {
        "tone": tone,
        "label": label,
        "name": name,
        "public_name": public_name or name,
        "detail": detail or "",
        "href": href,
    }


def _queue_state(db: Session) -> dict:
    counts = dict(db.execute(select(Transfer.status, func.count()).group_by(Transfer.status)).all())
    pending = counts.get("pending", 0) + counts.get("in_progress", 0)
    oldest = db.scalars(
        select(Transfer)
        .where(Transfer.status.in_(("pending", "in_progress")))
        .order_by(Transfer.created_at)
        .limit(1)
    ).first()
    return {
        "counts": counts,
        "backlog": pending,
        "failed": counts.get("failed", 0) + counts.get("expired", 0),
        "oldest": oldest,
    }
