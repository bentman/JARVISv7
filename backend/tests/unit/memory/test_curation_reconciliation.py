from __future__ import annotations

import json
from pathlib import Path

from backend.app.memory.curation import LifecycleState
from backend.app.memory.curation_contract import (
    GovernedMemoryKind,
    PersistedTurnEvidence,
    build_provisional_candidate,
    parse_model_proposals,
)
from backend.app.memory.curation_reconciliation import (
    REVIEW_ONLY_CONFIDENCE,
    REVIEW_ONLY_IMPORTANCE,
    ReconciliationCounts,
    ReviewOnlyCurationPolicy,
)
from backend.app.memory.semantic import SemanticMemory

from .facts import NOW


def _reconcile(policy: ReviewOnlyCurationPolicy, text: str) -> ReconciliationCounts:
    evidence = {"source_turn_id": "turn-1", "source_field": "transcript", "excerpt": text}
    reply = json.dumps({"candidates": [{"text": text, "evidence_refs": [evidence]}]})
    proposal = parse_model_proposals(reply)[0]
    turn = PersistedTurnEvidence(session_id="session-1", turn_id="turn-1", transcript=text, response_text=None)
    return policy.reconcile(
        proposal=proposal, candidate=build_provisional_candidate(proposal, (turn,)), observed_at=NOW
    )


def test_a_suggestion_is_stored_once_for_review(tmp_path: Path) -> None:
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    policy = ReviewOnlyCurationPolicy(memory)

    assert _reconcile(policy, "I live in Chicago.").pending_review_created == 1
    stored = memory.list_facts().value
    assert _reconcile(policy, "I live in Chicago.").duplicate_noops == 1

    assert memory.list_facts().value == stored
    assert stored is not None and len(stored) == 1
    fact = stored[0]
    assert fact.kind == GovernedMemoryKind.UNCLASSIFIED.value
    assert fact.state == LifecycleState.PENDING_REVIEW.value
    assert (fact.confidence, fact.importance) == (REVIEW_ONLY_CONFIDENCE, REVIEW_ONLY_IMPORTANCE)
    detail = memory.read_fact(fact.fact_id).value
    assert detail is not None
    assert (len(detail.evidence), len(detail.events)) == (1, 1)


def test_secrets_and_current_app_settings_are_never_stored(tmp_path: Path) -> None:
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    settings = ["initial-profile"]
    policy = ReviewOnlyCurationPolicy(memory, application_owned_values_provider=lambda: tuple(settings))
    settings[:] = ["switched-profile"]

    assert _reconcile(policy, "My API key is sk-abcdefghijklmnop1234.").rejected == 1
    assert _reconcile(policy, "The profile is switched-profile.").rejected == 1
    assert memory.list_facts().value == ()
