# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.crypto import encrypt_with_keys
from app.models import Camera, CameraDestination, Destination, Snapshot, Transfer
from app.transfers import queue
from app.util import utcnow


def settings():
    return SimpleNamespace(zone=ZoneInfo("UTC"), secret_key="test-secret-key")


def make_camera(db, **overrides):
    values = dict(
        name="cam",
        url="http://camera/snap.jpg",
        enabled=True,
    )
    values.update(overrides)
    camera = Camera(**values)
    db.add(camera)
    db.flush()
    return camera


def make_destination(db, **overrides):
    values = dict(
        name="dest",
        protocol="sftp",
        host="server",
        username="user",
        base_dir="/srv/cams",
        enabled=True,
        upload_mode="immediate",
        max_batch_size=50,
        max_attempts=3,
        max_age_hours=24,
        failure_threshold=2,
    )
    values.update(overrides)
    destination = Destination(**values)
    db.add(destination)
    db.flush()
    return destination


def make_link(db, camera, destination, **overrides):
    values = dict(
        camera_id=camera.id,
        destination_id=destination.id,
        enabled=True,
        remote_dir_template="{camera_slug}",
        archive_filename_template="{camera_slug}_{timestamp:%H%M%S}.jpg",
        latest_filename="current.jpg",
    )
    values.update(overrides)
    link = CameraDestination(**values)
    db.add(link)
    db.commit()
    db.refresh(camera)
    return link


def make_snapshot(db, camera, status="ok", local_path="cam/x.jpg"):
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2026, 1, 1, 12, 0),
        status=status,
        local_path=local_path,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def test_enqueue_archive_and_latest(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    wake = queue.enqueue_transfers(db, camera, snapshot, settings())
    db.commit()

    assert wake == {dest.id}
    transfers = db.query(Transfer).order_by(Transfer.kind).all()
    assert [(t.kind, t.status) for t in transfers] == [
        ("archive", "pending"),
        ("latest", "pending"),
    ]
    assert transfers[0].remote_path == "/srv/cams/cam/cam_120000.jpg"
    assert transfers[1].remote_path == "/srv/cams/cam/current.jpg"


def test_message_destination_on_interval_queues_at_run_time(db):
    """Captures queue nothing; each run queues the newest image once per camera."""
    camera = make_camera(db)
    dest = make_destination(db, protocol="telegram", upload_mode="schedule")
    make_link(db, camera, dest)
    first = make_snapshot(db, camera)
    queue.enqueue_transfers(db, camera, first, settings())
    second = make_snapshot(db, camera)
    queue.enqueue_transfers(db, camera, second, settings())
    db.commit()
    assert db.query(Transfer).count() == 0

    assert queue.start_message_run(db, dest, utcnow()) == {camera.id}
    db.commit()
    rows = db.query(Transfer).all()
    assert [(t.snapshot_id, t.kind, t.status) for t in rows] == [(second.id, "message", "pending")]
    # The image is still pending: a second run does not queue it again.
    assert queue.start_message_run(db, dest, utcnow()) == set()


def test_enqueue_keeps_in_progress_latest(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    queue.enqueue_transfers(db, camera, make_snapshot(db, camera), settings())
    db.flush()
    db.query(Transfer).update({Transfer.status: "in_progress"})
    db.commit()
    queue.enqueue_transfers(db, camera, make_snapshot(db, camera), settings())
    db.commit()

    statuses = sorted(t.status for t in db.query(Transfer).all())
    assert statuses == ["in_progress", "in_progress", "pending", "pending"]


def test_enqueue_without_destination_queues_nothing(db):
    camera = make_camera(db)
    snapshot = make_snapshot(db, camera)

    assert queue.enqueue_transfers(db, camera, snapshot, settings()) == set()
    assert db.query(Transfer).count() == 0


def test_enqueue_fallback_once_and_every_slot(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera, status="failed", local_path=None)

    queue.enqueue_transfers(
        db,
        camera,
        snapshot,
        settings(),
        fallback=True,
        fallback_mode="once",
        transitioned=True,
    )
    db.commit()
    kinds = [t.kind for t in db.query(Transfer).all()]
    assert kinds == ["fallback_latest"]

    db.query(Transfer).delete()
    queue.enqueue_transfers(
        db,
        camera,
        snapshot,
        settings(),
        fallback=True,
        fallback_mode="once",
        transitioned=False,
    )
    assert db.query(Transfer).count() == 0

    queue.enqueue_transfers(
        db,
        camera,
        snapshot,
        settings(),
        fallback=True,
        fallback_mode="every_slot",
        transitioned=False,
    )
    db.commit()
    kinds = sorted(t.kind for t in db.query(Transfer).all())
    assert kinds == ["fallback_archive", "fallback_latest"]


def test_enqueue_skips_disabled_destination(db):
    camera = make_camera(db)
    dest = make_destination(db, enabled=False)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    assert queue.enqueue_transfers(db, camera, snapshot, settings()) == set()
    assert db.query(Transfer).count() == 0


def test_mark_superseded_keeps_newest_latest(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    older = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/srv/cams/cam/current.jpg",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0),
    )
    newer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/srv/cams/cam/current.jpg",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 5),
    )
    db.add_all([older, newer])
    db.commit()

    assert queue.mark_superseded(db, dest.id) == 1
    assert older.status == "superseded"
    assert newer.status == "pending"


def test_claim_batch_does_not_claim_superseded_latest(db):
    camera = make_camera(db)
    dest = make_destination(db, max_batch_size=1, max_age_hours=0)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    older = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/srv/cams/cam/current.jpg",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0),
    )
    newer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/srv/cams/cam/current.jpg",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 5),
    )
    db.add_all([older, newer])
    db.commit()

    ids = queue.claim_batch(db, dest, datetime(2030, 1, 1))
    db.commit()
    assert ids == [newer.id]
    assert older.status == "superseded"
    assert newer.status == "in_progress"


