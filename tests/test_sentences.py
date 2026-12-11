"""GET /words/{id}/sentence: each word's sentence is written once, on first request."""

import json
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.deps import get_llm
from app.models import LlmCall, LlmPurpose, User, Word, WordSource, WordStatus
from app.services.card_generator import MAX_RETRIES, LLMError, LLMReply, Message
from app.services.sentences import SENTENCE_LOCK, ensure_sentence
from tests.test_cards import auth_headers

SENTENCE = "컵에 물이 있어요."
TRANSLATION = "There is water in the cup."


class FakeLLM:
    """Writes a valid sentence for the cup. `during` runs inside the call, to
    look at (or change) the database while Gemini would be answering."""

    model = "fake-llm"

    def __init__(self) -> None:
        self.calls: list[list[Message]] = []
        self.reply = json.dumps({"example": SENTENCE, "example_en": TRANSLATION})
        self.error: Exception | None = None
        self.during: Callable[[], None] | None = None

    async def complete(self, messages: list[Message], **_) -> LLMReply:
        self.calls.append(messages)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        return LLMReply(self.reply, input_tokens=200, output_tokens=20)


@pytest.fixture
def llm(client: TestClient) -> FakeLLM:
    fake = FakeLLM()
    client.app.dependency_overrides[get_llm] = lambda: fake
    return fake


@pytest.fixture
def cup(db_session: Session) -> Word:
    word = Word(
        label_en="cup",
        korean="컵",
        romanization="keop",
        topik_level=1,
        source=WordSource.SEED,
        status=WordStatus.VERIFIED,
    )
    db_session.add(word)
    db_session.flush()
    return word


def configure(client: TestClient, **settings) -> None:
    updated = get_settings().model_copy(update=settings)
    client.app.dependency_overrides[get_settings] = lambda: updated


def get_sentence(client: TestClient, word_id: int, headers: dict[str, str], **extra):
    return client.get(f"/words/{word_id}/sentence", headers=headers | extra)


def sentence_calls(db: Session) -> list[tuple]:
    query = select(LlmCall.ok, LlmCall.user_id).where(LlmCall.purpose == LlmPurpose.SENTENCE)
    return [tuple(row) for row in db.execute(query.order_by(LlmCall.id))]


def test_a_missing_sentence_is_written_once_and_shared(
    client: TestClient, llm: FakeLLM, cup: Word, db_session: Session
):
    first = get_sentence(client, cup.id, auth_headers(client, "a@example.com"))
    second = get_sentence(client, cup.id, auth_headers(client, "b@example.com"))

    assert first.status_code == second.status_code == 200
    expected = {"word_id": cup.id, "example": SENTENCE, "example_en": TRANSLATION}
    assert first.json() == second.json() == expected
    assert len(llm.calls) == 1  # the second user got the stored sentence
    db_session.refresh(cup)
    assert (cup.example, cup.example_en) == (SENTENCE, TRANSLATION)
    # Rule 1: the sentence route never touches the vocabulary fields.
    assert (cup.korean, cup.romanization, cup.topik_level) == ("컵", "keop", 1)
    # Rule 10, attributed to the user who caused the call.
    first_user = db_session.scalars(select(User.id).where(User.email == "a@example.com")).one()
    assert sentence_calls(db_session) == [(True, first_user)]


def test_a_sentence_without_its_translation_is_written_again(
    client: TestClient, llm: FakeLLM, cup: Word, db_session: Session
):
    cup.example = "컵이 있어요."  # from before translations existed
    db_session.flush()

    body = get_sentence(client, cup.id, auth_headers(client)).json()

    assert (body["example"], body["example_en"]) == (SENTENCE, TRANSLATION)
    assert len(llm.calls) == 1


@pytest.mark.parametrize(
    "settings",
    [{"gemini_enabled": False}, {"gemini_daily_cap": 0}],
    ids=["switched-off", "cap-used-up"],
)
def test_without_gemini_the_sentence_is_coming_later(
    client: TestClient, llm: FakeLLM, cup: Word, db_session: Session, settings: dict
):
    configure(client, **settings)

    response = get_sentence(client, cup.id, auth_headers(client))

    # 200, not an error: the card exists; only its sentence is missing.
    assert response.status_code == 200
    assert response.json() == {"word_id": cup.id, "example": None, "example_en": None}
    assert llm.calls == []
    assert sentence_calls(db_session) == []


