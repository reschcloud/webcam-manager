# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from datetime import UTC, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from . import appsettings
from .config import Settings
from .models import (
    Camera,
    CameraStatHourly,
    CameraVariant,
    DestinationStatHourly,
    Event,
    Snapshot,
    Transfer,
)
from .timeslots import render_local_relative
from .util import safe_join, utcnow

log = logging.getLogger(__name__)

PENDING_STATES = ("pending", "in_progress")
RETRYABLE_STATES = ("pending", "in_progress", "failed", "expired")

_ACTIVE_PATHS: set[str] = set()
_PATH_LOCK = threading.Lock()


def _unique_relative(settings: Settings, relative: str) -> str:
    """Return a path that is not in use. If the path is in use, add a short suffix.

    Usually the server uses the normal name. Only a real conflict gets a suffix. Examples: a manual
    capture in the same second, or the repeated hour when daylight saving time ends.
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
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
        for attempt in range(3):
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                tmp.write_bytes(data)
                os.replace(tmp, path)
                break
            except FileNotFoundError:
                # At the same time, the retention can remove an empty folder.
                if attempt == 2:
                    raise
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


# The global placeholder (Settings). The placeholder of a camera has the name "<id>.jpg".
DEFAULT_FALLBACK = "default.jpg"


def default_fallback_path(settings: Settings) -> Path:
    return settings.fallback_dir / DEFAULT_FALLBACK


def save_default_fallback(settings: Settings, data: bytes) -> None:
    path = default_fallback_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def delete_default_fallback(settings: Settings) -> None:
    try:
        default_fallback_path(settings).unlink()
    except OSError:
        pass


def fallback_source(settings: Settings, camera_fallback: str | None) -> bytes | None:
    """The placeholder image of a camera: its own image, or else the global image.

    ``None`` means: make the "NO SIGNAL" image.
    """
    for name in (camera_fallback, DEFAULT_FALLBACK):
        if not name:
            continue
        try:
            return safe_join(settings.fallback_dir, name).read_bytes()
        except (OSError, ValueError):
            continue
    return None


def preview_path(settings: Settings, camera_id: int) -> Path:
    return settings.preview_dir / f"{int(camera_id)}.jpg"


def save_preview_image(settings: Settings, camera_id: int, data: bytes) -> None:
    """Keep the newest image of each camera. The GUI shows it, and email and Telegram destinations
    send it. The cleanup after an upload does not delete it.
    """
    path = preview_path(settings, camera_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def latest_image_path(settings: Settings, camera_id: int, variant_id: int | None) -> Path:
    """The newest image of one parameter set ("<camera>-set<set>.jpg", set 0 = no sets)."""
    return settings.preview_dir / f"{int(camera_id)}-set{int(variant_id or 0)}.jpg"


def save_latest_image(
    settings: Settings, camera_id: int, variant_id: int | None, data: bytes
) -> None:
    """Keep the newest image of each parameter set. Email and Telegram send it."""
    path = latest_image_path(settings, camera_id, variant_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def delete_preview_image(settings: Settings, camera_id: int) -> None:
    try:
        preview_path(settings, camera_id).unlink()
    except OSError:
        pass
    for path in settings.preview_dir.glob(f"{int(camera_id)}-set*.jpg"):
        path.unlink(missing_ok=True)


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


def disk_low_threshold(total: int) -> int:
    """The data disk is almost full when the free space is less than this value."""
    return max(500 * 1024 * 1024, total // 20)


def disk_usage(settings: Settings) -> dict[str, int]:
    usage = shutil.disk_usage(settings.data_dir)
    return {"total": usage.total, "used": usage.used, "free": usage.free}


CLEANUP_CHUNK = 500


def _transfer_exists(states: tuple[str, ...]):
    return (
        select(Transfer.id)
        .where(Transfer.snapshot_id == Snapshot.id, Transfer.status.in_(states))
        .exists()
    )


def cleanup(settings: Settings, db: Session, chunk_size: int = CLEANUP_CHUNK) -> dict[str, int]:
    """Delete database rows in short transactions. Then delete the files.

    The function commits each chunk separately. Thus, it keeps the SQLite write lock only for a very
    short time. Captures and upload workers can continue between the chunks.
    """
    now = utcnow()
    removed_files = 0
    removed_rows = 0
    removed_events = 0
    files_to_delete: list[str] = []
    chunk_size = max(1, chunk_size)

    snapshot_days = appsettings.get_int(db, "snapshot_retention_days", 30)
    event_days = appsettings.get_int(db, "event_retention_days", 90)
    stats_days = appsettings.get_int(db, "stats_retention_days", 400)
    quota_mb = appsettings.get_int(db, "cache_quota_mb", 0)
    db.commit()

    from .transfers.queue import expire_disabled

    expired = expire_disabled(db, now)
    db.commit()
    if expired:
        log.info("expired %s queued upload(s) of disabled destinations", expired)

    if snapshot_days > 0:
        cutoff = now - timedelta(days=snapshot_days)

        # First, delete the transfers that are complete. Thus, the deletion of an image cannot
        # cascade into a transfer that is pending.
        db.execute(
            delete(Transfer).where(
                Transfer.created_at < cutoff,
                Transfer.status.in_(("ok", "failed", "expired", "superseded")),
            )
        )
        db.commit()

        while True:
            rows = db.execute(
                select(Snapshot.id, Snapshot.local_path)
                .where(Snapshot.captured_at < cutoff, ~_transfer_exists(PENDING_STATES))
                .order_by(Snapshot.captured_at, Snapshot.id)
                .limit(chunk_size)
            ).all()
            if not rows:
                break
            ids = [row.id for row in rows]
            files_to_delete.extend(row.local_path for row in rows if row.local_path)
            db.execute(delete(Snapshot).where(Snapshot.id.in_(ids)))
            db.commit()
            removed_rows += len(ids)
            if len(rows) < chunk_size:
                break

    if event_days > 0:
        result = db.execute(
            delete(Event).where(Event.created_at < now - timedelta(days=event_days))
        )
        removed_events = int(getattr(result, "rowcount", 0) or 0)
        db.commit()

    if stats_days > 0:
        cutoff = now - timedelta(days=stats_days)
        db.execute(delete(CameraStatHourly).where(CameraStatHourly.hour < cutoff))
        db.execute(delete(DestinationStatHourly).where(DestinationStatHourly.hour < cutoff))
        db.commit()

    if quota_mb > 0:
        quota_bytes = quota_mb * 1024 * 1024
        total = float(
            db.scalar(
                select(func.coalesce(func.sum(Snapshot.size_bytes), 0)).where(
                    Snapshot.local_path.is_not(None)
                )
            )
            or 0
        )
        while total > quota_bytes:
            # Keep the files of pending, in-progress, failed and expired transfers. Uploads and
            # manual retries need their files.
            rows = db.execute(
                select(Snapshot.id, Snapshot.local_path, Snapshot.size_bytes)
                .where(Snapshot.local_path.is_not(None), ~_transfer_exists(RETRYABLE_STATES))
                .order_by(Snapshot.captured_at, Snapshot.id)
                .limit(chunk_size)
            ).all()
            chosen: list[int] = []
            for row in rows:
                if total <= quota_bytes:
                    break
                chosen.append(row.id)
                if row.local_path:
                    files_to_delete.append(row.local_path)
                total -= float(row.size_bytes or 0)
            if not chosen:
                break
            db.execute(update(Snapshot).where(Snapshot.id.in_(chosen)).values(local_path=None))
            db.commit()

    # Commit the rows before the files are deleted. Thus, no SQLite write lock stays during the
    # file operations. A crash can leave an orphan file, which the scan below removes later. A
    # crash cannot leave a pending row without its file.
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
        # Remove local files without a row (from a crash, or of deleted cameras).
        referenced = set(
            db.scalars(select(Snapshot.local_path).where(Snapshot.local_path.is_not(None))).all()
        )
        db.commit()
        for path in settings.snapshot_dir.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(settings.snapshot_dir).as_posix()
            if relative in referenced:
                continue
            try:
                age = now - _naive_mtime(path)
            except OSError:
                continue
            if path.name.endswith(".part") and age > timedelta(hours=1):
                path.unlink(missing_ok=True)
            elif age > timedelta(days=1):
                path.unlink(missing_ok=True)
                removed_files += 1

    _remove_empty_dirs(settings.snapshot_dir)
    removed_files += _cleanup_camera_images(settings, db, now)

    return {
        "files": removed_files,
        "snapshots": removed_rows,
        "events": removed_events,
    }


def _cleanup_camera_images(settings: Settings, db: Session, now) -> int:
    """Remove files from interrupted writes and images of cameras or sets that do not exist."""
    camera_ids = {str(camera_id) for camera_id in db.scalars(select(Camera.id)).all()}
    latest_names = {
        f"{camera_id}-set{variant_id}"
        for camera_id, variant_id in db.execute(
            select(CameraVariant.camera_id, CameraVariant.id)
        ).all()
    } | {f"{camera_id}-set0" for camera_id in camera_ids}
    db.commit()
    removed = 0
    for directory in (settings.preview_dir, settings.fallback_dir):
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            try:
                age = now - _naive_mtime(path)
            except OSError:
                continue
            if age <= timedelta(hours=1):
                continue
            if "-set" in path.stem:
                known = path.stem in latest_names
            else:
                known = path.stem in camera_ids or (
                    directory == settings.fallback_dir and path.name == DEFAULT_FALLBACK
                )
            if path.name.endswith(".part") or (path.suffix == ".jpg" and not known):
                path.unlink(missing_ok=True)
                removed += 1
    return removed


def _remove_empty_dirs(root: Path) -> None:
    """Remove empty day and month folders after the retention."""
    if not root.is_dir():
        return
    for directory in sorted(
        (path for path in root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            continue


def _naive_mtime(path: Path):
    from datetime import datetime

    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).replace(tzinfo=None)


def camera_file_paths(db: Session, camera: Camera) -> list[str]:
    """Collect the paths of the local files. Delete the database rows before the files."""
    return [
        relative
        for relative in db.scalars(
            select(Snapshot.local_path).where(
                Snapshot.camera_id == camera.id, Snapshot.local_path.is_not(None)
            )
        ).all()
        if relative
    ]
