from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from backend.app.artifacts import storage
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.conversation.states import ConversationState
from backend.app.core.paths import DATA_DIR
from backend.app.memory.curation import OperationStatus
from backend.app.memory.semantic import SemanticMemory
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.memory_curation_service import MemoryCurationService
from backend.app.services.wake_status import (
    WAKE_PROVIDER,
    WakeMonitorStatus,
    WakeStatusStore,
)


@dataclass(frozen=True, slots=True)
class LatestTurnStatus:
    turn_id: str
    session_id: str
    input_modality: str
    final_state: str
    failure_reason: str | None = None
    degraded_reason: str | None = None
    tts_output_device: str | None = None
    raw_audio_path: str | None = None
    artifact_path: str | None = None
    runtime_context: dict[str, object] | None = None
    phase_durations_ms: dict[str, float] | None = None
    failure_phase: str | None = None
    search: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class SessionStatus:
    session_id: str | None
    active: bool
    state: str
    turn_count: int
    last_transcript: str | None = None
    last_response: str | None = None
    failure_reason: str | None = None
    invocation_source: str | None = None
    tts_output_device: str | None = None
    latest_turn: LatestTurnStatus | None = None
    voice_capture_diagnostics: dict[str, object] | None = None
    failure_phase: str | None = None
    active_search: dict[str, object] | None = None
    active_agent: dict[str, str] | None = None
    pending_approval: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class SessionCloseResult:
    session_id: str
    closed: bool
    artifact_path: Path
    curation_enqueued: bool = False
    curation_enqueue_status: str = "not_authorized"
    curation_enqueue_error: str | None = None


