# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""The database and file side of a batch: claim, payloads, results (loop: worker.py)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, select

from .. import storage
from ..config import Settings
from ..db import SessionLocal
from ..eventtext import event_text
from ..i18n import N_
from ..imaging import make_placeholder
from ..models import Camera, Destination, Event, Snapshot, Transfer
from ..stats import add_destination_stat
from ..timeslots import localize
from ..util import slugify, utcnow
from . import queue
from .messaging import is_message_protocol
from .protocols import (
    DestinationRuntime,
    LocalImageError,
    runtime_from_destination,
)

log = logging.getLogger(__name__)

NOT_ATTEMPTED = "not attempted: an older archive upload failed"
CONNECTION_LOST = "not attempted: the connection was lost"
# While images expire, one event for each period is enough.
EXPIRED_EVENT_PERIOD = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class WorkItem:
    transfer_id: int
    snapshot_id: int
    destination_id: int
    kind: str
    remote_path: str
    local_path: str | None
    camera_id: int
    variant_id: int | None
    camera_name: str
    slot_at: datetime
    fallback_image: str | None
    created_at: datetime
    attempts: int


@dataclass(slots=True)
class ItemResult:
    transfer_id: int
    snapshot_id: int
    success: bool
    error: str | None = None
    duration_ms: int = 0
    size_bytes: int = 0
    permanent: bool = False
    attempted: bool = True
    # The local image is missing: not a problem of the destination.
    local: bool = False


def message_label(camera_name: str, taken_at: datetime, settings: Settings) -> tuple[str, str]:
    """Caption and attachment name of an image sent by email or Telegram."""
    local = localize(taken_at, settings.zone)
    caption = f"{camera_name} · {local:%Y-%m-%d %H:%M}"
    return caption, f"{slugify(camera_name)}_{local:%Y%m%d-%H%M%S}.jpg"


def message_payload(item: WorkItem, settings: Settings) -> tuple[bytes, datetime]:
    """The newest image of the parameter set and the time when the server saved it (naive UTC).

    The server keeps the newest image of each parameter set. If this file is missing, the
    worker uses the image of the capture in the queue.
    """
    path = storage.latest_image_path(settings, item.camera_id, item.variant_id)
    try:
        data = path.read_bytes()
        stored = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).replace(tzinfo=None)
        return data, stored
    except OSError:
        pass
    local = storage.local_file_path(settings, item.local_path)
    if local is None or not local.exists():
        raise LocalImageError(f"no image is available for camera '{item.camera_name}'")
    return local.read_bytes(), item.slot_at


def start_run(destination_id: int) -> None:
    """Put the images of a scheduled run of an email or Telegram destination into the queue."""
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        if destination is None or not destination.enabled:
            return
        if not is_message_protocol(destination.protocol):
            return
        queue.start_message_run(db, destination, utcnow())
        db.commit()


def _note_expired(db, destination: Destination, count: int, now: datetime) -> int | None:
    """Count expired images. Return the ID of an event, at most one for each period.

    In a long outage, some images expire at each attempt. The first event reports the problem.
    The recovery event or the event of the next period gives the number of the others.
    """
    if count <= 0:
        return None
    destination.expired_count += count
    reported = destination.expired_reported_at
    if reported is not None and now - reported < EXPIRED_EVENT_PERIOD:
        return None
    event = Event(
        destination_id=destination.id,
        kind="uploads_expired",
        **event_text(
            N_(
                "Destination '{destination}' did not send {count} image(s). "
                "They were older than {hours} h"
            ),
            destination=destination.name,
            count=destination.expired_count,
            hours=destination.max_age_hours,
        ),
    )
    db.add(event)
    db.flush()
    destination.expired_count = 0
    destination.expired_reported_at = now
    return event.id


