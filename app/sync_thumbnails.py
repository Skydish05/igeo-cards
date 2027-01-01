"""Make S3's thumbnails match the cards.

    python -m app.sync_thumbnails

Runs on every deploy (infra/server/deploy.sh). It makes the thumbnails that are
missing (cards from before thumbnails existed, or from a moment when S3 failed)
and deletes the ones whose card is gone. Safe to run again: with nothing to fix
it only runs two queries.
"""

import sys
from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.db import get_sessionmaker
from app.deps import get_storage
from app.models import Photo, UserCard
from app.services.storage import PhotoStorage
from app.services.thumbnails import ThumbResult, delete_thumbnail, save_thumbnail


@dataclass(frozen=True)
class SyncResult:
    saved: int = 0
    deleted: int = 0
    no_original: int = 0
    failed: int = 0


def sync_thumbnails(db: Session, storage: PhotoStorage) -> SyncResult:
    has_card = exists().where(UserCard.photo_id == Photo.id)
    # Lists, not open cursors: each photo below commits on its own, so a failure
    # halfway keeps the work already done.
    missing = db.scalars(select(Photo).where(Photo.thumb_key.is_(None), has_card)).all()
    leftover = db.scalars(select(Photo).where(Photo.thumb_key.is_not(None), ~has_card)).all()

    results = [save_thumbnail(db, storage, photo) for photo in missing]
    deletions = [delete_thumbnail(db, storage, photo) for photo in leftover]
    return SyncResult(
        saved=results.count(ThumbResult.SAVED),
        deleted=deletions.count(True),
        no_original=results.count(ThumbResult.NO_ORIGINAL),
        failed=results.count(ThumbResult.FAILED) + deletions.count(False),
    )


def main() -> None:
    with get_sessionmaker()() as db:
        result = sync_thumbnails(db, get_storage())
    print(
        f"sync_thumbnails: saved {result.saved}, deleted {result.deleted}, "
        f"no original {result.no_original}, failed {result.failed}"
    )
    # An expired original is normal. S3 refusing us is not: fail the deploy, so
    # it's noticed before the originals expire.
    if result.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
