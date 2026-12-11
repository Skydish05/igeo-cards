"""Google Gemini implementation of card_generator's LLMClient."""

from typing import Any

import httpx2
from google import genai
from google.genai import errors, types

from app.services.card_generator import LLMError, LLMReply, Message

# A one-sentence reply is quick; this bounds how long a stuck call holds the request.
TIMEOUT_MS = 20_000
# The SDK never retries unless asked. 3 attempts (with its exponential backoff)
# rides out a brief 429/5xx without making a user wait through a long outage.
RETRY = types.HttpRetryOptions(attempts=3)


class GeminiClient:
    def __init__(self, api_key: str, model: str, client: Any = None) -> None:
        # `client` lets tests pass a fake instead of the real SDK client.
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=TIMEOUT_MS, retry_options=RETRY),
        )
        self.model = model

    async def complete(
        self,
        messages: list[Message],
        *,
        image: bytes | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMReply:
        # Gemini takes the system prompt as a config field, not as a message, and
        # calls the assistant role "model".
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        contents = [
            types.Content(
                role="model" if m["role"] == "assistant" else "user",
                parts=[types.Part(text=m["content"])],
            )
            for m in messages
            if m["role"] != "system"
        ]
        if image is not None:
            # Into the first user turn, ahead of its text: on a validation retry
            # the conversation grows, and the photo must stay with the question.
            first_user = next(c for c in contents if c.role == "user")
            first_user.parts.insert(0, types.Part.from_bytes(data=image, mime_type="image/jpeg"))
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            # JSON mode: the model can't wrap the reply in markdown fences or prose,
            # which removes the most common reason for a validation retry.
            # The callers still validate the content themselves.
            response_mime_type="application/json",
            # Structured output: decoding is constrained to the schema, so a
            # reply with a missing field or a made-up answer type can't happen.
            response_json_schema=json_schema,
            # Low resolution bills a photo at about 280 tokens instead of about
            # 1120 (docs/ARCHITECTURE.md 3.1); naming an everyday object doesn't
            # need the detail. The eval compares both. Text-only calls skip it.
            media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if image else None,
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        except (errors.APIError, httpx2.HTTPError) as exc:
            raise LLMError(f"Gemini request failed: {exc}") from exc
        usage = response.usage_metadata
        return LLMReply(
            # .text is None when the reply was blocked or empty; "" fails
            # validation and goes through card_generator's normal retry path.
            text=response.text or "",
            input_tokens=usage.prompt_token_count if usage else None,
            output_tokens=usage.candidates_token_count if usage else None,
        )
