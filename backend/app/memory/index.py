"""Full-text search over saved conversations.

The turn files are the only record. The index is rebuilt from them as they change, so writing or
deleting a conversation needs no step here and the index file can be removed at any time.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.core.paths import DATA_DIR

MEMORY_SEARCH_TOOL = "search_memory"
_QUESTION_CHARS = 200
_ANSWER_CHARS = 500


class ConversationIndex:
    def __init__(self, turns_dir: Path = DATA_DIR / "turns", db_path: Path = DATA_DIR / "memory" / "index.sqlite") -> None:
        self.turns_dir = turns_dir
        self.db_path = db_path

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, str]]:
        """The exchanges that match best, each with the question, the answer, and the date."""
        words = dict.fromkeys(word for word in re.findall(r"\w+", query.lower()) if len(word) > 1)
        if not words:
            return []
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as db, db:
            self._refresh(db)
            rows = db.execute(
                "SELECT turn.asked, exchange.question, exchange.answer FROM exchange "
                "JOIN turn ON turn.id = exchange.rowid WHERE exchange MATCH ? ORDER BY bm25(exchange) LIMIT ?",
                (" OR ".join(f'"{word}"' for word in words), limit),
            ).fetchall()
        return [
            {"date": asked, "user": question[:_QUESTION_CHARS], "assistant": answer[:_ANSWER_CHARS]}
            for asked, question, answer in rows
        ]

    def _refresh(self, db: sqlite3.Connection) -> None:
        db.execute("CREATE TABLE IF NOT EXISTS turn (id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime INTEGER, asked TEXT)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS exchange USING fts5(question, answer, tokenize='porter unicode61')")
        saved = {path.relative_to(self.turns_dir).as_posix(): path.stat().st_mtime_ns for path in self.turns_dir.glob("*/*.json")}
        indexed = {path: (row, mtime) for row, path, mtime in db.execute("SELECT id, path, mtime FROM turn")}
        for path, (row, mtime) in indexed.items():
            if saved.get(path) != mtime:
                db.execute("DELETE FROM exchange WHERE rowid = ?", (row,))
                db.execute("DELETE FROM turn WHERE id = ?", (row,))
        for path, mtime in saved.items():
            if path in indexed and indexed[path][1] == mtime:
                continue
            try:
                turn = TurnArtifact.from_json((self.turns_dir / path).read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            asked = min(turn.phase_timestamps.values(), default="")[:10]
            row = db.execute("INSERT INTO turn (path, mtime, asked) VALUES (?, ?, ?)", (path, mtime, asked)).lastrowid
            # An answer drawn from a search only repeats what is already indexed.
            if turn.answered and "memory-search" not in turn.tools_invoked:
                db.execute(
                    "INSERT INTO exchange (rowid, question, answer) VALUES (?, ?, ?)",
                    (row, turn.transcript, turn.response_text),
                )
