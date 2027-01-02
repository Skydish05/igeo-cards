"""Photo storage in S3."""

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)

# How long a photo link works. Long enough to scroll a deck that was left open
# (its photos load lazily), short enough that a leaked link is soon useless.
LINK_LIFETIME_S = 60 * 60
# How long the same link is handed out again. Every signing gives a different
# URL, which a browser would download again, so this is also how long it may
# keep the picture. Well under LINK_LIFETIME_S, because a link also dies with the
# instance role's credentials that signed it, and boto3 may use those until
# about 10 minutes before they expire.
LINK_REUSE_S = 10 * 60
# Links are about 1.5 KB each. Forgetting them all now and then only costs a
# repeated download, so nothing smarter is needed.
MAX_LINKS = 5_000


class StorageError(Exception):
    """S3 rejected or didn't answer a request. Maps to a 502 on an upload."""


class PhotoStorage:
    def __init__(
        self, bucket: str, s3_client: Any, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.bucket = bucket
        self._s3 = s3_client
        self._clock = clock
        # key -> (link, when it was signed). In memory: one API process, and a
        # restart just signs new ones.
        self._links: dict[str, tuple[str, float]] = {}

    def put_photo(self, user_id: int, jpeg: bytes) -> str:
        # The user id prefix makes "delete everything of user N" (account deletion,
        # PIPA requests) a single prefix delete. The random name never reveals the
        # original filename and can't collide.
        key = f"photos/{user_id}/{uuid.uuid4().hex}.jpg"
        self._put(key, jpeg)
        return key

    def put_thumbnail(self, photo_key: str, jpeg: bytes) -> str:
        # Outside photos/, which a lifecycle rule empties after 30 days. The name
        # is the original's, so making a thumbnail twice overwrites one object
        # instead of leaving an orphan that nothing would ever delete.
        key = f"thumbs/{photo_key.removeprefix('photos/')}"
        self._put(key, jpeg)
        return key

    def _put(self, key: str, jpeg: bytes) -> None:
        try:
            self._s3.put_object(Bucket=self.bucket, Key=key, Body=jpeg, ContentType="image/jpeg")
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(f"S3 upload failed: {exc}") from exc

    def get(self, key: str) -> bytes | None:
        """The object's bytes, or None if it isn't there (an expired original)."""
        try:
            return self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self._s3.exceptions.NoSuchKey:
            return None
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(f"S3 download failed: {exc}") from exc

    def link(self, key: str) -> str | None:
        """A presigned URL for one private object, for an <img> in the page.

        Whoever has the URL can open that one photo until it expires, so callers
        only pass keys of the signed-in user's own cards. Signing is local maths:
        no request to S3, and no check that the object exists.
        """
        now = self._clock()
        link, signed_at = self._links.get(key, ("", -float("inf")))
        if now - signed_at < LINK_REUSE_S:
            return link
        try:
            link = self._s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": key,
                    # private: for the user's own browser, not a shared cache.
                    "ResponseCacheControl": f"private, max-age={LINK_REUSE_S}",
                },
                ExpiresIn=LINK_LIFETIME_S,
            )
        except (BotoCoreError, ClientError):
            # No AWS credentials at the moment. The page shows the card without
            # its picture, which beats not showing the deck.
            logger.exception("could not sign a photo link")
            return None
        if len(self._links) >= MAX_LINKS:
            self._links.clear()
        self._links[key] = (link, now)
        return link

    def delete(self, key: str) -> bool:
        """Best effort; False if S3 didn't delete it.

        A leftover original goes with the bucket's lifecycle rule anyway. A
        leftover thumbnail has no such rule, so its caller must check the result.
        """
        try:
            self._s3.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError):
            return False
        return True
