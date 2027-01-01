"""Validate an uploaded photo and turn it into the JPEGs we store and classify."""

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_SIDE = 1024
# The card and review screens show the photo at full phone width, where a 320 px
# copy is visibly blurry. One size for every screen, so there is one file to
# create, store and delete per card.
THUMB_SIDE = 800
# MPO is how Pillow identifies many iPhone and Android JPEGs (a JPEG with extra
# embedded frames); rejecting it would reject ordinary phone photos.
ALLOWED_FORMATS = {"JPEG", "MPO", "PNG", "WEBP"}
# Checked from the header before decoding: a tiny, highly compressed file can
# decode to gigabytes (a "decompression bomb"). 50 MP is above any phone camera's
# default output. Pillow's own limit is roughly 179 MP, too lax for a 4 GB box.
MAX_PIXELS = 50_000_000


class ImageError(Exception):
    """The upload isn't an image we accept. The API maps this to a 400."""


def prepare_upload(data: bytes) -> bytes:
    """Return an upright RGB JPEG with at most MAX_SIDE px on the long side.

    Re-encoding drops all EXIF metadata, including GPS location, so the stored
    photo can't reveal where the user lives. It also caps what we store and send
    to the model at about 1 MP.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            # The format comes from the file's bytes, not the client's Content-Type.
            if image.format not in ALLOWED_FORMATS:
                raise ImageError("Unsupported image type; upload a JPEG, PNG or WebP")
            if image.width * image.height > MAX_PIXELS:
                raise ImageError("Image has too many pixels")
            # Phone cameras record rotation in EXIF instead of rotating the pixels;
            # apply it before EXIF is dropped, or the photo is stored sideways.
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageError("File is not a readable image") from exc
    upright.thumbnail((MAX_SIDE, MAX_SIDE))  # keeps aspect ratio, never upscales
    out = io.BytesIO()
    upright.save(out, format="JPEG", quality=85)
    return out.getvalue()


def make_thumbnail(jpeg: bytes) -> bytes:
    """A smaller copy of a photo that prepare_upload already cleaned."""
    try:
        with Image.open(io.BytesIO(jpeg)) as image:
            thumb = image.convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageError("File is not a readable image") from exc
    thumb.thumbnail((THUMB_SIDE, THUMB_SIDE))
    out = io.BytesIO()
    thumb.save(out, format="JPEG", quality=80)
    return out.getvalue()
