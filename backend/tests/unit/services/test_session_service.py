from __future__ import annotations

from pathlib import Path

import numpy as np
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.services.session_service import SessionService


class _FakeSTT:
    device = "cpu"
    model_path = Path("models/stt/fake")

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return "hello"

    def is_available(self) -> bool:
        return True


class _FakeTTS:
    device = "cpu"
    model_path = Path("models/tts/fake")

    def synthesize(self, text: str) -> np.ndarray:
        return np.zeros(1, dtype=np.float32)

    def sample_rate(self) -> int:
        return 16000

    def is_available(self) -> bool:
        return False


class _FakeLLM:
    def runtime_name(self) -> str:
        return "fake-llm"

    def is_available(self) -> bool:
        return True

    def generate(self, prompt: str, **kwargs: object) -> str:
        return f"response to {prompt}"

    def generate_envelope(self, envelope, **kwargs: object) -> str:
        return self.generate(str(envelope), **kwargs)


def _engine(manager: SessionManager) -> TurnEngine:
    return TurnEngine(
        stt=_FakeSTT(),  # type: ignore[arg-type]
        tts=_FakeTTS(),  # type: ignore[arg-type]
        llm=_FakeLLM(),  # type: ignore[arg-type]
        session_manager=manager,
    )


def _service(tmp_path: Path) -> SessionService:
    manager = SessionManager(turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")

    def factory(new_manager: SessionManager) -> TurnEngine:
        new_manager.turns_base_dir = tmp_path / "turns"
        new_manager.sessions_base_dir = tmp_path / "sessions"
        return _engine(new_manager)

    return SessionService(session_manager=manager, engine=_engine(manager), engine_factory=factory)


def test_status_says_why_the_latest_turn_failed_or_went_silent(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.session_manager.record_turn_artifact(
        TurnArtifact(
            turn_id="turn-1",
            session_id=service.session_manager.session_id,
            input_modality="voice",
            final_state="FAILED",
            failure_reason="llm failed",
            failure_phase="llm",
            tts_degraded=True,
            tts_degraded_reason="TTS runtime is unavailable",
        )
    )

    latest = service.status().latest_turn

    assert latest is not None
    assert (latest.turn_id, latest.final_state) == ("turn-1", "FAILED")
    assert (latest.failure_reason, latest.failure_phase) == ("llm failed", "llm")
    assert latest.degraded_reason == "TTS runtime is unavailable"


def test_pre_engine_voice_failure_uses_live_status_without_latest_turn(tmp_path: Path) -> None:
    service = _service(tmp_path)

    service.begin_voice_invocation("ptt")
    service.record_voice_capture_diagnostics(
        source="ptt",
        stage="segment",
        diagnostics={"reason": "no-speech", "speech_started": False},
    )
    status = service.fail_voice_invocation("voice capture did not produce speech")

    assert status.state == "FAILED"
    assert status.failure_reason == "voice capture did not produce speech"
    assert status.invocation_source == "ptt"
    assert status.latest_turn is None
    assert status.voice_capture_diagnostics is not None
    assert status.voice_capture_diagnostics["speech_started"] is False
    assert status.failure_phase == "capture"
    event = service.session_manager.timeline.events[-1]
    assert (event.event_type, event.source) == ("voice_invocation_failed", "ptt")
    assert event.metadata["reason"] == "voice capture did not produce speech"
    assert event.metadata["failure_phase"] == "capture"
    assert event.metadata["capture_diagnostics"]["reason"] == "no-speech"
