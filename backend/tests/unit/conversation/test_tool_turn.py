"""The turn engine selects, governs, and grounds one extension capability per turn."""

from __future__ import annotations

from typing import Any

import pytest
from backend.app.actions.catalog import CapabilityObservation
from backend.app.artifacts import storage
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.cognition.prompt_chat_renderer import render_flat_prompt
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.memory.index import ConversationIndex
from backend.app.memory.notes import MemoryNotes
from backend.app.runtimes.llm.base import LLMBase, ToolCall, ToolCallResult
from backend.app.services.capability_service import CapabilityService, build_capability_handlers
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.session_service import turn_summary

pytestmark = [pytest.mark.turn]

WRITE = "extension-write"
READ = "extension-read"


class ToolModel(LLMBase):
    """A model that selects a tool the first time it is offered any."""

    def __init__(self, call: ToolCall | None = None, answer: str = "Grounded answer.") -> None:
        self.call = call
        self.answer = answer
        self.offered: list[tuple[str, ...]] = []
        self.grounded: list[Any] = []

    def generate(self, prompt: str, **kwargs: object) -> str:
        return self.answer

    def generate_envelope(self, envelope, **kwargs):
        self.grounded.append(envelope)
        return self.answer

    def generate_structured(self, envelope, schema):
        return '{"action":"none","topic":"","queries":[],"private":false,"message":""}'

    def generate_with_tools(self, envelope, tools, **kwargs) -> ToolCallResult:
        self.offered.append(tuple(tool.name for tool in tools))
        if self.call is None:
            return ToolCallResult(text=self.answer)
        call, self.call = self.call, None
        return ToolCallResult(call=call)

    def is_available(self) -> bool:
        return True

    def runtime_name(self) -> str:
        return "tool-model"

    def context_window(self) -> int:
        return 8192


class PlainModel(ToolModel):
    """A runtime with no tool protocol at all."""

    generate_with_tools = LLMBase.generate_with_tools


class Runtime:
    """Stands in for ExtensionRuntimeService's model-facing catalog."""

    def __init__(self, entries: list[dict[str, Any]] | None = None) -> None:
        self.entries = entries if entries is not None else [
            {"capability_id": READ, "extension_id": "mcp:probe", "name": "discover",
             "input_schema": {"type": "object"}},
            {"capability_id": WRITE, "extension_id": "tool:writer", "name": "run",
             "input_schema": {"type": "object"}},
        ]
        self.runs = type("Runs", (), {"list": staticmethod(lambda: [])})()
        self.hooks = type("Hooks", (), {"emit": staticmethod(lambda *a, **k: [])})()

    def tool_catalog(self) -> list[dict[str, Any]]:
        return list(self.entries)


def _capabilities(results: dict[str, Any] | None = None, observe=None) -> CapabilityService:
    from backend.app.actions.contracts import (
        CapabilityDescriptor,
        default_authorization,
    )

    outcomes = results or {}

    def descriptor(capability_id: str, effect: str) -> CapabilityDescriptor:
        return CapabilityDescriptor(
            capability_id=capability_id, source="test", provenance="test",
            input_schema={"type": "object"}, effect_class=effect, readiness="ready",  # type: ignore[arg-type]
            availability="available", execution_owner="backend.extension_runtime",
            authorization_rule=default_authorization(effect),  # type: ignore[arg-type]
            timeout_policy={"timeout_ms": 5000}, cancellation_policy={"cancellable": True},
            result_schema={"type": "object"}, artifact_evidence={"records": True},
            unavailable_explanation="",
            boundaries={"storage_roots": ["data"], "timeout_ms": 5000, "cancellable": True,
                        "max_result_bytes": 64000},
            metadata_claims={"definition": {"sha256": "abc", "trusted": False}},
        )

    def handler(capability_id: str):
        def run(arguments: dict[str, Any], _operation: Any) -> dict[str, Any]:
            outcome = outcomes.get(capability_id, {"ok": True})
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return run

    service = CapabilityService(
        observe=observe or (lambda: CapabilityObservation(extension_catalog_present=True))
    )
    service.bind_extensions(lambda: [
        (descriptor(READ, "external_read"), handler(READ)),
        (descriptor(WRITE, "external_write"), handler(WRITE)),
    ])
    return service


