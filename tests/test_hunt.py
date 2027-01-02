"""The daily hunt: which words, when they change, and what counts as found."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.deps import get_now, get_storage
from app.models import DailyHuntWord, HuntPlace, Photo, User, Word, WordStatus
from app.services import hunt
from app.services.hunt import REST_DAYS, progress_with, todays_words
from app.services.storage import PhotoStorage
from tests.test_deck import add_card, add_photo, login
from tests.test_photo_links import FakeSigner
from tests.test_review import make_due

# 15:00 UTC is midnight in Seoul.
MORNING = datetime(2027, 1, 3, 23, 0, tzinfo=UTC)  # Jan 4, 08:00 in Seoul
LAST_SECOND = datetime(2027, 1, 4, 14, 59, 59, tzinfo=UTC)
MIDNIGHT = LAST_SECOND + timedelta(seconds=1)


def hunt_words(home: int = 20, outside: int = 10) -> list[Word]:
    return [
        Word(
            label_en=f"{place.value}-{n}",
            korean=f"{place.value}-{n}-ko",
            romanization="rom",
            topik_level=1,
            hunt=place,
        )
        for place, count in ((HuntPlace.HOME, home), (HuntPlace.OUTSIDE, outside))
        for n in range(count)
    ]


@pytest.fixture
def words(db_session: Session) -> list[Word]:
    added = hunt_words()
    db_session.add_all(added)
    db_session.flush()
    return added


@pytest.fixture
def at(client: TestClient):
    """Set the app's clock."""

    def set_clock(now: datetime) -> None:
        client.app.dependency_overrides[get_now] = lambda: now

    client.app.dependency_overrides[get_storage] = lambda: PhotoStorage("bucket", FakeSigner())
    set_clock(MORNING)
    return set_clock


def take_photo(db: Session, user: User, word: Word | None, when: datetime) -> Photo:
    photo = Photo(
        user_id=user.id,
        s3_key=f"photos/{user.id}/{when.timestamp()}-{word.id if word else 'none'}.jpg",
        word_id=word.id if word else None,
        model_used="test",
        latency_ms=1,
        created_at=when,
    )
    db.add(photo)
    db.flush()
    return photo


def test_two_words_at_home_and_one_outside(db_session: Session, words: list[Word]):
    today = todays_words(db_session, MORNING)

    assert sorted(word.hunt for word in today) == [
        HuntPlace.HOME,
        HuntPlace.HOME,
        HuntPlace.OUTSIDE,
    ]


def test_the_words_change_at_midnight_in_seoul(db_session: Session, words: list[Word]):
    morning = todays_words(db_session, MORNING)

    assert todays_words(db_session, LAST_SECOND) == morning
    assert not set(todays_words(db_session, MIDNIGHT)) & set(morning)
    days = db_session.scalars(select(DailyHuntWord.day).distinct().order_by(DailyHuntWord.day))
    assert list(days) == [date(2027, 1, 4), date(2027, 1, 5)]


def test_a_word_rests_for_a_week(db_session: Session, words: list[Word]):
    days = [
        {word.id for word in todays_words(db_session, MORNING + timedelta(days=n))}
        for n in range(30)
    ]

    for n, today in enumerate(days):
        assert len(today) == 3
        assert not today & set().union(*days[max(0, n - REST_DAYS) : n])


def test_editing_the_vocabulary_does_not_change_todays_words(
    db_session: Session, words: list[Word]
):
    before = todays_words(db_session, MORNING)
    for word in words:
        word.hunt = None
    before[0].status = WordStatus.REJECTED
    db_session.flush()

    assert todays_words(db_session, LAST_SECOND) == before


def test_only_verified_marked_words_are_drawn(db_session: Session):
    good, unmarked, rejected, unverified = hunt_words(home=4, outside=0)
    unmarked.hunt = None
    rejected.status, unverified.status = WordStatus.REJECTED, WordStatus.UNVERIFIED
    db_session.add_all([good, unmarked, rejected, unverified])
    db_session.flush()

    # And too few words is a shorter hunt, not an error.
    assert todays_words(db_session, MORNING) == [good]


