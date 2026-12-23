# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import posixpath
from datetime import UTC, date, datetime, time, timedelta
from pathlib import PurePosixPath
from typing import Any
from zoneinfo import ZoneInfo

from .util import render_template, safe_relative_path, slugify


def parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    try:
        hour, minute = value.split(":", 1)
        return time(int(hour), int(minute))
    except (ValueError, TypeError):
        return None


def is_active(camera: Any, now_utc: datetime, zone: ZoneInfo) -> bool:
    start = parse_hhmm(camera.active_from)
    end = parse_hhmm(camera.active_until)
    if start is None or end is None or start == end:
        return True
    local = now_utc.replace(tzinfo=UTC).astimezone(zone).time()
    if start < end:
        return start <= local < end
    return local >= start or local < end


DAY_SECONDS = 86400


def aligned_to_local_day(interval_seconds: int) -> bool:
    """Intervals of one hour or more that divide a day follow the local clock.

    "Every 24 h at 12:00" must stay at 12:00 local time when daylight saving time starts or ends.
    Shorter intervals keep a fixed UTC rhythm.
    """
    interval = int(interval_seconds)
    return interval >= 3600 and DAY_SECONDS % interval == 0


def slot_for(
    now_utc: datetime,
    interval_seconds: int,
    offset_seconds: int = 0,
    zone: ZoneInfo | None = None,
) -> datetime:
    """Slot that follows the clock, in naive UTC."""
    interval = max(10, int(interval_seconds))
    offset = int(offset_seconds) % interval
    if zone is not None and aligned_to_local_day(interval):
        return _local_day_slot(now_utc, interval, offset, zone)
    epoch = int(now_utc.replace(tzinfo=UTC).timestamp())
    slot = ((epoch - offset) // interval) * interval + offset
    return datetime.fromtimestamp(slot, tz=UTC).replace(tzinfo=None)


def _local_day_slot(now_utc: datetime, interval: int, offset: int, zone: ZoneInfo) -> datetime:
    local = now_utc.replace(tzinfo=UTC).astimezone(zone)
    wall = local.replace(tzinfo=None)
    midnight = wall.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = int((wall - midnight).total_seconds())
    index = (elapsed - offset) // interval
    slot_wall = midnight + timedelta(seconds=index * interval + offset)
    # A slot in the hour that occurs two times in autumn: a daily slot occurs once, but a slot of a
    # shorter interval occurs two times (as with the cron trigger). In spring, a slot in the hour
    # that does not exist moves after it. Thus, also look at the slots next to this one.
    candidates: list[datetime] = []
    for step in (-1, 0, 1):
        neighbour = slot_wall + timedelta(seconds=step * interval)
        first, second = (
            neighbour.replace(tzinfo=zone, fold=fold).astimezone(UTC).replace(tzinfo=None)
            for fold in (0, 1)
        )
        candidates.append(first)
        if interval < DAY_SECONDS and second > first:
            candidates.append(second)
    return max(candidate for candidate in candidates if candidate <= now_utc)


def localize(slot_utc: datetime, zone: ZoneInfo) -> datetime:
    return slot_utc.replace(tzinfo=UTC).astimezone(zone)


def template_context(
    camera: Any,
    slot_utc: datetime,
    zone: ZoneInfo,
    destination: Any | None = None,
    variant: Any | None = None,
) -> dict[str, Any]:
    local = localize(slot_utc, zone)
    return {
        "camera": camera.name,
        "camera_slug": slugify(camera.name),
        "variant": variant.name if variant else "Default",
        "variant_slug": slugify(variant.name if variant else "Default"),
        "destination": destination.name if destination else "",
        "destination_slug": slugify(destination.name) if destination else "",
        "timestamp": local,
        "utc": slot_utc,
        "date": local.date() if isinstance(local, datetime) else date.today(),
        "time": local.time(),
        "ext": "jpg",
    }


LOCAL_TEMPLATE = "{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg"
LOCAL_VARIANT_TEMPLATE = "{camera_slug}/{variant_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg"


def render_local_relative(
    camera: Any, slot_utc: datetime, zone: ZoneInfo, variant: Any | None = None
) -> str:
    """The path of a capture in the local cache. The user cannot change it."""
    context = template_context(camera, slot_utc, zone, variant=variant)
    template = LOCAL_TEMPLATE if variant is None else LOCAL_VARIANT_TEMPLATE
    return safe_relative_path(render_template(template, context, what="local file name"))


def _render_remote_filename(template: str, context: dict[str, Any], what: str) -> str:
    rendered = render_template(template, context, what=what).replace("\\", "/")
    if PurePosixPath(rendered).name != rendered or rendered in {".", ".."}:
        raise ValueError(f"{what} must render a plain filename, got {rendered!r}")
    return rendered


def _render_remote_dir(base_dir: str, template: str, context: dict[str, Any]) -> str:
    if not base_dir.startswith("/"):
        raise ValueError("destination base directory must be absolute")
    rendered = render_template(template, context, what="remote directory template").replace(
        "\\", "/"
    )
    if rendered.startswith("/"):
        raise ValueError("remote directory template must be relative to the base directory")
    path = PurePosixPath(rendered)
    if any(part == ".." for part in path.parts):
        raise ValueError("remote directory template must not contain '..'")
    joined = posixpath.normpath(posixpath.join(base_dir, rendered))
    if joined != base_dir.rstrip("/") and not joined.startswith(base_dir.rstrip("/") + "/"):
        raise ValueError("remote directory escapes the base directory")
    return joined


def remote_dir_for(
    destination: Any,
    link: Any,
    camera: Any,
    slot_utc: datetime,
    zone: ZoneInfo,
    variant: Any | None = None,
) -> str:
    context = template_context(camera, slot_utc, zone, destination, variant)
    return _render_remote_dir(destination.base_dir, link.remote_dir_template, context)


def archive_path_for(
    destination: Any,
    link: Any,
    camera: Any,
    slot_utc: datetime,
    zone: ZoneInfo,
    variant: Any | None = None,
) -> str | None:
    template = link.archive_filename_template
    if not template:
        return None  # The link does not send this file. The name of the set does not change this.
    if variant is not None and variant.archive_filename_template:
        template = variant.archive_filename_template
    context = template_context(camera, slot_utc, zone, destination, variant)
    directory = _render_remote_dir(destination.base_dir, link.remote_dir_template, context)
    filename = _render_remote_filename(template, context, "archive filename template")
    return posixpath.join(directory, filename)


def latest_path_for(
    destination: Any,
    link: Any,
    camera: Any,
    slot_utc: datetime,
    zone: ZoneInfo,
    variant: Any | None = None,
) -> str | None:
    template = link.latest_filename
    if not template:
        return None
    if variant is not None and variant.latest_filename:
        template = variant.latest_filename
    context = template_context(camera, slot_utc, zone, destination, variant)
    directory = _render_remote_dir(destination.base_dir, link.remote_dir_template, context)
    filename = _render_remote_filename(template, context, "latest filename")
    return posixpath.join(directory, filename)


def parse_cron(expression: str, zone: ZoneInfo):
    """A crontab expression with 5 fields (minute hour day month weekday) in ``zone``.

    Raises ValueError if the expression is not correct.
    """
    from apscheduler.triggers.cron import CronTrigger

    expression = " ".join((expression or "").split())
    if not expression:
        raise ValueError("schedule is empty")
    return CronTrigger.from_crontab(expression, timezone=zone)


def next_cron_runs(
    expression: str, zone: ZoneInfo, after: datetime, count: int = 1
) -> list[datetime]:
    """Next run times (aware, UTC) at or after ``after`` (aware)."""
    trigger = parse_cron(expression, zone)
    runs: list[datetime] = []
    current = after
    for _ in range(count):
        fire = trigger.get_next_fire_time(None, current)
        if fire is None:
            break
        runs.append(fire.astimezone(UTC))
        current = fire + timedelta(seconds=1)
    return runs
