from __future__ import annotations

import asyncio
import logging
import posixpath
import time
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select

from .. import storage
from ..config import Settings, get_settings
from ..db import SessionLocal
from ..imaging import make_placeholder, read_fallback_image
from ..models import Camera, Destination, Event, Snapshot, Transfer
from ..stats import add_destination_stat
from ..timeslots import localize
from ..util import redact_text, utcnow
from . import queue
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


@dataclass(frozen=True, slots=True)
class WorkItem:
    transfer_id: int
    snapshot_id: int
    destination_id: int
    kind: str
    remote_path: str
    local_path: str | None
    camera_id: int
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


class TransferWorker:
    def __init__(self, destination_id: int) -> None:
        self.destination_id = destination_id
        self.wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._closing = False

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
                interval, immediate = await asyncio.to_thread(self._interval, settings)
                timeout = interval if interval > 0 else 300
                woken = False
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=timeout)
                    woken = True
                except TimeoutError:
                    pass
                self.wake.clear()
                if self._stop.is_set():
                    break
                if immediate and woken:
                    # Debounce so several cameras captured in the same slot share
                    # one connection.
                    await asyncio.sleep(3)
                try:
                    # Drain a bounded number of full batches so a healthy
                    # interval destination can catch up without starving others.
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

    def _interval(self, settings: Settings) -> tuple[int, bool]:
        with SessionLocal() as db:
            destination = db.get(Destination, self.destination_id)
            if destination is None or not destination.enabled:
                return 0, False
            if destination.upload_mode == "interval":
                return max(10, destination.upload_interval_seconds), False
            return 300, True

    async def process_batch(self, settings: Settings) -> int:
        global _semaphore
        if _semaphore is None:
            _semaphore = asyncio.Semaphore(max(1, settings.max_upload_concurrency))
        async with _semaphore:
            now = utcnow()
            with SessionLocal() as db:
                destination = db.get(Destination, self.destination_id)
                if destination is None or not destination.enabled:
                    return 0
                if queue.recover_stale_claims(
                    db, destination.id, now, settings.claim_timeout_seconds
                ):
                    db.commit()
                runtime = runtime_from_destination(destination, settings)
                ids = queue.claim_batch(db, destination, now)
                if not ids:
                    db.commit()
                    return 0
                rows = db.execute(
                    select(Transfer, Snapshot, Camera)
                    .join(Snapshot, Transfer.snapshot_id == Snapshot.id)
                    .join(Camera, Snapshot.camera_id == Camera.id)
                    .where(Transfer.id.in_(ids))
                ).all()
                db.commit()

            by_id = {
                transfer.id: (transfer, snapshot, camera) for transfer, snapshot, camera in rows
            }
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
                        camera_name=camera.name,
                        slot_at=snapshot.slot_at,
                        fallback_image=camera.fallback_image,
                        created_at=transfer.created_at,
                        attempts=transfer.attempts,
                    )
                )
            if not items:
                return 0

            try:
                client = await asyncio.to_thread(open_remote_client, runtime, 30)
            except Exception as exc:
                await self._handle_open_failure(items, runtime, redact_text(str(exc)), settings)
                return len(items)

            results: list[ItemResult] = []
            placeholders: dict[tuple[int, datetime], bytes] = {}
            archive_blocked = False
            for item in items:
                if archive_blocked:
                    results.append(
                        ItemResult(
                            transfer_id=item.transfer_id,
                            snapshot_id=item.snapshot_id,
                            success=False,
                            error="not attempted: an older archive upload failed",
                        )
                    )
                    continue
                started = time.perf_counter()
                try:
                    data = await asyncio.to_thread(_payload_for, item, settings, placeholders)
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
            try:
                await asyncio.to_thread(client.close)
            except Exception:
                pass
            await self._record_results(results, runtime, fingerprint, settings)
            return len(items)

    async def _handle_open_failure(
        self,
        items: list[WorkItem],
        runtime: DestinationRuntime,
        error: str,
        settings: Settings,
    ) -> None:
        now = utcnow()
        event_ids: list[int] = []
        with SessionLocal() as db:
            destination = db.get(Destination, runtime.id)
            if destination is None:
                return
            failed_fallbacks = 0
            for item in items:
                transfer = db.get(Transfer, item.transfer_id)
                if transfer is None or transfer.status != "in_progress":
                    continue
                transfer.error = error
                queue.reschedule_transfer(db, transfer, destination, now)
                if transfer.kind in queue.FALLBACK_KINDS and transfer.status in (
                    "failed",
                    "expired",
                ):
                    failed_fallbacks += 1
            event_id = _destination_failure(db, destination, now, error)
            if event_id is not None:
                event_ids.append(event_id)
            if failed_fallbacks:
                event = Event(
                    destination_id=destination.id,
                    kind="fallback_failed",
                    message=(
                        f"{failed_fallbacks} fallback upload(s) to '{destination.name}' "
                        f"failed permanently after a connection error: {error}"
                    ),
                )
                db.add(event)
                db.flush()
                event_ids.append(event.id)
            add_destination_stat(db, destination.id, now, 0, len(items), 0)
            db.commit()
        if event_ids:
            from ..notify import notify_event

            for event_id in event_ids:
                await notify_event(event_id)

    async def _record_results(
        self,
        results: list[ItemResult],
        runtime: DestinationRuntime,
        fingerprint: str | None,
        settings: Settings,
    ) -> None:
        now = utcnow()
        event_ids: list[int] = []
        with SessionLocal() as db:
            destination = db.get(Destination, runtime.id)
            if destination is None:
                return
            any_success = False
            any_network_failure = False
            failed_fallbacks = 0
            ok_count = 0
            failed_count = 0
            uploaded_bytes = 0

            for result in results:
                transfer = db.get(Transfer, result.transfer_id)
                if transfer is None:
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
                else:
                    transfer.error = result.error
                    transfer.duration_ms = result.duration_ms
                    if result.permanent:
                        transfer.status = "failed"
                        transfer.finished_at = now
                        transfer.claimed_at = None
                    else:
                        queue.reschedule_transfer(db, transfer, destination, now)
                        any_network_failure = True
                    failed_count += 1
                    if transfer.kind in queue.FALLBACK_KINDS and transfer.status in (
                        "failed",
                        "expired",
                    ):
                        failed_fallbacks += 1

            add_destination_stat(
                db,
                destination.id,
                now,
                ok_count,
                failed_count,
                uploaded_bytes,
            )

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
                        message=f"Upload destination '{destination.name}' is reachable again",
                    )
                    db.add(event)
                    db.flush()
                    event_ids.append(event.id)
            elif any_network_failure:
                event_id = _destination_failure(
                    db, destination, now, results[-1].error or "upload failed"
                )
                if event_id is not None:
                    event_ids.append(event_id)

            if fingerprint and not destination.host_key_fingerprint:
                destination.host_key_fingerprint = fingerprint

            if failed_fallbacks:
                event = Event(
                    destination_id=destination.id,
                    kind="fallback_failed",
                    message=(
                        f"{failed_fallbacks} fallback upload(s) to '{destination.name}' "
                        "failed permanently"
                    ),
                )
                db.add(event)
                db.flush()
                event_ids.append(event.id)

            snapshot_ids = {result.snapshot_id for result in results if result.success}
            db.commit()

        # Terminal transfer states are now committed. Only after that is it safe
        # to unlink cached payloads; a crash here leaves an orphan for cleanup,
        # never an in-progress transfer pointing at a missing file.
        for snapshot_id in snapshot_ids:
            with SessionLocal() as cleanup_db:
                _maybe_delete_local(cleanup_db, settings, snapshot_id)
                cleanup_db.commit()

        if event_ids:
            from ..notify import notify_event

            for event_id in event_ids:
                await notify_event(event_id)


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
            message=(
                f"Upload destination '{destination.name}' is offline after "
                f"{destination.consecutive_failures} failed batch(es): {error}"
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
                f"local snapshot file is missing for transfer {item.transfer_id}"
            )
        return path.read_bytes()

    key = (item.camera_id, item.slot_at)
    if key not in placeholders:
        custom = None
        if item.fallback_image:
            custom = read_fallback_image(settings.fallback_dir / item.fallback_image)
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
    # The session uses autoflush=False; persist the transfer state changes before
    # asking whether any transfer for this snapshot is still pending.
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
        # Keep the file available for the manual "re-queue failed transfers" action.
        # Retention cleanup removes it later.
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
    if _settings is None:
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
        with SessionLocal() as db:
            destination = db.get(Destination, destination_id)
            if destination is None or not destination.enabled:
                continue
            mode = destination.upload_mode
        # Ensure the worker exists even for interval destinations, so a worker
        # that exited is recreated without waiting for a restart. A freshly
        # created interval worker gets one immediate wake-up for the backlog.
        created = ensure_worker(destination_id)
        if mode == "interval" and not force and not created:
            # Interval destinations are otherwise processed by their timer only.
            continue
        worker = _workers.get(destination_id)
        if worker is not None:
            worker.wake.set()


async def start_transfer_workers(settings: Settings) -> None:
    global _settings, _semaphore
    _settings = settings
    _semaphore = asyncio.Semaphore(max(1, settings.max_upload_concurrency))
    with SessionLocal() as db:
        queue.reset_in_progress(db)
        ids = db.scalars(select(Destination.id).where(Destination.enabled.is_(True))).all()
    for destination_id in ids:
        ensure_worker(destination_id)


async def stop_transfer_workers(timeout: float = 20.0) -> None:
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
