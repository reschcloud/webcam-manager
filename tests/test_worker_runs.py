# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Complete runs of a destination worker: queue length, retries, order and events."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import Camera, Destination, Event, Snapshot, Transfer
from app.transfers import protocols, queue, worker
from app.util import utcnow


class FakeClient(protocols.RemoteClient):
    def __init__(self, sent: list[str], broken: set[str], drops: set[str] | None = None) -> None:
        super().__init__()
        self.sent, self.broken, self.drops = sent, broken, drops or set()

    def ensure_dir(self, path):
        return

    def upload(self, data, remote_path, atomic=True):
        if any(part in remote_path for part in self.drops):
            raise ConnectionResetError("connection reset")
        if any(part in remote_path for part in self.broken):
            raise protocols.UploadError("550 permission denied")
        self.sent.append(remote_path)

    def delete(self, remote_path):
        return

    def close(self):
        return


@pytest.fixture()
def remote(monkeypatch):
    """A file server: ``sent`` files, ``broken`` paths, ``down`` = no connection."""

    class Remote:
        sent: list[str] = []
        broken: set[str] = set()
        drops: set[str] = set()
        down = False
        connections = 0

    state = Remote()
    state.sent, state.broken, state.drops = [], set(), set()

    def connect(_runtime, _timeout=30):
        state.connections += 1
        if state.down:
            raise protocols.UploadError("connection refused")
        return FakeClient(state.sent, state.broken, state.drops)

    monkeypatch.setattr(worker, "open_remote_client", connect)
    monkeypatch.setattr(worker, "_payload_for", lambda *_: b"jpeg")
    monkeypatch.setattr("app.notify.dispatch", lambda _ids: None)
    monkeypatch.setattr(worker, "_semaphore", None)
    monkeypatch.setattr(worker, "_destination_locks", {})
    return state


def make_destination(db, **values) -> Destination:
    defaults = dict(
        name="dest",
        protocol="sftp",
        host="h",
        username="u",
        base_dir="/x",
        upload_mode="interval",
        upload_interval_seconds=3600,
        max_batch_size=10,
        failure_threshold=1,
    )
    destination = Destination(**{**defaults, **values})
    db.add(destination)
    db.commit()
    return destination


def make_camera(db, name: str) -> Camera:
    camera = Camera(name=name, url="http://camera/snap.jpg")
    db.add(camera)
    db.commit()
    return camera


def add(db, camera, destination, number: int, kind="archive", **values) -> Transfer:
    created = utcnow() - timedelta(minutes=30) + timedelta(seconds=number)
    snapshot = Snapshot(
        camera_id=camera.id, slot_at=created, status="ok", local_path=f"{camera.name}/{number}.jpg"
    )
    db.add(snapshot)
    db.flush()
    transfer = Transfer(
        **{
            "snapshot_id": snapshot.id,
            "destination_id": destination.id,
            "kind": kind,
            "remote_path": f"/{camera.name}/{number}.jpg",
            "created_at": created,
            **values,
        }
    )
    db.add(transfer)
    db.flush()
    return transfer


async def run_until(destination_id: int, condition, timeout: float = 8.0):
    """Start the worker, wake it once (as at its run time) and wait for ``condition``."""
    instance = worker.TransferWorker(destination_id)
    instance.wake.set()
    task = asyncio.create_task(instance.run())
    try:
        async with asyncio.timeout(timeout):
            while not condition():
                await asyncio.sleep(0.05)
    finally:
        instance.stop()
        await task


def count(db, status: str) -> int:
    db.expire_all()
    return db.query(Transfer).filter_by(status=status).count()


async def test_run_sends_the_complete_queue(db, remote):
    camera, destination = make_camera(db, "cam"), make_destination(db)
    for number in range(75):  # more than five batches
        add(db, camera, destination, number)
    db.commit()
    await run_until(destination.id, lambda: count(db, "ok") == 75)
    assert remote.sent == [f"/cam/{number}.jpg" for number in range(75)]


async def test_short_outage_is_retried_before_the_next_run(db, remote, monkeypatch):
    monkeypatch.setattr(queue, "backoff_seconds", lambda _attempts: 1)
    camera, destination = make_camera(db, "cam"), make_destination(db)
    for number in range(15):
        add(db, camera, destination, number)
    add(db, camera, destination, 15, kind="latest", remote_path="/cam/current.jpg")
    # A capture after the start of the run waits for the next run.
    later = utcnow() + timedelta(minutes=5)
    add(db, camera, destination, 99, created_at=later)
    db.commit()
    remote.down = True

    def connected() -> bool:
        if remote.connections == 1 and remote.down:
            # A new capture replaces the latest file while the destination is not available.
            queue_rows = db.query(Transfer).filter_by(kind="latest", status="pending").all()
            for row in queue_rows:
                row.status = "superseded"
            add(
                db,
                camera,
                destination,
                100,
                kind="latest",
                remote_path="/cam/current.jpg",
                created_at=later,
            )
            db.commit()
            remote.down = False
        return count(db, "ok") == 16

    await run_until(destination.id, connected)
    assert "/cam/current.jpg" in remote.sent
    assert "/cam/99.jpg" not in remote.sent
    assert remote.connections <= 4


