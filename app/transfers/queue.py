# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import timedelta

from sqlalchemy import and_, case, func, or_, select, true
from sqlalchemy.orm import Session

from .. import timeslots
from ..config import Settings
from ..models import Camera, CameraDestination, Destination, Snapshot, Transfer
from ..util import utcnow
from .messaging import MESSAGE_PROTOCOLS
from .protocols import PermanentUploadError

log = logging.getLogger(__name__)

# "message": an image for an email or Telegram destination. The worker sends the newest image of
# the camera (the preview file), not the image of the row.
MESSAGE_KIND = "message"
LATEST_KINDS = ("latest", "fallback_latest", MESSAGE_KIND)
ARCHIVE_KINDS = ("archive", "fallback_archive")
SUCCESS_KINDS = ("archive", "latest")
FALLBACK_KINDS = ("fallback_archive", "fallback_latest")
MESSAGE_IMAGES = ("latest", "next")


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
        # The destination sends only the newest image for each remote path. Mark the unsent
        # images as superseded now. Do not wait for the next run of the destination. Interval
        # and schedule destinations would otherwise collect pending rows.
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
    """The first active parameter set. It gives the preview and the images for message destinations.

    "Capture now" captures the same set. A camera without active sets is its own set.
    """
    first = next((item for item in camera.variants if item.enabled), None)
    if first is None:
        return True
    return variant is not None and variant.id == first.id


def message_set(camera: Camera, link: CameraDestination):
    """The parameter set that a message destination sends for this camera.

    The set selected on the link, if it is active. Else the first active set. None if the
    camera has no active set (then the camera is its own set).
    """
    active = [item for item in camera.variants if item.enabled]
    for item in active:
        if item.id == link.message_variant_id:
            return item
    return active[0] if active else None


def _is_message_set(camera: Camera, link: CameraDestination, variant) -> bool:
    chosen = message_set(camera, link)
    if chosen is None:
        return True
    return variant is not None and variant.id == chosen.id


def message_key(camera_id: int) -> str:
    """Queue key of a message destination: one pending image for each camera."""
    return f"camera-{camera_id}"


def _message_due(db: Session, destination: Destination, camera: Camera, snapshot) -> bool:
    """Return True if a capture of the selected set goes to an email or Telegram destination now.

    "Right after capture" sends each capture. On an interval or a schedule, the run puts the images
    into the queue (see ``start_message_run``). A capture goes into the queue only if the
    destination waits for the first image after its run time.
    """
    if destination.upload_mode == "immediate":
        return True
    since = destination.message_wait_since
    if destination.message_image != "next" or since is None:
        return False
    if snapshot.captured_at < since:
        return False
    sent = db.scalar(
        select(Transfer.id)
        .where(
            Transfer.destination_id == destination.id,
            Transfer.remote_path == message_key(camera.id),
            Transfer.created_at >= since,
        )
        .limit(1)
    )
    return sent is None


