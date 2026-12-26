from __future__ import annotations

from pathlib import Path

import pytest
from backend.app.memory.notes import NOTES_CHARS, MemoryNotes, NotesChangedError
from backend.app.services.profile_service import load_profile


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


def test_an_edit_does_not_overwrite_a_note_saved_since_it_was_read(tmp_path: Path) -> None:
    notes = MemoryNotes(tmp_path / "memory.md")
    read = notes.text()
    notes.add("Keeps bees.")

    with pytest.raises(NotesChangedError):
        notes.replace("- Lives in Leeds.\n", previous=read)
    notes.replace("- Lives in Leeds.\n", previous=notes.text())

    assert notes.read() == "- Lives in Leeds."


def test_the_users_profile_files_win_over_the_shipped_ones(tmp_path: Path) -> None:
    for root, name in (("config", "Jarvis"), ("data", "Friday")):
        folder = tmp_path / root / "profiles" / "default"
        folder.mkdir(parents=True)
        assert load_profile(config_dir=tmp_path / "config", data_dir=tmp_path / "data").display_name in ("default", "Jarvis")
        (folder / "profile.yaml").write_text(f"display_name: {name}\n", encoding="utf-8")

    profile = load_profile(config_dir=tmp_path / "config", data_dir=tmp_path / "data")

    assert profile.display_name == "Friday"
    assert profile.memory_path == tmp_path / "data" / "profiles" / "default" / "memory.md"
