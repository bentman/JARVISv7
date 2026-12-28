from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class TextTurnRequest(BaseModel):
    text: str
    session_id: str | None = None
    # The client submitting the turn; recorded so every interface can tell where a turn came from.
    origin: Literal["desktop", "api"] = "api"
    enable_thinking: bool = False
    web_search: bool = True


class TextTurnResponse(BaseModel):
    turn_id: str
    session_id: str
    transcript: str | None
    response_text: str | None
    final_state: str
    failure_reason: str | None = None
    search: dict[str, object] | None = None
    origin: str = "api"
    agent: dict[str, str] | None = None
    reasoning: str | None = None
    context_usage: dict[str, int] | None = None
