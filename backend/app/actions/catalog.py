from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.app.actions.contracts import (
    AuthorizationRule,
    AvailabilityState,
    CapabilityDescriptor,
    EffectClass,
    default_authorization,
)

# capability id, profile id, display name, effect class, authorization rule, timeout in ms,
# cancellable, unavailable reason, availability, process boundary
AgentCapabilityRecord = tuple[
    str, str, str, EffectClass, AuthorizationRule, int, bool, str, AvailabilityState, dict[str, Any]
]

SEARCH_PUBLIC_WEB = "search-public-web"
SEARCH_PRIVATE_WEB = "search-private-web"
MEMORY_SEARCH = "memory-search"
MEMORY_NOTE_SAVE = "memory-note-save"
MEMORY_NOTES_WRITE = "memory-notes-write"
SECRET_STORE_ROTATE = "secret-store-rotate"
LOCAL_MODEL_CHOOSE = "local-model-choose"
LOCAL_MODEL_SETTINGS = "local-model-settings"
LOCAL_MODEL_DOWNLOAD = "local-model-download"
LOCAL_MODEL_DELETE = "local-model-delete"
MODEL_HUB_TOKEN_WRITE = "model-hub-token-write"
MODEL_HUB_TOKEN_DELETE = "model-hub-token-delete"
OPERATOR_CONFIG_WRITE = "operator-config-write"
EXTENSION_STATE_UPDATE = "extension-state-update"
EXTENSION_MCP_DISCONNECT = "extension-mcp-disconnect"
EXTENSION_DEFINITION_WRITE = "extension-definition-write"
EXTENSION_DEFINITION_DELETE = "extension-definition-delete"
EXTENSION_SKILL_WRITE = "extension-skill-write"
EXTENSION_SKILL_DELETE = "extension-skill-delete"
AGENT_PROFILE_WRITE = "agent-profile-write"
AGENT_PROFILE_DELETE = "agent-profile-delete"

SEARCH_UNAVAILABLE = (
    "No web search provider is enabled. Enable DDGS, SearXNG, or Tavily in operator configuration."
)
MEMORY_UNAVAILABLE = "The saved conversations cannot be searched."
NOTES_UNAVAILABLE = "The memory notes cannot be written."
SECRET_STORE_LOCKED = "The secret store is locked; complete or roll back the key rotation."
SECRET_STORE_UNAVAILABLE = "The operator database is unavailable."
EXTENSION_CATALOG_UNAVAILABLE = "The extension catalog is unavailable."
AGENT_REGISTRY_UNAVAILABLE = "The agent registry is unavailable."
OPERATOR_CONFIG_UNAVAILABLE = (
    "The .env file is missing; copy .env.example to .env before changing operator configuration."
)

SEARCH_TIMEOUT_MS = 30_000
MEMORY_TIMEOUT_MS = 10_000
STORE_TIMEOUT_MS = 15_000
CONFIG_TIMEOUT_MS = 5_000
RESULT_BYTES = 16_000

_REVISION = {"type": "integer", "minimum": 1}
_REASON = {"type": "string", "maxLength": 256}
_MODEL_ID = {"type": "string", "minLength": 1, "maxLength": 300}


@dataclass(frozen=True, slots=True)
class CapabilityObservation:
    search_providers: tuple[tuple[str, bool], ...] = ()
    conversation_index_present: bool = False
    memory_notes_present: bool = False
    secret_store_present: bool = False
    secret_store_locked: bool = False
    operator_config_present: bool = False
    operator_config_keys: tuple[str, ...] = ()
    extension_catalog_present: bool = False
    agents: tuple[AgentCapabilityRecord, ...] = ()
    agent_errors: tuple[tuple[str, str], ...] = ()
    agent_registry_present: bool = False

    @property
    def enabled_search_providers(self) -> tuple[str, ...]:
        return tuple(name for name, available in self.search_providers if available)


