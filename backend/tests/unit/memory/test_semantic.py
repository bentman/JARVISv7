from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest
from backend.app.memory.curation import LifecycleState, OperationStatus
from backend.app.memory.semantic import SEMANTIC_SCHEMA_VERSION, SemanticMemory, text_to_vector

from .facts import clicked, fact, remember

_FIRST_VERSION = """
    CREATE TABLE semantic_fact (
        fact_id TEXT PRIMARY KEY,
        text TEXT NOT NULL,
        source_session_id TEXT,
        source_turn_id TEXT,
        source_field TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'fact',
        confidence REAL,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        vectorizer_id TEXT NOT NULL,
        vector_dim INTEGER NOT NULL,
        vector_blob BLOB NOT NULL,
        text_hash TEXT NOT NULL
    );
    CREATE UNIQUE INDEX idx_semantic_fact_hash ON semantic_fact(text_hash);
"""


def _first_version(path: Path, *, with_fts: bool = True) -> None:
    """A database as the first release wrote it, holding one fact."""
    with sqlite3.connect(path) as conn:
        conn.executescript(_FIRST_VERSION)
        conn.execute(
            "INSERT INTO semantic_fact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "old-fact", "Old reactor fact", "old-session", "old-turn", "response_text",
                "2026-07-01T00:00:00+00:00", "2026-07-02T00:00:00+00:00", "fact", 0.8, '{"old":true}',
                "old-vectorizer", 2, np.array([0.25, 0.75], dtype="<f4").tobytes(), "old-hash",
            ),
        )
        if with_fts:
            conn.execute("CREATE VIRTUAL TABLE semantic_fact_fts USING fts5(text, tokenize='unicode61')")
            conn.execute("INSERT INTO semantic_fact_fts(rowid, text) SELECT rowid, text FROM semantic_fact")
    conn.close()


