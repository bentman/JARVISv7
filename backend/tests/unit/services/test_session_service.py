from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from backend.app.artifacts.session_artifact import SessionArtifact
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.memory.curation import OperationStatus, StoreResult
from backend.app.personality.schema import (
    PersonalityExample,
    PersonalityProfile,
    PersonalityStyle,
    PersonalityTraits,
)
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
        personality=_personality(),
        session_manager=manager,
    )


def _personality(profile_id: str = "default", display_name: str = "Morgan") -> PersonalityProfile:
    return PersonalityProfile(
        profile_id=profile_id,
        display_name=display_name,
        description="Balanced assistant.",
        locale="en",
        system="Answer directly.",
        style=PersonalityStyle(
            max_words_default=120,
            structure="Answer first, then context.",
            do=("Lead with the answer.",),
            avoid=("Filler.",),
        ),
        traits=PersonalityTraits(warmth="medium", assertiveness="medium", detail="medium", humor="light"),
        examples=(PersonalityExample(user="Status?", assistant="Ready."),),
    )


def _service(
    tmp_path: Path,
    semantic_memory=None,
    memory_curation_service=None,
) -> SessionService:
    manager = SessionManager(turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")

    def factory(new_manager: SessionManager) -> TurnEngine:
        new_manager.turns_base_dir = tmp_path / "turns"
        new_manager.sessions_base_dir = tmp_path / "sessions"
        return _engine(new_manager)

    return SessionService(
        session_manager=manager,
        engine=_engine(manager),
        engine_factory=factory,
        semantic_memory=semantic_memory,
        memory_curation_service=memory_curation_service,
    )


class _RecordingCurationService:
    def __init__(self, status: OperationStatus = OperationStatus.SUCCESS) -> None:
        self.status = status
        self.calls: list[dict[str, object]] = []

    def enqueue_closed_session(self, **kwargs) -> StoreResult[None]:
        artifact_path = Path(kwargs["artifact_path"])
        artifact = SessionArtifact.from_json(artifact_path.read_text(encoding="utf-8"))
        assert artifact.ended_at is not None
        assert artifact.session_id == kwargs["session_id"]
        assert artifact.memory_curation_candidate is True
        assert artifact.memory_curation_authorized_at == kwargs["authorized_at"]
        self.calls.append(kwargs)
        return StoreResult(
            self.status,
            message="injected enqueue failure"
            if self.status is OperationStatus.UNAVAILABLE
            else None,
        )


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


@pytest.mark.parametrize(
    ("status", "error"),
    [(OperationStatus.SUCCESS, None), (OperationStatus.UNAVAILABLE, "injected enqueue failure")],
)
def test_ending_a_session_saves_it_before_offering_it_for_memory(
    tmp_path: Path, status: OperationStatus, error: str | None
) -> None:
    from backend.app.memory.semantic import SemanticMemory

    memory = SemanticMemory(tmp_path / "memory.sqlite")
    memory.update_policy(automatic_curation_enabled=True, expected_revision=1)
    curation = _RecordingCurationService(status)
    service = _service(tmp_path, semantic_memory=memory, memory_curation_service=curation)
    session_id = service.engine().run_text_turn("remember this").session_id

    closed = service.end_session(session_id)

    assert closed.closed is True
    assert (service.status().active, service.status().session_id) == (False, None)
    assert [call["policy_revision"] for call in curation.calls] == [2]
    assert closed.curation_enqueued is (status is OperationStatus.SUCCESS)
    assert (closed.curation_enqueue_status, closed.curation_enqueue_error) == (status.value, error)


def test_end_session_disabled_policy_does_not_enqueue(tmp_path: Path) -> None:
    from backend.app.memory.semantic import SemanticMemory

    memory = SemanticMemory(tmp_path / "memory.sqlite")
    curation = _RecordingCurationService()
    service = _service(
        tmp_path,
        semantic_memory=memory,
        memory_curation_service=curation,
    )
    session_id = service.status().session_id
    assert session_id is not None
    service.session_manager.record_turn_artifact(
        TurnArtifact(
            turn_id="turn-1",
            session_id=session_id,
            input_modality="text",
            final_state="IDLE",
            transcript="remember this",
            response_text="acknowledged",
        )
    )

    closed = service.end_session(session_id)
    artifact = SessionArtifact.from_json(
        closed.artifact_path.read_text(encoding="utf-8")
    )

    assert closed.curation_enqueued is False
    assert closed.curation_enqueue_status == "not_authorized"
    assert artifact.memory_curation_authorized_at is None
    assert curation.calls == []


def test_select_personality_updates_engine_without_resetting_session_or_wake(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.configure_wake_status(provider="onnx-wakeword", available=True, reason="wake ready")
    before = service.status()
    selected = _personality("warm", "Avery")

    active = service.select_personality(selected)
    after = service.status()

    assert active == selected
    assert service.active_personality() == selected
    assert service.engine().personality == selected
    assert after.session_id == before.session_id
    assert after.turn_count == before.turn_count
    assert service.wake_status().reason == "wake ready"
    assert service.session_manager.profile_epoch == 1
