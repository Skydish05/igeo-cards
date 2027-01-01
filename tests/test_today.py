from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.deps import get_now
from tests.test_deck import NOW, add_card, login
from tests.test_review import make_due


@pytest.fixture(autouse=True)
def frozen_clock(client: TestClient):
    client.app.dependency_overrides[get_now] = lambda: NOW


def test_today_counts_only_my_cards(client: TestClient, db_session: Session):
    headers, me = login(client, db_session, "me@example.com")
    _, other = login(client, db_session, "other@example.com")
    make_due(add_card(db_session, me, "cup"), db_session, timedelta(0))  # due this second
    make_due(add_card(db_session, me, "banana"), db_session, timedelta(seconds=1))
    make_due(add_card(db_session, other, "dog"), db_session, timedelta(days=-9))

    body = client.get("/today", headers=headers).json()

    assert (body["card_count"], body["due_count"]) == (2, 1)
    assert body["next_due_at"].startswith(NOW.date().isoformat())


def test_today_agrees_with_review(client: TestClient, db_session: Session):
    # Two queries for one number: the card on Today must not promise a review
    # that the Review screen then doesn't have.
    headers, me = login(client, db_session, "me@example.com")
    for days, label in enumerate(("cup", "banana", "balloon"), start=-1):
        make_due(add_card(db_session, me, label), db_session, timedelta(days=days))

    today = client.get("/today", headers=headers).json()
    review = client.get("/review/next", headers=headers).json()

    assert today["due_count"] == review["due_count"] == 2
    assert today["next_due_at"] == review["next_due_at"]


@pytest.mark.parametrize(
    ("due_in_days", "text"),
    [
        ([], "Your first photo becomes your first card."),
        ([2], "Nothing to review right now. Next card due in 2 days."),
        ([-1], "1 card to review"),
        ([-1, -2, 2], "2 cards to review"),
    ],
)
def test_htmx_today(client: TestClient, db_session: Session, due_in_days: list[int], text: str):
    headers, me = login(client, db_session, "me@example.com")
    for label, days in zip(("cup", "banana", "balloon"), due_in_days, strict=False):
        make_due(add_card(db_session, me, label), db_session, timedelta(days=days))

    response = client.get("/today", headers=headers | {"HX-Request": "true"})

    assert response.headers["content-type"].startswith("text/html")
    assert text in response.text
    assert ('href="#review"' in response.text) == ("to review" in text and "Nothing" not in text)


def test_today_requires_login(client: TestClient):
    assert client.get("/today").status_code == 401
