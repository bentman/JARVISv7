from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from backend.app.artifacts.storage import (
    read_session_artifact,
    read_session_timeline,
    read_turn_artifact,
)
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.session_manager import SessionManager

NOW = datetime(2026, 6, 14, 12, 0, tzinfo=UTC)


def _manager(tmp_path) -> SessionManager:
    return SessionManager(
        session_id="session-1", turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions", clock=lambda: NOW,
    )


def _turn(turn_id: str = "turn-1", **fields: Any) -> TurnArtifact:
    return TurnArtifact(**{
        "turn_id": turn_id, "session_id": "session-1", "input_modality": "voice", "final_state": "IDLE",
        "transcript": "previous request", "response_text": "previous response",
        "phase_timestamps": {"IDLE": NOW.isoformat()}, **fields,
    })


def test_a_closed_session_saves_its_turns_and_what_happened(tmp_path):
    manager = _manager(tmp_path)
    turns = [
        _turn("spoken", search={"outcome": "success"}),
        _turn("text-only", tts_degraded=True),
        _turn("interrupted", interruption_events=[{"type": "barge_in"}]),
        _turn("failed", response_text=None, final_state="FAILED", failure_reason="stt failed"),
    ]
    for turn in turns:
        manager.record_turn_artifact(turn)

    manager.close_session()

    assert [read_turn_artifact("session-1", turn.turn_id, tmp_path / "turns") for turn in turns] == turns
    session = read_session_artifact("session-1", tmp_path / "sessions")
    assert session is not None
    assert session.turn_ids == [turn.turn_id for turn in turns]
    assert (session.final_state, session.memory_curation_candidate) == ("IDLE", True)
    timeline = read_session_timeline("session-1", tmp_path / "sessions")
    assert timeline is not None
    assert session.timeline_path == str(tmp_path / "sessions" / "session-1" / "timeline.json")
    assert [(event.turn_id, event.event_type) for event in timeline.events] == [
        (None, "session_started"),
        ("spoken", "user_turn_committed"), ("spoken", "search_outcome"), ("spoken", "assistant_response_started"),
        ("spoken", "assistant_speech_started"), ("spoken", "idle"),
        ("text-only", "user_turn_committed"), ("text-only", "assistant_response_started"), ("text-only", "idle"),
        ("interrupted", "user_turn_committed"), ("interrupted", "assistant_response_started"),
        ("interrupted", "assistant_speech_started"), ("interrupted", "interruption_detected"),
        ("interrupted", "recovery"), ("interrupted", "idle"),
        ("failed", "user_turn_committed"), ("failed", "failure"), ("failed", "idle"),
        (None, "session_closed"),
    ]


@pytest.mark.parametrize(
    ("latest_text", "last_turn", "decision"),
    [
        ("continue", {}, "continue_current_session"),
        ("When does the next bus stop here?", {}, "continue_current_session"),
        ("Can I cancel my gym contract?", {}, "continue_current_session"),
        ("continue", {"interruption_events": [{"type": "barge_in"}]}, "recover_interrupted_response"),
        ("continue", {"phase_timestamps": {"IDLE": (NOW - timedelta(hours=1)).isoformat()}}, "ignore_stale_context"),
        ("continue", {"failure_reason": "llm failed"}, "ignore_stale_context"),
        ("Reset context please", {}, "start_new_session"),
        ("Never mind.", {}, "summarize_and_close"),
        ("Jarvis, please stop that", {}, "summarize_and_close"),
    ],
    ids=["follow-up", "mentions-stop", "mentions-cancel", "after-interruption", "after-an-hour", "after-a-failure", "reset", "stop", "polite-stop"],
)
def test_the_last_exchange_is_carried_over_only_while_it_is_relevant(tmp_path, latest_text, last_turn, decision):
    manager = _manager(tmp_path)
    manager.record_turn_artifact(_turn(retrieved_memory_refs=["memory-1", "memory-2"]))
    manager.record_turn_artifact(_turn("turn-2", retrieved_memory_refs=["memory-1"], **last_turn))

    packet = manager.build_continuity_packet(latest_text=latest_text)

    assert packet.policy_decision == decision
    if decision in ("continue_current_session", "recover_interrupted_response"):
        assert packet.recent_turn_ids == ("turn-1", "turn-2")
        assert (packet.last_user_request, packet.last_assistant_response) == ("previous request", "previous response")
        assert packet.recent_retrieved_memory_refs == ("memory-1", "memory-2")
        assert (packet.interruption_context is not None) is bool(last_turn)
    else:
        assert packet.is_empty()
        assert packet.excluded_context == (packet.reason,)
