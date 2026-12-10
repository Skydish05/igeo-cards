from collections.abc import Sequence

import psycopg
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EMBEDDING_DIM, Word, WordSource, WordStatus
from model_service.embed_words import PROMPT_TEMPLATE, embed_missing_words, psycopg_url

MODEL = "test/siglip"
PROMPT_PREFIX = PROMPT_TEMPLATE.split("{}")[0]


class FakeEncoder:
    """Gives each label its own unit vector, keyed on the label's first letter,
    so a test can tell whether every vector landed on the right word."""

    model_id = MODEL

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [unit_vector(ord(text.removeprefix(PROMPT_PREFIX)[0])) for text in texts]


def unit_vector(index: int) -> list[float]:
    vector = [0.0] * EMBEDDING_DIM
    vector[index] = 1.0
    return vector


def driver_connection(db_session: Session) -> psycopg.Connection:
    # The raw psycopg connection under the test's rolled-back transaction, so the
    # job's per-batch transactions become savepoints and nothing is committed.
    return db_session.connection().connection.driver_connection


def add_word(db: Session, label: str, **fields) -> Word:
    word = Word(label_en=label, korean="단어", romanization="daneo", topik_level=1, **fields)
    db.add(word)
    db.flush()
    return word


def embedding_of(db: Session, label: str) -> tuple[list[float] | None, str | None]:
    db.expire_all()
    word = db.scalars(select(Word).where(Word.label_en == label)).one()
    vector = None if word.embedding is None else list(word.embedding)
    return vector, word.embedding_model


def test_embeds_verified_words_with_the_prompt_template(db_session: Session):
    add_word(db_session, "cup")
    add_word(db_session, "bottle")
    encoder = FakeEncoder()

    count = embed_missing_words(driver_connection(db_session), MODEL, lambda: encoder)

    assert count == 2
    assert encoder.batches == [["This is a photo of cup.", "This is a photo of bottle."]]
    assert embedding_of(db_session, "cup") == (unit_vector(ord("c")), MODEL)
    assert embedding_of(db_session, "bottle") == (unit_vector(ord("b")), MODEL)


def test_skips_unverified_and_rejected_words(db_session: Session):
    # Recognition only matches verified words, so the others don't need vectors.
    add_word(db_session, "air fryer", source=WordSource.VLM, status=WordStatus.UNVERIFIED)
    add_word(db_session, "fax machine", status=WordStatus.REJECTED)

    count = embed_missing_words(driver_connection(db_session), MODEL, FakeEncoder)

    assert count == 0
    assert embedding_of(db_session, "air fryer") == (None, None)
    assert embedding_of(db_session, "fax machine") == (None, None)


def test_re_embeds_only_words_from_another_model(db_session: Session):
    add_word(db_session, "cup", embedding=unit_vector(0), embedding_model=MODEL)
    add_word(db_session, "bottle", embedding=unit_vector(0), embedding_model="old/model")
    encoder = FakeEncoder()

    count = embed_missing_words(driver_connection(db_session), MODEL, lambda: encoder)

    assert count == 1
    assert encoder.batches == [["This is a photo of bottle."]]
    assert embedding_of(db_session, "cup") == (unit_vector(0), MODEL)
    assert embedding_of(db_session, "bottle") == (unit_vector(ord("b")), MODEL)


def test_second_run_does_not_load_the_model(db_session: Session):
    add_word(db_session, "cup")
    conn = driver_connection(db_session)
    embed_missing_words(conn, MODEL, FakeEncoder)

    def must_not_load() -> FakeEncoder:
        raise AssertionError("the encoder was loaded with nothing to embed")

    assert embed_missing_words(conn, MODEL, must_not_load) == 0


def test_encodes_in_batches(db_session: Session):
    for label in ["apple", "bag", "cup"]:
        add_word(db_session, label)
    encoder = FakeEncoder()

    count = embed_missing_words(driver_connection(db_session), MODEL, lambda: encoder, batch_size=2)

    assert count == 3
    assert [len(batch) for batch in encoder.batches] == [2, 1]
    assert embedding_of(db_session, "cup") == (unit_vector(ord("c")), MODEL)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql+psycopg://igeo:pw@db:5432/igeo", "postgresql://igeo:pw@db:5432/igeo"),
        ("postgresql://igeo:pw@db:5432/igeo", "postgresql://igeo:pw@db:5432/igeo"),
    ],
)
def test_accepts_the_api_database_url(url: str, expected: str):
    assert psycopg_url(url) == expected


def test_job_stores_the_model_and_revision_as_the_key(monkeypatch):
    # Words must carry the same key the model service reports for photos,
    # or recognition would match nothing after a deploy.
    import model_service.embed_words as job

    seen = {}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_embed(conn, model_key, load_encoder):
        seen["key"] = model_key
        return 0

    monkeypatch.setenv("MODEL_REVISION", "b" * 40)
    monkeypatch.setattr(job.psycopg, "connect", lambda *a, **k: FakeConnection())
    monkeypatch.setattr(job, "embed_missing_words", fake_embed)

    job.main()

    assert seen["key"] == "google/siglip2-base-patch16-224@" + "b" * 40