def test_retries_of_a_run_continue_after_a_restart(db):
    camera, destination = make_camera(db, "cam"), make_destination(db)
    transfer = add(db, camera, destination, 1, status="in_progress")
    add(db, camera, destination, 2)
    db.commit()
    queue.reset_in_progress(db)
    instance = worker.TransferWorker(destination.id)
    instance._resume_run()
    assert instance._created_until == transfer.created_at


async def test_broken_archive_blocks_only_its_own_camera(db, remote):
    bad, good = make_camera(db, "bad"), make_camera(db, "good")
    destination = make_destination(db)
    for number in range(20):
        add(db, bad if number % 2 == 0 else good, destination, number)
    db.commit()
    remote.broken.add("/bad/")
    await run_until(destination.id, lambda: count(db, "ok") == 10)
    assert [path for path in remote.sent if "/bad/" in path] == []
    attempts = [t.attempts for t in db.query(Transfer).filter(Transfer.status == "pending")]
    assert sorted(attempts) == [0] * 9 + [1]


async def test_lost_connection_opens_a_new_one_for_the_other_files(db, remote):
    bad, good = make_camera(db, "bad"), make_camera(db, "good")
    destination = make_destination(db)
    add(db, bad, destination, 0)
    for number in range(1, 5):
        add(db, good, destination, number)
    db.commit()
    remote.drops.add("/bad/")
    await run_until(destination.id, lambda: count(db, "ok") == 4)
    assert remote.connections == 2
    assert {t.attempts for t in db.query(Transfer).filter_by(status="ok")} == {1}


def test_expired_images_make_one_event_for_each_outage(db):
    camera, destination = make_camera(db, "cam"), make_destination(db, is_offline=True)
    settings = get_settings()
    old = utcnow() - timedelta(hours=30)
    event_ids: list[int] = []
    for number in range(5):
        add(db, camera, destination, number, age_anchor=old)
        db.commit()
        worker._claim(destination.id, settings, event_ids)
    assert len(event_ids) == 1

    transfer = add(db, camera, destination, 9, status="in_progress")
    db.commit()
    result = worker.ItemResult(transfer.id, transfer.snapshot_id, success=True)
    recovery, _ = worker._record_results([result], destination.id, None)
    db.expire_all()
    event = db.get(Event, recovery[0])
    assert event is not None and event.kind == "destination_recovery"
    assert "4 more" in event.message


def test_permanent_errors_set_the_destination_offline(db):
    camera, destination = make_camera(db, "cam"), make_destination(db, protocol="telegram")
    transfer = add(db, camera, destination, 1, kind="message", status="in_progress")
    db.commit()
    result = worker.ItemResult(
        transfer.id, transfer.snapshot_id, success=False, error="HTTP 403", permanent=True
    )
    event_ids, _ = worker._record_results([result], destination.id, None)
    db.expire_all()
    assert [db.get(Event, i).kind for i in event_ids] == ["destination_offline"]
    assert db.get(Destination, destination.id).last_error == "HTTP 403"


def test_missing_local_image_is_not_a_problem_of_the_destination(db):
    camera, destination = make_camera(db, "cam"), make_destination(db)
    transfer = add(db, camera, destination, 1, status="in_progress")
    db.commit()
    result = worker.ItemResult(
        transfer.id, transfer.snapshot_id, success=False, error="gone", permanent=True, local=True
    )
    event_ids, _ = worker._record_results([result], destination.id, None)
    db.expire_all()
    assert [db.get(Event, i).kind for i in event_ids] == ["uploads_expired"]
    assert db.get(Destination, destination.id).is_offline is False


def test_replaced_images_are_deleted_and_failed_ones_kept(db):
    settings = get_settings()
    camera, destination = make_camera(db, "replaced"), make_destination(db)
    replaced = add(db, camera, destination, 1, kind="latest", status="superseded")
    retryable = add(db, camera, destination, 2, kind="latest", status="superseded")
    db.add(
        Transfer(
            snapshot_id=retryable.snapshot_id,
            destination_id=destination.id,
            kind="archive",
            remote_path="/a",
            status="failed",
        )
    )
    db.commit()
    folder = settings.snapshot_dir / "replaced"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("1.jpg", "2.jpg"):
        (folder / name).write_bytes(b"jpeg")
    worker._delete_superseded_payloads(settings, destination.id)
    db.expire_all()
    assert not (folder / "1.jpg").exists()
    assert db.get(Snapshot, replaced.snapshot_id).local_path is None
    assert (folder / "2.jpg").exists()
