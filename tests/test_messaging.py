# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from app import appsettings
from app.camera import FetchResult
from app.config import get_settings
from app.crypto import encrypt
from app.imaging import make_placeholder
from app.models import Camera, CameraDestination, CameraVariant, Destination, Transfer
from app.scheduler import run_capture
from app.transfers import messaging
from app.transfers.protocols import PermanentUploadError, UploadError, runtime_from_destination
from app.transfers.records import start_run
from app.transfers.worker import TransferWorker

TOKEN = "123456:secret-token"


def _image(label: str) -> bytes:
    return make_placeholder(label, datetime(2026, 1, 1, 12, 0))


def _setup(db, protocol: str = "telegram", recipients: str = "") -> tuple[Camera, Destination]:
    settings = get_settings()
    appsettings.set_setting(db, "telegram_bot_token_enc", encrypt(settings, TOKEN))
    appsettings.set_setting(db, "telegram_chat_ids", "111")
    appsettings.set_setting(db, "smtp_host", "smtp.example.com")
    appsettings.set_setting(db, "smtp_to", "ops@example.com")
    camera = Camera(
        name="Garden",
        url="http://camera/snap.jpg",
        enabled=True,
        interval_seconds=60,
        timeout_seconds=5,
        failure_threshold=1,
        recovery_threshold=1,
        stale_threshold=0,
        fallback_mode="every_slot",
    )
    destination = Destination(
        name=f"{protocol}-dest",
        protocol=protocol,
        host="",
        port=0,
        base_dir="/",
        recipients=recipients,
        upload_mode="interval",
        upload_interval_seconds=3600,
    )
    db.add_all([camera, destination])
    db.flush()
    db.add(CameraDestination(camera_id=camera.id, destination_id=destination.id, enabled=True))
    db.commit()
    db.refresh(camera)
    return camera, destination


class FakeTelegram:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: list[dict] = []

    def install(self, monkeypatch) -> None:
        fake = self

        def post(self, url, data=None, files=None):
            fake.calls.append({"url": url, "data": data, "files": files})
            return httpx.Response(fake.status, json={"ok": fake.status == 200})

        monkeypatch.setattr(httpx.Client, "post", post)


def _patch_fetch(monkeypatch, images: list[bytes]) -> None:
    queue = list(images)

    async def fake(runtime, settings):
        return FetchResult(ok=True, data=queue.pop(0), status_code=200, duration_ms=1)

    monkeypatch.setattr("app.capture.fetch_snapshot", fake)


async def test_only_newest_image_is_sent_per_run(db, monkeypatch):
    camera, destination = _setup(db)
    _patch_fetch(monkeypatch, [_image("first"), _image("second")])
    telegram = FakeTelegram()
    telegram.install(monkeypatch)

    await run_capture(camera.id, trigger="manual")
    await run_capture(camera.id, trigger="manual")
    # On an interval, captures queue nothing: the run picks the newest image.
    assert db.query(Transfer).count() == 0

    start_run(destination.id)
    await TransferWorker(destination.id).process_batch(get_settings())

    assert len(telegram.calls) == 1
    call = telegram.calls[0]
    assert call["url"].endswith("/sendPhoto")
    assert call["data"]["chat_id"] == "111"
    assert call["data"]["caption"].startswith("Garden · ")
    assert call["files"]["photo"][1] == _image("second")

    db.expire_all()
    transfers = db.query(Transfer).all()
    assert [t.status for t in transfers] == ["ok"]
    # The key is the camera, not a file path: one pending message per camera.
    assert transfers[0].remote_path == f"camera-{camera.id}"

    # The next run without a new capture does not send the same image again.
    start_run(destination.id)
    db.expire_all()
    assert db.query(Transfer).count() == 1


async def test_next_mode_sends_first_image_after_the_run(db, monkeypatch):
    camera, destination = _setup(db)
    destination.message_image = "next"
    db.commit()
    _patch_fetch(monkeypatch, [_image("before"), _image("after"), _image("later")])
    telegram = FakeTelegram()
    telegram.install(monkeypatch)

    await run_capture(camera.id, trigger="manual")
    start_run(destination.id)
    db.expire_all()
    assert db.query(Transfer).count() == 0

    await run_capture(camera.id, trigger="manual")
    await TransferWorker(destination.id).process_batch(get_settings())
    await run_capture(camera.id, trigger="manual")

    assert len(telegram.calls) == 1
    assert telegram.calls[0]["files"]["photo"][1] == _image("after")
    db.expire_all()
    assert [t.status for t in db.query(Transfer).all()] == ["ok"]


async def test_immediate_mode_sends_each_capture(db, monkeypatch):
    camera, destination = _setup(db)
    destination.upload_mode = "immediate"
    db.commit()
    _patch_fetch(monkeypatch, [_image("one"), _image("two")])
    telegram = FakeTelegram()
    telegram.install(monkeypatch)

    await run_capture(camera.id, trigger="manual")
    await TransferWorker(destination.id).process_batch(get_settings())
    await run_capture(camera.id, trigger="manual")
    await TransferWorker(destination.id).process_batch(get_settings())

    assert [call["files"]["photo"][1] for call in telegram.calls] == [_image("one"), _image("two")]


