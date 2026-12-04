from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from .. import timeslots
from ..config import Settings
from ..models import Camera, Destination, Snapshot, Transfer
from ..util import utcnow
from .messaging import MESSAGE_PROTOCOLS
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
    now = utcnow()
    if kind in LATEST_KINDS:
        # Only the newest image per remote path is ever sent. Supersede unsent ones
        # now, not only when the destination's next run claims work: interval and
        # schedule destinations would otherwise pile up pending rows until then.
        db.query(Transfer).filter(
            Transfer.destination_id == destination.id,
            Transfer.remote_path == remote_path,
            Transfer.status == "pending",
            Transfer.kind.in_(LATEST_KINDS),
        ).update(
            {Transfer.status: "superseded", Transfer.finished_at: now},
            synchronize_session=False,
        )
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind=kind,
            remote_path=remote_path,
            status="pending",
            next_attempt_at=now,
            age_anchor=now,
        )
    )
    wake.add(destination.id)


def is_primary_set(camera: Camera, variant) -> bool:
    """The first enabled parameter set: it feeds the preview and message destinations.

    "Capture now" captures the same set. A camera without enabled sets is its own set.
    """
    first = next((item for item in camera.variants if item.enabled), None)
    if first is None:
        return True
    return variant is not None and variant.id == first.id


def message_key(camera: Camera) -> str:
    """Queue key of a message destination: one pending image per camera."""
    return f"camera-{camera.id}"


