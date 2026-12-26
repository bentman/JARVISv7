from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from backend.app.cognition.prompt_envelope import PromptEnvelope, PromptSegment


def assemble_prompt_envelope(transcript: str, *, history: Sequence[dict[str, str]] = ()) -> PromptEnvelope:
    """The conversation as it happened, the date, and the request."""
    segments = (
        PromptSegment("application", "instruction", True, f"Today's date is {date.today():%d %B %Y}."),
        PromptSegment("user", "user_input", False, transcript),
    )
    return PromptEnvelope(segments=segments, history=tuple(history))
