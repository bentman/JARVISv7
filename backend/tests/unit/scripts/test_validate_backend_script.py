from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.services.startup_context import StartupContext
from scripts import validate_backend


@dataclass(slots=True)
class _Report:
    profile: HardwareProfile
    flags: CapabilityFlags


def _fake_report() -> _Report:
    return _Report(
        profile=HardwareProfile(arch="amd64", os_name="windows"),
        flags=CapabilityFlags(supports_local_stt=True),
    )


def _fake_preflight() -> PreflightResult:
    return PreflightResult(
        tokens=["import:pytest", "ep:CUDAExecutionProvider"],
        dll_discovery_log=[],
        probe_errors={},
    )


def _fake_context() -> StartupContext:
    report = _fake_report()
    return StartupContext(
        report=report,
        profile=report.profile,
        extras=["hw-cpu-base"],
        preflight=_fake_preflight(),
        readiness={
            "stt": ("cpu", True, "stt ready"),
            "tts": ("cpu", True, "tts ready"),
            "llm": ("cpu", True, "llm ready"),
            "wake": ("cpu", True, "wake ready"),
        },
    )


def _patch_context(monkeypatch, tmp_path=None) -> None:
    monkeypatch.setattr(validate_backend, "_relative_report_path", lambda path: str(path))
    if tmp_path:
        monkeypatch.setattr(validate_backend, "VALIDATION_DIR", tmp_path)
    monkeypatch.setattr(validate_backend, "load_startup_context", _fake_context)


def test_profile_subcommand_prints_fingerprint_first_line(monkeypatch, capsys, tmp_path) -> None:
    _patch_context(monkeypatch, tmp_path)
    monkeypatch.setattr(validate_backend, "_write_report", lambda *args, **kwargs: None)

    exit_code = validate_backend.main(["profile"])
    output = capsys.readouterr().out.splitlines()

    assert exit_code == 0
    assert output[0].startswith("[fingerprint]")
    assert "preflight" in output[1]


@pytest.mark.parametrize("flag_first", [False, True])
@pytest.mark.parametrize(
    "command", ["profile", "unit", "integration", "runtime", "regression", "matrix", "all", "ci"]
)
def test_dry_run_runs_nothing_and_writes_nothing(monkeypatch, capsys, tmp_path, command, flag_first) -> None:
    _patch_context(monkeypatch, tmp_path)
    monkeypatch.setattr(validate_backend, "DIAGNOSTICS_DIR", tmp_path)
    monkeypatch.setattr(validate_backend, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(
        validate_backend.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("command executed")),
    )

    exit_code = validate_backend.main(["--dry-run", command] if flag_first else [command, "--dry-run"])

    assert exit_code == 0
    assert list(tmp_path.iterdir()) == []
    assert ("dry-run: would run" in capsys.readouterr().out) == (command != "profile")


def test_write_report_uses_timestamp_before_label(monkeypatch) -> None:
    monkeypatch.setattr(validate_backend, "_timestamp_slug", lambda: "20260424143000")

    directory = Path("cache") / "validate-backend-report-test"
    directory.mkdir(parents=True, exist_ok=True)
    path = validate_backend._write_report(directory, "regression", "body")

    try:
        assert path.name == "20260424143000-regression.txt"
        assert path.read_text(encoding="utf-8") == "body"
    finally:
        path.unlink(missing_ok=True)
        directory.rmdir()


def test_regression_report_helpers_emit_structured_rows() -> None:
    directory = Path("cache") / "validate-backend-regression-test"
    directory.mkdir(parents=True, exist_ok=True)
    xml_path = directory / "results.xml"
    xml_path.write_text(
        """<?xml version='1.0' encoding='utf-8'?>
<testsuite name='pytest' tests='2' failures='1' errors='0' skipped='1'>
  <testcase classname='tests.unit.example' name='test_pass'/>
  <testcase classname='tests.unit.example' name='test_skip'>
    <skipped message='skip'/>
  </testcase>
  <testcase classname='tests.unit.example' name='test_fail'>
    <failure message='boom'>boom</failure>
  </testcase>
</testsuite>
""",
        encoding="utf-8",
    )

    try:
        rows, summary = validate_backend._collect_regression_rows(xml_path)
        report = validate_backend._format_regression_report(
            started_at="2026-04-24T14:50:00Z",
            report_path=Path("reports") / "validation" / "20260424145000-regression.txt",
            fingerprint_line="[fingerprint] arch=amd64 python=3.12.10 extras=[hw-cpu-base] readiness=ready; tokens=1 profiled=unknown",
            command=["python", "-m", "pytest", "-q"],
            validator_code=1,
            pytest_return_code=1,
            rows=rows,
            summary=summary,
            stdout="pytest stdout",
            stderr="pytest stderr",
            xml_path=xml_path,
        )

        assert [row.status for row in rows] == ["PASS", "SKIP", "FAIL"]
        assert "JARVISv7 Backend Regression Validation started at 2026-04-24T14:50:00Z" in report
        assert "Report File: reports\\validation\\20260424145000-regression.txt" in report
        assert "UNIT TESTS" in report
        assert "[PASS] PASS: tests.unit.example::test_pass" in report
        assert "[SKIP] SKIP: tests.unit.example::test_skip" in report
        assert "[FAIL] FAIL: tests.unit.example::test_fail" in report
        assert "FAIL: unit: 2 tests, 1 failed, 1 skipped" in report
        assert "[INVARIANTS]" in report
        assert "UNIT=FAIL" in report
        assert "[FAIL] Validation failed - see suite output above" in report
        assert "PYTEST STDOUT" in report
        assert "pytest stderr" in report
    finally:
        xml_path.unlink(missing_ok=True)
        directory.rmdir()


