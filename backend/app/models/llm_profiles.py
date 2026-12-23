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
class ServeProfileCandidate:
    profile_id: str
    accelerator: str
    reason: str


@dataclass(frozen=True, slots=True)
class _ServeRuntime:
    binary_path: Path
    launch: dict[str, Any]
    installed: bool = False
    note: str = ""
    command: str = "llama"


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
    installed_runtime: bool = False
    installed_command: str = "llama"
    installed_model: str | None = None
    model_mode: str | None = None
    model_policy: str | None = None
    model_role: str | None = None
    model_selection_reason: str | None = None
    degraded_reasons: list[str] = field(default_factory=list)
    degraded_candidates: list[ServeProfileCandidate] = field(default_factory=list)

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
    installed_unavailable: str | None = None,
) -> LLMServeProfileResolution:
    selected_entry = entry or get_model_entry("llm", model_name)
    config = selected_entry.config
    routes = config.get("routes", [])
    if route not in routes:
        raise ModelCatalogError(f"route '{route}' is not declared for LLM model '{selected_entry.name}'")

    serve_profiles = _serve_profiles(config, selected_entry.name)

    cpu_profile_id = _cpu_profile_id(profile)
    cpu_serve_profile = serve_profiles.get(cpu_profile_id)
    if not isinstance(cpu_serve_profile, dict):
        raise ModelCatalogError(
            f"LLM model '{selected_entry.name}' has no CPU serve profile for {profile.os_name}/{profile.arch}"
        )

    resolved_settings = settings or load_settings()
    geniex_model = stored_model(selected_entry)
    # The GenieX copy is a plain GGUF, so the bundled runtime can read it too.
    default_model_path = selected_entry.local_path
    if geniex_model is not None and not default_model_path.is_file():
        default_model_path = geniex_model
    local_model_path = _settings_path_override(resolved_settings.llama_cpp_model_path, default_model_path)
    installed_unavailable = installed_unavailable or _geniex_model_unavailable(
        selected_entry, geniex_model, resolved_settings
    )
    selected_profile_id, selected_profile, degraded_candidates = _select_current_host_profile(
        serve_profiles,
        cpu_profile_id,
        cpu_serve_profile,
        profile,
        preflight,
        flags,
        local_model_path,
        resolved_settings,
        installed_unavailable,
    )
    runtime = _serve_runtime(
        selected_profile,
        selected_profile_id,
        selected_entry.name,
        resolved_settings,
        installed_unavailable,
    )
    note = runtime.note or _rejected_geniex_note(
        serve_profiles, degraded_candidates, selected_entry.name, resolved_settings, installed_unavailable
    )
    uses_geniex = runtime.installed and runtime.command == "geniex"
    if uses_geniex and geniex_model is not None:
        local_model_path = geniex_model
    binary_path = runtime.binary_path
    base_url = _base_url(selected_profile, resolved_settings)
    accelerator = str(selected_profile.get("accelerator", "cpu"))
    degraded_reasons = _selected_degraded_reasons(local_model_path, binary_path)

    return LLMServeProfileResolution(
        model_id=selected_entry.name,
        route=route,
        serve_profile_id=selected_profile_id,
        local_model_path=local_model_path,
        binary_path=binary_path,
        base_url=base_url,
        accelerator=accelerator,
        launch=runtime.launch,
        generation_defaults=dict(config.get("generation_defaults", {})),
        selected_reason=_selected_reason(selected_profile_id, accelerator) + note,
        installed_runtime=runtime.installed,
        installed_command=runtime.command,
        installed_model=served_name(selected_entry) if uses_geniex else None,
        degraded_reasons=degraded_reasons,
        degraded_candidates=degraded_candidates,
    )


def _cpu_profile_id(profile: HardwareProfile) -> str:
    return f"{profile.os_name}_{profile.arch}_cpu"


def _serve_profiles(config: dict[str, Any], model_name: str) -> dict[str, Any]:
    raw_profiles = config.get("serve_profiles", {})
    if not isinstance(raw_profiles, dict):
        raise ModelCatalogError(f"LLM model '{model_name}' has invalid serve_profiles metadata")

    hardware_profiles = raw_profiles.get("hardware_profiles")
    if hardware_profiles is None:
        return raw_profiles
    if not isinstance(hardware_profiles, dict):
        raise ModelCatalogError(
            f"LLM model '{model_name}' has invalid serve_profiles.hardware_profiles metadata"
        )
    return hardware_profiles


