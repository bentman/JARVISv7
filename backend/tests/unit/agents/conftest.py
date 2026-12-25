from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from backend.app.agents.registry import AgentRegistry
from backend.app.extensions.store import ExtensionOverlayStore


def _document(**overrides: Any) -> dict[str, Any]:
    return {
        "profile_id": "meeting-notes",
        "display_name": "Notes",
        "purpose": "Tidy meeting notes",
        "instructions": "Answer briefly.",
        "invocation_modes": ["direct", "router_selected", "handoff"],
        "capability_ids": [],
        "memory_scope": "none",
        "approval_class": "none",
        "timeout_ms": 30000,
        "cancellable": True,
        "output_contract": {"type": "object"},
        **overrides,
    }


@pytest.fixture
def document() -> Callable[..., dict[str, Any]]:
    """An agent profile as the desktop sends it, with any fields replaced."""
    return _document


@pytest.fixture
def registry(tmp_path: Path) -> AgentRegistry:
    return AgentRegistry(
        tmp_path / "config", tmp_path / "data",
        overlay=ExtensionOverlayStore(tmp_path / "operator.sqlite"),
    )


@pytest.fixture
def disable(tmp_path: Path) -> Callable[[str], None]:
    """Turn an extension off the way the Extensions panel does."""
    def turn_off(extension_id: str) -> None:
        ExtensionOverlayStore(tmp_path / "operator.sqlite").set_state(
            extension_id=extension_id, state="disabled", expected_revision=None
        )

    return turn_off
