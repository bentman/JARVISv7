from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.paths import REPO_ROOT
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    require_installed_geniex,
    require_installed_llama,
)
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.catalog import ModelCatalogError, ModelEntry, get_model_entry
from backend.app.models.geniex_store import served_name, stored_model


@dataclass(frozen=True, slots=True)
class _SelectedServer:
    profile_id: str
    serve_profile: dict[str, Any]
    binary_path: Path
    version: str
    skipped: list[str]


@dataclass(frozen=True, slots=True)
class LLMServeProfileResolution:
    model_id: str
    route: str
    serve_profile_id: str
    local_model_path: Path
    binary_path: Path
    base_url: str
    accelerator: str
    launch: dict[str, Any]
    generation_defaults: dict[str, Any]
    selected_reason: str
    # The installed command that serves, or "helper" for a llama-server built with docs/helpers.
    server: str = "llama"
    served_model: str | None = None
    model_mode: str | None = None
    model_policy: str | None = None
    model_role: str | None = None
    model_selection_reason: str | None = None
    degraded_reasons: list[str] = field(default_factory=list)

    @property
    def degraded_reason(self) -> str | None:
        if not self.degraded_reasons:
            return None
        return "; ".join(self.degraded_reasons)


def resolve_llm_serve_profile(
    route: str,
    profile: HardwareProfile,
    preflight: PreflightResult,
    *,
    settings: Settings | None = None,
    flags: CapabilityFlags | None = None,
    model_name: str | None = None,
    entry: ModelEntry | None = None,
    geniex_unavailable: str | None = None,
) -> LLMServeProfileResolution:
    """Pick the first serve profile whose hardware and server are both present, ending at the CPU."""
    selected_entry = entry or get_model_entry("llm", model_name)
    config = selected_entry.config
    if route not in config.get("routes", []):
        raise ModelCatalogError(f"route '{route}' is not declared for LLM model '{selected_entry.name}'")

    resolved_settings = settings or load_settings()
    override = _override_path(resolved_settings.llama_cpp_binary_path)
    geniex_model = stored_model(selected_entry)
    # The GenieX copy is a plain GGUF, so llama.cpp can read it too.
    model_path = selected_entry.local_path
    if geniex_model is not None and not model_path.is_file():
        model_path = geniex_model
    model_path = _override_path(resolved_settings.llama_cpp_model_path) or model_path
    geniex_unavailable = geniex_unavailable or _geniex_model_unavailable(
        selected_entry, geniex_model, resolved_settings
    )

    candidates = _host_profiles(config, selected_entry.name, profile, override)
    selected = _select_server(
        [item for item in candidates if _hardware_ready(str(item[1]["accelerator"]), profile, preflight, flags)],
        resolved_settings,
        override,
        geniex_unavailable,
    )
    serve_profile, skipped = selected.serve_profile, selected.skipped
    accelerator, command = str(serve_profile["accelerator"]), serve_profile.get("command")
    if command == "geniex" and geniex_model is not None:
        model_path = geniex_model
    degraded_reasons: list[str] = []
    if not _is_file(model_path):
        degraded_reasons.append("Degraded-no-local-model-artifact")
    if not _is_file(selected.binary_path):
        degraded_reasons.append(f"Degraded-no-sidecar-binary: {'; '.join(skipped)}")
    if override is not None and not _names_server(serve_profile, override):
        skipped.append(f"LLAMA_CPP_BINARY_PATH names no server usable here: {override}")
    reason = f"selected current-host {accelerator} serve profile {selected.profile_id} with {selected.version}"

    return LLMServeProfileResolution(
        model_id=selected_entry.name,
        route=route,
        serve_profile_id=selected.profile_id,
        local_model_path=model_path,
        binary_path=selected.binary_path,
        base_url=f"http://{resolved_settings.llama_cpp_host}:{resolved_settings.llama_cpp_port}",
        accelerator=accelerator,
        launch=dict(serve_profile.get("launch", {})),
        generation_defaults=dict(config.get("generation_defaults", {})),
        selected_reason="; ".join([reason, *skipped]),
        server=command or "helper",
        served_model=served_name(selected_entry) if command == "geniex" else None,
        degraded_reasons=degraded_reasons,
    )


def _select_server(
    candidates: list[tuple[str, dict[str, Any]]],
    settings: Settings,
    override: Path | None,
    geniex_unavailable: str | None,
) -> _SelectedServer:
    skipped: list[str] = []
    for profile_id, serve_profile in candidates:
        command = serve_profile.get("command")
        if command is None and not _is_file(_repo_path(Path(serve_profile["binary_path"]))):
            continue
        try:
            binary_path, version = _find_server(serve_profile, settings, override, geniex_unavailable)
        except LlamaRuntimeError as exc:
            if str(exc) not in skipped:
                skipped.append(str(exc))
            continue
        return _SelectedServer(profile_id, serve_profile, binary_path, version, skipped)
    # Nothing can serve, so the CPU profile is reported with every reason collected above.
    profile_id, serve_profile = next(item for item in candidates if item[1]["accelerator"] == "cpu")
    return _SelectedServer(
        profile_id, serve_profile, Path(str(serve_profile["command"])), "no installed server", skipped
    )