def test_unit_subcommand_invokes_pytest_on_unit_dir(monkeypatch, capsys, tmp_path) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    _patch_context(monkeypatch, tmp_path)

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(validate_backend.subprocess, "run", fake_run)

    exit_code = validate_backend.main(["unit"])
    capsys.readouterr()

    assert exit_code == 0
    assert any("backend/tests/unit" in part for part in calls[0][0])


def test_integration_subcommand_writes_a_validation_report(monkeypatch, capsys, tmp_path) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    monkeypatch.setattr(validate_backend, "_clean_old_reports", lambda: None)
    _patch_context(monkeypatch, tmp_path)

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(validate_backend.subprocess, "run", fake_run)

    exit_code = validate_backend.main(["integration"])
    capsys.readouterr()

    reports = list(tmp_path.glob("*-integration_backend.txt"))
    assert exit_code == 0
    assert any("backend/tests/integration" in part for part in calls[0])
    assert len(reports) == 1
    assert "[PASS] JARVISv7 backend integration is validated!" in reports[0].read_text(encoding="utf-8")


def test_pytest_command_uses_default_pytest_temp_and_cache_behavior() -> None:
    command = validate_backend._build_pytest_command(["backend/tests/unit"])

    assert "--basetemp" not in command
    assert "no:cacheprovider" not in command


def test_runtime_subcommand_accepts_families_and_devices_filters(monkeypatch, capsys, tmp_path) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    _patch_context(monkeypatch, tmp_path)
    monkeypatch.setattr(
        validate_backend.subprocess,
        "run",
        lambda command, **kwargs: calls.append(command) or SimpleNamespace(returncode=0),
    )

    exit_code = validate_backend.main(
        ["runtime", "--families", "stt,wake", "--devices", "cuda,qnn"]
    )
    capsys.readouterr()

    assert exit_code == 0
    assert "-m" in calls[0]
    assert "live and (stt or wake) and (cuda or qnn)" in calls[0]


def test_runtime_marker_expr_treats_cpu_as_baseline_device() -> None:
    assert validate_backend._runtime_marker_expr("stt", "cpu") == "live and (stt)"


def test_runtime_marker_expr_ignores_cpu_in_mixed_device_filters() -> None:
    assert validate_backend._runtime_marker_expr("stt", "cpu,cuda") == "live and (stt) and (cuda)"


def test_llm_cuda_runtime_filter_selects_managed_llama_cpp_live_tests() -> None:
    source = Path("backend/tests/runtime/voice/test_llm_llama_cpp_live.py").read_text(encoding="utf-8")
    functions = {
        node.name: node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
    }

    for name in (
        "test_llm_llama_cpp_sidecar_is_available",
        "test_llm_llama_cpp_returns_deterministic_response_to_known_prompt",
    ):
        markers = {
            decorator.attr
            for decorator in functions[name].decorator_list
            if isinstance(decorator, ast.Attribute)
            and isinstance(decorator.value, ast.Attribute)
            and isinstance(decorator.value.value, ast.Name)
            and decorator.value.value.id == "pytest"
            and decorator.value.attr == "mark"
        }
        assert {"live", "llm", "cuda"} <= markers


def test_ci_subcommand_runs_quality_and_test_commands_in_order(monkeypatch, capsys, tmp_path) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    _patch_context(monkeypatch, tmp_path)
    monkeypatch.setattr(
        validate_backend.subprocess,
        "run",
        lambda command, **kwargs: calls.append(command) or SimpleNamespace(returncode=0),
    )

    exit_code = validate_backend.main(["ci"])
    capsys.readouterr()

    assert exit_code == 0
    assert [command[2] for command in calls] == ["ruff", "mypy", "pytest", "pytest", "pytest"]
    assert calls[0][3:] == ["check", "backend", "scripts"]
    assert calls[1][3:] == ["backend/app"]
    assert all("not live" in command for command in calls[2:])


def test_ci_subcommand_propagates_quality_failure(monkeypatch, capsys, tmp_path) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    _patch_context(monkeypatch, tmp_path)

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1 if command[2] == "mypy" else 0)

    monkeypatch.setattr(validate_backend.subprocess, "run", fake_run)

    exit_code = validate_backend.main(["ci"])
    capsys.readouterr()

    assert exit_code == 1
    assert [command[2] for command in calls] == ["ruff", "mypy", "pytest", "pytest", "pytest"]


def test_exit_codes_map_documented_states_correctly(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: True)
    monkeypatch.setattr(
        validate_backend.subprocess,
        "run",
        lambda command, **kwargs: SimpleNamespace(returncode=5),
    )

    assert validate_backend._run_pytest(["backend/tests/unit"]) == 2

    monkeypatch.setattr(validate_backend, "_pytest_available", lambda: False)
    assert validate_backend._run_pytest(["backend/tests/unit"]) == 3
