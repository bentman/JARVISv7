from __future__ import annotations

from backend.app.api.dependencies import get_session_service
from backend.app.api.schemas.task import TextTurnRequest, TextTurnResponse
from backend.app.conversation.engine import TurnResult
from backend.app.services import turn_service
from backend.app.services.session_service import SessionService
from fastapi import APIRouter, Depends, HTTPException

router = APIRouter()


def text_turn_response(result: TurnResult, *, origin: str = "api", agent: dict[str, str] | None = None) -> TextTurnResponse:
    return TextTurnResponse(
        turn_id=result.turn_id,
        session_id=result.session_id,
        transcript=result.transcript,
        response_text=result.response_text,
        final_state=result.final_state.value,
        failure_reason=result.failure_reason,
        search=result.search,
        origin=origin,
        agent=agent,
        reasoning=result.reasoning,
        context_usage=result.context_usage,
    )


@router.post("/task/text", response_model=TextTurnResponse)
def text_turn(request: TextTurnRequest, session_service: SessionService = Depends(get_session_service)) -> TextTurnResponse:
    try:
        session_service.assert_active_session(request.session_id)
        result = turn_service.run_text_turn(
            request.text,
            engine=session_service.engine(),
            origin=request.origin,
            enable_thinking=request.enable_thinking,
            web_search=request.web_search,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    summary = session_service.turn_summary(result.turn_id)
    return text_turn_response(result, origin=request.origin, agent=summary["agent"] if summary else None)
