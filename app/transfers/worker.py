# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import logging
import posixpath
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from .. import storage
from ..config import Settings, get_settings
from ..db import SessionLocal
from ..eventtext import event_text
from ..i18n import N_
from ..imaging import make_placeholder
from ..models import Camera, Destination, Event, Snapshot, Transfer
from ..stats import add_destination_stat
from ..timeslots import localize, next_cron_runs
from ..util import redact_text, slugify, utcnow
from . import queue
from .messaging import MessageClient, is_message_protocol
from .protocols import (
    DestinationRuntime,
    PermanentUploadError,
    open_remote_client,
    runtime_from_destination,
)

log = logging.getLogger(__name__)

_workers: dict[int, TransferWorker] = {}
_tasks: set[asyncio.Task] = set()
_settings: Settings | None = None
_semaphore: asyncio.Semaphore | None = None
_shutting_down = False
# Only one batch for each destination at a time. This is also true when an enabled destination
# has an old (closing) worker and a new worker for a short time.
_destination_locks: dict[int, asyncio.Lock] = {}
# Temporary remote files that the worker could not remove. It tries again at the next
# connection.
_leftovers: dict[int, set[str]] = {}

NOT_ATTEMPTED = "not attempted: an older archive upload failed"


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


class TransferWorker:
    def __init__(self, destination_id: int) -> None:
        self.destination_id = destination_id
        self.wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._closing = False
        # Interval and schedule mode: the next run, the key or expression for it, and the last
        # run that the worker did (cron times are inclusive).
        self._due: datetime | None = None
        self._due_expression = ""
        self._last_due: datetime | None = None

    @property
    def closing(self) -> bool:
        return self._closing

    def stop(self) -> None:
        self._closing = True
        self._stop.set()
        self.wake.set()

    async def run(self) -> None:
        settings = _settings or get_settings()
        log.info("transfer worker for destination %s started", self.destination_id)
        try:
            while not self._stop.is_set():
                try:
                    interval, immediate, due = await asyncio.to_thread(self._interval, settings)
                except Exception:
                    # A temporary database error must not stop the worker. Else the destination
                    # does nothing until the next enqueue.
                    log.exception(
                        "transfer worker %s cannot read its settings", self.destination_id
                    )
                    interval, immediate, due = 30, False, None
                timeout = interval if interval > 0 or due is not None else 300
                woken = False
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=timeout)
                    woken = True
                except TimeoutError:
                    pass
                self.wake.clear()
                if self._stop.is_set():
                    break
                if due is not None and not woken:
                    if datetime.now(UTC) < due:
                        continue  # a capped wait ended before the scheduled time
                    self._last_due = due
                    self._due = None
                    try:
                        await asyncio.to_thread(_start_run, self.destination_id)
                    except Exception:
                        log.exception("destination %s cannot start its run", self.destination_id)
                if immediate and woken:
                    # Wait a short time. Thus, cameras with a capture in the same slot use one
                    # connection.
                    await asyncio.sleep(3)
                try:
                    # Send a limited number of full batches. Thus, a destination can send its
                    # queue, but other destinations also get their turn.
                    for _ in range(5):
                        processed = await self.process_batch(settings)
                        if processed == 0 or self._stop.is_set():
                            break
                        if self.wake.is_set():
                            self.wake.clear()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("transfer worker %s failed", self.destination_id)
        finally:
            if _workers.get(self.destination_id) is self:
                _workers.pop(self.destination_id, None)
            log.info("transfer worker for destination %s stopped", self.destination_id)

    def _interval(self, settings: Settings) -> tuple[float, bool, datetime | None]:
        """Seconds to wait, whether wake-ups are immediate, and the scheduled run time."""
        with SessionLocal() as db:
            destination = db.get(Destination, self.destination_id)
            if destination is None or not destination.enabled:
                return 0, False, None
            mode = destination.upload_mode
            expression = destination.upload_schedule
            seconds = destination.upload_interval_seconds
        now = datetime.now(UTC)
        if mode == "interval":
            # Keep the run time when a wake-up stops the wait early. Thus, the next run starts
            # one interval after the last run.
            key = f"interval:{max(10, seconds)}"
            if self._due is None or self._due_expression != key:
                self._due, self._due_expression = now + timedelta(seconds=max(10, seconds)), key
            return max(0.0, (self._due - now).total_seconds()), False, self._due
        if mode != "schedule":
            self._due = None
            return 300, True, None
        if self._due is None or self._due_expression != expression:
            start = now
            if self._last_due is not None and self._last_due + timedelta(seconds=1) > now:
                start = self._last_due + timedelta(seconds=1)
            try:
                runs = next_cron_runs(expression, settings.zone, start)
            except ValueError:
                log.warning("destination %s has an invalid upload schedule", self.destination_id)
                return 3600, False, None
            if not runs:
                return 3600, False, None
            self._due, self._due_expression = runs[0], expression
        # Limit long waits. Thus, the worker sees a changed schedule or a clock change.
        return min(3600.0, max(0.0, (self._due - now).total_seconds())), False, self._due

    async def process_batch(self, settings: Settings) -> int:
        global _semaphore
        if _semaphore is None:
            _semaphore = asyncio.Semaphore(max(1, settings.max_upload_concurrency))
        lock = _destination_locks.setdefault(self.destination_id, asyncio.Lock())
        event_ids: list[int] = []
        try:
            async with lock, _semaphore:
                return await self._process_batch(settings, event_ids)
        finally:
            # Send the notifications after the upload slot is free, in the background. Thus, a
            # slow mail server does not block uploads.
            from ..notify import dispatch

            dispatch(event_ids)

    async def _process_batch(self, settings: Settings, event_ids: list[int]) -> int:
        claimed = await asyncio.to_thread(_claim, self.destination_id, settings, event_ids)
        if claimed is None:
            return 0
        runtime, items = claimed
        if not items:
            return 0

        try:
            client = await asyncio.to_thread(open_remote_client, runtime, 30)
        except Exception as exc:
            event_ids.extend(
                await asyncio.to_thread(
                    _record_open_failure, items, runtime.id, redact_text(str(exc))
                )
            )
            return len(items)

        await _remove_leftovers(client, runtime.id)

        results: list[ItemResult] = []
        placeholders: dict[tuple[int, datetime], bytes] = {}
        archive_blocked = False
        for item in items:
            if archive_blocked and item.kind in queue.ARCHIVE_KINDS:
                # Keep the archive order (FIFO). Newer archives wait for the failed older
                # archive. This does not use one of their attempts.
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=False,
                        error=NOT_ATTEMPTED,
                        attempted=False,
                    )
                )
                continue
            started = time.perf_counter()
            try:
                if item.kind == queue.MESSAGE_KIND:
                    data, taken_at = await asyncio.to_thread(_message_payload, item, settings)
                else:
                    data = await asyncio.to_thread(_payload_for, item, settings, placeholders)
                    taken_at = item.slot_at
                if isinstance(client, MessageClient):
                    caption, filename = _message_label(item.camera_name, taken_at, settings)
                    await asyncio.to_thread(client.send_image, data, caption, filename)
                else:
                    directory = posixpath.dirname(item.remote_path) or "/"
                    await asyncio.to_thread(client.ensure_dir, directory)
                    await asyncio.to_thread(
                        client.upload, data, item.remote_path, runtime.atomic_upload
                    )
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=True,
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        size_bytes=len(data),
                    )
                )
            except PermanentUploadError as exc:
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=False,
                        error=redact_text(str(exc)),
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        permanent=True,
                    )
                )
                if item.kind in queue.ARCHIVE_KINDS:
                    archive_blocked = True
            except Exception as exc:
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=False,
                        error=redact_text(str(exc)),
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                )
                if item.kind in queue.ARCHIVE_KINDS:
                    archive_blocked = True
        fingerprint = client.fingerprint
        if client.leftovers:
            _leftovers.setdefault(runtime.id, set()).update(client.leftovers)
        try:
            await asyncio.to_thread(client.close)
        except Exception:
            pass
        recorded, snapshot_ids = await asyncio.to_thread(
            _record_results, results, runtime.id, fingerprint
        )
        event_ids.extend(recorded)
        await asyncio.to_thread(_delete_uploaded_payloads, settings, snapshot_ids)
        return len(items)


