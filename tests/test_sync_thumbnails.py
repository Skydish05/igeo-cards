"""The job that makes S3's thumbnails match the cards (every deploy runs it)."""

import io
from contextlib import nullcontext

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from app import sync_thumbnails as job
from app.config import get_settings
from app.models import Photo, User, UserCard, Word
from app.services.storage import PhotoStorage, StorageError
from app.sync_thumbnails import SyncResult, sync_thumbnails


@pytest.fixture
def storage(s3) -> PhotoStorage:
    return PhotoStorage(get_settings().s3_bucket, s3)


@pytest.fixture
def user(db_session: Session) -> User:
    user = User(email="learner@example.com", password_hash="x")
    db_session.add(user)
    db_session.flush()
    return user


def add_photo(
    db: Session, storage: PhotoStorage, user: User, label: str, *, card: bool = True
) -> Photo:
    """A photo as releases before thumbnails stored it: an original and no copy."""
    jpeg = io.BytesIO()
    Image.new("RGB", (1024, 768), "white").save(jpeg, format="JPEG")
    word = Word(label_en=label, korean="컵", romanization="keop", topik_level=1)
    db.add(word)
    db.flush()
    photo = Photo(
        user_id=user.id,
        s3_key=storage.put_photo(user.id, jpeg.getvalue()),
        word_id=word.id,
        model_used="fake-siglip",
        latency_ms=42,
    )
    db.add(photo)
    db.flush()
    if card:
        db.add(UserCard(user_id=user.id, word_id=word.id, photo_id=photo.id))
    db.commit()
    return photo


def test_old_cards_get_a_thumbnail_and_photos_without_a_card_do_not(
    db_session: Session, storage: PhotoStorage, user: User
):
    on_a_card = add_photo(db_session, storage, user, "cup")
    unused = add_photo(db_session, storage, user, "chair", card=False)

    assert sync_thumbnails(db_session, storage) == SyncResult(saved=1)

    with Image.open(io.BytesIO(storage.get(on_a_card.thumb_key))) as thumb:
        assert thumb.size == (800, 600)
    assert unused.thumb_key is None


def test_a_second_run_changes_nothing(db_session: Session, storage: PhotoStorage, user: User):
    photo = add_photo(db_session, storage, user, "cup")
    sync_thumbnails(db_session, storage)
    thumb_key = photo.thumb_key

    assert sync_thumbnails(db_session, storage) == SyncResult()
    assert photo.thumb_key == thumb_key
    assert storage.get(thumb_key) is not None


@pytest.mark.parametrize("damaged", [False, True])
def test_an_expired_or_damaged_original_is_skipped(
    db_session: Session, storage: PhotoStorage, user: User, s3, damaged: bool
):
    gone = add_photo(db_session, storage, user, "cup")
    fine = add_photo(db_session, storage, user, "chair")
    if damaged:
        s3.put_object(Bucket=storage.bucket, Key=gone.s3_key, Body=b"not a photo")
    else:
        s3.delete_object(Bucket=storage.bucket, Key=gone.s3_key)

    assert sync_thumbnails(db_session, storage) == SyncResult(saved=1, no_original=1)
    assert (gone.thumb_key, fine.thumb_key is not None) == (None, True)


def test_one_failure_does_not_stop_the_rest(
    db_session: Session, storage: PhotoStorage, user: User, monkeypatch: pytest.MonkeyPatch
):
    unlucky = add_photo(db_session, storage, user, "cup")
    fine = add_photo(db_session, storage, user, "chair")
    real_get = storage.get

    def get(key: str) -> bytes | None:
        if key == unlucky.s3_key:
            raise StorageError("timeout")
        return real_get(key)

    monkeypatch.setattr(storage, "get", get)

    assert sync_thumbnails(db_session, storage) == SyncResult(saved=1, failed=1)
    assert (unlucky.thumb_key, fine.thumb_key is not None) == (None, True)


@pytest.mark.parametrize(
    ("result", "exit_code"),
    [(SyncResult(saved=2, no_original=1), None), (SyncResult(saved=2, failed=1), 1)],
)
def test_only_s3_trouble_fails_the_deploy(
    monkeypatch: pytest.MonkeyPatch, capsys, result: SyncResult, exit_code: int | None
):
    monkeypatch.setattr(job, "get_sessionmaker", lambda: lambda: nullcontext())
    monkeypatch.setattr(job, "get_storage", lambda: None)
    monkeypatch.setattr(job, "sync_thumbnails", lambda db, storage: result)

    if exit_code is None:
        job.main()
    else:
        with pytest.raises(SystemExit) as stopped:
            job.main()
        assert stopped.value.code == exit_code
    assert "saved 2" in capsys.readouterr().out
