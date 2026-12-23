# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import logging
import posixpath
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from ..config import Settings, get_settings
from ..db import SessionLocal
from ..models import Destination
from ..timeslots import next_cron_runs
from ..util import redact_text, utcnow
from . import queue
from .messaging import MessageClient
from .protocols import (
    LocalImageError,
    PermanentUploadError,
    open_remote_client,
)
from .records import (
    CONNECTION_LOST,
    NOT_ATTEMPTED,
    ItemResult,
    claim,
    delete_superseded_payloads,
    delete_uploaded_payloads,
    message_label,
    message_payload,
    payload_for,
    record_open_failure,
    record_results,
    start_run,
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
        # The run of an interval or schedule destination: it covers the transfers created up to
        # this time (naive UTC) and the latest files with these paths. Retries of the run do not
        # wait for the next run. None: no run yet, or an immediate destination (no limit).
        self._created_until: datetime | None = None
        self._run_paths: set[str] = set()
        self._connection_failed = False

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
            await asyncio.to_thread(self._resume_run)
        except Exception:
            log.exception("transfer worker %s cannot resume its last run", self.destination_id)
        try:
            while not self._stop.is_set():
                try:
                    interval, immediate, due = await asyncio.to_thread(self._interval, settings)
                    retry_at = await asyncio.to_thread(self._next_retry, immediate)
                except Exception:
                    # A temporary database error must not stop the worker. Else the destination
                    # does nothing until the next enqueue.
                    log.exception(
                        "transfer worker %s cannot read its settings", self.destination_id
                    )
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=30)
                    except TimeoutError:
                        pass
                    continue
                timeout = interval if interval > 0 or due is not None else 300
                if retry_at is not None:
                    wait = (retry_at - datetime.now(UTC)).total_seconds()
                    timeout = min(timeout, max(0.0, wait))
                woken = False
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=timeout)
                    woken = True
                except TimeoutError:
                    pass
                self.wake.clear()
                if self._stop.is_set():
                    break
                now = datetime.now(UTC)
                if due is not None and not woken and now >= due:
                    self._last_due = due
                    self._due = None
                    try:
                        await asyncio.to_thread(start_run, self.destination_id)
                    except Exception:
                        log.exception("destination %s cannot start its run", self.destination_id)
                    await asyncio.to_thread(self._begin_run)
                elif due is not None and not woken:
                    if retry_at is None or now < retry_at:
                        continue  # a capped wait ended before the scheduled time
                    # Else: a retry of the last run. Newer archives wait for the next run.
                elif due is not None:
                    await asyncio.to_thread(self._begin_run)
                else:
                    self._created_until = None
                if immediate and woken:
                    # Wait a short time. Thus, cameras with a capture in the same slot use one
                    # connection.
                    await asyncio.sleep(3)
                try:
                    # Send batches until nothing is due. Between two batches, other destinations
                    # get the upload slot. If the connection fails, the retry time applies.
                    while not self._stop.is_set():
                        processed = await self.process_batch(settings)
                        if processed == 0 or self._connection_failed:
                            break
                    await asyncio.to_thread(
                        delete_superseded_payloads, settings, self.destination_id
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("transfer worker %s failed", self.destination_id)
        finally:
            if _workers.get(self.destination_id) is self:
                _workers.pop(self.destination_id, None)
            log.info("transfer worker for destination %s stopped", self.destination_id)

    def _begin_run(self) -> None:
        with SessionLocal() as db:
            self._run_paths = queue.pending_latest_paths(db, self.destination_id)
        self._created_until = utcnow()

    def _resume_run(self) -> None:
        """Continue the retries of a run that a restart interrupted."""
        with SessionLocal() as db:
            self._created_until = queue.interrupted_run(db, self.destination_id)

    def _next_retry(self, immediate: bool) -> datetime | None:
        if not immediate and self._created_until is None:
            return None
        with SessionLocal() as db:
            retry_at = queue.next_retry_at(
                db,
                self.destination_id,
                utcnow(),
                None if immediate else self._created_until,
                self._run_paths,
            )
        return retry_at.replace(tzinfo=UTC) if retry_at is not None else None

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
        self._connection_failed = False
        claimed = await asyncio.to_thread(
            claim,
            self.destination_id,
            settings,
            event_ids,
            self._created_until,
            frozenset(self._run_paths),
        )
        if claimed is None:
            return 0
        runtime, items = claimed
        if not items:
            return 0

        try:
            client = await asyncio.to_thread(open_remote_client, runtime, 30)
        except Exception as exc:
            self._connection_failed = True
            event_ids.extend(
                await asyncio.to_thread(
                    record_open_failure, items, runtime.id, redact_text(str(exc))
                )
            )
            return len(items)

        await _remove_leftovers(client, runtime.id)

        results: list[ItemResult] = []
        placeholders: dict[tuple[int, datetime], bytes] = {}
        # Parameter sets with a failed archive. Their newer archives wait, to keep the order.
        blocked_sets: set[tuple[int, int | None]] = set()
        lost = False
        for item in items:
            archive = item.kind in queue.ARCHIVE_KINDS
            item_set = (item.camera_id, item.variant_id)
            if lost or (archive and item_set in blocked_sets):
                # This does not use one of the attempts.
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=False,
                        error=CONNECTION_LOST if lost else NOT_ATTEMPTED,
                        attempted=False,
                    )
                )
                continue
            started = time.perf_counter()
            try:
                if item.kind == queue.MESSAGE_KIND:
                    data, taken_at = await asyncio.to_thread(message_payload, item, settings)
                else:
                    data = await asyncio.to_thread(payload_for, item, settings, placeholders)
                    taken_at = item.slot_at
                if isinstance(client, MessageClient):
                    caption, filename = message_label(item.camera_name, taken_at, settings)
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
                self._run_paths.discard(item.remote_path)
            except PermanentUploadError as exc:
                results.append(
                    ItemResult(
                        transfer_id=item.transfer_id,
                        snapshot_id=item.snapshot_id,
                        success=False,
                        error=redact_text(str(exc)),
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        permanent=True,
                        local=isinstance(exc, LocalImageError),
                    )
                )
                self._run_paths.discard(item.remote_path)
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
                if archive:
                    blocked_sets.add(item_set)
                # The other files get a new connection in the next batch.
                lost = client.lost(exc)
        fingerprint = client.fingerprint
        if client.leftovers:
            _leftovers.setdefault(runtime.id, set()).update(client.leftovers)
        try:
            await asyncio.to_thread(client.close)
        except Exception:
            pass
        recorded, snapshot_ids = await asyncio.to_thread(
            record_results, results, runtime.id, fingerprint
        )
        event_ids.extend(recorded)
        await asyncio.to_thread(delete_uploaded_payloads, settings, snapshot_ids)
        return len(items)


async def _remove_leftovers(client, destination_id: int) -> None:
    pending = _leftovers.pop(destination_id, set())
    for remote_path in sorted(pending):
        try:
            await asyncio.to_thread(client.delete, remote_path)
        except Exception:
            _leftovers.setdefault(destination_id, set()).add(remote_path)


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


def _wake_modes(destination_ids: list[int]) -> list[tuple[int, str, bool]]:
    modes: list[tuple[int, str, bool]] = []
    with SessionLocal() as db:
        for destination_id in destination_ids:
            destination = db.get(Destination, destination_id)
            if destination is None or not destination.enabled:
                continue
            # A message destination that waits for the first image after its run time sends that
            # image at once.
            waiting = destination.message_wait_since is not None
            modes.append((destination_id, destination.upload_mode, waiting))
    return modes


async def wake_destinations(destination_ids: set[int] | list[int], *, force: bool = False) -> None:
    if not destination_ids:
        return
    modes = await asyncio.to_thread(_wake_modes, sorted(destination_ids))
    for destination_id, mode, waiting in modes:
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
