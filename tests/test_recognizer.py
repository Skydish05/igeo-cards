import math
from collections.abc import Callable

import httpx2
import pytest
from sqlalchemy.orm import Session

from app.models import EMBEDDING_DIM, Word, WordStatus
from app.services.recognizer import (
    RecognitionError,
    Recognizer,
    rank_words,
    sigmoid,
)

# --- rank_words: the pgvector search ---

MODEL = "test/siglip"
SCALE, BIAS = 100.0, -10.0


def unit(*weights: float) -> list[float]:
    """A normalized EMBEDDING_DIM vector with the given leading components."""
    vector = list(weights) + [0.0] * (EMBEDDING_DIM - len(weights))
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


def add_word(db: Session, label: str, vector: list[float], **fields) -> None:
    fields = {"embedding_model": MODEL, **fields}
    db.add(Word(label_en=label, korean="단어", romanization="daneo", embedding=vector, **fields))
    db.flush()


def test_rank_words_returns_nearest_first_with_siglip_scores(db_session: Session):
    words = {"cup": unit(1, 0), "mug": unit(1, 1), "bottle": unit(0, 1), "bowl": unit(-1, 0)}
    for label, vector in words.items():
        add_word(db_session, label, vector)
    image = unit(1, 0.1)

    ranked = rank_words(db_session, image, MODEL, SCALE, BIAS, k=3)

    # Same formula as SigLIP itself, with cos = dot product of unit vectors.
    expected = [
        (label, 1 / (1 + math.exp(-(SCALE * dot(image, words[label]) + BIAS))))
        for label in ["cup", "mug", "bottle"]
    ]
    assert [label for label, _ in ranked] == [label for label, _ in expected]
    assert [score for _, score in ranked] == pytest.approx(
        [score for _, score in expected], rel=1e-5
    )


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_rank_words_only_matches_verified_words_from_the_same_model(db_session: Session):
    add_word(db_session, "air fryer", unit(1, 0), status=WordStatus.UNVERIFIED)
    add_word(db_session, "fax machine", unit(1, 0), status=WordStatus.REJECTED)
    add_word(db_session, "teapot", unit(1, 0), embedding_model="old/model")
    add_word(db_session, "cup", unit(0, 1))

    ranked = rank_words(db_session, unit(1, 0), MODEL, SCALE, BIAS)

    assert [label for label, _ in ranked] == ["cup"]


def test_rank_words_is_empty_when_no_word_has_an_embedding_for_the_model(db_session: Session):
    db_session.add(Word(label_en="cup", korean="컵", romanization="keop"))
    db_session.flush()

    assert rank_words(db_session, unit(1, 0), MODEL, SCALE, BIAS) == []


@pytest.mark.parametrize("x", [-1000.0, -16.8, 0.0, 3.0, 1000.0])
def test_sigmoid_is_stable_for_large_logits(x: float):
    assert sigmoid(x) == pytest.approx(0.5 * (1 + math.tanh(x / 2)), abs=1e-12)


# --- Recognizer: the model service call plus the search ---


def recognizer(handler: Callable[[httpx2.Request], httpx2.Response]) -> Recognizer:
    transport = httpx2.MockTransport(handler)
    return Recognizer("unused", httpx2.Client(transport=transport, base_url="http://model"))


def embed_body(embedding: list[float], **overrides) -> dict:
    return {
        "embedding": embedding,
        "model_id": MODEL,
        "logit_scale": SCALE,
        "logit_bias": BIAS,
        "latency_ms": 312.6,
    } | overrides


def test_recognize_embeds_the_photo_and_ranks_words(db_session: Session):
    add_word(db_session, "cup", unit(1, 0))
    add_word(db_session, "bottle", unit(0, 1))
    image = unit(1, 0.2)
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=embed_body(image))

    result = recognizer(handler).recognize(b"jpeg-bytes", db_session)

    assert seen[0].url.path == "/embed/image"
    assert b"jpeg-bytes" in seen[0].read()  # sent as the multipart "file" field
    expected = rank_words(db_session, image, MODEL, SCALE, BIAS)
    assert result.label_en == "cup"
    assert result.confidence == expected[0][1]
    assert result.candidates == tuple(expected)
    assert result.model_id == MODEL
    # The model's 312.6 ms plus the vector search.
    assert result.latency_ms >= 313


def test_recognize_fails_when_no_word_has_an_embedding_for_the_model(
    db_session: Session, caplog: pytest.LogCaptureFixture
):
    # Words embedded by another model, e.g. MODEL_ID changed without embed_words.
    add_word(db_session, "cup", unit(1, 0), embedding_model="old/model")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=embed_body(unit(1, 0)))

    with pytest.raises(RecognitionError, match="embed_words"):
        recognizer(handler).recognize(b"jpeg-bytes", db_session)
    assert "embed_words" in caplog.text


def raise_connect_error(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx2.Response(500, text="boom"),
        lambda request: httpx2.Response(200, text="not json"),
        lambda request: httpx2.Response(200, json=embed_body([0.6, 0.8])),
        lambda request: httpx2.Response(404, json={"detail": "Not Found"}),
        raise_connect_error,
    ],
    ids=["http-500", "not-json", "wrong-embedding-size", "old-model-service", "unreachable"],
)
def test_model_service_failures_raise_recognition_error(db_session: Session, handler):
    with pytest.raises(RecognitionError):
        recognizer(handler).recognize(b"jpeg-bytes", db_session)