def claim(
    destination_id: int,
    settings: Settings,
    event_ids: list[int],
    created_until: datetime | None = None,
    paths: frozenset[str] = frozenset(),
) -> tuple[DestinationRuntime, list[WorkItem]] | None:
    now = utcnow()
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        if destination is None or not destination.enabled:
            return None
        if queue.recover_stale_claims(db, destination.id, now, settings.claim_timeout_seconds):
            db.commit()
        try:
            runtime = runtime_from_destination(destination, settings)
        except Exception as exc:
            # Usually a changed WCM_SECRET_KEY: the worker cannot decrypt the saved credentials.
            # Show this as a destination that is not available. Do not let the queue (and the
            # disk use) increase without a message.
            pending = db.scalar(
                select(func.count())
                .select_from(Transfer)
                .where(Transfer.destination_id == destination.id, Transfer.status == "pending")
            )
            if pending:
                event_id = _destination_failure(
                    db,
                    destination,
                    now,
                    "cannot decrypt the saved credentials. "
                    f"Did WCM_SECRET_KEY change? {type(exc).__name__}",
                )
                if event_id is not None:
                    event_ids.append(event_id)
                db.commit()
            return None
        expired = queue.expire_due(db, destination, now)
        event_id = _note_expired(db, destination, expired, now)
        if event_id is not None:
            event_ids.append(event_id)
        ids = queue.claim_batch(db, destination, now, created_until=created_until, paths=paths)
        if not ids:
            db.commit()
            return runtime, []
        rows = db.execute(
            select(Transfer, Snapshot, Camera)
            .join(Snapshot, Transfer.snapshot_id == Snapshot.id)
            .join(Camera, Snapshot.camera_id == Camera.id)
            .where(Transfer.id.in_(ids))
        ).all()
        db.commit()

    by_id = {transfer.id: (transfer, snapshot, camera) for transfer, snapshot, camera in rows}
    items: list[WorkItem] = []
    for transfer_id in ids:
        row = by_id.get(transfer_id)
        if row is None:
            continue
        transfer, snapshot, camera = row
        items.append(
            WorkItem(
                transfer_id=transfer.id,
                snapshot_id=snapshot.id,
                destination_id=transfer.destination_id,
                kind=transfer.kind,
                remote_path=transfer.remote_path,
                local_path=snapshot.local_path,
                camera_id=camera.id,
                variant_id=snapshot.variant_id,
                camera_name=camera.name,
                slot_at=snapshot.slot_at,
                fallback_image=camera.fallback_image,
                created_at=transfer.created_at,
                attempts=transfer.attempts,
            )
        )
    return runtime, items


def record_open_failure(items: list[WorkItem], destination_id: int, error: str) -> list[int]:
    """The worker could not open the connection. It tried nothing.

    Such outages do not use the attempts of a transfer. Only ``max_age_hours`` stops the retries.
    The delay increases with the number of failures of the destination.
    """
    now = utcnow()
    event_ids: list[int] = []
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        if destination is None:
            return []
        event_id = _destination_failure(db, destination, now, error)
        if event_id is not None:
            event_ids.append(event_id)
        expired = 0
        for item in items:
            transfer = db.get(Transfer, item.transfer_id)
            if transfer is None or transfer.status != "in_progress":
                continue
            transfer.error = error
            queue.defer_transfer(transfer, destination, now, destination.consecutive_failures)
            if transfer.status == "expired":
                expired += 1
        event_id = _note_expired(db, destination, expired, now)
        if event_id is not None:
            event_ids.append(event_id)
        add_destination_stat(db, destination.id, now, 0, len(items), 0)
        db.commit()
    return event_ids


