"""The lasting copy of a card's photo.

Originals expire after 30 days (an S3 lifecycle rule); a card's thumbnail lives
as long as the card. Only photos that a card uses get one, so a photo that made
no card is really gone after 30 days.
"""

import enum
import logging

from sqlalchemy.orm import Session

from app.models import Photo
from app.services.images import ImageError, make_thumbnail
from app.services.storage import PhotoStorage, StorageError

logger = logging.getLogger(__name__)


class ThumbResult(enum.Enum):
    SAVED = "saved"
    NO_ORIGINAL = "no_original"  # expired or unreadable: trying again can't help
    FAILED = "failed"  # S3 trouble: the next app.sync_thumbnails run tries again


def save_thumbnail(
    db: Session, storage: PhotoStorage, photo: Photo, jpeg: bytes | None = None
) -> ThumbResult:
    """Store the photo's thumbnail and commit its key.

    Call it after the card is committed: a card must never be lost because its
    picture couldn't be copied, so S3 errors are logged, not raised.
    `jpeg` is the original when the caller still has it; otherwise it's downloaded.
    """
    try:
        original = jpeg if jpeg is not None else storage.get(photo.s3_key)
        if original is None:
            return ThumbResult.NO_ORIGINAL
        thumb_key = storage.put_thumbnail(photo.s3_key, make_thumbnail(original))
    except ImageError:
        logger.warning("photo %s: the original can't be read", photo.id)
        return ThumbResult.NO_ORIGINAL
    except StorageError as exc:
        logger.warning("photo %s: no thumbnail yet: %s", photo.id, exc)
        return ThumbResult.FAILED
    photo.thumb_key = thumb_key
    db.commit()
    return ThumbResult.SAVED


def delete_thumbnail(db: Session, storage: PhotoStorage, photo: Photo) -> bool:
    """Delete the thumbnail of a photo no card uses anymore. True if it's gone.

    The key is only cleared once S3 has deleted the object. If S3 fails, the row
    still says what is left over, and app.sync_thumbnails finds it.
    """
    if photo.thumb_key is None:
        return True
    if not storage.delete(photo.thumb_key):
        logger.warning("photo %s: thumbnail not deleted yet", photo.id)
        return False
    photo.thumb_key = None
    db.commit()
    return True