def build_descriptors(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    return (
        *_search(observation),
        *_memory(observation),
        *_operator_store(observation),
        _operator(observation),
        *_extension(observation),
        *_extension_definitions(observation),
        *_agent_profiles(observation),
        *_agents(observation),
    )


def _search(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    enabled = observation.enabled_search_providers
    availability = "available" if enabled else "disabled"
    readiness = "ready" if len(enabled) >= 2 else "degraded" if enabled else "unavailable"
    schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["search", "research"]},
            "topic": {"type": "string", "minLength": 1, "maxLength": 240},
            "queries": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {"type": "string", "minLength": 1, "maxLength": 240},
            },
        },
        "required": ["mode", "topic", "queries"],
        "additionalProperties": False,
    }
    result_schema = {
        "type": "object",
        "properties": {
            "outcome": {"type": "string"},
            "mode": {"type": "string"},
            "source_count": {"type": "integer"},
            "attempt_count": {"type": "integer"},
            "limitations": {"type": "array", "items": {"type": "string"}},
        },
    }
    common: dict[str, Any] = {
        "source": "builtin",
        "provenance": "backend.app.services.search_service",
        "input_schema": schema,
        "effect_class": "external_read",
        "readiness": readiness,
        "availability": availability,
        "execution_owner": "backend.app.services.search_service.SearchService",
        "timeout_policy": {"timeout_ms": SEARCH_TIMEOUT_MS},
        "cancellation_policy": {"cancellable": True, "owner": "SearchOperation"},
        "result_schema": result_schema,
        "unavailable_explanation": "" if enabled else SEARCH_UNAVAILABLE,
        "approval_mode": "turn_boundary",
        "metadata_claims": {"providers": {"enabled": list(enabled), "trusted": False}},
    }
    return (
        CapabilityDescriptor(
            capability_id=SEARCH_PUBLIC_WEB,
            authorization_rule=default_authorization(common["effect_class"]),
            artifact_evidence={
                "records": ["action_proposals", "authorization_decisions", "action_execution_results"]
            },
            **common,
        ),
        CapabilityDescriptor(
            capability_id=SEARCH_PRIVATE_WEB,
            # An outbound read alone does not need approval, but a private query carries the
            # user's own context off the machine, which the effect class cannot express.
            authorization_rule="requires_approval",
            artifact_evidence={
                "records": [
                    "action_proposals",
                    "authorization_decisions",
                    "approval_records",
                    "action_execution_results",
                    "action_cancellations",
                ]
            },
            **common,
        ),
    )


def _memory(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    present = observation.conversation_index_present
    writable = observation.memory_notes_present
    return (
        _capability(
            MEMORY_NOTE_SAVE,
            "local_write",
            source="builtin",
            provenance="backend.app.memory.notes",
            input_schema={
                "type": "object",
                "properties": {"note": {"type": "string", "minLength": 1, "maxLength": 512}},
                "required": ["note"],
                "additionalProperties": False,
            },
            result_schema={"type": "object", "properties": {"saved": {"type": "string"}}},
            readiness="ready" if writable else "unavailable",
            availability="available" if writable else "disabled",
            execution_owner="backend.app.memory.notes.MemoryNotes",
            timeout_policy={"timeout_ms": MEMORY_TIMEOUT_MS},
            cancellation_policy={"cancellable": False, "owner": "MemoryNotes"},
            unavailable_explanation="" if writable else NOTES_UNAVAILABLE,
            approval_mode="turn_boundary",
        ),
        _capability(
            MEMORY_NOTES_WRITE,
            "local_write",
            source="builtin",
            provenance="backend.app.memory.notes",
            # The record keeps the size of an edit, never the notes themselves.
            input_schema={
                "type": "object",
                "properties": {"characters": {"type": "integer"}},
                "required": ["characters"],
                "additionalProperties": False,
            },
            result_schema={"type": "object"},
            readiness="ready" if writable else "unavailable",
            availability="available" if writable else "disabled",
            execution_owner="backend.app.memory.notes.MemoryNotes",
            timeout_policy={"timeout_ms": MEMORY_TIMEOUT_MS},
            cancellation_policy={"cancellable": False, "owner": "MemoryNotes"},
            unavailable_explanation="" if writable else NOTES_UNAVAILABLE,
            approval_mode="turn_boundary",
        ),
        _capability(
            MEMORY_SEARCH,
            "local_read",
            source="builtin",
            provenance="backend.app.memory.index",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 512}},
                "required": ["query"],
                "additionalProperties": False,
            },
            result_schema={"type": "object", "properties": {"results": {"type": "array"}}},
            readiness="ready" if present else "unavailable",
            availability="available" if present else "disabled",
            execution_owner="backend.app.memory.index.ConversationIndex",
            timeout_policy={"timeout_ms": MEMORY_TIMEOUT_MS},
            cancellation_policy={"cancellable": False, "owner": "ConversationIndex"},
            unavailable_explanation="" if present else MEMORY_UNAVAILABLE,
            approval_mode="turn_boundary",
        ),
    )


