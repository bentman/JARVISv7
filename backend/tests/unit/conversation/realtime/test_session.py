from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from backend.app.conversation.engine import TurnResult
from backend.app.conversation.realtime.session import RealtimeConversationSession
from backend.app.conversation.states import ConversationState
from backend.app.services.session_service import SessionService
from backend.tests.unit.services.test_session_service import _service


class _FakeEngine:
    """Answers one voice turn while reporting its phases, and notes the status shown for each."""

    def __init__(self, service: SessionService, transcript: str = "hello") -> None:
        self.service = service
        self.transcript = transcript
        self.heard: list[tuple[list[float], int]] = []
        self.runtime_contexts: list[dict[str, object] | None] = []
        self.shown: list[str] = []
        self.phase_observer: Callable[[ConversationState], None] | None = None

    def run_voice_turn(
        self, audio: np.ndarray, sample_rate: int, *, turn_runtime_context: dict[str, object] | None = None,
    ) -> TurnResult:
        assert self.phase_observer is not None
        self.shown.append(self.service.status().state)
        self.heard.append((audio.tolist(), sample_rate))
        self.runtime_contexts.append(turn_runtime_context)
        if not self.transcript:
            return TurnResult(
                turn_id="turn-1", session_id="session-1", transcript="", response_text=None,
                final_state=ConversationState.FAILED, failure_reason="STT returned empty transcript", failure_phase="stt",
            )
        for state in (ConversationState.REASONING, ConversationState.RESPONDING, ConversationState.SPEAKING):
            self.phase_observer(state)
            self.shown.append(self.service.status().state)
        return TurnResult(
            turn_id="turn-1", session_id="session-1", transcript=self.transcript, response_text="response",
            final_state=ConversationState.IDLE,
        )


def _session(tmp_path: Path, transcript: str = "hello") -> tuple[RealtimeConversationSession, SessionService, _FakeEngine]:
    service = _service(tmp_path)
    engine = _FakeEngine(service, transcript)
    return RealtimeConversationSession(session_service=service, engine_provider=lambda: engine), service, engine  # type: ignore[return-value, arg-type]


def _no_capture() -> tuple[np.ndarray, int]:
    raise AssertionError("the wake recording is already complete; the microphone must not be reopened")


def test_push_to_talk_records_then_shows_each_phase_until_idle(tmp_path: Path) -> None:
    session, service, engine = _session(tmp_path)

    session.run_voice_invocation(source="ptt", audio_capture=lambda: (np.ones(3, dtype=np.float32), 16000))

    assert engine.heard == [([1.0, 1.0, 1.0], 16000)]
    assert engine.shown == ["TRANSCRIBING", "REASONING", "RESPONDING", "SPEAKING"]
    assert engine.phase_observer is None, "the engine is handed back as it was"
    status = service.status()
    assert (status.state, status.last_transcript, status.failure_reason) == ("IDLE", "hello", None)
    assert status.voice_capture_diagnostics is not None
    captured = status.voice_capture_diagnostics
    assert (captured["reason"], captured["audio_frames"], captured["peak"]) == ("capture-complete", 3, 1.0)
    assert captured["duration_s"] == 3 / 16000


def test_a_wake_recording_is_used_as_is_with_its_diagnostics(tmp_path: Path) -> None:
    session, service, engine = _session(tmp_path)
    diagnostics: dict[str, object] = {"reason": "silence", "chunks": 7, "speech_chunks": 4}

    session.run_voice_invocation(
        source="wake", audio=np.arange(3, dtype=np.float32), sample_rate=16000,
        audio_capture=_no_capture, capture_diagnostics=diagnostics,
    )

    assert engine.heard == [([0.0, 1.0, 2.0], 16000)]
    assert engine.runtime_contexts == [{"invocation_source": "wake", "wake_capture_diagnostics": diagnostics}]
    assert service.status().voice_capture_diagnostics == {"source": "wake", "stage": "segment", **diagnostics}


@pytest.mark.parametrize(
    ("source", "state", "reason"),
    [("wake", "FAILED", "No speech detected after wake"), ("barge_in", "IDLE", None), ("ptt", "FAILED", "STT returned empty transcript")],
)
def test_hearing_no_words_is_a_failure_unless_it_was_a_false_interruption(tmp_path: Path, source, state, reason) -> None:
    session, service, _ = _session(tmp_path, transcript="")

    result = session.run_voice_invocation(source=source, audio_capture=lambda: (np.ones(8, dtype=np.float32), 16000))

    assert (result.final_state.value, result.failure_reason) == (state, reason)
    assert (service.status().state, service.status().failure_reason) == (state, reason)


def test_a_microphone_failure_is_shown_as_the_reason(tmp_path: Path) -> None:
    session, service, engine = _session(tmp_path)

    def broken_microphone() -> tuple[np.ndarray, int]:
        raise RuntimeError("microphone unavailable")

    with pytest.raises(RuntimeError, match="microphone unavailable"):
        session.run_voice_invocation(source="ptt", audio_capture=broken_microphone)

    assert engine.heard == []
    assert (service.status().state, service.status().failure_reason) == ("FAILED", "microphone unavailable")
