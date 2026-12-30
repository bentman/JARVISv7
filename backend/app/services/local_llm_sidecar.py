from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from backend.app.actions.process import _close_job, _open_job, _stop_process_tree
from backend.app.core.paths import REPO_ROOT
from backend.app.hardware.llama_runtime import (
    fitted_context,
    fitted_gpu_bytes,
    llama_server_prefix,
    moe_cache_budget_mib,
    split_context,
)
from backend.app.models.drafters import drafter_options
from backend.app.models.gguf import read_gguf_details
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services.geniex_server import server_argv

_ENDPOINT_LISTENER_TIMEOUT_SECONDS = 0.1
_PROCESS_GUARD = Path(__file__).with_name("owned_process_guard.py")
_GENIEX_CONTEXT = re.compile(rb"context params: n_ctx=(\d+)")


class SidecarProcess(Protocol):
    pid: int

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def kill(self) -> None: ...


ProcessFactory = Callable[[list[str]], SidecarProcess]
HealthProbe = Callable[[str], tuple[bool, str]]


@dataclass(frozen=True, slots=True)
class LocalLLMSidecarCommand:
    argv: list[str]
    preset: str | None = None


@dataclass(frozen=True, slots=True)
class LocalLLMSidecarStatus:
    state: str
    running: bool
    pid: int | None = None
    model_id: str | None = None
    serve_profile_id: str | None = None
    route: str | None = None
    accelerator: str | None = None
    base_url: str | None = None
    # The drafter in use, and the one asked for: they differ when it did not fit.
    drafter_id: str | None = None
    requested_drafter_id: str | None = None
    moe_split: bool = False
    moe_cache_mib: int = 0
    last_command: list[str] = field(default_factory=list)
    degraded_reason: str | None = None
    last_error: str | None = None
    health_ready: bool | None = None
    health_reason: str | None = None
    startup_phase_durations_ms: dict[str, float] = field(default_factory=dict)


_STARTUP_PHASES = (
    "endpoint_check",
    "sidecar_process_launch",
    "health_readiness",
    "models_readiness",
)


_LAUNCH_OPTIONS = {
    "ctx_size": "ctx-size",
    "threads": "threads",
    "threads_batch": "threads-batch",
    "batch_size": "batch-size",
    "ubatch_size": "ubatch-size",
    "gpu_layers": "gpu-layers",
    "cache_type_k": "cache-type-k",
    "cache_type_v": "cache-type-v",
    "split_mode": "split-mode",
    "main_gpu": "main-gpu",
    "flash_attn": "flash-attn",
    "device": "device",
    "warmup": "warmup",
    "cpu_moe": "cpu-moe",
    "n_cpu_moe": "n-cpu-moe",
    "moe_cache_mib": "moe-cache-mib",
    "moe_cache_cpu_share": "moe-cache-cpu-share",
    "moe_cache_fit": "moe-cache-fit",
}
# One turn runs sequentially without parallel slots; prompt KV cache stays active across turns.
_TURN_ISOLATION: dict[str, Any] = {"parallel": 1, "cont-batching": False}

# `llama fit-params` rejects server-only options, so it receives just those that change memory use.
_FIT_KEYS = {
    "batch_size",
    "ubatch_size",
    "cache_type_k",
    "cache_type_v",
    "split_mode",
    "main_gpu",
    "flash_attn",
    "device",
    "cpu_moe",
    "n_cpu_moe",
}

# A drafter is not worth a conversation shorter than this.
DRAFTER_MIN_CONTEXT = 8192


