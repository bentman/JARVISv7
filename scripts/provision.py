from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.capabilities import HardwareProfile
from backend.app.core.logging import configure_logging, emit_host_fingerprint
from backend.app.core.paths import REPO_ROOT as APP_REPO_ROOT
from backend.app.core.settings import load_settings
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    install_argv,
    llama_install_env,
    require_installed_geniex,
    require_installed_llama,
    uses_cuda,
)
from backend.app.hardware.provisioning import (
    explain_required_extras,
    resolve_required_extras,
)

REQUIREMENTS_PATH = APP_REPO_ROOT / "backend" / "requirements.txt"
OPENWAKEWORD_PACKAGE = "openwakeword"


def _load_profiler():
    from backend.app.hardware.profiler import run_profiler

    return run_profiler


def _current_timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read_base_requirements() -> list[str]:
    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python 3.11 always has tomllib
        return []

    pyproject_path = APP_REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    dependencies = data.get("project", {}).get("dependencies", [])
    return [str(item).strip() for item in dependencies if str(item).strip()]


def _read_extra_requirements(extra: str) -> list[str]:
    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python 3.11 always has tomllib
        return []

    pyproject_path = APP_REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    optional_dependencies = data.get("project", {}).get("optional-dependencies", {})
    dependencies = optional_dependencies.get(extra, [])
    return [str(item).strip() for item in dependencies if str(item).strip()]


def _installed_distribution_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        metadata = distribution.metadata
        name = metadata.get("Name")
        if name:
            versions[_canonicalize_package_name(str(name))] = distribution.version
    return versions


def _canonicalize_package_name(name: str) -> str:
    return name.strip().lower().replace("-", "_").replace(".", "_")


def _normalize_requirement_name(requirement: str) -> str:
    candidate = requirement.split(";", 1)[0].strip()
    if "[" in candidate:
        candidate = candidate.split("[", 1)[0]
    for separator in ("<", ">", "=", "!", " "):
        if separator in candidate:
            candidate = candidate.split(separator, 1)[0]
    return _canonicalize_package_name(candidate)


def _marker_environment(profile: HardwareProfile) -> dict[str, str]:
    try:
        from packaging.markers import default_environment
    except ImportError:
        from pip._vendor.packaging.markers import default_environment

    environment = default_environment()
    environment.update(
        {
            "sys_platform": {"windows": "win32", "linux": "linux", "darwin": "darwin"}.get(
                profile.os_name, profile.os_name
            ),
            "platform_system": {
                "windows": "Windows",
                "linux": "Linux",
                "darwin": "Darwin",
            }.get(profile.os_name, profile.os_name),
            "platform_machine": {
                ("windows", "amd64"): "AMD64",
                ("windows", "arm64"): "ARM64",
                ("linux", "amd64"): "x86_64",
                ("linux", "arm64"): "aarch64",
            }.get((profile.os_name, profile.arch), profile.arch),
        }
    )
    return environment


def _requirement_applies_to_profile(requirement: str, profile: HardwareProfile) -> bool:
    _specifier, separator, marker = requirement.partition(";")
    if not separator:
        return True
    try:
        from packaging.markers import Marker
    except ImportError:
        from pip._vendor.packaging.markers import Marker

    return Marker(marker.strip()).evaluate(_marker_environment(profile))


def _selected_requirement_specs(profile: HardwareProfile) -> list[str]:
    extras = resolve_required_extras(profile)
    return [
        requirement
        for requirement in [
            *_read_base_requirements(),
            *(requirement for extra in extras for requirement in _read_extra_requirements(extra)),
        ]
        if _requirement_applies_to_profile(requirement, profile)
    ]


def _exact_requirement_version(requirement: str) -> tuple[str, str] | None:
    candidate = requirement.split(";", 1)[0].strip()
    if "==" not in candidate:
        return None
    name, version = candidate.split("==", 1)
    if "[" in name:
        name = name.split("[", 1)[0]
    normalized_name = _canonicalize_package_name(name)
    expected_version = version.strip()
    if not normalized_name or not expected_version:
        return None
    return normalized_name, expected_version


def _build_pip_install_command(extras: list[str]) -> list[str]:
    extras_spec = ",".join(extras)
    return [sys.executable, "-m", "pip", "install", "-e", f".[{extras_spec}]"]


def _linux_openwakeword_requirement(profile: HardwareProfile) -> str | None:
    requirements = [
        requirement.split(";", 1)[0].strip()
        for requirement in _selected_requirement_specs(profile)
        if _normalize_requirement_name(requirement) == OPENWAKEWORD_PACKAGE
    ]
    if len(requirements) > 1:
        raise ValueError("Linux OpenWakeWord provisioning requires one declared package")
    return requirements[0] if requirements else None


