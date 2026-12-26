from __future__ import annotations

from pydantic import BaseModel


class CreateSessionRequest(BaseModel):
    client_id: str | None = None


class CreateSessionResponse(BaseModel):
    session_id: str
    state: str
    turn_count: int


class LatestTurnSummary(BaseModel):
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


class SessionStatusResponse(BaseModel):
    session_id: str | None
    active: bool
    state: str
    turn_count: int
    last_transcript: str | None = None
    last_response: str | None = None
    failure_reason: str | None = None
    invocation_source: str | None = None
    tts_output_device: str | None = None
    latest_turn: LatestTurnSummary | None = None
    voice_capture_diagnostics: dict[str, object] | None = None
    failure_phase: str | None = None
    active_search: dict[str, object] | None = None
    active_agent: dict[str, str] | None = None
    pending_approval: dict[str, str] | None = None


class TurnAction(BaseModel):
    proposal_id: str
    capability_id: str
    status: str


class TurnSummary(BaseModel):
    turn_id: str
    origin: str
    input_modality: str
    transcript: str | None = None
    response_text: str | None = None
    agent: dict[str, str] | None = None
    final_state: str
    failure_reason: str | None = None
    started_at: str | None = None
    search: dict[str, object] | None = None
    actions: list[TurnAction] = []


class TurnHistoryResponse(BaseModel):
    session_id: str | None
    turns: list[TurnSummary]


class ConversationSummary(BaseModel):
    session_id: str
    title: str
    updated_at: str
    turn_count: int


class ConversationListResponse(BaseModel):
    active_session_id: str | None
    conversations: list[ConversationSummary]


class OpenConversationRequest(BaseModel):
    session_id: str


class CloseSessionRequest(BaseModel):
    session_id: str
    final_state: str = "IDLE"


class CancelSearchRequest(BaseModel):
    session_id: str
    turn_id: str


class CancelSearchResponse(BaseModel):
    cancelled: bool


class EndHandoffRequest(BaseModel):
    session_id: str


class EndHandoffResponse(BaseModel):
    ended: bool


class CloseSessionResponse(BaseModel):
    session_id: str
    closed: bool
    artifact_path: str
    curation_enqueued: bool = False
    curation_enqueue_status: str = "not_authorized"
    curation_enqueue_error: str | None = None