def _operator_store(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    """Actions that write the operator database: local models, the hub token and its key."""
    present = observation.secret_store_present
    locked = observation.secret_store_locked
    availability = "available" if present and not locked else "misconfigured" if locked else "disabled"
    explanation = "" if availability == "available" else (
        SECRET_STORE_LOCKED if locked else SECRET_STORE_UNAVAILABLE
    )
    readiness = "unavailable" if not present else "degraded" if locked else "ready"
    common: dict[str, Any] = {
        "source": "builtin",
        "provenance": "backend.app.services.secret_store",
        "readiness": readiness,
        "availability": availability,
        "execution_owner": "backend.app.services.secret_store.SecretStore",
        "timeout_policy": {"timeout_ms": STORE_TIMEOUT_MS},
        "cancellation_policy": {"cancellable": False, "owner": "SecretStore"},
        "result_schema": {"type": "object"},
        "unavailable_explanation": explanation,
        "approval_mode": "same_turn",
    }
    destructive: dict[str, Any] = {
        **common,
        "cancellation_policy": {"cancellable": True, "owner": "SecretStore"},
        "boundaries": _boundaries(STORE_TIMEOUT_MS, cancellable=True),
    }
    return (
        _capability(
            SECRET_STORE_ROTATE,
            "destructive_action",
            **{
                **destructive,
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        ),
        _capability(
            LOCAL_MODEL_CHOOSE,
            "local_write",
            **{
                **common,
                "input_schema": {
                    "type": "object",
                    "properties": {"model_id": _MODEL_ID},
                    "required": ["model_id"],
                    "additionalProperties": False,
                },
            },
        ),
        _capability(
            LOCAL_MODEL_SETTINGS,
            "local_write",
            **{
                **common,
                "input_schema": {
                    "type": "object",
                    # The model library checks each setting against the model's own limits.
                    "properties": {"model_id": _MODEL_ID, "settings": {"type": "object"}},
                    "required": ["model_id", "settings"],
                    "additionalProperties": False,
                },
            },
        ),
        _capability(
            LOCAL_MODEL_DOWNLOAD,
            "local_write",
            **{
                **common,
                "input_schema": {
                    "type": "object",
                    "properties": {"repository": _MODEL_ID, "quantization": _MODEL_ID, "drafter_id": _MODEL_ID},
                    # A version of a model, or the drafter that speeds one up.
                    "oneOf": [{"required": ["repository", "quantization"]}, {"required": ["drafter_id"]}],
                    "additionalProperties": False,
                },
            },
        ),
        _capability(
            LOCAL_MODEL_DELETE,
            "destructive_action",
            **{
                **destructive,
                "input_schema": {
                    "type": "object",
                    "properties": {"model_id": _MODEL_ID},
                    "required": ["model_id"],
                    "additionalProperties": False,
                },
            },
        ),
        _capability(
            MODEL_HUB_TOKEN_WRITE,
            "local_write",
            **{
                **common,
                "input_schema": {
                    "type": "object",
                    "properties": {"token": {"type": "string", "minLength": 1, "maxLength": 512}},
                    "required": ["token"],
                    "additionalProperties": False,
                },
            },
        ),
        _capability(
            MODEL_HUB_TOKEN_DELETE,
            "destructive_action",
            **{
                **destructive,
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        ),
    )


def _operator(observation: CapabilityObservation) -> CapabilityDescriptor:
    present = observation.operator_config_present
    return _capability(
        OPERATOR_CONFIG_WRITE,
        "local_write",
        source="builtin",
        provenance="backend.app.services.operator_config_service",
        # The allowlist is surfaced for discovery, not enforced here: the service rejects
        # unknown keys per-field and reports them, which is richer than a schema refusal.
        input_schema={
            "type": "object",
            "properties": {"fields": {"type": "object"}},
            "required": ["fields"],
            "additionalProperties": False,
        },
        metadata_claims={
            "operator_fields": {"keys": list(observation.operator_config_keys), "trusted": False}
        },
        readiness="ready" if present else "unavailable",
        availability="available" if present else "misconfigured",
        execution_owner="backend.app.services.operator_config_service.OperatorConfigService",
        timeout_policy={"timeout_ms": CONFIG_TIMEOUT_MS},
        cancellation_policy={"cancellable": False, "owner": "OperatorConfigService"},
        result_schema={"type": "object"},
        unavailable_explanation="" if present else OPERATOR_CONFIG_UNAVAILABLE,
        approval_mode="same_turn",
    )


_DEFINITION_FAMILY = {"type": "string", "enum": ["mcp", "acp", "tool", "hook", "plugin"]}
_DEFINITION_ID = {"type": "string", "minLength": 1, "maxLength": 128}


def _extension_definitions(
    observation: CapabilityObservation,
) -> tuple[CapabilityDescriptor, ...]:
    """Operator-owned declarative definitions are created and removed as governed actions.

    This is what lets an operator manage an MCP connection without hand-editing YAML, while
    keeping one write path, one authorization ladder, and one evidence trail.
    """
    present = observation.extension_catalog_present
    common: dict[str, Any] = {
        "source": "builtin",
        "provenance": "backend.app.services.extension_runtime_service",
        "readiness": "ready" if present else "unavailable",
        "availability": "available" if present else "disabled",
        "execution_owner": (
            "backend.app.services.extension_runtime_service.ExtensionRuntimeService"
        ),
        "timeout_policy": {"timeout_ms": CONFIG_TIMEOUT_MS},
        "cancellation_policy": {"cancellable": False, "owner": "ExtensionRuntimeService"},
        "result_schema": {"type": "object"},
        "unavailable_explanation": "" if present else EXTENSION_CATALOG_UNAVAILABLE,
        "approval_mode": "same_turn",
    }
    return (
        _capability(
            EXTENSION_DEFINITION_WRITE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {
                    "family": _DEFINITION_FAMILY,
                    "local_id": _DEFINITION_ID,
                    "definition": {"type": "object"},
                    "name": {"type": "string", "minLength": 1, "maxLength": 200},
                    "version": {"type": "string", "minLength": 1, "maxLength": 64},
                    "enabled": {"type": "boolean"},
                    "dependencies": {"type": "array", "items": {"type": "string", "minLength": 1}},
                    "metadata": {"type": "object"},
                    "expected_fingerprint": {"type": "string", "minLength": 1},
                },
                "required": ["family", "local_id", "definition", "name", "version"],
                "additionalProperties": False,
            },
            **common,
        ),
        _capability(
            EXTENSION_DEFINITION_DELETE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {
                    "family": _DEFINITION_FAMILY,
                    "local_id": _DEFINITION_ID,
                    "expected_fingerprint": {"type": "string", "minLength": 1},
                },
                "required": ["family", "local_id", "expected_fingerprint"],
                "additionalProperties": False,
            },
            **common,
        ),
        _capability(
            EXTENSION_SKILL_WRITE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {
                    "local_id": _DEFINITION_ID,
                    "body": {"type": "string", "minLength": 1, "maxLength": 60000},
                    "expected_fingerprint": {"type": "string", "minLength": 1},
                },
                "required": ["local_id", "body"],
                "additionalProperties": False,
            },
            **common,
        ),
        _capability(
            EXTENSION_SKILL_DELETE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {
                    "local_id": _DEFINITION_ID,
                    "expected_fingerprint": {"type": "string", "minLength": 1},
                },
                "required": ["local_id", "expected_fingerprint"],
                "additionalProperties": False,
            },
            **common,
        ),
    )


