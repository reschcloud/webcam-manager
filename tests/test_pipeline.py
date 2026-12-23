# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime

import pytest

from app.camera import FetchResult
from app.config import get_settings
from app.models import (
    Camera,
    CameraDestination,
    CameraVariant,
    Destination,
    Event,
    Snapshot,
    Transfer,
)
from app.scheduler import run_capture


def fake_image() -> bytes:
    from app.imaging import make_placeholder

    return make_placeholder("cam", datetime(2026, 1, 1, 12, 0))


def make_camera(db, **overrides):
    values = dict(
        name="cam",
        url="http://camera/snap.jpg",
        enabled=True,
        interval_seconds=10,
        timeout_seconds=5,
        failure_threshold=1,
        recovery_threshold=2,
        stale_threshold=0,
        fallback_mode="every_slot",
    )
    values.update(overrides)
    camera = Camera(**values)
    db.add(camera)
    db.flush()
    return camera


def make_destination(db):
    destination = Destination(
        name="dest",
        protocol="sftp",
        host="127.0.0.1",
        username="user",
        base_dir="/srv/cams",
        enabled=True,
        upload_mode="interval",
        upload_interval_seconds=3600,
        max_attempts=2,
        max_age_hours=24,
        failure_threshold=1,
    )
    db.add(destination)
    db.flush()
    return destination


def make_link(db, camera, destination):
    db.add(
        CameraDestination(
            camera_id=camera.id,
            destination_id=destination.id,
            enabled=True,
            remote_dir_template="{camera_slug}",
            archive_filename_template="{camera_slug}_{timestamp:%H%M%S}.jpg",
            latest_filename="current.jpg",
        )
    )
    db.commit()
    db.refresh(camera)


def patch_fetch(monkeypatch, result: FetchResult):
    async def fake(*args, **kwargs):
        return result

    monkeypatch.setattr("app.scheduler.fetch_snapshot", fake)


async def test_success_writes_snapshot_and_queue(db, monkeypatch):
    camera = make_camera(db)
    destination = make_destination(db)
    make_link(db, camera, destination)
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=3),
    )

    await run_capture(camera.id, trigger="manual")

    db.expire_all()
    snapshots = db.query(Snapshot).all()
    assert len(snapshots) == 1
    assert snapshots[0].status == "ok"
    assert snapshots[0].local_path
    path = get_settings().snapshot_dir / snapshots[0].local_path
    assert path.exists()
    preview = get_settings().preview_dir / f"{camera.id}.jpg"
    assert preview.read_bytes() == path.read_bytes()

    transfers = db.query(Transfer).order_by(Transfer.kind).all()
    assert [(t.kind, t.status) for t in transfers] == [
        ("archive", "pending"),
        ("latest", "pending"),
    ]

    camera = db.get(Camera, camera.id)
    assert camera.is_offline is False
    assert camera.consecutive_failures == 0
    assert camera.last_success_at is not None


async def test_failure_marks_offline_and_queues_fallback(db, monkeypatch):
    camera = make_camera(db)
    destination = make_destination(db)
    make_link(db, camera, destination)
    patch_fetch(monkeypatch, FetchResult(ok=False, error="connection refused", duration_ms=4))

    await run_capture(camera.id, trigger="manual")

    db.expire_all()
    snapshot = db.query(Snapshot).one()
    assert snapshot.status == "failed"
    assert "connection refused" in snapshot.error

    camera = db.get(Camera, camera.id)
    assert camera.is_offline is True
    assert camera.consecutive_failures == 1

    transfers = sorted(t.kind for t in db.query(Transfer).all())
    assert transfers == ["fallback_archive", "fallback_latest"]

    events = [event.kind for event in db.query(Event).all()]
    assert "camera_offline" in events


async def test_recovery_notification_after_threshold(db, monkeypatch):
    camera = make_camera(db, recovery_threshold=2)
    destination = make_destination(db)
    make_link(db, camera, destination)

    patch_fetch(monkeypatch, FetchResult(ok=False, error="down", duration_ms=1))
    await run_capture(camera.id, trigger="manual")

    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1),
    )
    await run_capture(camera.id, trigger="manual")
    db.expire_all()
    camera = db.get(Camera, camera.id)
    assert camera.is_offline is False
    assert camera.recovering is True

    await run_capture(camera.id, trigger="manual")
    db.expire_all()
    camera = db.get(Camera, camera.id)
    assert camera.recovering is False
    event_kinds = [event.kind for event in db.query(Event).all()]
    assert event_kinds.count("camera_recovery") == 1


