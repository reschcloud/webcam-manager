# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from app import appsettings, storage
from app.config import get_settings
from app.models import Camera, Destination, Snapshot, Transfer
from app.storage import write_local_snapshot
from app.util import utcnow


def test_same_slot_and_template_never_overwrites(tmp_path: Path):
    settings = get_settings()
    camera = SimpleNamespace(
        name="collision-cam",
    )
    from datetime import datetime

    slot = datetime(2026, 1, 1, 12, 0, 0)
    first_rel, first_path = write_local_snapshot(settings, camera, slot, b"first")
    second_rel, second_path = write_local_snapshot(settings, camera, slot, b"second")

    assert first_rel != second_rel
    assert first_path != second_path
    assert first_path.read_bytes() == b"first"
    assert second_path.read_bytes() == b"second"
    first_path.unlink(missing_ok=True)
    second_path.unlink(missing_ok=True)


def _camera(db, name: str) -> Camera:
    camera = Camera(name=name, url="http://camera/snap.jpg", enabled=True)
    db.add(camera)
    db.flush()
    return camera


def _destination(db, name: str) -> Destination:
    destination = Destination(
        name=name, protocol="sftp", host="host", username="user", base_dir="/x"
    )
    db.add(destination)
    db.flush()
    return destination


def test_quota_keeps_files_needed_for_manual_retry(db):
    settings = get_settings()
    camera = _camera(db, "quota-cam")
    destination = _destination(db, "quota-dest")
    relative = "quota-cam/retry.jpg"
    path = settings.snapshot_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * (2 * 1024 * 1024))
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=utcnow(),
        status="ok",
        local_path=relative,
        size_bytes=path.stat().st_size,
    )
    db.add(snapshot)
    db.flush()
    db.add(
        Transfer(
            snapshot_id=snapshot.id,
            destination_id=destination.id,
            kind="archive",
            remote_path="/x/retry.jpg",
            status="failed",
            attempts=5,
        )
    )
    appsettings.set_setting(db, "cache_quota_mb", "1")
    db.commit()

    storage.cleanup(settings, db)
    assert path.exists()
    db.refresh(snapshot)
    assert snapshot.local_path == relative
    path.unlink(missing_ok=True)


def test_retention_deletes_old_snapshots(db):
    settings = get_settings()
    camera = _camera(db, "old-cam")
    relative = "old-cam/old.jpg"
    path = settings.snapshot_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"old")
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=datetime(2020, 1, 1),
        captured_at=datetime(2020, 1, 1),
        status="ok",
        local_path=relative,
        size_bytes=3,
    )
    db.add(snapshot)
    appsettings.set_setting(db, "snapshot_retention_days", "30")
    db.commit()

    storage.cleanup(settings, db)
    assert not path.exists()
    assert db.get(Snapshot, snapshot.id) is None


def test_backlog_of_disabled_destination_expires_and_is_cleaned(db):
    settings = get_settings()
    camera = _camera(db, "backlog-cam")
    destination = _destination(db, "backlog-dest")
    destination.enabled = False
    destination.max_age_hours = 24
    old = datetime(2020, 1, 1)
    relative = "backlog-cam/old.jpg"
    path = settings.snapshot_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"old")
    snapshot = Snapshot(
        camera_id=camera.id,
        slot_at=old,
        captured_at=old,
        status="ok",
        local_path=relative,
        size_bytes=3,
    )
    db.add(snapshot)
    db.flush()
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=destination.id,
        kind="archive",
        remote_path="/x/old.jpg",
        status="pending",
        created_at=old,
        age_anchor=old,
    )
    db.add(transfer)
    appsettings.set_setting(db, "snapshot_retention_days", "30")
    db.commit()

    transfer_id, snapshot_id = transfer.id, snapshot.id

    storage.cleanup(settings, db)
    db.expire_all()

    # Expired first, then removed by retention together with its payload.
    assert db.get(Transfer, transfer_id) is None
    assert db.get(Snapshot, snapshot_id) is None
    assert not path.exists()


def test_disabled_destination_keeps_recent_backlog(db):
    from app.transfers.queue import expire_disabled

    camera = _camera(db, "recent-cam")
    destination = _destination(db, "recent-dest")
    destination.enabled = False
    destination.max_age_hours = 24
    snapshot = Snapshot(camera_id=camera.id, slot_at=utcnow(), status="ok")
    db.add(snapshot)
    db.flush()
    transfer = Transfer(
        snapshot_id=snapshot.id,
        destination_id=destination.id,
        kind="archive",
        remote_path="/x/new.jpg",
        status="pending",
        age_anchor=utcnow(),
    )
    db.add(transfer)
    db.commit()

    assert expire_disabled(db, utcnow()) == 0
    db.commit()
    db.refresh(transfer)
    assert transfer.status == "pending"


def test_cleanup_removes_stale_preview_leftovers(db):
    import os

    settings = get_settings()
    camera = _camera(db, "preview-cam")
    db.commit()
    settings.preview_dir.mkdir(parents=True, exist_ok=True)
    settings.fallback_dir.mkdir(parents=True, exist_ok=True)
    kept = settings.preview_dir / f"{camera.id}.jpg"
    orphan = settings.preview_dir / "999999.jpg"
    part = settings.preview_dir / f".{camera.id}.jpg.abc.part"
    fallback_part = settings.fallback_dir / ".1.jpg.abc.part"
    fresh_orphan = settings.preview_dir / "999998.jpg"
    old = datetime(2020, 1, 1).timestamp()
    for path in (kept, orphan, part, fallback_part, fresh_orphan):
        path.write_bytes(b"x")
    for path in (kept, orphan, part, fallback_part):
        os.utime(path, (old, old))

    storage.cleanup(settings, db)

    assert kept.exists()
    assert fresh_orphan.exists()
    assert not orphan.exists()
    assert not part.exists()
    assert not fallback_part.exists()
    kept.unlink()
    fresh_orphan.unlink()


def test_compact_wal_runs_on_live_database(db):
    from app.db import compact_wal

    db.commit()
    compact_wal()