def _extension(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    present = observation.extension_catalog_present
    return (
        _capability(
            EXTENSION_STATE_UPDATE,
            "local_write",
            source="builtin",
            provenance="backend.app.services.extension_service",
            input_schema={
                "type": "object",
                "properties": {
                    "extension_id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "state": {"type": "string", "enum": ["enabled", "disabled", "retired"]},
                    "expected_revision": _REVISION,
                    "reason": _REASON,
                },
                "required": ["extension_id", "state"],
                "additionalProperties": False,
            },
            readiness="ready" if present else "unavailable",
            availability="available" if present else "disabled",
            execution_owner="backend.app.services.extension_service.ExtensionService",
            timeout_policy={"timeout_ms": CONFIG_TIMEOUT_MS},
            cancellation_policy={"cancellable": False, "owner": "ExtensionService"},
            result_schema={"type": "object"},
            unavailable_explanation="" if present else EXTENSION_CATALOG_UNAVAILABLE,
            approval_mode="same_turn",
        ),
        _capability(
            EXTENSION_MCP_DISCONNECT,
            "local_write",
            source="builtin",
            provenance="backend.app.services.extension_runtime_service",
            input_schema={
                "type": "object",
                "properties": {
                    "extension_id": {"type": "string", "minLength": 1, "maxLength": 128},
                },
                "required": ["extension_id"],
                "additionalProperties": False,
            },
            readiness="ready" if present else "unavailable",
            availability="available" if present else "disabled",
            execution_owner="backend.app.services.extension_runtime_service.ExtensionRuntimeService",
            timeout_policy={"timeout_ms": CONFIG_TIMEOUT_MS},
            cancellation_policy={"cancellable": False, "owner": "ExtensionRuntimeService"},
            result_schema={"type": "object"},
            unavailable_explanation="" if present else EXTENSION_CATALOG_UNAVAILABLE,
            approval_mode="same_turn",
        ),
    )


def _agent_profiles(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    """Operator-owned agent profiles are created, edited, and removed as governed actions."""
    present = observation.agent_registry_present
    common: dict[str, Any] = {
        "source": "builtin",
        "provenance": "backend.app.agents.registry",
        "readiness": "ready" if present else "unavailable",
        "availability": "available" if present else "disabled",
        "execution_owner": "backend.app.agents.registry.AgentRegistry",
        "timeout_policy": {"timeout_ms": CONFIG_TIMEOUT_MS},
        "cancellation_policy": {"cancellable": False, "owner": "AgentRegistry"},
        "result_schema": {"type": "object"},
        "unavailable_explanation": "" if present else AGENT_REGISTRY_UNAVAILABLE,
        "approval_mode": "same_turn",
    }
    fingerprint = {"type": "string", "minLength": 1}
    return (
        _capability(
            AGENT_PROFILE_WRITE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {"profile": {"type": "object"}, "expected_fingerprint": fingerprint},
                "required": ["profile"],
                "additionalProperties": False,
            },
            **common,
        ),
        _capability(
            AGENT_PROFILE_DELETE,
            "local_write",
            input_schema={
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string", "minLength": 1, "maxLength": 64},
                    "expected_fingerprint": fingerprint,
                },
                "required": ["profile_id", "expected_fingerprint"],
                "additionalProperties": False,
            },
            **common,
        ),
    )


