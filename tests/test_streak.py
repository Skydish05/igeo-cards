"""The streak: which days count, when a day ends, and what breaks it."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import get_now
from app.models import Review, ReviewKind, User, UserCard
from app.services.streak import active_days, streak_length, this_week
from tests.test_deck import add_card, login
from tests.test_hunt import take_photo

TODAY = date(2027, 1, 7)  # a Thursday
# 15:00 UTC is midnight in Seoul.
NOON = datetime(2027, 1, 7, 3, 0, tzinfo=UTC)
LAST_SECOND = datetime(2027, 1, 7, 14, 59, 59, tzinfo=UTC)
MIDNIGHT = LAST_SECOND + timedelta(seconds=1)


@pytest.fixture
def at(client: TestClient):
    """Set the app's clock."""

    def set_clock(now: datetime) -> None:
        client.app.dependency_overrides[get_now] = lambda: now

    set_clock(NOON)
    return set_clock


def answer_on(db: Session, user: User, card: UserCard, when: datetime) -> None:
    db.add(
        Review(
            user_id=user.id,
            word_id=card.word_id,
            kind=ReviewKind.RECALL,
            correct=True,
            created_at=when,
        )
    )
    db.flush()


@pytest.mark.parametrize(
    ("days_ago", "expected"),
    [
        ([], 0),
        ([0], 1),
        ([0, 1, 2], 3),
        ([1, 2, 3], 3),  # today isn't over yet, so it can't break the streak
        ([2, 3, 4], 0),  # yesterday was missed
        ([0, 2, 3], 1),
    ],
)
def test_streak_length(days_ago: list[int], expected: int):
    assert streak_length({TODAY - timedelta(days=n) for n in days_ago}, TODAY) == expected


@pytest.mark.parametrize("today", [date(2027, 1, 4), TODAY, date(2027, 1, 10)])
def test_the_week_runs_from_monday_to_sunday(today: date):
    active = {date(2027, 1, 3), date(2027, 1, 4), date(2027, 1, 11)}

    week = this_week(active, today)

    assert [day.day for day in week] == [date(2027, 1, n) for n in range(4, 11)]
    assert [day.day for day in week if day.active] == [date(2027, 1, 4)]
    assert [day.day for day in week if day.is_today] == [today]


def test_an_answer_is_saved_with_the_word_and_the_result(
    client: TestClient, db_session: Session, at
):
    headers, me = login(client, db_session, "me@example.com")
    cards = [add_card(db_session, me, label) for label in ("cup", "banana")]
    for card in cards:
        card.next_review_at = NOON
    db_session.flush()

    for card, correct in zip(cards, (True, False), strict=True):
        client.post(f"/review/{card.id}", json={"correct": correct}, headers=headers)

    saved = db_session.scalars(select(Review).order_by(Review.id)).all()
    assert [(r.user_id, r.word_id, r.kind, r.correct, r.created_at) for r in saved] == [
        (me.id, cards[0].word_id, ReviewKind.RECALL, True, NOON),
        (me.id, cards[1].word_id, ReviewKind.RECALL, False, NOON),
    ]


def test_a_refused_answer_saves_nothing(client: TestClient, db_session: Session, at):
    headers, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    mine, theirs = add_card(db_session, me, "cup"), add_card(db_session, other, "banana")
    mine.next_review_at = theirs.next_review_at = NOON
    db_session.flush()

    codes = [
        client.post(f"/review/{card_id}", json={"correct": True}, headers=headers).status_code
        # The second is a double tap: the first already moved the card on.
        for card_id in (mine.id, mine.id, theirs.id)
    ]

    assert codes == [200, 409, 404]
    assert db_session.scalars(select(Review.word_id)).all() == [mine.word_id]


def test_reviews_and_photos_that_got_a_word_count_and_only_mine(
    client: TestClient, db_session: Session
):
    _, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    card = add_card(db_session, me, "cup")
    day = timedelta(days=1)

    answer_on(db_session, me, card, NOON)
    take_photo(db_session, me, card.word, NOON - day)
    take_photo(db_session, me, None, NOON - 2 * day)  # nothing was recognized
    answer_on(db_session, other, card, NOON - 3 * day)
    take_photo(db_session, other, card.word, NOON - 4 * day)

    assert active_days(db_session, me.id) == {TODAY, TODAY - day}


def test_a_day_ends_at_midnight_in_seoul(client: TestClient, db_session: Session):
    _, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")

    answer_on(db_session, me, card, LAST_SECOND)
    assert active_days(db_session, me.id) == {TODAY}

    take_photo(db_session, me, card.word, MIDNIGHT)
    assert active_days(db_session, me.id) == {TODAY, TODAY + timedelta(days=1)}


def test_today_shows_the_streak_until_a_whole_day_is_missed(
    client: TestClient, db_session: Session, at
):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    answer_on(db_session, me, card, NOON - timedelta(days=1))
    answer_on(db_session, me, card, NOON)

    def streak(now: datetime) -> int:
        at(now)
        return client.get("/today", headers=headers).json()["streak"]

    # All of the next day still shows it; the midnight after that ends it.
    assert streak(LAST_SECOND) == streak(MIDNIGHT) == 2
    assert streak(LAST_SECOND + timedelta(days=1)) == 2
    assert streak(MIDNIGHT + timedelta(days=1)) == 0


def test_removing_the_card_keeps_the_days(client: TestClient, db_session: Session, at):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    answer_on(db_session, me, card, NOON)

    assert client.delete(f"/cards/{card.id}", headers=headers).status_code == 204

    today = client.get("/today", headers=headers).json()
    assert (today["card_count"], today["streak"]) == (0, 1)
    assert [day["active"] for day in today["week"]] == [False] * 3 + [True] + [False] * 3


@pytest.mark.parametrize(
    ("days_ago", "text"), [([], None), ([0], ("1", "day")), ([1, 2], ("2", "days")), ([2, 3], None)]
)
def test_the_page_shows_the_streak_but_never_a_zero(
    client: TestClient, db_session: Session, at, days_ago: list[int], text: tuple[str, str] | None
):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    for days in days_ago:
        answer_on(db_session, me, card, NOON - timedelta(days=days))

    page = client.get("/today", headers=headers | {"HX-Request": "true"}).text

    # Sent without a streak too: it has to clear an old number from the header.
    _, streak = page.split('<div id="streak" hx-swap-oob="true">')
    words = re.sub("<[^>]+>", " ", streak).split()
    assert words == (["Streak:", *text] if text else [])
    assert client.get("/").text.count('id="streak"') == 1  # where HTMX puts it


def test_the_page_marks_the_days_done_this_week(client: TestClient, db_session: Session, at):
    headers, me = login(client, db_session, "me@example.com")
    card = add_card(db_session, me, "cup")
    for days in (1, 3, 4):  # Wednesday, Monday, and Sunday of the week before
        answer_on(db_session, me, card, NOON - timedelta(days=days))

    page = client.get("/today", headers=headers | {"HX-Request": "true"}).text

    week = page.split("This week")[1].split("</ul>")[0].split("<li")[1:]
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert all(name in day for name, day in zip(names, week, strict=True))
    done = [name for name, day in zip(names, week, strict=True) if 'aria-label="Done"' in day]
    assert done == ["Mon", "Wed"]
    assert ["aria-current" in day for day in week] == [name == "Thu" for name in names]