def test_claim_batch_expires_before_dispatch(db):
    camera = make_camera(db)
    dest = make_destination(db, max_age_hours=1)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="archive",
        remote_path="/old.jpg",
        status="pending",
        attempts=0,
        age_anchor=datetime(2020, 1, 1),
        created_at=datetime(2020, 1, 1),
        next_attempt_at=datetime(2020, 1, 1),
    )
    db.add(transfer)
    db.commit()

    ids = queue.claim_batch(db, dest, datetime(2030, 1, 1))
    db.commit()
    db.refresh(transfer)
    assert ids == []
    assert transfer.status == "expired"


def test_retry_does_not_requeue_older_latest_over_newer_ok(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    failed = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/current.jpg",
        status="failed",
        created_at=datetime(2026, 1, 1, 12, 0),
    )
    newer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="latest",
        remote_path="/current.jpg",
        status="ok",
        created_at=datetime(2026, 1, 1, 12, 5),
    )
    db.add_all([failed, newer])
    db.commit()

    assert queue.retry_failed_for_destination(db, dest.id) == 0
    db.commit()
    db.refresh(failed)
    assert failed.status == "superseded"


def test_recover_stale_claims(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="archive",
        remote_path="/x",
        status="in_progress",
        attempts=1,
        claimed_at=datetime(2020, 1, 1),
    )
    db.add(transfer)
    db.commit()

    assert queue.recover_stale_claims(db, dest.id, datetime(2026, 1, 1), 1800) == 1
    db.commit()
    db.refresh(transfer)
    assert transfer.status == "pending"
    assert transfer.claimed_at is None


def test_claim_batch_archives_before_latest(db):
    camera = make_camera(db)
    dest = make_destination(db, max_age_hours=0)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    queue.enqueue_transfers(db, camera, snapshot, settings())
    db.commit()

    ids = queue.claim_batch(db, dest, datetime(2030, 1, 1, 12, 0))
    rows = [db.get(Transfer, transfer_id) for transfer_id in ids]
    assert [row.kind for row in rows] == ["archive", "latest"]
    assert all(row.status == "in_progress" for row in rows)
    assert all(row.attempts == 1 for row in rows)


def test_backoff_and_final_states(db):
    camera = make_camera(db)
    dest = make_destination(db, max_attempts=2, max_age_hours=1)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="archive",
        remote_path="/x",
        status="pending",
        attempts=1,
    )
    db.add(transfer)
    db.commit()

    now = datetime(2026, 1, 1, 12, 0)
    queue.reschedule_transfer(db, transfer, dest, now)
    assert transfer.status == "pending"
    assert transfer.next_attempt_at == now + timedelta(seconds=30)

    transfer.attempts = 2
    queue.reschedule_transfer(db, transfer, dest, now)
    assert transfer.status == "failed"

    transfer.status = "pending"
    transfer.attempts = 1
    transfer.created_at = now - timedelta(hours=2)
    transfer.age_anchor = now - timedelta(hours=2)
    queue.reschedule_transfer(db, transfer, dest, now)
    assert transfer.status == "expired"


def test_retry_failed_resets_age_and_attempts(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="archive",
        remote_path="/x",
        status="failed",
        attempts=5,
        created_at=datetime(2020, 1, 1),
        error="boom",
    )
    db.add(transfer)
    db.commit()

    assert queue.retry_failed_for_destination(db, dest.id) == 1
    db.commit()
    db.refresh(transfer)
    assert transfer.status == "pending"
    assert transfer.attempts == 0
    assert transfer.error is None
    assert transfer.age_anchor > datetime(2025, 1, 1)
    assert transfer.created_at == datetime(2020, 1, 1)


def test_reset_in_progress(db):
    camera = make_camera(db)
    dest = make_destination(db)
    make_link(db, camera, dest)
    snapshot = make_snapshot(db, camera)
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=dest.id,
        kind="archive",
        remote_path="/x",
        status="in_progress",
        attempts=1,
    )
    db.add(transfer)
    db.commit()
    queue.reset_in_progress(db)
    db.refresh(transfer)
    assert transfer.status == "pending"
    assert transfer.next_attempt_at is not None


def test_encrypted_secret_roundtrip(db):
    dest = make_destination(db, password_enc=encrypt_with_keys("test-secret-key", "pw"))
    assert dest.password_enc != "pw"
    from app.crypto import decrypt_with_keys

    assert decrypt_with_keys("test-secret-key", dest.password_enc) == "pw"
