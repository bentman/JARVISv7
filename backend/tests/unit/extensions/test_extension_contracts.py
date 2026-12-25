from __future__ import annotations

import pytest
from backend.app.extensions.contracts import (
    ExtensionDescriptor,
    ExtensionError,
)
from backend.app.extensions.discovery import parse_definition_manifest
from backend.app.extensions.lifecycle import (
    HookDefinition,
)


def descriptor(**overrides) -> ExtensionDescriptor:
    values = {
        "extension_id": "prompt:daily-review",
        "family": "prompt",
        "local_id": "daily-review",
        "version": "1",
        "display_name": "Daily review",
        "source": "config/prompts/daily-review.yaml",
        "provenance": "config/prompts",
        "trust": "application",
        "state": "enabled",
        "readiness": "ready",
        "availability": "available",
    }
    values.update(overrides)
    return ExtensionDescriptor(**values)  # type: ignore[arg-type]


def test_an_extension_cannot_declare_itself_trusted_through_metadata() -> None:
    with pytest.raises(ValueError, match="metadata claims must remain untrusted"):
        descriptor(metadata_claims={"requested": {"trusted": True}})


def test_a_hook_must_name_a_known_event_and_a_capability_for_side_effects() -> None:
    assert HookDefinition("reader", "turn_persisted", "local_read").capability_id is None

    with pytest.raises(ExtensionError, match="must invoke a governed capability"):
        HookDefinition("writer", "turn_persisted", "local_write")

    assert HookDefinition("writer", "turn_persisted", "local_write", "memory-record-confirm")

    with pytest.raises(ExtensionError, match="hook event must be one of"):
        HookDefinition("h", "whenever_i_like", "local_read")


def test_definition_manifests_allow_a_secret_reference_but_not_a_secret() -> None:
    manifest = parse_definition_manifest(
        "mcp",
        "id: remote\nname: Remote\nversion: '1'\ndefinition:\n  credential_ref: operator-mcp\n  oauth:\n    token_url: https://auth.example.test/token\n",
        "config/extensions/mcp/remote.yaml",
        "config/extensions",
        "application",
    )

    assert manifest.definition["credential_ref"] == "operator-mcp"

    for secret in ("  token: value\n", "  oauth:\n    client_secret: hunter2\n"):
        with pytest.raises(ValueError, match="secret-bearing field"):
            parse_definition_manifest(
                "mcp",
                f"id: bad\nname: Bad\nversion: '1'\ndefinition:\n{secret}",
                "config/extensions/mcp/bad.yaml",
                "config/extensions",
                "application",
            )
