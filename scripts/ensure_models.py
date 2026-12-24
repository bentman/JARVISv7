from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("HF_HOME", str(REPO_ROOT / "cache" / "huggingface"))

import httpx
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.logging import configure_logging, emit_host_fingerprint
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    require_installed_geniex,
)
from backend.app.hardware.provisioning import resolve_required_extras
from backend.app.models.catalog import ModelEntry, get_model_entry, list_models
from backend.app.models.geniex_store import served_name, stored_model
from backend.app.models.llm_selection import select_llm_model
from huggingface_hub import hf_hub_download

MODEL_FAMILIES = ("stt", "tts", "wake")
ALL_FAMILIES = (*MODEL_FAMILIES, "llm")


def _load_profiler():
    from backend.app.hardware.profiler import run_profiler

    return run_profiler


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ensure_models.py")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trace-to")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--family", choices=ALL_FAMILIES)
    parser.add_argument("--model")
    parser.add_argument("--llm-policy")
    parser.add_argument("--all-llm", action="store_true")
    return parser.parse_args(argv)


def _source_files(entry: ModelEntry) -> list[tuple[str, str]]:
    source = entry.source
    file_name = source.get("file")
    if isinstance(file_name, str) and file_name.strip():
        target_name = entry.local_path.name if _entry_targets_single_file(entry) else Path(file_name).name
        return [(target_name, file_name)]
    files = source.get("files", [])
    if isinstance(files, list):
        return [(str(file_name), str(file_name)) for file_name in files]
    if isinstance(files, dict):
        return [(str(file_name), str(source_ref)) for file_name, source_ref in files.items()]
    raise ValueError(f"model '{entry.name}' has invalid source files metadata")


def _entry_targets_single_file(entry: ModelEntry) -> bool:
    source = entry.source
    file_name = source.get("file")
    files = source.get("files")
    return isinstance(file_name, str) and file_name.strip() and files is None and bool(entry.local_path.suffix)


def _target_for_file(entry: ModelEntry, file_name: str) -> Path:
    if _entry_targets_single_file(entry):
        return entry.local_path
    return entry.local_path / file_name


def _relative_local_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _missing_artifact_reason(entry: ModelEntry, missing: list[str]) -> str | None:
    if entry.family == "llm" and missing:
        return "Degraded-no-local-model-artifact"
    return None


def _unsupported_host_reason(entry: ModelEntry, profile: HardwareProfile | None) -> str | None:
    if profile is None:
        return None
    supported_hosts = entry.config.get("supported_hosts")
    if supported_hosts is None:
        return None
    if not isinstance(supported_hosts, list) or not all(
        isinstance(host, str) and host.strip() for host in supported_hosts
    ):
        raise ValueError(f"model '{entry.name}' has invalid supported_hosts metadata")
    host_id = f"{profile.os_name}_{profile.arch}"
    if host_id in supported_hosts:
        return None
    return f"SKIP-unsupported-host:{host_id}"


def _skipped_entry(entry: ModelEntry, reason: str) -> dict[str, Any]:
    return {
        "family": entry.family,
        "model": entry.name,
        "acquired": [],
        "missing": [],
        "ready": True,
        "state": "skipped",
        "degraded_reason": reason,
    }


def _zip_member_parts(member_name: str) -> tuple[str, ...]:
    normalized_name = member_name.replace("\\", "/")
    path = PurePosixPath(normalized_name)
    windows_path = PureWindowsPath(member_name)
    parts = tuple(part for part in path.parts if part not in {"", "."})
    if (
        not parts
        or path.is_absolute()
        or bool(windows_path.drive)
        or bool(windows_path.root)
        or any(part == ".." for part in parts)
    ):
        raise RuntimeError(f"unsafe zip member path: {member_name}")
    return parts


def _validated_zip_file_targets(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, Path]]:
    return [
        (member, Path(*_zip_member_parts(member.filename)))
        for member in archive.infolist()
        if not member.is_dir()
    ]