def record_results(
    results: list[ItemResult], destination_id: int, fingerprint: str | None
) -> tuple[list[int], set[int]]:
    now = utcnow()
    event_ids: list[int] = []
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        if destination is None:
            return [], set()
        any_success = False
        any_network_failure = False
        failed_fallbacks = 0
        given_up = 0
        expired = 0
        refused = 0
        refused_error = ""
        ok_count = 0
        failed_count = 0
        uploaded_bytes = 0
        last_error: str | None = None
        snapshot_ids: set[int] = set()

        for result in results:
            transfer = db.get(Transfer, result.transfer_id)
            # Ignore rows that another process deleted, recovered or claimed in the meantime.
            # This batch does not own them.
            if transfer is None or transfer.status != "in_progress":
                continue
            if not result.attempted:
                transfer.status = "pending"
                transfer.claimed_at = None
                transfer.attempts = max(0, transfer.attempts - 1)
                transfer.next_attempt_at = now
                transfer.error = result.error
                continue
            if result.success:
                transfer.status = "ok"
                transfer.finished_at = now
                transfer.claimed_at = None
                transfer.size_bytes = result.size_bytes
                transfer.duration_ms = result.duration_ms
                transfer.error = None
                any_success = True
                ok_count += 1
                uploaded_bytes += result.size_bytes
                snapshot_ids.add(result.snapshot_id)
                continue
            transfer.error = result.error
            transfer.duration_ms = result.duration_ms
            if result.permanent:
                transfer.status = "failed"
                transfer.finished_at = now
                transfer.claimed_at = None
                refused += 1
                refused_error = result.error or "sending failed"
                if not result.local:
                    # For example an incorrect chat ID: the destination does not work.
                    any_network_failure = True
                    last_error = result.error
            else:
                queue.reschedule_transfer(db, transfer, destination, now)
                any_network_failure = True
                last_error = result.error
            failed_count += 1
            if transfer.status in ("failed", "expired"):
                if transfer.kind in queue.FALLBACK_KINDS:
                    failed_fallbacks += 1
                elif transfer.status == "expired":
                    expired += 1
                elif not result.permanent:
                    given_up += 1

        add_destination_stat(db, destination.id, now, ok_count, failed_count, uploaded_bytes)

        if any_success:
            was_offline = destination.is_offline
            destination.consecutive_failures = 0
            destination.is_offline = False
            destination.last_success_at = now
            destination.last_error = None
            if was_offline:
                missed = destination.expired_count
                destination.expired_count = 0
                destination.expired_reported_at = None
                event = Event(
                    destination_id=destination.id,
                    kind="destination_recovery",
                    **(
                        event_text(
                            N_(
                                "Destination '{destination}' is available again. {count} more "
                                "image(s) expired and were not sent"
                            ),
                            destination=destination.name,
                            count=missed,
                        )
                        if missed
                        else event_text(
                            N_("Destination '{destination}' is available again"),
                            destination=destination.name,
                        )
                    ),
                )
                db.add(event)
                db.flush()
                event_ids.append(event.id)
        elif any_network_failure:
            event_id = _destination_failure(db, destination, now, last_error or "sending failed")
            if event_id is not None:
                event_ids.append(event_id)

        if fingerprint and not destination.host_key_fingerprint:
            destination.host_key_fingerprint = fingerprint

        if failed_fallbacks:
            event = Event(
                destination_id=destination.id,
                kind="fallback_failed",
                **event_text(
                    N_("Destination '{destination}' did not send {count} placeholder image(s)"),
                    destination=destination.name,
                    count=failed_fallbacks,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        event_id = _note_expired(db, destination, expired, now)
        if event_id is not None:
            event_ids.append(event_id)
        if refused and (any_success or not any_network_failure):
            # Without any success, the state of the destination already shows the problem.
            event = Event(
                destination_id=destination.id,
                kind="uploads_expired",
                **event_text(
                    N_("Destination '{destination}' did not send {count} image(s): {error}"),
                    destination=destination.name,
                    count=refused,
                    error=refused_error,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        if given_up:
            event = Event(
                destination_id=destination.id,
                kind="uploads_expired",
                **event_text(
                    N_(
                        "Destination '{destination}' did not send {count} image(s) after "
                        "{attempts} attempts: {error}"
                    ),
                    destination=destination.name,
                    count=given_up,
                    attempts=destination.max_attempts,
                    error=last_error or "sending failed",
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        db.commit()
    return event_ids, snapshot_ids


def delete_uploaded_payloads(settings: Settings, snapshot_ids: set[int]) -> None:
    # The final transfer states are committed before this function runs. Only then is it safe to
    # delete the local files. A crash here leaves an orphan file for the cleanup. It does not
    # leave an in-progress transfer without its file.
    for snapshot_id in snapshot_ids:
        with SessionLocal() as cleanup_db:
            _maybe_delete_local(cleanup_db, settings, snapshot_id)
            cleanup_db.commit()


def delete_superseded_payloads(settings: Settings, destination_id: int) -> None:
    """Delete local images that a newer image replaced in the queue, so nothing sends them."""
    with SessionLocal() as db:
        unfinished = exists().where(
            Transfer.snapshot_id == Snapshot.id, Transfer.status.not_in(("ok", "superseded"))
        )
        replaced = exists().where(
            Transfer.snapshot_id == Snapshot.id,
            Transfer.destination_id == destination_id,
            Transfer.status == "superseded",
        )
        snapshot_ids = set(
            db.scalars(
                select(Snapshot.id)
                .join(Camera, Snapshot.camera_id == Camera.id)
                .where(
                    Snapshot.local_path.is_not(None),
                    Camera.keep_local_after_upload.is_(False),
                    replaced,
                    ~unfinished,
                )
                .limit(500)
            )
        )
    delete_uploaded_payloads(settings, snapshot_ids)


def _destination_failure(db, destination: Destination, now, error: str) -> int | None:
    destination.consecutive_failures += 1
    destination.last_error = error
    if not destination.is_offline and destination.consecutive_failures >= max(
        1, destination.failure_threshold
    ):
        destination.is_offline = True
        event = Event(
            destination_id=destination.id,
            kind="destination_offline",
            **event_text(
                N_(
                    "Destination '{destination}' is offline after {count} failed attempt(s): "
                    "{error}"
                ),
                destination=destination.name,
                count=destination.consecutive_failures,
                error=error,
            ),
        )
        db.add(event)
        db.flush()
        return event.id
    return None


def payload_for(
    item: WorkItem,
    settings: Settings,
    placeholders: dict[tuple[int, datetime], bytes],
) -> bytes:
    if item.kind in queue.SUCCESS_KINDS:
        path = storage.local_file_path(settings, item.local_path)
        if path is None or not path.exists():
            raise LocalImageError(f"the local image file is missing (transfer {item.transfer_id})")
        return path.read_bytes()

    key = (item.camera_id, item.slot_at)
    if key not in placeholders:
        custom = storage.fallback_source(settings, item.fallback_image)
        try:
            placeholders[key] = make_placeholder(
                item.camera_name,
                localize(item.slot_at, settings.zone),
                custom,
            )
        except ValueError:
            log.warning(
                "fallback image for camera %s is unusable; using the generated placeholder",
                item.camera_name,
            )
            placeholders[key] = make_placeholder(
                item.camera_name,
                localize(item.slot_at, settings.zone),
                None,
            )
    return placeholders[key]


def _maybe_delete_local(db, settings: Settings, snapshot_id: int) -> None:
    # The session uses autoflush=False. Flush the transfer states before the query for pending
    # transfers of this image.
    db.flush()
    pending = db.scalar(
        select(func.count())
        .select_from(Transfer)
        .where(
            Transfer.snapshot_id == snapshot_id,
            Transfer.status.in_(("pending", "in_progress")),
        )
    )
    if pending:
        return
    failed = db.scalar(
        select(func.count())
        .select_from(Transfer)
        .where(
            Transfer.snapshot_id == snapshot_id,
            Transfer.status.in_(("failed", "expired")),
        )
    )
    if failed:
        # Keep the file for the manual action "Send failed images again". The retention removes
        # it later.
        return
    snapshot = db.get(Snapshot, snapshot_id)
    if snapshot is None or not snapshot.local_path:
        return
    camera = db.get(Camera, snapshot.camera_id)
    if camera is not None and camera.keep_local_after_upload:
        return
    storage.delete_local_file(settings, snapshot.local_path)
    snapshot.local_path = None