def _install_commands(
    profile: HardwareProfile,
    extras: list[str],
) -> list[list[str]]:
    editable_command = _build_pip_install_command(extras)
    if profile.os_name != "linux":
        return [editable_command]

    openwakeword_requirement = _linux_openwakeword_requirement(profile)
    if openwakeword_requirement is None:
        return [editable_command]

    requirements = [
        requirement
        for requirement in _selected_requirement_specs(profile)
        if _normalize_requirement_name(requirement) != OPENWAKEWORD_PACKAGE
    ]
    return [
        [sys.executable, "-m", "pip", "uninstall", "-y", OPENWAKEWORD_PACKAGE],
        [*editable_command, "--no-deps"],
        [sys.executable, "-m", "pip", "install", *requirements],
        [sys.executable, "-m", "pip", "install", "--no-deps", openwakeword_requirement],
    ]


def _write_requirements_lockfile(path: Path | None = None) -> None:
    if path is None:
        path = REQUIREMENTS_PATH
    lines = [
        f"# Generated by scripts/provision.py lock at {_current_timestamp()}",
        "# Base extra only. Do not edit by hand.",
        "",
    ]
    lines.extend(_read_base_requirements())
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _run_pip_install(command: list[str]) -> int:
    completed = subprocess.run(command, check=False)
    return completed.returncode


def _run_pip_check() -> tuple[int, str]:
    completed = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        capture_output=True,
        text=True,
        check=False,
    )
    output = "\n".join(
        part.rstrip("\n")
        for part in (completed.stdout, completed.stderr)
        if part
    )
    return completed.returncode, output


def _package_importable(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _pip_check_line_is_linux_openwakeword_tflite_metadata(line: str) -> bool:
    normalized = line.strip().lower()
    return (
        normalized.startswith("openwakeword ")
        and " requires tflite-runtime" in normalized
        and "not installed" in normalized
    )


def _linux_openwakeword_onnxruntime_waiver_applies(profile: HardwareProfile) -> bool:
    if profile.os_name != "linux":
        return False
    if OPENWAKEWORD_PACKAGE not in _expected_distribution_names(profile):
        return False
    installed_versions = _installed_distribution_versions()
    return (
        OPENWAKEWORD_PACKAGE in installed_versions
        and "onnxruntime" in installed_versions
        and _package_importable("openwakeword")
        and _package_importable("onnxruntime")
    )


def _evaluate_pip_check(
    profile: HardwareProfile,
    pip_check_code: int,
    pip_check_output: str,
) -> tuple[bool, list[str]]:
    if pip_check_code == 0:
        return True, []
    lines = [line for line in pip_check_output.splitlines() if line.strip()]
    if not lines or not _linux_openwakeword_onnxruntime_waiver_applies(profile):
        return False, []
    waived = [
        line
        for line in lines
        if _pip_check_line_is_linux_openwakeword_tflite_metadata(line)
    ]
    return len(waived) == len(lines), waived


def _installed_llm_server(profile: HardwareProfile, command: str) -> str:
    if command == "geniex":
        return f"GenieX {require_installed_geniex(device='npu').version}"
    llama = require_installed_llama()
    if uses_cuda(profile):
        try:
            require_installed_llama(device="CUDA")
        except LlamaRuntimeError as exc:
            return f"llama.cpp b{llama.build}, CPU only: {exc}"
    return f"llama.cpp b{llama.build}"


def _run_server_install(command: list[str], environment: dict[str, str]) -> int:
    return subprocess.run(command, check=False, env={**os.environ, **environment}).returncode


def _ensure_llm_server(profile: HardwareProfile, *, install: bool) -> int:
    """Install the host's LLM server when it is missing, trying llama.cpp when GenieX cannot be installed."""
    # The dotenv package may have been installed by this same run.
    importlib.invalidate_caches()
    if not load_settings().use_local_model:
        print("llm_server=not required (USE_LOCAL_MODEL=false)")
        return 0
    for command in host_servers(profile):
        try:
            print(f"llm_server={_installed_llm_server(profile, command)}")
            return 0
        except LlamaRuntimeError as exc:
            print(f"llm_server_missing={exc}")
        argv = install_argv(command, profile.os_name)
        environment = llama_install_env(profile) if command == "llama" else {}
        print(" ".join([*(f"{key}={value}" for key, value in environment.items()), *argv]), flush=True)
        if not install:
            continue
        try:
            # The installers' exit codes also cover "already current", so the installed command decides.
            _run_server_install(argv, environment)
            print(f"llm_server={_installed_llm_server(profile, command)}")
            return 0
        except (OSError, LlamaRuntimeError) as exc:
            print(f"llm_server_install_failed={command}: {exc}")
    return 1


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="provision.py")
    # Without SUPPRESS, a subcommand's defaults overwrite options given before it.
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    for target in (parser, shared):
        target.add_argument("--verbose", action="store_true")
        target.add_argument("--dry-run", action="store_true")
        target.add_argument("--trace-to")
        target.add_argument("--profile", action="store_true")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("install", parents=[shared])
    subparsers.add_parser("verify", parents=[shared])
    subparsers.add_parser("dry-run", parents=[shared])
    subparsers.add_parser("explain", parents=[shared])

    subparsers.add_parser("lock", parents=[shared])
    return parser.parse_args(argv)


