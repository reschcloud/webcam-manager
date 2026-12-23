# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Regression tests for the security/stability audit fixes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from app import notify, storage
from app.camera import FetchResult
from app.config import get_settings
from app.imaging import prepare_image
from app.models import (
    Camera,
    Destination,
    Event,
    Snapshot,
    Transfer,
)
from app.scheduler import _trigger, run_capture
from app.timeslots import slot_for
from app.transfers import queue, worker
from app.transfers.worker import NOT_ATTEMPTED, ItemResult
from app.util import render_template, utcnow
from app.web.auth import _check_password, rate_limit_key

# ---------------------------------------------------------------- helpers


def make_camera(db, name="cam", **overrides):
    values = dict(
        name=name,
        url="http://camera/snap.jpg",
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5,
        failure_threshold=1,
    )
    values.update(overrides)
    camera = Camera(**values)
    db.add(camera)
    db.flush()
    return camera


def make_destination(db, name="dest", **overrides):
    values = dict(
        name=name,
        protocol="sftp",
        host="127.0.0.1",
        username="user",
        base_dir="/srv",
        enabled=True,
        max_attempts=3,
        max_age_hours=24,
        failure_threshold=1,
    )
    values.update(overrides)
    destination = Destination(**values)
    db.add(destination)
    db.flush()
    return destination


def make_snapshot(db, camera, *, captured_at=None, local_path=None, size=10):
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=captured_at or utcnow(),
        captured_at=captured_at or utcnow(),
        status="ok",
        local_path=local_path,
        size_bytes=size,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def make_transfer(db, snapshot, destination, *, kind="archive", status="pending", **extra):
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=destination.id,
        kind=kind,
        remote_path=f"/srv/{snapshot.id}-{kind}.jpg",
        status=status,
        **extra,
    )
    db.add(transfer)
    db.flush()
    return transfer


# ---------------------------------------------------------------- cleanup


def test_cleanup_runs_in_chunks_and_keeps_pending(db):
    settings = get_settings()
    camera = make_camera(db)
    destination = make_destination(db)
    old = utcnow() - timedelta(days=400)
    paths = []
    for index in range(7):
        relative = f"cam/old/{index}.jpg"
        path = settings.snapshot_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        paths.append(path)
        snapshot = make_snapshot(db, camera, captured_at=old, local_path=relative)
        if index == 0:
            make_transfer(db, snapshot, destination, status="pending")
    db.commit()

    result = storage.cleanup(settings, db, chunk_size=2)

    assert result["snapshots"] == 6
    remaining = db.query(Snapshot).all()
    assert len(remaining) == 1
    assert remaining[0].local_path == "cam/old/0.jpg"
    assert paths[0].exists()
    assert not any(path.exists() for path in paths[1:])


def test_cleanup_quota_skips_retryable_and_removes_empty_dirs(db):
    from app import appsettings

    settings = get_settings()
    camera = make_camera(db)
    destination = make_destination(db)
    appsettings.set_setting(db, "cache_quota_mb", "2")
    big = 700 * 1024
    created = []
    for index in range(3):
        relative = f"cam/quota/{index}/img.jpg"
        path = settings.snapshot_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        snapshot = make_snapshot(
            db,
            camera,
            captured_at=utcnow() - timedelta(minutes=10 - index),
            local_path=relative,
            size=big,
        )
        created.append((snapshot, path))
    # The oldest one still has to be uploaded and must survive.
    make_transfer(db, created[0][0], destination, status="failed")
    db.commit()

    storage.cleanup(settings, db, chunk_size=1)

    db.expire_all()
    first, second, third = (db.get(Snapshot, snapshot.id) for snapshot, _ in created)
    assert first.local_path is not None
    assert second.local_path is None
    assert third.local_path is not None
    assert not created[1][1].parent.exists()


# ---------------------------------------------------------------- worker


def test_not_attempted_archives_do_not_burn_attempts(db):
    camera = make_camera(db)
    destination = make_destination(db, max_attempts=1)
    snapshots = [make_snapshot(db, camera) for _ in range(3)]
    transfers = [
        make_transfer(db, snapshot, destination, status="in_progress", attempts=1)
        for snapshot in snapshots
    ]
    db.commit()

    results = [
        ItemResult(transfers[0].id, snapshots[0].id, success=False, error="disk full"),
        *[
            ItemResult(t.id, s.id, success=False, error=NOT_ATTEMPTED, attempted=False)
            for t, s in zip(transfers[1:], snapshots[1:], strict=True)
        ],
    ]
    worker._record_results(results, destination.id, None)

    db.expire_all()
    states = [(t.status, t.attempts) for t in db.query(Transfer).order_by(Transfer.id)]
    assert states[0] == ("failed", 1)
    assert states[1:] == [("pending", 0), ("pending", 0)]
    kinds = [event.kind for event in db.query(Event).all()]
    assert "uploads_expired" in kinds