def engine_at(tmp_path, model, runtime=None, capabilities=None):
    manager = SessionManager(
        turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions"
    )
    engine = TurnEngine(
        stt=None, tts=None, llm=model,
        session_manager=manager, llm_coordinator=LLMExecutionCoordinator(),
        capability_service=capabilities or _capabilities(),
        extension_runtime=runtime if runtime is not None else Runtime(),
    )
    return engine, manager


@pytest.mark.parametrize("model", [ToolModel(), PlainModel()], ids=["chooses-no-tool", "cannot-call-tools"])
def test_an_ordinary_question_is_answered_without_running_anything(tmp_path, model):
    engine, manager = engine_at(tmp_path, model)

    turn = engine.run_text_turn("Hello there")

    assert turn.response_text == "Grounded answer."
    assert bool(model.offered) is not isinstance(model, PlainModel)
    artifact = manager.turn_artifacts[0]
    assert (artifact.action_proposals, artifact.tools_invoked) == ([], [])


def test_an_allowed_capability_runs_and_grounds_its_result(tmp_path):
    model = ToolModel(call=ToolCall(READ, {}))
    engine, manager = engine_at(tmp_path, model)

    turn = engine.run_text_turn("Look something up")

    artifact = manager.turn_artifacts[0]
    assert artifact.tools_invoked == [READ]
    assert [record["capability_id"] for record in artifact.action_execution_results] == [READ]
    assert artifact.action_execution_results[0]["status"] == "success"
    # The result re-enters the prompt as untrusted tool_result context.
    grounded = model.grounded[-1]
    assert any(segment.content_type == "tool_result" for segment in grounded.segments)
    assert turn.response_text == "Grounded answer."


def test_a_capability_needing_approval_asks_first_and_does_not_run(tmp_path):
    capabilities = _capabilities()
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(WRITE, {})), capabilities=capabilities)

    turn = engine.run_text_turn("Write something")

    assert "Reply yes to confirm" in turn.response_text
    artifact = manager.turn_artifacts[0]
    assert artifact.action_execution_results == []
    assert artifact.authorization_decisions[0]["outcome"] == "approval_required"
    assert artifact.tools_invoked == []
    # The question is one approval inbox entry, not only conversation text.
    [pending] = capabilities.pending()
    proposal_id = artifact.action_proposals[0]["proposal_id"]
    assert (pending.proposal_id, pending.origin, pending.label) == (proposal_id, "conversation", "Run tool:writer run")
    assert engine.pending_approval()["proposal_id"] == proposal_id
    # Its governance evidence reaches the shared audit, not only the turn artifact.
    kinds = [record["kind"] for record in reversed(capabilities.audit(limit=10).records) if record["proposal_id"] == proposal_id]
    assert kinds == ["action_proposal", "authorization_decision"]


def test_confirming_on_the_next_turn_executes_and_records_the_approval(tmp_path):
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(WRITE, {})))
    engine.run_text_turn("Write something")

    turn = engine.run_text_turn("yes")

    artifact = manager.turn_artifacts[1]
    assert engine.capability_service.pending() == [], "a spoken or typed answer settles the shared entry"
    assert [record["outcome"] for record in artifact.approval_records] == ["approved"]
    assert artifact.action_execution_results[0]["status"] == "success"
    assert artifact.tools_invoked == [WRITE]
    assert turn.failure_reason is None


def test_declining_records_a_denial_and_runs_nothing(tmp_path):
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(WRITE, {})))
    engine.run_text_turn("Write something")

    turn = engine.run_text_turn("no")

    assert turn.response_text == "Cancelled."
    artifact = manager.turn_artifacts[1]
    assert [record["outcome"] for record in artifact.approval_records] == ["denied"]
    assert artifact.action_execution_results == []


