from __future__ import annotations

import asyncio
import logging
import random
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from . import storage
from .camera import fetch_snapshot, runtime_from_camera
from .config import Settings, get_settings
from .db import SessionLocal
from .imaging import prepare_image
from .models import Camera, Event, Snapshot
from .notify import notify_event
from .stats import add_camera_stat
from .timeslots import is_active, slot_for
from .transfers.queue import enqueue_transfers
from .transfers.worker import wake_destinations
from .util import redact_text, utcnow

log = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(timezone="UTC")
_capture_tasks: set[asyncio.Task] = set()
_fetch_semaphore: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
_image_semaphore: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None

JOB_PREFIX = "camera-"


def _fetch_limit(settings: Settings) -> asyncio.Semaphore:
    global _fetch_semaphore
    loop = asyncio.get_running_loop()
    if _fetch_semaphore is None or _fetch_semaphore[0] is not loop:
        _fetch_semaphore = (loop, asyncio.Semaphore(max(1, settings.max_fetch_concurrency)))
    return _fetch_semaphore[1]


def _image_limit(settings: Settings) -> asyncio.Semaphore:
    global _image_semaphore
    loop = asyncio.get_running_loop()
    if _image_semaphore is None or _image_semaphore[0] is not loop:
        _image_semaphore = (loop, asyncio.Semaphore(max(1, settings.max_image_concurrency)))
    return _image_semaphore[1]


def _task_done(task: asyncio.Task) -> None:
    _capture_tasks.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.error("capture task failed", exc_info=(type(error), error, error.__traceback__))


def job_id(camera_id: int) -> str:
    return f"{JOB_PREFIX}{camera_id}"


def capture_jitter(camera: Camera) -> float:
    """Random delay after a slot so cameras do not fetch on the same second."""
    maximum = max(0, int(camera.random_offset_seconds or 0))
    if maximum <= 0:
        return 0.0
    return random.uniform(0, maximum)


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _next_slot(now: datetime, interval: int, offset: int) -> datetime:
    interval = max(10, int(interval))
    slot = slot_for(now, interval, offset)
    candidate = slot + timedelta(seconds=interval)
    if candidate <= now:
        candidate = now + timedelta(seconds=1)
    return candidate.replace(tzinfo=UTC)


def schedule_camera(camera: Camera) -> None:
    settings = get_settings()
    if not settings.scheduler_enabled:
        return
    unschedule_camera(camera.id)
    if not camera.enabled:
        return
    interval = max(10, camera.interval_seconds)
    start = _next_slot(utcnow(), interval, camera.offset_seconds)
    try:
        scheduler.add_job(
            run_capture_job,
            IntervalTrigger(seconds=interval, start_date=start),
            args=[camera.id],
            id=job_id(camera.id),
            name=f"capture {camera.name}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=max(10, interval // 2),
        )
    except Exception:
        log.exception("could not schedule camera %s", camera.name)


def unschedule_camera(camera_id: int) -> None:
    try:
        scheduler.remove_job(job_id(camera_id))
    except Exception:
        pass


def reschedule_camera(camera_id: int) -> None:
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            unschedule_camera(camera_id)
            return
        schedule_camera(camera)


def next_run_for(camera_id: int):
    try:
        job = scheduler.get_job(job_id(camera_id))
        return getattr(job, "next_run_time", None) if job else None
    except Exception:
        return None


async def run_capture_job(camera_id: int) -> None:
    try:
        await run_capture(camera_id, trigger="scheduled")
    except Exception:
        log.exception("scheduled capture for camera %s failed", camera_id)


def spawn_capture(camera_id: int, trigger: str = "manual") -> None:
    task = asyncio.create_task(run_capture(camera_id, trigger=trigger))
    _capture_tasks.add(task)
    task.add_done_callback(_task_done)


async def run_capture(camera_id: int, trigger: str = "scheduled") -> None:
    settings = get_settings()
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return
        if trigger == "scheduled" and not camera.enabled:
            return
        now = utcnow()
        if trigger == "scheduled":
            if not is_active(camera, now, settings.zone):
                return
            slot = slot_for(now, camera.interval_seconds, camera.offset_seconds)
            duplicate = db.scalar(
                select(Snapshot.id)
                .where(
                    Snapshot.camera_id == camera.id,
                    Snapshot.slot_at == slot,
                    Snapshot.trigger == "scheduled",
                )
                .limit(1)
            )
            if duplicate:
                return
            jitter = capture_jitter(camera)
        else:
            slot = now
            jitter = 0.0
        runtime = runtime_from_camera(camera)

    if jitter > 0:
        await _sleep(jitter)

    async with _fetch_limit(settings):
        result = await fetch_snapshot(runtime, settings)
    if not result.ok:
        await _handle_failure(
            camera_id, slot, trigger, result.error or "unknown fetch error", result.duration_ms
        )
        return

    try:
        async with _image_limit(settings):
            prepared = await asyncio.to_thread(prepare_image, result.data or b"")
    except ValueError as exc:
        await _handle_failure(camera_id, slot, trigger, str(exc), result.duration_ms)
        return

    await _handle_success(camera_id, slot, trigger, prepared, result.duration_ms, settings)


