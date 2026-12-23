# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import shutil
from datetime import datetime

from app.config import get_settings
from app.models import Camera, Destination, Snapshot, Transfer
from app.transfers.records import _maybe_delete_local


def make_destination(db, name):
    destination = Destination(
        name=name, protocol="sftp", host="127.0.0.1", username="user", base_dir="/x"
    )
    db.add(destination)
    db.flush()
    return destination


def make_camera(db, name="cam"):
    camera = Camera(
        name=name,
        url="http://camera/snap.jpg",
        enabled=True,
        interval_seconds=10,
    )
    db.add(camera)
    db.flush()
    return camera


def test_local_file_deleted_when_all_transfers_done(db):
    settings = get_settings()
    camera = make_camera(db)
    destination = make_destination(db, "dest-done")
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2026, 1, 1),
        status="ok",
        local_path="cam/done.jpg",
    )
    db.add(snapshot)
    db.flush()
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind="latest",
            remote_path="/x",
            status="ok",
        )
    )
    db.commit()

    path = settings.snapshot_dir / "cam/done.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"jpeg")

    _maybe_delete_local(db, settings, snapshot.id)
    db.commit()
    assert not path.exists()
    assert snapshot.local_path is None


def test_local_file_kept_while_transfer_pending(db):
    settings = get_settings()
    camera = make_camera(db, name="cam2")
    destination = make_destination(db, "dest-pending")
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2026, 1, 1),
        status="ok",
        local_path="cam2/pending.jpg",
    )
    db.add(snapshot)
    db.flush()
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind="archive",
            remote_path="/y",
            status="pending",
        )
    )
    db.commit()

    path = settings.snapshot_dir / "cam2/pending.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"jpeg")

    _maybe_delete_local(db, settings, snapshot.id)
    assert path.exists()
    assert snapshot.local_path == "cam2/pending.jpg"

    shutil.rmtree(settings.snapshot_dir / "cam2", ignore_errors=True)


def test_local_file_kept_after_failed_transfer_for_retry(db):
    settings = get_settings()
    camera = make_camera(db, name="cam-failed")
    destination = make_destination(db, "dest-failed")
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2026, 1, 1),
        status="ok",
        local_path="cam-failed/retry.jpg",
    )
    db.add(snapshot)
    db.flush()
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind="archive",
            remote_path="/retry",
            status="failed",
        )
    )
    db.commit()

    path = settings.snapshot_dir / "cam-failed/retry.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"jpeg")

    _maybe_delete_local(db, settings, snapshot.id)
    assert path.exists()
    assert snapshot.local_path == "cam-failed/retry.jpg"

    shutil.rmtree(settings.snapshot_dir / "cam-failed", ignore_errors=True)


def test_local_file_kept_when_configured(db):
    settings = get_settings()
    camera = make_camera(db, name="cam3")
    destination = make_destination(db, "dest-keep")
    camera.keep_local_after_upload = True
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2026, 1, 1),
        status="ok",
        local_path="cam3/keep.jpg",
    )
    db.add(snapshot)
    db.flush()
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind="latest",
            remote_path="/z",
            status="ok",
        )
    )
    db.commit()

    path = settings.snapshot_dir / "cam3/keep.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"jpeg")

    _maybe_delete_local(db, settings, snapshot.id)
    assert path.exists()
    assert snapshot.local_path == "cam3/keep.jpg"

    shutil.rmtree(settings.snapshot_dir / "cam3", ignore_errors=True)


def test_schedule_mode_waits_for_the_next_cron_time_and_never_repeats_it(db):
    from datetime import UTC, datetime, timedelta

    from app.transfers.worker import TransferWorker

    destination = Destination(
        name="scheduled",
        protocol="sftp",
        host="h",
        username="u",
        base_dir="/x",
        upload_mode="schedule",
        upload_schedule="*/5 * * * *",
    )
    db.add(destination)
    db.commit()
    worker = TransferWorker(destination.id)
    settings = get_settings()

    wait, immediate, due = worker._interval(settings)
    assert immediate is False and due is not None
    assert due.minute % 5 == 0 and due.second == 0
    assert 0 <= wait <= 300

    # After the run at "due", the same time is never scheduled again, even if the
    # clock still reads (almost) that time.
    worker._last_due, worker._due = due, None
    _, _, following = worker._interval(settings)
    assert following == due + timedelta(minutes=5)

    # A changed expression is picked up without a restart.
    destination.upload_schedule = "0 3 * * *"
    db.commit()
    _, _, changed = worker._interval(settings)
    assert changed is not None and changed != following
    assert changed > datetime.now(UTC)
