from __future__ import annotations

import os
from functools import partial
from pathlib import Path

import pytest
from backend.app.services.daemon_registry import DaemonRegistry
from backend.app.services.startup_context import StartupContext
from scripts import run_backend

ADDRESS = ["--host", "127.0.0.1", "--port", "8765"]


def test_the_backend_starts_once_per_address(
    context: StartupContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry = partial(DaemonRegistry, metadata_path=tmp_path / "backend.json", lock_path=tmp_path / "backend.lock")
    served: list[tuple[object, object, object]] = []

    def serve(app: str, **options: object) -> None:
        owner = registry().read_metadata()
        assert owner is not None and owner["pid"] == os.getpid()
        served.append((options["host"], options["port"], options["reload"]))

    monkeypatch.setattr(run_backend, "load_startup_context", lambda: context)
    monkeypatch.setattr(run_backend, "DaemonRegistry", registry)
    monkeypatch.setattr("uvicorn.run", serve)

    assert run_backend.main(["--dry-run", *ADDRESS]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("[fingerprint]")
    assert lines[1] == "run_backend dry-run host=127.0.0.1 port=8765 reload=False"
    assert served == [] and list(tmp_path.iterdir()) == []

    assert run_backend.main([*ADDRESS, "--reload"]) == 0
    assert served == [("127.0.0.1", 8765, True)]
    assert registry().read_metadata() is None

    monkeypatch.setattr("backend.app.services.daemon_registry._process_is_alive", lambda pid: True)
    registry(repo_root=run_backend.REPO_ROOT).acquire("127.0.0.1", 8765, pid=os.getpid() + 1)
    capsys.readouterr()
    assert run_backend.main(ADDRESS) == 1
    assert "DAEMON_OWNERSHIP_CONFLICT live same-repo daemon already owns 127.0.0.1:8765" in capsys.readouterr().out
    assert len(served) == 1


def test_a_failed_hardware_check_is_reported(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fail() -> StartupContext:
        raise RuntimeError("no hardware report")

    monkeypatch.setattr(run_backend, "load_startup_context", fail)

    assert run_backend.main(ADDRESS) == 1
    assert "PROFILER_UNAVAILABLE no hardware report" in capsys.readouterr().out
