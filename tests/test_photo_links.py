"""Presigned links to private photos: who gets one, and that it really opens it."""

from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import NoCredentialsError
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.deps import get_now, get_storage
from app.services.storage import LINK_LIFETIME_S, LINK_REUSE_S, PhotoStorage
from tests.test_deck import NOW, add_card, add_photo, login
from tests.test_review import make_due


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeSigner:
    """Signs like S3 does: never the same link twice."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    def generate_presigned_url(self, operation: str, **kwargs: Any) -> str:
        if self.error:
            raise self.error
        self.calls.append({"operation": operation, **kwargs})
        return f"https://s3.test/{kwargs['Params']['Key']}?sig={len(self.calls)}"


@pytest.fixture
def storage(client: TestClient) -> PhotoStorage:
    client.app.dependency_overrides[get_now] = lambda: NOW
    fake = PhotoStorage("bucket", FakeSigner(), clock=Clock())
    client.app.dependency_overrides[get_storage] = lambda: fake
    return fake


def test_a_link_is_for_reading_one_object_for_a_limited_time():
    signer = FakeSigner()
    PhotoStorage("bucket", signer).link("thumbs/1/a.jpg")

    (call,) = signer.calls
    assert call["operation"] == "get_object"
    assert (call["Params"]["Bucket"], call["Params"]["Key"]) == ("bucket", "thumbs/1/a.jpg")
    assert call["ExpiresIn"] == LINK_LIFETIME_S <= 3600
    # The browser may keep the picture exactly as long as the link stays the same.
    assert call["Params"]["ResponseCacheControl"] == f"private, max-age={LINK_REUSE_S}"


def test_a_link_is_reused_so_the_phone_can_keep_the_picture():
    clock = Clock()
    storage = PhotoStorage("bucket", FakeSigner(), clock=clock)
    first = storage.link("thumbs/1/a.jpg")

    clock.now += LINK_REUSE_S - 1
    assert storage.link("thumbs/1/a.jpg") == first
    assert storage.link("thumbs/1/b.jpg") != first  # each photo has its own

    clock.now += 1
    assert storage.link("thumbs/1/a.jpg") != first
    # A reused link still has most of its life left.
    assert LINK_LIFETIME_S - LINK_REUSE_S >= 45 * 60


def test_remembered_links_cannot_grow_without_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.services.storage.MAX_LINKS", 3)
    storage = PhotoStorage("bucket", FakeSigner())

    links = [storage.link(f"thumbs/1/{n}.jpg") for n in range(10)]

    assert len(set(links)) == 10
    assert len(storage._links) <= 3


def test_no_credentials_means_no_picture_not_an_error():
    storage = PhotoStorage("bucket", FakeSigner(error=NoCredentialsError()))

    assert storage.link("thumbs/1/a.jpg") is None


def test_the_app_signs_for_the_buckets_own_region(monkeypatch: pytest.MonkeyPatch):
    # The global address redirects for a new bucket, which breaks the signature.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    get_storage.cache_clear()
    try:
        link = urlsplit(get_storage().link("thumbs/1/a.jpg"))
    finally:
        get_storage.cache_clear()

    assert link.scheme == "https"
    assert link.netloc.endswith(".s3.ap-northeast-2.amazonaws.com")
    assert parse_qs(link.query)["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]


def test_deck_and_review_link_to_the_lasting_copy(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    card = make_due(add_card(db_session, me, "cup"), db_session, timedelta(0))
    photo = add_photo(db_session, card, "cup-photo")

    (in_deck,) = client.get("/cards", headers=headers).json()["items"]
    in_review = client.get("/review/next", headers=headers).json()["card"]

    assert in_deck["photo_url"].startswith(f"https://s3.test/thumbs/{me.id}/cup-photo.jpg?")
    assert in_deck["photo_id"] == photo.id
    # The same link, so the picture is already on the phone when review starts.
    assert in_review["photo_url"] == in_deck["photo_url"]


def test_a_card_without_a_copy_has_no_link(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    add_card(db_session, me, "cup")  # its photo's row is gone
    not_copied = add_card(db_session, me, "banana", minutes_ago=1)
    add_photo(db_session, not_copied, "banana-photo", copied=False)

    cards = client.get("/cards", headers=headers).json()["items"]

    # Never the original instead: it expires, and is kept only for evaluation.
    assert [c["photo_url"] for c in cards] == [None, None]
    assert [c["photo_id"] for c in cards] == [None, not_copied.photo_id]


def test_links_are_only_made_for_my_own_photos(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    add_photo(db_session, add_card(db_session, me, "cup"), "mine")
    theirs = make_due(add_card(db_session, other, "cup"), db_session, timedelta(0))
    add_photo(db_session, theirs, "theirs")

    client.get("/cards", headers=headers)
    client.get("/review/next", headers=headers)

    signed = {call["Params"]["Key"] for call in storage._s3.calls}
    assert signed == {f"thumbs/{me.id}/mine.jpg"}


def test_a_bigger_deck_needs_no_more_queries(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")

    def queries_for_the_deck() -> int:
        db_session.expire_all()
        statements: list[str] = []
        connection = db_session.connection()
        listener = lambda *args: statements.append(args[2])  # noqa: E731
        event.listen(connection, "before_cursor_execute", listener)
        client.get("/cards", headers=headers)
        event.remove(connection, "before_cursor_execute", listener)
        return len(statements)

    add_photo(db_session, add_card(db_session, me, "cup"), "1")
    with_one = queries_for_the_deck()
    for n, label in enumerate(("banana", "balloon", "dog", "book")):
        add_photo(db_session, add_card(db_session, me, label), f"more-{n}")

    assert queries_for_the_deck() == with_one


def test_the_pages_show_the_photo_and_hide_what_replaces_it(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    photo = add_photo(db_session, card, "a1")
    headers |= {"HX-Request": "true"}

    deck = client.get("/cards", headers=headers).text
    screen = client.get(f"/cards/{card.id}", headers=headers).text

    for html in (deck, screen):
        assert f'<img src="https://s3.test/thumbs/{me.id}/a1.jpg?sig=1"' in html
        assert 'loading="lazy"' in html
        # app.js shows this part instead when the photo can't be loaded.
        assert "<div hidden" in html
    assert 'alt="Your photo of: cup"' in screen
    # A report is about a photo, so the form needs its id.
    assert f'name="photo_id" value="{photo.id}"' in screen


def test_a_card_without_a_photo_still_has_a_tile_and_a_screen(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    headers |= {"HX-Request": "true"}

    deck = client.get("/cards", headers=headers).text
    screen = client.get(f"/cards/{card.id}", headers=headers).text

    for html in (deck, screen):
        assert "cup-ko" in html and "<img" not in html and "<div hidden" not in html
    assert "This is wrong" not in screen  # no photo to report on


def test_the_review_photo_asks_without_giving_the_word_away(
    client: TestClient, db_session: Session, storage: PhotoStorage
):
    headers, me = login(client, db_session, "me@example.com")
    card = make_due(add_card(db_session, me, "cup"), db_session, timedelta(0))
    headers |= {"HX-Request": "true"}

    def front_and_answer() -> tuple[str, str]:
        front, answer = client.get("/review/next", headers=headers).text.split("<details", 1)
        return front, answer

    front, answer = front_and_answer()
    assert "<img" not in front
    assert "cup" in front and "cup-ko" not in front  # the English word asks

    add_photo(db_session, card, "a1")
    front, answer = front_and_answer()
    shown, hidden = front.split("<div hidden", 1)
    assert 'alt="Your photo"' in shown and "a1.jpg" in shown
    assert "cup" not in shown  # not even to a screen reader
    assert "cup" in hidden  # but ready if the photo can't be loaded
    assert "cup-ko" not in front
    assert "cup-ko" in answer and "cup-rom" in answer