def _select_current_host_profile(
    serve_profiles: dict[str, Any],
    cpu_profile_id: str,
    cpu_serve_profile: dict[str, Any],
    profile: HardwareProfile,
    preflight: PreflightResult,
    flags: CapabilityFlags | None,
    local_model_path: Path,
    settings: Settings,
    installed_unavailable: str | None,
) -> tuple[str, dict[str, Any], list[ServeProfileCandidate]]:
    selected_profile_id = cpu_profile_id
    selected_profile = cpu_serve_profile
    degraded_candidates: list[ServeProfileCandidate] = []

    for profile_id, candidate in serve_profiles.items():
        if not isinstance(candidate, dict):
            continue
        if profile_id == cpu_profile_id:
            continue
        if candidate.get("os") != profile.os_name or candidate.get("arch") != profile.arch:
            continue

        accelerator = str(candidate.get("accelerator", "cpu"))
        if accelerator == "cpu":
            continue

        reason = _accelerator_degraded_reason(
            profile_id,
            candidate,
            profile,
            preflight,
            flags,
            local_model_path,
            settings,
            installed_unavailable,
        )
        if reason is None and selected_profile_id == cpu_profile_id:
            selected_profile_id = profile_id
            selected_profile = candidate
            continue
        if reason is not None:
            degraded_candidates.append(
                ServeProfileCandidate(
                    profile_id=profile_id,
                    accelerator=accelerator,
                    reason=reason,
                )
            )

    return selected_profile_id, selected_profile, degraded_candidates


def _selected_reason(profile_id: str, accelerator: str) -> str:
    if accelerator == "cpu":
        return f"selected current-host CPU serve profile {profile_id}"
    return f"selected current-host {accelerator} serve profile {profile_id}"


def _installed_command(serve_profile: dict[str, Any]) -> str | None:
    installed_config = serve_profile.get("installed_runtime")
    if not isinstance(installed_config, dict):
        return None
    return str(installed_config.get("command", "llama"))


def _serve_runtime(
    serve_profile: dict[str, Any],
    profile_id: str,
    model_name: str,
    settings: Settings,
    installed_unavailable: str | None = None,
) -> _ServeRuntime:
    """Prefer the operator's installed command where the profile supports it."""
    launch = dict(serve_profile.get("launch", {}))
    bundled = _profile_path(serve_profile, "binary_path", model_name, profile_id)
    override = _settings_path_override(settings.llama_cpp_binary_path, bundled)
    command = _installed_command(serve_profile)
    names_installed_command = override.stem.lower() == command
    overridden = bool((settings.llama_cpp_binary_path or "").strip())
    if command is None or (overridden and not names_installed_command):
        return _ServeRuntime(override, launch)
    installed_launch = serve_profile["installed_runtime"].get("launch", {})
    selected = override if names_installed_command else None
    try:
        if command == "geniex":
            geniex = require_installed_geniex(selected, device=str(installed_launch.get("device")))
            if installed_unavailable:
                raise LlamaRuntimeError(installed_unavailable)
            # GenieX takes none of the llama-server options, so its launch is not merged.
            return _ServeRuntime(
                geniex.path,
                dict(installed_launch),
                installed=True,
                note=f" with installed GenieX {geniex.version} on {installed_launch['device']}",
                command=command,
            )
        installed = require_installed_llama(
            selected,
            device="CUDA" if serve_profile.get("accelerator") == "gpu.cuda" else None,
            version=settings.llama_cpp_version,
        )
    except LlamaRuntimeError as exc:
        return _ServeRuntime(bundled, launch, note=f"; using the bundled runtime: {exc}")
    return _ServeRuntime(
        installed.path,
        {**launch, **installed_launch},
        installed=True,
        note=f" with installed llama.cpp b{installed.build}",
    )


def _geniex_model_unavailable(entry: ModelEntry, stored: Path | None, settings: Settings) -> str | None:
    if (settings.llama_cpp_model_path or "").strip():
        return "GenieX serves only models in its own store, and LLAMA_CPP_MODEL_PATH names a file"
    if stored is None:
        return (
            f"GenieX does not have {served_name(entry) or entry.name}; "
            "run scripts/ensure_models.py --family llm"
        )
    return None


