"""SigLIP 2's image tower: turns a photo into a normalized embedding.

The model service only embeds images; matching against words happens in Postgres
with pgvector (app/services/recognizer.py), where the words' text embeddings live
(written by model_service/embed_words.py). Most of SigLIP's weights are in the
text tower, which is never needed to serve a photo, so the server doesn't load it.
"""

import io
import math
from typing import Protocol

from PIL import Image, ImageOps


def prepare_image(data: bytes) -> Image.Image:
    """Decode upload bytes into an upright RGB image.

    Phone cameras store rotation in EXIF instead of rotating pixels; without
    exif_transpose the model would see many photos sideways.
    Raises PIL.UnidentifiedImageError / OSError for non-images.
    """
    image = Image.open(io.BytesIO(data))
    image.load()
    return ImageOps.exif_transpose(image).convert("RGB")


class Embedder(Protocol):
    """What main.py and bench.py depend on, so tests can swap in a fake model."""

    model_id: str
    # SigLIP's learned temperature (already exponentiated) and bias. The API
    # turns cosine similarity into the model's score with
    # sigmoid(logit_scale * cos + logit_bias), so it needs both.
    logit_scale: float
    logit_bias: float

    def embed(self, image: Image.Image) -> list[float]:
        """The image's L2-normalized embedding."""
        ...


def model_key(model_id: str, revision: str) -> str:
    """The identity stored with every embedding: the model and its exact weights."""
    return f"{model_id}@{revision}"


class SiglipImageEmbedder:
    def __init__(self, model_id: str, revision: str) -> None:
        # Imported here so the API, tests and CI can import this module without
        # installing torch (hundreds of MB).
        import torch
        from safetensors import safe_open
        from transformers import AutoImageProcessor, SiglipVisionModel
        from transformers.utils import cached_file

        self._torch = torch
        # Reported with every embedding; the API only compares it with words
        # embedded under the same key.
        self.model_id = model_key(model_id, revision)
        self.processor = AutoImageProcessor.from_pretrained(model_id, revision=revision)
        # transformers lists the checkpoint's text weights as UNEXPECTED while
        # loading: that's this class skipping the text half, as intended.
        self.model = SiglipVisionModel.from_pretrained(model_id, revision=revision).eval()

        # The scale and bias belong to the joint model, not the image tower, so
        # SiglipVisionModel doesn't load them. Reading two numbers straight from
        # the weights file (already downloaded above) avoids loading the text half.
        weights_file = cached_file(model_id, "model.safetensors", revision=revision)
        with safe_open(weights_file, "pt") as weights:
            # Stored as a log, like CLIP's temperature; the model uses exp() of it.
            self.logit_scale = math.exp(weights.get_tensor("logit_scale").item())
            self.logit_bias = weights.get_tensor("logit_bias").item()

    def embed(self, image: Image.Image) -> list[float]:
        torch = self._torch
        with torch.inference_mode():
            inputs = self.processor(images=image, return_tensors="pt")
            # pooler_output is the same embedding SiglipModel.get_image_features
            # returns (checked: identical on the bench photos).
            embedding = self.model(**inputs).pooler_output[0]
            embedding = embedding / embedding.norm()
        return embedding.tolist()
