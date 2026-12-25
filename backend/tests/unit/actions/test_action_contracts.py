from __future__ import annotations

from typing import Any

import pytest
from backend.app.actions import (
    ActionCancellationRecord,
    ActionEvidence,
    ApprovalAuditRecord,
    AuthorizationContext,
    AuthorizationDecision,
    CapabilityDescriptor,
    CapabilityRegistry,
    DelegatedRunRecord,
    ExecutionResultRecord,
    ModelActionProposal,
)
from backend.app.actions.catalog import CapabilityObservation, build_descriptors
from backend.app.actions.contracts import validate_arguments

NOW = "2026-09-04T00:00:00+00:00"
ACTION = {"proposal_id": "proposal-1", "capability_id": "note-write"}
APPROVAL = {**ACTION, "approval_id": "approval-1", "outcome": "approved", "decided_by": "user", "decided_at": NOW}
EXECUTION = {**ACTION, "status": "success", "result": {"count": 2}, "started_at": NOW, "completed_at": NOW}
CANCELLATION = {**ACTION, "cancelled_by": "user", "cancelled_at": NOW}
RUN = {
    "run_id": "run-1", "kind": "agent", "target_id": "summarizer", "runtime": "internal",
    "status": "success", "session_id": "session-1", "turn_id": "turn-1",
}
PROCESS = {"subprocess": True, "argv_allowlist": ["git"], "env_passthrough": [], "working_root": "data"}
LIMITS = {
    "storage_roots": ["data"], "timeout_ms": 10000, "cancellable": True, "max_result_bytes": 16000, "process": PROCESS,
}


def _descriptor(**changes: Any) -> CapabilityDescriptor:
    values: dict[str, Any] = {
        "capability_id": "note-write",
        "source": "builtin",
        "provenance": "tests",
        "input_schema": {"type": "object"},
        "effect_class": "local_write",
        "readiness": "ready",
        "availability": "available",
        "authorization_rule": "allow",
        "execution_owner": "tests",
        "timeout_policy": {"timeout_ms": 10000},
        "cancellation_policy": {"cancellable": True},
        "result_schema": {"type": "object"},
        "artifact_evidence": {"records": ["action_proposals"]},
        "unavailable_explanation": "",
    }
    return CapabilityDescriptor(**{**values, **changes})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"execution_owner": ""}, "execution_owner"),
        ({"timeout_policy": {}}, "timeout_policy must declare timeout_ms"),
        ({"availability": "disabled"}, "unavailable_explanation"),
        ({"effect_class": "networkish"}, "effect_class must be one of"),
        ({"authorization_rule": "maybe"}, "authorization_rule must be one of"),
        # What a connected server says about itself is never taken as trusted.
        ({"metadata_claims": {"mcp_server": {"trusted": True}}}, "must remain untrusted"),
    ],
)
def test_an_incomplete_or_unknown_capability_is_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _descriptor(**change)


@pytest.mark.parametrize(
    ("effect_class", "limits", "message"),
    [
        ("privileged_execution", {}, "must declare boundaries"),
        ("privileged_execution", {**LIMITS, "storage_roots": []}, "must declare storage roots"),
        ("privileged_execution", {**LIMITS, "process": None}, "must declare process boundaries"),
        ("privileged_execution", {**LIMITS, "process": {**PROCESS, "subprocess": False}}, "must declare subprocess"),
        ("privileged_execution", {**LIMITS, "storage_roots": ["reports"]}, "one of the declared storage_roots"),
        ("privileged_execution", {**LIMITS, "process": {**PROCESS, "argv_allowlist": []}}, "must not be empty"),
        ("destructive_action", {**LIMITS, "cancellable": False}, "destructive_action capabilities must be cancellable"),
        ("local_write", {**LIMITS, "cancellable": False}, "process boundaries must be cancellable"),
        ("local_write", {**LIMITS, "storage_roots": ["/etc"]}, "storage_roots must be within"),
        ("local_write", {**LIMITS, "timeout_ms": 999}, "timeout_ms must match timeout_policy"),
    ],
)
def test_a_capability_that_runs_programs_must_declare_matching_limits(
    effect_class: str, limits: dict[str, Any], message: str
) -> None:
    registry = CapabilityRegistry()
    policy = {"cancellable": limits.get("cancellable", True)}

    with pytest.raises(ValueError, match=message):
        registry.register(_descriptor(effect_class=effect_class, boundaries=limits, cancellation_policy=policy))
    with pytest.raises(ValueError, match="cancellable must match"):
        registry.register(_descriptor(boundaries=LIMITS, cancellation_policy={"cancellable": False}))
    assert registry.snapshot() == []

    registry.register(_descriptor(effect_class="privileged_execution", boundaries=LIMITS))
    assert registry.get("note-write") is not None


