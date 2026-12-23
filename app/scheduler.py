# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import asyncio
import logging
import random
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from . import appsettings, storage, tlscheck, updatecheck
from .camera import CameraRuntime, fetch_snapshot, runtime_from_camera
from .config import Settings, get_settings
from .db import SessionLocal, compact_wal
from .eventtext import event_text
from .i18n import N_
from .imaging import prepare_image
from .models import Camera, CameraVariant, Event, Snapshot
from .notify import dispatch, retry_pending_notifications
from .stats import add_camera_stat
from .timeslots import aligned_to_local_day, is_active, slot_for
from .transfers.queue import enqueue_transfers, is_primary_set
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


def image_limit() -> asyncio.Semaphore:
    """Shared limit for image decoding, which needs much CPU and memory (captures and uploads in the
    GUI).
    """
    return _image_limit(get_settings())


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


def capture_jitter(target: Camera | CameraVariant) -> float:
    """Random delay after a slot. Thus, the cameras do not get images in the same second."""
    maximum = max(0, int(target.random_offset_seconds or 0))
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


def _set_of(db, camera: Camera, variant_id: int | None) -> CameraVariant | None:
    variant = db.get(CameraVariant, variant_id) if variant_id else None
    return variant if variant is not None and variant.camera_id == camera.id else None


def _load_capture(
    camera_id: int, variant_id: int | None, trigger: str, settings: Settings
) -> tuple[datetime, float, CameraRuntime, int | None] | None:
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return None
        if trigger == "scheduled" and not camera.enabled:
            return None
        variant = _set_of(db, camera, variant_id)
        if variant is None and trigger != "scheduled":
            variant = camera.primary_variant
        target = variant or camera
        now = utcnow()
        if trigger == "scheduled":
            if not is_active(target, now, settings.zone):
                return None
            slot = slot_for(now, target.interval_seconds, target.offset_seconds, settings.zone)
            duplicate = db.scalar(
                select(Snapshot.id)
                .where(
                    Snapshot.camera_id == camera.id,
                    Snapshot.variant_id == (variant.id if variant is not None else None),
                    Snapshot.slot_at == slot,
                    Snapshot.trigger == "scheduled",
                )
                .limit(1)
            )
            if duplicate:
                return None
            jitter = capture_jitter(target)
        else:
            slot = now
            jitter = 0.0
        return (
            slot,
            jitter,
            runtime_from_camera(camera, variant),
            (variant.id if variant is not None else None),
        )


async def run_capture(
    camera_id: int, variant_id: int | None = None, trigger: str = "scheduled"
) -> None:
    settings = get_settings()
    loaded = await asyncio.to_thread(_load_capture, camera_id, variant_id, trigger, settings)
    if loaded is None:
        return
    slot, jitter, runtime, variant_id = loaded

    if jitter > 0:
        await _sleep(jitter)

    async with _fetch_limit(settings):
        result = await fetch_snapshot(runtime, settings)
    if not result.ok:
        await _handle_failure(
            camera_id,
            slot,
            trigger,
            result.error or "unknown fetch error",
            result.duration_ms,
            variant_id,
        )
        return

    try:
        async with _image_limit(settings):
            prepared = await asyncio.to_thread(prepare_image, result.data or b"")
    except ValueError as exc:
        await _handle_failure(camera_id, slot, trigger, str(exc), result.duration_ms, variant_id)
        return

    await _handle_success(
        camera_id, slot, trigger, prepared, result.duration_ms, settings, variant_id
    )


async def _handle_success(
    camera_id,
    slot,
    trigger,
    prepared,
    duration_ms,
    settings: Settings,
    variant_id: int | None = None,
):
    try:
        outcome = await asyncio.to_thread(
            _record_success, camera_id, slot, trigger, prepared, duration_ms, settings, variant_id
        )
    except Exception as exc:
        # A full disk, an incorrect file name or a database error must show as a failed capture
        # (status, events, placeholder), not only in the log.
        log.exception("could not store snapshot for camera %s", camera_id)
        await _handle_failure(
            camera_id,
            slot,
            trigger,
            f"cannot save the image: {type(exc).__name__}: {exc}",
            duration_ms,
            variant_id,
        )
        return
    if outcome is None:
        return
    event_ids, wake = outcome
    await wake_destinations(wake)
    dispatch(event_ids)


def _record_success(
    camera_id,
    slot,
    trigger,
    prepared,
    duration_ms,
    settings: Settings,
    variant_id: int | None = None,
) -> tuple[list[int], set[int]] | None:
    event_ids: list[int] = []
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return None
        variant = _set_of(db, camera, variant_id)
        label = f"'{camera.name}'" + (f" [{variant.name}]" if variant else "")
        updates_preview = is_primary_set(camera, variant)
        latest_set = variant.id if variant is not None else None
        relative, path = storage.write_local_snapshot(
            settings, camera, slot, prepared.data, variant
        )
        try:
            outcome = _record_success_rows(
                db,
                camera,
                variant,
                label,
                relative,
                slot,
                trigger,
                prepared,
                duration_ms,
                settings,
                event_ids,
            )
        except BaseException:
            db.rollback()
            path.unlink(missing_ok=True)
            raise
    try:
        storage.save_latest_image(settings, camera_id, latest_set, prepared.data)
        if updates_preview:
            storage.save_preview_image(settings, camera_id, prepared.data)
    except OSError:
        log.warning("could not store the newest image of camera %s", camera_id)
    return outcome


