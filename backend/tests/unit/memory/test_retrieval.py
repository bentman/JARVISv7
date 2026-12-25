from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.memory.curation import OperationStatus, StoreResult
from backend.app.memory.episodic import EpisodicEntry, EpisodicMemory
from backend.app.memory.retrieval import RetrievalManager, RetrievedFact
from backend.app.memory.semantic import SemanticEntry, SemanticMemory
from backend.app.memory.write_policy import WritePolicy

from .facts import NOW, remember


class _Cache:
    """Holds what Redis would, so these run where Redis does not."""

    def __init__(self) -> None:
        self.saved: dict[str, str] = {}
        self.broken = False

    def is_available(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        if self.broken:
            raise ConnectionError("connection lost")
        return self.saved.get(key)

    def set(self, key: str, value: str, ttl: int) -> bool:
        if self.broken:
            raise ConnectionError("connection lost")
        self.saved[key] = value
        return True


@pytest.fixture
def episodic(tmp_path: Path) -> EpisodicMemory:
    return EpisodicMemory(base_dir=tmp_path / "episodic", sessions_base_dir=tmp_path / "sessions")


@pytest.fixture
def semantic(tmp_path: Path) -> SemanticMemory:
    return SemanticMemory(tmp_path / "memory.sqlite")


def _said(episodic: EpisodicMemory, turn_id: str, reply: str) -> None:
    turn = TurnArtifact(
        turn_id=turn_id, session_id="session-1", input_modality="text", final_state="IDLE",
        transcript="hello", response_text=reply,
    )
    assert episodic.write_entry(turn, WritePolicy()) is not None


def _retrieve(query: str | None, n: int = 5, **sources: Any) -> list[RetrievedFact]:
    return RetrievalManager().retrieve(query, n, **sources)


def test_past_conversations_are_recalled_by_recency_or_keyword(episodic: EpisodicMemory) -> None:
    _said(episodic, "turn-1", "The capital of France is Paris.")

    recent, matched = _retrieve(None, episodic=episodic), _retrieve("Paris", episodic=episodic)

    assert [fact.content for fact in recent] == [fact.content for fact in matched] == ["The capital of France is Paris."]
    assert (recent[0].relevance_method, matched[0].relevance_method) == ("recency", "keyword")
    assert _retrieve("Berlin", episodic=episodic) == []


def test_facts_and_conversations_are_both_recalled_even_when_worded_the_same(
    episodic: EpisodicMemory, semantic: SemanticMemory
) -> None:
    _said(episodic, "turn-1", "London is rainy.")
    fact_id = remember(semantic, "London is rainy.")
    remember(semantic, "Unrelated")

    found = _retrieve("London", n=2, episodic=episodic, semantic=semantic)

    assert [fact.content for fact in found] == ["London is rainy."] * 2
    by_source = {fact.source_kind: fact for fact in found}
    assert by_source["episodic"].turn_id == "turn-1"
    assert by_source["semantic"].semantic_fact_id == fact_id
    assert by_source["semantic"].relevance_method == "lexical+vector"


def test_a_repeated_question_is_answered_from_the_cache_until_memory_changes(
    episodic: EpisodicMemory, semantic: SemanticMemory
) -> None:
    cache = _Cache()

    def ask() -> list[RetrievedFact]:
        return _retrieve("reactor", cache_manager=cache, episodic=episodic, semantic=semantic)

    remember(semantic, "reactor one")
    first = ask()
    assert first[0].source_evidence_refs and first[0].retrieval_scores
    assert ask() == first
    assert len(cache.saved) == 1

    remember(semantic, "reactor two")
    assert {fact.content for fact in ask()} == {"reactor one", "reactor two"}
    for turn_id, reply in (("turn-1", "The reactor is stable."), ("turn-2", "The reactor is warm.")):
        _said(episodic, turn_id, reply)
        assert reply in {fact.content for fact in ask()}

    key = list(cache.saved)[-1]
    cache.saved[key] = json.dumps([{**json.loads(cache.saved[key])[0], "content": "from the cache"}])
    assert [fact.content for fact in ask()] == ["from the cache"]


def test_an_answer_cached_while_a_source_was_missing_is_not_reused(episodic: EpisodicMemory, semantic: SemanticMemory) -> None:
    cache = _Cache()
    _said(episodic, "turn-1", "General Kenobi, a long reply.")

    assert _retrieve(None, cache_manager=cache, semantic=semantic) == []
    assert len(cache.saved) == 1
    assert [fact.turn_id for fact in _retrieve(None, cache_manager=cache, episodic=episodic, semantic=semantic)] == ["turn-1"]


_CACHED = {"turn_id": "t", "session_id": "s", "content": "wrong", "source_field": "text", "relevance_method": "vector"}


@pytest.mark.parametrize(
    "cached",
    [
        "{not json",
        json.dumps({"facts": []}),
        json.dumps(["wrong"]),
        json.dumps([{**_CACHED, "source_kind": "unsupported"}]),
        json.dumps([{**_CACHED, "source_kind": "semantic"}]),
        json.dumps([{**_CACHED, "source_evidence_refs": [{"unexpected": "field"}]}]),
        json.dumps([{**_CACHED, "source_evidence_refs": "wrong"}]),
        json.dumps([{**_CACHED, "retrieval_scores": "wrong"}]),
        json.dumps([{**_CACHED, "retrieval_scores": {"rrf_score": None}}]),
        json.dumps([{**_CACHED, "confidence": float("nan")}]),
        None,
    ],
)
def test_a_damaged_or_unreachable_cache_falls_back_to_memory(episodic: EpisodicMemory, cached: str | None) -> None:
    cache = _Cache()
    _said(episodic, "turn-1", "Stored in memory.")
    _retrieve("memory", cache_manager=cache, episodic=episodic)
    if cached is None:
        cache.broken = True
    else:
        cache.saved = dict.fromkeys(cache.saved, cached)

    found = _retrieve("memory", cache_manager=cache, episodic=episodic)

    assert [fact.content for fact in found] == ["Stored in memory."]


class _Ranked:
    """Returns exact search positions, which real stores cannot be told to produce."""

    def __init__(self, lexical: list[SemanticEntry], vector: list[SemanticEntry]) -> None:
        self.lexical, self.vector = lexical, vector

    def read_content_revision(self) -> StoreResult[int]:
        return StoreResult(OperationStatus.SUCCESS, 1)

    def search_lexical(self, query: str, n: int = 5) -> list[SemanticEntry]:
        return self.lexical

    def search_vector(self, query_vector: object, n: int = 5) -> list[tuple[SemanticEntry, float]]:
        return [(entry, 0.5) for entry in self.vector]


_WEAKEST = SemanticEntry(
    fact_id="fact-z", text="same", source_session_id="s", source_turn_id="t", source_field="transcript",
    created_at=NOW, updated_at=NOW, kind="personal_fact", confidence=0.2, metadata={}, vectorizer_id="v",
    vector_dim=1, vector_blob=b"", text_hash="h", evidence_authority="legacy_unknown", state="active",
    importance=0.2, reinforcement_count=1,
)


def test_a_fact_matched_both_ways_outranks_a_better_supported_one() -> None:
    twice = _WEAKEST
    once = replace(_WEAKEST, fact_id="fact-a", evidence_authority="direct_user_action")

    found = _retrieve("same", semantic=_Ranked([twice], [twice, once]))

    assert [fact.semantic_fact_id for fact in found] == ["fact-z", "fact-a"]
    assert found[0].retrieval_scores is not None
    assert found[0].retrieval_scores["rrf_score"] == pytest.approx(2 / 61)


@pytest.mark.parametrize(
    "better",
    [
        {"evidence_authority": "imported_record"},
        {"confidence": 0.9, "importance": 0.1},
        {"importance": 0.9, "reinforcement_count": 0},
        {"reinforcement_count": 4, "updated_at": "2020-01-01T00:00:00+00:00"},
        {"updated_at": "2099-01-01T00:00:00+00:00"},
        {"fact_id": "fact-a"},
    ],
    ids=lambda better: next(iter(better)),
)
def test_equally_matched_facts_are_ordered_by_how_well_supported_they_are(better: dict[str, Any]) -> None:
    winner = replace(_WEAKEST, **{"fact_id": "fact-zz", **better})

    for lexical, vector in ((winner, _WEAKEST), (_WEAKEST, winner)):
        found = _retrieve("same", semantic=_Ranked([lexical], [vector]))
        assert found[0].semantic_fact_id == winner.fact_id


def test_what_the_user_said_ranks_between_what_they_confirmed_and_what_was_inferred() -> None:
    class Conversation:
        def read_content_revision(self) -> str:
            return "1"

        def retrieve_by_keyword(self, query: str, n: int = 5) -> list[EpisodicEntry]:
            return [EpisodicEntry("turn", "session", NOW, "same", None, [], NOW)]

    confirmed = replace(_WEAKEST, evidence_authority="direct_user_action")
    inferred = replace(_WEAKEST, evidence_authority="assistant_inference")

    assert [
        _retrieve("same", episodic=Conversation(), semantic=_Ranked([entry], []))[0].source_kind
        for entry in (confirmed, inferred)
    ] == ["semantic", "episodic"]