def _host_profiles(
    config: dict[str, Any], model_name: str, profile: HardwareProfile, override: Path | None
) -> list[tuple[str, dict[str, Any]]]:
    """This host's profiles in catalog order, except that one naming the operator's server goes first."""
    raw_profiles = config.get("serve_profiles")
    if not isinstance(raw_profiles, dict):
        raise ModelCatalogError(f"LLM model '{model_name}' has invalid serve_profiles metadata")
    matching = [
        (profile_id, item)
        for profile_id, item in raw_profiles.items()
        if (item["os"], item["arch"]) == (profile.os_name, profile.arch)
    ]
    matching.sort(key=lambda pair: pair[1]["accelerator"] == "cpu")
    if not matching or matching[-1][1]["accelerator"] != "cpu":
        raise ModelCatalogError(
            f"LLM model '{model_name}' has no CPU serve profile for {profile.os_name}/{profile.arch}"
        )
    if override is not None:
        matching.sort(key=lambda pair: not _names_server(pair[1], override))
    return matching


def _names_server(serve_profile: dict[str, Any], path: Path) -> bool:
    command = serve_profile.get("command")
    if command is None:
        return _repo_path(Path(serve_profile["binary_path"])) == path
    return path.stem.lower() == command


def _hardware_ready(
    accelerator: str,
    profile: HardwareProfile,
    preflight: PreflightResult,
    flags: CapabilityFlags | None,
) -> bool:
    qualcomm_npu = profile.npu_vendor == "qualcomm" and profile.npu_available
    if accelerator == "cpu":
        return True
    if accelerator == "gpu.cuda":
        return (
            profile.gpu_vendor == "nvidia"
            and profile.cuda_available
            and (flags is None or flags.supports_cuda_llm)
        )
    if accelerator == "npu.hexagon":
        return qualcomm_npu
    if accelerator == "npu.qnn":
        return (
            qualcomm_npu
            and (flags is None or flags.qnn_available)
            and {"ep:QNNExecutionProvider", "dll:QnnHtp"} <= set(preflight.tokens)
        )
    if accelerator == "gpu.opencl.adreno":
        return (
            profile.gpu_vendor == "qualcomm"
            and profile.gpu_available
            and "opencl:adreno" in preflight.tokens
        )
    raise ModelCatalogError(f"unknown LLM accelerator '{accelerator}'")


def _find_server(
    serve_profile: dict[str, Any],
    settings: Settings,
    override: Path | None,
    geniex_unavailable: str | None,
) -> tuple[Path, str]:
    """The proven server for a profile and how to name it, or the reason it cannot be used."""
    command = serve_profile.get("command")
    if command is None:
        return _repo_path(Path(serve_profile["binary_path"])), "a docs/helpers build"
    selected = override if override is not None and _names_server(serve_profile, override) else None
    if command == "geniex":
        device = str(serve_profile["launch"]["device"])
        geniex = require_installed_geniex(selected, device=device)
        if geniex_unavailable:
            raise LlamaRuntimeError(geniex_unavailable)
        return geniex.path, f"installed GenieX {geniex.version} on {device}"
    llama = require_installed_llama(
        selected,
        device="CUDA" if serve_profile["accelerator"] == "gpu.cuda" else None,
        version=settings.llama_cpp_version,
    )
    return llama.path, f"installed llama.cpp b{llama.build}"


def _geniex_model_unavailable(entry: ModelEntry, stored: Path | None, settings: Settings) -> str | None:
    if (settings.llama_cpp_model_path or "").strip():
        return "GenieX serves only models in its own store, and LLAMA_CPP_MODEL_PATH names a file"
    if stored is None:
        return (
            f"GenieX does not have {served_name(entry) or entry.name}; "
            "run scripts/ensure_models.py --family llm"
        )
    return None


def _override_path(raw_path: str | None) -> Path | None:
    if raw_path is None or not raw_path.strip():
        return None
    return _repo_path(Path(raw_path))


def _is_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _repo_path(path: Path) -> Path:
    if path.is_absolute():
        return path
    return REPO_ROOT / path


def openai_api_base(base_url: str) -> str:
    """The base an OpenAI-compatible client calls: always ends in /v1."""
    normalized = base_url.rstrip("/")
    return normalized if normalized.endswith("/v1") else f"{normalized}/v1"


def server_origin(base_url: str) -> str:
    """The server root the /health and /v1/models probes call: never carries a path.

    A configured endpoint is an API base and legitimately ends in /v1, so a probe that
    appends its own /v1 to it asks for /v1/v1/models and is answered with a 404.
    """
    parsed = urlsplit(base_url)
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", "")).rstrip("/")
