"""Photo storage in S3."""

import uuid
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError


class StorageError(Exception):
    """S3 rejected or didn't answer a request. Maps to a 502 on an upload."""


class PhotoStorage:
    def __init__(self, bucket: str, s3_client: Any) -> None:
        self.bucket = bucket
        self._s3 = s3_client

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