def enqueue_transfers(
    db: Session,
    camera: Camera,
    snapshot: Snapshot,
    settings: Settings,
    *,
    fallback: bool = False,
    fallback_mode: str = "every_slot",
    transitioned: bool = False,
    variant=None,
) -> set[int]:
    """Queue archive/latest (or fallback) uploads for every enabled link."""
    wake: set[int] = set()
    for link in camera.destination_links:
        destination = link.destination
        if not link.enabled or not destination.enabled:
            continue
        if destination.protocol in MESSAGE_PROTOCOLS:
            # Only the newest image of the first set is sent: queued as "latest",
            # so a newer capture supersedes an unsent one. No fallback images;
            # outages are reported by notifications.
            if not fallback and is_primary_set(camera, variant):
                _add(db, snapshot, destination, "latest", message_key(camera), wake)
            continue
        try:
            archive = timeslots.archive_path_for(
                destination, link, camera, snapshot.slot_at, settings.zone, variant
            )
            latest = timeslots.latest_path_for(
                destination, link, camera, snapshot.slot_at, settings.zone, variant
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


def expire_due(db: Session, destination: Destination, now) -> int:
    """Expire pending work before it is dispatched, not only after a failure."""
    if destination.max_age_hours <= 0:
        return 0
    cutoff = now - timedelta(hours=destination.max_age_hours)
    rows = db.query(Transfer).filter(
        Transfer.destination_id == destination.id,
        Transfer.status == "pending",
        Transfer.age_anchor < cutoff,
    )
    count = rows.count()
    rows.update(
        {
            Transfer.status: "expired",
            Transfer.finished_at: now,
            Transfer.claimed_at: None,
            Transfer.error: "expired before dispatch (max age reached)",
        },
        synchronize_session=False,
    )
    return count


def expire_disabled(db: Session, now) -> int:
    """Give up queued work of disabled destinations once it is older than their max age.

    Workers only run for enabled destinations, so without this their backlog would
    stay pending forever and keep its snapshots and payload files from cleanup.
    """
    count = 0
    destinations = db.scalars(
        select(Destination).where(Destination.enabled.is_(False), Destination.max_age_hours > 0)
    ).all()
    for destination in destinations:
        cutoff = now - timedelta(hours=destination.max_age_hours)
        rows = db.query(Transfer).filter(
            Transfer.destination_id == destination.id,
            Transfer.status.in_(("pending", "in_progress")),
            Transfer.age_anchor < cutoff,
        )
        count += rows.update(
            {
                Transfer.status: "expired",
                Transfer.finished_at: now,
                Transfer.claimed_at: None,
                Transfer.error: "expired while the destination was disabled",
            },
            synchronize_session=False,
        )
    return count


def claim_batch(db: Session, destination: Destination, now) -> list[int]:
    expire_due(db, destination, now)
    mark_superseded(db, destination.id)
    # autoflush is disabled: make supersession visible to the claim query.
    db.flush()

    conditions = [
        Transfer.destination_id == destination.id,
        Transfer.status == "pending",
        or_(Transfer.next_attempt_at.is_(None), Transfer.next_attempt_at <= now),
    ]

    # Preserve archive FIFO across retries: while an older archive is in
    # backoff, do not let a newer archive overtake it. Latest items may still
    # proceed because they represent the current state of the camera.
    blocking = db.scalars(
        select(Transfer)
        .where(
            Transfer.destination_id == destination.id,
            Transfer.status == "pending",
            Transfer.kind.in_(ARCHIVE_KINDS),
            Transfer.next_attempt_at.is_not(None),
            Transfer.next_attempt_at > now,
        )
        .order_by(Transfer.created_at, Transfer.id)
        .limit(1)
    ).first()
    if blocking is not None:
        conditions.append(
            or_(
                Transfer.kind.in_(LATEST_KINDS),
                Transfer.created_at <= blocking.created_at,
            )
        )

    ordering = case((Transfer.kind.in_(LATEST_KINDS), 1), else_=0)
    transfers = db.scalars(
        select(Transfer)
        .where(*conditions)
        .order_by(ordering, Transfer.created_at, Transfer.id)
        .limit(max(1, destination.max_batch_size))
    ).all()
    ids: list[int] = []
    for transfer in transfers:
        transfer.status = "in_progress"
        transfer.attempts += 1
        transfer.next_attempt_at = None
        transfer.claimed_at = now
        ids.append(transfer.id)
    return ids


def backoff_seconds(attempts: int) -> int:
    schedule = (30, 120, 600, 1800, 3600)
    index = min(max(attempts - 1, 0), len(schedule) - 1)
    return schedule[index]


def reschedule_transfer(db: Session, transfer: Transfer, destination: Destination, now) -> None:
    transfer.claimed_at = None
    if transfer.attempts >= max(1, destination.max_attempts):
        transfer.status = "failed"
        transfer.finished_at = now
        return
    if destination.max_age_hours > 0:
        anchor = transfer.age_anchor or transfer.created_at
        if now - anchor > timedelta(hours=destination.max_age_hours):
            transfer.status = "expired"
            transfer.finished_at = now
            return
    transfer.status = "pending"
    transfer.next_attempt_at = now + timedelta(seconds=backoff_seconds(transfer.attempts))


def defer_transfer(transfer: Transfer, destination: Destination, now, failures: int) -> None:
    """Return a claimed transfer that could not be attempted (connection failed).

    The claim's attempt is refunded, so an outage only gives up on uploads via
    ``max_age_hours``; the delay follows the destination's failure streak.
    """
    transfer.claimed_at = None
    transfer.attempts = max(0, transfer.attempts - 1)
    if destination.max_age_hours > 0:
        anchor = transfer.age_anchor or transfer.created_at
        if now - anchor > timedelta(hours=destination.max_age_hours):
            transfer.status = "expired"
            transfer.finished_at = now
            return
    transfer.status = "pending"
    transfer.next_attempt_at = now + timedelta(seconds=backoff_seconds(max(1, failures)))


def reset_in_progress(db: Session) -> None:
    now = utcnow()
    db.query(Transfer).filter(Transfer.status == "in_progress").update(
        {
            Transfer.status: "pending",
            Transfer.next_attempt_at: now,
            Transfer.claimed_at: None,
        },
        synchronize_session=False,
    )
    db.commit()


def recover_stale_claims(db: Session, destination_id: int, now, timeout_seconds: int) -> int:
    """Return claims to the queue if a worker died after committing the claim."""
    cutoff = now - timedelta(seconds=max(60, timeout_seconds))
    rows = db.query(Transfer).filter(
        Transfer.destination_id == destination_id,
        Transfer.status == "in_progress",
        Transfer.claimed_at.is_not(None),
        Transfer.claimed_at < cutoff,
    )
    count = rows.count()
    rows.update(
        {
            Transfer.status: "pending",
            Transfer.next_attempt_at: now,
            Transfer.claimed_at: None,
            Transfer.error: "recovered stale in-progress claim",
        },
        synchronize_session=False,
    )
    return count


def retry_failed_for_destination(db: Session, destination_id: int) -> int:
    now = utcnow()
    rows = db.scalars(
        select(Transfer)
        .where(
            Transfer.destination_id == destination_id,
            Transfer.status.in_(("failed", "expired")),
        )
        .order_by(Transfer.created_at, Transfer.id)
    ).all()
    requeued = 0
    for transfer in rows:
        if transfer.kind in LATEST_KINDS:
            newer = db.scalar(
                select(Transfer.id)
                .where(
                    Transfer.destination_id == destination_id,
                    Transfer.remote_path == transfer.remote_path,
                    Transfer.id != transfer.id,
                    Transfer.status.in_(("ok", "pending", "in_progress")),
                    Transfer.created_at > transfer.created_at,
                )
                .limit(1)
            )
            if newer is not None:
                transfer.status = "superseded"
                transfer.finished_at = now
                transfer.claimed_at = None
                transfer.error = "not retried: a newer version exists"
                continue

        transfer.status = "pending"
        transfer.attempts = 0
        # Keep created_at for FIFO ordering; give the retry a fresh age window.
        transfer.age_anchor = now
        transfer.next_attempt_at = now
        transfer.claimed_at = None
        transfer.finished_at = None
        transfer.error = None
        requeued += 1
    return requeued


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
