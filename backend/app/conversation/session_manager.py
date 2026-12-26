from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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

# Saying one of these, or staying quiet this long, starts a new conversation.
RESET_PHRASES = ("start over", "new topic", "reset context", "forget that", "ignore previous")
IDLE_LIMIT = timedelta(minutes=30)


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
    clock: Callable[[], datetime] = utc_now
    history_start: int = 0

    def __post_init__(self) -> None:
        if self.timeline is None:
            self.timeline = SessionTimeline(session_id=self.session_id)
            self.timeline.append("session_started", timestamp=self.started_at, state=ConversationState.IDLE.value)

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

    def start_new_conversation_if_due(self, latest_text: str) -> bool:
        last_turn = self.turn_artifacts[-1] if self.turn_artifacts else None
        last_at = self._latest_turn_timestamp(last_turn) if last_turn else None
        asked = any(phrase in latest_text.lower() for phrase in RESET_PHRASES)
        if not asked and (last_at is None or self.clock() - last_at <= IDLE_LIMIT):
            return False
        self.history_start = len(self.turn_artifacts)
        return True

    def conversation_turns(self) -> list[TurnArtifact]:
        """The turns of the current conversation that were actually answered."""
        return [
            turn for turn in self.turn_artifacts[self.history_start:]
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

    def _latest_turn_timestamp(self, last_turn: TurnArtifact | None) -> datetime | None:
        if last_turn is not None:
            for timestamp in reversed(list(last_turn.phase_timestamps.values())):
                parsed = _parse_iso_datetime(timestamp)
                if parsed is not None:
                    return parsed
        assert self.timeline is not None
        for event in reversed(self.timeline.events):
            if last_turn is not None and event.turn_id != last_turn.turn_id:
                continue
            parsed = _parse_iso_datetime(event.timestamp)
            if parsed is not None:
                return parsed
        return None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
