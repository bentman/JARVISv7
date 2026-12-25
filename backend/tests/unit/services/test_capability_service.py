from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from backend.app.actions import catalog
from backend.app.actions.boundaries import ActionOperation
from backend.app.actions.catalog import (
    MEMORY_RECORD_CONFIRM,
    MEMORY_RECORD_FORGET,
    OPERATOR_CONFIG_WRITE,
    SEARCH_PRIVATE_WEB,
    SEARCH_PUBLIC_WEB,
    CapabilityObservation,
    ProviderObservation,
    build_descriptors,
)
from backend.app.actions.contracts import default_authorization
from backend.app.services.capability_service import (
    CapabilityService,
    CapabilityServiceError,
    build_agent_handlers,
    build_extension_handlers,
    mask_arguments,
)

READY = CapabilityObservation(
    search_providers=(("ddgs", True), ("searxng", True), ("tavily", False)),
    memory_service_present=True,
    memory_curation_present=True,
    provider_store_present=True,
    providers=(ProviderObservation("p1", "openai", "configured", True, False),),
    operator_config_present=True,
    operator_config_keys=("USE_DDGS", "TAVILY_API_KEY"),
)


def service(observation: CapabilityObservation = READY, **handlers) -> CapabilityService:
    state = {"observation": observation}
    instance = CapabilityService(observe=lambda: state["observation"], handlers=handlers)
    instance.observed = state  # type: ignore[attr-defined]
    return instance


def capability(catalog, capability_id: str):
    return next(item for item in catalog.capabilities if item.capability_id == capability_id)


def confirm_arguments() -> dict:
    return {"fact_id": "fact-1", "expected_revision": 1}


def test_catalog_reports_search_unavailable_once_every_provider_is_disabled() -> None:
    instance = service()
    assert capability(instance.catalog(), SEARCH_PUBLIC_WEB).availability == "available"

    instance.observed["observation"] = CapabilityObservation(  # type: ignore[attr-defined]
        search_providers=(("ddgs", False), ("searxng", False), ("tavily", False))
    )
    entry = capability(instance.catalog(), SEARCH_PUBLIC_WEB)

    assert entry.availability == "disabled"
    assert entry.readiness == "unavailable"
    assert "Enable DDGS, SearXNG, or Tavily" in entry.unavailable_explanation


# Approval interrupts only where the effect class says authority or reversibility changes.
# The one exception a class cannot express is named here rather than asserted per capability.
POSTURE_OVERRIDES = {SEARCH_PRIVATE_WEB: "requires_approval"}


def test_every_builtin_capability_follows_the_declared_approval_posture() -> None:
    assert {item.capability_id: item.authorization_rule for item in build_descriptors(READY)} == {
        item.capability_id: POSTURE_OVERRIDES.get(item.capability_id, default_authorization(item.effect_class))
        for item in build_descriptors(READY)
    }


def test_every_operator_drivable_capability_has_an_executor_or_names_its_owner() -> None:
    # A catalog entry the operator surface offers must be drivable; anything else must name a
    # specific owner instead of a generic module, so the panel can say what drives it.
    from backend.app.services.capability_service import build_capability_handlers

    instance = service()
    instance._handlers = build_capability_handlers(
        memory_service_provider=lambda: object(),
        operator_config=object(),
        provider_store_factory=lambda: object(),
        env_file=object(),
    )
    instance._handlers.update(build_extension_handlers(extension_service_provider=lambda: object()))
    instance._handlers.update(build_agent_handlers(
        agent_registry_provider=lambda: SimpleNamespace(profiles=lambda: []),
        engine_provider=lambda: None,
    ))

    unwired = [
        entry
        for entry in instance.catalog().capabilities
        if entry.approval_mode == "same_turn" and not entry.executable
    ]

    assert unwired == []


def test_a_direct_operator_action_observes_its_declared_deadline(monkeypatch) -> None:
    # The proposal path and the operator path must mean the same thing by `timeout_ms`.
    monkeypatch.setattr(catalog, "MEMORY_TIMEOUT_MS", 50)
    instance = service()
    observed: dict[str, bool] = {}

    def slow() -> dict[str, bool]:
        for _ in range(200):
            operation = next(iter(instance._active.values()), None)
            if operation is not None and operation.cancel.is_set():
                observed["cancelled"] = True
                return {"stopped": True}
            time.sleep(0.01)
        return {"stopped": False}

    result = instance.execute_operator_action(
        MEMORY_RECORD_FORGET, {"fact_id": "fact-1", "expected_revision": 1}, slow
    )

    assert observed.get("cancelled") is True
    assert result == {"stopped": True}


