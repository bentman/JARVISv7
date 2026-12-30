"""Which installed server and device serve a model on this computer, and how they start."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    require_installed_geniex,
    require_installed_llama,
    uses_cuda,
)
from backend.app.models.catalog import ModelEntry
from backend.app.models.drafters import Drafter
from backend.app.models.geniex_store import served_name, stored_model

# What a server starts with on each device. Fitting the model to memory and the operator's
# settings adjust these.
_CUDA_LAUNCH: dict[str, Any] = {
    # The model's own limit, lowered to what the GPU can hold.
    "ctx_size": 0,
    "gpu_layers": "all",
    "split_mode": "layer",
    "main_gpu": 0,
    "flash_attn": "on",
    "batch_size": 2048,
    "ubatch_size": 512,
    "cache_type_k": "q8_0",
    "cache_type_v": "q8_0",
}
_OPENCL_LAUNCH: dict[str, Any] = {
    "device": "GPUOpenCL",
    "ctx_size": 8192,
    "gpu_layers": "all",
    "flash_attn": "on",
    "batch_size": 2048,
    "ubatch_size": 512,
    "cache_type_k": "q8_0",
    "cache_type_v": "q8_0",
}
_NPU_LAUNCH: dict[str, Any] = {"device": "npu", "ctx_size": 8192}
_CPU_LAUNCH: dict[str, Any] = {
    "device": "none",
    "gpu_layers": 0,
    "ctx_size": 4096,
    "threads": 6,
    "threads_batch": 12,
    "batch_size": 512,
    "ubatch_size": 128,
    "cache_type_k": "q8_0",
    "cache_type_v": "q8_0",
    "warmup": True,
}
_ACCELERATORS = {"cuda": "gpu.cuda", "opencl": "gpu.opencl", "npu": "npu.hexagon", "cpu": "cpu"}


def launch_options(device: str, profile: HardwareProfile) -> dict[str, Any]:
    """The launch options for "cuda", "opencl", "npu", or "cpu" on this computer."""
    if device == "cuda":
        return dict(_CUDA_LAUNCH)
    if device == "opencl":
        return dict(_OPENCL_LAUNCH)
    if device == "npu":
        return dict(_NPU_LAUNCH)
    launch = dict(_CPU_LAUNCH)
    if profile.arch == "arm64":
        launch.update(threads=4, threads_batch=8, cache_type_k="q4_0", cache_type_v="q4_0")
    elif profile.os_name == "linux":
        # Above the core count, this build reads prompts almost three times slower.
        launch["threads_batch"] = 6
    return launch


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
    # The installed command that serves: "llama" or "geniex".
    server: str = "llama"
    served_model: str | None = None
    # Launch options the operator set, which fitting the model to memory must not change.
    fixed_launch: frozenset[str] = frozenset()
    drafter: Drafter | None = None
    gpu_total_bytes: int = 0
    degraded_reasons: list[str] = field(default_factory=list)

    @property
    def server_model(self) -> str:
        """The name the server knows the model by."""
        # llama.cpp rewrites a `repo:tag` name: it drops the `UD-` of `UD-Q4_K_M`.
        return self.served_model or self.model_id.replace(":", "@")

    @property
    def degraded_reason(self) -> str | None:
        if not self.degraded_reasons:
            return None
        return "; ".join(self.degraded_reasons)


def resolve_llm_serve_profile(
    route: str,
    entry: ModelEntry,
    profile: HardwareProfile,
    *,
    settings: Settings | None = None,
    flags: CapabilityFlags | None = None,
    geniex_unavailable: str | None = None,
    preferred_runtime: str | None = None,
) -> LLMServeProfileResolution:
    """Pick the first of CUDA, the Qualcomm NPU, Adreno OpenCL, and the CPU that has its hardware and server."""
    resolved_settings = settings or load_settings()
    geniex_model = stored_model(entry)
    geniex_unavailable = geniex_unavailable or _geniex_model_unavailable(entry, geniex_model)

    skipped: list[str] = []
    for server, device in _candidates(profile, flags, preferred_runtime=preferred_runtime):
        try:
            binary_path, version = _find_server(server, device, geniex_unavailable)
            break
        except LlamaRuntimeError as exc:
            if str(exc) not in skipped:
                skipped.append(str(exc))
    else:
        # Nothing can serve, so the CPU is reported with every reason collected above.
        server, device, binary_path, version = "llama", "cpu", Path("llama"), "no installed server"

    # The GenieX copy is a plain GGUF, so llama.cpp can read it too.
    model_path = geniex_model if server == "geniex" and geniex_model is not None else entry.local_path
    degraded_reasons: list[str] = []
    if not _is_file(model_path):
        degraded_reasons.append("Degraded-no-local-model-artifact")
    if not _is_file(binary_path):
        degraded_reasons.append(f"Degraded-no-sidecar-binary: {'; '.join(skipped)}")
    accelerator = _ACCELERATORS[device]
    profile_id = f"{server}-{device}"
    reason = f"selected current-host {accelerator} serve profile {profile_id} with {version}"

    return LLMServeProfileResolution(
        model_id=entry.name,
        route=route,
        serve_profile_id=profile_id,
        local_model_path=model_path,
        binary_path=binary_path,
        base_url=f"http://127.0.0.1:{resolved_settings.llm_serve_port}",
        accelerator=accelerator,
        launch=launch_options(device, profile),
        generation_defaults=dict(entry.config.get("generation_defaults", {})),
        selected_reason="; ".join([reason, *skipped]),
        server=server,
        served_model=served_name(entry) if server == "geniex" else None,
        gpu_total_bytes=int((profile.gpu_vram_gb or 0) * 1024**3) if device == "cuda" else 0,
        degraded_reasons=degraded_reasons,
    )


def _candidates(
    profile: HardwareProfile,
    flags: CapabilityFlags | None,
    *,
    preferred_runtime: str | None = None,
) -> list[tuple[str, str]]:
    """The servers and devices to try here, best first, ending at the CPU."""
    explicit = {
        "geniex": [("geniex", "npu")],
        "geniex-npu": [("geniex", "npu")],
        "llama-cuda": [("llama", "cuda")],
        "llama-opencl": [("llama", "opencl")],
        "llama-cpu": [("llama", "cpu")],
    }.get((preferred_runtime or "").strip().lower())
    if explicit is not None:
        return explicit
    candidates: list[tuple[str, str]] = []
    if uses_cuda(profile) and profile.cuda_available and (flags is None or flags.supports_cuda_llm):
        candidates.append(("llama", "cuda"))
    if "geniex" in host_servers(profile):
        candidates.append(("geniex", "npu"))
    if (profile.os_name, profile.arch) == ("windows", "arm64"):
        candidates.append(("llama", "opencl"))
    return [*candidates, ("llama", "cpu")]


def _find_server(server: str, device: str, geniex_unavailable: str | None) -> tuple[Path, str]:
    """The proven server for a device and how to name it, or the reason it cannot be used."""
    if server == "geniex":
        geniex = require_installed_geniex(device=device)
        if geniex_unavailable:
            raise LlamaRuntimeError(geniex_unavailable)
        return geniex.path, f"installed GenieX {geniex.version} on {device}"
    llama_device = "CUDA" if device == "cuda" else ("GPUOpenCL" if device == "opencl" else None)
    llama = require_installed_llama(device=llama_device)
    return llama.path, f"installed llama.cpp b{llama.build}"


def _geniex_model_unavailable(entry: ModelEntry, stored: Path | None) -> str | None:
    if stored is None:
        return f"GenieX does not have {served_name(entry) or entry.name}; get it for the NPU in the Models panel"
    return None


def _is_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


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
