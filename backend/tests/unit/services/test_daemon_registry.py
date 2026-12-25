from __future__ import annotations

import os
from pathlib import Path

import pytest
from backend.app.services.daemon_registry import DaemonOwnershipError, DaemonRegistry


def _registry(tmp_path: Path) -> DaemonRegistry:
    return DaemonRegistry(
        repo_root=tmp_path,
        metadata_path=tmp_path / "cache" / "daemon" / "backend.json",
        lock_path=tmp_path / "cache" / "daemon" / "backend.lock",
    )


def test_stale_same_repo_metadata_is_replaced(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.acquire("127.0.0.1", 8765, pid=999999, token="stale")

    metadata = registry.acquire("127.0.0.1", 8765, token="fresh")

    payload = registry.read_metadata()
    assert payload is not None
    assert metadata.token == "fresh"
    assert payload["token"] == "fresh"
    assert payload["pid"] == os.getpid()


def test_live_same_repo_owner_conflicts(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("backend.app.services.daemon_registry._process_is_alive", lambda pid: True)
    registry = _registry(tmp_path)
    registry.acquire("127.0.0.1", 8765, token="owner")

    with pytest.raises(DaemonOwnershipError, match="live same-repo daemon already owns"):
        registry.acquire("127.0.0.1", 8765, pid=os.getpid() + 1, token="other")


def test_token_validation_uses_metadata_token(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.acquire("127.0.0.1", 8765, token="expected")

    assert registry.validate_token("expected") is True
    assert registry.validate_token("wrong") is False
    assert registry.validate_token(None) is False
