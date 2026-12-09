# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import io
from datetime import datetime

from PIL import Image

from app import storage
from app.config import get_settings
from app.imaging import make_placeholder, prepare_image
from app.transfers.worker import WorkItem, _payload_for


def _png(color: tuple[int, int, int]) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(out, format="PNG")
    return out.getvalue()


def _item(fallback_image: str | None) -> WorkItem:
    return WorkItem(
        transfer_id=1,
        snapshot_id=1,
        destination_id=1,
        kind="fallback_latest",
        remote_path="/x/current.jpg",
        local_path=None,
        camera_id=1,
        variant_id=None,
        camera_name="Garden",
        slot_at=datetime(2026, 1, 1, 12, 0),
        fallback_image=fallback_image,
        created_at=datetime(2026, 1, 1, 12, 0),
        attempts=0,
    )


def test_placeholder_order_camera_then_global_then_generated():
    settings = get_settings()
    settings.fallback_dir.mkdir(parents=True, exist_ok=True)
    global_image = prepare_image(_png((200, 0, 0))).data
    camera_image = prepare_image(_png((0, 0, 200))).data
    storage.delete_default_fallback(settings)
    try:
        generated = _payload_for(_item(None), settings, {})
        assert generated == make_placeholder("Garden", _payload_slot(settings), None)

        storage.save_default_fallback(settings, global_image)
        assert _payload_for(_item(None), settings, {}) == global_image

        name = storage.save_fallback_image(settings, 4242, camera_image)
        assert _payload_for(_item(name), settings, {}) == camera_image

        # A camera image that disappeared falls back to the global one.
        storage.delete_fallback_image(settings, 4242)
        assert _payload_for(_item(name), settings, {}) == global_image
    finally:
        storage.delete_default_fallback(settings)
        storage.delete_fallback_image(settings, 4242)


def _payload_slot(settings):
    from app.timeslots import localize

    return localize(datetime(2026, 1, 1, 12, 0), settings.zone)


def test_cleanup_keeps_the_global_placeholder(db):
    import os

    settings = get_settings()
    storage.save_default_fallback(settings, b"jpeg")
    path = storage.default_fallback_path(settings)
    old = datetime(2020, 1, 1).timestamp()
    os.utime(path, (old, old))
    try:
        storage.cleanup(settings, db)
        assert path.exists()
    finally:
        storage.delete_default_fallback(settings)
