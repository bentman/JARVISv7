from __future__ import annotations

from pathlib import Path

from backend.app.artifacts import storage
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.memory.index import ConversationIndex


def _save(turns: Path, session_id: str, turn_id: str, asked: str, answered: str | None, **fields: object) -> None:
    storage.write_turn_artifact(TurnArtifact(
        turn_id=turn_id, session_id=session_id, input_modality="text", final_state="IDLE",
        transcript=asked, response_text=answered, phase_timestamps={"IDLE": "2026-03-04T10:00:00+00:00"}, **fields,  # type: ignore[arg-type]
    ), turns)


def test_search_returns_the_saved_exchange_and_follows_later_changes(tmp_path: Path) -> None:
    turns = tmp_path / "turns"
    index = ConversationIndex(turns, tmp_path / "index.sqlite")
    _save(turns, "garden", "t1", "My tomatoes are called Brandywine.", "Noted, a fine heirloom.")
    _save(turns, "travel", "t2", "Book the early train to Lyon.", "It leaves at seven.")
    _save(turns, "travel", "t3", "Which tomatoes did I plant?", None, failure_reason="no model")

    [found] = index.search("what did I say about planting tomato?")

    assert found == {"date": "2026-03-04", "user": "My tomatoes are called Brandywine.", "assistant": "Noted, a fine heirloom."}
    assert index.search("?!") == []

    _save(turns, "garden", "t4", "The basil is doing well.", "Good to hear.")
    assert [item["user"] for item in index.search("basil")] == ["The basil is doing well."]
    storage.delete_conversation("garden", turns)
    assert index.search("tomatoes basil") == []
    index.db_path.unlink()
    assert [item["user"] for item in index.search("train")] == ["Book the early train to Lyon."]
