from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


def utcnow() -> datetime:
    """Naive UTC timestamp. SQLite columns and the scheduler all use naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def slugify(value: str, fallback: str = "item") -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
    return slug or fallback


class _TemplateContext(dict[str, Any]):
    def __missing__(self, key: str) -> Any:
        raise KeyError(key)


def render_template(template: str, context: dict[str, Any], *, what: str = "template") -> str:
    if not template or not template.strip():
        raise ValueError(f"{what} must not be empty")
    try:
        rendered = template.format_map(_TemplateContext(context))
    except KeyError as exc:
        raise ValueError(f"unknown placeholder {{{exc.args[0]}}} in {what} {template!r}") from exc
    except (IndexError, ValueError) as exc:
        raise ValueError(f"invalid {what} {template!r}: {exc}") from exc
    if not rendered.strip():
        raise ValueError(f"{what} {template!r} rendered an empty value")
    return rendered


def safe_relative_path(rendered: str) -> str:
    """Reject absolute paths and `..` so templates cannot escape the snapshot dir."""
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
