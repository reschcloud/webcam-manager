# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from . import appsettings, storage, tlscheck, updatecheck
from .capture import run_capture
from .config import Settings, get_settings
from .db import SessionLocal, compact_wal
from .eventtext import event_text
from .i18n import N_
from .models import Camera, CameraVariant, Event
from .notify import dispatch, retry_pending_notifications
from .timeslots import aligned_to_local_day, slot_for
from .util import utcnow

log = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(timezone="UTC")
_capture_tasks: set[asyncio.Task] = set()
JOB_PREFIX = "camera-"


def _task_done(task: asyncio.Task) -> None:
    _capture_tasks.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.error("capture task failed", exc_info=(type(error), error, error.__traceback__))


def job_id(camera_id: int, variant_id: int | None = None) -> str:
    if variant_id is None:
        return f"{JOB_PREFIX}{camera_id}"
    return f"{JOB_PREFIX}{camera_id}-v{variant_id}"


def _next_slot(now: datetime, interval: int, offset: int) -> datetime:
    interval = max(10, int(interval))
    slot = slot_for(now, interval, offset)
    candidate = slot + timedelta(seconds=interval)
    if candidate <= now:
        candidate = now + timedelta(seconds=1)
    return candidate.replace(tzinfo=UTC)


def _trigger(interval: int, offset: int, settings: Settings):
    """Interval trigger, or a cron trigger in local time for hourly and daily intervals."""
    if aligned_to_local_day(interval):
        offset %= interval
        hours = interval // 3600
        first_hour = offset // 3600
        hour = str(first_hour) if hours == 24 else f"{first_hour}-23/{hours}"
        return CronTrigger(
            hour=hour,
            minute=(offset % 3600) // 60,
            second=offset % 60,
            timezone=settings.zone,
        )
    start = _next_slot(utcnow(), interval, offset)
    return IntervalTrigger(seconds=interval, start_date=start)


def _schedule_target(camera: Camera, variant: CameraVariant | None = None) -> None:
    interval = max(10, variant.interval_seconds if variant else camera.interval_seconds)
    offset = variant.offset_seconds if variant else camera.offset_seconds
    name = f"capture {camera.name}"
    if variant is not None:
        name = f"{name} [{variant.name}]"
    try:
        scheduler.add_job(
            run_capture_job,
            _trigger(interval, offset, get_settings()),
            args=[camera.id, variant.id if variant else None],
            id=job_id(camera.id, variant.id if variant else None),
            name=name,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=max(10, interval // 2),
        )
    except Exception:
        log.exception("could not schedule camera %s", camera.name)


def schedule_camera(camera: Camera) -> None:
    settings = get_settings()
    if not settings.scheduler_enabled:
        return
    unschedule_camera(camera.id)
    if not camera.enabled:
        return
    if camera.variants:
        for variant in camera.variants:
            if variant.enabled:
                _schedule_target(camera, variant)
        return
    _schedule_target(camera)


def unschedule_camera(camera_id: int) -> None:
    prefix = job_id(camera_id)
    for job in list(scheduler.get_jobs()):
        if job.id == prefix or job.id.startswith(prefix + "-v"):
            try:
                scheduler.remove_job(job.id)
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
        prefix = job_id(camera_id)
        runs = [
            getattr(job, "next_run_time", None)
            for job in scheduler.get_jobs()
            if job.id == prefix or job.id.startswith(prefix + "-v")
        ]
        runs = [run for run in runs if run is not None]
        return min(runs) if runs else None
    except Exception:
        return None


async def run_capture_job(camera_id: int, variant_id: int | None = None) -> None:
    # Also record the captures that the scheduler starts. Thus, the shutdown can cancel them and
    # wait for them.
    task = asyncio.current_task()
    if task is not None:
        _capture_tasks.add(task)
    try:
        await run_capture(camera_id, variant_id=variant_id, trigger="scheduled")
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("scheduled capture for camera %s failed", camera_id)
    finally:
        if task is not None:
            _capture_tasks.discard(task)


def spawn_capture(camera_id: int, trigger: str = "manual", variant_id: int | None = None) -> None:
    task = asyncio.create_task(run_capture(camera_id, variant_id=variant_id, trigger=trigger))
    _capture_tasks.add(task)
    task.add_done_callback(_task_done)


def run_cleanup() -> None:
    settings = get_settings()
    with SessionLocal() as db:
        result = storage.cleanup(settings, db)
    try:
        compact_wal()
    except Exception:
        log.warning("could not checkpoint the SQLite WAL", exc_info=True)
    log.info(
        "cleanup removed %s snapshots, %s files, %s events",
        result["snapshots"],
        result["files"],
        result["events"],
    )


DISK_LOW_KEY = "disk_low_active"


def check_disk_space() -> list[int]:
    """Make an event (with notification) when the data disk is almost full, and when it has free
    space again.
    """
    settings = get_settings()
    try:
        usage = storage.disk_usage(settings)
    except OSError:
        log.exception("cannot read disk usage")
        return []
    threshold = storage.disk_low_threshold(usage["total"])
    event_ids: list[int] = []
    with SessionLocal() as db:
        active = appsettings.get_bool(db, DISK_LOW_KEY)
        free_mb = usage["free"] // (1024 * 1024)
        if not active and usage["free"] < threshold:
            appsettings.set_setting(db, DISK_LOW_KEY, "true")
            event = Event(
                kind="disk_low",
                **event_text(
                    N_(
                        "The data disk has only {free} MB of free space. When it is full, "
                        "captures fail. Keep the images for fewer days, or set a cache limit."
                    ),
                    free=free_mb,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        elif active and usage["free"] > threshold * 1.2:
            appsettings.set_setting(db, DISK_LOW_KEY, "false")
            event = Event(
                kind="disk_recovery",
                **event_text(N_("The data disk has {free} MB of free space"), free=free_mb),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
        db.commit()
    if event_ids:
        log.warning("data disk free space: %s MB", usage["free"] // (1024 * 1024))
    return event_ids


async def run_disk_check() -> None:
    dispatch(await asyncio.to_thread(check_disk_space))


async def run_tls_check() -> None:
    dispatch(await asyncio.to_thread(tlscheck.check_tls_certificate, get_settings()))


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
    scheduler.add_job(
        retry_pending_notifications,
        IntervalTrigger(minutes=5),
        id="notification-retry",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_disk_check,
        IntervalTrigger(minutes=15),
        id="disk-check",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC) + timedelta(seconds=30),
    )
    scheduler.add_job(
        run_tls_check,
        IntervalTrigger(hours=12),
        id="tls-check",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC) + timedelta(seconds=60),
    )
    if settings.update_check and updatecheck.is_release_build():
        # Every hour; check_for_update asks GitHub only when its last answer is a day old.
        scheduler.add_job(
            updatecheck.check_for_update,
            IntervalTrigger(hours=1),
            id="update-check",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(UTC) + timedelta(seconds=90),
        )
    log.info("scheduler started with %s camera(s)", len(cameras))


async def stop_scheduler() -> None:
    # First, do not start new jobs. Then cancel the captures that run and wait for them (manual
    # captures and scheduled captures).
    if scheduler.running:
        scheduler.shutdown(wait=False)
    for task in list(_capture_tasks):
        task.cancel()
    if _capture_tasks:
        await asyncio.gather(*list(_capture_tasks), return_exceptions=True)
    _capture_tasks.clear()
