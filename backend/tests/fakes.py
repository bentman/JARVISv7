"""Shared minimal runtime stubs for tests that inject non-hardware dependencies."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from backend.app.runtimes.llm.base import LLMBase
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.tts.base import TTSBase


class StubSTT(STTBase):
    def __init__(
        self,
        transcript: str = "hello world",
        error: Exception | None = None,
        *,
        available: bool = True,
    ) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))
        self.transcript = transcript
        self.error = error
        self.available = available

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        if self.error is not None:
            raise self.error
        return self.transcript

    def is_available(self) -> bool:
        return self.available


class StubTTS(TTSBase):
    def __init__(self, *, available: bool = True, error: Exception | None = None) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))
        self.available = available
        self.error = error
        self.synthesized_texts: list[str] = []

    def synthesize(self, text: str) -> np.ndarray:
        self.synthesized_texts.append(text)
        if self.error is not None:
            raise self.error
        return np.array([0.0, 0.1, -0.1], dtype=np.float32)

    def sample_rate(self) -> int:
        return 24000

    def is_available(self) -> bool:
        return self.available


class StubLLM(LLMBase):
    def __init__(
        self,
        response: str = "ready",
        *,
        name: str = "fake",
        responses: list[str] | None = None,
        error: Exception | None = None,
        available: bool = True,
        **details: object,
    ) -> None:
        self.name = name
        self.response = response
        self.responses = list(responses) if responses is not None else None
        self.error = error
        self.available = available
        self.prompts: list[str] = []
        for key, value in details.items():
            setattr(self, key, value)

    def generate(self, prompt: str, **kwargs: object) -> str:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        if getattr(self, "answers", True) is False:
            raise RuntimeError("the model stopped")
        if self.responses is not None:
            return self.responses.pop(0)
        return self.response

    def is_available(self) -> bool:
        return self.available

    def runtime_name(self) -> str:
        return self.name


def make_sidecar_stub(on_start: Callable[[Any], Any]) -> type:
    class _StubSidecar:
        def start(self, resolution: Any) -> Any:
            return on_start(resolution)

        def stop(self) -> None:
            return None

        def status(self) -> None:
            return None

    return _StubSidecar
