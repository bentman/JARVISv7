from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Literal

Authority = Literal["application", "session", "memory", "retrieval", "tool", "user", "output"]
ContentType = Literal["instruction", "context", "tool_result", "user_input", "contract"]


@dataclass(frozen=True, slots=True)
class PromptSegment:
    authority: Authority
    content_type: ContentType
    trusted: bool
    text: str


@dataclass(frozen=True, slots=True)
class PromptEnvelope:
    segments: tuple[PromptSegment, ...]
    history: tuple[dict[str, str], ...] = field(default_factory=tuple)
    generation: dict[str, object] = field(default_factory=dict)

    def with_segment(self, segment: PromptSegment) -> PromptEnvelope:
        return PromptEnvelope(
            segments=(*self.segments, segment),
            history=self.history,
            generation=dict(self.generation),
        )


def fit_history(envelope: PromptEnvelope, llm: Any, reserve: int) -> PromptEnvelope:
    """Drop the oldest exchanges until the prompt leaves room for `reserve` more tokens."""
    while envelope.history and llm.prompt_token_bound(envelope) + reserve > llm.context_window():
        envelope = replace(envelope, history=envelope.history[2:])
    return envelope
