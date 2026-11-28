from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.timeslots import (
    archive_path_for,
    is_active,
    latest_path_for,
    localize,
    render_local_relative,
    slot_for,
)

UTC = ZoneInfo("UTC")


def camera(**overrides):
    defaults = dict(
        name="Front Cam",
        local_filename_template="{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg",
        active_from=None,
        active_until=None,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def destination(**overrides):
    defaults = dict(name="Server", base_dir="/srv/cams")
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def link(**overrides):
    defaults = dict(
        remote_dir_template="{camera_slug}/{destination_slug}",
        archive_filename_template="{camera_slug}_{timestamp:%Y%m%d-%H%M%S}.jpg",
        latest_filename="current.jpg",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_slot_alignment():
    now = datetime(2026, 1, 1, 12, 7, 30)
    assert slot_for(now, 300) == datetime(2026, 1, 1, 12, 5, 0)
    assert slot_for(now, 300, 60) == datetime(2026, 1, 1, 12, 6, 0)


def test_slot_minimum_interval():
    now = datetime(2026, 1, 1, 12, 0, 3)
    assert slot_for(now, 1) == datetime(2026, 1, 1, 12, 0, 0)


def test_render_local_relative():
    slot = datetime(2026, 2, 3, 4, 5, 6)
    assert render_local_relative(camera(), slot, UTC) == "front-cam/2026/02/03/040506.jpg"


def test_render_local_rejects_escape():
    cam = camera(local_filename_template="../{camera_slug}.jpg")
    with pytest.raises(ValueError):
        render_local_relative(cam, datetime(2026, 1, 1), UTC)


def test_remote_paths():
    slot = datetime(2026, 2, 3, 4, 5, 6)
    dest = destination()
    lnk = link()
    assert (
        archive_path_for(dest, lnk, camera(), slot, UTC)
        == "/srv/cams/front-cam/server/front-cam_20260203-040506.jpg"
    )
    assert (
        latest_path_for(dest, lnk, camera(), slot, UTC) == "/srv/cams/front-cam/server/current.jpg"
    )


def test_remote_path_rejects_traversal_and_absolute():
    slot = datetime(2026, 1, 1)
    with pytest.raises(ValueError):
        archive_path_for(
            destination(),
            link(remote_dir_template="../outside"),
            camera(),
            slot,
            UTC,
        )
    with pytest.raises(ValueError):
        latest_path_for(
            destination(),
            link(latest_filename="../current.jpg"),
            camera(),
            slot,
            UTC,
        )


def test_active_hours_overnight():
    cam = camera(active_from="22:00", active_until="06:00")
    assert is_active(cam, datetime(2026, 1, 1, 23, 0), UTC)
    assert is_active(cam, datetime(2026, 1, 1, 3, 0), UTC)
    assert not is_active(cam, datetime(2026, 1, 1, 12, 0), UTC)


def test_active_hours_same_day():
    cam = camera(active_from="08:00", active_until="18:00")
    assert is_active(cam, datetime(2026, 1, 1, 8, 0), UTC)
    assert not is_active(cam, datetime(2026, 1, 1, 18, 0), UTC)


def test_active_hours_unset_is_active():
    assert is_active(camera(), datetime(2026, 1, 1, 12, 0), UTC)


def test_localize():
    local = localize(datetime(2026, 1, 1, 12, 0), ZoneInfo("Europe/Berlin"))
    assert local.hour == 13
    assert local.tzinfo is not None
