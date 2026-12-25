from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from backend.app.artifacts import storage
from backend.app.artifacts.session_artifact import SessionArtifact
from backend.app.artifacts.turn_artifact import TurnArtifact

TURN: dict[str, Any] = {"turn_id": "turn-1", "session_id": "session-1", "input_modality": "text", "final_state": "IDLE"}
SESSION: dict[str, Any] = {"session_id": "session-1", "started_at": "2026-04-27T00:00:00+00:00"}


def _read_turn(base: Path) -> TurnArtifact | None:
    return storage.read_turn_artifact("session-1", "turn-1", base)


def _read_session(base: Path) -> SessionArtifact | None:
    return storage.read_session_artifact("session-1", base)


@pytest.mark.parametrize(
    ("kind", "required", "write", "read", "file"),
    [
        (TurnArtifact, TURN, storage.write_turn_artifact, _read_turn, "turn-1.json"),
        (SessionArtifact, SESSION, storage.write_session_artifact, _read_session, "session.json"),
    ],
    ids=["turn", "session"],
)
def test_a_saved_record_keeps_every_field_and_opens_in_other_versions(
    tmp_path: Path, kind: type, required: dict[str, Any], write: Callable[..., Path], read: Callable[[Path], Any], file: str
) -> None:
    assert read(tmp_path) is None
    record = kind(**{field.name: required.get(field.name, {field.name: ["é"]}) for field in fields(kind)})

    path = write(record, tmp_path)

    assert path == tmp_path / "session-1" / file
    assert list(path.parent.iterdir()) == [path]
    assert read(tmp_path) == record
    # An older version saved fewer fields, and a newer or older one may have saved others.
    path.write_text(json.dumps({**required, "a_field_from_another_version": 1}), encoding="utf-8")
    assert read(tmp_path) == kind(**required)


def test_a_failed_save_leaves_the_earlier_file_whole(tmp_path: Path) -> None:
    target = tmp_path / "artifact.json"
    storage.write_text_atomic(target, "first")
    storage.write_text_atomic(target, "second")

    with pytest.raises(UnicodeEncodeError):
        storage.write_text_atomic(target, "third \ud800")

    assert target.read_text(encoding="utf-8") == "second"