@pytest.mark.parametrize("failure", ["error", "invalid"])
def test_a_gemini_failure_is_logged_and_the_sentence_is_coming_later(
    client: TestClient, llm: FakeLLM, cup: Word, db_session: Session, failure: str
):
    if failure == "error":
        llm.error = LLMError("timeout")
    else:
        llm.reply = json.dumps({"example": "물을 마셔요.", "example_en": "I drink water."})

    response = get_sentence(client, cup.id, auth_headers(client))

    assert response.status_code == 200
    assert response.json()["example"] is None
    # Every billed attempt is recorded, failures included.
    expected = [False] if failure == "error" else [True] * (MAX_RETRIES + 1)
    assert [ok for ok, _ in sentence_calls(db_session)] == expected


def test_the_word_is_locked_while_gemini_writes(
    client: TestClient, llm: FakeLLM, cup: Word, db_engine: Engine
):
    held: list[int] = []

    def count_locks() -> None:
        # From a second connection, as a concurrent request would see it.
        with db_engine.connect() as other:
            held.append(
                other.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
                        " AND classid = :kind AND objid = :word AND granted"
                    ),
                    {"kind": SENTENCE_LOCK, "word": cup.id},
                )
            )

    llm.during = count_locks

    get_sentence(client, cup.id, auth_headers(client))

    assert held == [1]


def test_a_sentence_written_while_waiting_for_the_lock_is_used(
    llm: FakeLLM, cup: Word, db_session: Session
):
    user = User(email="learner@example.com", password_hash="unused")
    db_session.add(user)
    db_session.flush()

    def another_request_finishes() -> bool:
        # Called before the lock is taken: as if the request that held the lock
        # wrote the sentence while this one waited.
        db_session.execute(
            update(Word).where(Word.id == cup.id).values(example=SENTENCE, example_en=TRANSLATION)
        )
        return True

    word = ensure_sentence(
        db_session, cup.id, llm, user_id=user.id, llm_available=another_request_finishes
    )

    assert (word.example, word.example_en) == (SENTENCE, TRANSLATION)
    assert llm.calls == []


def test_a_vocabulary_edit_during_the_call_is_not_overwritten(
    client: TestClient, llm: FakeLLM, cup: Word, db_session: Session
):
    def admin_fixes_the_word() -> None:
        db_session.execute(update(Word).where(Word.id == cup.id).values(korean="머그컵"))

    llm.during = admin_fixes_the_word

    body = get_sentence(client, cup.id, auth_headers(client)).json()

    # The sentence was written for 컵, so it isn't stored for 머그컵.
    assert body["example"] is None
    assert len(sentence_calls(db_session)) == 1  # but the call is still logged


def test_an_unverified_word_gets_a_sentence_without_a_level(
    client: TestClient, llm: FakeLLM, db_session: Session
):
    kettle = Word(
        label_en="electric kettle",
        korean="전기 주전자",
        romanization="jeongi jujeonja",
        source=WordSource.VLM,
        status=WordStatus.UNVERIFIED,
    )
    db_session.add(kettle)
    db_session.flush()
    llm.reply = json.dumps(
        {"example": "전기 주전자가 뜨거워요.", "example_en": "The electric kettle is hot."},
        ensure_ascii=False,
    )

    body = get_sentence(client, kettle.id, auth_headers(client)).json()

    assert body["example"] == "전기 주전자가 뜨거워요."
    assert "TOPIK" not in llm.calls[0][-1]["content"]


def test_rejected_and_missing_words_are_404(client: TestClient, llm: FakeLLM, db_session: Session):
    rejected = Word(
        label_en="blurry photo",
        korean="흐림",
        romanization="heurim",
        source=WordSource.VLM,
        status=WordStatus.REJECTED,
    )
    db_session.add(rejected)
    db_session.flush()
    headers = auth_headers(client)
    missing_id = db_session.scalar(select(func.max(Word.id))) + 1

    assert get_sentence(client, rejected.id, headers).status_code == 404
    assert get_sentence(client, missing_id, headers).status_code == 404
    assert llm.calls == []


def test_the_sentence_route_requires_login(client: TestClient, llm: FakeLLM, cup: Word):
    assert client.get(f"/words/{cup.id}/sentence").status_code == 401


def test_htmx_gets_the_sentence_with_a_hidden_translation(
    client: TestClient, llm: FakeLLM, cup: Word
):
    response = get_sentence(client, cup.id, auth_headers(client), **{"HX-Request": "true"})

    assert response.headers["content-type"].startswith("text/html")
    assert SENTENCE in response.text
    assert f'data-speak="{SENTENCE}"' in response.text
    assert "<summary" in response.text and "Show translation" in response.text
    assert TRANSLATION in response.text


def test_htmx_without_gemini_says_coming_later_and_does_not_ask_again(
    client: TestClient, llm: FakeLLM, cup: Word
):
    configure(client, gemini_enabled=False)

    response = get_sentence(client, cup.id, auth_headers(client), **{"HX-Request": "true"})

    assert "Example sentence coming later" in response.text
    assert "hx-get" not in response.text  # no request loop