def _verify_entry(entry: ModelEntry) -> dict[str, Any]:
    source = entry.source
    source_type = source.get("type")

    if source_type == "url_zip":
        required_files = source.get("required_files_anywhere", [])
        required_exts = source.get("required_extensions_anywhere", [])
        if not isinstance(required_files, list) or not all(isinstance(item, str) for item in required_files):
            raise ValueError(
                f"model '{entry.name}' has invalid required_files_anywhere metadata for url_zip source"
            )
        if not isinstance(required_exts, list) or not all(isinstance(item, str) for item in required_exts):
            raise ValueError(
                f"model '{entry.name}' has invalid required_extensions_anywhere metadata for url_zip source"
            )

        discovered_files = [
            path for path in entry.local_path.rglob("*") if path.is_file() and path.stat().st_size > 0
        ]
        discovered_names = {path.name for path in discovered_files}
        discovered_exts = {path.suffix.lower() for path in discovered_files}

        missing: list[str] = []
        for file_name in required_files:
            if file_name not in discovered_names:
                missing.append(file_name)
        for ext in required_exts:
            normalized = ext.lower()
            if normalized not in discovered_exts:
                missing.append(f"*{normalized}")

        present = sorted(str(path.relative_to(entry.local_path)).replace("\\", "/") for path in discovered_files)
        try:
            local_path_rel = str(entry.local_path.relative_to(REPO_ROOT))
        except ValueError:
            local_path_rel = str(entry.local_path)
        return {
            "family": entry.family,
            "model": entry.name,
            "local_path": local_path_rel,
            "present": present,
            "missing": missing,
            "ready": not missing,
            "degraded_reason": _missing_artifact_reason(entry, missing),
        }

    missing: list[str] = []
    present: list[str] = []
    for file_name, _source_ref in _source_files(entry):
        target = _target_for_file(entry, file_name)
        if target.exists() and target.is_file() and target.stat().st_size > 0:
            present.append(file_name)
        else:
            missing.append(file_name)

    return {
        "family": entry.family,
        "model": entry.name,
        "local_path": _relative_local_path(entry.local_path),
        "present": present,
        "missing": missing,
        "ready": not missing,
        "degraded_reason": _missing_artifact_reason(entry, missing),
    }


def _geniex_binary(entry: ModelEntry, hardware_profile: HardwareProfile | None) -> Path | None:
    """The installed GenieX command when it serves this model here, and so keeps the model itself."""
    if (
        entry.family != "llm"
        or hardware_profile is None
        or "geniex" not in host_servers(hardware_profile)
        or served_name(entry) is None
    ):
        return None
    try:
        return require_installed_geniex(device="npu").path
    except LlamaRuntimeError:
        return None


def _verify_geniex_entry(entry: ModelEntry) -> dict[str, Any]:
    stored = stored_model(entry)
    file_name = Path(str(entry.source["file"])).name
    missing = [] if stored else [file_name]
    return {
        "family": entry.family,
        "model": entry.name,
        "store": "geniex",
        "local_path": str(stored) if stored else None,
        "present": [file_name] if stored else [],
        "missing": missing,
        "ready": not missing,
        "degraded_reason": _missing_artifact_reason(entry, missing),
    }


def _ensure_geniex_entry(entry: ModelEntry, binary: Path, dry_run: bool) -> dict[str, Any]:
    """Have GenieX pull the catalog's model when its store lacks it; other stored models are untouched."""
    acquired: list[str] = []
    if stored_model(entry) is None:
        acquired = [Path(str(entry.source["file"])).name]
        if not dry_run:
            name = str(served_name(entry))
            # Stdout carries this script's JSON result, so GenieX reports progress on stderr.
            result = subprocess.run(
                [str(binary), "--skip-update", "pull", name, "--model-hub", "hf", "--model-type", "llm"],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=sys.stderr,
            )
            if result.returncode != 0:
                raise RuntimeError(f"geniex pull {name} exited with {result.returncode}")
    verify = _verify_geniex_entry(entry)
    return {**verify, "dry_run": dry_run, "acquired": acquired, "ready": dry_run or verify["ready"]}


