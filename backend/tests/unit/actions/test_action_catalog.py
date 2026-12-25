from __future__ import annotations

from backend.app.actions.catalog import (
    PROVIDER_LOCKED,
    CapabilityObservation,
    ProviderObservation,
    build_descriptors,
)
from backend.app.actions.contracts import validate_arguments

READY = CapabilityObservation(
    search_providers=(("ddgs", True), ("searxng", True)),
    memory_service_present=True,
    memory_curation_present=True,
    provider_store_present=True,
    operator_config_present=True,
    extension_catalog_present=True,
    agent_registry_present=True,
    agents=(
        ("agent-invoke-writer", "writer", "Writer", "local_read", "allow", 5000, True, "", "available", {}),
    ),
)
ASKS_FIRST = {
    "local-model-delete",
    "memory-record-forget",
    "model-hub-token-delete",
    "provider-profile-delete",
    "provider-secret-rotate",
    "search-private-web",
}


def test_only_hard_to_undo_or_private_actions_ask_first() -> None:
    descriptors = build_descriptors(READY)

    assert {item.capability_id for item in descriptors if item.authorization_rule != "allow"} == ASKS_FIRST
    # Whatever asks first can be cancelled and leaves a record of the answer.
    for item in descriptors:
        assert ("approval_records" in item.artifact_evidence["records"]) is (item.capability_id in ASKS_FIRST)
        if item.effect_class == "destructive_action":
            assert item.cancellation_policy["cancellable"] and item.boundaries["cancellable"], item.capability_id


def test_an_action_accepts_only_the_arguments_it_names() -> None:
    for item in build_descriptors(READY):
        assert "arguments violates additionalProperties" in validate_arguments(item.input_schema, {"surprise": 1})


def test_an_action_is_offered_only_while_what_it_needs_is_there() -> None:
    def states(observation: CapabilityObservation) -> dict[str, tuple[str, str]]:
        return {item.capability_id: (item.readiness, item.availability) for item in build_descriptors(observation)}

    assert set(states(READY).values()) == {("ready", "available")}

    for item in build_descriptors(CapabilityObservation()):
        assert item.readiness == "unavailable" and item.availability != "available", item.capability_id
        assert item.unavailable_explanation

    partly = CapabilityObservation(
        search_providers=(("ddgs", True), ("searxng", False)), memory_service_present=True, provider_store_present=True,
        providers=(ProviderObservation("cloud", "openai", "credential_required", True, False),),
    )
    for capability_id in ("search-public-web", "memory-record-confirm", "provider-profile-write"):
        assert states(partly)[capability_id] == ("degraded", "available")

    locked = build_descriptors(CapabilityObservation(provider_store_present=True, provider_store_locked=True))
    write = next(item for item in locked if item.capability_id == "provider-profile-write")
    assert (write.availability, write.unavailable_explanation) == ("misconfigured", PROVIDER_LOCKED)
