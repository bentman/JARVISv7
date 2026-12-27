from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.services.startup_context import StartupContext
from scripts import validate_backend

LINT = "ruff check backend scripts"
TYPES = "mypy backend/app"
UNIT = "pytest -q backend/tests/unit"
INTEGRATION = "pytest -q backend/tests/integration"
REGRESSION = "backend/tests/unit/hardware backend/tests/unit/scripts backend/tests/runtime/hardware"


@pytest.fixture(autouse=True)
def reports(context: StartupContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "reports"
    monkeypatch.setattr(validate_backend, "load_startup_context", lambda: context)
    monkeypatch.setattr(validate_backend, "APP_REPO_ROOT", tmp_path)
    monkeypatch.setattr(validate_backend, "VALIDATION_DIR", folder)
    monkeypatch.setattr(validate_backend, "DIAGNOSTICS_DIR", folder)
    monkeypatch.setattr(validate_backend, "CACHE_DIR", tmp_path / "cache")
    return folder


@pytest.mark.parametrize(
    ("command", "runs"),
    [
        (["profile"], []),
        (["unit"], [UNIT]),
        (["integration"], [INTEGRATION]),
        (["runtime"], ["pytest -q -m live backend/tests/runtime"]),
        (["runtime", "--families", "stt", "--devices", "cpu"], ['pytest -q -m "live and (stt)" backend/tests/runtime']),
        (
            ["runtime", "--families", "stt,wake", "--devices", "cpu,cuda,qnn"],
            ['pytest -q -m "live and (stt or wake) and (cuda or qnn)" backend/tests/runtime'],
        ),
        (["regression"], [f'pytest -q -m "not live" {REGRESSION}']),
        (["matrix"], ["pytest -q backend/tests/runtime/acceleration_matrix"]),
        (
            ["all"],
            [
                'pytest -q -m "not live" backend/tests/unit',
                'pytest -q -m "not live" backend/tests/integration',
                f'pytest -q -m "not live" {REGRESSION}',
            ],
        ),
        (
            ["ci"],
            [
                LINT,
                TYPES,
                'pytest -q -m "not live" backend/tests/unit',
                'pytest -q -m "not live" backend/tests/integration',
                f'pytest -q -m "not live" {REGRESSION}',
            ],
        ),
    ],
)
def test_dry_run_lists_each_check_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    command: list[str],
    runs: list[str],
) -> None:
    monkeypatch.setattr(validate_backend, "APP_REPO_ROOT", validate_backend.REPO_ROOT)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("a dry run ran a command"))
    prefix = "dry-run: would run " + subprocess.list2cmdline([sys.executable, "-m"]) + " "

    for arguments in (["--dry-run", *command], [*command, "--dry-run"]):
        assert validate_backend.main(arguments) == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("[fingerprint]")
        assert [line.removeprefix(prefix) for line in lines if line.startswith(prefix)] == runs
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("results", "exit_code"),
    [({}, 0), ({"mypy": 1}, 1), ({"pytest": 1}, 1), ({"pytest": 5}, 2), ({"ruff": 2, "pytest": 5}, 1)],
)
def test_one_failed_check_fails_ci_after_every_check_has_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    results: dict[str, int],
    exit_code: int,
) -> None:
    ran: list[str] = []

    def run(command: list[str], **kwargs: object) -> SimpleNamespace:
        ran.append(command[2])
        # A real check writes straight to the report file it is handed.
        os.write(kwargs["stdout"].fileno(), f"{command[2]} output\n".encode())  # type: ignore[attr-defined]
        return SimpleNamespace(returncode=results.get(command[2], 0))

    monkeypatch.setattr(subprocess, "run", run)

    assert validate_backend.main(["ci"]) == exit_code
    assert ran == ["ruff", "mypy", "pytest", "pytest", "pytest"]
    (printed,) = re.findall(r"^Report File: (.+)$", capsys.readouterr().out, re.MULTILINE)
    lines = (tmp_path / printed).read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("JARVISv7 Backend CI Validation")
    assert lines.index("Command: ci") < lines.index("ruff output") < lines.index("VALIDATION SUMMARY")
    assert ("[PASS]" if exit_code == 0 else "[FAIL]") in lines[-1]


def test_a_missing_test_runner_is_an_environment_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: False)

    assert validate_backend.main(["unit"]) == 3


def test_a_real_run_reports_every_test_and_its_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reports: Path, tmp_path: Path
) -> None:
    tests = tmp_path / "test_sample.py"
    monkeypatch.setattr(validate_backend, "_regression_targets", lambda: [str(tests)])
    skipped = "import pytest\n\n\ndef test_skipped():\n    pytest.skip('no device')\n"
    tests.write_text(
        f"{skipped}\n\ndef test_good():\n    pass\n\n\ndef test_bad():\n    assert 1 == 2, 'broken here'\n",
        encoding="utf-8",
    )

    assert validate_backend.main(["regression"]) == 1

    (report,) = reports.glob("*-regression_backend.txt")
    for text in (capsys.readouterr().out, report.read_text(encoding="utf-8")):
        for part in (
            "FAIL: unit: 3 tests, 1 failed, 1 skipped",
            "UNIT=FAIL",
            "[FAIL] Validation failed",
            "broken here",
        ):
            assert part in text
        for status, name in (("SKIP", "skipped"), ("PASS", "good"), ("FAIL", "bad")):
            assert re.search(rf"^\[{status}\] {status}: [\w.-]+::test_{name}$", text, re.MULTILINE)

    # A runtime check in which every test was skipped has proved nothing.
    tests.write_text(skipped, encoding="utf-8")
    monkeypatch.setattr(
        validate_backend,
        "_run_runtime_tests",
        lambda args, **options: validate_backend._run_pytest([str(tests)], **options),
    )
    assert validate_backend.main(["runtime"]) == 2


def test_profile_saves_the_detected_hardware(reports: Path) -> None:
    assert validate_backend.main(["profile"]) == 0

    (report,) = reports.glob("*-profile.txt")
    text = report.read_text(encoding="utf-8")
    assert '"profile_id": "profile-test"' in text
    assert "import:onnxruntime" in text


@pytest.mark.parametrize("failing", [None, "npm", "cargo"])
def test_either_desktop_suite_can_fail_the_desktop_check(
    monkeypatch: pytest.MonkeyPatch, reports: Path, failing: str | None
) -> None:
    # Run as a script, it finds its neighbour by the bare name.
    monkeypatch.setitem(sys.modules, "validate_backend", validate_backend)
    validate_desktop = importlib.import_module("scripts.validate_desktop")
    monkeypatch.setattr(sys, "argv", ["validate_desktop.py", "regression"])
    monkeypatch.setattr(
        validate_desktop, "_run", lambda command: (int(command[0] == failing), f"{command[0]} output", "")
    )

    assert validate_desktop.main() == int(failing is not None)
    (report,) = reports.glob("*-regression_desktop.txt")
    text = report.read_text(encoding="utf-8")
    assert "npm output" in text and "cargo output" in text
    assert ("[PASS]" if failing is None else "[FAIL]") in text