class LocalLLMSidecarService:
    def __init__(
        self,
        *,
        process_factory: ProcessFactory | None = None,
        health_probe: HealthProbe | None = None,
        stop_timeout_seconds: float = 5.0,
    ) -> None:
        self._process_factory = process_factory
        self._health_probe = health_probe
        self._stop_timeout_seconds = stop_timeout_seconds
        self._process: SidecarProcess | None = None
        self._last_resolution: LLMServeProfileResolution | None = None
        self._last_command: LocalLLMSidecarCommand | None = None
        self._last_error: str | None = None
        self._requested_drafter_id: str | None = None
        self._startup_phase_durations_ms = _empty_startup_phase_durations()

    def status(self) -> LocalLLMSidecarStatus:
        running = self._is_running()
        health_ready: bool | None = None
        health_reason: str | None = None
        if running and self._last_resolution is not None and self._health_probe is not None:
            try:
                health_ready, health_reason = self._health_probe(self._last_resolution.base_url)
            except Exception as exc:
                health_ready = False
                health_reason = str(exc)
        state = _status_state(running, self._last_error)
        return self._status(
            state=state,
            running=running,
            health_ready=health_ready,
            health_reason=health_reason,
        )

    def start(self, resolution: LLMServeProfileResolution) -> LocalLLMSidecarStatus:
        self._startup_phase_durations_ms = _empty_startup_phase_durations()
        degraded_reasons = _path_degraded_reasons(resolution.binary_path, resolution.local_model_path)
        if degraded_reasons:
            return self._degraded(resolution, "; ".join(degraded_reasons))

        # JARVIS serves only from a process it started, so a held port is reported, never used.
        base_url = resolution.base_url.rstrip("/")
        phase_started_at = time.monotonic()
        listening = _endpoint_listener_available(base_url)
        self._record_startup_phase("endpoint_check", phase_started_at)
        if listening:
            reason = f"Degraded-endpoint-in-use: another server is already listening at {base_url}"
            return self._degraded(resolution, reason)

        self._requested_drafter_id = resolution.drafter.drafter_id if resolution.drafter else None
        if resolution.server == "llama":
            resolution = _fit_installed_launch(resolution)
        command = build_server_command(resolution)
        phase_started_at = time.monotonic()
        try:
            if command.preset is not None:
                preset_path = _preset_path(resolution.base_url)
                preset_path.parent.mkdir(parents=True, exist_ok=True)
                preset_path.write_text(command.preset, encoding="utf-8")
            factory = self._process_factory or _server_factory(resolution)
            process = factory(list(command.argv))
        except Exception as exc:
            return self._degraded(resolution, f"Degraded-sidecar-start-failed: {exc}", command)
        finally:
            self._record_startup_phase("sidecar_process_launch", phase_started_at)

        self._process = process
        self._last_resolution = resolution
        self._last_command = command
        self._last_error = None
        return self.status()

    def stop(self) -> LocalLLMSidecarStatus:
        """Stop only this service's own process tree; the operator may run the same command."""
        process = self._process
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=self._stop_timeout_seconds)
                except (TimeoutError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait(timeout=self._stop_timeout_seconds)
            if isinstance(process, OwnedProcess):
                process.release()
        if self._last_resolution is not None and self._last_resolution.server == "llama":
            _preset_path(self._last_resolution.base_url).unlink(missing_ok=True)
        self._process = None
        return self._status(state="stopped", running=False)

    def restart(self, resolution: LLMServeProfileResolution) -> LocalLLMSidecarStatus:
        self.stop()
        return self.start(resolution)

    def served_context(self) -> int | None:
        """The context a GenieX server reported when it loaded the model."""
        return getattr(self._process, "context_size", None)

    def update_startup_phase_durations(self, durations_ms: dict[str, float]) -> None:
        for phase in ("health_readiness", "models_readiness"):
            if phase in durations_ms:
                self._startup_phase_durations_ms[phase] = max(0.0, float(durations_ms[phase]))

    def _record_startup_phase(self, phase: str, started_at: float) -> None:
        self._startup_phase_durations_ms[phase] = _elapsed_ms(started_at)

    def _is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _degraded(
        self,
        resolution: LLMServeProfileResolution,
        reason: str,
        command: LocalLLMSidecarCommand | None = None,
    ) -> LocalLLMSidecarStatus:
        self._last_resolution = resolution
        self._last_command = command
        self._last_error = reason
        return self._status(state="degraded", running=False)

    def _status(
        self,
        *,
        state: str,
        running: bool,
        health_ready: bool | None = None,
        health_reason: str | None = None,
    ) -> LocalLLMSidecarStatus:
        resolution = self._last_resolution
        command = self._last_command
        process = self._process if running else None
        return LocalLLMSidecarStatus(
            state=state,
            running=running,
            pid=getattr(process, "pid", None),
            model_id=resolution.model_id if resolution else None,
            serve_profile_id=resolution.serve_profile_id if resolution else None,
            route=resolution.route if resolution else None,
            accelerator=resolution.accelerator if resolution else None,
            base_url=resolution.base_url if resolution else None,
            drafter_id=resolution.drafter.drafter_id if resolution and resolution.drafter else None,
            requested_drafter_id=self._requested_drafter_id,
            moe_split=bool(
                resolution
                and (
                    resolution.launch.get("cpu_moe")
                    or resolution.launch.get("n_cpu_moe") is not None
                    or (resolution.launch.get("moe_cache_fit") and _is_moe_model(resolution.local_model_path))
                )
            ),
            moe_cache_mib=int(resolution.launch.get("moe_cache_mib") or 0) if resolution else 0,
            last_command=list(command.argv) if command else [],
            degraded_reason=self._last_error,
            last_error=self._last_error,
            health_ready=health_ready,
            health_reason=health_reason,
            startup_phase_durations_ms=dict(self._startup_phase_durations_ms),
        )


def _empty_startup_phase_durations() -> dict[str, float]:
    return {phase: 0.0 for phase in _STARTUP_PHASES}


def _elapsed_ms(started_at: float) -> float:
    return max(0.0, (time.monotonic() - started_at) * 1000.0)


def _endpoint_listener_available(base_url: str) -> bool:
    try:
        host, port = _host_port(base_url)
        with socket.create_connection((host, port), timeout=_ENDPOINT_LISTENER_TIMEOUT_SECONDS):
            return True
    except (OSError, ValueError):
        return False


def build_server_command(resolution: LLMServeProfileResolution) -> LocalLLMSidecarCommand:
    host, port = _host_port(resolution.base_url)
    if resolution.server == "geniex":
        return LocalLLMSidecarCommand(server_argv(resolution.binary_path, host, port, resolution.launch))
    options = {
        **{_LAUNCH_OPTIONS[key]: value for key, value in resolution.launch.items()},
        **(drafter_options(resolution.drafter) if resolution.drafter else {}),
        **_TURN_ISOLATION,
    }
    endpoint = ["--host", host, "--port", str(port)]
    # `llama serve` with a model argument hands the model to a shared per-user service that
    # outlives JARVIS. A preset file keeps the server a child process JARVIS owns.
    preset = ["--models-preset", str(_preset_path(resolution.base_url)), "--models-max", "1", "--offline"]
    return LocalLLMSidecarCommand([*llama_server_prefix(resolution.binary_path), *endpoint, *preset], _preset_text(resolution, options))


def _option_flags(options: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    for name, value in options.items():
        if isinstance(value, bool):
            flags.append(f"--{name}" if value else f"--no-{name}")
        else:
            flags.extend([f"--{name}", str(value)])
    return flags


def _preset_path(base_url: str) -> Path:
    return REPO_ROOT / "cache" / "temp" / f"llama-preset-{_host_port(base_url)[1]}.ini"


def _preset_text(resolution: LLMServeProfileResolution, options: dict[str, Any]) -> str:
    lines = ["version = 1", "", f"[{resolution.server_model}]", f"model = {resolution.local_model_path.as_posix()}"]
    for name, value in options.items():
        lines.append(f"{name} = {str(value).lower() if isinstance(value, bool) else value}")
    return "\n".join(lines) + "\n"


def _is_moe_model(model_path: Path) -> bool:
    details = read_gguf_details(model_path)
    return bool(details and details.expert_count)


def _fit_installed_launch(resolution: LLMServeProfileResolution) -> LLMServeProfileResolution:
    """Shrink the target context to what the GPU can hold now.

    A model that does not fit is split between GPU and system memory. For mixture-of-experts models,
    routed experts stay in system memory with a GPU expert cache so attention, context, and a
    compatible drafter can stay on the GPU. Options the operator set are kept.
    """
    launch = dict(resolution.launch)
    fixed = resolution.fixed_launch
    is_moe = _is_moe_model(resolution.local_model_path)
    explicit_moe = bool(launch.get("cpu_moe") or "n_cpu_moe" in fixed)
    allow_auto_moe = (
        is_moe
        and resolution.accelerator != "cpu"
        and "gpu_layers" not in fixed
        and "moe_mode" not in fixed
    )
    if resolution.drafter is not None:
        if explicit_moe:
            with_moe_drafter = _fitted_moe_with_drafter(
                resolution, resolution.drafter.memory_bytes, explicit=True
            )
            if with_moe_drafter is not None:
                return with_moe_drafter
        else:
            with_drafter = _fitted_with_drafter(resolution, resolution.drafter.memory_bytes)
            if with_drafter is not None:
                return with_drafter
            if allow_auto_moe:
                with_moe_drafter = _fitted_moe_with_drafter(
                    resolution, resolution.drafter.memory_bytes, explicit=False
                )
                if with_moe_drafter is not None:
                    return with_moe_drafter
        resolution = replace(resolution, drafter=None)
    if resolution.accelerator == "cpu" or "ctx_size" not in launch or "gpu_layers" in fixed:
        return resolution
    if resolution.accelerator == "gpu.opencl" and fitted_context(
        resolution.binary_path, resolution.local_model_path, fit_flags(launch), int(launch["ctx_size"])
    ) is None:
        return resolution
    if explicit_moe:
        return _fitted_explicit_moe(resolution)
    fitted = fitted_context(
        resolution.binary_path, resolution.local_model_path, fit_flags(launch), int(launch["ctx_size"])
    )
    if "ctx_size" in fixed:
        if fitted is None or fitted < int(launch["ctx_size"]):
            launch = _split_launch(launch)
        return replace(resolution, launch=launch)
    if fitted is None:
        context = split_context(resolution.local_model_path, int(launch["ctx_size"]))
        return replace(resolution, launch=_split_launch({**launch, "ctx_size": context}))
    launch["ctx_size"] = fitted
    return replace(resolution, launch=launch)


def _split_launch(launch: dict[str, Any]) -> dict[str, Any]:
    """Let llama.cpp choose what stays in system memory.

    It moves whole layers of a dense model. For a mixture-of-experts model it moves the experts,
    keeps the busiest ones in a GPU cache, and picks batch sizes to match.
    """
    if launch.get("cpu_moe") or launch.get("n_cpu_moe") is not None or launch.get("moe_cache_mib") is not None:
        return dict(launch)
    unset = {"gpu_layers", "batch_size", "ubatch_size"}
    return {**{key: value for key, value in launch.items() if key not in unset}, "moe_cache_fit": True}


def _with_moe_cache_budget(
    resolution: LLMServeProfileResolution,
    launch: dict[str, Any],
    context: int,
    *,
    extra_gpu_bytes: int = 0,
) -> dict[str, Any]:
    if "moe_cache_mib" in resolution.fixed_launch or "moe_cache_mib" in launch:
        return launch
    if resolution.gpu_total_bytes <= 0:
        return launch
    used = fitted_gpu_bytes(resolution.binary_path, resolution.local_model_path, fit_flags(launch), context)
    if used is None:
        return launch
    cache_mib = moe_cache_budget_mib(used[0], resolution.gpu_total_bytes, extra_gpu_bytes=extra_gpu_bytes)
    return {**launch, "moe_cache_mib": cache_mib} if cache_mib > 0 else launch


def _fitted_explicit_moe(resolution: LLMServeProfileResolution) -> LLMServeProfileResolution:
    launch = dict(resolution.launch)
    context = int(launch["ctx_size"])
    if "ctx_size" not in resolution.fixed_launch:
        fitted = fitted_context(resolution.binary_path, resolution.local_model_path, fit_flags(launch), context)
        if fitted is not None:
            launch["ctx_size"] = fitted
        else:
            launch["ctx_size"] = split_context(resolution.local_model_path, context)
    launch = _with_moe_cache_budget(resolution, launch, int(launch["ctx_size"]))
    return replace(resolution, launch=launch)


def _fitted_moe_with_drafter(
    resolution: LLMServeProfileResolution, drafter_bytes: int, *, explicit: bool
) -> LLMServeProfileResolution | None:
    """Keep MoE attention, context, expert cache, and drafter on GPU while experts sit in RAM.

    llama.cpp ignores `--moe-cache-fit` alongside a drafter, so this uses `--cpu-moe` (or the
    operator's `--n-cpu-moe`) with an explicit `--moe-cache-mib` sized from remaining VRAM.
    """
    launch = dict(resolution.launch)
    if not explicit:
        launch["cpu_moe"] = True
    launch.pop("moe_cache_fit", None)
    longest = int(launch["ctx_size"])
    target_ctx = longest if "ctx_size" in resolution.fixed_launch else split_context(resolution.local_model_path, longest)
    fitted = fitted_context(
        resolution.binary_path,
        resolution.local_model_path,
        fit_flags(launch),
        target_ctx,
        extra_gpu_bytes=drafter_bytes,
    )
    if fitted is None or fitted < min(target_ctx or fitted, DRAFTER_MIN_CONTEXT):
        return None
    if resolution.fixed_launch & {"ctx_size", "gpu_layers"} and fitted < longest:
        return None
    served_ctx = longest if "ctx_size" in resolution.fixed_launch else fitted
    launch["ctx_size"] = served_ctx
    launch = _with_moe_cache_budget(resolution, launch, served_ctx, extra_gpu_bytes=drafter_bytes)
    return replace(resolution, launch=launch)


def _fitted_with_drafter(
    resolution: LLMServeProfileResolution, drafter_bytes: int
) -> LLMServeProfileResolution | None:
    """The launch that holds the model and its drafter on the GPU, or None when they do not fit.

    llama.cpp cannot measure a drafter when it fits a model, so its memory is set aside here. A
    drafter that would push its model or itself into system memory makes replies slower.
    """
    context = int(resolution.launch["ctx_size"])
    fitted = fitted_context(
        resolution.binary_path,
        resolution.local_model_path,
        fit_flags(resolution.launch),
        context,
        extra_gpu_bytes=drafter_bytes,
    )
    if fitted is None or fitted < min(context or fitted, DRAFTER_MIN_CONTEXT):
        return None
    if resolution.fixed_launch & {"ctx_size", "gpu_layers"}:
        return resolution if fitted >= context else None
    return replace(resolution, launch={**resolution.launch, "ctx_size": fitted})


def fit_flags(launch: dict[str, Any]) -> list[str]:
    return _option_flags({_LAUNCH_OPTIONS[key]: value for key, value in launch.items() if key in _FIT_KEYS})


class OwnedProcess(subprocess.Popen[bytes]):
    """A process whose children stop with it, even when this backend is killed."""

    def __init__(self, argv: list[str], **popen: Any) -> None:
        if sys.platform == "linux":
            # Linux has no job objects, so a guard process stops the server's group instead.
            guard = [sys.executable, "-I", "-S", str(_PROCESS_GUARD), str(os.getpid())]
            super().__init__([*guard, *argv], start_new_session=True, **popen)
        else:
            super().__init__(argv, **popen)
        self._job = _open_job(self.pid, kill_on_close=True)

    def terminate(self) -> None:
        _stop_process_tree(self.pid)

    def release(self) -> None:
        job, self._job = self._job, None
        _close_job(job)


class _GenieXServerProcess(OwnedProcess):
    """Reads the allocated context from the server log.

    The log also carries prompts, so every line is consumed and none is kept or forwarded.
    """

    def __init__(self, argv: list[str]) -> None:
        self.context_size: int | None = None
        super().__init__(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._read_log, daemon=True).start()

    def _read_log(self) -> None:
        assert self.stdout is not None
        with self.stdout:
            for line in self.stdout:
                match = _GENIEX_CONTEXT.search(line)
                if match:
                    self.context_size = int(match.group(1))


def _server_factory(resolution: LLMServeProfileResolution) -> ProcessFactory:
    return _GenieXServerProcess if resolution.server == "geniex" else OwnedProcess


def _status_state(running: bool, last_error: str | None) -> str:
    if running:
        return "running"
    if last_error:
        return "degraded"
    return "stopped"


def _path_degraded_reasons(binary_path: Path, model_path: Path) -> list[str]:
    reasons: list[str] = []
    if not binary_path.is_file() or binary_path.stat().st_size <= 0:
        reasons.append("Degraded-no-sidecar-binary")
    if not model_path.is_file() or model_path.stat().st_size <= 0:
        reasons.append("Degraded-no-local-model-artifact")
    return reasons


def _host_port(base_url: str) -> tuple[str, int]:
    parsed = urlparse(base_url)
    if not parsed.hostname:
        raise ValueError(f"invalid llama.cpp base URL: {base_url}")
    return parsed.hostname, parsed.port or 8080
