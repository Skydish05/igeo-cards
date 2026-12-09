"""HTTP client for model_service's POST /classify.

No VLM fallback yet (PLAN.md days 9-10). Until then, a top score below
RECOGNITION_MIN_SCORE makes the API ask the user to pick from the top guesses
instead of making a card (see routers/cards.py).
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

import httpx2
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Word, WordStatus

# Classification on a 2-vCPU box is about 30x faster than this (see
# eval/results/bench_2vcpu.md); the slack covers a cold or busy model container.
# The short connect timeout makes "container is down" fail fast.
TIMEOUT = httpx2.Timeout(10.0, connect=2.0)

# How many guesses the "Is it one of these?" picker shows. Phase 3 raises the
# search to 10 when Gemini gets the nearest words as candidates.
TOP_K = 3


def sigmoid(x: float) -> float:
    # Split by sign so exp() never overflows on a large logit.
    if x >= 0:
        return 1 / (1 + math.exp(-x))
    z = math.exp(x)
    return z / (1 + z)


def rank_words(
    db: Session,
    embedding: Sequence[float],
    model_id: str,
    logit_scale: float,
    logit_bias: float,
    k: int = TOP_K,
) -> list[tuple[str, float]]:
    """The k verified words closest to an image embedding, as (label_en, score), best first.

    The score is SigLIP's own: sigmoid(logit_scale * cos + logit_bias), the same
    number the old /classify returned, so RECOGNITION_MIN_SCORE keeps its meaning.
    Only words embedded by the same model count: vectors from two models aren't
    comparable. An empty list means no word has an embedding for this model yet.
    """
    # Cosine distance rather than inner product: the stored vectors are
    # normalized, so both rank the same, but cosine stays right even if a vector
    # ever isn't. An exact scan: a few thousand rows need no index (see models.py).
    distance = Word.embedding.cosine_distance(embedding)
    rows = db.execute(
        select(Word.label_en, distance)
        .where(
            Word.status == WordStatus.VERIFIED,
            Word.embedding_model == model_id,
            Word.embedding.is_not(None),
        )
        .order_by(distance)
        .limit(k)
    ).all()
    return [(label, sigmoid(logit_scale * (1 - dist) + logit_bias)) for label, dist in rows]


# Copied from model_service's response model rather than imported: the services
# deploy separately, and the API image doesn't ship model_service's code.
class _LabelScore(BaseModel):
    label_en: str
    score: float


class _ClassifyResponse(BaseModel):
    predictions: list[_LabelScore] = Field(min_length=1)
    model_id: str
    latency_ms: float


@dataclass(frozen=True)
class Recognition:
    label_en: str
    confidence: float
    model_id: str
    latency_ms: int
    # All returned guesses as (label_en, score), best first, including the top
    # one. Shown to the user as "Is it one of these?" when the top score is low.
    candidates: tuple[tuple[str, float], ...] = ()


class RecognitionError(Exception):
    """The model service failed or replied with something unusable. Maps to a 502."""


class Recognizer:
    def __init__(self, base_url: str, client: httpx2.Client | None = None) -> None:
        # One long-lived client so requests reuse connections to the model service.
        self._client = client or httpx2.Client(base_url=base_url, timeout=TIMEOUT)

    def recognize(self, jpeg: bytes) -> Recognition:
        try:
            response = self._client.post(
                "/classify", files={"file": ("photo.jpg", jpeg, "image/jpeg")}
            )
            response.raise_for_status()
            body = _ClassifyResponse.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as exc:
            raise RecognitionError(f"model service call failed: {exc}") from exc
        top = body.predictions[0]  # model_service returns them best first
        return Recognition(
            label_en=top.label_en,
            confidence=top.score,
            model_id=body.model_id,
            latency_ms=round(body.latency_ms),
            candidates=tuple((p.label_en, p.score) for p in body.predictions),
        )
