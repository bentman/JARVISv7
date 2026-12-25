from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from backend.app.actions.catalog import CapabilityObservation, build_descriptors
from backend.app.agents.registry import AgentProfileError, AgentRegistry
from backend.app.extensions.catalog import ExtensionObservation, build_extension_descriptors


def _write(root: Path, name: str, document: dict[str, Any]) -> None:
    (root / "agents").mkdir(parents=True, exist_ok=True)
    (root / "agents" / f"{name}.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")


def _capability(registry: AgentRegistry, profile_id: str) -> Any:
    observation = CapabilityObservation(agents=tuple(registry.to_capability_records()))
    [descriptor] = [
        item for item in build_descriptors(observation)
        if item.capability_id == f"agent-invoke-{profile_id}"
    ]
    return descriptor


def test_agents_load_from_both_folders_and_a_bad_file_is_reported(tmp_path, registry, document) -> None:
    config, data = tmp_path / "config", tmp_path / "data"
    assert registry.profiles() == []

    # The operator edits these files while the backend runs.
    _write(config, "shared", document(profile_id="shared", display_name="Application"))
    _write(data, "shared", document(profile_id="shared", display_name="Operator"))
    _write(data, "mine", document(profile_id="mine"))
    _write(data, "copy", document(profile_id="mine"))
    _write(data, "broken", {"profile_id": "broken"})

    assert [(p.profile_id, registry.source(p.profile_id)) for p in registry.profiles()] == [
        ("mine", ("operator", "data/agents/copy.yaml")),
        ("shared", ("application", "config/agents/shared.yaml")),
    ]
    assert registry.get("shared").display_name == "Application"
    errors = dict(registry.errors())
    assert errors.keys() == {"agent-invoke-shared", "agent-invoke-mine", "agent-invoke-broken"}
    assert "application agent profile owns" in errors["agent-invoke-shared"]
    assert "data/agents/copy.yaml already uses the id 'mine'" in errors["agent-invoke-mine"]
    assert "missing required fields: approval_class" in errors["agent-invoke-broken"]


def test_the_extensions_list_shows_each_agent_and_who_owns_it(registry, document) -> None:
    registry.write_profile(document())

    [agent] = [
        item
        for item in build_extension_descriptors(
            ExtensionObservation(agents=tuple(registry.to_extension_records()))
        )
        if item.family == "agent"
    ]

    assert (agent.local_id, agent.display_name, agent.trust) == ("meeting-notes", "Notes", "operator")
    assert agent.metadata_claims["purpose"]["value"] == "Tidy meeting notes"


def test_an_edit_or_delete_never_overwrites_a_newer_or_built_in_agent(
    tmp_path, registry, document
) -> None:
    _write(tmp_path / "config", "built-in", document(profile_id="built-in"))
    created = registry.write_profile(document())["fingerprint"]
    edited = registry.write_profile(document(purpose="Edited"), expected_fingerprint=created)

    def refused(message: str, action: Any, *args: Any, **kwargs: Any) -> None:
        with pytest.raises(AgentProfileError, match=message) as refusal:
            action(*args, **kwargs)
        assert refusal.value.status_code == 409

    refused("already exists", registry.write_profile, document())
    refused("changed since", registry.write_profile, document(), expected_fingerprint=created)
    refused("changed since", registry.delete_profile, "meeting-notes", expected_fingerprint=created)
    refused("application agent profile owns", registry.write_profile, document(profile_id="built-in"))
    refused("application agent profile owns", registry.delete_profile, "built-in")
    assert registry.get("meeting-notes").purpose == "Edited"

    registry.delete_profile("meeting-notes", expected_fingerprint=edited["fingerprint"])
    assert [profile.profile_id for profile in registry.profiles()] == ["built-in"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"profile_id": "../notes"}, "only lowercase letters, numbers, and hyphens"),
        ({"profile_id": "a" * 65}, "at most 64 characters"),
        ({"display_name": " "}, "display_name must be a non-empty string"),
        ({"instructions": ""}, "instructions must be a non-empty string"),
        ({"invocation_modes": []}, "invocation_modes must be a non-empty list"),
        ({"invocation_modes": ["background"]}, "invalid invocation_mode"),
        ({"memory_scope": "everything"}, "invalid memory_scope"),
        ({"approval_class": "low"}, "invalid approval_class"),
        ({"timeout_ms": 999}, "timeout_ms must be between"),
        ({"timeout_ms": 600001}, "timeout_ms must be between"),
        ({"tool_policy": {}}, "prohibited authority fields: tool_policy"),
        ({"runtime": {"kind": "remote"}}, "invalid runtime kind"),
        ({"runtime": {"kind": "internal", "command": ["agent"]}}, "does not accept: command"),
        ({"runtime": {"kind": "acp"}}, "requires the adapter_id"),
        ({"runtime": {"kind": "acp", "adapter_id": "coder"}, "cancellable": False}, "must be cancellable"),
        ({"runtime": {"kind": "acp", "adapter_id": "coder"}, "timeout_ms": 60001}, "at most 60000"),
    ],
)
def test_an_invalid_agent_is_refused_and_not_saved(tmp_path, registry, document, fields, message) -> None:
    with pytest.raises(AgentProfileError, match=message) as refusal:
        registry.write_profile(document(**fields))

    assert refusal.value.status_code == 422
    assert list(tmp_path.rglob("*.yaml")) == []


