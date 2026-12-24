from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from backend.app.actions.contracts import ActionEvidence
from backend.app.conversation.states import ConversationState, validate_transition

if TYPE_CHECKING:
    from backend.app.services.search_service import SearchOperation


def utc_now() -> datetime:
    return datetime.now(UTC)


PhaseObserver = Callable[[ConversationState], None]


@dataclass(slots=True)
class TurnContext:
    session_id: str
    modality: Literal["voice", "text"]
    turn_id: str = field(default_factory=lambda: uuid4().hex)
    state: ConversationState = ConversationState.IDLE
    started_at: datetime = field(default_factory=utc_now)
    phase_timestamps: dict[str, datetime] = field(default_factory=dict)
    runtime_context: dict[str, Any] = field(default_factory=dict)
    phase_observer: PhaseObserver | None = None
    search_operation: SearchOperation | None = None
    action_evidence: ActionEvidence = field(default_factory=ActionEvidence)
    tools_invoked: list[str] = field(default_factory=list)
    # Which interface admitted the turn: desktop, api, acp, voice, panel, extension, or agent.
    origin: str = "api"

    def __post_init__(self) -> None:
        self.phase_timestamps.setdefault(self.state.value, self.started_at)

    def advance(self, new_state: ConversationState) -> None:
        validate_transition(self.state, new_state)
        self.state = new_state
        self.phase_timestamps[new_state.value] = utc_now()
        if self.phase_observer is not None:
            self.phase_observer(new_state)
