import os

import cloudinary
import cloudinary.uploader
import cloudinary.utils
from django.conf import settings
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class CloudinaryMediaStorage(Storage):
    """Lightweight Django 5.2+ media storage backed directly by the Cloudinary SDK."""

    def _configure(self):
        cloudinary.config(
            cloud_name=settings.CLOUDINARY_CLOUD_NAME,
            api_key=settings.CLOUDINARY_API_KEY,
            api_secret=settings.CLOUDINARY_API_SECRET,
            secure=True,
        )

    def _public_id(self, name):
        clean = str(name).lstrip("/")
        base, _ = os.path.splitext(clean)
        return f"bombom_hotel/{base}"

    def _save(self, name, content):
        self._configure()
        content.seek(0)
        data = content.read()
        public_id = self._public_id(name)
        res = cloudinary.uploader.upload(
            data,
            public_id=public_id,
            overwrite=True,
            resource_type="image",
        )
        fmt = res.get("format")
        saved_id = res.get("public_id", public_id)
        return f"{saved_id}.{fmt}" if fmt else saved_id

    def exists(self, name):
        # Filenames already include a random UUID; skip extra API round-trip.
        return False

    def url(self, name):
        if not name:
            return ""
        if str(name).startswith(("http://", "https://")):
            return str(name)
        self._configure()
        clean = str(name).lstrip("/")
        if not clean.startswith("bombom_hotel/"):
            # Legacy local media path before Cloudinary was enabled
            return f"{settings.MEDIA_URL}{clean}"
        url, _ = cloudinary.utils.cloudinary_url(clean, secure=True)
        return url

    def delete(self, name):
        if not name:
            return
        self._configure()
        clean = str(name).lstrip("/")
        public_id, _ = os.path.splitext(clean)
        try:
            cloudinary.uploader.destroy(public_id, resource_type="image")
        except Exception:
            pass