def test_connection_failure_refunds_attempts_until_max_age(db):
    camera = make_camera(db)
    destination = make_destination(db, max_attempts=1, max_age_hours=1)
    fresh = make_transfer(db, make_snapshot(db, camera), destination, status="in_progress")
    fresh.attempts = 1
    stale = make_transfer(db, make_snapshot(db, camera), destination, status="in_progress")
    stale.attempts = 1
    stale.age_anchor = utcnow() - timedelta(hours=2)
    db.commit()

    items = [
        worker.WorkItem(
            transfer_id=transfer.id,
            snapshot_id=transfer.snapshot_id,
            destination_id=destination.id,
            kind="archive",
            remote_path=transfer.remote_path,
            local_path=None,
            camera_id=camera.id,
            variant_id=None,
            camera_name=camera.name,
            slot_at=utcnow(),
            fallback_image=None,
            created_at=transfer.created_at,
            attempts=1,
        )
        for transfer in (fresh, stale)
    ]
    event_ids = worker._record_open_failure(items, destination.id, "connection refused")

    db.expire_all()
    assert db.get(Transfer, fresh.id).status == "pending"
    assert db.get(Transfer, fresh.id).attempts == 0
    assert db.get(Transfer, stale.id).status == "expired"
    kinds = {db.get(Event, event_id).kind for event_id in event_ids}
    assert {"destination_offline", "uploads_expired"} <= kinds


def test_undecryptable_credentials_raise_destination_event(db):
    camera = make_camera(db)
    destination = make_destination(db, auth_type="password", password_enc="not-a-token")
    make_transfer(db, make_snapshot(db, camera), destination)
    db.commit()

    event_ids: list[int] = []
    assert worker._claim(destination.id, get_settings(), event_ids) is None

    db.expire_all()
    destination = db.get(Destination, destination.id)
    assert destination.is_offline
    assert "WCM_SECRET_KEY" in (destination.last_error or "")
    assert [db.get(Event, event_id).kind for event_id in event_ids] == ["destination_offline"]


def test_results_skip_transfers_no_longer_in_progress(db):
    camera = make_camera(db)
    destination = make_destination(db)
    snapshot = make_snapshot(db, camera)
    transfer = make_transfer(db, snapshot, destination, status="pending")
    db.commit()

    worker._record_results(
        [ItemResult(transfer.id, snapshot.id, success=True, size_bytes=5)], destination.id, None
    )

    db.expire_all()
    assert db.get(Transfer, transfer.id).status == "pending"


def test_defer_transfer_backoff_follows_failure_streak(db):
    camera = make_camera(db)
    destination = make_destination(db)
    transfer = make_transfer(db, make_snapshot(db, camera), destination, attempts=1)
    now = utcnow()
    queue.defer_transfer(transfer, destination, now, failures=3)
    assert transfer.status == "pending"
    assert transfer.attempts == 0
    assert transfer.next_attempt_at == now + timedelta(seconds=queue.backoff_seconds(3))


# ---------------------------------------------------------------- capture


async def test_storage_error_is_recorded_as_failed_capture(db, monkeypatch):
    camera = make_camera(db)
    db.commit()

    async def fake_fetch(*args, **kwargs):
        from datetime import datetime as dt

        from app.imaging import make_placeholder

        return FetchResult(ok=True, data=make_placeholder("cam", dt(2026, 1, 1)), duration_ms=1)

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("app.scheduler.fetch_snapshot", fake_fetch)
    monkeypatch.setattr("app.storage.write_local_snapshot", full_disk)

    await run_capture(camera.id, trigger="manual")

    db.expire_all()
    snapshot = db.query(Snapshot).one()
    assert snapshot.status == "failed"
    assert "No space left" in (snapshot.error or "")
    assert db.get(Camera, camera.id).is_offline


def test_disk_check_raises_and_clears_event(db, monkeypatch):
    from app import appsettings
    from app.scheduler import check_disk_space

    gib = 1024**3
    usage = {"total": 100 * gib, "used": 0, "free": 1 * gib}
    monkeypatch.setattr("app.storage.disk_usage", lambda settings: dict(usage))

    first = check_disk_space()
    assert [db.get(Event, event_id).kind for event_id in first] == ["disk_low"]
    assert check_disk_space() == []

    usage["free"] = 50 * gib
    recovered = check_disk_space()
    db.expire_all()
    assert [db.get(Event, event_id).kind for event_id in recovered] == ["disk_recovery"]
    assert not appsettings.get_bool(db, "disk_low_active")


# ---------------------------------------------------------------- notifications


async def test_failed_notification_is_retried_and_reported_once(db, monkeypatch):
    from app import appsettings

    appsettings.set_setting(db, "smtp_enabled", "true")
    appsettings.set_setting(db, "smtp_host", "mail.example.test")
    appsettings.set_setting(db, "smtp_to", "ops@example.test")
    event = Event(kind="camera_offline", message="down", created_at=utcnow() - timedelta(minutes=5))
    db.add(event)
    db.commit()

    calls = {"count": 0}

    def failing(config, subject, body, telegram_text, done):
        calls["count"] += 1
        return notify.Delivery(errors=["email: unreachable"], retry=True)

    monkeypatch.setattr(notify, "deliver", failing)
    assert await notify.notify_event(event.id) is False
    await notify.retry_pending_notifications()

    db.expire_all()
    assert calls["count"] == 2
    assert db.get(Event, event.id).notify_attempts == 2
    reports = db.query(Event).filter(Event.kind == "notification_failed").all()
    assert len(reports) == 1

    monkeypatch.setattr(notify, "deliver", lambda *args: notify.Delivery())
    await notify.retry_pending_notifications()
    db.expire_all()
    assert db.get(Event, event.id).notified