def _agents(observation: CapabilityObservation) -> tuple[CapabilityDescriptor, ...]:
    descriptors = []
    for (
        capability_id,
        profile_id,
        _display_name,
        effect_class,
        auth_rule,
        timeout_ms,
        cancellable,
        unsupported,
        availability,
        process,
    ) in observation.agents:
        # An external-runtime agent declares the process boundary of the ACP definition it runs.
        boundaries = (
            {"storage_roots": [process["working_root"]], "timeout_ms": timeout_ms,
             "cancellable": cancellable, "max_result_bytes": 64000, "process": process}
            if process
            else None
        )
        descriptors.append(
            CapabilityDescriptor(
                capability_id=capability_id,
                source="config/agents",
                provenance="backend.app.agents.registry",
                input_schema={
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
                    },
                    "required": ["prompt"],
                    "additionalProperties": False,
                },
                effect_class=effect_class,
                readiness="unavailable" if availability == "misconfigured" else "ready",
                availability=availability,
                authorization_rule=auth_rule,
                execution_owner="backend.app.agents.invocation",
                timeout_policy={"timeout_ms": timeout_ms},
                cancellation_policy={"cancellable": cancellable},
                boundaries=boundaries or {},
                result_schema={
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "output": {},
                        "status": {"type": "string"},
                    },
                },
                artifact_evidence={
                    "records": [
                        "action_proposals",
                        "authorization_decisions",
                        "delegated_runs",
                    ]
                },
                unavailable_explanation=unsupported,
                approval_mode="same_turn",
                metadata_claims={"agent_id": {"value": profile_id, "trusted": False}},
            )
        )
    return tuple(descriptors)


def _capability(
    capability_id: str,
    effect_class: EffectClass,
    *,
    boundaries: dict[str, Any] | None = None,
    **fields: Any,
) -> CapabilityDescriptor:
    authorization_rule = default_authorization(effect_class)
    records = ["action_proposals", "authorization_decisions", "action_execution_results"]
    if authorization_rule == "requires_approval":
        records.insert(2, "approval_records")
    if (boundaries or {}).get("cancellable"):
        records.append("action_cancellations")
    return CapabilityDescriptor(
        capability_id=capability_id,
        effect_class=effect_class,
        authorization_rule=authorization_rule,
        artifact_evidence={"records": records},
        boundaries=boundaries or {},
        **fields,
    )


def _boundaries(timeout_ms: int, *, cancellable: bool) -> dict[str, Any]:
    return {
        "storage_roots": [],
        "timeout_ms": timeout_ms,
        "cancellable": cancellable,
        "max_result_bytes": RESULT_BYTES,
    }
