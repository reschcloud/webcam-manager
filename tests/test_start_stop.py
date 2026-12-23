# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Start and stop of the scheduler and of the transfer workers."""

from __future__ import annotations

import asyncio

from app import scheduler
from app.config import get_settings
from app.models import Camera, Destination, Snapshot, Transfer
from app.transfers import worker
from app.util import utcnow


async def test_scheduler_plans_active_cameras_and_stops_running_captures(db, monkeypatch):
    db.add_all(
        [
            Camera(name="On", url="http://camera.example.test/a.jpg", enabled=True),
            Camera(name="Off", url="http://camera.example.test/b.jpg", enabled=False),
        ]
    )
    db.commit()
    active = db.query(Camera).filter_by(name="On").one()
    monkeypatch.setattr(get_settings(), "scheduler_enabled", True)
    await scheduler.start_scheduler(get_settings())
    try:
        assert scheduler.scheduler.running
        assert scheduler.next_run_for(active.id) is not None
        jobs = {job.id for job in scheduler.scheduler.get_jobs()}
        assert {"cleanup", "notification-retry", "disk-check", "tls-check"} <= jobs
        assert len([job for job in jobs if job.startswith(scheduler.JOB_PREFIX)]) == 1

        started = asyncio.Event()

        async def endless(*args, **kwargs):
            started.set()
            await asyncio.sleep(3600)

        monkeypatch.setattr(scheduler, "run_capture", endless)
        scheduler.spawn_capture(active.id)
        await asyncio.wait_for(started.wait(), 5)
    finally:
        await asyncio.wait_for(scheduler.stop_scheduler(), 5)
    await asyncio.sleep(0)
    assert not scheduler.scheduler.running
    assert not scheduler._capture_tasks


async def test_workers_start_for_active_destinations_and_stop(db):
    camera = Camera(name="Garden", url="http://camera.example.test/a.jpg")
    on = Destination(name="On", protocol="sftp", host="files.example.test", enabled=True)
    off = Destination(name="Off", protocol="sftp", host="files.example.test", enabled=False)
    # The worker waits for its time. Thus, the test opens no connection.
    on.upload_mode, on.upload_schedule = "schedule", "0 0 1 1 *"
    db.add_all([camera, on, off])
    db.flush()
    snapshot = Snapshot(camera_id=camera.id, slot_at=utcnow(), status="ok")
    db.add(snapshot)
    db.flush()
    stranded = Transfer(
        snapshot_id=snapshot.id,
        destination_id=off.id,
        remote_path="/a.jpg",
        kind="archive",
        status="in_progress",
        claimed_at=utcnow(),
    )
    db.add(stranded)
    db.commit()
    await worker.start_transfer_workers(get_settings())
    try:
        assert set(worker._workers) == {on.id}
        db.expire_all()
        # A transfer that the last run of the app did not complete waits in the queue again.
        assert stranded.status == "pending"
    finally:
        await asyncio.wait_for(worker.stop_transfer_workers(timeout=5), 10)
    assert not worker._workers and not worker._tasks
    # Captures that end during the shutdown start no new worker.
    assert worker.ensure_worker(on.id) is False
