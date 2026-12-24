from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.services.startup_context import ProfileContext, StartupContext
from scripts import bootstrap


@dataclass(slots=True)
class _Report:
    profile: HardwareProfile
    flags: CapabilityFlags


def _fake_report() -> _Report:
    return _Report(
        profile=HardwareProfile(arch="amd64", os_name="windows"),
        flags=CapabilityFlags(supports_local_stt=True),
    )


def _fake_preflight() -> SimpleNamespace:
    return SimpleNamespace(
        tokens=["import:onnxruntime"],
        dll_discovery_log=[],
        probe_errors={},
    )


def _fake_preflight_helpers():
    return (
        lambda profile, extras: _fake_preflight(),
        lambda preflight, profile: ("cpu", True, "stt ready"),
        lambda preflight, profile: ("cpu", True, "tts ready"),
        lambda preflight, profile: ("ollama", True, "llm ready"),
        lambda preflight, profile: ("cpu", True, "wake ready"),
    )


def _fake_profile_context() -> ProfileContext:
    report = _fake_report()
    return ProfileContext(report=report, profile=report.profile, extras=["hw-cpu-base"])  # type: ignore[arg-type]


def _fake_startup_context() -> StartupContext:
    profile_context = _fake_profile_context()
    return StartupContext(
        report=profile_context.report,
        profile=profile_context.profile,
        extras=profile_context.extras,
        preflight=_fake_preflight(),  # type: ignore[arg-type]
        readiness={
            "stt": ("cpu", True, "stt ready"),
            "tts": ("cpu", True, "tts ready"),
            "llm": ("ollama", True, "llm ready"),
            "wake": ("cpu", True, "wake ready"),
        },
    )


def test_bootstrap_has_no_dependency_bearing_checkpoint4_top_level_imports() -> None:
    source = Path(bootstrap.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    top_level_imports = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert "backend.app.hardware.preflight" not in top_level_imports
    assert "backend.app.hardware.readiness" not in top_level_imports
    assert "select_llm_model" not in source
    assert "scripts/ensure_models.py" in source


def test_bootstrap_halts_on_profiler_failure(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        bootstrap,
        "_load_profile_context",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    exit_code = bootstrap.main(["--dry-run"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "[CHECKPOINT 1/6] profile -> FAIL" in output
    assert "boom" in output


def test_bootstrap_halts_on_provision_failure_with_checkpoint_reason(monkeypatch, capsys) -> None:
    monkeypatch.setattr(bootstrap, "_load_profile_context", _fake_profile_context)
    monkeypatch.setattr(bootstrap, "_complete_startup_context", lambda context: _fake_startup_context())
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda command, **kwargs: SimpleNamespace(
            returncode=1 if "provision.py" in " ".join(command) else 0
        ),
    )

    exit_code = bootstrap.main([])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "[CHECKPOINT 2/6] provision -> FAIL" in output


def test_bootstrap_checkpoint_numbering_is_stable(monkeypatch, capsys) -> None:
    monkeypatch.setattr(bootstrap, "_load_profile_context", _fake_profile_context)
    monkeypatch.setattr(bootstrap, "_complete_startup_context", lambda context: _fake_startup_context())
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda command, **kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(bootstrap, "_setup_desktop", lambda dry_run: (0, True, "ready"))

    exit_code = bootstrap.main([])
    output = capsys.readouterr().out.splitlines()

    assert exit_code == 0
    assert [line.split("]")[0] for line in output if line.startswith("[CHECKPOINT")] == [
        "[CHECKPOINT 1/6",
        "[CHECKPOINT 2/6",
        "[CHECKPOINT 3/6",
        "[CHECKPOINT 4/6",
        "[CHECKPOINT 5/6",
        "[CHECKPOINT 6/6",
    ]


def _desktop(tmp_path: Path, installed: str | None) -> Path:
    (tmp_path / "src-tauri").mkdir()
    (tmp_path / "src-tauri" / "Cargo.toml").write_text('[package]\nrust-version = "1.97"\n', encoding="utf-8")
    (tmp_path / "package.json").write_text('{"engines": {"node": ">=22.22.2"}}', encoding="utf-8")
    packages = {
        "": {},
        "node_modules/a": {"version": "2.0.0"},
        "node_modules/other-platform": {"version": "1.0.0", "optional": True},
    }
    (tmp_path / "package-lock.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    if installed is not None:
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / ".package-lock.json").write_text(
            json.dumps({"packages": {"node_modules/a": {"version": installed}}}), encoding="utf-8"
        )
    return tmp_path


@pytest.mark.parametrize(
    ("node", "rust", "installed", "npm_exit", "expected", "ran_npm"),
    [
        ("v24.0.0", "rustc 1.101.0", "2.0.0", 0, (0, True, "already match"), False),
        ("v24.0.0", "rustc 1.97.0", "1.0.0", 0, (0, True, "completed"), True),
        ("v24.0.0", "rustc 1.97.0", None, 7, (7, False, "npm ci exit=7"), True),
        ("v24.0.0", "rustc 1.89.0", None, 0, (0, None, "Rust 1.89.0 found, 1.97 or newer needed"), True),
        ("v12.22.9", "rustc 1.97.0", None, 0, (0, None, "Node.js 12.22.9 found, 22.22.2 or newer needed"), False),
        (None, None, None, 0, (0, None, "Rust not found"), False),
    ],
)
def test_desktop_step_installs_only_when_needed_and_names_missing_tools(
    monkeypatch, tmp_path, node, rust, installed, npm_exit, expected, ran_npm
) -> None:
    versions = {"node": node, "rustc": rust}
    installs = []

    def run(command, **kwargs):
        if command[1] == "--version":
            return SimpleNamespace(returncode=0, stdout=versions[command[0]])
        installs.append(command)
        return SimpleNamespace(returncode=npm_exit)

    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: name if versions.get(name, node) else None)
    monkeypatch.setattr(bootstrap.subprocess, "run", run)

    code, ok, reason = bootstrap._setup_desktop(False, _desktop(tmp_path, installed))

    assert (code, ok) == expected[:2]
    assert expected[2] in reason
    assert installs == ([["npm", "--prefix", str(tmp_path), "ci"]] if ran_npm else [])


def test_desktop_step_dry_run_installs_nothing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name: name)
    monkeypatch.setattr(bootstrap, "_tool_problem", lambda *args: None)
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: pytest.fail("dry run ran a command"))

    code, ok, reason = bootstrap._setup_desktop(True, _desktop(tmp_path, None))

    assert (code, ok) == (0, True)
    assert "would run npm" in reason