def test_each_capability_is_registered_once_and_listed_in_order() -> None:
    registry = CapabilityRegistry()
    for capability_id in ("zeta", "alpha"):
        registry.register(_descriptor(capability_id=capability_id))

    with pytest.raises(ValueError, match="already registered: alpha"):
        registry.register(_descriptor(capability_id="alpha"))
    with pytest.raises(Exception, match="is not valid under any of the given schemas"):
        registry.register(_descriptor(capability_id="beta", input_schema={"type": "nonsense"}))
    assert [item["capability_id"] for item in registry.snapshot()] == ["alpha", "zeta"]


SEARCH = {"mode": "search", "topic": "tea", "queries": ["tea"]}


@pytest.mark.parametrize(
    ("capability_id", "arguments", "approved", "outcome", "reason"),
    [
        ("search-public-web", SEARCH, False, "allowed", "allows execution"),
        ("search-private-web", SEARCH, False, "approval_required", "operator approval is required"),
        ("search-private-web", SEARCH, True, "allowed", "allows execution"),
        ("search-public-web", {**SEARCH, "topic": ""}, False, "denied", "arguments[topic] violates minLength"),
        ("search-public-web", {}, False, "denied", "violates required: mode, topic, queries"),
        ("operator-config-write", {"fields": {}}, True, "denied", "The .env file is missing"),
        ("agent-invoke-off", {"prompt": "hi"}, True, "denied", "turned off"),
        ("agent-invoke-barred", {"prompt": "hi"}, True, "denied", "authorization rule denies"),
        ("missing", {}, True, "denied", "not registered"),
    ],
)
def test_an_action_runs_only_when_it_is_valid_available_and_permitted(
    capability_id: str, arguments: dict[str, Any], approved: bool, outcome: str, reason: str
) -> None:
    registry = CapabilityRegistry()
    observation = CapabilityObservation(
        search_providers=(("ddgs", True),),
        agents=(
            ("agent-invoke-off", "off", "Off", "local_read", "allow", 5000, True, "turned off", "disabled", {}),
            ("agent-invoke-barred", "barred", "Barred", "local_read", "deny", 5000, True, "", "available", {}),
        ),
    )
    for descriptor in build_descriptors(observation):
        registry.register(descriptor)
    context = AuthorizationContext("session-1", "turn-1", "conversation-turn", approved, "approval-1" if approved else None)

    decision = registry.authorize(ModelActionProposal("proposal-1", capability_id, arguments, "model", ""), context)

    assert (decision.outcome, decision.proposal_id, decision.capability_id) == (outcome, "proposal-1", capability_id)
    assert decision.approval_required is (outcome == "approval_required")
    assert decision.approval_id == ("approval-1" if approved and outcome == "allowed" else None)
    assert reason in decision.reason


def test_a_schema_pointing_to_another_site_is_not_fetched() -> None:
    schema = {"type": "object", "$ref": "https://invalid.example/schema"}

    assert validate_arguments(schema, {}) == ("arguments could not be validated against the declared schema",)


def test_every_step_of_an_action_is_kept_and_audited() -> None:
    audited: list[object] = []
    evidence = ActionEvidence(sink=audited.append)
    records = {
        "proposals": ModelActionProposal("proposal-1", "note-write", {"text": "hi"}, "model", "asked"),
        "authorization_decisions": AuthorizationDecision("proposal-1", "note-write", "allowed", "rule allows it"),
        "approvals": ApprovalAuditRecord(**APPROVAL),
        "executions": ExecutionResultRecord(**EXECUTION),
        "cancellations": ActionCancellationRecord(**CANCELLATION),
        "delegated_runs": DelegatedRunRecord(**RUN),
    }

    for record in records.values():
        evidence.record(record)

    for name, record in records.items():
        (kept,) = getattr(evidence, name)
        assert kept == record.to_dict() and kept
    # The capability service audits results itself, so sending them again would list them twice.
    assert audited == [records[name] for name in ("proposals", "authorization_decisions", "approvals", "cancellations")]


@pytest.mark.parametrize(
    ("record", "values", "message"),
    [
        (ExecutionResultRecord, {**EXECUTION, "status": "failure"}, "failure results must include error"),
        (ApprovalAuditRecord, {**APPROVAL, "outcome": "expired"}, "outcome must be one of"),
        (ApprovalAuditRecord, {**APPROVAL, "decided_by": ""}, "decided_by must be a non-empty string"),
        (DelegatedRunRecord, {**RUN, "status": "done"}, "status must be one of"),
    ],
)
def test_a_record_must_say_what_happened_and_who_decided(record: type, values: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        record(**values)
