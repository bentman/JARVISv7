from __future__ import annotations

import time
from pathlib import Path

import pytest
from backend.app.actions.boundaries import (
    ActionCancelledError,
    ActionOperation,
    BoundaryViolationError,
    ExecutionBoundary,
    ProcessBoundary,
    run_bounded,
)

LIMITS = {"storage_roots": ["data"], "timeout_ms": 5000, "cancellable": True, "max_result_bytes": 64}
PROCESS = {"subprocess": True, "argv_allowlist": ["git"], "env_passthrough": ["PATH"], "working_root": "data"}


def _operation(**changes: object) -> ActionOperation:
    boundary = ExecutionBoundary.from_mapping({**LIMITS, **changes})
    return ActionOperation("session-1", "turn-1", "proposal-1", "note-write", boundary)


@pytest.mark.parametrize("reason", ["cancelled before", "cancelled during", "out of time"])
def test_a_stopped_action_never_returns_a_result(reason: str) -> None:
    operation = _operation(timeout_ms=50 if reason == "out of time" else 5000)
    ran: list[bool] = []
    if reason == "cancelled before":
        operation.cancel.set()

    def work(running: ActionOperation) -> dict[str, object]:
        ran.append(True)
        if reason == "cancelled during":
            running.cancel.set()
        # A handler learns that its time is up through the same signal as a cancellation.
        assert running.cancel.wait(5)
        return {"ok": True}

    started = time.monotonic()
    with pytest.raises(ActionCancelledError):
        run_bounded(operation, work)

    assert time.monotonic() - started < 2
    assert ran == ([] if reason == "cancelled before" else [True])
    assert operation.done.is_set() is bool(ran)


def test_a_result_is_returned_whole_or_replaced_by_its_size() -> None:
    result, artifacts = run_bounded(_operation(), lambda _operation: {"path": Path("a")})
    assert result == {"path": Path("a")}
    assert "result_truncated" not in artifacts

    result, artifacts = run_bounded(_operation(), lambda _operation: {"payload": "x" * 500})
    assert result == {"truncated": True, "byte_bound": 64, "result_bytes": 515}
    assert artifacts["result_truncated"] is True

    with pytest.raises(BoundaryViolationError, match="must return a mapping"):
        run_bounded(_operation(), lambda _operation: ["not", "a", "mapping"])  # type: ignore[arg-type, return-value]


@pytest.mark.parametrize(
    ("boundary", "values", "message"),
    [
        (ExecutionBoundary, {**LIMITS, "storage_roots": ["/etc"]}, "storage_roots must be within"),
        (ExecutionBoundary, {**LIMITS, "timeout_ms": 60_001}, "timeout_ms must be an integer"),
        (ExecutionBoundary, {**LIMITS, "max_result_bytes": 0}, "max_result_bytes must be an integer"),
        (ProcessBoundary, {**PROCESS, "subprocess": 1}, "subprocess must be a boolean"),
        (ProcessBoundary, {**PROCESS, "argv_allowlist": []}, "argv_allowlist must not be empty"),
        (ProcessBoundary, {**PROCESS, "argv_allowlist": "git"}, "argv_allowlist must be a sequence"),
        (ProcessBoundary, {**PROCESS, "env_passthrough": ["*"]}, "not a wildcard"),
        (ProcessBoundary, {**PROCESS, "env_passthrough": "PATH"}, "env_passthrough must be a sequence"),
        (ProcessBoundary, {**PROCESS, "working_root": "/etc"}, "working_root must be one of"),
        (ProcessBoundary, {"subprocess": True}, "must declare argv_allowlist"),
        (ProcessBoundary, [], "process must be a mapping"),
    ],
)
def test_unsafe_or_incomplete_limits_are_refused(
    boundary: type[ExecutionBoundary | ProcessBoundary], values: object, message: str
) -> None:
    with pytest.raises(BoundaryViolationError, match=message):
        boundary.from_mapping(values)  # type: ignore[arg-type]
