from __future__ import annotations

import json
from typing import Any

import pytest
from backend.app.memory.curation_contract import (
    PROVISIONAL_MEMORY_KIND,
    EvidenceAuthority,
    PersistedTurnEvidence,
    ProposalContractError,
    build_provisional_candidate,
    build_provisional_candidates,
    parse_model_proposals,
)

_SAID = "I live in Chicago."


def _evidence(turn_id: str = "turn-1", **changes: object) -> dict[str, Any]:
    return {"source_turn_id": turn_id, "source_field": "transcript", "excerpt": _SAID, **changes}


def _candidate(*evidence: dict[str, Any], **extra: object) -> dict[str, Any]:
    return {"text": "The user lives in Chicago.", "evidence_refs": list(evidence) or [_evidence()], **extra}


def _reply(*candidates: dict[str, Any]) -> str:
    return json.dumps({"candidates": list(candidates)})


def _turn(turn_id: str = "turn-1", *, transcript: str = _SAID, failure: str | None = None) -> PersistedTurnEvidence:
    return PersistedTurnEvidence(
        session_id="session-1", turn_id=turn_id, transcript=transcript, response_text=None, failure_reason=failure
    )


def test_a_memory_the_model_suggests_carries_the_users_own_words() -> None:
    proposal = parse_model_proposals(f" \n{_reply(_candidate())}\t ")[0]
    candidate = build_provisional_candidate(proposal, [_turn()])

    assert candidate.text == "The user lives in Chicago."
    assert candidate.kind == PROVISIONAL_MEMORY_KIND
    assert candidate.evidence_refs[0].authority is EvidenceAuthority.DIRECT_USER_STATEMENT


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ('{"candidates":[],"candidates":[]}', "duplicate"),
        ('{"candidates":[],"unknown":true}', "fields"),
        ('{"candidates":[]} trailing', None),
        ('```json\n{"candidates":[]}\n```', None),
        ("[]", None),
        (_reply({"text": "x", "evidence_refs": []}), None),
        (_reply(_candidate(kind="personal_fact")), "candidate fields"),
        (_reply(_candidate(_evidence(unknown="value"))), "evidence reference fields"),
        (_reply(_candidate(_evidence(source_field="response_text"))), "source_field must be transcript"),
    ],
)
def test_a_reply_in_any_other_shape_is_refused(reply: str, reason: str | None) -> None:
    with pytest.raises(ProposalContractError, match=reason):
        parse_model_proposals(reply)


@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        (_turn("another-turn"), "allowlist"),
        (_turn(transcript="I live elsewhere."), "exact persisted-field substring"),
        (_turn(failure="runtime_error"), "failed turns"),
    ],
)
def test_a_suggestion_must_quote_what_the_user_said(turn: PersistedTurnEvidence, reason: str) -> None:
    proposal = parse_model_proposals(_reply(_candidate()))[0]
    with pytest.raises(ProposalContractError, match=reason):
        build_provisional_candidate(proposal, [turn])


def test_suggestions_are_told_apart_by_the_quote_behind_them() -> None:
    turns = [_turn("turn-1"), _turn("turn-2")]

    def build(*quoted: str) -> set[str]:
        proposals = parse_model_proposals(_reply(*(_candidate(_evidence(turn_id)) for turn_id in quoted)))
        return {candidate.claim_key for candidate in build_provisional_candidates(proposals, turns)}

    assert len(build("turn-1", "turn-2")) == 2
    with pytest.raises(ProposalContractError, match="operator disambiguation"):
        build("turn-1", "turn-1")
