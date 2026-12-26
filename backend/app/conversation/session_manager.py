from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import uuid4

from backend.app.artifacts import storage
from backend.app.artifacts.session_artifact import SessionArtifact
from backend.app.artifacts.session_timeline import SessionTimeline
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.states import ConversationState
from backend.app.conversation.turn_manager import PhaseObserver, TurnContext, utc_now
from backend.app.core.paths import DATA_DIR


def _iso_now() -> str:
    return utc_now().isoformat()


@dataclass(slots=True)
class SessionManager:
    session_id: str = field(default_factory=lambda: uuid4().hex)
    turns_base_dir: Path = DATA_DIR / "turns"
    sessions_base_dir: Path = DATA_DIR / "sessions"
    started_at: str = field(default_factory=_iso_now)
    turn_artifacts: list[TurnArtifact] = field(default_factory=list)
    timeline: SessionTimeline | None = None

    def __post_init__(self) -> None:
        if self.timeline is None:
            self.timeline = SessionTimeline(session_id=self.session_id)
            self.timeline.append("session_started", timestamp=self.started_at, state=ConversationState.IDLE.value)

    @classmethod
    def open(
        cls,
        session_id: str,
        turns_base_dir: Path = DATA_DIR / "turns",
        sessions_base_dir: Path = DATA_DIR / "sessions",
    ) -> SessionManager:
        """A saved conversation, ready to continue."""
        turns = storage.read_conversation(session_id, turns_base_dir)
        if not turns:
            raise ValueError("there is no saved conversation with that id")
        saved = storage.read_session_artifact(session_id, sessions_base_dir)
        manager = cls(
            session_id=session_id,
            turns_base_dir=turns_base_dir,
            sessions_base_dir=sessions_base_dir,
            turn_artifacts=turns,
            timeline=storage.read_session_timeline(session_id, sessions_base_dir),
        )
        if saved is not None:
            manager.started_at = saved.started_at
        return manager

    @classmethod
    def latest(
        cls, turns_base_dir: Path = DATA_DIR / "turns", sessions_base_dir: Path = DATA_DIR / "sessions"
    ) -> SessionManager:
        """The conversation used last, or a new one when there is none."""
        saved = storage.list_conversations(turns_base_dir)
        if not saved:
            return cls(turns_base_dir=turns_base_dir, sessions_base_dir=sessions_base_dir)
        return cls.open(saved[0]["session_id"], turns_base_dir, sessions_base_dir)

    def create_turn_context(
        self,
        modality: Literal["voice", "text"],
        *,
        phase_observer: PhaseObserver | None = None,
    ) -> TurnContext:
        return TurnContext(session_id=self.session_id, modality=modality, phase_observer=phase_observer)

    def record_turn_artifact(self, artifact: TurnArtifact) -> Path:
        self.turn_artifacts.append(artifact)
        self.record_timeline_event(
            "user_turn_committed",
            turn_id=artifact.turn_id,
            state=artifact.final_state,
            metadata={"input_modality": artifact.input_modality},
        )
        if artifact.search:
            self.record_timeline_event(
                "search_outcome", turn_id=artifact.turn_id, state=artifact.final_state,
                metadata={"outcome": artifact.search.get("outcome"), "mode": artifact.search.get("mode"),
                          "attempts": artifact.search.get("attempts"), "duration_ms": artifact.search.get("duration_ms")},
            )
        if artifact.response_text:
            self.record_timeline_event(
                "assistant_response_started",
                turn_id=artifact.turn_id,
                state=ConversationState.RESPONDING.value,
            )
        if artifact.response_text and not artifact.tts_degraded and artifact.input_modality == "voice" and not (artifact.search and artifact.search.get("outcome") == "cancelled"):
            self.record_timeline_event(
                "assistant_speech_started",
                turn_id=artifact.turn_id,
                state=ConversationState.SPEAKING.value,
            )
        for event in artifact.interruption_events:
            self.record_timeline_event(
                "interruption_detected",
                turn_id=artifact.turn_id,
                state=ConversationState.INTERRUPTED.value,
                metadata=event,
            )
            self.record_timeline_event(
                "recovery",
                turn_id=artifact.turn_id,
                state=ConversationState.RECOVERING.value,
                metadata=event,
            )
        if artifact.failure_reason:
            self.record_timeline_event(
                "failure",
                turn_id=artifact.turn_id,
                state=ConversationState.FAILED.value,
                metadata={"reason": artifact.failure_reason},
            )
        self.record_timeline_event("idle", turn_id=artifact.turn_id, state=ConversationState.IDLE.value)
        return storage.write_turn_artifact(artifact, self.turns_base_dir)

    def conversation_turns(self) -> list[TurnArtifact]:
        """The turns that were actually answered."""
        return [
            turn for turn in self.turn_artifacts
            if turn.transcript and turn.response_text and not turn.failure_reason
            and not (turn.search and turn.search.get("outcome") == "cancelled")
        ]

    def history(self) -> list[dict[str, str]]:
        return [
            {"role": role, "content": str(text)}
            for turn in self.conversation_turns()
            for role, text in (("user", turn.transcript), ("assistant", turn.response_text))
        ]

    def close_session(
        self,
        final_state: ConversationState | str = ConversationState.IDLE,
        *,
        memory_curation_authorized_at: str | None = None,
        memory_curation_policy_revision: int | None = None,
    ) -> Path:
        final_state_value = final_state.value if isinstance(final_state, ConversationState) else final_state
        self.record_timeline_event("session_closed", state=final_state_value)
        assert self.timeline is not None
        timeline_path = storage.write_session_timeline(self.timeline, self.sessions_base_dir)
        artifact = SessionArtifact(
            session_id=self.session_id,
            started_at=self.started_at,
            ended_at=_iso_now(),
            turn_ids=[turn.turn_id for turn in self.turn_artifacts],
            final_state=final_state_value,
            timeline_path=str(timeline_path),
            memory_curation_candidate=bool(self.turn_artifacts),
            memory_curation_authorized_at=memory_curation_authorized_at,
            memory_curation_policy_revision=memory_curation_policy_revision,
        )
        return storage.write_session_artifact(artifact, self.sessions_base_dir)

    def record_timeline_event(
        self,
        event_type: str,
        *,
        turn_id: str | None = None,
        source: str | None = None,
        state: str | ConversationState | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        state_value = state.value if isinstance(state, ConversationState) else state
        assert self.timeline is not None
        self.timeline.append(
            event_type,
            timestamp=_iso_now(),
            turn_id=turn_id,
            source=source,
            state=state_value,
            metadata=metadata,
        )
