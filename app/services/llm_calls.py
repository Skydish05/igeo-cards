"""Record every Gemini call in llm_calls (CLAUDE.md rule 10)."""

import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models import LlmCall, LlmPurpose
from app.services.card_generator import LLMClient, LLMError, LLMReply, Message


@dataclass(frozen=True)
class CallRecord:
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    ok: bool


class RecordingClient:
    """Wraps an LLMClient and remembers every call it makes, failed ones included.

    The calls are saved afterwards by the caller (save_calls). Writing to the
    database here isn't possible: complete() runs on the event loop, while the
    request's session belongs to the route's worker thread.
    """

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.model = inner.model
        self.calls: list[CallRecord] = []

    async def complete(
        self,
        messages: list[Message],
        *,
        image: bytes | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMReply:
        # Passed on only when set, so a text-only inner client needn't accept them.
        extra: dict[str, Any] = {}
        if image is not None:
            extra["image"] = image
        if json_schema is not None:
            extra["json_schema"] = json_schema
        start = time.perf_counter()
        try:
            reply = await self._inner.complete(messages, **extra)
        except LLMError:
            # A failed request may still have been billed (a timeout after the
            # model started), and failures are what the reliability numbers need.
            self.calls.append(CallRecord(self.model, None, None, _ms_since(start), ok=False))
            raise
        self.calls.append(
            CallRecord(
                self.model, reply.input_tokens, reply.output_tokens, _ms_since(start), ok=True
            )
        )
        return reply


def save_calls(
    db: Session, calls: list[CallRecord], purpose: LlmPurpose, user_id: int | None
) -> None:
    """Add the calls to the session; the caller commits."""
    db.add_all(
        LlmCall(
            user_id=user_id,
            purpose=purpose,
            model=call.model,
            input_tokens=call.input_tokens,
            output_tokens=call.output_tokens,
            latency_ms=call.latency_ms,
            ok=call.ok,
        )
        for call in calls
    )


def _ms_since(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)
