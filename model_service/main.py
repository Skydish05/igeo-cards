import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, UploadFile
from PIL import UnidentifiedImageError
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from model_service.embedder import Embedder, SiglipImageEmbedder, model_key, prepare_image


class Settings(BaseSettings):
    # protected_namespaces=() because pydantic reserves the "model_" prefix,
    # which would otherwise warn on model_id.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", protected_namespaces=())

    # Apache-2.0 on the Hub. openai/clip-* has no license tag and its model card
    # puts deployed use out of scope, which rules it out for a deployed app.
    model_id: str = "google/siglip2-base-patch16-224"
    # A Hub commit, not "main": a new upload to the model repo can't change the
    # weights under a running deploy. Word and photo embeddings only match when
    # they come from identical weights, so the revision is part of the model's
    # identity (model_key) and changing it makes embed_words re-embed every word.
    model_revision: str = "75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2"

    @property
    def model_key(self) -> str:
        return model_key(self.model_id, self.model_revision)


class EmbedResponse(BaseModel):
    # L2-normalized, so the API's cosine search and SigLIP's score agree.
    embedding: list[float]
    # The API only compares against words embedded by this same model.
    model_id: str
    # SigLIP's score is sigmoid(logit_scale * cos + logit_bias). Sent with every
    # embedding so the API never hard-codes constants that belong to the model.
    logit_scale: float
    logit_bias: float
    # Measured here, not by the caller, so it excludes network and S3 time.
    latency_ms: float


def build_embedder() -> Embedder:
    settings = Settings()
    return SiglipImageEmbedder(settings.model_id, settings.model_revision)


def create_app(embedder_factory: Callable[[], Embedder] = build_embedder) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Load once at startup so a slow or broken model fails the container on
        # boot instead of on a user's first request.
        app.state.embedder = embedder_factory()
        yield

    app = FastAPI(title="Igeo Cards model service", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # A plain `def` (not async) so FastAPI runs it in a worker thread and the
    # CPU-bound inference doesn't block the event loop.
    # Only the embedding: matching it against words happens in Postgres
    # (app/services/recognizer.py), so the vocabulary can grow without
    # restarting or even touching this service.
    @app.post("/embed/image")
    def embed_image(request: Request, file: UploadFile) -> EmbedResponse:
        embedder: Embedder = request.app.state.embedder
        start = time.perf_counter()
        try:
            image = prepare_image(file.file.read())
        except (UnidentifiedImageError, OSError) as exc:
            raise HTTPException(status_code=400, detail="File is not a readable image") from exc
        embedding = embedder.embed(image)
        return EmbedResponse(
            embedding=embedding,
            model_id=embedder.model_id,
            logit_scale=embedder.logit_scale,
            logit_bias=embedder.logit_bias,
            latency_ms=(time.perf_counter() - start) * 1000,
        )

    return app


app = create_app()
