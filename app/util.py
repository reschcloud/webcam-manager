# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import re
import string
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


def utcnow() -> datetime:
    """Naive UTC timestamp. The SQLite columns and the scheduler use naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def slugify(value: str, fallback: str = "item") -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
    return slug or fallback


class _TemplateContext(dict[str, Any]):
    def __missing__(self, key: str) -> Any:
        raise KeyError(key)


_FORMATTER = string.Formatter()
_HUGE_WIDTH = re.compile(r"\d{4,}")
MAX_RENDERED_LENGTH = 1000


def _check_fields(template: str, what: str) -> None:
    """Accept only simple placeholders: no attribute access, no index access, no large widths."""
    try:
        fields = list(_FORMATTER.parse(template))
    except ValueError as exc:
        raise ValueError(f"invalid {what} {template!r}: {exc}") from exc
    for _literal, field, spec, _conversion in fields:
        if field is None:
            continue
        if not field.isidentifier():
            raise ValueError(
                f"invalid placeholder {{{field}}} in {what}: use names like {{camera_slug}}"
            )
        if spec and ("{" in spec or _HUGE_WIDTH.search(spec)):
            raise ValueError(f"unsupported format {spec!r} for {{{field}}} in {what}")


def render_template(template: str, context: dict[str, Any], *, what: str = "template") -> str:
    if not template or not template.strip():
        raise ValueError(f"{what} must not be empty")
    _check_fields(template, what)
    try:
        rendered = template.format_map(_TemplateContext(context))
    except KeyError as exc:
        raise ValueError(f"unknown placeholder {{{exc.args[0]}}} in {what} {template!r}") from exc
    except (IndexError, ValueError) as exc:
        raise ValueError(f"invalid {what} {template!r}: {exc}") from exc
    if not rendered.strip():
        raise ValueError(f"{what} {template!r} rendered an empty value")
    if len(rendered) > MAX_RENDERED_LENGTH:
        raise ValueError(f"{what} {template!r} renders more than {MAX_RENDERED_LENGTH} characters")
    return rendered


def safe_relative_path(rendered: str) -> str:
    """Refuse absolute paths and `..`. Thus, a template cannot go outside the image folder."""
    path = Path(rendered.replace("\\", "/"))
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise ValueError(f"template result must stay inside the target directory: {rendered!r}")
    return path.as_posix()


def safe_join(base: Path, relative: str) -> Path:
    base = base.resolve()
    target = (base / relative).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"path escapes base directory: {relative!r}")
    return target


def redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid url>"
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def redact_text(text: str) -> str:
    """Remove credentials and query strings from error messages."""
    text = re.sub(r"(https?://)[^/\s:@]+:[^/\s@]+@", r"\1***@", text)
    text = re.sub(r"(https?://[^\s?]+)\?[^\s]*", r"\1?***", text)
    return text


def human_bytes(size: int | float | None) -> str:
    value = float(size or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def format_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d %H:%M:%S UTC")