def test_an_unanswered_approval_lapses_at_the_turn_boundary(tmp_path):
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(WRITE, {})))
    engine.run_text_turn("Write something")

    engine.run_text_turn("something else entirely")

    artifact = manager.turn_artifacts[1]
    assert engine.capability_service.pending() == [], "a lapsed approval must leave the shared inbox"
    assert engine.pending_approval() is None
    assert artifact.action_cancellations[0]["cancelled_by"] == "turn_boundary"
    assert artifact.action_execution_results == []


@pytest.mark.parametrize(("outcome", "status", "reply"), [("approved", "success", "Grounded answer."), ("denied", "denied", "Cancelled.")])
def test_an_approval_the_conversation_asked_for_can_be_decided_from_the_actions_panel(tmp_path, outcome, status, reply):
    capabilities = _capabilities()
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(WRITE, {})), capabilities=capabilities)
    engine.run_text_turn("Write something", origin="desktop")
    proposal_id = manager.turn_artifacts[0].action_proposals[0]["proposal_id"]

    view = capabilities.decide(proposal_id=proposal_id, outcome=outcome, decided_by="operator_api")

    assert view.status == status
    decision_turn = manager.turn_artifacts[1]
    assert (manager.turn_artifacts[0].origin, decision_turn.origin) == ("desktop", "panel")
    assert decision_turn.response_text == reply, "the decision is answered in the conversation"
    assert decision_turn.approval_records[0]["decided_by"] == "operator"
    [settled] = turn_summary(decision_turn)["actions"]
    assert (settled["proposal_id"], settled["status"]) == (proposal_id, status), (
        "the history must show the outcome in the turn that settled it"
    )
    assert capabilities.pending() == [] and engine.pending_approval() is None
    with pytest.raises(Exception, match="no pending action"):
        capabilities.decide(proposal_id=proposal_id, outcome=outcome, decided_by="operator_api")


def test_a_failing_capability_is_explained_rather_than_hidden(tmp_path):
    capabilities = _capabilities({READ: RuntimeError("connection refused")})
    engine, manager = engine_at(tmp_path, ToolModel(call=ToolCall(READ, {})), capabilities=capabilities)

    turn = engine.run_text_turn("Look something up")

    assert "could not complete" in turn.response_text.casefold()
    assert manager.turn_artifacts[0].action_execution_results[0]["status"] == "failure"


def test_a_rejected_tool_offer_still_answers_and_records_why(tmp_path):
    class Rejecting(ToolModel):
        def generate_with_tools(self, envelope, tools, **kwargs):
            raise RuntimeError("llama.cpp chat completion failed: failed to parse grammar")

    engine, manager = engine_at(tmp_path, Rejecting())

    turn = engine.run_text_turn("Hello there")

    assert turn.response_text == "Grounded answer."
    assert "failed to parse grammar" in manager.turn_artifacts[0].runtime_context["tool_selection_error"]


def test_only_one_capability_runs_per_turn(tmp_path):
    class Greedy(ToolModel):
        def generate_with_tools(self, envelope, tools, **kwargs):
            self.offered.append(tuple(tool.name for tool in tools))
            return ToolCallResult(call=ToolCall(READ, {}))

    engine, manager = engine_at(tmp_path, Greedy())
    engine.run_text_turn("Look something up")

    assert manager.turn_artifacts[0].tools_invoked == [READ]


DEFAULT_AGENTS = {"helper": (["as_tool"], "none"), "direct-only": (["direct"], "none")}