async def test_stale_detection(db, monkeypatch):
    camera = make_camera(db, stale_threshold=1)
    destination = make_destination(db)
    make_link(db, camera, destination)
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1),
    )

    await run_capture(camera.id, trigger="manual")
    await run_capture(camera.id, trigger="manual")

    db.expire_all()
    statuses = [snapshot.status for snapshot in db.query(Snapshot).order_by(Snapshot.id)]
    assert statuses == ["ok", "stale"]
    camera = db.get(Camera, camera.id)
    assert camera.is_stale is True
    assert "camera_stale" in [event.kind for event in db.query(Event).all()]


async def test_capture_uses_variant_url_and_filename(db, monkeypatch):
    camera = make_camera(db, url="http://camera.local/default.jpg")
    variant = CameraVariant(
        camera=camera,
        name="Small",
        url="http://camera.local/small.jpg",
        interval_seconds=10,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )
    db.add(variant)
    db.commit()
    seen = {}

    async def fake_fetch(runtime, settings):
        seen["url"] = runtime.url
        return FetchResult(
            ok=True,
            data=fake_image(),
            status_code=200,
            duration_ms=1,
        )

    monkeypatch.setattr("app.scheduler.fetch_snapshot", fake_fetch)
    await run_capture(camera.id, variant_id=variant.id, trigger="manual")

    db.expire_all()
    snapshot = db.query(Snapshot).one()
    assert snapshot.variant_id == variant.id
    assert snapshot.local_path
    assert "/small/" in snapshot.local_path
    assert snapshot.local_path.endswith(".jpg")
    assert seen["url"] == "http://camera.local/small.jpg"


async def test_scheduled_capture_applies_random_offset(db, monkeypatch):
    camera = make_camera(db, random_offset_seconds=30)
    db.commit()
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1),
    )
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("app.scheduler._sleep", fake_sleep)
    monkeypatch.setattr("app.scheduler.random.uniform", lambda _start, _end: 7.5)

    await run_capture(camera.id, trigger="scheduled")

    assert slept == [7.5]
    db.expire_all()
    assert db.query(Snapshot).one().status == "ok"


def test_variant_job_ids_are_distinct():
    from app.scheduler import job_id

    assert job_id(1) == "camera-1"
    assert job_id(1, 2) == "camera-1-v2"
    assert job_id(1, 3) != job_id(1, 2)


async def test_manual_capture_ignores_random_offset(db, monkeypatch):
    camera = make_camera(db, random_offset_seconds=30)
    db.commit()
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1),
    )
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("app.scheduler._sleep", fake_sleep)

    await run_capture(camera.id, trigger="manual")

    assert slept == []


async def test_invalid_image_is_a_failure(db, monkeypatch):
    camera = make_camera(db)
    destination = make_destination(db)
    make_link(db, camera, destination)
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=b"<html>login</html>", status_code=200, duration_ms=1),
    )

    await run_capture(camera.id, trigger="manual")

    db.expire_all()
    snapshot = db.query(Snapshot).one()
    assert snapshot.status == "failed"
    assert "not a decodable image" in snapshot.error


@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
async def test_trigger_is_recorded(db, monkeypatch, trigger):
    camera = make_camera(db)
    destination = make_destination(db)
    make_link(db, camera, destination)
    patch_fetch(
        monkeypatch,
        FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1),
    )
    await run_capture(camera.id, trigger=trigger)
    db.expire_all()
    assert db.query(Snapshot).one().trigger == trigger


def _variant(camera, name: str, url: str) -> CameraVariant:
    return CameraVariant(
        camera=camera,
        name=name,
        url=url,
        interval_seconds=10,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )


