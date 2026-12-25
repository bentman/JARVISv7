from __future__ import annotations

import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from backend.app.memory.curation import (
    CorrectionResult,
    CurationValidationError,
    FactDetail,
    LifecycleState,
    OperationStatus,
    StoreResult,
)
from backend.app.memory.curation_contract import GovernedClaimIdentity, GovernedMemoryKind
from backend.app.memory.semantic import SemanticMemory

from .facts import clicked, fact, remember, said


@pytest.fixture
def memory(tmp_path: Path) -> SemanticMemory:
    return SemanticMemory(tmp_path / "memory.sqlite")


def _detail(memory: SemanticMemory, fact_id: str) -> FactDetail:
    detail = memory.read_fact(fact_id).value
    assert detail is not None
    return detail


def _contents(memory: SemanticMemory) -> tuple[object, ...]:
    """Everything a refused change must leave alone."""
    facts = memory.list_facts().value
    assert facts is not None
    return memory.read_content_revision().value, facts, [_detail(memory, item.fact_id) for item in facts]


def _correct(memory: SemanticMemory, fact_id: str, text: str) -> StoreResult[CorrectionResult]:
    return memory.correct_fact(
        fact_id, expected_revision=1, replacement=fact(text, value=text, evidence=clicked()), evidence=clicked()
    )


def test_memories_are_listed_by_state_kind_and_text(memory: SemanticMemory) -> None:
    waiting = remember(memory, "Lives in Chicago", LifecycleState.PENDING_REVIEW)
    remember(memory, "Was born in Chicago")
    remember(memory, "Drives a truck", LifecycleState.PENDING_REVIEW)
    before = _contents(memory)

    listed = memory.list_facts(
        state=LifecycleState.PENDING_REVIEW, kind=GovernedMemoryKind.PERSONAL_FACT, query="Chicago", limit=10
    ).value

    assert listed is not None and [item.fact_id for item in listed] == [waiting]
    assert memory.list_facts(kind=GovernedMemoryKind.USER_PREFERENCE).value == ()
    assert _contents(memory) == before
    assert memory.list_facts(limit=101).status is OperationStatus.INVALID
    assert memory.list_facts(state="unknown").status is OperationStatus.INVALID  # type: ignore[arg-type]
    assert memory.list_facts(kind="personal_fact").status is OperationStatus.INVALID  # type: ignore[arg-type]


def test_hearing_something_again_strengthens_it_and_a_contradiction_waits_for_review(memory: SemanticMemory) -> None:
    first = memory.create_governed_fact(fact()).value
    assert first is not None

    assert memory.create_governed_fact(fact()).status is OperationStatus.NO_CHANGE
    for count, text in ((2, first.text), (3, "Chicago is home.")):
        again = memory.create_governed_fact(fact(text, evidence=said(count), confidence=0.9)).value
        assert again is not None
        assert (again.fact_id, again.reinforcement_count, again.confidence) == (first.fact_id, count, 0.9)
    assert [event.event_type for event in _detail(memory, first.fact_id).events] == ["created", "reinforced", "reinforced"]

    moved = memory.create_governed_fact(fact("The user lives in Milwaukee.", value="Milwaukee", evidence=said(4)))
    assert moved.status is OperationStatus.REVIEW_REQUIRED
    assert moved.value is not None and moved.value.state == LifecycleState.PENDING_REVIEW.value
    assert _detail(memory, first.fact_id).fact.state == LifecycleState.ACTIVE.value

    before = _contents(memory)
    assert memory.create_governed_fact(fact(key="claim.birth_city", evidence=said(5))).status is OperationStatus.CONFLICT
    assert _contents(memory) == before


def test_the_same_memory_saved_twice_at_once_is_stored_once(memory: SemanticMemory) -> None:
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda turn: memory.create_governed_fact(fact(f"Home is Chicago ({turn}).", evidence=said(turn))), (1, 2)
        ))

    assert [result.status for result in results] == [OperationStatus.SUCCESS] * 2
    facts = memory.list_facts().value
    assert facts is not None and [item.reinforcement_count for item in facts] == [2]
    assert len(_detail(memory, facts[0].fact_id).evidence) == 2
    assert memory.read_content_revision().value == 2