def _record_success_rows(
    db,
    camera: Camera,
    variant: CameraVariant | None,
    label: str,
    relative: str,
    slot,
    trigger: str,
    prepared,
    duration_ms,
    settings: Settings,
    event_ids: list[int],
) -> tuple[list[int], set[int]]:
    now = utcnow()

    status = "ok"
    # Each set has its own image, so each set counts its own repetitions.
    target = variant if variant is not None else camera
    if prepared.sha256 == target.last_sha256:
        target.identical_count += 1
    else:
        target.identical_count = 0
        target.is_stale = False
    target.last_sha256 = prepared.sha256

    if camera.stale_threshold > 0 and target.identical_count >= camera.stale_threshold:
        status = "stale"
        if not target.is_stale:
            target.is_stale = True
            event = Event(
                camera_id=camera.id,
                kind="camera_stale",
                **event_text(
                    N_("Camera {camera} sent the same image {count} times in sequence"),
                    camera=label,
                    count=target.identical_count,
                ),
            )
            db.add(event)
            db.flush()
            event_ids.append(event.id)
    elif camera.stale_threshold == 0:
        target.is_stale = False
    if variant is not None:
        camera.is_stale = any(item.is_stale for item in camera.enabled_variants)

    snapshot = Snapshot(
        camera_id=camera.id,
        variant_id=variant.id if variant is not None else None,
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

    if (
        camera.recovering
        and camera.consecutive_successes >= max(1, camera.recovery_threshold)
        and not _other_set_fails(db, camera, variant)
    ):
        camera.recovering = False
        event = Event(
            camera_id=camera.id,
            kind="camera_recovery",
            **event_text(
                N_("Camera {camera} is online again after {count} good capture(s)"),
                camera=label,
                count=camera.consecutive_successes,
            ),
        )
        db.add(event)
        db.flush()
        event_ids.append(event.id)

    if trigger == "scheduled":
        add_camera_stat(db, camera.id, now, status, duration_ms)
    wake = enqueue_transfers(db, camera, snapshot, settings, variant=variant)
    db.commit()
    return event_ids, wake


def _other_set_fails(db, camera: Camera, variant: CameraVariant | None) -> bool:
    """True if the last capture of a different active set failed: the outage is not over."""
    for other in camera.enabled_variants:
        if variant is not None and other.id == variant.id:
            continue
        last = db.scalar(
            select(Snapshot.status)
            .where(Snapshot.camera_id == camera.id, Snapshot.variant_id == other.id)
            .order_by(Snapshot.id.desc())
            .limit(1)
        )
        if last == "failed":
            return True
    return False


async def _handle_failure(
    camera_id,
    slot,
    trigger,
    error: str,
    duration_ms: int,
    variant_id: int | None = None,
):
    outcome = await asyncio.to_thread(
        _record_failure, camera_id, slot, trigger, error, duration_ms, variant_id
    )
    if outcome is None:
        return
    event_ids, wake = outcome
    await wake_destinations(wake)
    dispatch(event_ids)


def _record_failure(
    camera_id,
    slot,
    trigger,
    error: str,
    duration_ms: int,
    variant_id: int | None = None,
) -> tuple[list[int], set[int]] | None:
    settings = get_settings()
    error = redact_text(error)
    event_ids: list[int] = []
    wake: set[int] = set()
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return None
        variant = _set_of(db, camera, variant_id)
        label = f"'{camera.name}'" + (f" [{variant.name}]" if variant else "")
        now = utcnow()
        camera.last_attempt_at = now
        camera.consecutive_failures += 1
        camera.consecutive_successes = 0
        # The recovery is not reported yet: a new failure belongs to the same outage.
        relapse = camera.recovering
        camera.last_error = error

        snapshot = Snapshot(
            camera_id=camera.id,
            variant_id=variant.id if variant is not None else None,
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
            camera.recovering = False
            just_offline = True
        if just_offline and not relapse:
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
                **(
                    event_text(
                        N_(
                            "Camera {camera} is offline after {count} failed attempt(s): "
                            "{error} (destinations: {destinations})"
                        ),
                        camera=label,
                        count=camera.consecutive_failures,
                        error=error,
                        destinations=destinations,
                    )
                    if destinations
                    else event_text(
                        N_("Camera {camera} is offline after {count} failed attempt(s): {error}"),
                        camera=label,
                        count=camera.consecutive_failures,
                        error=error,
                    )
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
                variant=variant,
            )
        db.commit()
    return event_ids, wake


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
