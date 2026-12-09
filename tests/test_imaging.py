# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import datetime
from io import BytesIO

import pytest
from PIL import Image

from app.imaging import make_placeholder, prepare_image


def _image(fmt: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), (10, 20, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


def test_jpeg_is_passed_through_byte_for_byte():
    data = _image("JPEG")
    prepared = prepare_image(data)
    assert prepared.data == data
    assert prepared.converted is False
    assert prepared.width == 40
    assert prepared.height == 30
    assert len(prepared.sha256) == 64


def test_png_is_converted_to_jpeg():
    prepared = prepare_image(_image("PNG"))
    assert prepared.converted is True
    assert prepared.data.startswith(b"\xff\xd8")
    assert prepared.width == 40


def test_invalid_image_is_rejected():
    with pytest.raises(ValueError, match="not a decodable image"):
        prepare_image(b"<html>login</html>")


def test_empty_image_is_rejected():
    with pytest.raises(ValueError):
        prepare_image(b"")


def test_placeholder_generation():
    data = make_placeholder("Front Cam", datetime(2026, 1, 1, 12, 0))
    assert data.startswith(b"\xff\xd8")
    prepared = prepare_image(data)
    assert prepared.width == 1280


def test_placeholder_uses_custom_image():
    custom = _image("PNG")
    data = make_placeholder("Cam", datetime(2026, 1, 1), custom)
    assert data.startswith(b"\xff\xd8")
    prepared = prepare_image(data)
    assert prepared.width == 40
