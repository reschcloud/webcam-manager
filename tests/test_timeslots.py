# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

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


def test_render_local_has_a_fixed_layout_per_set():
    slot = datetime(2026, 2, 3, 4, 5, 6)
    variant = SimpleNamespace(name="../Large")
    relative = render_local_relative(camera(name="../x"), slot, UTC, variant)
    assert relative == "x/large/2026/02/03/040506.jpg"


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


def test_set_filename_does_not_switch_on_a_file_that_the_link_does_not_send():
    slot = datetime(2026, 2, 3, 4, 5, 6)
    names = SimpleNamespace(
        name="Large", archive_filename_template="{variant_slug}.jpg", latest_filename="large.jpg"
    )
    only_latest = link(archive_filename_template=None)
    assert archive_path_for(destination(), only_latest, camera(), slot, UTC, names) is None
    path = latest_path_for(destination(), only_latest, camera(), slot, UTC, names)
    assert path == "/srv/cams/front-cam/server/large.jpg"
    only_archive = link(latest_filename=None)
    assert latest_path_for(destination(), only_archive, camera(), slot, UTC, names) is None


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


def test_next_cron_runs_in_local_time_across_dst():
    from datetime import UTC
    from zoneinfo import ZoneInfo

    import pytest

    from app.timeslots import next_cron_runs, parse_cron

    zone = ZoneInfo("Europe/Vienna")
    # 2026-03-29 is the spring-forward day: 08:00 local is 06:00 UTC from then on.
    after = datetime(2026, 3, 28, 7, 30, tzinfo=UTC)
    runs = next_cron_runs("0 8 * * *", zone, after, 2)
    assert runs == [
        datetime(2026, 3, 29, 6, 0, tzinfo=UTC),
        datetime(2026, 3, 30, 6, 0, tzinfo=UTC),
    ]
    # Inclusive: a run exactly at "after" is returned.
    assert next_cron_runs("0 8 * * *", zone, runs[0])[0] == runs[0]

    for bad in ("", "* * * *", "61 * * * *", "every hour"):
        with pytest.raises(ValueError):
            parse_cron(bad, zone)


def test_slots_in_the_hour_that_occurs_two_times():
    """2026-10-25 in Vienna: 02:00-03:00 occurs at 00:00 UTC and again at 01:00 UTC."""
    zone = ZoneInfo("Europe/Vienna")
    first, second = datetime(2026, 10, 25, 0, 20), datetime(2026, 10, 25, 1, 20)
    assert slot_for(first, 3600, 0, zone) == datetime(2026, 10, 25, 0, 0)
    assert slot_for(second, 3600, 0, zone) == datetime(2026, 10, 25, 1, 0)
    assert slot_for(second, 7200, 0, zone) == datetime(2026, 10, 25, 1, 0)
    # The offset 02:30 has not started again at 02:20.
    assert slot_for(second, 3600, 1800, zone) == datetime(2026, 10, 25, 0, 30)
    # A daily slot at 02:10 occurs once.
    assert slot_for(second, 86400, 7800, zone) == datetime(2026, 10, 25, 0, 10)
    # Spring: 02:00 does not exist. The slot starts at 03:00 local time.
    spring = datetime(2026, 3, 29, 1, 30)
    assert slot_for(spring, 7200, 0, zone) == datetime(2026, 3, 29, 1, 0)
