from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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
from backend.app.models.geniex_store import stored_model
from backend.app.models.library import default_model_id, list_local_models
from backend.app.services.model_downloads import pull_argv
from huggingface_hub import hf_hub_download

# Speech and wake files are copied into `models/`, so their downloads stay out of the shared cache.
STAGING_CACHE = REPO_ROOT / "cache" / "huggingface" / "hub"
MODEL_FAMILIES = ("stt", "tts", "wake")
ALL_FAMILIES = (*MODEL_FAMILIES, "llm")
HANDOFF_MISSING = "SKIP-local-handoff-artifact-missing"


def _load_profiler():
    from backend.app.hardware.profiler import run_profiler

    return run_profiler


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ensure_models.py")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trace-to")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--family", choices=ALL_FAMILIES)
    parser.add_argument("--model")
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
            "degraded_reason": None,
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
        "degraded_reason": None,
    }


def _geniex_binary(hardware_profile: HardwareProfile | None) -> Path | None:
    """The installed GenieX command when it serves the language model here."""
    if hardware_profile is None or "geniex" not in host_servers(hardware_profile):
        return None
    try:
        return require_installed_geniex(device="npu").path
    except LlamaRuntimeError:
        return None


def _has_llm(model_id: str, geniex: Path | None) -> bool:
    model = next((item for item in list_local_models() if item.model_id == model_id), None)
    return model is not None and (geniex is None or stored_model(model.entry) is not None)


def _llm_result(model_id: str, present: bool, *, acquired: list[str], dry_run: bool) -> dict[str, Any]:
    ready = present or dry_run
    return {
        "family": "llm",
        "model": model_id,
        "dry_run": dry_run,
        "acquired": acquired,
        "present": [model_id] if present else [],
        "missing": [] if present else [model_id],
        "ready": ready,
        "degraded_reason": None if ready else "Degraded-no-local-model-artifact",
    }


def _ensure_llm(model_id: str, hardware_profile: HardwareProfile | None, dry_run: bool) -> dict[str, Any]:
    """Have this computer's server pull the model, named `repo:QUANT`, when it lacks it."""
    repository, separator, quantization = model_id.rpartition(":")
    if not separator:
        raise ValueError(f"name the model as repository:QUANTIZATION, not '{model_id}'")
    geniex = _geniex_binary(hardware_profile)
    if _has_llm(model_id, geniex):
        return _llm_result(model_id, True, acquired=[], dry_run=dry_run)
    if not dry_run:
        argv = pull_argv(repository, quantization, geniex=geniex)
        # Stdout carries this script's JSON result, so the server reports progress on stderr.
        result = subprocess.run(argv, check=False, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        if result.returncode != 0:
            raise RuntimeError(f"pulling {model_id} exited with {result.returncode}")
    return _llm_result(
        model_id, not dry_run and _has_llm(model_id, geniex), acquired=[model_id], dry_run=dry_run
    )


def _is_optional(entry: ModelEntry) -> bool:
    """A hand-built model has no download, so setup goes on without it."""
    return isinstance(entry.source.get("handoff_package"), str) and not entry.source.get("url")


def _verify_family(
    family: str,
    model_name: str | None = None,
    hardware_profile: HardwareProfile | None = None,
) -> tuple[int, dict[str, Any]]:
    if family == "llm":
        model_id = model_name or default_model_id()
        present = _has_llm(model_id, _geniex_binary(hardware_profile))
        results = [_llm_result(model_id, present, acquired=[], dry_run=False)]
    else:
        if model_name:
            entries = [get_model_entry(family, model_name)]
        else:
            entries = [ModelEntry(family=family, name=name, config=config) for name, config in list_models(family).items()]
        results = [
            _skipped_entry(entry, reason)
            if (reason := _unsupported_host_reason(entry, hardware_profile)) is not None
            else _skipped_entry(entry, HANDOFF_MISSING)
            if model_name is None and _is_optional(entry) and not _verify_entry(entry)["ready"]
            else _verify_entry(entry)
            for entry in entries
        ]
    payload = {
        "family": family,
        "models": results,
        "ready": all(result["ready"] for result in results),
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
        downloaded = Path(hf_hub_download(repo_id=repo_id, filename=repo_filename, cache_dir=STAGING_CACHE))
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
            # Any non-empty target counts as ready, so an interrupted download must not leave one.
            partial = target.with_name(f"{target.name}.partial")
            with client.stream("GET", url) as response:
                response.raise_for_status()
                with partial.open("wb") as stream:
                    for chunk in response.iter_bytes():
                        if chunk:
                            stream.write(chunk)
            if partial.stat().st_size <= 0:
                raise RuntimeError(f"downloaded zero-byte file: {target}")
            partial.replace(target)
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

    extracted: list[str] = []
    with (
        tempfile.TemporaryFile() as temp_zip,
        httpx.Client(follow_redirects=True, timeout=300.0) as client,
    ):
        with client.stream("GET", url) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                temp_zip.write(chunk)
        temp_zip.seek(0)
        with zipfile.ZipFile(temp_zip) as archive:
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
        if _is_optional(entry):
            verify = _verify_entry(entry)
            return {
                "family": entry.family,
                "model": entry.name,
                "dry_run": dry_run,
                "acquired": [],
                "ready": True,
                "missing": verify["missing"],
                "state": "ready" if verify["ready"] else "skipped",
                "degraded_reason": None if verify["ready"] else HANDOFF_MISSING,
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
) -> tuple[int, dict[str, Any]]:
    if family == "llm":
        results = [_ensure_llm(model_name or default_model_id(), hardware_profile, dry_run)]
    else:
        if model_name:
            entries = [get_model_entry(family, model_name)]
        else:
            entries = [ModelEntry(family=family, name=name, config=config) for name, config in list_models(family).items()]
        results = [
            _skipped_entry(entry, reason)
            if (reason := _unsupported_host_reason(entry, hardware_profile)) is not None
            else _ensure_entry(entry, dry_run)
            for entry in entries
        ]
    payload = {
        "family": family,
        "models": results,
        "ready": all(result["ready"] for result in results),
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
            )
        else:
            code, result = _ensure_family(
                family,
                args.model,
                args.dry_run,
                hardware_profile=report.profile,
            )
        exit_code = max(exit_code, code)
        results.append(result)

    print(json.dumps({"families": results, "ready": exit_code == 0}, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
