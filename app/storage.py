from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from datetime import UTC, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import appsettings
from .config import Settings
from .models import Camera, CameraStatHourly, DestinationStatHourly, Event, Snapshot, Transfer
from .timeslots import render_local_relative
from .util import safe_join, utcnow

log = logging.getLogger(__name__)

PENDING_STATES = ("pending", "in_progress")
RETRYABLE_STATES = ("pending", "in_progress", "failed", "expired")

_ACTIVE_PATHS: set[str] = set()
_PATH_LOCK = threading.Lock()


def _unique_relative(settings: Settings, relative: str) -> str:
    """Return a path that is not in use, appending a short suffix on collision.

    The rendered template stays the normal name; only real collisions (manual
    capture in the same second, DST fall-back, fixed templates) get a suffix.
    """
    path = Path(relative)
    for attempt in range(1000):
        candidate = (
            relative
            if attempt == 0
            else path.with_name(f"{path.stem}-{uuid.uuid4().hex[:8]}{path.suffix}").as_posix()
        )
        if candidate in _ACTIVE_PATHS:
            continue
        if not safe_join(settings.snapshot_dir, candidate).exists():
            return candidate
    raise ValueError("could not allocate a unique snapshot filename")


def write_local_snapshot(
    settings: Settings, camera: Camera, slot_utc, data: bytes, variant=None
) -> tuple[str, Path]:
    rendered = render_local_relative(camera, slot_utc, settings.zone, variant)
    with _PATH_LOCK:
        relative = _unique_relative(settings, rendered)
        _ACTIVE_PATHS.add(relative)
    try:
        path = safe_join(settings.snapshot_dir, relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        with _PATH_LOCK:
            _ACTIVE_PATHS.discard(relative)
    return relative, path


def save_fallback_image(settings: Settings, camera_id: int, data: bytes) -> str:
    path = settings.fallback_dir / f"{camera_id}.jpg"
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path.name


def delete_fallback_image(settings: Settings, camera_id: int) -> None:
    try:
        (settings.fallback_dir / f"{camera_id}.jpg").unlink()
    except OSError:
        pass


def local_file_path(settings: Settings, relative: str | None) -> Path | None:
    if not relative:
        return None
    try:
        return safe_join(settings.snapshot_dir, relative)
    except ValueError:
        return None


def delete_local_file(settings: Settings, path_str: str | None) -> None:
    path = local_file_path(settings, path_str)
    if path is None:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError:
        log.warning("could not delete local snapshot %s", path)


def disk_usage(settings: Settings) -> dict[str, int]:
    usage = shutil.disk_usage(settings.data_dir)
    return {"total": usage.total, "used": usage.used, "free": usage.free}


def _has_pending_transfer(db: Session, snapshot_id: int) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(Transfer)
        .where(Transfer.snapshot_id == snapshot_id, Transfer.status.in_(PENDING_STATES))
    )
    return bool(count)


def _has_retryable_transfer(db: Session, snapshot_id: int) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(Transfer)
        .where(
            Transfer.snapshot_id == snapshot_id,
            Transfer.status.in_(RETRYABLE_STATES),
        )
    )
    return bool(count)


def cleanup(settings: Settings, db: Session) -> dict[str, int]:
    """Prune database rows first, then touch the filesystem outside the lock."""
    now = utcnow()
    removed_files = 0
    removed_rows = 0
    removed_events = 0
    files_to_delete: list[str] = []

    snapshot_days = appsettings.get_int(db, "snapshot_retention_days", 30)
    event_days = appsettings.get_int(db, "event_retention_days", 90)
    stats_days = appsettings.get_int(db, "stats_retention_days", 400)
    quota_mb = appsettings.get_int(db, "cache_quota_mb", 0)

    if snapshot_days > 0:
        cutoff = now - timedelta(days=snapshot_days)

        # Delete final transfers first so snapshot deletion cannot cascade into
        # a transfer that is still pending.
        db.execute(
            delete(Transfer).where(
                Transfer.created_at < cutoff,
                Transfer.status.in_(("ok", "failed", "expired", "superseded")),
            )
        )

        old_snapshots = db.scalars(
            select(Snapshot).where(Snapshot.captured_at < cutoff).order_by(Snapshot.captured_at)
        ).all()
        for snapshot in old_snapshots:
            if _has_pending_transfer(db, snapshot.id):
                continue
            if snapshot.local_path:
                files_to_delete.append(snapshot.local_path)
            db.delete(snapshot)
            removed_rows += 1

    if event_days > 0:
        result = db.execute(
            delete(Event).where(Event.created_at < now - timedelta(days=event_days))
        )
        removed_events = int(getattr(result, "rowcount", 0) or 0)

    if stats_days > 0:
        cutoff = now - timedelta(days=stats_days)
        db.execute(delete(CameraStatHourly).where(CameraStatHourly.hour < cutoff))
        db.execute(delete(DestinationStatHourly).where(DestinationStatHourly.hour < cutoff))

    if quota_mb > 0:
        quota_bytes = quota_mb * 1024 * 1024
        total = db.scalar(
            select(func.coalesce(func.sum(Snapshot.size_bytes), 0)).where(
                Snapshot.local_path.is_not(None)
            )
        )
        if float(total or 0) > quota_bytes:
            candidates = db.scalars(
                select(Snapshot)
                .where(Snapshot.local_path.is_not(None))
                .order_by(Snapshot.captured_at)
            ).all()
            for snapshot in candidates:
                if float(total or 0) <= quota_bytes:
                    break
                # Pending, in-progress, failed and expired payloads are kept so
                # uploads and manual retries still have their source file.
                if _has_retryable_transfer(db, snapshot.id):
                    continue
                if snapshot.local_path:
                    files_to_delete.append(snapshot.local_path)
                    snapshot.local_path = None
                    total = float(total or 0) - float(snapshot.size_bytes or 0)

    # Commit before unlinking/scans so no SQLite writer lock is held during
    # filesystem work. A crash leaves an orphan file, which the scan below
    # removes later; it can never leave a pending row without its payload.
    db.commit()

    for relative in set(files_to_delete):
        path = local_file_path(settings, relative)
        if path is None:
            continue
        try:
            path.unlink()
            removed_files += 1
        except FileNotFoundError:
            continue
        except OSError:
            log.warning("could not delete cached snapshot %s", path)

    if snapshot_days > 0:
        # Remove orphaned local files (crash leftovers, deleted cameras).
        referenced = set(
            db.scalars(select(Snapshot.local_path).where(Snapshot.local_path.is_not(None))).all()
        )
        for path in settings.snapshot_dir.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(settings.snapshot_dir).as_posix()
            age = now - _naive_mtime(path)
            if relative in referenced:
                continue
            if path.name.endswith(".part") and age > timedelta(hours=1):
                path.unlink(missing_ok=True)
            elif age > timedelta(days=1):
                path.unlink(missing_ok=True)
                removed_files += 1

    return {
        "files": removed_files,
        "snapshots": removed_rows,
        "events": removed_events,
    }


def _naive_mtime(path: Path):
    from datetime import datetime

    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).replace(tzinfo=None)


def camera_file_paths(db: Session, camera: Camera) -> list[str]:
    """Collect payload paths; delete the DB rows before unlinking on disk."""
    return [
        relative
        for relative in db.scalars(
            select(Snapshot.local_path).where(
                Snapshot.camera_id == camera.id, Snapshot.local_path.is_not(None)
            )
        ).all()
        if relative
    ]
