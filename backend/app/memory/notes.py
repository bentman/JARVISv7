"""The user's memory notes: one small file per profile that every conversation reads.

The user owns the file and may edit it at any time, so it is read afresh for each turn.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.app.artifacts.storage import write_text_atomic
from backend.app.cognition.search_policy import contains_secret

MEMORY_NOTE_TOOL = "remember"
# The notes travel in every prompt, so they have to stay small.
NOTES_CHARS = 4000
_SAVED = "Saved to memory:"


def saved_line(note: str) -> str:
    return f"{_SAVED} {note}"


def without_saved_lines(text: str) -> str:
    """Only the application may report a save: a model that reads the line will write it without saving."""
    return re.sub(rf"\s*{_SAVED}[^\n]*", "", text).strip()


class NotesChangedError(ValueError):
    pass


class MemoryNotes:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> str:
        return self.text().strip()[:NOTES_CHARS]

    def add(self, note: str) -> str:
        """Keep one fact on its own line and return it as saved."""
        note = " ".join(note.split())
        if not note:
            raise ValueError("There was nothing to remember.")
        if contains_secret(note):
            raise ValueError("I don't keep passwords or keys in your memory notes.")
        text = self.text()
        line = f"- {note}"
        if line in text.splitlines():
            return note
        if text and not text.endswith("\n"):
            text += "\n"
        text += f"{line}\n"
        if len(text.strip()) > NOTES_CHARS:
            raise ValueError("Your memory notes are full. Remove some under Settings, Your Jarvis.")
        self._write(text)
        return note

    def replace(self, text: str, *, previous: str) -> None:
        """Save the user's edit, unless the notes changed after they were read for it."""
        if self.text() != previous:
            raise NotesChangedError("The notes changed while you were editing. Reload them and try again.")
        if len(text.strip()) > NOTES_CHARS:
            raise ValueError(f"Keep the notes to {NOTES_CHARS:,} characters.")
        if contains_secret(text):
            raise ValueError("I don't keep passwords or keys in your memory notes.")
        self._write(text)

    def text(self) -> str:
        """The whole file, as the user wrote it."""
        try:
            # An editor may save with a byte order mark.
            return self.path.read_text(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            return ""

    def _write(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self.path, text)