async def test_event_of_a_muted_camera_is_marked_and_not_sent(db, monkeypatch):
    camera = make_camera(db)
    camera.muted = True
    event = Event(kind="camera_offline", message="down", camera_id=camera.id)
    db.add(event)
    db.commit()
    monkeypatch.setattr(notify, "deliver", lambda *_: pytest.fail("must not send"))
    assert await notify.notify_event(event.id)
    db.expire_all()
    assert db.get(Event, event.id).notified


# ---------------------------------------------------------------- time slots


def test_daily_slot_stays_on_local_wall_clock_across_dst():
    berlin = ZoneInfo("Europe/Berlin")
    noon = 12 * 3600
    winter = datetime(2026, 1, 15, 11, 30)  # 12:30 CET
    summer = datetime(2026, 7, 15, 10, 30)  # 12:30 CEST
    winter_slot = slot_for(winter, 86400, noon, berlin)
    summer_slot = slot_for(summer, 86400, noon, berlin)
    assert winter_slot.replace(tzinfo=UTC).astimezone(berlin).hour == 12
    assert summer_slot.replace(tzinfo=UTC).astimezone(berlin).hour == 12
    # Before 12:00 local time the slot is yesterday's.
    early = slot_for(datetime(2026, 7, 15, 8, 0), 86400, noon, berlin)
    assert early == datetime(2026, 7, 14, 10, 0)


def test_short_intervals_keep_utc_rhythm():
    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 7, 15, 10, 31, 20)
    assert slot_for(now, 300, 0, berlin) == slot_for(now, 300, 0)


def test_daily_interval_uses_local_cron_trigger():
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    trigger = _trigger(86400, 12 * 3600 + 15 * 60, get_settings())
    assert isinstance(trigger, CronTrigger)
    fields = {field.name: str(field) for field in trigger.fields}
    assert (fields["hour"], fields["minute"], fields["second"]) == ("12", "15", "0")
    trigger = _trigger(3 * 3600, 3600, get_settings())
    assert {field.name: str(field) for field in trigger.fields}["hour"] == "1-23/3"
    assert isinstance(_trigger(300, 0, get_settings()), IntervalTrigger)


# ---------------------------------------------------------------- images & templates


def _png(width: int, height: int, mode: str = "1") -> bytes:
    out = BytesIO()
    Image.new(mode, (width, height)).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_pixel_limit_is_enforced_below_pillows_hard_limit():
    with pytest.raises(ValueError, match="pixel limit"):
        prepare_image(_png(8000, 7000))


def test_unexpected_image_formats_are_refused():
    out = BytesIO()
    Image.new("RGB", (4, 4)).save(out, format="TIFF")
    with pytest.raises(ValueError):
        prepare_image(out.getvalue())


@pytest.mark.parametrize(
    "template",
    ["{timestamp.tzinfo}", "{camera.__class__}", "{camera[0]}", "{camera:>99999}"],
)
def test_templates_reject_attribute_access_and_huge_widths(template):
    with pytest.raises(ValueError):
        render_template(template, {"camera": "x", "timestamp": datetime(2026, 1, 1)})


def test_templates_still_render_date_formats():
    context = {"camera_slug": "cam", "timestamp": datetime(2026, 1, 2, 3, 4, 5)}
    rendered = render_template("{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg", context)
    assert rendered == "cam/2026/01/02/030405.jpg"


# ---------------------------------------------------------------- auth helpers


def test_rate_limit_groups_ipv6_by_prefix():
    assert rate_limit_key("2001:db8::1") == rate_limit_key("2001:db8::ffff")
    assert rate_limit_key("2001:db8:0:1::1") != rate_limit_key("2001:db8::1")
    assert rate_limit_key("::ffff:192.0.2.7") == "192.0.2.7"
    assert rate_limit_key("192.0.2.7") == "192.0.2.7"


def test_non_ascii_password_does_not_crash(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_password", "Grüße-und-Küsse-2026")
    assert _check_password("Grüße-und-Küsse-2026")
    assert not _check_password("fälsch")


def test_link_with_variant_override_uses_destination_dir(db):
    # Smoke check that per-set filenames keep working with the restored fields.
    from types import SimpleNamespace

    from app.timeslots import latest_path_for

    destination = SimpleNamespace(name="d", base_dir="/srv")
    link = SimpleNamespace(remote_dir_template="{camera_slug}", latest_filename="current.jpg")
    variant = SimpleNamespace(name="Large", latest_filename="large.jpg")
    camera = SimpleNamespace(name="Cam")
    path = latest_path_for(destination, link, camera, utcnow(), ZoneInfo("UTC"), variant)
    assert path == "/srv/cam/large.jpg"
