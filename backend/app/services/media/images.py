"""Image decoding and downscaling."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import CorruptMediaError

MODEL_SIDE = 1536
THUMBNAIL_SIDE = 512


def load_image(path: Path, max_pixels: int) -> Image.Image:
    try:
        with Image.open(path) as probe:
            width, height = probe.size
            if width * height > max_pixels:
                raise CorruptMediaError("This image has too many pixels to process safely.")
            probe.verify()
        with Image.open(path) as image:
            upright = ImageOps.exif_transpose(image)
            if upright.mode in ("RGBA", "LA", "P"):
                rgba = upright.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                return flat
            return upright.convert("RGB")
    except CorruptMediaError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise CorruptMediaError("The image could not be decoded. It may be corrupted.") from exc


def to_jpeg(image: Image.Image, max_side: int, quality: int = 85) -> bytes:
    """Re-encoding also strips EXIF metadata such as GPS location."""
    copy = image.copy()
    copy.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    copy.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()
