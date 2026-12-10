"""Give every verified word a SigLIP 2 text embedding, so recognition can search it.

    python -m model_service.embed_words
    docker compose -f infra/docker-compose.yml run --rm embed_words

A one-off job instead of part of the model server: the text half of SigLIP is
only needed when the vocabulary changes, so the server (which runs all day) can
load just the image half. Run it after `python -m app.seed_words` adds words and
after an admin approves a Gemini word. It only embeds rows that are missing a
vector or have one from another model, so running it again is cheap, and changing
MODEL_ID or MODEL_REVISION re-embeds everything.

Plain psycopg and SQL instead of the app's SQLAlchemy models: this runs in the
model service image, which doesn't ship the app package.
"""

from collections.abc import Callable, Sequence
from typing import Protocol

import psycopg
from pydantic_settings import SettingsConfigDict

from model_service.embedder import model_key
from model_service.main import Settings

# SigLIP was trained on captions, so a sentence scores better than a bare noun.
# This is the template transformers' zero-shot pipeline uses for SigLIP.
PROMPT_TEMPLATE = "This is a photo of {}."

# Small batches keep the job's peak memory low; the old model service encoded
# all ~300 labels at once at startup, which was its biggest memory spike.
BATCH_SIZE = 32


class TextEncoder(Protocol):
    model_id: str

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        """One L2-normalized embedding per text, in order."""
        ...


class SiglipTextEncoder:
    """SigLIP 2's text tower alone, without loading the image weights."""

    def __init__(self, model_id: str, revision: str) -> None:
        # Imported here like in embedder.py, so tests and CI don't need torch.
        import torch
        from transformers import AutoTokenizer, SiglipTextModel

        self._torch = torch
        self.model_id = model_key(model_id, revision)
        self.tokenizer = AutoTokenizer.from_pretrained(model_id, revision=revision)
        # transformers lists the checkpoint's image weights as UNEXPECTED while
        # loading: that's this class skipping the image half, as intended.
        self.model = SiglipTextModel.from_pretrained(model_id, revision=revision).eval()

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        torch = self._torch
        with torch.inference_mode():
            # SigLIP was trained with text padded to 64 tokens; other padding
            # lengths change the embeddings and hurt accuracy.
            inputs = self.tokenizer(
                list(texts), padding="max_length", max_length=64, return_tensors="pt"
            )
            embeds = self.model(**inputs).pooler_output
            # Normalized once here, so cosine distance in pgvector and the
            # model's own dot-product score agree.
            embeds = embeds / embeds.norm(dim=-1, keepdim=True)
        return embeds.tolist()


class JobSettings(Settings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", protected_namespaces=())

    # The same variable the API reads; only this job needs it, the server doesn't.
    database_url: str = "postgresql://igeo:igeo@localhost:5432/igeo"


def psycopg_url(database_url: str) -> str:
    # The API's URL names SQLAlchemy's driver ("postgresql+psycopg://"); plain
    # psycopg only understands "postgresql://". Accepting both lets the job share
    # the API's .env.
    return database_url.replace("postgresql+psycopg://", "postgresql://", 1)


def embed_missing_words(
    conn: psycopg.Connection,
    model_id: str,
    load_encoder: Callable[[], TextEncoder],
    batch_size: int = BATCH_SIZE,
) -> int:
    """Embed verified words with no vector, or a vector from another model.

    Returns how many words were embedded. The encoder is loaded only if there is
    work, so a run with nothing to do skips loading the model. Each batch
    is its own transaction, so a crash keeps the finished batches and the next
    run picks up the rest.
    """
    rows = conn.execute(
        "SELECT id, label_en FROM words"
        " WHERE status = 'verified'"
        " AND (embedding IS NULL OR embedding_model IS DISTINCT FROM %s)"
        " ORDER BY id",
        (model_id,),
    ).fetchall()
    if not rows:
        return 0

    encoder = load_encoder()
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        vectors = encoder.encode([PROMPT_TEMPLATE.format(label) for _, label in batch])
        with conn.transaction(), conn.cursor() as cur:
            # psycopg sends a list of floats as double precision[], which
            # Postgres casts to vector; the vector(768) column rejects any other size.
            cur.executemany(
                "UPDATE words SET embedding = %s::vector, embedding_model = %s WHERE id = %s",
                [
                    (vector, model_id, word_id)
                    for (word_id, _), vector in zip(batch, vectors, strict=True)
                ],
            )
        print(f"embed_words: {min(start + batch_size, len(rows))}/{len(rows)}", flush=True)
    return len(rows)


def main() -> None:
    settings = JobSettings()
    # autocommit, so each `conn.transaction()` block above commits on its own.
    with psycopg.connect(psycopg_url(settings.database_url), autocommit=True) as conn:
        count = embed_missing_words(
            conn,
            settings.model_key,
            lambda: SiglipTextEncoder(settings.model_id, settings.model_revision),
        )
    print(f"embed_words: embedded {count} words with {settings.model_key}")


if __name__ == "__main__":
    main()
