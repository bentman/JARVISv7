from __future__ import annotations

from backend.app.api.app import ApiState
from backend.app.api.dependencies import get_api_state, get_session_service
from backend.app.api.schemas.session import (
    CancelSearchRequest,
    CancelSearchResponse,
    CloseSessionRequest,
    CloseSessionResponse,
    ConversationListResponse,
    ConversationSummary,
    CreateSessionRequest,
    CreateSessionResponse,
    EndHandoffRequest,
    EndHandoffResponse,
    LatestTurnSummary,
    OpenConversationRequest,
    SessionStatusResponse,
    TurnHistoryResponse,
    TurnSummary,
)
from backend.app.services.session_service import SessionService
from fastapi import APIRouter, Depends, HTTPException, Query

router = APIRouter()


@router.post("/session/create", response_model=CreateSessionResponse)
def create_session(
    request: CreateSessionRequest,
    session_service: SessionService = Depends(get_session_service),
) -> CreateSessionResponse:
    try:
        status = session_service.start_session(request.client_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return CreateSessionResponse(
        session_id=status.session_id or "",
        state=status.state,
        turn_count=status.turn_count,
    )


@router.post("/session/close", response_model=CloseSessionResponse)
def close_session(
    request: CloseSessionRequest,
    session_service: SessionService = Depends(get_session_service),
) -> CloseSessionResponse:
    try:
        result = session_service.end_session(request.session_id, request.final_state)
    except ValueError:
        raise HTTPException(status_code=404, detail="session_id is not active") from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return CloseSessionResponse(
        session_id=result.session_id,
        closed=result.closed,
        artifact_path=str(result.artifact_path),
        curation_enqueued=result.curation_enqueued,
        curation_enqueue_status=result.curation_enqueue_status,
        curation_enqueue_error=result.curation_enqueue_error,
    )


@router.get("/session/status", response_model=SessionStatusResponse)
def session_status(session_service: SessionService = Depends(get_session_service)) -> SessionStatusResponse:
    status = session_service.status()
    return build_session_status_response(status)


@router.get("/session/turns", response_model=TurnHistoryResponse)
def session_turns(
    after: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    session_service: SessionService = Depends(get_session_service),
) -> TurnHistoryResponse:
    status = session_service.status()
    turns = [TurnSummary.model_validate(turn) for turn in session_service.turns(after=after, limit=limit)]
    return TurnHistoryResponse(session_id=status.session_id, turns=turns)


@router.get("/session/conversations", response_model=ConversationListResponse)
def conversations(session_service: SessionService = Depends(get_session_service)) -> ConversationListResponse:
    return ConversationListResponse(
        active_session_id=session_service.status().session_id,
        conversations=[ConversationSummary.model_validate(item) for item in session_service.conversations()],
    )


@router.post("/session/open", response_model=SessionStatusResponse)
def open_conversation(
    request: OpenConversationRequest,
    session_service: SessionService = Depends(get_session_service),
) -> SessionStatusResponse:
    try:
        return build_session_status_response(session_service.open_conversation(request.session_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.delete("/session/conversations/{session_id}", response_model=SessionStatusResponse)
def delete_conversation(
    session_id: str, session_service: SessionService = Depends(get_session_service)
) -> SessionStatusResponse:
    try:
        return build_session_status_response(session_service.delete_conversation(session_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/session/search/cancel", response_model=CancelSearchResponse)
def cancel_search(request: CancelSearchRequest, session_service: SessionService = Depends(get_session_service)) -> CancelSearchResponse:
    try:
        session_service.assert_active_session(request.session_id)
    except ValueError:
        return CancelSearchResponse(cancelled=False)
    return CancelSearchResponse(cancelled=session_service.engine().cancel_search(request.session_id, request.turn_id))


@router.post("/session/handoff/end", response_model=EndHandoffResponse)
def end_handoff(request: EndHandoffRequest, session_service: SessionService = Depends(get_session_service)) -> EndHandoffResponse:
    try:
        session_service.assert_active_session(request.session_id)
    except ValueError:
        return EndHandoffResponse(ended=False)
    return EndHandoffResponse(ended=session_service.engine().end_handoff())


@router.post("/session/ptt", response_model=SessionStatusResponse)
def invoke_ptt(state: ApiState = Depends(get_api_state)) -> SessionStatusResponse:
    if state.resident_voice is None:
        raise HTTPException(status_code=503, detail="resident voice invocation is unavailable")
    return build_session_status_response(state.resident_voice.ptt())


def build_session_status_response(status) -> SessionStatusResponse:
    latest_turn = None
    if status.latest_turn is not None:
        latest_turn = LatestTurnSummary(
            turn_id=status.latest_turn.turn_id,
            session_id=status.latest_turn.session_id,
            input_modality=status.latest_turn.input_modality,
            final_state=status.latest_turn.final_state,
            failure_reason=status.latest_turn.failure_reason,
            degraded_reason=status.latest_turn.degraded_reason,
            tts_output_device=status.latest_turn.tts_output_device,
            raw_audio_path=status.latest_turn.raw_audio_path,
            artifact_path=status.latest_turn.artifact_path,
            runtime_context=status.latest_turn.runtime_context,
            phase_durations_ms=status.latest_turn.phase_durations_ms,
            failure_phase=status.latest_turn.failure_phase,
            search=status.latest_turn.search,
        )
    return SessionStatusResponse(
        session_id=status.session_id,
        active=status.active,
        state=status.state,
        turn_count=status.turn_count,
        last_transcript=status.last_transcript,
        last_response=status.last_response,
        failure_reason=status.failure_reason,
        invocation_source=status.invocation_source,
        tts_output_device=status.tts_output_device,
        latest_turn=latest_turn,
        voice_capture_diagnostics=status.voice_capture_diagnostics,
        failure_phase=status.failure_phase,
        active_search=status.active_search,
        active_agent=status.active_agent,
        pending_approval=status.pending_approval,
    )
