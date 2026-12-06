from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image

MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_AVATAR_PIXELS = 16_000_000
ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}


def safe_avatar(data):
    """Return a re-encoded PNG made from the uploaded bytes, or raise ValueError."""
    if len(data) > MAX_AVATAR_BYTES:
        raise ValueError("Image must be 2 MB or smaller.")
    try:
        with Image.open(BytesIO(data)) as img:
            if img.format not in ALLOWED_FORMATS or img.width * img.height > MAX_AVATAR_PIXELS:
                raise ValueError
            clean = img.convert("RGBA")
        clean.thumbnail((512, 512))
        out = BytesIO()
        clean.save(out, format="PNG")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Please upload a valid PNG, JPEG or WEBP image.") from None
    return ContentFile(out.getvalue())


MAX_ROOM_PHOTO_BYTES = 5 * 1024 * 1024
MAX_ROOM_PHOTO_PIXELS = 25_000_000


def safe_room_photo(upload):
    """Check an uploaded gallery photo and return it re-encoded as JPEG, or raise ValueError.

    Re-encoding means whatever the file claimed to be, only pixel data is stored.
    """
    if upload.size > MAX_ROOM_PHOTO_BYTES:
        raise ValueError("Each photo must be 5 MB or smaller.")
    try:
        with Image.open(upload) as img:
            if img.format not in ALLOWED_FORMATS or img.width * img.height > MAX_ROOM_PHOTO_PIXELS:
                raise ValueError
            clean = img.convert("RGB")
        clean.thumbnail((1600, 1600))
        out = BytesIO()
        clean.save(out, format="JPEG", quality=88)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Please upload valid PNG, JPEG or WEBP photos.") from None
    return ContentFile(out.getvalue())
