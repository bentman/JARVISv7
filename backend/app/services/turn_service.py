from __future__ import annotations

import numpy as np
from backend.app.conversation.engine import TurnEngine, TurnResult


def run_voice_turn(
    audio: np.ndarray,
    sample_rate: int,
    *,
    engine: TurnEngine,
) -> TurnResult:
    return engine.run_voice_turn(audio, sample_rate)


def run_text_turn(
    text: str,
    *,
    engine: TurnEngine,
    origin: str = "api",
    enable_thinking: bool = False,
    web_search: bool = True,
) -> TurnResult:
    if not text.strip():
        raise ValueError("text must be non-empty")
    return engine.run_text_turn(text, origin=origin, enable_thinking=enable_thinking, web_search=web_search)