@pytest.mark.parametrize(
    "steps",
    [
        [("confirm", "active"), ("dispute", "disputed"), ("confirm", "active"), ("forget", "forgotten")],
        [("dispute", "disputed"), ("forget", "forgotten")],
        [("forget", "forgotten")],
    ],
    ids=["through every state", "from disputed", "from review"],
)
def test_the_user_can_confirm_dispute_and_forget_but_not_undo_forgetting(
    memory: SemanticMemory, steps: list[tuple[str, str]]
) -> None:
    fact_id = remember(memory, "Lives in Chicago", LifecycleState.PENDING_REVIEW)

    for revision, (action, state) in enumerate(steps, start=1):
        changed = getattr(memory, f"{action}_fact")(fact_id, expected_revision=revision, evidence=clicked(revision))
        assert changed.status is OperationStatus.SUCCESS
        assert (changed.value.state, changed.value.revision) == (state, revision + 1)
        assert memory.read_content_revision().value == revision + 1

    events = _detail(memory, fact_id).events
    assert [event.resulting_state for event in events] == ["pending_review", *(state for _, state in steps)]
    undo = memory.confirm_fact(fact_id, expected_revision=len(steps) + 1, evidence=clicked(9))
    assert undo.status is OperationStatus.CONFLICT


def test_a_review_needs_the_latest_version_and_a_user_action(memory: SemanticMemory) -> None:
    fact_id = remember(memory, "Lives in Chicago", LifecycleState.PENDING_REVIEW)
    before = _contents(memory)

    outdated = memory.confirm_fact(fact_id, expected_revision=2, evidence=clicked())
    only_said = memory.confirm_fact(fact_id, expected_revision=1, evidence=said(2))

    assert outdated.status is OperationStatus.CONFLICT
    assert only_said.status is OperationStatus.INVALID
    assert _contents(memory) == before


def test_a_correction_replaces_the_old_memory_and_records_who_made_it(memory: SemanticMemory) -> None:
    created = memory.create_governed_fact(fact()).value
    assert created is not None

    corrected = _correct(memory, created.fact_id, "Milwaukee")

    assert corrected.status is OperationStatus.SUCCESS and corrected.value is not None
    old, new = corrected.value.original, corrected.value.replacement
    assert (old.state, old.superseded_by_fact_id) == (LifecycleState.SUPERSEDED.value, new.fact_id)
    assert (new.state, new.text) == (LifecycleState.ACTIVE.value, "Milwaukee")
    assert memory.read_content_revision().value == 2
    assert [event.event_type for event in _detail(memory, new.fact_id).events] == ["created", "correction_replacement"]
    evidence = _detail(memory, new.fact_id).evidence[0]
    assert (evidence.authority, evidence.action_id) == ("direct_user_action", "action-1")
    assert _detail(memory, old.fact_id).events[-1].related_fact_id == new.fact_id


def test_a_correction_that_cannot_finish_changes_nothing(tmp_path: Path) -> None:
    class Interrupted(SemanticMemory):
        @staticmethod
        def _insert_event(conn: sqlite3.Connection, *, event_type: str, **details: object) -> None:
            if event_type == "corrected":
                raise RuntimeError("interrupted")
            SemanticMemory._insert_event(conn, event_type=event_type, **details)  # type: ignore[arg-type]

    memory = Interrupted(tmp_path / "memory.sqlite")
    remember(memory, "Taken")
    created = memory.create_governed_fact(fact()).value
    assert created is not None
    before = _contents(memory)

    assert _correct(memory, created.fact_id, "Taken").status is OperationStatus.CONFLICT
    assert _correct(memory, created.fact_id, "Milwaukee").status is OperationStatus.UNAVAILABLE
    assert _contents(memory) == before


def test_automatic_memory_is_off_until_turned_on(memory: SemanticMemory) -> None:
    policy = memory.read_policy().value
    assert policy is not None
    assert (policy.automatic_curation_enabled, policy.revision) == (False, 1)

    enabled = memory.update_policy(automatic_curation_enabled=True, expected_revision=1).value
    assert enabled is not None
    assert (enabled.automatic_curation_enabled, enabled.revision) == (True, 2)
    outdated = memory.update_policy(automatic_curation_enabled=False, expected_revision=1)
    assert outdated.status is OperationStatus.CONFLICT
    unchanged = memory.update_policy(automatic_curation_enabled=True, expected_revision=2)
    assert unchanged.status is OperationStatus.NO_CHANGE


def test_a_locked_database_is_reported_as_busy(memory: SemanticMemory) -> None:
    lock = sqlite3.connect(memory.db_path)
    try:
        lock.execute("BEGIN IMMEDIATE")
        blocked = memory.update_policy(automatic_curation_enabled=True, expected_revision=1)
    finally:
        lock.rollback()
        lock.close()

    assert blocked.status is OperationStatus.BUSY
    policy = memory.read_policy().value
    assert policy is not None and policy.revision == 1


def test_malformed_memories_are_refused() -> None:
    with pytest.raises(CurationValidationError, match="timezone"):
        replace(said(), observed_at="2026-07-24T12:00:00")
    with pytest.raises(CurationValidationError, match="finite"):
        replace(fact(), confidence=math.nan)
    with pytest.raises(CurationValidationError, match="application-owned"):
        replace(fact(), identity=GovernedClaimIdentity(kind="personal_fact", claim_key="claim.x"))  # type: ignore[arg-type]