async def _handle_success(camera_id, slot, trigger, prepared, duration_ms, settings: Settings):
    event_ids: list[int] = []
    wake: set[int] = set()
    muted = False
    relative = None
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return
        relative, _path = storage.write_local_snapshot(settings, camera, slot, prepared.data)
        now = utcnow()

        status = "ok"
        if prepared.sha256 == camera.last_sha256:
            camera.identical_count += 1
        else:
            camera.identical_count = 0
            camera.is_stale = False
        camera.last_sha256 = prepared.sha256

        if camera.stale_threshold > 0 and camera.identical_count >= camera.stale_threshold:
            status = "stale"
            if not camera.is_stale:
                camera.is_stale = True
                event = Event(
                    camera_id=camera.id,
                    kind="camera_stale",
                    message=(
                        f"Camera '{camera.name}' returned the same image for "
                        f"{camera.identical_count} consecutive captures"
                    ),
                )
                db.add(event)
                db.flush()
                event_ids.append(event.id)
        elif camera.stale_threshold == 0:
            camera.is_stale = False

        snapshot = Snapshot(
            camera_id=camera.id,
            slot_at=slot,
            captured_at=now,
            trigger=trigger,
            status=status,
            duration_ms=duration_ms,
            size_bytes=len(prepared.data),
            sha256=prepared.sha256,
            local_path=relative,
        )
        db.add(snapshot)
        db.flush()

        camera.last_attempt_at = now
        camera.last_success_at = now
        camera.last_error = None
        camera.consecutive_failures = 0

        was_offline = camera.is_offline
        if was_offline:
            camera.is_offline = False
            camera.recovering = True
            camera.consecutive_successes = 1
        else:
            camera.consecutive_successes += 1

        if camera.recovering and camera.consecutive_successes >= max(1, camera.recovery_threshold):
            camera.recovering = False
            event = Event(
                camera_id=camera.id,
                kind="camera_recovery",
                message=(
                    f"Camera '{camera.name}' recovered after "
                    f"{camera.consecutive_successes} successful capture(s)"
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)

        if trigger == "scheduled":
            add_camera_stat(db, camera.id, now, status, duration_ms)
        wake = enqueue_transfers(db, camera, snapshot, settings)
        muted = camera.muted
        db.commit()

    wake_destinations(wake)
    await _notify_events(event_ids, muted)


async def _handle_failure(camera_id, slot, trigger, error: str, duration_ms: int):
    settings = get_settings()
    error = redact_text(error)
    event_ids: list[int] = []
    wake: set[int] = set()
    muted = False
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return
        now = utcnow()
        camera.last_attempt_at = now
        camera.consecutive_failures += 1
        camera.consecutive_successes = 0
        camera.recovering = False
        camera.last_error = error

        snapshot = Snapshot(
            camera_id=camera.id,
            slot_at=slot,
            captured_at=now,
            trigger=trigger,
            status="failed",
            duration_ms=duration_ms,
            error=error,
        )
        db.add(snapshot)
        db.flush()

        if trigger == "scheduled":
            add_camera_stat(db, camera.id, now, "failed", duration_ms)

        just_offline = False
        if not camera.is_offline and camera.consecutive_failures >= max(
            1, camera.failure_threshold
        ):
            camera.is_offline = True
            just_offline = True
            destinations = ", ".join(
                sorted(
                    {
                        link.destination.name
                        for link in camera.destination_links
                        if link.enabled and link.destination.enabled
                    }
                )
            )
            event = Event(
                camera_id=camera.id,
                kind="camera_offline",
                message=(
                    f"Camera '{camera.name}' is offline after "
                    f"{camera.consecutive_failures} failed attempt(s): {error}"
                    + (f" (destinations: {destinations})" if destinations else "")
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)

        if camera.is_offline and camera.fallback_mode != "off":
            wake = enqueue_transfers(
                db,
                camera,
                snapshot,
                settings,
                fallback=True,
                fallback_mode=camera.fallback_mode,
                transitioned=just_offline,
            )
        muted = camera.muted
        db.commit()

    wake_destinations(wake)
    await _notify_events(event_ids, muted)


async def _notify_events(event_ids: list[int], muted: bool) -> None:
    if not event_ids:
        return
    if muted:
        with SessionLocal() as db:
            for event_id in event_ids:
                event = db.get(Event, event_id)
                if event is not None:
                    event.notified = True
            db.commit()
        return
    for event_id in event_ids:
        try:
            await notify_event(event_id)
        except Exception:
            log.exception("notification for event %s failed", event_id)


def run_cleanup() -> None:
    settings = get_settings()
    with SessionLocal() as db:
        result = storage.cleanup(settings, db)
    log.info(
        "cleanup removed %s snapshots, %s files, %s events",
        result["snapshots"],
        result["files"],
        result["events"],
    )


async def start_scheduler(settings: Settings) -> None:
    if not settings.scheduler_enabled:
        log.info("scheduler disabled by configuration")
        return
    scheduler.start()
    with SessionLocal() as db:
        cameras = db.scalars(select(Camera)).all()
        for camera in cameras:
            schedule_camera(camera)
    scheduler.add_job(
        run_cleanup,
        CronTrigger(hour=3, minute=15),
        id="cleanup",
        replace_existing=True,
    )
    log.info("scheduler started with %s camera(s)", len(cameras))


async def stop_scheduler() -> None:
    for task in list(_capture_tasks):
        task.cancel()
    if _capture_tasks:
        await asyncio.gather(*_capture_tasks, return_exceptions=True)
    _capture_tasks.clear()
    if scheduler.running:
        scheduler.shutdown(wait=False)
