from __future__ import annotations

from pathlib import Path

import pytest
from backend.app.memory.notes import NOTES_CHARS, MemoryNotes


def test_notes_keep_each_fact_once_and_stay_small_without_losing_the_users_text(tmp_path: Path) -> None:
    notes = MemoryNotes(tmp_path / "MEMORY.md")
    assert notes.read() == ""
    # A file the user wrote, with no final newline and an editor's byte order mark.
    notes.path.write_bytes("# Mine\r\n- Keeps bees.".encode("utf-8-sig"))

    notes.add("Prefers\nmetric units.")
    notes.add("Keeps bees.")

    assert notes.read().splitlines() == ["# Mine", "- Keeps bees.", "- Prefers metric units."]
    with pytest.raises(ValueError, match="full"):
        notes.add("x" * NOTES_CHARS)
    assert notes.read().splitlines()[-1] == "- Prefers metric units."
