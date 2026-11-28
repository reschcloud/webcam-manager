from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from .. import timeslots
from ..config import Settings
from ..models import Camera, Destination, Snapshot, Transfer
from ..util import utcnow
from .protocols import PermanentUploadError

log = logging.getLogger(__name__)

LATEST_KINDS = ("latest", "fallback_latest")
ARCHIVE_KINDS = ("archive", "fallback_archive")
SUCCESS_KINDS = ("archive", "latest")
FALLBACK_KINDS = ("fallback_archive", "fallback_latest")


def _add(
    db: Session,
    snapshot: Snapshot,
    destination: Destination,
    kind: str,
    remote_path: str,
    wake: set[int],
) -> None:
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind=kind,
            remote_path=remote_path,
            status="pending",
            next_attempt_at=utcnow(),
        )
    )
    wake.add(destination.id)


def enqueue_transfers(
    db: Session,
    camera: Camera,
    snapshot: Snapshot,
    settings: Settings,
    *,
    fallback: bool = False,
    fallback_mode: str = "every_slot",
    transitioned: bool = False,
) -> set[int]:
    """Queue archive/latest (or fallback) uploads for every enabled link."""
    wake: set[int] = set()
    for link in camera.destination_links:
        destination = link.destination
        if not link.enabled or not destination.enabled:
            continue
        try:
            archive = timeslots.archive_path_for(
                destination, link, camera, snapshot.slot_at, settings.zone
            )
            latest = timeslots.latest_path_for(
                destination, link, camera, snapshot.slot_at, settings.zone
            )
        except ValueError as exc:
            log.error(
                "cannot render remote path for camera %s / destination %s: %s",
                camera.name,
                destination.name,
                exc,
            )
            continue

        if fallback:
            if latest and (fallback_mode == "every_slot" or transitioned):
                _add(db, snapshot, destination, "fallback_latest", latest, wake)
            if archive and fallback_mode == "every_slot":
                _add(db, snapshot, destination, "fallback_archive", archive, wake)
        else:
            if archive:
                _add(db, snapshot, destination, "archive", archive, wake)
            if latest:
                _add(db, snapshot, destination, "latest", latest, wake)
    return wake


def mark_superseded(db: Session, destination_id: int) -> int:
    now = utcnow()
    rows = db.scalars(
        select(Transfer)
        .where(
            Transfer.destination_id == destination_id,
            Transfer.status == "pending",
            Transfer.kind.in_(LATEST_KINDS),
        )
        .order_by(Transfer.created_at.desc(), Transfer.id.desc())
    ).all()
    seen: set[str] = set()
    count = 0
    for transfer in rows:
        if transfer.remote_path in seen:
            transfer.status = "superseded"
            transfer.finished_at = now
            count += 1
        else:
            seen.add(transfer.remote_path)
    return count


def claim_batch(db: Session, destination: Destination, now) -> list[int]:
    mark_superseded(db, destination.id)
    ordering = case((Transfer.kind.in_(LATEST_KINDS), 1), else_=0)
    transfers = db.scalars(
        select(Transfer)
        .where(
            Transfer.destination_id == destination.id,
            Transfer.status == "pending",
            or_(Transfer.next_attempt_at.is_(None), Transfer.next_attempt_at <= now),
        )
        .order_by(ordering, Transfer.created_at, Transfer.id)
        .limit(max(1, destination.max_batch_size))
    ).all()
    ids: list[int] = []
    for transfer in transfers:
        transfer.status = "in_progress"
        transfer.attempts += 1
        transfer.next_attempt_at = None
        ids.append(transfer.id)
    return ids


def backoff_seconds(attempts: int) -> int:
    schedule = (30, 120, 600, 1800, 3600)
    index = min(max(attempts - 1, 0), len(schedule) - 1)
    return schedule[index]


def reschedule_transfer(db: Session, transfer: Transfer, destination: Destination, now) -> None:
    if transfer.attempts >= max(1, destination.max_attempts):
        transfer.status = "failed"
        transfer.finished_at = now
        return
    if destination.max_age_hours > 0:
        age = now - transfer.created_at
        if age > timedelta(hours=destination.max_age_hours):
            transfer.status = "expired"
            transfer.finished_at = now
            return
    transfer.status = "pending"
    transfer.next_attempt_at = now + timedelta(seconds=backoff_seconds(transfer.attempts))


def reset_in_progress(db: Session) -> None:
    now = utcnow()
    db.query(Transfer).filter(Transfer.status == "in_progress").update(
        {
            Transfer.status: "pending",
            Transfer.next_attempt_at: now,
        },
        synchronize_session=False,
    )
    db.commit()


def retry_failed_for_destination(db: Session, destination_id: int) -> int:
    now = utcnow()
    rows = db.query(Transfer).filter(
        Transfer.destination_id == destination_id,
        Transfer.status.in_(("failed", "expired")),
    )
    count = rows.count()
    rows.update(
        {
            Transfer.status: "pending",
            Transfer.attempts: 0,
            # A manual retry gets a fresh max_age window.
            Transfer.created_at: now,
            Transfer.next_attempt_at: now,
            Transfer.finished_at: None,
            Transfer.error: None,
        },
        synchronize_session=False,
    )
    return count


def queue_counts(db: Session) -> dict[str, int]:
    from sqlalchemy import func

    rows = db.execute(select(Transfer.status, func.count()).group_by(Transfer.status)).all()
    return {status: count for status, count in rows}


__all__ = [
    "ARCHIVE_KINDS",
    "FALLBACK_KINDS",
    "LATEST_KINDS",
    "claim_batch",
    "enqueue_transfers",
    "mark_superseded",
    "queue_counts",
    "reset_in_progress",
    "reschedule_transfer",
    "retry_failed_for_destination",
    "PermanentUploadError",
]