class SessionService:
    _VOICE_TRANSIENT_STATES: ClassVar[set[ConversationState]] = {
        ConversationState.TRANSCRIBING,
        ConversationState.REASONING,
        ConversationState.ACTING,
        ConversationState.RESPONDING,
        ConversationState.SPEAKING,
    }

    def __init__(
        self,
        *,
        session_manager: SessionManager,
        engine: TurnEngine,
        engine_factory: Callable[[SessionManager], TurnEngine],
        active: bool = True,
        semantic_memory: SemanticMemory | None = None,
        memory_curation_service: MemoryCurationService | None = None,
        llm_coordinator: LLMExecutionCoordinator | None = None,
    ) -> None:
        self._session_manager = session_manager
        self._engine = engine
        self._engine_factory = engine_factory
        self._active = active
        self._state = "IDLE"
        self._last_transcript: str | None = None
        self._last_response: str | None = None
        self._failure_reason: str | None = None
        self._invocation_source: str | None = None
        self._tts_output_device: str | None = None
        self._voice_capture_diagnostics: dict[str, object] | None = None
        self._failure_phase: str | None = None
        self._semantic_memory = semantic_memory
        self._memory_curation_service = memory_curation_service
        self._llm_coordinator = llm_coordinator
        self._wake_status_store = WakeStatusStore(
            provider=WAKE_PROVIDER,
            available=False,
            reason="wake readiness has not been configured",
        )

    @property
    def session_manager(self) -> SessionManager:
        return self._session_manager

    def engine(self) -> TurnEngine:
        if not self._active:
            raise RuntimeError("no active resident session")
        return self._engine



    def start_session(self, client_id: str | None = None) -> SessionStatus:
        _ = client_id
        if self._llm_coordinator is not None and self._llm_coordinator.shutdown_drain_active:
            raise RuntimeError("shutdown drain is in progress")
        turns, sessions = self._stores()
        return self._continue_in(SessionManager(turns_base_dir=turns, sessions_base_dir=sessions))

    def conversations(self) -> list[dict[str, Any]]:
        return storage.list_conversations(self._session_manager.turns_base_dir)

    def open_conversation(self, session_id: str) -> SessionStatus:
        if self._active and session_id == self._session_manager.session_id:
            return self.status()
        # Loaded before the current one closes, so a bad id changes nothing.
        return self._continue_in(SessionManager.open(session_id, *self._stores()))

    def delete_conversation(self, session_id: str) -> SessionStatus:
        """Forget a conversation's turns and recordings; deleting the current one starts another."""
        if not any(item["session_id"] == session_id for item in self.conversations()):
            raise ValueError("there is no saved conversation with that id")
        if session_id == self._session_manager.session_id:
            self.start_session()
        stores = [*self._stores()]
        episodic = getattr(self._engine, "episodic", None)
        if episodic is not None:
            stores.append(episodic.base_dir)
        storage.delete_conversation(session_id, *stores)
        return self.status()

    def _stores(self) -> tuple[Path, Path]:
        """Where conversations' turns and sessions are saved."""
        return self._session_manager.turns_base_dir, self._session_manager.sessions_base_dir

    def _continue_in(self, manager: SessionManager) -> SessionStatus:
        if self._active:
            self.end_session(self._session_manager.session_id)
        self._session_manager = manager
        self._engine = self._engine_factory(self._session_manager)
        self._active = True
        self._state = "IDLE"
        self._failure_reason = None
        self._failure_phase = None
        self._invocation_source = None
        runtime = getattr(self._engine, "extension_runtime", None)
        if runtime is not None:
            runtime.hooks.emit("session_started", {"session_id": self._session_manager.session_id})
        return self.status()

    def end_session(self, session_id: str, final_state: str = "IDLE") -> SessionCloseResult:
        self.assert_active_session(session_id)
        self._engine.prepare_close()
        policy_result = (
            self._semantic_memory.read_policy()
            if self._semantic_memory is not None
            else None
        )
        policy = policy_result.value if policy_result is not None else None
        authorized_at = (
            datetime.now(UTC).isoformat()
            if policy is not None and policy.automatic_curation_enabled
            else None
        )
        if authorized_at is None:
            artifact_path = self._session_manager.close_session(final_state)
        else:
            assert policy is not None
            artifact_path = self._session_manager.close_session(
                final_state,
                memory_curation_authorized_at=authorized_at,
                memory_curation_policy_revision=policy.revision,
            )
        self._active = False
        runtime = getattr(self._engine, "extension_runtime", None)
        if runtime is not None:
            runtime.hooks.emit("session_closed", {"session_id": session_id})
        self._state = final_state
        enqueue_status = "not_authorized"
        enqueue_error: str | None = None
        enqueued = False
        if (
            authorized_at is not None
            and policy is not None
            and self._session_manager.turn_artifacts
            and self._memory_curation_service is not None
        ):
            try:
                result = self._memory_curation_service.enqueue_closed_session(
                    session_id=self._session_manager.session_id,
                    artifact_path=artifact_path,
                    policy_revision=policy.revision,
                    authorized_at=authorized_at,
                )
                enqueue_status = result.status.value
                enqueued = result.status in {
                    OperationStatus.SUCCESS,
                    OperationStatus.NO_CHANGE,
                }
                enqueue_error = result.message
            except Exception as exc:
                enqueue_status = "unavailable"
                enqueue_error = str(exc)[:2048]
        return SessionCloseResult(
            session_id=self._session_manager.session_id,
            closed=True,
            artifact_path=artifact_path,
            curation_enqueued=enqueued,
            curation_enqueue_status=enqueue_status,
            curation_enqueue_error=enqueue_error,
        )

    def status(self) -> SessionStatus:
        return SessionStatus(
            session_id=self._session_manager.session_id if self._active else None,
            active=self._active,
            state=self._state,
            turn_count=len(self._session_manager.turn_artifacts),
            last_transcript=self._last_transcript,
            last_response=self._last_response,
            failure_reason=self._failure_reason,
            invocation_source=self._invocation_source,
            tts_output_device=self._tts_output_device,
            latest_turn=self._latest_turn_status(),
            voice_capture_diagnostics=self._voice_capture_diagnostics,
            failure_phase=self._failure_phase,
            active_search=self._engine.search_service.snapshot() if self._active and self._engine.search_service else None,
            active_agent=self._active_agent(),
            pending_approval=self._pending_approval(),
        )

    def _pending_approval(self) -> dict[str, str] | None:
        pending_approval = getattr(self._engine, "pending_approval", None)
        return pending_approval() if self._active and pending_approval else None

    def turns(self, *, after: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """The active session's turns, oldest first, after `after` when given."""
        if not self._active:
            return []
        artifacts = list(self._session_manager.turn_artifacts)
        if after is not None:
            index = next((i for i, item in enumerate(artifacts) if item.turn_id == after), None)
            artifacts = artifacts[index + 1:] if index is not None else artifacts
        return [turn_summary(item) for item in artifacts[:limit]]

    def turn_summary(self, turn_id: str) -> dict[str, Any] | None:
        artifact = next(
            (item for item in reversed(self._session_manager.turn_artifacts) if item.turn_id == turn_id),
            None,
        )
        return turn_summary(artifact) if artifact is not None else None

    def _active_agent(self) -> dict[str, str] | None:
        active_handoff = getattr(self._engine, "active_handoff", None)
        handoff = active_handoff() if self._active and active_handoff else None
        if handoff is None:
            return None
        return {"profile_id": handoff.profile_id, "display_name": handoff.display_name}

    def _latest_turn_status(self) -> LatestTurnStatus | None:
        if not self._session_manager.turn_artifacts:
            return None
        latest = self._session_manager.turn_artifacts[-1]
        degraded_reason = latest.tts_degraded_reason if latest.tts_degraded else None
        turns_base_dir = getattr(self._session_manager, "turns_base_dir", DATA_DIR / "turns")
        artifact_path = _turn_artifact_display_path(
            turns_base_dir,
            latest.session_id,
            latest.turn_id,
        )
        return LatestTurnStatus(
            turn_id=latest.turn_id,
            session_id=latest.session_id,
            input_modality=latest.input_modality,
            final_state=latest.final_state,
            failure_reason=latest.failure_reason,
            degraded_reason=degraded_reason,
            tts_output_device=latest.tts_output_device,
            raw_audio_path=latest.raw_audio_path,
            artifact_path=str(artifact_path),
            runtime_context=dict(latest.runtime_context),
            phase_durations_ms=dict(latest.phase_durations_ms),
            failure_phase=latest.failure_phase,
            search=latest.search,
        )

    def is_session_active(self) -> bool:
        return self._active

    def assert_active_session(self, session_id: str | None = None) -> None:
        if not self._active:
            raise ValueError("no active resident session")
        if session_id is not None and session_id != self._session_manager.session_id:
            raise ValueError("session_id is not active")

    def begin_voice_invocation(self, source: str) -> SessionStatus:
        self._state = ConversationState.LISTENING.value
        self._last_transcript = None
        self._last_response = None
        self._failure_reason = None
        self._failure_phase = None
        self._invocation_source = source
        self._tts_output_device = None
        self._voice_capture_diagnostics = None
        return self.status()

    def mark_voice_transient_state(self, state: ConversationState) -> SessionStatus:
        if state not in self._VOICE_TRANSIENT_STATES:
            raise ValueError(f"state is not a transient voice snapshot state: {state.value}")
        self._state = state.value
        return self.status()

    def complete_voice_invocation(self, result, *, state: ConversationState | None = None) -> SessionStatus:
        self._last_transcript = result.transcript
        self._last_response = result.response_text
        self._failure_reason = result.failure_reason
        self._failure_phase = getattr(result, "failure_phase", None)
        self._tts_output_device = getattr(result, "tts_output_device", None)
        self._state = (state or result.final_state).value
        if self._state != ConversationState.FAILED.value:
            self._state = ConversationState.IDLE.value
        return self.status()

    def fail_voice_invocation(self, reason: str) -> SessionStatus:
        self._failure_reason = reason
        self._failure_phase = "capture" if self._voice_capture_diagnostics is not None else "turn-state"
        self._state = ConversationState.FAILED.value
        self._session_manager.record_timeline_event(
            "voice_invocation_failed",
            source=self._invocation_source,
            state=ConversationState.FAILED,
            metadata={
                "reason": reason,
                "failure_phase": self._failure_phase,
                "capture_diagnostics": self._voice_capture_diagnostics,
            },
        )
        return self.status()

    def record_voice_capture_diagnostics(
        self,
        *,
        source: str,
        stage: str,
        diagnostics: dict[str, object],
    ) -> SessionStatus:
        self._voice_capture_diagnostics = {
            "source": source,
            "stage": stage,
            **diagnostics,
        }
        return self.status()

    def configure_wake_status(self, *, provider: str, available: bool, reason: str) -> WakeMonitorStatus:
        return self._wake_status_store.configure(provider=provider, available=available, reason=reason)

    def wake_status(self) -> WakeMonitorStatus:
        return self._wake_status_store.status()

    def start_wake_monitor(self, *, provider: str, available: bool, reason: str) -> WakeMonitorStatus:
        return self._wake_status_store.start_monitor(provider=provider, available=available, reason=reason)

    def stop_wake_monitor(self, reason: str = "wake monitoring stopped; manual PTT is active") -> WakeMonitorStatus:
        return self._wake_status_store.stop_monitor(reason)

    def pause_wake_monitor(self, reason: str = "wake monitoring paused for resident voice invocation") -> WakeMonitorStatus:
        return self._wake_status_store.pause_monitor(reason)

    def record_wake_detection(self, *, last_score: float | None = None, threshold: float | None = None) -> WakeMonitorStatus:
        return self._wake_status_store.record_detection(last_score=last_score, threshold=threshold)

    def record_wake_idle(self, reason: str = "wake listening", *, last_score: float | None = None, threshold: float | None = None) -> WakeMonitorStatus:
        return self._wake_status_store.record_idle(reason, last_score=last_score, threshold=threshold)

    def record_wake_unavailable(self, reason: str = "wake runtime is unavailable; PTT-only fallback is active") -> WakeMonitorStatus:
        return self._wake_status_store.record_unavailable(reason)

    def record_wake_error(
        self,
        error: Exception | str,
        reason: str = "wake detection error; PTT-only fallback is active",
        *,
        last_score: float | None = None,
        threshold: float | None = None,
    ) -> WakeMonitorStatus:
        return self._wake_status_store.record_error(error, reason, last_score=last_score, threshold=threshold)


def turn_summary(artifact) -> dict[str, Any]:
    """What any interface needs to show a turn: who said what, where it came from, what it did."""
    executed = {record["proposal_id"]: record["status"] for record in artifact.action_execution_results}
    cancelled = {record["proposal_id"] for record in artifact.action_cancellations}
    decided = {record["proposal_id"]: record["outcome"] for record in artifact.authorization_decisions}
    for record in artifact.approval_records:
        if record.get("outcome") == "denied":
            decided[record["proposal_id"]] = "denied"
    # A turn lists what it proposed and what it settled: a confirm or cancel turn approves,
    # executes, declines, or withdraws a proposal an earlier turn made.
    touched: dict[str, str] = {}
    for record in (
        *artifact.action_proposals, *artifact.authorization_decisions, *artifact.approval_records,
        *artifact.action_execution_results, *artifact.action_cancellations,
    ):
        touched.setdefault(record["proposal_id"], record.get("capability_id", ""))
    actions = []
    for proposal_id, capability_id in touched.items():
        if proposal_id in executed:
            status = executed[proposal_id]
        elif proposal_id in cancelled:
            status = "cancelled"
        elif decided.get(proposal_id) == "denied":
            status = "denied"
        elif decided.get(proposal_id) == "approval_required":
            status = "awaiting_approval"
        else:
            status = "allowed"
        actions.append({"proposal_id": proposal_id, "capability_id": capability_id, "status": status})
    started = min(artifact.phase_timestamps.values()) if artifact.phase_timestamps else None
    return {
        "turn_id": artifact.turn_id,
        "origin": artifact.origin,
        "input_modality": artifact.input_modality,
        "transcript": artifact.transcript,
        "response_text": artifact.response_text,
        "agent": artifact.agent,
        "final_state": artifact.final_state,
        "failure_reason": artifact.failure_reason,
        "started_at": started,
        "search": artifact.search,
        "actions": actions,
    }


def _turn_artifact_display_path(turns_base_dir: Path, session_id: str, turn_id: str) -> Path:
    artifact_path = turns_base_dir / session_id / f"{turn_id}.json"
    try:
        if turns_base_dir.resolve() == (DATA_DIR / "turns").resolve():
            return Path("data") / "turns" / session_id / f"{turn_id}.json"
    except OSError:
        pass
    return artifact_path