async def test_only_first_enabled_set_updates_preview(db, monkeypatch):
    from app.imaging import make_placeholder

    camera = make_camera(db, url="http://camera.local/default.jpg")
    first = _variant(camera, "Main", "http://camera.local/main.jpg")
    second = _variant(camera, "Other", "http://camera.local/other.jpg")
    db.add_all([first, second])
    db.commit()
    images = {
        "http://camera.local/main.jpg": make_placeholder("main", datetime(2026, 1, 1, 12, 0)),
        "http://camera.local/other.jpg": make_placeholder("other", datetime(2026, 1, 1, 12, 0)),
    }

    async def fake_fetch(runtime, settings):
        return FetchResult(ok=True, data=images[runtime.url], status_code=200, duration_ms=1)

    monkeypatch.setattr("app.scheduler.fetch_snapshot", fake_fetch)
    preview = get_settings().preview_dir / f"{camera.id}.jpg"

    await run_capture(camera.id, variant_id=first.id, trigger="manual")
    main_preview = preview.read_bytes()
    await run_capture(camera.id, variant_id=second.id, trigger="manual")
    assert preview.read_bytes() == main_preview

    # Disabling the first set makes the next enabled one the preview source.
    first.enabled = False
    db.commit()
    await run_capture(camera.id, variant_id=second.id, trigger="manual")
    assert preview.read_bytes() != main_preview


def add_sets(db, camera, *names) -> list[int]:
    from app.models import CameraVariant

    sets = [
        CameraVariant(camera_id=camera.id, name=name, url=f"http://camera/{name}.jpg")
        for name in names
    ]
    db.add_all(sets)
    db.commit()
    db.refresh(camera)
    return [item.id for item in sets]


def patch_sets(monkeypatch, results: dict[str, FetchResult]):
    async def fake(runtime, *args, **kwargs):
        return results[runtime.url.rsplit("/", 1)[1].split(".")[0]]

    monkeypatch.setattr("app.scheduler.fetch_snapshot", fake)


def event_kinds(db) -> list[str]:
    db.expire_all()
    return [event.kind for event in db.query(Event).order_by(Event.id)]


@pytest.mark.parametrize("good_captures", [1, 5])
async def test_one_failing_set_makes_one_outage(db, monkeypatch, good_captures):
    """The good set must not end the outage of the other one, also with a shorter interval."""
    camera = make_camera(db, recovery_threshold=2)
    good, bad = add_sets(db, camera, "good", "bad")
    ok = FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1)
    results = {"good": ok, "bad": FetchResult(ok=False, error="HTTP 404", duration_ms=1)}
    patch_sets(monkeypatch, results)
    for _ in range(4):
        await run_capture(camera.id, variant_id=bad, trigger="manual")
        for _ in range(good_captures):
            await run_capture(camera.id, variant_id=good, trigger="manual")
    assert event_kinds(db) == ["camera_offline"]

    results["bad"] = ok
    await run_capture(camera.id, variant_id=bad, trigger="manual")
    await run_capture(camera.id, variant_id=good, trigger="manual")
    assert event_kinds(db) == ["camera_offline", "camera_recovery"]


async def test_relapse_below_the_threshold_still_reports_the_recovery(db, monkeypatch):
    camera = make_camera(db, failure_threshold=2, recovery_threshold=2)
    db.commit()
    ok = FetchResult(ok=True, data=fake_image(), status_code=200, duration_ms=1)
    down = FetchResult(ok=False, error="down", duration_ms=1)
    seen = []
    for result in (down, down, ok, down, ok, ok):
        patch_fetch(monkeypatch, result)
        await run_capture(camera.id, trigger="manual")
        db.expire_all()
        seen.append(db.get(Camera, camera.id).consecutive_failures)
    # Also a failure below the threshold is saved.
    assert seen == [1, 2, 0, 1, 0, 0]
    assert event_kinds(db) == ["camera_offline", "camera_recovery"]


async def test_unchanged_images_are_counted_for_each_set(db, monkeypatch):
    camera = make_camera(db, stale_threshold=2)
    first, second = add_sets(db, camera, "small", "large")
    from app.imaging import make_placeholder

    images = {
        name: FetchResult(ok=True, data=make_placeholder(name, datetime(2026, 1, 1)), duration_ms=1)
        for name in ("small", "large")
    }
    patch_sets(monkeypatch, images)
    for _ in range(4):
        await run_capture(camera.id, variant_id=first, trigger="manual")
        await run_capture(camera.id, variant_id=second, trigger="manual")
    assert event_kinds(db) == ["camera_stale", "camera_stale"]
    assert db.get(Camera, camera.id).is_stale is True

    for name in ("small", "large"):
        images[name] = FetchResult(
            ok=True, data=make_placeholder(name, datetime(2026, 1, 2)), duration_ms=1
        )
    await run_capture(camera.id, variant_id=first, trigger="manual")
    db.expire_all()
    assert db.get(Camera, camera.id).is_stale is True
    await run_capture(camera.id, variant_id=second, trigger="manual")
    db.expire_all()
    assert db.get(Camera, camera.id).is_stale is False