def _message_label(camera_name: str, taken_at: datetime, settings: Settings) -> tuple[str, str]:
    """Caption and attachment name of an image sent by email or Telegram."""
    local = localize(taken_at, settings.zone)
    caption = f"{camera_name} · {local:%Y-%m-%d %H:%M}"
    return caption, f"{slugify(camera_name)}_{local:%Y%m%d-%H%M%S}.jpg"


def _message_payload(item: WorkItem, settings: Settings) -> tuple[bytes, datetime]:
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
        raise PermanentUploadError(f"no image is available for camera '{item.camera_name}'")
    return local.read_bytes(), item.slot_at


def _start_run(destination_id: int) -> None:
    """Put the images of a scheduled run of an email or Telegram destination into the queue."""
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        if destination is None or not destination.enabled:
            return
        if not is_message_protocol(destination.protocol):
            return
        queue.start_message_run(db, destination, utcnow())
        db.commit()


async def _remove_leftovers(client, destination_id: int) -> None:
    pending = _leftovers.pop(destination_id, set())
    for remote_path in sorted(pending):
        try:
            await asyncio.to_thread(client.delete, remote_path)
        except Exception:
            _leftovers.setdefault(destination_id, set()).add(remote_path)


def _claim(
    destination_id: int, settings: Settings, event_ids: list[int]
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
        if expired:
            event = Event(
                destination_id=destination.id,
                kind="uploads_expired",
                **event_text(
                    N_(
                        "Destination '{destination}' did not send {count} image(s). "
                        "They were older than {hours} h"
                    ),
                    destination=destination.name,
                    count=expired,
                    hours=destination.max_age_hours,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        ids = queue.claim_batch(db, destination, now)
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


def _record_open_failure(items: list[WorkItem], destination_id: int, error: str) -> list[int]:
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
        failed_fallbacks = 0
        expired = 0
        for item in items:
            transfer = db.get(Transfer, item.transfer_id)
            if transfer is None or transfer.status != "in_progress":
                continue
            transfer.error = error
            queue.defer_transfer(transfer, destination, now, destination.consecutive_failures)
            if transfer.status == "expired":
                expired += 1
                if transfer.kind in queue.FALLBACK_KINDS:
                    failed_fallbacks += 1
        if failed_fallbacks:
            event = Event(
                destination_id=destination.id,
                kind="fallback_failed",
                **event_text(
                    N_(
                        "Destination '{destination}' did not send {count} placeholder image(s) "
                        "because of a connection error: {error}"
                    ),
                    destination=destination.name,
                    count=failed_fallbacks,
                    error=error,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        if expired > failed_fallbacks:
            event = Event(
                destination_id=destination.id,
                kind="uploads_expired",
                **event_text(
                    N_(
                        "Destination '{destination}' did not send {count} image(s). "
                        "It had no connection for {hours} h"
                    ),
                    destination=destination.name,
                    count=expired - failed_fallbacks,
                    hours=destination.max_age_hours,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        add_destination_stat(db, destination.id, now, 0, len(items), 0)
        db.commit()
    return event_ids


def _record_results(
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
            else:
                queue.reschedule_transfer(db, transfer, destination, now)
                any_network_failure = True
                last_error = result.error
            failed_count += 1
            if transfer.status in ("failed", "expired"):
                if transfer.kind in queue.FALLBACK_KINDS:
                    failed_fallbacks += 1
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
                event = Event(
                    destination_id=destination.id,
                    kind="destination_recovery",
                    **event_text(
                        N_("Destination '{destination}' is available again"),
                        destination=destination.name,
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


def _delete_uploaded_payloads(settings: Settings, snapshot_ids: set[int]) -> None:
    # The final transfer states are committed before this function runs. Only then is it safe to
    # delete the local files. A crash here leaves an orphan file for the cleanup. It does not
    # leave an in-progress transfer without its file.
    for snapshot_id in snapshot_ids:
        with SessionLocal() as cleanup_db:
            _maybe_delete_local(cleanup_db, settings, snapshot_id)
            cleanup_db.commit()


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


def _payload_for(
    item: WorkItem,
    settings: Settings,
    placeholders: dict[tuple[int, datetime], bytes],
) -> bytes:
    if item.kind in queue.SUCCESS_KINDS:
        path = storage.local_file_path(settings, item.local_path)
        if path is None or not path.exists():
            raise PermanentUploadError(
                f"the local image file is missing (transfer {item.transfer_id})"
            )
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


def ensure_worker(destination_id: int) -> bool:
    if _settings is None or _shutting_down:
        return False
    existing = _workers.get(destination_id)
    if existing is not None and not existing.closing:
        return False
    worker = TransferWorker(destination_id)
    _workers[destination_id] = worker
    task = asyncio.create_task(worker.run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True


def wake_destinations(destination_ids: set[int] | list[int], *, force: bool = False) -> None:
    for destination_id in destination_ids:
        mode = "immediate"
        waiting = False
        with SessionLocal() as db:
            destination = db.get(Destination, destination_id)
            if destination is None or not destination.enabled:
                continue
            mode = destination.upload_mode
            # A message destination that waits for the first image after its run time sends that
            # image at once.
            waiting = destination.message_wait_since is not None
        # Make sure that the worker exists, also for interval destinations. Thus, a stopped
        # worker starts again without a restart. A new interval worker gets one immediate wake-
        # up for the queue.
        created = ensure_worker(destination_id)
        if mode in ("interval", "schedule") and not (force or waiting) and not created:
            # Only the timer starts interval and schedule destinations.
            continue
        worker = _workers.get(destination_id)
        if worker is not None:
            worker.wake.set()


async def start_transfer_workers(settings: Settings) -> None:
    global _settings, _semaphore, _shutting_down
    _settings = settings
    _shutting_down = False
    _semaphore = asyncio.Semaphore(max(1, settings.max_upload_concurrency))
    with SessionLocal() as db:
        queue.reset_in_progress(db)
        ids = db.scalars(select(Destination.id).where(Destination.enabled.is_(True))).all()
    for destination_id in ids:
        ensure_worker(destination_id)


async def stop_transfer_workers(timeout: float = 20.0) -> None:
    global _shutting_down
    # Captures that end during the shutdown must not start new workers.
    _shutting_down = True
    for worker in list(_workers.values()):
        worker.stop()
    tasks = list(_tasks)
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    _workers.clear()
    _tasks.clear()


def sync_destination(destination_id: int, enabled: bool) -> None:
    if enabled:
        ensure_worker(destination_id)
    else:
        worker = _workers.get(destination_id)
        if worker is not None:
            worker.stop()