def test_two_first_visitors_at_once_get_the_same_words(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    # Real commits from two connections: both have drawn before either inserts.
    both_have_drawn = Barrier(2, timeout=10)
    draw = hunt._draw

    def draw_then_wait(db: Session, day: date) -> list[int]:
        drawn = draw(db, day)
        both_have_drawn.wait()
        return drawn

    def visit(_: int) -> list[int]:
        with Session(db_engine) as db:
            return [word.id for word in todays_words(db, MORNING)]

    monkeypatch.setattr(hunt, "_draw", draw_then_wait)
    try:
        with Session(db_engine) as db:
            db.add_all(hunt_words())
            db.commit()
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(visit, range(2))

        assert first == second and len(first) == 3
        with Session(db_engine) as db:
            assert db.scalar(select(func.count()).select_from(DailyHuntWord)) == 3
    finally:
        # Outside the per-test rollback, so clean up by hand.
        with Session(db_engine) as db:
            db.execute(delete(DailyHuntWord))
            db.execute(delete(Word).where(Word.hunt.is_not(None)))
            db.commit()


def test_today_lists_found_words_first_with_todays_photo(
    client: TestClient, db_session: Session, words: list[Word], at
):
    headers, me = login(client, db_session, "me@example.com")
    target = todays_words(db_session, MORNING)[-1]
    nothing_found = client.get("/today", headers=headers).json()["hunt"]
    # The card has an older photo of the same thing; the hunt shows today's.
    add_photo(db_session, add_card(db_session, me, target.label_en), "old")
    db_session.query(Photo).update({"created_at": MORNING - timedelta(days=30)})
    photo = take_photo(db_session, me, target, MORNING)
    take_photo(db_session, me, target, MORNING + timedelta(hours=1))  # the first one counts

    found, *rest = client.get("/today", headers=headers).json()["hunt"]

    assert [word["found"] for word in nothing_found] == [False] * 3
    assert (found["label_en"], found["found"]) == (target.label_en, True)
    assert found["korean"] == target.korean
    assert found["photo_url"].startswith(f"https://s3.test/{photo.s3_key}?")
    assert [(word["found"], word["photo_url"]) for word in rest] == [(False, None)] * 2


def test_only_my_photos_from_today_count(
    client: TestClient, db_session: Session, words: list[Word], at
):
    headers, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    one, two, three = todays_words(db_session, MORNING)
    start_of_day = MIDNIGHT - timedelta(days=1)
    take_photo(db_session, other, one, MORNING)
    take_photo(db_session, me, two, start_of_day - timedelta(seconds=1))  # yesterday
    take_photo(db_session, me, three, start_of_day)
    take_photo(db_session, me, None, MORNING)  # not recognized

    listed = client.get("/today", headers=headers).json()["hunt"]

    assert [word["label_en"] for word in listed if word["found"]] == [three.label_en]


def test_progress_is_only_for_a_word_found_today(db_session: Session, words: list[Word]):
    me = User(email="me@example.com", password_hash="not-a-real-hash")
    db_session.add(me)
    db_session.flush()
    one, two, _ = todays_words(db_session, MORNING)
    other = next(word for word in words if word not in todays_words(db_session, MORNING))
    for word in (one, other):
        take_photo(db_session, me, word, MORNING)
    # Taken just before midnight; its word was picked after it.
    take_photo(db_session, me, two, MORNING - timedelta(days=1))

    progress = progress_with(db_session, me.id, one.id, MORNING)

    assert progress is not None and (progress.found, progress.total) == (1, 3)
    assert progress_with(db_session, me.id, other.id, MORNING) is None
    assert progress_with(db_session, me.id, two.id, MORNING) is None


def test_today_links_to_the_photos_of_the_next_due_cards(
    client: TestClient, db_session: Session, at
):
    headers, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    at(datetime(2026, 11, 17, 12, 0, tzinfo=UTC))  # the clock make_due() uses
    for n, label in enumerate(("a", "b", "c", "d")):
        card = make_due(add_card(db_session, me, label), db_session, timedelta(days=-n))
        add_photo(db_session, card, label)
    make_due(add_card(db_session, me, "no-photo"), db_session, timedelta(days=-9))
    later = make_due(add_card(db_session, me, "later"), db_session, timedelta(days=1))
    add_photo(db_session, later, "later")
    theirs = make_due(add_card(db_session, other, "a"), db_session, timedelta(days=-9))
    add_photo(db_session, theirs, "theirs")

    links = client.get("/today", headers=headers).json()["due_photos"]

    # The most overdue first, as Review asks them.
    assert [link.split("?")[0].rsplit("/", 1)[1] for link in links] == ["d.jpg", "c.jpg", "b.jpg"]
    assert all(f"/thumbs/{me.id}/" in link for link in links)


def test_unknown_hunt_place_is_rejected_by_the_database(db_session: Session, words: list[Word]):
    with pytest.raises(IntegrityError, match="ck_words_word_hunt"):
        db_session.execute(Word.__table__.update().values(hunt="school"))


def test_the_page_hides_the_english_until_asked_and_then_shows_the_photo(
    client: TestClient, db_session: Session, words: list[Word], at
):
    headers, me = login(client, db_session, "me@example.com")
    headers |= {"HX-Request": "true"}
    today = todays_words(db_session, MORNING)

    before = client.get("/today", headers=headers).text
    photo = take_photo(db_session, me, today[0], MORNING)
    one_found = client.get("/today", headers=headers).text
    for word in today[1:]:
        take_photo(db_session, me, word, MORNING)
    all_found = client.get("/today", headers=headers).text

    assert "0 of 3" in before and "<img" not in before
    assert before.count("What is it?") == 3
    tiles = before.split("This week")[0].split("<li")[1:]
    for tile, word in zip(tiles, today, strict=True):
        clue, answer = tile.split("<details")
        assert word.korean in clue and word.label_en not in clue.replace(word.korean, "")
        assert word.label_en in answer
    assert "1 of 3" in one_found and one_found.count("What is it?") == 2
    assert f'src="https://s3.test/{photo.s3_key}?' in one_found
    assert one_found.count('aria-label="Found"') == 1
    assert "3 of 3" in all_found and "You found them all" in all_found
    for html in (before, one_found, all_found):
        assert 'data-photo="gallery"' in html  # the only way to the gallery


def test_without_hunt_words_the_page_still_asks_for_a_photo(
    client: TestClient, db_session: Session, at
):
    headers, _ = login(client, db_session, "me@example.com")

    page = client.get("/today", headers=headers | {"HX-Request": "true"}).text

    assert "이거 뭐예요?" in page and "Find these today" not in page
    assert 'data-photo="camera"' in page and 'data-photo="gallery"' in page