def start_message_run(db: Session, destination: Destination, now) -> set[int]:
    """Start a scheduled run of an email or Telegram destination.

    "latest" puts the newest image of each linked camera into the queue. The destination does not
    send an image two times. "next" puts nothing into the queue now. The first capture of each
    camera after ``now`` goes into the queue when it arrives. Returns the IDs of the cameras that
    got an image.
    """
    if destination.upload_mode == "immediate":
        return set()
    if destination.message_image == "next":
        destination.message_wait_since = now
        return set()
    destination.message_wait_since = None
    queued: set[int] = set()
    links = db.scalars(
        select(CameraDestination).where(
            CameraDestination.destination_id == destination.id,
            CameraDestination.enabled.is_(True),
        )
    ).all()
    for link in links:
        camera = db.get(Camera, link.camera_id)
        if camera is None or not camera.enabled:
            continue
        chosen = message_set(camera, link)
        query = select(Snapshot).where(
            Snapshot.camera_id == camera.id, Snapshot.status.in_(("ok", "stale"))
        )
        if chosen is not None:
            query = query.where(Snapshot.variant_id == chosen.id)
        snapshot = db.scalars(
            query.order_by(Snapshot.captured_at.desc(), Snapshot.id.desc()).limit(1)
        ).first()
        if snapshot is None:
            continue
        key = message_key(camera.id)
        already = db.scalar(
            select(Transfer.id)
            .where(
                Transfer.destination_id == destination.id,
                Transfer.remote_path == key,
                Transfer.snapshot_id == snapshot.id,
                Transfer.status.in_(("ok", "pending", "in_progress")),
            )
            .limit(1)
        )
        if already is not None:
            continue
        _add(db, snapshot, destination, MESSAGE_KIND, key, set())
        queued.add(camera.id)
    return queued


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
    """Put archive and latest uploads (or placeholders) into the queue for each active link."""
    wake: set[int] = set()
    for link in camera.destination_links:
        destination = link.destination
        if not link.enabled or not destination.enabled:
            continue
        if destination.protocol in MESSAGE_PROTOCOLS:
            # Send only images of the selected set. Do not send placeholder images. The
            # notifications report the outage.
            if (
                not fallback
                and _is_message_set(camera, link, variant)
                and _message_due(db, destination, camera, snapshot)
            ):
                _add(db, snapshot, destination, MESSAGE_KIND, message_key(camera.id), wake)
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
    """Expire pending transfers before the worker sends them, not only after a failure."""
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
    """Expire the queue of a disabled destination when it is older than its maximum age.

    Workers run only for enabled destinations. Without this function, the queue of a disabled
    destination stays pending. The cleanup then cannot remove its images and files.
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


def _run_filter(created_until, paths):
    """Rows that belong to a run: created before its start, or the newest file of a path that
    the run did not deliver yet (a newer capture replaced the older row).
    """
    if created_until is None:
        return true()
    return or_(
        Transfer.created_at <= created_until,
        and_(Transfer.kind.in_(LATEST_KINDS), Transfer.remote_path.in_(sorted(paths))),
    )


def pending_latest_paths(db: Session, destination_id: int) -> set[str]:
    return set(
        db.scalars(
            select(Transfer.remote_path)
            .where(
                Transfer.destination_id == destination_id,
                Transfer.status == "pending",
                Transfer.kind.in_(LATEST_KINDS),
            )
            .distinct()
        )
    )


def next_retry_at(
    db: Session, destination_id: int, now, created_until=None, paths: Collection[str] = ()
):
    """The earliest time after ``now`` at which a failed transfer of the run is due again."""
    return db.scalar(
        select(func.min(Transfer.next_attempt_at)).where(
            Transfer.destination_id == destination_id,
            Transfer.status == "pending",
            Transfer.next_attempt_at > now,
            _run_filter(created_until, paths),
        )
    )


def interrupted_run(db: Session, destination_id: int):
    """Creation time of the newest transfer that a run tried before the service stopped."""
    return db.scalar(
        select(func.max(Transfer.created_at)).where(
            Transfer.destination_id == destination_id,
            Transfer.status == "pending",
            Transfer.error.is_not(None),
        )
    )


def _blocked_sets(db: Session, destination_id: int, now) -> list:
    """Parameter sets with an archive that waits for its retry, and the time of that archive."""
    return list(
        db.execute(
            select(Snapshot.camera_id, Snapshot.variant_id, func.min(Transfer.created_at))
            .join(Snapshot, Transfer.snapshot_id == Snapshot.id)
            .where(
                Transfer.destination_id == destination_id,
                Transfer.status == "pending",
                Transfer.kind.in_(ARCHIVE_KINDS),
                Transfer.next_attempt_at > now,
            )
            .group_by(Snapshot.camera_id, Snapshot.variant_id)
        ).all()
    )


def claim_batch(
    db: Session, destination: Destination, now, *, created_until=None, paths: Collection[str] = ()
) -> list[int]:
    expire_due(db, destination, now)
    mark_superseded(db, destination.id)
    # autoflush is off. Flush so that the claim query sees the superseded rows.
    db.flush()

    conditions = [
        Transfer.destination_id == destination.id,
        Transfer.status == "pending",
        or_(Transfer.next_attempt_at.is_(None), Transfer.next_attempt_at <= now),
        _run_filter(created_until, paths),
    ]

    # Keep the archive order (FIFO) of each parameter set during retries. While an older archive
    # waits for its retry, a newer archive of the same set must not go first. Other cameras and
    # sets continue (ADR 0042). Latest files can go first because they show the current state of
    # the camera.
    for camera_id, variant_id, created_at in _blocked_sets(db, destination.id, now):
        conditions.append(
            or_(
                Transfer.kind.in_(LATEST_KINDS),
                Transfer.created_at <= created_at,
                Snapshot.camera_id != camera_id,
                Snapshot.variant_id.is_distinct_from(variant_id),
            )
        )

    ordering = case((Transfer.kind.in_(LATEST_KINDS), 1), else_=0)
    transfers = db.scalars(
        select(Transfer)
        .join(Snapshot, Transfer.snapshot_id == Snapshot.id)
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
    """Return a claimed transfer that the worker could not try (the connection failed).

    The attempt of the claim does not count. Thus, an outage stops the retries only through
    ``max_age_hours``. The delay follows the number of failures of the destination.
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
            # Marks the run as not complete (see interrupted_run).
            Transfer.error: "interrupted by a restart",
        },
        synchronize_session=False,
    )
    db.commit()


def recover_stale_claims(db: Session, destination_id: int, now, timeout_seconds: int) -> int:
    """Put claims back into the queue if a worker stopped after it committed the claim."""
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
        # Keep created_at for the FIFO order. Give the retry a new age window.
        transfer.age_anchor = now
        transfer.next_attempt_at = now
        transfer.claimed_at = None
        transfer.finished_at = None
        transfer.error = None
        requeued += 1
    return requeued


def queue_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(Transfer.status, func.count()).group_by(Transfer.status)).all()
    return {status: count for status, count in rows}


__all__ = [
    "ARCHIVE_KINDS",
    "FALLBACK_KINDS",
    "LATEST_KINDS",
    "MESSAGE_KIND",
    "claim_batch",
    "enqueue_transfers",
    "mark_superseded",
    "queue_counts",
    "start_message_run",
    "reset_in_progress",
    "reschedule_transfer",
    "retry_failed_for_destination",
    "PermanentUploadError",
]
