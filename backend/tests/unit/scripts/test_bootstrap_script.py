from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.paths import REPO_ROOT
from backend.app.services.startup_context import ProfileContext, StartupContext
from scripts import bootstrap

STEPS = ["profile", "provision", "ensure_models", "preflight", "validate_profile", "desktop"]


def test_setup_starts_on_a_python_with_no_packages() -> None:
    """`-S` hides the installed packages; the first two steps are what install them."""
    code = "from scripts import bootstrap, provision; bootstrap._load_profile_context(); provision.main(['explain'])"
    result = subprocess.run([sys.executable, "-S", "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    assert "hw-cpu-base: " in result.stdout


@pytest.mark.parametrize("failing", [None, *STEPS])
def test_setup_stops_at_the_step_that_failed(
    context: StartupContext, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failing: str | None
) -> None:
    def profile() -> ProfileContext:
        if failing == "profile":
            raise RuntimeError("no hardware report")
        return ProfileContext(report=context.report, profile=context.profile, extras=context.extras)

    def run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        step = {"provision.py": "provision", "ensure_models.py": "ensure_models"}.get(
            Path(command[1]).name, "validate_profile"
        )
        return SimpleNamespace(returncode=5 if step == failing else 0)

    if failing == "preflight":
        context.preflight.probe_errors["onnxruntime"] = "import failed"
    monkeypatch.setattr(bootstrap, "_load_profile_context", profile)
    monkeypatch.setattr(bootstrap, "_complete_startup_context", lambda _context: context)
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    monkeypatch.setattr(
        bootstrap, "_setup_desktop", lambda dry_run: (5, False, "npm failed") if failing == "desktop" else (0, True, "ready")
    )

    code = bootstrap.main([])

    assert code == (0 if failing is None else 1 if failing in ("profile", "preflight") else 5)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[CHECKPOINT")]
    reached = STEPS if failing is None else STEPS[: STEPS.index(failing) + 1]
    assert [line.split(" (")[0] for line in lines] == [
        f"[CHECKPOINT {number}/6] {step} -> {'FAIL' if step == failing else 'PASS'}"
        for number, step in enumerate(reached, start=1)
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