def _dump(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [str(conn.execute("PRAGMA user_version").fetchone()[0]), *conn.iterdump()]
    finally:
        conn.close()


def _found(memory: SemanticMemory, query: str, n: int = 5) -> list[str]:
    return [entry.text for entry in memory.search_lexical(query, n)]


@pytest.mark.parametrize("indexed", [True, False], ids=["word index", "no word index"])
def test_a_memory_is_found_by_its_words(tmp_path: Path, indexed: bool) -> None:
    memory = SemanticMemory(tmp_path / "new" / "memory.sqlite")
    assert memory.supports_fts
    remember(memory, "The quick brown fox AND the lazy dog")
    remember(memory, "Sphinx of black quartz")
    memory.supports_fts = indexed

    assert _found(memory, "fox") == ["The quick brown fox AND the lazy dog"]
    assert _found(memory, "QUARTZ") == ["Sphinx of black quartz"]
    assert _found(memory, "AND") == ["The quick brown fox AND the lazy dog"]
    assert _found(memory, "dog fox") == (["The quick brown fox AND the lazy dog"] if indexed else [])
    assert _found(memory, "elephant") == _found(memory, "  ") == []


def test_the_closest_memories_come_first(tmp_path: Path) -> None:
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    closest_first = [" ".join(("morning coffee", "toast", "jam", "eggs", "tea")[:words]) for words in range(1, 6)]
    for text in reversed(closest_first):
        remember(memory, text)

    found = memory.search_vector(text_to_vector("morning coffee"), n=4)

    assert [entry.text for entry, _ in found] == closest_first[:4]
    assert found[0][1] == pytest.approx(1.0)
    assert memory.search_vector(text_to_vector("  ")) == []


@pytest.mark.parametrize("indexed", [True, False], ids=["word index", "no word index"])
def test_only_confirmed_current_memories_are_used(tmp_path: Path, indexed: bool) -> None:
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    remember(memory, "note waiting", LifecycleState.PENDING_REVIEW)
    remember(memory, "note disputed", LifecycleState.DISPUTED)
    memory.forget_fact(remember(memory, "note forgotten"), expected_revision=1, evidence=clicked())
    original = memory.create_governed_fact(fact("note outdated")).value
    assert original is not None
    memory.correct_fact(
        original.fact_id, expected_revision=1, evidence=clicked(),
        replacement=fact("replacement", value="new", evidence=clicked()),
    )
    expired, unknown = remember(memory, "note expired"), remember(memory, "note unknown")
    with memory._get_conn() as conn:
        conn.execute("UPDATE semantic_fact SET expires_at = '2020-01-01T00:00:00+00:00' WHERE fact_id = ?", (expired,))
        conn.execute("UPDATE semantic_fact SET kind = 'from_the_future' WHERE fact_id = ?", (unknown,))
    remember(memory, "note current")
    memory.supports_fts = indexed

    assert _found(memory, "note", n=1) == ["note current"]
    assert {entry.text for entry, _ in memory.search_vector(text_to_vector("note"), n=20)} == {
        "note current", "replacement",
    }


def test_an_unreadable_database_finds_nothing_instead_of_failing_the_turn(tmp_path: Path) -> None:
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    memory.db_path.write_bytes(b"this is not a database" * 100)

    assert memory.search_lexical("anything") == []
    assert memory.search_vector(text_to_vector("anything")) == []


@pytest.mark.parametrize("with_fts", [True, False], ids=["word index", "no word index"])
def test_memories_from_the_first_release_survive_the_upgrade(tmp_path: Path, with_fts: bool) -> None:
    path = tmp_path / "memory.sqlite"
    _first_version(path, with_fts=with_fts)

    memory = SemanticMemory(path)

    entry = memory.search_lexical("reactor")[0]
    assert (entry.fact_id, entry.text, entry.metadata) == ("old-fact", "Old reactor fact", {"old": True})
    assert np.frombuffer(entry.vector_blob, dtype="<f4").tolist() == [0.25, 0.75]
    detail = memory.read_fact("old-fact").value
    assert detail is not None
    assert (detail.fact.state, detail.fact.evidence_authority) == ("active", "legacy_unknown")
    assert [item.source_turn_id for item in detail.evidence] == ["old-turn"]
    disputed = memory.dispute_fact("old-fact", expected_revision=1, evidence=clicked())
    assert disputed.status is OperationStatus.CONFLICT

    before = _dump(path)
    assert before[0] == str(SEMANTIC_SCHEMA_VERSION)
    assert SemanticMemory(path).schema_error is None
    assert _dump(path) == before


def test_memories_and_jobs_from_the_second_release_survive_the_upgrade(tmp_path: Path) -> None:
    path = tmp_path / "memory.sqlite"
    memory = SemanticMemory(path)
    memory.update_policy(automatic_curation_enabled=True, expected_revision=1)
    fact_id = remember(memory, "Lives in Chicago")
    memory.enqueue_curation_job(session_id="session-1", artifact_ref="session.json", policy_revision=2)
    before = memory.read_fact(fact_id), memory.read_policy(), memory.read_curation_job("session-1")
    with memory._get_conn() as conn:
        added = [
            row["name"] for row in conn.execute("PRAGMA table_info(semantic_curation_job)")
            if row["name"].startswith("result_")
        ]
        for column in added:
            conn.execute(f"ALTER TABLE semantic_curation_job DROP COLUMN {column}")
        conn.execute("PRAGMA user_version = 2")

    upgraded = SemanticMemory(path)

    assert added
    assert upgraded.schema_error is None
    assert (upgraded.read_fact(fact_id), upgraded.read_policy(), upgraded.read_curation_job("session-1")) == before


@pytest.mark.parametrize(
    ("statement", "reason"),
    [
        ("PRAGMA user_version = 99", "unsupported semantic schema version 99"),
        ("CREATE TABLE semantic_fact (fact_id TEXT PRIMARY KEY, text TEXT)", "unrecognized or partial"),
    ],
    ids=["from a newer release", "damaged"],
)
def test_a_database_it_does_not_understand_is_left_alone(tmp_path: Path, statement: str, reason: str) -> None:
    path = tmp_path / "memory.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(statement)
    conn.close()
    before = _dump(path)

    memory = SemanticMemory(path)

    assert memory.schema_error is not None and reason in memory.schema_error
    assert memory.create_governed_fact(fact()).status is OperationStatus.UNAVAILABLE
    assert _dump(path) == before


def test_an_upgrade_that_fails_halfway_leaves_the_old_database_intact(tmp_path: Path) -> None:
    class Interrupted(SemanticMemory):
        def _create_governance_schema(self, conn: sqlite3.Connection) -> None:
            super()._create_governance_schema(conn)
            raise RuntimeError("interrupted")

    path = tmp_path / "memory.sqlite"
    _first_version(path, with_fts=False)
    before = _dump(path)

    assert Interrupted(path).schema_error == "interrupted"
    assert _dump(path) == before
