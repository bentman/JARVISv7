from __future__ import annotations

import re

from backend.app.memory.curation import (
    EvidenceInput,
    GovernedEvidenceAuthority,
    GovernedFactInput,
    LifecycleState,
    OperationStatus,
)
from backend.app.memory.curation_contract import GovernedClaimIdentity, GovernedMemoryKind
from backend.app.memory.semantic import SemanticMemory

NOW = "2026-07-24T12:00:00+00:00"


def said(turn: int = 1) -> EvidenceInput:
    """Evidence that the user said it in a conversation."""
    return EvidenceInput(
        authority=GovernedEvidenceAuthority.DIRECT_USER_STATEMENT,
        observed_at=NOW,
        source_session_id="session-1",
        source_turn_id=f"turn-{turn}",
        source_field="transcript",
    )


def clicked(action: int = 1) -> EvidenceInput:
    """Evidence that the user acted on it in the app."""
    return EvidenceInput(
        authority=GovernedEvidenceAuthority.DIRECT_USER_ACTION,
        observed_at=NOW,
        action_id=f"action-{action}",
        action_surface="api",
        action_reason="reviewed",
    )


def fact(
    text: str = "The user lives in Chicago.",
    *,
    key: str = "claim.home_city",
    value: str | None = "Chicago",
    state: LifecycleState = LifecycleState.ACTIVE,
    evidence: EvidenceInput | None = None,
    confidence: float = 0.7,
) -> GovernedFactInput:
    evidence = evidence or said()
    return GovernedFactInput(
        text=text,
        identity=GovernedClaimIdentity(kind=GovernedMemoryKind.PERSONAL_FACT, claim_key=key),
        value_text=value,
        evidence_authority=evidence.authority,
        state=state,
        confidence=confidence,
        importance=0.6,
        evidence=(evidence,),
    )


def remember(memory: SemanticMemory, text: str, state: LifecycleState = LifecycleState.ACTIVE) -> str:
    """Store a fact that is unrelated to every other one, and return its id."""
    stored = memory.create_governed_fact(
        fact(text, key="claim." + "_".join(re.findall("[a-z0-9]+", text.lower())), value=text, state=state)
    )
    assert stored.status is OperationStatus.SUCCESS
    assert stored.value is not None
    return stored.value.fact_id
