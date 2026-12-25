from __future__ import annotations

import argparse
import importlib.util
import io
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.logging import configure_logging, emit_host_fingerprint
from backend.app.core.paths import REPO_ROOT as APP_REPO_ROOT
from backend.app.services.startup_context import (
    load_startup_context,
    selected_path_readiness_summary,
)

REPORTS_DIR = APP_REPO_ROOT / "reports"
DIAGNOSTICS_DIR = REPORTS_DIR / "diagnostics"
VALIDATION_DIR = REPORTS_DIR / "validation"
BENCHMARKS_DIR = REPORTS_DIR / "benchmarks"
CACHE_DIR = APP_REPO_ROOT / "cache" / "validate_backend"


def _load_context():
    return load_startup_context()



def _clean_old_reports() -> None:
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=30)
    if not VALIDATION_DIR.exists():
        return
    for report_file in VALIDATION_DIR.glob("*-*.txt"):
        try:
            ts_str = report_file.name[:14]
            file_time = datetime.strptime(ts_str, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
            if file_time < cutoff:
                report_file.unlink()
        except ValueError:
            pass

def _current_timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _timestamp_slug() -> str:
    return datetime.now(UTC).strftime("%Y%m%d%H%M%S")


def _capture_host_fingerprint(profile, extras, readiness: str) -> str:
    buffer = io.StringIO()
    emit_host_fingerprint(profile, extras, readiness=readiness, out=buffer)
    return buffer.getvalue().strip()


def _write_report(directory: Path, stem: str, content: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_timestamp_slug()}-{stem}.txt"
    path.write_text(content, encoding="utf-8")
    return path


def _write_report_at_path(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@dataclass(slots=True)
class _RegressionTestRow:
    status: str
    classname: str
    test_name: str


@dataclass(slots=True)
class _RegressionSuiteSummary:
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0

    @property
    def has_failures(self) -> bool:
        return self.failures > 0 or self.errors > 0


def _relative_report_path(path: Path) -> str:
    if path.is_absolute():
        return str(path.relative_to(APP_REPO_ROOT)).replace("/", "\\")
    return str(path).replace("/", "\\")


def _regression_temp_xml_path() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{_timestamp_slug()}-regression-junit.xml"


def _read_int_attribute(element: ET.Element, name: str) -> int:
    value = element.get(name, "0")
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _collect_regression_rows(xml_path: Path) -> tuple[list[_RegressionTestRow], _RegressionSuiteSummary]:
    if not xml_path.exists():
        return [], _RegressionSuiteSummary()

    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError):
        return [], _RegressionSuiteSummary()
    rows: list[_RegressionTestRow] = []
    for testcase in root.findall(".//testcase"):
        classname = testcase.get("classname") or "unknown"
        test_name = testcase.get("name") or "unknown"
        if testcase.find("skipped") is not None:
            status = "SKIP"
        elif testcase.find("failure") is not None or testcase.find("error") is not None:
            status = "FAIL"
        else:
            status = "PASS"
        rows.append(_RegressionTestRow(status=status, classname=classname, test_name=test_name))

    suite_elements = list(root.findall("testsuite")) if root.tag == "testsuites" else [root]

    summary = _RegressionSuiteSummary()
    for suite in suite_elements:
        summary.tests += _read_int_attribute(suite, "tests")
        summary.failures += _read_int_attribute(suite, "failures")
        summary.errors += _read_int_attribute(suite, "errors")
        summary.skipped += _read_int_attribute(suite, "skipped")

    if summary.tests == 0:
        summary.tests = len(rows)
    if summary.failures == 0 and summary.errors == 0 and rows:
        summary.failures = sum(1 for row in rows if row.status == "FAIL")
    if summary.skipped == 0 and rows:
        summary.skipped = sum(1 for row in rows if row.status == "SKIP")
    return rows, summary


def _format_regression_suite_summary(summary: _RegressionSuiteSummary, validator_code: int) -> str:
    if validator_code == 0 and not summary.has_failures:
        return f"PASS: unit: {summary.tests} tests"

    parts = [f"FAIL: unit: {summary.tests} tests"]
    if summary.failures:
        parts.append(f"{summary.failures} failed")
    elif validator_code != 0:
        parts.append("0 failed")
    if summary.errors:
        parts.append(f"{summary.errors} errors")
    if summary.skipped:
        parts.append(f"{summary.skipped} skipped")
    return ", ".join(parts)


def _format_regression_report(
    *,
    started_at: str,
    report_path: Path,
    fingerprint_line: str,
    command: list[str],
    validator_code: int,
    pytest_return_code: int,
    rows: list[_RegressionTestRow],
    summary: _RegressionSuiteSummary,
    stdout: str,
    stderr: str,
    xml_path: Path | None,
) -> str:
    report_lines: list[str] = [
        f"JARVISv7 Backend Regression Validation started at {started_at}",
        f"Report File: {_relative_report_path(report_path)}",
        f"Host Fingerprint: {fingerprint_line}",
        f"Pytest Command: {' '.join(command)}",
        f"Pytest Return Code: {pytest_return_code}",
        f"Validator Return Code: {validator_code}",
    ]
    if xml_path is not None:
        report_lines.append(f"JUnit XML: {_relative_report_path(xml_path)}")
    report_lines.extend(
        [
            "",
            "UNIT TESTS",
        ]
    )

    if rows:
        for row in rows:
            report_lines.append(f"[{row.status}] {row.status}: {row.classname}::{row.test_name}")
    else:
        report_lines.append("No JUnit XML test rows were produced.")

    suite_summary = _format_regression_suite_summary(summary, validator_code)
    report_lines.extend(
        [
            suite_summary,
            "",
            "VALIDATION SUMMARY",
            "[INVARIANTS]",
            f"UNIT={'PASS' if validator_code == 0 else 'FAIL'}",
            "[PASS] JARVISv7 backend regression is validated!"
            if validator_code == 0
            else "[FAIL] Validation failed - see suite output above",
            "",
            "PYTEST STDOUT",
            stdout.rstrip("\n") or "<empty>",
            "",
            "PYTEST STDERR",
            stderr.rstrip("\n") or "<empty>",
        ]
    )
    return "\n".join(report_lines) + "\n"


def _pytest_available() -> bool:
    return importlib.util.find_spec("pytest") is not None


def _build_pytest_command(
    targets: list[str], marker_expr: str | None = None, keyword_expr: str | None = None,
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
    ]
    if marker_expr:
        command.extend(["-m", marker_expr])
    if keyword_expr:
        command.extend(["-k", keyword_expr])
    command.extend(targets)
    return command


def _run_pytest(
    targets: list[str],
    marker_expr: str | None = None,
    keyword_expr: str | None = None,
    junit_xml: Path | None = None,
    log_file=None,
    dry_run: bool = False,
) -> int:
    if not _pytest_available():
        print("pytest is not installed in backend/.venv")
        return 3

    command = _build_pytest_command(targets, marker_expr=marker_expr, keyword_expr=keyword_expr)
    if junit_xml is not None:
        command.extend(["--junitxml", str(junit_xml)])
    if dry_run:
        print(f"dry-run: would run {subprocess.list2cmdline(command)}")
        return 0
    completed = subprocess.run(command, cwd=APP_REPO_ROOT, check=False, stdout=log_file, stderr=subprocess.STDOUT if log_file else None)
    if completed.returncode == 5:
        return 2
    return completed.returncode


def _run_quality_tool(module: str, arguments: list[str], log_file=None, dry_run: bool = False) -> int:
    if importlib.util.find_spec(module) is None:
        print(f"{module} is not installed in backend/.venv")
        return 3
    command = [sys.executable, "-m", module, *arguments]
    if dry_run:
        print(f"dry-run: would run {subprocess.list2cmdline(command)}")
        return 0
    completed = subprocess.run(
        command,
        cwd=APP_REPO_ROOT,
        check=False,
        stdout=log_file,
        stderr=subprocess.STDOUT if log_file else None,
    )
    return 0 if completed.returncode == 0 else 1


def _runtime_marker_expr(families: str | None, devices: str | None) -> str:
    clauses: list[str] = ["live"]
    if families:
        family_terms = [item.strip() for item in families.split(",") if item.strip()]
        if family_terms:
            clauses.append("(" + " or ".join(family_terms) + ")")
    if devices:
        device_terms = [
            item.strip() for item in devices.split(",") if item.strip() and item.strip() != "cpu"
        ]
        if device_terms:
            clauses.append("(" + " or ".join(device_terms) + ")")
    return " and ".join(clauses)


def _regression_targets() -> list[str]:
    targets = ["backend/tests/unit/hardware", "backend/tests/unit/scripts"]
    runtime_hardware = APP_REPO_ROOT / "backend" / "tests" / "runtime" / "hardware"
    if runtime_hardware.exists() and any(runtime_hardware.glob("test_*.py")):
        targets.append("backend/tests/runtime/hardware")
    return targets


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="validate_backend.py")
    # Without SUPPRESS, a subcommand's defaults overwrite options given before it.
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    for target in (parser, shared):
        target.add_argument("--verbose", action="store_true")
        target.add_argument("--dry-run", action="store_true")
        target.add_argument("--trace-to")
        target.add_argument("--profile", action="store_true")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("profile", parents=[shared])
    subparsers.add_parser("unit", parents=[shared])
    subparsers.add_parser("integration", parents=[shared])

    runtime = subparsers.add_parser("runtime", parents=[shared])
    runtime.add_argument("--families")
    runtime.add_argument("--devices")
    runtime.add_argument(
        "--mock", action="store_true",
        help="run mock-based runtime tests instead of live tests",
    )

    subparsers.add_parser("regression", parents=[shared])
    subparsers.add_parser("matrix", parents=[shared])
    subparsers.add_parser("all", parents=[shared])
    subparsers.add_parser("ci", parents=[shared])
    return parser.parse_args(argv)


