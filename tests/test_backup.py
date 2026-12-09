# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime

from app.backup import backup_payloads
from app.config import get_settings
from app.models import Camera, Snapshot


def test_backup_payloads_copies_referenced_files(db, tmp_path):
    settings = get_settings()
    camera = Camera(name="backup-cam", url="http://camera/snap.jpg")
    db.add(camera)
    db.flush()
    relative = "backup-cam/snap.jpg"
    source = settings.snapshot_dir / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"payload")
    db.add(
        Snapshot(
            camera_id=camera.id,
            slot_at=datetime(2026, 1, 1),
            status="ok",
            local_path=relative,
        )
    )
    db.commit()

    count = backup_payloads(settings, tmp_path / "payloads")
    assert count == 1
    assert (tmp_path / "payloads" / relative).read_bytes() == b"payload"
    source.unlink(missing_ok=True)