def test_one_unregisterable_descriptor_is_reported_without_taking_the_catalog_offline() -> None:
    # privileged_execution without boundaries is refused at registration; the rest must still serve.
    broken = CapabilityObservation(
        search_providers=READY.search_providers,
        memory_service_present=True,
        agents=(("agent-invoke-broken", "broken", "Broken", "privileged_execution", "requires_approval", 1000, True, "", "available", {}),),
    )
    instance = service(broken)

    catalog = instance.catalog()

    assert [item["capability_id"] for item in catalog.problems] == ["agent-invoke-broken"]
    assert "boundaries" in catalog.problems[0]["reason"]
    assert capability(catalog, MEMORY_RECORD_CONFIRM).availability == "available"


def _agent_service(profile, engine, extension_handler=None) -> CapabilityService:
    registry = SimpleNamespace(profiles=lambda: [profile], get=lambda _id: profile)
    effect = "privileged_execution" if profile.runtime_kind == "acp" else "local_read"
    rule = "requires_approval" if profile.runtime_kind == "acp" else "allow"
    process = (
        {"subprocess": True, "argv_allowlist": ["agent-bin"], "env_passthrough": [],
         "working_root": "data"}
        if profile.runtime_kind == "acp"
        else {}
    )
    instance = service(
        CapabilityObservation(
            agents=(("agent-invoke-summarizer", "summarizer", "Summarizer", effect, rule, 1000, True, "", "available", process),)
        )
    )
    instance.bind_handler_provider(
        lambda: build_agent_handlers(
            agent_registry_provider=lambda: registry, engine_provider=lambda: engine,
            extension_handler=extension_handler,
        )
    )
    return instance


def test_an_agent_capability_outside_a_turn_runs_as_its_own_direct_turn() -> None:
    profile = SimpleNamespace(
        profile_id="summarizer", invocation_modes=("direct",), runtime_kind="internal"
    )
    calls = []
    engine = SimpleNamespace(
        in_turn_mode=lambda turn_id: None,
        run_agent=lambda profile, prompt, mode, operation: calls.append(mode) or SimpleNamespace(
            to_dict=lambda: {"agent_id": profile.profile_id, "status": "success", "output": {"response": prompt}}
        ),
    )
    instance = _agent_service(profile, engine)

    assert capability(instance.catalog(), "agent-invoke-summarizer").executable is True
    assert capability(instance.catalog(), "agent-invoke-summarizer").label == "Run agent summarizer"
    view = instance.propose(
        capability_id="agent-invoke-summarizer",
        arguments={"prompt": "summarize this"},
        proposed_by="operator",
        reason="operator asked for a summary",
    )

    assert view.status == "success"
    assert view.execution["result"]["output"] == {"response": "summarize this"}
    assert calls == ["direct"]


def test_an_acp_runtime_agent_runs_through_its_definitions_prompt_operation() -> None:
    from backend.app.services.extension_runtime_service import operation_id

    profile = SimpleNamespace(
        profile_id="summarizer", invocation_modes=("direct",), runtime_kind="acp",
        runtime={"kind": "acp", "adapter_id": "coder"}, instructions="Be brief.",
    )
    prompts = []

    def acp_prompt(arguments, operation):
        prompts.append(arguments["prompt"])
        return {"run_id": "run-1", "output": {"text": "done"}}

    handlers = {operation_id("acp:coder", "prompt"): acp_prompt}
    instance = _agent_service(profile, engine=None, extension_handler=handlers.get)

    view = instance.invoke_operator_capability(
        capability_id="agent-invoke-summarizer",
        arguments={"prompt": "fix it"},
        proposed_by="operator",
        reason="operator asked",
    )

    assert view.status == "success"
    assert view.execution["result"]["output"] == {"text": "done"}
    assert prompts == ["Be brief.\n\nfix it"]


