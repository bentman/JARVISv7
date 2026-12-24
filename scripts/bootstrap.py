from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.logging import configure_logging, emit_host_fingerprint
from backend.app.core.paths import REPO_ROOT as APP_REPO_ROOT
from backend.app.services.startup_context import complete_startup_context, load_profile_context


def _load_profile_context():
    return load_profile_context()


def _complete_startup_context(context):
    return complete_startup_context(context)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="bootstrap.py")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trace-to")
    parser.add_argument("--profile", action="store_true")
    return parser.parse_args(argv)


def _checkpoint(index: int, total: int, name: str, ok: bool | None, reason: str) -> None:
    state = "SKIPPED" if ok is None else "PASS" if ok else "FAIL"
    print(f"[CHECKPOINT {index}/{total}] {name} -> {state} ({reason})")


def _run_command(command: list[str], dry_run: bool) -> tuple[int, str]:
    if dry_run:
        return 0, f"dry-run: would run {' '.join(command)}"
    completed = subprocess.run(command, cwd=APP_REPO_ROOT, check=False)
    if completed.returncode == 0:
        return 0, "completed"
    return completed.returncode, f"exit={completed.returncode}"


def _tool_problem(name: str, command: str, minimum: str, fix: str) -> str | None:
    """Say what is wrong with a desktop build tool, or return None when it is new enough."""
    path = shutil.which(command)
    found = None
    if path is not None:
        completed = subprocess.run([path, "--version"], capture_output=True, text=True, check=False)
        found = re.search(r"\d+(?:\.\d+)+", completed.stdout)
    if found is None:
        return f"{name} not found, {minimum} or newer needed: {fix}"
    if _version(found.group()) < _version(minimum):
        return f"{name} {found.group()} found, {minimum} or newer needed: {fix}"
    return None


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _npm_packages_current(desktop: Path) -> bool:
    """Compare installed packages with the lock file; npm leaves out optional ones for other platforms."""
    try:
        installed = json.loads((desktop / "node_modules" / ".package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    locked = json.loads((desktop / "package-lock.json").read_text(encoding="utf-8"))
    present = installed["packages"]
    return all(
        present[path].get("version") == package.get("version") if path in present else package.get("optional", False)
        for path, package in locked["packages"].items()
        if path
    )


def _setup_desktop(dry_run: bool, desktop: Path = APP_REPO_ROOT / "desktop") -> tuple[int, bool | None, str]:
    """Install the locked npm packages. A host without the desktop tools can still run the backend."""
    package = json.loads((desktop / "package.json").read_text(encoding="utf-8"))
    crate = tomllib.loads((desktop / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8"))["package"]
    node_problem = _tool_problem(
        "Node.js", "node", package["engines"]["node"].removeprefix(">="), "install the LTS release from https://nodejs.org"
    )
    rust_fix = "run `rustup update stable`" if shutil.which("rustup") else "install it from https://rustup.rs"
    rust_problem = _tool_problem("Rust", "rustc", crate["rust-version"], rust_fix)

    reason = "npm packages already match package-lock.json"
    npm = shutil.which("npm")
    if node_problem is None and npm is None:
        node_problem = "npm not found: install it with Node.js from https://nodejs.org"
    if node_problem is None and npm is not None and not _npm_packages_current(desktop):
        code, reason = _run_command([npm, "--prefix", str(desktop), "ci"], dry_run)
        if code != 0:
            return code, False, f"npm ci {reason}"
    problems = [problem for problem in (node_problem, rust_problem) if problem]
    if problems:
        return 0, None, "desktop app cannot be built; " + "; ".join(problems)
    return 0, True, reason


def _emit_header(profile, extras) -> None:
    emit_host_fingerprint(profile, extras, readiness="bootstrap-start")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    configure_logging(level="DEBUG" if args.verbose else "INFO", trace_to=args.trace_to)

    total = 6
    try:
        profile_context = _load_profile_context()
        profile = profile_context.profile
        extras = profile_context.extras
        _emit_header(profile, extras)
        _checkpoint(1, total, "profile", True, "run_profiler() completed")
    except Exception as exc:
        _emit_header(type("P", (), {"arch": "unknown", "profiled_at": "unknown"})(), [])
        _checkpoint(1, total, "profile", False, str(exc))
        return 1

    code, reason = _run_command(
        [sys.executable, "scripts/provision.py", "install"],
        args.dry_run,
    )
    _checkpoint(2, total, "provision", code == 0, reason)
    if code != 0:
        return code

    code, reason = _run_command(
        [sys.executable, "scripts/ensure_models.py"],
        args.dry_run,
    )
    _checkpoint(3, total, "ensure_models", code == 0, reason)
    if code != 0:
        return code

    try:
        startup_context = _complete_startup_context(profile_context)
        preflight = startup_context.preflight
        reason = json.dumps(
            {
                "tokens": preflight.tokens,
                "stt": startup_context.readiness["stt"],
                "tts": startup_context.readiness["tts"],
                "llm": startup_context.readiness["llm"],
                "wake": startup_context.readiness["wake"],
            },
            sort_keys=True,
        )
        _checkpoint(4, total, "preflight", not preflight.probe_errors, reason)
        if preflight.probe_errors:
            return 1
    except Exception as exc:
        _checkpoint(4, total, "preflight", False, str(exc))
        return 1

    code, reason = _run_command(
        [sys.executable, "scripts/validate_backend.py", "profile"],
        args.dry_run,
    )
    _checkpoint(5, total, "validate_profile", code == 0, reason)
    if code != 0:
        return code

    code, ok, reason = _setup_desktop(args.dry_run)
    _checkpoint(6, total, "desktop", ok, reason)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