def _provision_context() -> tuple[HardwareProfile, list[str]]:
    profiler = _load_profiler()
    report = profiler()
    extras = resolve_required_extras(report.profile)
    return report.profile, extras


def _expected_distribution_names(profile: HardwareProfile) -> set[str]:
    return {
        _normalize_requirement_name(requirement)
        for requirement in _selected_requirement_specs(profile)
        if _normalize_requirement_name(requirement)
    }


def _expected_exact_distribution_versions(
    profile: HardwareProfile,
) -> dict[str, str]:
    expected: dict[str, str] = {}
    for requirement in _selected_requirement_specs(profile):
        exact = _exact_requirement_version(requirement)
        if exact is None:
            continue
        name, version = exact
        expected[name] = version
    return expected


def _run_install(profile: HardwareProfile, extras: list[str]) -> int:
    for command in _install_commands(profile, extras):
        install_rc = _run_pip_install(command)
        if install_rc != 0:
            return install_rc

    return 0


def _run_verify(profile: HardwareProfile, extras: list[str]) -> int:
    expected_requirements = _expected_distribution_names(profile)
    expected_versions = _expected_exact_distribution_versions(profile)
    installed_versions = _installed_distribution_versions()
    installed_requirements = set(installed_versions)
    missing = sorted(expected_requirements - installed_requirements)
    version_mismatches = sorted(
        (
            name,
            expected_version,
            installed_versions.get(name, "<missing>"),
        )
        for name, expected_version in expected_versions.items()
        if name in installed_versions and installed_versions[name] != expected_version
    )
    unexpected = sorted(installed_requirements & expected_requirements)
    print(f"expected_requirements={sorted(expected_requirements)}")
    if expected_versions:
        print(f"expected_versions={dict(sorted(expected_versions.items()))}")
    print(f"installed_requirements={sorted(installed_requirements)}")
    if missing:
        print(f"missing={missing}")
    if version_mismatches:
        print(f"version_mismatches={version_mismatches}")
    if unexpected:
        print(f"present={unexpected}")
    pip_check_code, pip_check_output = _run_pip_check()
    pip_check_passed, waived_pip_check = _evaluate_pip_check(
        profile,
        pip_check_code,
        pip_check_output,
    )
    print(f"pip_check={'PASS' if pip_check_passed else 'FAIL'}")
    if waived_pip_check:
        print(f"pip_check_waived={waived_pip_check}")
    if pip_check_output:
        print(pip_check_output)
    return 0 if not missing and not version_mismatches and pip_check_passed else 1


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv or sys.argv[1:])
    configure_logging(level="DEBUG" if args.verbose else "INFO", trace_to=args.trace_to)

    if args.command == "lock":
        profile, extras = _provision_context()
        emit_host_fingerprint(profile, extras)
        if args.dry_run:
            print(f"dry-run: would write {REQUIREMENTS_PATH}")
            return 0
        _write_requirements_lockfile()
        print(f"wrote {REQUIREMENTS_PATH}")
        return 0

    profile, extras = _provision_context()
    emit_host_fingerprint(profile, extras, readiness="not-checked")

    if args.command == "explain":
        for extra, reason in explain_required_extras(profile):
            print(f"{extra}: {reason}")
        return 0

    if args.command == "dry-run":
        for command in _install_commands(profile, extras):
            print(" ".join(command))
        for extra, reason in explain_required_extras(profile):
            print(f"{extra}: {reason}")
        _ensure_llm_server(profile, install=False)
        return 0

    if args.command == "verify":
        return max(_run_verify(profile, extras), _ensure_llm_server(profile, install=False))

    if args.command == "install":
        for command in _install_commands(profile, extras):
            print(" ".join(command))
        if args.dry_run:
            _ensure_llm_server(profile, install=False)
            return 0
        return _run_install(profile, extras) or _ensure_llm_server(profile, install=True)

    raise ValueError(f"unsupported command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