def test_turn_boundary_capabilities_are_refused_at_the_api_edge() -> None:
    instance = service()

    with pytest.raises(CapabilityServiceError) as excinfo:
        instance.propose(
            capability_id=SEARCH_PUBLIC_WEB,
            arguments={"mode": "search", "topic": "weather", "queries": ["weather"]},
            proposed_by="operator",
            reason="operator asked",
        )

    assert excinfo.value.status_code == 409
    assert excinfo.value.error == "turn_boundary_capability"


def test_an_outcome_unknown_execution_is_not_recorded_as_an_ordinary_failure() -> None:
    # SessionCallOutcomeUnknownError means a timeout or cancellation left the shared session
    # mechanism (backend/app/actions/sessions.py, used by MCP/ACP extension invocation)
    # unable to tell whether the far side already executed the call. Collapsing this
    # into "failure" - as _run used to, since it had no case for it - reads to an
    # operator as "this did not happen" and could encourage repeating a call that may
    # have already run.
    from backend.app.actions.sessions import SessionCallOutcomeUnknownError

    def handler(_args: dict, _op: ActionOperation) -> dict:
        raise SessionCallOutcomeUnknownError("a timeout left the outcome unknown")

    instance = service(**{MEMORY_RECORD_CONFIRM: handler})  # type: ignore[arg-type]

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments=confirm_arguments(),
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.status == "outcome_unknown", (
        "an unknown outcome must not be reported the same way as a genuine failure"
    )
    assert view.execution["status"] == "outcome_unknown"
    assert view.execution["error"]


