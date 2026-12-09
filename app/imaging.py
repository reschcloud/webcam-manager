# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

# Protect the server from decompression bombs from cameras that we do not trust. Pillow raises
# an error only above two times this value. Thus, prepare_image() does its own check.
MAX_PIXELS = 50_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
# Only the formats that a webcam usually sends. The server refuses all other formats. This keeps
# the decoder attack surface small.
ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "BMP")


@dataclass(frozen=True, slots=True)
class PreparedImage:
    data: bytes
    sha256: str
    width: int
    height: int
    converted: bool


def prepare_image(data: bytes, quality: int = 92) -> PreparedImage:
    """Examine an image and return JPEG bytes.

    A JPEG image goes through without change (no new encoding, EXIF stays). Other formats change to
    JPEG.
    """
    if not data:
        raise ValueError("empty image response")
    try:
        with Image.open(BytesIO(data), formats=ALLOWED_FORMATS) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise Image.DecompressionBombError(
                    f"{width}x{height} pixels is more than {MAX_PIXELS}"
                )
            image.load()
            image_format = (image.format or "").upper()
            if image_format == "JPEG":
                return PreparedImage(data, hashlib.sha256(data).hexdigest(), width, height, False)
            rgb = image.convert("RGB")
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=quality, optimize=True)
            converted = out.getvalue()
    except Image.DecompressionBombError as exc:
        raise ValueError(f"image exceeds the pixel limit: {exc}") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"response is not a decodable image: {exc}") from exc
    return PreparedImage(converted, hashlib.sha256(converted).hexdigest(), width, height, True)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:  # Pillow < 10.1
            return ImageFont.load_default()


def _centered(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    y: int,
    fill: str,
    width: int,
) -> None:
    box = draw.textbbox((0, 0), text, font=font)
    x = (width - (box[2] - box[0])) / 2
    draw.text((x, y), text, font=font, fill=fill)


def make_placeholder(
    camera_name: str,
    slot_local: datetime,
    custom_image: bytes | None = None,
    width: int = 1280,
    height: int = 720,
) -> bytes:
    """Return a JPEG placeholder image. It comes from a saved file, or the server makes it."""
    if custom_image:
        return prepare_image(custom_image).data

    image = Image.new("RGB", (width, height), (17, 22, 31))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, 8), fill=(190, 48, 48))
    draw.rectangle((24, 24, width - 24, height - 24), outline=(50, 62, 82), width=2)

    _centered(draw, camera_name, _font(56), int(height * 0.28), "#e8edf5", width)
    _centered(draw, "NO SIGNAL", _font(76), int(height * 0.42), "#e05555", width)
    _centered(
        draw,
        slot_local.strftime("%Y-%m-%d %H:%M:%S %Z"),
        _font(28),
        int(height * 0.6),
        "#8c9ab0",
        width,
    )
    _centered(draw, "webcam-manager fallback image", _font(20), height - 80, "#5b6a80", width)

    out = BytesIO()
    image.save(out, format="JPEG", quality=88, optimize=True)
    return out.getvalue()