def _verify_family(
    family: str,
    model_name: str | None = None,
    hardware_profile: HardwareProfile | None = None,
    llm_policy: str | None = None,
    all_llm: bool = False,
) -> tuple[int, dict[str, Any]]:
    if model_name:
        entries = [get_model_entry(family, model_name)]
        selected_policy: str | None = None
    elif family == "llm" and not all_llm and hardware_profile is not None:
        selection = select_llm_model("voice_chat", hardware_profile, policy=llm_policy)
        entries = [get_model_entry(family, selection.model_id)]
        selected_policy = selection
    else:
        entries = [ModelEntry(family=family, name=name, config=config) for name, config in list_models(family).items()]
        selected_policy = None

    results = [
        _skipped_entry(entry, reason)
        if (reason := _unsupported_host_reason(entry, hardware_profile)) is not None
        else _verify_geniex_entry(entry)
        if _geniex_binary(entry, hardware_profile) is not None
        else _verify_entry(entry)
        for entry in entries
    ]
    payload = {
        "family": family,
        "models": results,
        "ready": all(result["ready"] for result in results),
    }
    if family == "llm" and selected_policy is not None:
        payload["selection"] = {
            "policy": selected_policy.policy,
            "model": entries[0].name,
            "mode": selected_policy.mode,
            "role": selected_policy.role,
            "hardware_selector": selected_policy.hardware_selector,
        }
    return (0 if all(result["ready"] for result in results) else 1), payload


def _download_huggingface(entry: ModelEntry, dry_run: bool) -> list[str]:
    source = entry.source
    repo_id = source.get("repo_id")
    subfolder = source.get("subfolder")
    if not isinstance(repo_id, str) or not repo_id:
        raise ValueError(f"model '{entry.name}' is missing Hugging Face repo_id")

    acquired: list[str] = []
    if not dry_run:
        target_root = entry.local_path.parent if _entry_targets_single_file(entry) else entry.local_path
        target_root.mkdir(parents=True, exist_ok=True)

    for file_name, source_ref in _source_files(entry):
        if source_ref != file_name:
            repo_filename = source_ref
        elif isinstance(subfolder, str) and subfolder:
            repo_filename = f"{subfolder.strip('/')}/{file_name}"
        else:
            repo_filename = file_name
        target = _target_for_file(entry, file_name)
        if dry_run:
            acquired.append(file_name)
            continue
        downloaded = Path(hf_hub_download(repo_id=repo_id, filename=repo_filename))
        shutil.copyfile(downloaded, target)
        if target.stat().st_size <= 0:
            raise RuntimeError(f"downloaded zero-byte file: {target}")
        acquired.append(file_name)
    return acquired


def _download_urls(entry: ModelEntry, dry_run: bool) -> list[str]:
    acquired: list[str] = []
    if not dry_run:
        entry.local_path.mkdir(parents=True, exist_ok=True)

    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        for file_name, url in _source_files(entry):
            if not url.startswith("https://"):
                raise ValueError(f"model '{entry.name}' file '{file_name}' has invalid URL")
            target = entry.local_path / file_name
            if dry_run:
                acquired.append(file_name)
                continue
            with client.stream("GET", url) as response:
                response.raise_for_status()
                with target.open("wb") as stream:
                    for chunk in response.iter_bytes():
                        if chunk:
                            stream.write(chunk)
            if target.stat().st_size <= 0:
                raise RuntimeError(f"downloaded zero-byte file: {target}")
            acquired.append(file_name)
    return acquired


