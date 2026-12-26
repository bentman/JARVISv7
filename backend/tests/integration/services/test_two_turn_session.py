from __future__ import annotations

from pathlib import Path

import numpy as np
from backend.app.artifacts.storage import read_session_artifact
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.runtimes.llm.base import LLMBase
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.tts.base import TTSBase


class FakeSTT(STTBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return "unused"

    def is_available(self) -> bool:
        return True


class FakeTTS(TTSBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))

    def synthesize(self, text: str) -> np.ndarray:
        return np.array([], dtype=np.float32)

    def sample_rate(self) -> int:
        return 24000

    def is_available(self) -> bool:
        return False


class SequencedLLM(LLMBase):
    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.prompts: list[str] = []

    def generate(self, prompt: str, **kwargs: object) -> str:
        self.prompts.append(prompt)
        return self.responses.pop(0)

    def is_available(self) -> bool:
        return True

    def runtime_name(self) -> str:
        return "fake"


def _engine(tmp_path, llm: SequencedLLM) -> tuple[TurnEngine, SessionManager]:
    manager = SessionManager(session_id="session-1", turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")
    engine = TurnEngine(
        stt=FakeSTT(),
        tts=FakeTTS(),
        llm=llm,
        session_manager=manager,
    )
    return engine, manager


def test_session_close_writes_session_artifact(tmp_path):
    engine, manager = _engine(tmp_path, SequencedLLM(["first response", "second response"]))
    first = engine.run_text_turn("first")
    second = engine.run_text_turn("second")

    session_path = manager.close_session()
    session_artifact = read_session_artifact("session-1", tmp_path / "sessions")

    assert session_path == tmp_path / "sessions" / "session-1" / "session.json"
    assert session_artifact is not None
    assert session_artifact.turn_ids == [first.turn_id, second.turn_id]
    assert session_artifact.final_state == "IDLE"
