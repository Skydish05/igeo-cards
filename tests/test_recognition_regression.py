"""The pgvector recognizer must rank photos exactly like the old /classify did.

Opt-in, because it needs the real SigLIP model and the local eval photos (which
stay out of git), and CI has neither:

    pip install -r model_service/requirements.txt
    pytest -m model

Runs the whole new path on a fresh test database: labels_ko.csv into `words`,
the embed_words job with the real text tower, the image tower on each photo, and
the API's pgvector search. Each photo's top 3 must match the labels /classify
returned (eval/results/classify_top3_before.json, saved by model_service.bench
before the switch), with scores within 0.1%.
"""

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.seed_words import sync_seed_words
from app.services.cache import load_vocabulary
from app.services.recognizer import rank_words
from model_service.embed_words import SiglipTextEncoder, embed_missing_words
from model_service.embedder import SiglipImageEmbedder, prepare_image
from model_service.main import Settings

pytestmark = pytest.mark.model

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "eval" / "results" / "classify_top3_before.json"
PHOTOS = REPO_ROOT / "eval" / "photos"
# float32 math in a different order (Postgres vs torch) moves scores by far less
# than this; a real ranking change moves them by orders of magnitude more.
SCORE_TOLERANCE = 1e-3


@pytest.fixture(scope="module")
def baseline() -> dict:
    return json.loads(BASELINE.read_text())


@pytest.fixture(scope="module")
def models(baseline: dict):
    settings = Settings()
    model_id, revision = settings.model_id, settings.model_revision
    # The baseline names the model only; it was made before the revision was
    # pinned, from the same Hub commit (unchanged since February 2025).
    if model_id != baseline["model"]:
        pytest.fail(
            f"The baseline was made with {baseline['model']}, but MODEL_ID is {model_id}.",
            pytrace=False,
        )
    try:
        # torch and transformers are imported here, when the model loads.
        return (
            SiglipImageEmbedder(model_id, revision),
            lambda: SiglipTextEncoder(model_id, revision),
        )
    except ImportError as exc:
        # Fail, not skip: this test only runs when asked for, so missing
        # dependencies are a setup mistake to report, not a reason to pass.
        pytest.fail(
            f"Needs the model dependencies: pip install -r model_service/requirements.txt ({exc})",
            pytrace=False,
        )


def test_pgvector_top3_matches_classify(db_session: Session, baseline: dict, models):
    image_embedder, load_text_encoder = models
    vocab = load_vocabulary(get_settings().vocab_path)
    assert len(vocab) == baseline["labels"], (
        f"The baseline ranked {baseline['labels']} labels but labels_ko.csv now has "
        f"{len(vocab)}, so the top 3 can legitimately differ and this baseline no longer applies."
    )
    missing = [name for name in baseline["photos"] if not (PHOTOS / name).exists()]
    if missing:
        pytest.fail(f"Missing eval photos in {PHOTOS}: {missing}", pytrace=False)

    sync_seed_words(db_session, vocab)
    # The job's per-batch transactions become savepoints inside the test's
    # rolled-back transaction, so nothing is left behind.
    conn = db_session.connection().connection.driver_connection
    embed_missing_words(conn, image_embedder.model_id, load_text_encoder)

    for name, expected in baseline["photos"].items():
        embedding = image_embedder.embed(prepare_image((PHOTOS / name).read_bytes()))
        ranked = rank_words(
            db_session,
            embedding,
            image_embedder.model_id,
            image_embedder.logit_scale,
            image_embedder.logit_bias,
            k=len(expected),
        )

        assert [label for label, _ in ranked] == [p["label_en"] for p in expected], name
        assert [score for _, score in ranked] == pytest.approx(
            [p["score"] for p in expected], rel=SCORE_TOLERANCE
        ), name