def test_approval_executes_exactly_once_and_a_second_decision_is_refused() -> None:
    calls: list[dict] = []
    instance = service(**{MEMORY_RECORD_FORGET: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value, arg-type]
    parked = instance.propose(
        capability_id=MEMORY_RECORD_FORGET,
        arguments=confirm_arguments(),
        proposed_by="model",
        reason="model proposed forgetting",
    )

    executed = instance.decide(
        proposal_id=parked.proposal_id, outcome="approved", decided_by="operator"
    )

    assert (executed.outcome, executed.status) == ("allowed", "success")
    assert len(calls) == 1
    assert instance.pending() == []

    with pytest.raises(CapabilityServiceError) as excinfo:
        instance.decide(proposal_id=parked.proposal_id, outcome="approved", decided_by="operator")
    assert excinfo.value.error in {"already_decided", "unknown_proposal"}
    assert len(calls) == 1


def test_a_denied_decision_never_executes() -> None:
    calls: list[dict] = []
    instance = service(**{MEMORY_RECORD_FORGET: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value, arg-type]
    parked = instance.propose(
        capability_id=MEMORY_RECORD_FORGET,
        arguments=confirm_arguments(),
        proposed_by="model",
        reason="model proposed forgetting",
    )

    view = instance.decide(
        proposal_id=parked.proposal_id, outcome="denied", decided_by="operator", reason="no"
    )

    assert view.status == "denied"
    assert calls == []
    assert instance.pending() == []


def test_approval_reauthorizes_against_state_that_changed_while_parked() -> None:
    calls: list[dict] = []
    instance = service(**{MEMORY_RECORD_FORGET: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value, arg-type]
    parked = instance.propose(
        capability_id=MEMORY_RECORD_FORGET,
        arguments=confirm_arguments(),
        proposed_by="model",
        reason="model proposed forgetting",
    )

    instance.observed["observation"] = CapabilityObservation(memory_service_present=False)  # type: ignore[attr-defined]
    view = instance.decide(
        proposal_id=parked.proposal_id, outcome="approved", decided_by="operator"
    )

    assert view.status == "denied"
    assert calls == []


def test_cancellation_of_a_parked_proposal_prevents_execution() -> None:
    calls: list[dict] = []
    instance = service(**{MEMORY_RECORD_FORGET: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value, arg-type]
    parked = instance.propose(
        capability_id=MEMORY_RECORD_FORGET,
        arguments=confirm_arguments(),
        proposed_by="model",
        reason="model proposed forgetting",
    )

    assert instance.cancel(parked.proposal_id) is True
    assert instance.cancel(parked.proposal_id) is False
    assert calls == []
    assert any(record["kind"] == "action_cancellation" for record in instance.audit().records)


def test_a_cancelled_handler_records_a_cancelled_execution() -> None:
    def handler(args: dict, op: ActionOperation) -> dict:
        op.cancel.set()
        return {"ok": True}

    instance = service(**{MEMORY_RECORD_CONFIRM: handler})  # type: ignore[arg-type]

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments=confirm_arguments(),
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.status == "cancelled"
    assert view.execution["status"] == "cancelled"


def test_handler_failures_are_sanitized_before_they_reach_the_audit() -> None:
    def handler(args: dict, op: ActionOperation) -> dict:
        raise OSError("C:/private/memory.sqlite is locked by internal-vectorizer")

    instance = service(**{MEMORY_RECORD_CONFIRM: handler})  # type: ignore[arg-type]

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments=confirm_arguments(),
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.status == "failure"
    assert view.execution["error"] == "capability execution failed"
    for prohibited in ("C:/private", "internal-vectorizer", "sqlite"):
        assert prohibited not in str(instance.audit().records)


def test_a_capability_without_a_handler_fails_instead_of_silently_succeeding() -> None:
    instance = service()

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments=confirm_arguments(),
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.status == "failure"
    assert view.execution["error"] == "capability has no application-owned execution handler"


def test_invalid_arguments_are_denied_before_any_handler_runs() -> None:
    calls: list[dict] = []
    instance = service(**{MEMORY_RECORD_CONFIRM: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value, arg-type]

    view = instance.propose(
        capability_id=MEMORY_RECORD_CONFIRM,
        arguments={"fact_id": "fact-1"},
        proposed_by="operator",
        reason="operator confirmed the fact",
    )

    assert view.outcome == "denied"
    assert "expected_revision" in view.reason
    assert calls == []


def test_operator_config_secret_fields_are_masked() -> None:
    masked = mask_arguments(
        OPERATOR_CONFIG_WRITE, {"fields": {"USE_DDGS": "true", "TAVILY_API_KEY": "tvly-secret"}}
    )

    assert masked["fields"] == {"USE_DDGS": "true", "TAVILY_API_KEY": "***"}


def test_the_pending_store_is_bounded() -> None:
    instance = service(**{MEMORY_RECORD_FORGET: lambda args, op: {"ok": True}})  # type: ignore[arg-type]

    for index in range(12):
        instance.propose(
            capability_id=MEMORY_RECORD_FORGET,
            arguments={"fact_id": f"fact-{index}", "expected_revision": 1},
            proposed_by="model",
            reason="model proposed forgetting",
        )

    assert len(instance.pending()) == 8


def test_operator_action_authorizes_executes_and_records_on_one_path() -> None:
    instance = service()

    result = instance.execute_operator_action(
        MEMORY_RECORD_FORGET, confirm_arguments(), lambda: {"forgotten": True}
    )

    assert result == {"forgotten": True}
    kinds = [record["kind"] for record in instance.audit(limit=100).records]
    assert kinds.count("action_proposal") == 1
    assert kinds.count("authorization_decision") == 1
    assert kinds.count("approval_record") == 1
    assert kinds.count("execution_result") == 1
    approval = next(r for r in instance.audit().records if r["kind"] == "approval_record")
    assert approval["record"]["decided_by"] == "operator_api"
    execution = next(r for r in instance.audit().records if r["kind"] == "execution_result")
    assert execution["record"]["result"] == {"forgotten": True}


def test_operator_action_records_a_failure_then_reraises_the_owning_error() -> None:
    instance = service()

    def explode() -> dict:
        raise ValueError("stale fact revision")

    with pytest.raises(ValueError, match="stale fact revision"):
        instance.execute_operator_action(MEMORY_RECORD_FORGET, confirm_arguments(), explode)

    execution = next(r for r in instance.audit().records if r["kind"] == "execution_result")
    assert execution["record"]["status"] == "failure"
    assert execution["record"]["error"] == "stale fact revision"


def test_operator_action_still_refuses_an_unregistered_capability() -> None:
    instance = service()

    with pytest.raises(CapabilityServiceError) as excinfo:
        instance.execute_operator_action("no-such-capability", {}, lambda: {"ok": True})

    assert excinfo.value.status_code == 403