def _rejected_geniex_note(
    serve_profiles: dict[str, Any],
    degraded_candidates: list[ServeProfileCandidate],
    model_name: str,
    settings: Settings,
    installed_unavailable: str | None,
) -> str:
    """Why this host fell back past a profile that only GenieX serves."""
    for candidate in degraded_candidates:
        serve_profile = serve_profiles[candidate.profile_id]
        if _installed_command(serve_profile) == "geniex":
            runtime = _serve_runtime(
                serve_profile, candidate.profile_id, model_name, settings, installed_unavailable
            )
            if not runtime.installed:
                return runtime.note
    return ""


def _settings_path_override(raw_path: str | None, default_path: Path) -> Path:
    if raw_path is None or not raw_path.strip():
        return default_path
    return _repo_path(Path(raw_path))


def _profile_path(serve_profile: dict[str, Any], field_name: str, model_name: str, profile_id: str) -> Path:
    raw_path = serve_profile.get(field_name)
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ModelCatalogError(f"LLM model '{model_name}' profile '{profile_id}' has no {field_name}")
    return _repo_path(Path(raw_path))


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


def _base_url(serve_profile: dict[str, Any], settings: Settings) -> str:
    if settings.llama_cpp_base_url:
        return settings.llama_cpp_base_url.rstrip("/")
    raw_base_url = serve_profile.get("base_url")
    if isinstance(raw_base_url, str) and raw_base_url.strip():
        return raw_base_url.rstrip("/")
    host = str(serve_profile.get("host", "127.0.0.1"))
    port = int(serve_profile.get("port", 8080))
    return f"http://{host}:{port}"


def _selected_degraded_reasons(local_model_path: Path, binary_path: Path) -> list[str]:
    reasons: list[str] = []
    if not local_model_path.is_file() or local_model_path.stat().st_size <= 0:
        reasons.append("Degraded-no-local-model-artifact")
    if not binary_path.is_file() or binary_path.stat().st_size <= 0:
        reasons.append("Degraded-no-sidecar-binary")
    return reasons


def _accelerator_degraded_reason(
    profile_id: str,
    candidate: dict[str, Any],
    profile: HardwareProfile,
    preflight: PreflightResult,
    flags: CapabilityFlags | None,
    local_model_path: Path,
    settings: Settings,
    installed_unavailable: str | None = None,
) -> str | None:
    close_reason = candidate.get("close_if_unavailable")
    accelerator = str(candidate.get("accelerator", ""))

    if accelerator == "gpu.cuda":
        cuda_ready = (
            profile.gpu_vendor == "nvidia"
            and profile.cuda_available
            and (flags is None or flags.supports_cuda_llm)
        )
        if not cuda_ready:
            return str(close_reason or "Degraded-accelerator-unavailable")
    elif accelerator == "npu.qnn":
        qnn_ready = (
            profile.npu_vendor == "qualcomm"
            and profile.npu_available
            and (flags is None or flags.qnn_available)
            and "ep:QNNExecutionProvider" in preflight.tokens
            and "dll:QnnHtp" in preflight.tokens
        )
        if not qnn_ready:
            return str(close_reason or "Degraded-accelerator-unavailable")
    elif _installed_command(candidate) == "geniex":
        if not (
            profile.npu_vendor == "qualcomm"
            and profile.npu_available
            and _serve_runtime(candidate, profile_id, "llm", settings, installed_unavailable).installed
        ):
            return str(close_reason or "Degraded-accelerator-unavailable")
    elif accelerator == "gpu.opencl.adreno":
        opencl_ready = (
            profile.gpu_vendor == "qualcomm"
            and profile.gpu_available
            and "opencl:adreno" in preflight.tokens
        )
        if not opencl_ready:
            return str(close_reason or "Degraded-accelerator-unavailable")
    else:
        return str(close_reason or "Degraded-accelerator-unavailable")

    binary_path = _profile_path(candidate, "binary_path", "llm", profile_id)
    if (
        _installed_command(candidate) != "geniex"
        and (not binary_path.is_file() or binary_path.stat().st_size <= 0)
        and not _serve_runtime(candidate, profile_id, "llm", settings).installed
    ):
        return "Degraded-no-sidecar-binary"
    if not local_model_path.is_file() or local_model_path.stat().st_size <= 0:
        return "Degraded-no-local-model-artifact"
    return None
