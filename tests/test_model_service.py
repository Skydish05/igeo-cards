import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from model_service.embedder import prepare_image
from model_service.main import create_app

EMBEDDING = [0.6, 0.8, 0.0]


class FakeEmbedder:
    """Stands in for SiglipImageEmbedder so tests never download model weights."""

    model_id = "fake/model"
    logit_scale = 112.5
    logit_bias = -16.75

    def __init__(self) -> None:
        self.sizes: list[tuple[int, int]] = []

    def embed(self, image: Image.Image) -> list[float]:
        self.sizes.append(image.size)
        return EMBEDDING


def image_bytes(size=(32, 16), fmt="PNG", exif=None) -> bytes:
    buf = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    Image.new("RGB", size, "red").save(buf, format=fmt, **kwargs)
    return buf.getvalue()


@pytest.fixture
def fake():
    return FakeEmbedder()


@pytest.fixture
def client(fake):
    # `with` runs the lifespan, which is where the embedder gets loaded.
    with TestClient(create_app(embedder_factory=lambda: fake)) as c:
        yield c


def test_prepare_image_applies_exif_rotation():
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90° clockwise, as phones write it

    image = prepare_image(image_bytes(size=(32, 16), fmt="JPEG", exif=exif))

    assert image.size == (16, 32)
    assert image.mode == "RGB"


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_embed_image_returns_the_embedding_and_scoring_constants(client, fake):
    response = client.post("/embed/image", files={"file": ("cup.png", image_bytes(), "image/png")})

    assert response.status_code == 200
    body = response.json()
    assert body["embedding"] == EMBEDDING
    assert (body["model_id"], body["logit_scale"], body["logit_bias"]) == (
        "fake/model",
        112.5,
        -16.75,
    )
    assert body["latency_ms"] >= 0
    assert fake.sizes == [(32, 16)]


def test_embed_image_rejects_non_image(client, fake):
    response = client.post("/embed/image", files={"file": ("notes.txt", b"hello", "text/plain")})

    assert response.status_code == 400
    assert fake.sizes == []


def test_classify_is_gone(client):
    # Replaced by /embed/image in phase 1; ranking happens in the API's database.
    response = client.post("/classify", files={"file": ("cup.png", image_bytes(), "image/png")})

    assert response.status_code == 404


def test_model_revision_is_a_pinned_commit():
    from model_service.main import Settings

    settings = Settings(_env_file=None)
    # A 40-character Hub commit, never a branch name like "main" that moves.
    assert len(settings.model_revision) == 40
    assert int(settings.model_revision, 16) >= 0
    assert settings.model_key == f"{settings.model_id}@{settings.model_revision}"


def test_build_embedder_loads_the_pinned_revision(monkeypatch):
    import model_service.main as main

    calls = []
    monkeypatch.setattr(main, "SiglipImageEmbedder", lambda *args: calls.append(args))
    monkeypatch.setenv("MODEL_REVISION", "a" * 40)

    main.build_embedder()

    assert calls == [("google/siglip2-base-patch16-224", "a" * 40)]