def _command_unit(**options) -> int:
    return _run_pytest(["backend/tests/unit"], **options)


def _command_integration(**options) -> int:
    return _run_pytest(["backend/tests/integration"], **options)


def _command_runtime(args: argparse.Namespace, dry_run: bool = False) -> int:
    if dry_run:
        return _run_runtime_tests(args, dry_run=True)
    junit_xml = _regression_temp_xml_path()
    code = _run_runtime_tests(args, junit_xml=junit_xml)
    _, summary = _collect_regression_rows(junit_xml)
    junit_xml.unlink(missing_ok=True)
    if code == 0 and summary.tests and summary.skipped == summary.tests:
        print("SKIPPED: every selected test was skipped. Live tests need JARVISV7_LIVE_TESTS=1.")
        return 2
    return code


def _run_runtime_tests(args: argparse.Namespace, **options) -> int:
    if getattr(args, "mock", False):
        return _run_pytest(
            ["backend/tests/runtime"],
            keyword_expr="governed or fallback or mock",
            **options,
        )
    marker_expr = _runtime_marker_expr(args.families, args.devices)
    return _run_pytest(["backend/tests/runtime"], marker_expr=marker_expr, **options)


def _command_regression(**options) -> int:
    return _run_pytest(_regression_targets(), **options)