def _agent_engine(tmp_path, model, agents_by_id=None, states=None, fields=None, runtime=None):
    """An engine with file-backed agents.

    `states` maps extension ids to overlay states; `fields` adds profile fields per agent id.
    """
    from types import SimpleNamespace

    import yaml
    from backend.app.agents.registry import AgentRegistry
    from backend.app.services.capability_service import build_agent_handlers

    agents = tmp_path / "config" / "agents"
    agents.mkdir(parents=True)
    for profile_id, (modes, approval) in (agents_by_id or DEFAULT_AGENTS).items():
        (agents / f"{profile_id}.yaml").write_text(yaml.safe_dump({
            "profile_id": profile_id, "display_name": profile_id.title(),
            "purpose": "Helps with notes", "instructions": "Answer briefly.",
            "invocation_modes": modes, "capability_ids": [], "memory_scope": "none",
            "approval_class": approval, "timeout_ms": 5000, "cancellable": True,
            "output_contract": {"type": "object"},
            **(fields or {}).get(profile_id, {}),
        }), encoding="utf-8")
    overlay_states = states if states is not None else {}
    overlay = SimpleNamespace(
        read=lambda extension_id: SimpleNamespace(state=overlay_states[extension_id])
        if extension_id in overlay_states
        else None
    )
    registry = AgentRegistry(tmp_path / "config", overlay=overlay)
    capabilities = _capabilities(observe=lambda: CapabilityObservation(
        extension_catalog_present=True, agents=tuple(registry.to_capability_records()),
    ))
    engine, manager = engine_at(
        tmp_path, model, runtime=runtime if runtime is not None else Runtime([]),
        capabilities=capabilities,
    )
    engine.agent_registry = registry
    capabilities.bind_handler_provider(lambda: build_agent_handlers(
        agent_registry_provider=lambda: registry, engine_provider=lambda: engine,
    ))
    return engine, manager


def test_an_as_tool_agent_runs_inside_the_proposing_turn_with_delegated_run_evidence(tmp_path):
    model = ToolModel(call=ToolCall("agent-invoke-helper", {"prompt": "tidy my notes"}))
    engine, manager = _agent_engine(tmp_path, model)

    turn = engine.run_text_turn("Tidy my notes")

    assert model.offered[0] == ("agent-invoke-helper",)
    assert turn.response_text == "Grounded answer."
    artifact = manager.turn_artifacts[0]
    assert len(manager.turn_artifacts) == 1
    assert [record["status"] for record in artifact.action_execution_results] == ["success"]
    [run] = artifact.delegated_runs
    assert (run["kind"], run["target_id"], run["runtime"], run["mode"], run["status"]) == (
        "agent", "helper", "internal", "as_tool", "success",
    )
    assert run["turn_id"] == artifact.turn_id


def test_an_as_tool_agent_call_is_refused_outside_the_turn_that_proposed_it(tmp_path):
    engine, _ = _agent_engine(tmp_path, ToolModel())
    profile = engine.agent_registry.get("helper")

    with pytest.raises(RuntimeError, match="inside the turn that delegated it"):
        engine.run_agent(profile, "tidy", mode="as_tool", operation=None)


def test_an_addressed_agent_answers_the_turn_with_router_evidence(tmp_path):
    model = ToolModel(answer="Agent answer.")
    engine, manager = _agent_engine(tmp_path, model, {"notes": (["router_selected"], "none")})

    turn = engine.run_text_turn("Notes, tidy these bullets")

    assert turn.response_text == "Agent answer."
    assert model.offered == [], "a routed turn is answered by the agent, not offered tools"
    artifact = manager.turn_artifacts[0]
    assert artifact.runtime_context["agent_route"] == {
        "outcome": "selected", "profile_id": "notes", "reason": "",
    }
    [run] = artifact.delegated_runs
    assert (run["target_id"], run["mode"], run["status"]) == ("notes", "router_selected", "success")
    assert [proposal["proposed_by"] for proposal in artifact.action_proposals] == ["router"]