def _download_url_zip(entry: ModelEntry, dry_run: bool) -> list[str]:
    source = entry.source
    url = source.get("url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"model '{entry.name}' has invalid url for url_zip source")

    if dry_run:
        required_files = source.get("required_files_anywhere", [])
        if isinstance(required_files, list) and required_files:
            return [str(item) for item in required_files if isinstance(item, str)]
        return ["<archive-extracted>"]

    with httpx.Client(follow_redirects=True, timeout=300.0) as client:
        response = client.get(url)
        response.raise_for_status()
        payload = response.content

    extracted: list[str] = []
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        targets = _validated_zip_file_targets(archive)
        entry.local_path.mkdir(parents=True, exist_ok=True)
        for member, target_name in targets:
            target = entry.local_path / target_name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            extracted.append(target_name.as_posix())

    if not extracted:
        raise RuntimeError(f"zip source for model '{entry.name}' extracted no files")
    return extracted


def _ensure_entry(entry: ModelEntry, dry_run: bool) -> dict[str, Any]:
    if not dry_run:
        existing = _verify_entry(entry)
        if existing["ready"]:
            return {
                "family": entry.family,
                "model": entry.name,
                "dry_run": False,
                "acquired": [],
                "ready": True,
                "missing": [],
            }
    source_type = entry.source.get("type")
    if source_type == "huggingface":
        acquired = _download_huggingface(entry, dry_run)
    elif source_type == "url":
        acquired = _download_urls(entry, dry_run)
    elif source_type == "url_zip":
        if isinstance(entry.source.get("handoff_package"), str) and not entry.source.get("url"):
            verify = _verify_entry(entry)
            return {
                "family": entry.family,
                "model": entry.name,
                "dry_run": dry_run,
                "acquired": [],
                "ready": True,
                "missing": verify["missing"],
                "state": "ready" if verify["ready"] else "skipped",
                "degraded_reason": None if verify["ready"] else "SKIP-local-handoff-artifact-missing",
            }
        acquired = _download_url_zip(entry, dry_run)
    else:
        raise ValueError(f"model '{entry.name}' has unsupported source type '{source_type}'")

    verify = {"ready": dry_run, "missing": [], "present": acquired}
    if not dry_run:
        verify = _verify_entry(entry)
    return {
        "family": entry.family,
        "model": entry.name,
        "dry_run": dry_run,
        "acquired": acquired,
        "ready": bool(verify["ready"]),
        "missing": verify["missing"],
    }


def _ensure_family(
    family: str,
    model_name: str | None,
    dry_run: bool,
    hardware_profile: HardwareProfile | None = None,
    llm_policy: str | None = None,
    all_llm: bool = False,
) -> tuple[int, dict[str, Any]]:
    if model_name:
        entries = [get_model_entry(family, model_name)]
        selected_policy: str | None = None
    elif family == "llm" and not all_llm and hardware_profile is not None:
        selection = select_llm_model("voice_chat", hardware_profile, policy=llm_policy)
        entries = [get_model_entry(family, selection.model_id)]
        selected_policy = selection
    else:
        entries = [ModelEntry(family=family, name=name, config=config) for name, config in list_models(family).items()]
        selected_policy = None

    results = [
        _skipped_entry(entry, reason)
        if (reason := _unsupported_host_reason(entry, hardware_profile)) is not None
        else _ensure_geniex_entry(entry, geniex, dry_run)
        if (geniex := _geniex_binary(entry, hardware_profile)) is not None
        else _ensure_entry(entry, dry_run)
        for entry in entries
    ]
    payload = {
        "family": family,
        "models": results,
        "ready": all(result["ready"] for result in results),
    }
    if family == "llm" and selected_policy is not None:
        payload["selection"] = {
            "policy": selected_policy.policy,
            "model": entries[0].name,
            "mode": selected_policy.mode,
            "role": selected_policy.role,
            "hardware_selector": selected_policy.hardware_selector,
        }
    return (0 if all(result["ready"] for result in results) else 1), payload


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv or sys.argv[1:])
    configure_logging(level="DEBUG" if args.verbose else "INFO", trace_to=args.trace_to)
    profiler = _load_profiler()
    report = profiler()
    extras = resolve_required_extras(report.profile)
    emit_host_fingerprint(report.profile, extras, readiness="models")

    families = [args.family] if args.family else list(ALL_FAMILIES)
    exit_code = 0
    results: list[dict[str, Any]] = []
    for family in families:
        if args.verify_only:
            code, result = _verify_family(
                family,
                args.model,
                hardware_profile=report.profile,
                llm_policy=args.llm_policy,
                all_llm=args.all_llm,
            )
        else:
            code, result = _ensure_family(
                family,
                args.model,
                args.dry_run,
                hardware_profile=report.profile,
                llm_policy=args.llm_policy,
                all_llm=args.all_llm,
            )
        exit_code = max(exit_code, code)
        results.append(result)

    print(json.dumps({"families": results, "ready": exit_code == 0}, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
