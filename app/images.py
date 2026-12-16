"""Image checks: real file type (by content, not name), size, minimum dimensions, metadata stripped."""
from __future__ import annotations

import io

from PIL import Image, UnidentifiedImageError

from app.errors import ApiError

ALLOWED = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp")}


def inspect_image(data: bytes, min_side: int = 0) -> tuple[bytes, str, str]:
    """Returns (clean_bytes, extension, mime). Raises ApiError when the image is not acceptable.

    Re-encoding removes EXIF metadata (for example GPS location) from customer photos.
    """
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()  # detects truncated or corrupt files
        img = Image.open(io.BytesIO(data))
        fmt = img.format
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ApiError(415, "Only JPG, PNG or WebP images are allowed.") from exc
    if fmt not in ALLOWED:
        raise ApiError(415, "Only JPG, PNG or WebP images are allowed.")
    width, height = img.size
    if min_side and (width < min_side or height < min_side):
        raise ApiError(422, f"Image must be at least {min_side} × {min_side} pixels.")

    ext, mime = ALLOWED[fmt]
    out = io.BytesIO()
    if fmt == "JPEG":
        img.convert("RGB").save(out, "JPEG", quality=90)
    elif fmt == "PNG":
        img.save(out, "PNG")
    else:
        img.save(out, "WEBP", quality=90)
    return out.getvalue(), ext, mime
