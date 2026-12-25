from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.memory.episodic import EpisodicMemory
from backend.app.memory.write_policy import WritePolicy


def _turn(
    session_id: str = "session-1", *, response: str = "Honeycrisp is a good choice.", failure: str | None = None
) -> TurnArtifact:
    return TurnArtifact(
        turn_id="turn-1",
        session_id=session_id,
        input_modality="text",
        transcript="Remember Apples",
        response_text=response,
        final_state="IDLE",
        failure_reason=failure,
    )


def _saved(base_dir: Path, session_id: str, day: int) -> None:
    (base_dir / session_id).mkdir(parents=True)
    written_at = f"2026-01-0{day}T00:00:00+00:00"
    (base_dir / session_id / "turn.json").write_text(json.dumps({
        "turn_id": session_id, "session_id": session_id, "session_started_at": written_at,
        "transcript": "apple pie", "response_text": "r", "tools_invoked": [], "written_at": written_at,
    }))


@pytest.fixture
def memory(tmp_path: Path) -> EpisodicMemory:
    return EpisodicMemory(base_dir=tmp_path / "episodic", sessions_base_dir=tmp_path / "sessions")


def test_a_saved_turn_is_found_once_by_either_side_of_the_conversation(memory: EpisodicMemory) -> None:
    assert memory.retrieve_recent() == []
    for _ in range(2):
        assert memory.write_entry(_turn(), WritePolicy()) is not None

    for word in ("apples", "HONEYCRISP"):
        assert [entry.turn_id for entry in memory.retrieve_by_keyword(word)] == ["turn-1"]
    assert memory.retrieve_by_keyword("banana") == []
    assert datetime.fromisoformat(memory.retrieve_recent()[0].written_at) <= datetime.now(UTC)


@pytest.mark.parametrize(
    ("turn", "policy"),
    [
        (_turn(failure="boom"), WritePolicy()),
        (_turn(response="ok"), WritePolicy()),
        (_turn(), WritePolicy(write_to_episodic_memory=False)),
    ],
    ids=["failed turn", "trivial reply", "turned off"],
)
def test_turns_not_worth_remembering_are_not_saved(
    memory: EpisodicMemory, turn: TurnArtifact, policy: WritePolicy
) -> None:
    assert memory.write_entry(turn, policy) is None
    assert memory.retrieve_recent() == []


def test_newest_turns_come_first_and_damaged_files_are_skipped(memory: EpisodicMemory) -> None:
    for day in (2, 3, 1):
        _saved(memory.base_dir, f"day-{day}", day)
    for name, content in (("invalid", "{ not json"), ("truncated", '{"turn_id": "b", "sess'), ("empty", "")):
        (memory.base_dir / "day-1" / f"{name}.json").write_text(content)

    assert [entry.turn_id for entry in memory.retrieve_recent()] == ["day-3", "day-2", "day-1"]
    assert [entry.turn_id for entry in memory.retrieve_by_keyword("apple", n=2)] == ["day-3", "day-2"]


def test_saving_a_turn_drops_the_oldest_sessions_beyond_the_limit(memory: EpisodicMemory) -> None:
    for day in (2, 1, 3):
        _saved(memory.base_dir, f"day-{day}", day)

    memory.write_entry(_turn("today"), WritePolicy(episodic_retention_sessions=2))

    assert {folder.name for folder in memory.base_dir.iterdir()} == {"day-3", "today"}