def test_a_routed_agent_that_needs_approval_asks_first_and_answers_on_yes(tmp_path):
    model = ToolModel(answer="Agent answer.")
    engine, manager = _agent_engine(tmp_path, model, {"notes": (["router_selected"], "standard")})

    asked = engine.run_text_turn("Notes, tidy these bullets")
    answered = engine.run_text_turn("yes")

    assert asked.response_text == "May I hand this to Notes? Reply yes to confirm."
    assert manager.turn_artifacts[0].delegated_runs == []
    assert answered.response_text == "Agent answer."
    second = manager.turn_artifacts[1]
    assert [record["outcome"] for record in second.approval_records] == ["approved"]
    assert [run["mode"] for run in second.delegated_runs] == ["router_selected"]
    assert manager.turn_artifacts[0].agent is None, "the question itself comes from the assistant"
    assert second.agent == {"profile_id": "notes", "display_name": "Notes"}, "the reply is attributed to the agent"


def test_an_addressed_agent_that_is_disabled_falls_back_to_the_assistant(tmp_path):
    engine, manager = _agent_engine(
        tmp_path, ToolModel(), {"notes": (["router_selected"], "none")},
        states={"agent:notes": "disabled"},
    )

    turn = engine.run_text_turn("Notes, tidy these bullets")

    assert turn.response_text == "Grounded answer."
    artifact = manager.turn_artifacts[0]
    assert artifact.runtime_context["agent_route"] == {
        "outcome": "unavailable", "profile_id": "notes", "reason": "Agent is disabled.",
    }
    assert artifact.delegated_runs == []


def test_a_handoff_routes_every_turn_to_the_agent_until_the_user_returns(tmp_path):
    from unittest.mock import MagicMock

    model = ToolModel(answer="Agent answer.")
    engine, manager = _agent_engine(tmp_path, model, {"notes": (["handoff"], "none")})
    engine.search_service = MagicMock()

    started = engine.run_text_turn("Talk to Notes")
    handed = engine.run_text_turn("search the web for the meeting agenda")
    ended = engine.run_text_turn("Back to JARVIS")

    assert started.response_text.startswith("You're now talking to Notes.")
    assert handed.response_text == "Agent answer."
    engine.search_service.operation.assert_not_called()
    assert [run["mode"] for run in manager.turn_artifacts[1].delegated_runs] == ["handoff"]
    assert manager.turn_artifacts[1].agent == {"profile_id": "notes", "display_name": "Notes"}, "a handed-off reply names its agent"
    assert manager.turn_artifacts[2].agent is None, "back with JARVIS, replies are the assistant's again"
    assert ended.response_text == "Back to JARVIS."
    assert engine.active_handoff() is None
    assert [
        event["event"]
        for artifact in manager.turn_artifacts
        for event in artifact.runtime_context.get("agent_handoff", [])
    ] == ["started", "ended"]


def test_a_handoff_to_an_agent_that_needs_approval_starts_only_on_yes(tmp_path):
    engine, manager = _agent_engine(
        tmp_path, ToolModel(answer="Agent answer."), {"notes": (["handoff"], "standard")}
    )

    asked = engine.run_text_turn("Hand me over to Notes")
    assert asked.response_text == "May I hand you over to Notes? Reply yes to confirm."
    assert engine.active_handoff() is None

    engine.run_text_turn("yes")
    handoff = engine.active_handoff()
    assert handoff is not None and handoff.approval_id

    handed = engine.run_text_turn("tidy these bullets")
    assert handed.response_text == "Agent answer."
    third = manager.turn_artifacts[2]
    assert [record["status"] for record in third.action_execution_results] == ["success"]
    assert [run["mode"] for run in third.delegated_runs] == ["handoff"]


def test_a_handoff_ends_and_says_why_when_the_agent_becomes_unavailable(tmp_path):
    states: dict[str, str] = {}
    engine, manager = _agent_engine(
        tmp_path, ToolModel(), {"notes": (["handoff"], "none")}, states=states
    )
    engine.run_text_turn("Talk to Notes")

    states["agent:notes"] = "disabled"
    turn = engine.run_text_turn("tidy these bullets")

    assert turn.response_text.startswith("Notes is no longer available (Agent is disabled.)")
    assert turn.response_text.endswith("Grounded answer.")
    assert engine.active_handoff() is None
    assert manager.turn_artifacts[1].runtime_context["agent_handoff"] == [
        {"event": "ended", "profile_id": "notes", "reason": "Agent is disabled."}
    ]