@pytest.mark.parametrize("profile_id", ["../notes", "..\\notes"])
def test_a_delete_cannot_reach_a_file_outside_the_agents_folder(tmp_path, registry, profile_id) -> None:
    (tmp_path / "data" / "agents").mkdir(parents=True)
    other = tmp_path / "data" / "notes.yaml"
    other.write_text("id: notes", encoding="utf-8")

    with pytest.raises(AgentProfileError) as refusal:
        registry.delete_profile(profile_id)

    assert refusal.value.status_code == 422
    assert other.exists()


@pytest.mark.parametrize(
    ("approval", "effect", "rule"),
    [
        ("none", "local_read", "allow"),
        ("standard", "local_write", "requires_approval"),
        ("strict", "local_write", "requires_approval"),
    ],
)
def test_the_approval_setting_decides_whether_running_an_agent_asks(
    registry, document, approval, effect, rule
) -> None:
    registry.write_profile(document(approval_class=approval))

    capability = _capability(registry, "meeting-notes")

    assert (capability.effect_class, capability.authorization_rule) == (effect, rule)


def test_a_disabled_agent_is_listed_as_disabled(registry, document, disable) -> None:
    registry.write_profile(document())
    disable("agent:meeting-notes")

    capability = _capability(registry, "meeting-notes")

    assert (capability.availability, capability.unavailable_explanation) == (
        "disabled", "Agent is disabled.",
    )


def test_an_external_agent_always_asks_and_follows_its_acp_definition(
    tmp_path, registry, document, disable
) -> None:
    runtime = {"kind": "acp", "adapter_id": "coder"}
    registry.write_profile(document(profile_id="external", runtime=runtime))
    registry.write_profile(document(profile_id="unreachable", runtime=runtime, invocation_modes=["handoff"]))

    missing = _capability(registry, "external")
    assert (missing.availability, missing.readiness) == ("misconfigured", "unavailable")
    assert "'coder' is not defined" in missing.unavailable_explanation

    definitions = tmp_path / "config" / "extensions" / "acp"
    definitions.mkdir(parents=True)
    (definitions / "coder.yaml").write_text(yaml.safe_dump({
        "id": "coder", "name": "Coder", "version": "1",
        "definition": {
            "command": ["agent-bin", "serve"],
            "process": {
                "subprocess": True, "argv_allowlist": ["agent-bin"],
                "env_passthrough": [], "working_root": "data",
            },
        },
    }), encoding="utf-8")
    ready = _capability(registry, "external")
    # The profile asks for no approval, but it runs another program.
    assert (ready.availability, ready.effect_class, ready.authorization_rule) == (
        "available", "privileged_execution", "requires_approval",
    )
    assert ready.boundaries["process"]["argv_allowlist"] == ["agent-bin"]
    unreachable = _capability(registry, "unreachable")
    assert "declares no invocation mode" in unreachable.unavailable_explanation

    disable("acp:coder")
    assert "'coder' is disabled" in _capability(registry, "external").unavailable_explanation
