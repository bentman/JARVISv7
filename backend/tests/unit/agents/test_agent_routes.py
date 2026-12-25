from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from backend.app.actions.catalog import CapabilityObservation
from backend.app.actions.contracts import CapabilityDescriptor
from backend.app.api.routes.agents import router
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.personality.loader import load_default_personality
from backend.app.runtimes.llm.base import LLMBase
from backend.app.services.capability_service import CapabilityService, build_agent_handlers
from fastapi import FastAPI
from fastapi.testclient import TestClient


class FailingModel(LLMBase):
    def generate(self, prompt: str, **kwargs: object) -> str:
        raise RuntimeError("provider unavailable")

    def is_available(self) -> bool:
        return True

    def runtime_name(self) -> str:
        return "failing-model"


@pytest.mark.parametrize(
    ("fields", "status", "reason"),
    [
        ({}, "failure", "provider unavailable"),
        ({"invocation_modes": ["handoff"]}, "failure", "does not support direct invocation"),
        ({"runtime": {"kind": "acp", "adapter_id": "coder"}}, "denied", "'coder' is not defined"),
    ],
)
def test_a_prompt_the_agent_could_not_answer_says_why(
    tmp_path, registry, document, fields, status, reason
) -> None:
    registry.write_profile(document(**fields))
    capabilities = CapabilityService(
        observe=lambda: CapabilityObservation(agents=tuple(registry.to_capability_records()))
    )
    engine = TurnEngine(
        stt=None, tts=None, llm=FailingModel(), personality=load_default_personality(),  # type: ignore[arg-type]
        session_manager=SessionManager(
            turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions"
        ),
        capability_service=capabilities, agent_registry=registry,
    )
    capabilities.bind_handler_provider(lambda: build_agent_handlers(
        agent_registry_provider=lambda: registry, engine_provider=lambda: engine,
    ))
    app = FastAPI()
    app.include_router(router)
    app.state.jarvis_state = SimpleNamespace(agent_registry=registry, capability_service=capabilities)

    answer = TestClient(app).post(
        "/agents/invoke", json={"profile_id": "meeting-notes", "prompt": "tidy"}
    ).json()

    assert answer["status"] == status
    assert reason in answer["error"]


def _tool(capability_id: str, **overrides: Any) -> CapabilityDescriptor:
    return CapabilityDescriptor(**{
        "capability_id": capability_id, "source": "test", "provenance": "test",
        "input_schema": {"type": "object"}, "effect_class": "local_read", "readiness": "ready",
        "availability": "available", "execution_owner": "test", "authorization_rule": "allow",
        "timeout_policy": {"timeout_ms": 5000}, "cancellation_policy": {"cancellable": True},
        "result_schema": {"type": "object"}, "artifact_evidence": {"records": True},
        "unavailable_explanation": "", **overrides,
    })


def test_the_agent_editor_offers_only_tools_an_agent_may_use() -> None:
    tools = [
        _tool("read"),
        _tool("write", effect_class="local_write", authorization_rule="requires_approval",
              availability="disabled", unavailable_explanation="turned off"),
        _tool("blocked", authorization_rule="deny"),
    ]
    capabilities = CapabilityService(observe=CapabilityObservation)
    capabilities.bind_extensions(lambda: [(tool, None) for tool in tools])
    app = FastAPI()
    app.include_router(router)
    app.state.jarvis_state = SimpleNamespace(
        capability_service=capabilities,
        extension_runtime=SimpleNamespace(tool_catalog=lambda: [
            {"capability_id": tool.capability_id, "extension_id": "mcp:notes", "name": tool.capability_id}
            for tool in tools
        ]),
    )

    offered = TestClient(app).get("/agents/tools").json()["tools"]

    assert offered == [
        {"capability_id": "read", "label": "mcp:notes read", "needs_approval": False, "available": True},
        {"capability_id": "write", "label": "mcp:notes write", "needs_approval": True, "available": False},
    ]