async def test_fallback_and_secondary_sets_are_not_sent(db, monkeypatch):
    camera, destination = _setup(db)
    second = CameraVariant(
        camera=camera,
        name="Second",
        url="http://camera/second.jpg",
        interval_seconds=60,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )
    first = CameraVariant(
        camera=camera,
        name="First",
        url="http://camera/first.jpg",
        interval_seconds=60,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )
    db.add_all([first, second])
    db.commit()
    db.refresh(camera)
    first_set = camera.variants[0]
    other_set = camera.variants[1]
    _patch_fetch(monkeypatch, [_image("other")])

    await run_capture(camera.id, variant_id=other_set.id, trigger="manual")
    assert db.query(Transfer).count() == 0

    async def failing(runtime, settings):
        return FetchResult(ok=False, error="timeout", duration_ms=1)

    monkeypatch.setattr("app.capture.fetch_snapshot", failing)
    await run_capture(camera.id, variant_id=first_set.id, trigger="manual")
    # The camera is offline now (threshold 1), but no fallback image is queued.
    db.expire_all()
    assert db.get(Camera, camera.id).is_offline is True
    assert db.query(Transfer).count() == 0


def test_telegram_errors_never_contain_the_token(db, monkeypatch):
    _, destination = _setup(db)
    runtime = runtime_from_destination(destination, get_settings())

    def boom(self, url, data=None, files=None):
        raise httpx.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(httpx.Client, "post", boom)
    client = messaging.open_message_client(runtime, get_settings())
    with pytest.raises(UploadError) as error:
        client.send_image(b"jpeg", "caption", "a.jpg")
    assert TOKEN not in str(error.value)
    assert not isinstance(error.value, PermanentUploadError)


def test_unknown_chat_is_a_permanent_error(db, monkeypatch):
    _, destination = _setup(db, recipients="999")
    FakeTelegram(status=400).install(monkeypatch)
    client = messaging.open_message_client(
        runtime_from_destination(destination, get_settings()), get_settings()
    )
    with pytest.raises(PermanentUploadError):
        client.send_image(b"jpeg", "caption", "a.jpg")


def test_email_attaches_the_image(db, monkeypatch):
    _, destination = _setup(db, protocol="email", recipients="a@example.com, b@example.com")
    sent = []

    class FakeSMTP:
        def send_message(self, message):
            sent.append(message)

        def quit(self):
            pass

    monkeypatch.setattr("app.notify.open_smtp", lambda config, timeout=20: FakeSMTP())
    client = messaging.open_message_client(
        runtime_from_destination(destination, get_settings()), get_settings()
    )
    client.send_image(b"\xff\xd8jpeg", "Garden · 2026-01-01 12:00", "garden.jpg")
    client.close()

    assert len(sent) == 1
    message = sent[0]
    assert message["To"] == "a@example.com, b@example.com"
    assert "Garden" in message["Subject"]
    attachment = next(message.iter_attachments())
    assert attachment.get_filename() == "garden.jpg"
    assert attachment.get_content() == b"\xff\xd8jpeg"


def test_recipient_validation():
    assert messaging.invalid_recipients("email", ["a@example.com", "nope"]) == ["nope"]
    assert messaging.invalid_recipients("telegram", ["-100123", "@channel_name", "x y"]) == ["x y"]


async def test_link_sends_the_selected_parameter_set(db, monkeypatch):
    camera, destination = _setup(db)
    small = CameraVariant(
        camera=camera,
        name="Small",
        url="http://camera/small.jpg",
        interval_seconds=60,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )
    large = CameraVariant(
        camera=camera,
        name="Large",
        url="http://camera/large.jpg",
        interval_seconds=60,
        offset_seconds=0,
        random_offset_seconds=0,
        enabled=True,
    )
    db.add_all([small, large])
    db.commit()
    link = db.query(CameraDestination).one()
    link.message_variant_id = large.id
    db.commit()
    _patch_fetch(monkeypatch, [_image("small"), _image("large"), _image("small-2")])
    telegram = FakeTelegram()
    telegram.install(monkeypatch)

    await run_capture(camera.id, variant_id=small.id, trigger="manual")
    await run_capture(camera.id, variant_id=large.id, trigger="manual")
    await run_capture(camera.id, variant_id=small.id, trigger="manual")
    start_run(destination.id)
    await TransferWorker(destination.id).process_batch(get_settings())

    assert [call["files"]["photo"][1] for call in telegram.calls] == [_image("large")]


async def test_latest_mode_sends_nothing_without_a_new_image(db, monkeypatch):
    camera, destination = _setup(db)
    _patch_fetch(monkeypatch, [_image("one")])
    telegram = FakeTelegram()
    telegram.install(monkeypatch)

    await run_capture(camera.id, trigger="manual")
    start_run(destination.id)
    await TransferWorker(destination.id).process_batch(get_settings())
    start_run(destination.id)
    await TransferWorker(destination.id).process_batch(get_settings())

    assert len(telegram.calls) == 1