def _command_matrix(**options) -> int:
    return _run_pytest(["backend/tests/runtime/acceleration_matrix"], **options)


def _combine_codes(codes: list[int]) -> int:
    if any(code == 3 for code in codes):
        return 3
    if any(code == 1 for code in codes):
        return 1
    if any(code == 2 for code in codes):
        return 2
    return 0


def _command_all(**options) -> int:
    return _combine_codes(
        [_command_unit(**options), _command_integration(**options), _command_regression(**options)]
    )


def _command_ci(**options) -> int:
    marker_expr = "not live"
    return _combine_codes(
        [
            _run_quality_tool("ruff", ["check", "backend", "scripts"], **options),
            _run_quality_tool("mypy", ["backend/app"], **options),
            _run_pytest(["backend/tests/unit"], marker_expr=marker_expr, **options),
            _run_pytest(["backend/tests/integration"], marker_expr=marker_expr, **options),
            _run_pytest(_regression_targets(), marker_expr=marker_expr, **options),
        ]
    )


def _dry_run(args: argparse.Namespace) -> int:
    if args.command == "runtime":
        return _command_runtime(args, dry_run=True)
    if args.command == "regression":
        return _command_regression(marker_expr="not live", dry_run=True)
    commands = {
        "unit": _command_unit,
        "integration": _command_integration,
        "matrix": _command_matrix,
        "all": _command_all,
        "ci": _command_ci,
    }
    return commands[args.command](dry_run=True)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv or sys.argv[1:])
    configure_logging(level="DEBUG" if args.verbose else "INFO", trace_to=args.trace_to)

    context = _load_context()
    report = context.report
    extras = context.extras
    preflight = context.preflight
    readiness = selected_path_readiness_summary(context)
    fingerprint_line = _capture_host_fingerprint(context.profile, extras, readiness=readiness)
    print(fingerprint_line)

    if args.command == "profile":
        payload = {
            "profile": asdict(report.profile),
            "flags": asdict(report.flags),
            "preflight": {
                "tokens": preflight.tokens,
                "dll_discovery_log": preflight.dll_discovery_log,
                "probe_errors": preflight.probe_errors,
            },
        }
        if args.dry_run:
            print(json.dumps(payload, sort_keys=True))
            return 0
        body = "\n".join([fingerprint_line, json.dumps(payload, sort_keys=True)])
        _write_report(
            DIAGNOSTICS_DIR,
            "profile",
            "\n".join(
                [
                    "title: validate_backend profile",
                    f"timestamp_utc: {_current_timestamp()}",
                    f"host_fingerprint: {fingerprint_line}",
                    "return_code: 0",
                    "summary: PASS",
                    "stdout:",
                    body,
                    "stderr:",
                    "",
                ]
            ),
        )
        print(json.dumps(payload, sort_keys=True))
        return 0
    if args.dry_run:
        return _dry_run(args)
    if args.command in ("unit", "integration", "ci"):
        started_at = _current_timestamp()
        report_path = VALIDATION_DIR / f"{_timestamp_slug()}-{args.command}_backend.txt"

        print(f"JARVISv7 Backend {args.command.upper()} Validation started at {started_at}")
        print(f"Report File: {_relative_report_path(report_path)}")
        print(f"Host Fingerprint: {fingerprint_line}")
        print(f"Command: {args.command}")

        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as log_file:
            log_file.write(f"JARVISv7 Backend {args.command.upper()} Validation started at {started_at}\n")
            log_file.write(f"Report File: {_relative_report_path(report_path)}\n")
            log_file.write(f"Host Fingerprint: {fingerprint_line}\n")
            log_file.write(f"Command: {args.command}\n\n")
            log_file.write("STDOUT/STDERR\n------\n")

            if args.command == "unit":
                validator_code = _command_unit(log_file=log_file)
            elif args.command == "integration":
                validator_code = _command_integration(log_file=log_file)
            else:
                validator_code = _command_ci(log_file=log_file)

            log_file.write("\nVALIDATION SUMMARY\n")
            status_tag = "[PASS]" if validator_code == 0 else "[FAIL]"
            log_file.write(f"{status_tag} JARVISv7 backend {args.command} is validated!\n" if validator_code == 0 else f"{status_tag} JARVISv7 backend {args.command} failed!\n")

        if validator_code == 0:
            print(f"\n[PASS] JARVISv7 backend {args.command} is validated!")
        else:
            print(f"\n[FAIL] JARVISv7 backend {args.command} failed!")

        _clean_old_reports()
        return validator_code

    if args.command == "runtime":
        return _command_runtime(args)
    if args.command == "regression":
        started_at = _current_timestamp()
        report_path = VALIDATION_DIR / f"{_timestamp_slug()}-regression_backend.txt"
        xml_path = _regression_temp_xml_path()
        command = _build_pytest_command(_regression_targets(), marker_expr="not live")
        command.extend(["--junitxml", str(xml_path)])

        print(f"JARVISv7 Backend Regression Validation started at {started_at}")
        print(f"Report File: {_relative_report_path(report_path)}")
        print(f"Host Fingerprint: {fingerprint_line}")
        print(f"Pytest Command: {' '.join(command)}")

        if not _pytest_available():
            validator_code = 3
            pytest_return_code = 3
            rows, summary = [], _RegressionSuiteSummary()
            stdout = "pytest is not installed in backend/.venv"
            stderr = ""
        else:
            completed = subprocess.run(
                command,
                cwd=APP_REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            pytest_return_code = completed.returncode
            validator_code = 2 if completed.returncode == 5 else completed.returncode
            stdout = completed.stdout
            stderr = completed.stderr
            rows, summary = _collect_regression_rows(xml_path)

        if rows:
            print("UNIT TESTS")
            for row in rows:
                print(f"[{row.status}] {row.status}: {row.classname}::{row.test_name}")
        else:
            print("UNIT TESTS")
            print("No JUnit XML test rows were produced.")

        print(_format_regression_suite_summary(summary, validator_code))
        print()
        print("VALIDATION SUMMARY")
        print("[INVARIANTS]")
        print(f"UNIT={'PASS' if validator_code == 0 else 'FAIL'}")
        if validator_code == 0:
            print("[PASS] JARVISv7 backend regression is validated!")
        else:
            print("[FAIL] Validation failed - see suite output above")
        print()
        print("PYTEST STDOUT")
        print(stdout.rstrip("\n") or "<empty>")
        print()
        print("PYTEST STDERR")
        print(stderr.rstrip("\n") or "<empty>")

        report = _format_regression_report(
            started_at=started_at,
            report_path=report_path,
            fingerprint_line=fingerprint_line,
            command=command,
            validator_code=validator_code,
            pytest_return_code=pytest_return_code,
            rows=rows,
            summary=summary,
            stdout=stdout,
            stderr=stderr,
            xml_path=xml_path if xml_path.exists() else None,
        )
        _write_report_at_path(report_path, report)
        xml_path.unlink(missing_ok=True)
        return validator_code
    if args.command == "matrix":
        return _command_matrix()
    if args.command == "all":
        return _command_all()
    if args.command == "ci":
        return _command_ci()
    raise ValueError(f"unsupported command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
