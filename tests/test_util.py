# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import pytest

from app.util import (
    human_bytes,
    redact_text,
    redact_url,
    render_template,
    safe_join,
    safe_relative_path,
    slugify,
    utcnow,
)


def test_render_template_known_and_formatted():
    value = render_template(
        "{camera}/{timestamp:%Y%m%d}", {"camera": "Front", "timestamp": utcnow()}
    )
    assert value.startswith("Front/")
    assert len(value) == len("Front/") + 8


def test_render_template_unknown_placeholder():
    with pytest.raises(ValueError, match="unknown placeholder"):
        render_template("{camera}/{nope}", {"camera": "x"})


def test_render_template_empty_result():
    with pytest.raises(ValueError, match="empty"):
        render_template("   ", {})


def test_safe_relative_path_rejects_escape():
    assert safe_relative_path("camera/2026/01.jpg") == "camera/2026/01.jpg"
    for bad in ("/etc/passwd", "../evil.jpg", "a/../../evil.jpg"):
        with pytest.raises(ValueError):
            safe_relative_path(bad)


def test_safe_join(tmp_path):
    base = tmp_path / "snapshots"
    base.mkdir()
    assert safe_join(base, "a/b.jpg") == (base / "a/b.jpg").resolve()
    with pytest.raises(ValueError):
        safe_join(base, "../outside.jpg")


def test_slugify():
    assert slugify("Front Cam (North)") == "front-cam-north"
    assert slugify("Kamera Müller") == "kamera-muller"
    assert slugify("!!!") == "item"


def test_redaction():
    url = "https://user:secret@example.com/snap.jpg?token=abc"
    assert "secret" not in redact_url(url)
    assert "abc" not in redact_url(url)
    text = redact_text(f"error for {url}")
    assert "secret" not in text
    assert "token=abc" not in text


def test_human_bytes():
    assert human_bytes(0) == "0 B"
    assert human_bytes(1024) == "1.0 KiB"
    assert human_bytes(1024 * 1024) == "1.0 MiB"
