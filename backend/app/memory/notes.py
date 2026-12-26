"""The user's memory notes: one small file every conversation reads.

The user owns the file and may edit it at any time, so it is read afresh for each turn.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.app.core.paths import DATA_DIR

MEMORY_NOTE_TOOL = "remember"
NOTES_PATH = DATA_DIR / "memory" / "MEMORY.md"
# The notes travel in every prompt, so they have to stay small.
NOTES_CHARS = 4000
_SAVED = "Saved to memory:"


def saved_line(note: str) -> str:
    return f"{_SAVED} {note}"


def without_saved_lines(text: str) -> str:
    """Only the application may report a save: a model that reads the line will write it without saving."""
    return re.sub(rf"\s*{_SAVED}[^\n]*", "", text).strip()


class MemoryNotes:
    def __init__(self, path: Path = NOTES_PATH) -> None:
        self.path = path

    def read(self) -> str:
        return self._text().strip()[:NOTES_CHARS]

    def add(self, note: str) -> str:
        """Keep one fact on its own line and return it as saved."""
        note = " ".join(note.split())
        if not note:
            raise ValueError("There was nothing to remember.")
        text = self._text()
        line = f"- {note}"
        if line in text.splitlines():
            return note
        if text and not text.endswith("\n"):
            text += "\n"
        text += f"{line}\n"
        if len(text.strip()) > NOTES_CHARS:
            raise ValueError("Your memory notes are full. Remove some lines from MEMORY.md first.")
        self.ensure().write_text(text, encoding="utf-8")
        return note

    def ensure(self) -> Path:
        """The notes file, created empty when there is none."""
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.touch()
        return self.path

    def _text(self) -> str:
        try:
            # An editor may save with a byte order mark.
            return self.path.read_text(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            return ""
