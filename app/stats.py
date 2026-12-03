from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import storage
from .config import Settings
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
    return db.scalars(
        select(Snapshot)
        .where(Snapshot.camera_id == camera_id, Snapshot.local_path.is_not(None))
        .order_by(Snapshot.slot_at.desc())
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
    now = utcnow()
    since = now - WINDOWS["30d"]

    camera_buckets: dict[int, dict[str, dict[str, int]]] = defaultdict(
        lambda: {name: {"attempts": 0, "ok": 0, "stale": 0, "failed": 0} for name in WINDOWS}
    )
    for row in db.scalars(select(CameraStatHourly).where(CameraStatHourly.hour >= since)):
        age = now - row.hour
        for name, window in WINDOWS.items():
            if age > window:
                continue
            bucket = camera_buckets[row.camera_id][name]
            bucket["attempts"] += row.attempts
            bucket["ok"] += row.ok
            bucket["stale"] += row.stale
            bucket["failed"] += row.failed

    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    camera_rows = []
    for camera in cameras:
        buckets = camera_buckets[camera.id]
        camera_rows.append(
            {
                "camera": camera,
                "availability": {name: _availability(buckets[name]) for name in WINDOWS},
                "stale_24h": buckets["24h"]["stale"],
                "next_run": next_run_for(camera.id),
                "latest": latest_snapshot(db, camera.id),
            }
        )

    totals_bucket = {
        "attempts": sum(camera_buckets[c.id]["24h"]["attempts"] for c in cameras),
        "ok": sum(camera_buckets[c.id]["24h"]["ok"] for c in cameras),
        "stale": sum(camera_buckets[c.id]["24h"]["stale"] for c in cameras),
        "failed": sum(camera_buckets[c.id]["24h"]["failed"] for c in cameras),
    }

    dest_buckets: dict[int, dict[str, int]] = defaultdict(
        lambda: {"ok": 0, "failed": 0, "bytes": 0}
    )
    for row in db.scalars(
        select(DestinationStatHourly).where(DestinationStatHourly.hour >= now - WINDOWS["24h"])
    ):
        bucket = dest_buckets[row.destination_id]
        bucket["ok"] += row.ok
        bucket["failed"] += row.failed
        bucket["bytes"] += row.bytes

    destinations = db.scalars(select(Destination).order_by(Destination.name)).all()
    destination_rows = []
    for destination in destinations:
        bucket = dest_buckets[destination.id]
        attempts = bucket["ok"] + bucket["failed"]
        destination_rows.append(
            {
                "destination": destination,
                "ok": bucket["ok"],
                "failed": bucket["failed"],
                "bytes": bucket["bytes"],
                "success_rate": (round(bucket["ok"] * 100 / attempts, 1) if attempts else None),
            }
        )

    transfer_ok = sum(row["ok"] for row in destination_rows)
    transfer_failed = sum(row["failed"] for row in destination_rows)
    transfer_attempts = transfer_ok + transfer_failed
    queue = _queue_state(db)
    disk = storage.disk_usage(settings)

    return {
        "cameras": camera_rows,
        "cameras_total": len(cameras),
        "cameras_enabled": sum(1 for camera in cameras if camera.enabled),
        "cameras_online": sum(1 for camera in cameras if camera.enabled and not camera.is_offline),
        "totals_24h": totals_bucket,
        "availability_24h": _availability(totals_bucket),
        "destinations": destination_rows,
        "transfer_ok": transfer_ok,
        "transfer_failed": transfer_failed,
        "transfer_success": (
            round(transfer_ok * 100 / transfer_attempts, 1) if transfer_attempts else None
        ),
        "uploaded_bytes": sum(row["bytes"] for row in destination_rows),
        "events": db.scalars(select(Event).order_by(Event.created_at.desc()).limit(8)).all(),
        "queue": queue,
        "disk": disk,
        "disk_low": disk["free"] < storage.disk_low_threshold(disk["total"]),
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
