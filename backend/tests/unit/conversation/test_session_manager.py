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
    ("latest_text", "last_turn", "kept"),
    [
        ("continue", {}, True),
        ("Can I cancel my gym contract?", {}, True),
        ("continue", {"interruption_events": [{"type": "barge_in"}]}, True),
        ("continue", {"phase_timestamps": {"IDLE": (NOW - timedelta(hours=1)).isoformat()}}, False),
        ("Reset context please", {}, False),
    ],
    ids=["follow-up", "mentions-cancel", "after-interruption", "after-an-hour", "reset"],
)
def test_the_conversation_lasts_until_a_reset_or_a_long_silence(tmp_path, latest_text, last_turn, kept):
    manager = _manager(tmp_path)
    manager.record_turn_artifact(_turn())
    manager.record_turn_artifact(_turn("turn-2", **last_turn))

    assert manager.start_new_conversation_if_due(latest_text) is not kept
    assert len(manager.history()) == (4 if kept else 0)


def test_only_answered_turns_are_part_of_the_conversation(tmp_path):
    manager = _manager(tmp_path)
    manager.record_turn_artifact(_turn())
    manager.record_turn_artifact(_turn("turn-2", failure_reason="llm failed"))
    manager.record_turn_artifact(_turn("turn-3", search={"outcome": "cancelled"}))

    assert manager.history() == [
        {"role": "user", "content": "previous request"},
        {"role": "assistant", "content": "previous response"},
    ]
