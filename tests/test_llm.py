from types import SimpleNamespace

import pytest
from google.genai import errors, types

from app.services.card_generator import LLMError, LLMReply, Message
from app.services.llm import GeminiClient

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeModels:
    """Stands in for the SDK's client.aio.models and records each request."""

    def __init__(
        self,
        text: str | None = "{}",
        error: Exception | None = None,
        usage: SimpleNamespace | None = None,
    ) -> None:
        self.text, self.error, self.usage = text, error, usage
        self.requests: list[dict] = []

    async def generate_content(self, **kwargs) -> SimpleNamespace:
        self.requests.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(text=self.text, usage_metadata=self.usage)


def gemini(models: FakeModels) -> GeminiClient:
    return GeminiClient(
        "unused", "test-model", client=SimpleNamespace(aio=SimpleNamespace(models=models))
    )


MESSAGES: list[Message] = [
    {"role": "system", "content": "be a flashcard writer"},
    {"role": "user", "content": "Korean word: 컵"},
    {"role": "assistant", "content": "bad reply"},
    {"role": "user", "content": "fix it"},
]


async def test_messages_are_mapped_to_gemini_roles_and_config():
    models = FakeModels(text='{"example": "컵이 있어요."}')

    reply = await gemini(models).complete(MESSAGES)

    assert reply.text == '{"example": "컵이 있어요."}'
    request = models.requests[0]
    assert request["model"] == "test-model"
    assert request["config"].system_instruction == "be a flashcard writer"
    assert request["config"].response_mime_type == "application/json"
    # The system prompt is config, not a turn; "assistant" becomes "model".
    assert [(c.role, c.parts[0].text) for c in request["contents"]] == [
        ("user", "Korean word: 컵"),
        ("model", "bad reply"),
        ("user", "fix it"),
    ]


async def test_reply_carries_the_token_counts_gemini_reports():
    usage = SimpleNamespace(prompt_token_count=212, candidates_token_count=18)

    reply = await gemini(FakeModels(text="{}", usage=usage)).complete(MESSAGES)

    assert reply == LLMReply(text="{}", input_tokens=212, output_tokens=18)


async def test_empty_or_blocked_reply_becomes_empty_text_without_usage():
    assert await gemini(FakeModels(text=None)).complete(MESSAGES) == LLMReply(text="")


async def test_api_error_becomes_llm_error():
    error = errors.ServerError(503, {"error": {"message": "overloaded", "status": "UNAVAILABLE"}})

    with pytest.raises(LLMError):
        await gemini(FakeModels(error=error)).complete(MESSAGES)


async def test_a_photo_goes_first_in_the_first_user_turn_at_low_resolution():
    models = FakeModels(text='{"answer": "unsure"}')
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

    await gemini(models).complete(MESSAGES, image=b"\xff\xd8jpeg", json_schema=schema)

    request = models.requests[0]
    first_user = request["contents"][0]
    assert first_user.role == "user"
    assert first_user.parts[0].inline_data.data == b"\xff\xd8jpeg"
    assert first_user.parts[0].inline_data.mime_type == "image/jpeg"
    assert first_user.parts[1].text == "Korean word: 컵"
    # Only once: the retry turns later in the conversation carry no copy.
    assert sum(p.inline_data is not None for c in request["contents"] for p in c.parts) == 1
    config = request["config"]
    assert config.media_resolution == types.MediaResolution.MEDIA_RESOLUTION_LOW
    assert config.response_json_schema == schema


async def test_text_only_calls_set_no_media_resolution_or_schema():
    models = FakeModels(text='{"example": "컵이 있어요."}')

    await gemini(models).complete(MESSAGES)

    config = models.requests[0]["config"]
    assert (config.media_resolution, config.response_json_schema) == (None, None)