@pytest.mark.parametrize("scope", ["none", "working"])
def test_an_agent_reads_the_conversation_only_when_its_scope_allows(tmp_path, scope):
    model = ToolModel(answer="Agent answer.")
    engine, _ = _agent_engine(
        tmp_path, model, {"notes": (["router_selected"], "none")}, fields={"notes": {"memory_scope": scope}},
    )
    engine.notes = MemoryNotes(tmp_path / "MEMORY.md")
    engine.notes.add("Keeps bees.")
    engine.run_text_turn("hello there")

    engine.run_text_turn("Notes, tidy these bullets")

    assert bool(model.grounded[-1].history) is (scope == "working")
    assert ("Keeps bees." in render_flat_prompt(model.grounded[-1])) is (scope == "working")


def test_the_model_saves_a_note_says_so_and_later_turns_read_it(tmp_path):
    notes = MemoryNotes(tmp_path / "MEMORY.md")
    capabilities = CapabilityService(
        observe=lambda: CapabilityObservation(memory_notes_present=True),
        handlers=build_capability_handlers(memory_notes=notes),
    )
    model = ToolModel(call=ToolCall("remember", {"note": "Prefers metric units."}), answer="Will do.")
    manager = SessionManager(session_id="now", turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")
    engine = TurnEngine(
        stt=None, tts=None, llm=model, session_manager=manager, capability_service=capabilities, notes=notes,
    )

    saved = engine.run_text_turn("I prefer metric units.")

    assert saved.response_text == "Will do.\n\nSaved to memory: Prefers metric units."
    assert manager.turn_artifacts[0].tools_invoked == ["memory-note-save"]

    # The user owns the file, so the next turn reads what is in it now.
    notes.path.write_text(notes.path.read_text(encoding="utf-8") + "- Lives in Leeds.\n", encoding="utf-8")
    engine.run_text_turn("How far is a mile?")
    assert "Lives in Leeds." in manager.turn_artifacts[1].final_prompt_text
    model.answer = "Sure. Saved to memory: Lives on Mars."
    assert engine.run_text_turn("I live on Mars.").response_text == "Sure."
    model.call = ToolCall("remember", {"note": "password: hunter2"})

    refused = engine.run_text_turn("Remember my password: hunter2")

    assert "hunter2" not in notes.read() and "Saved to memory" not in refused.response_text


def test_the_model_can_look_up_an_earlier_conversation(tmp_path):
    turns = tmp_path / "turns"
    storage.write_turn_artifact(TurnArtifact(
        turn_id="old", session_id="garden", input_modality="text", final_state="IDLE",
        transcript="My tomatoes are called Brandywine.", response_text="Noted.",
    ), turns)
    capabilities = CapabilityService(
        observe=lambda: CapabilityObservation(conversation_index_present=True),
        handlers=build_capability_handlers(conversation_index=ConversationIndex(turns, tmp_path / "index.sqlite")),
    )
    model = ToolModel(call=ToolCall("search_memory", {"query": "tomatoes"}))
    manager = SessionManager(session_id="now", turns_base_dir=turns, sessions_base_dir=tmp_path / "sessions")
    engine = TurnEngine(stt=None, tts=None, llm=model, session_manager=manager, capability_service=capabilities)

    result = engine.run_text_turn("What are my tomatoes called?")

    assert result.response_text == "Grounded answer."
    assert "search_memory" in model.offered[0]
    assert "Brandywine" in render_flat_prompt(model.grounded[-1])
    assert manager.turn_artifacts[0].tools_invoked == ["memory-search"]


def test_an_agent_runs_an_allowed_capability_and_answers_from_its_result(tmp_path):
    model = ToolModel(call=ToolCall(READ, {}), answer="Agent answer.")
    engine, manager = _agent_engine(
        tmp_path, model, {"notes": (["router_selected"], "none")},
        fields={"notes": {"capability_ids": [READ]}}, runtime=Runtime(),
    )

    turn = engine.run_text_turn("Notes, look up the forecast")

    assert turn.response_text == "Agent answer."
    assert model.offered == [(READ,)], "the agent is offered only the capabilities its profile allows"
    artifact = manager.turn_artifacts[0]
    assert [p["proposed_by"] for p in artifact.action_proposals] == ["router", "agent:notes"]
    assert sorted((e["capability_id"], e["status"]) for e in artifact.action_execution_results) == sorted(
        [(READ, "success"), ("agent-invoke-notes", "success")]
    )
    assert [run["status"] for run in artifact.delegated_runs] == ["success"]


def test_an_agent_capability_that_needs_approval_pauses_the_agent_until_yes(tmp_path):
    model = ToolModel(call=ToolCall(WRITE, {}), answer="Agent answer.")
    engine, manager = _agent_engine(
        tmp_path, model, {"notes": (["router_selected"], "none")},
        fields={"notes": {"capability_ids": [WRITE]}}, runtime=Runtime(),
    )

    asked = engine.run_text_turn("Notes, write the summary")
    resumed = engine.run_text_turn("yes")

    assert asked.response_text == "Notes wants to run tool:writer run. Reply yes to confirm."
    first = manager.turn_artifacts[0]
    assert WRITE not in [e["capability_id"] for e in first.action_execution_results]
    assert [run["status"] for run in first.delegated_runs] == ["awaiting_approval"]
    assert resumed.response_text == "Agent answer."
    second = manager.turn_artifacts[1]
    assert [record["outcome"] for record in second.approval_records] == ["approved"]
    assert [(e["capability_id"], e["status"]) for e in second.action_execution_results] == [(WRITE, "success")]
    assert [(run["mode"], run["status"]) for run in second.delegated_runs] == [("router_selected", "success")]


def test_declining_an_agent_capability_runs_nothing(tmp_path):
    engine, manager = _agent_engine(
        tmp_path, ToolModel(call=ToolCall(WRITE, {})), {"notes": (["router_selected"], "none")},
        fields={"notes": {"capability_ids": [WRITE]}}, runtime=Runtime(),
    )
    engine.run_text_turn("Notes, write the summary")

    declined = engine.run_text_turn("no")

    assert declined.response_text == "Cancelled."
    second = manager.turn_artifacts[1]
    assert [record["outcome"] for record in second.approval_records] == ["denied"]
    assert second.action_execution_results == []


def test_an_agent_cannot_run_a_capability_its_profile_does_not_allow(tmp_path):
    model = ToolModel(call=ToolCall(WRITE, {}))
    engine, manager = _agent_engine(
        tmp_path, model, {"notes": (["router_selected"], "none")},
        fields={"notes": {"capability_ids": [READ]}}, runtime=Runtime(),
    )

    turn = engine.run_text_turn("Notes, write the summary")

    artifact = manager.turn_artifacts[0]
    assert WRITE not in [e["capability_id"] for e in artifact.action_execution_results]
    assert artifact.runtime_context["agent_route"]["outcome"] == "failed"
    assert "not allowed to use" in artifact.runtime_context["agent_route"]["reason"]
    assert turn.response_text == "Grounded answer.", "the assistant answers when the agent cannot"


def test_a_panel_run_stops_when_its_agent_needs_approval(tmp_path):
    engine, manager = _agent_engine(
        tmp_path, ToolModel(call=ToolCall(WRITE, {})), {"notes": (["direct"], "none")},
        fields={"notes": {"capability_ids": [WRITE]}}, runtime=Runtime(),
    )

    result = engine.run_agent(engine.agent_registry.get("notes"), "write the summary", mode="direct")

    assert result.status == "failure"
    assert "needs your approval to run tool:writer run" in result.error
    artifact = manager.turn_artifacts[0]
    assert artifact.action_execution_results == []
    assert [p["proposed_by"] for p in artifact.action_proposals] == ["agent:notes"]

