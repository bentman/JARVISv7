from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import psutil
import pytest
from backend.app.actions import boundaries
from backend.app.actions.boundaries import (
    ActionCancelledError,
    ActionOperation,
    BoundaryViolationError,
    ExecutionBoundary,
    ProcessBoundary,
)
from backend.app.actions.process import run_process


@pytest.fixture(autouse=True)
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder programs run in; it does not exist until the first run."""
    monkeypatch.setattr(boundaries, "REPO_ROOT", tmp_path)
    return tmp_path / "data"


def _operation(*, timeout_ms: int = 10_000, max_result_bytes: int = 2_000) -> ActionOperation:
    boundary = ExecutionBoundary(("data",), timeout_ms, True, max_result_bytes)
    return ActionOperation("session-1", "turn-1", "proposal-1", "skill-script", boundary)


def _allow(*programs: str, environment: tuple[str, ...] = ()) -> ProcessBoundary:
    return ProcessBoundary(True, programs or (sys.executable,), environment, "data")


def test_a_program_runs_in_its_folder_with_only_the_environment_it_was_given(data: Path) -> None:
    script = (
        "import os, sys; "
        "print(os.getcwd(), os.getenv('SAFE'), os.getenv('SECRET'), repr(sys.stdin.read()), flush=True); "
        "sys.stdout.buffer.write(b'again\\r\\nlast\\r'); sys.stderr.buffer.write(b'warned\\r\\n'); sys.exit(3)"
    )

    result, artifacts = run_process(
        _operation(),
        _allow(environment=("SAFE",)),
        (sys.executable, "-c", script),
        environment={"SAFE": "visible", "SECRET": "must-not-leak"},
    )

    assert result == {
        "exit_code": 3, "stdout": f"{data.resolve()} visible None ''\nagain\nlast\n", "stderr": "warned\n",
    }
    assert artifacts["argv_executable"] == str(Path(sys.executable).resolve())


def test_a_program_that_may_not_run_is_never_started(data: Path, tmp_path: Path) -> None:
    missing = str(tmp_path / "missing.exe")
    for allowed, argv, message in (
        (_allow(), ("sh", "-c", "echo no"), "not allowlisted: sh"),
        (_allow(), (), "argv must not be empty"),
        # The program is found on the PATH it was given, not on the one this app was started with.
        (_allow("python"), ("python", "-V"), "executable is unavailable"),
        (_allow(missing), (missing,), "executable is unavailable"),
    ):
        with pytest.raises(BoundaryViolationError, match=message):
            run_process(_operation(), allowed, argv, environment={"SAFE": "visible"})

    cancelled = _operation()
    cancelled.cancel.set()
    with pytest.raises(ActionCancelledError):
        run_process(cancelled, _allow(), (sys.executable, "-V"))
    assert not data.exists()


def test_a_program_that_runs_out_of_time_is_stopped() -> None:
    operation = _operation(timeout_ms=30)
    started = time.monotonic()

    with pytest.raises(ActionCancelledError):
        run_process(operation, _allow(), (sys.executable, "-c", "import time; time.sleep(30)"))

    assert time.monotonic() - started < 5
    assert operation.done.is_set()


def test_cancelling_stops_the_program_and_everything_it_started(data: Path) -> None:
    operation = _operation()
    script = (
        "import os, pathlib, subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "pathlib.Path('new').write_text(f'{os.getpid()} {child.pid}'); os.replace('new', 'pids'); time.sleep(30)"
    )

    def cancel_once_running() -> None:
        while not (data / "pids").exists() and not operation.done.is_set():
            time.sleep(0.01)
        operation.cancel.set()

    canceller = threading.Thread(target=cancel_once_running)
    canceller.start()
    with pytest.raises(ActionCancelledError):
        run_process(operation, _allow(), (sys.executable, "-c", script))
    canceller.join()

    pids = [int(pid) for pid in (data / "pids").read_text().split()]
    assert len(pids) == 2
    assert not [pid for pid in pids if psutil.pid_exists(pid)]


@pytest.mark.parametrize("script", ["print('x' * 1000)", "while True: print('x' * 1000)"], ids=["finished", "endless"])
def test_too_much_output_is_refused(script: str) -> None:
    operation = _operation(max_result_bytes=64)

    with pytest.raises(BoundaryViolationError, match="output exceeded"):
        run_process(operation, _allow(), (sys.executable, "-c", script))
    assert operation.done.is_set()


def test_a_program_left_running_behind_does_not_hold_up_the_result() -> None:
    script = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); print('parent')"
    )
    started = time.monotonic()

    result, _ = run_process(_operation(), _allow(), (sys.executable, "-c", script))

    assert result == {"exit_code": 0, "stdout": "parent\n", "stderr": ""}
    # Waiting for the output of a program that is still running would take two seconds.
    assert time.monotonic() - started < 1.8
