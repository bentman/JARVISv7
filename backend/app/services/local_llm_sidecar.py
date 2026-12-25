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
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from backend.app.actions.process import _close_job, _open_job, _stop_process_tree
from backend.app.core.paths import REPO_ROOT
from backend.app.hardware.llama_runtime import fitted_context, split_context
from backend.app.models.drafters import drafter_options
from backend.app.models.llm_profiles import (
    LLMServeProfileResolution,
    openai_api_base,
    server_origin,
)
from backend.app.services.geniex_server import server_argv

_ORIGINAL_GET = httpx.get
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
    last_command: list[str] = field(default_factory=list)
    degraded_reason: str | None = None
    last_error: str | None = None
    health_ready: bool | None = None
    health_reason: str | None = None
    restart_required: bool = False
    startup_phase_durations_ms: dict[str, float] = field(default_factory=dict)


_STARTUP_PHASES = (
    "endpoint_adoption_probe",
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
    "moe_cache_fit": "moe-cache-fit",
}
# One turn never sees another turn's cache or slot, whatever a profile asks for.
_TURN_ISOLATION: dict[str, Any] = {"cache-ram": 0, "parallel": 1, "cont-batching": False}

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
        self._restart_required = False
        self._requested_drafter_id: str | None = None
        self._adopted_endpoint_base_url: str | None = None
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
        if not running and self._adopted_endpoint_base_url is not None:
            health_ready, health_reason = self._probe_adopted_endpoint()
            running = bool(health_ready)
        state = _status_state(running, self._restart_required, self._last_error)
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

        if self._is_running():
            if self._same_running_target(resolution):
                return self.status()
            self._clear_adoption()
            self._restart_required = True
            self._last_error = "restart-required"
            return self._status(state="restart-required", running=True, restart_required=True)

        base_url = resolution.base_url.rstrip("/")
        phase_started_at = time.monotonic()
        listening = _endpoint_listener_available(base_url)
        endpoint_ready, endpoint_reason = False, ""
        if listening and resolution.server == "geniex":
            # GenieX lists every cached model, so no listing shows that a server is JARVIS's to use.
            endpoint_reason = f"another server is already listening at {base_url}"
        elif listening:
            endpoint_ready, endpoint_reason = _probe_endpoint_healthy(base_url, resolution.server_model)
        self._record_startup_phase("endpoint_adoption_probe", phase_started_at)
        if endpoint_ready:
            self._last_resolution = resolution
            self._last_command = None
            self._last_error = None
            self._restart_required = False
            self._adopted_endpoint_base_url = base_url
            return self._status(
                state="running",
                running=True,
                health_ready=True,
                health_reason=endpoint_reason,
            )
        if listening:
            return self._degraded(resolution, f"Degraded-endpoint-in-use: {endpoint_reason}")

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

        self._clear_adoption()
        self._process = process
        self._last_resolution = resolution
        self._last_command = command
        self._last_error = None
        self._restart_required = False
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
        self._process = None
        self._clear_adoption()
        self._restart_required = False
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

    def _clear_adoption(self) -> None:
        self._adopted_endpoint_base_url = None

    def _probe_adopted_endpoint(self) -> tuple[bool, str]:
        if self._adopted_endpoint_base_url is None:
            return False, "no adopted endpoint"
        if self._health_probe is not None:
            try:
                return self._health_probe(self._adopted_endpoint_base_url)
            except Exception as exc:
                return False, str(exc)
        target_model_id = self._last_resolution.server_model if self._last_resolution else None
        return _probe_endpoint_healthy(self._adopted_endpoint_base_url, target_model_id)

    def _same_running_target(self, resolution: LLMServeProfileResolution) -> bool:
        if self._last_resolution is None:
            return False
        return _resolution_signature(self._last_resolution) == _resolution_signature(resolution)

    def _degraded(
        self,
        resolution: LLMServeProfileResolution,
        reason: str,
        command: LocalLLMSidecarCommand | None = None,
    ) -> LocalLLMSidecarStatus:
        self._clear_adoption()
        self._last_resolution = resolution
        self._last_command = command
        self._last_error = reason
        self._restart_required = False
        return self._status(state="degraded", running=False)

    def _status(
        self,
        *,
        state: str,
        running: bool,
        health_ready: bool | None = None,
        health_reason: str | None = None,
        restart_required: bool | None = None,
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
            last_command=list(command.argv) if command else [],
            degraded_reason=self._last_error,
            last_error=self._last_error,
            health_ready=health_ready,
            health_reason=health_reason,
            restart_required=self._restart_required if restart_required is None else restart_required,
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


def _probe_endpoint_healthy(base_url: str, target_model_id: str | None = None) -> tuple[bool, str]:
    """Probe if the llama.cpp endpoint is already healthy and serving the target model if specified.

    Returns (True, reason) if endpoint responds to /health or /v1/models (and matches target_model_id if provided).
    Returns (False, reason) if endpoint is unreachable, unhealthy, or model mismatch.
    This is a non-blocking single-probe check (no retry loop).
    """
    url = base_url.rstrip("/")
    with httpx.Client() as client:
        if target_model_id is not None:
            try:
                # Must query /v1/models to verify the model ID matches
                get_func = httpx.get if httpx.get is not _ORIGINAL_GET else client.get
                models = get_func(f"{openai_api_base(url)}/models", timeout=1.0)
                models.raise_for_status()
                payload = models.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    model_ids: list[str] = []
                    for item in payload["data"]:
                        if isinstance(item, dict) and "id" in item:
                            mid = item["id"]
                            if isinstance(mid, str):
                                model_ids.append(mid)

                    matched = False
                    for mid in model_ids:
                        if mid == target_model_id:
                            matched = True
                            break
                        # Basename or name matching to handle paths or extensions
                        try:
                            mid_path = Path(mid)
                            if mid_path.name == target_model_id or mid_path.stem == target_model_id:
                                matched = True
                                break
                            target_path = Path(target_model_id)
                            if target_path.name == mid or target_path.stem == mid:
                                matched = True
                                break
                        except Exception:
                            pass
                        if target_model_id in mid or mid in target_model_id:
                            matched = True
                            break

                    if matched:
                        return True, f"endpoint healthy at {base_url} serving model {target_model_id}"
                    return False, f"endpoint model mismatch: expected {target_model_id}, found {model_ids}"
                return False, "endpoint returned invalid /v1/models payload"
            except Exception as exc:
                return False, f"endpoint unreachable or models check failed: {exc}"

        try:
            # Try /health first (quickest check)
            get_func = httpx.get if httpx.get is not _ORIGINAL_GET else client.get
            health = get_func(f"{server_origin(url)}/health", timeout=1.0)
            health.raise_for_status()
            return True, f"endpoint healthy at {base_url}"
        except Exception:
            pass

        try:
            # Try /v1/models as fallback
            get_func = httpx.get if httpx.get is not _ORIGINAL_GET else client.get
            models = get_func(f"{openai_api_base(url)}/models", timeout=1.0)
            models.raise_for_status()
            payload = models.json()
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                return True, f"endpoint healthy at {base_url}"
            return False, "endpoint returned invalid /v1/models payload"
        except Exception as exc:
            return False, f"endpoint unreachable: {exc}"


def build_server_command(resolution: LLMServeProfileResolution) -> LocalLLMSidecarCommand:
    host, port = _host_port(resolution.base_url)
    binary = str(resolution.binary_path)
    if resolution.server == "geniex":
        return LocalLLMSidecarCommand(server_argv(resolution.binary_path, host, port, resolution.launch))
    options = {
        **{_LAUNCH_OPTIONS[key]: value for key, value in resolution.launch.items()},
        **(drafter_options(resolution.drafter) if resolution.drafter else {}),
        **_TURN_ISOLATION,
    }
    endpoint = ["--host", host, "--port", str(port)]
    if resolution.server == "helper":
        model = ["--model", str(resolution.local_model_path), "--alias", resolution.server_model]
        return LocalLLMSidecarCommand([binary, *model, *endpoint, *_option_flags(options)])
    # `llama serve` with a model argument hands the model to a shared per-user service that
    # outlives JARVIS. A preset file keeps the server a child process JARVIS owns.
    preset = ["--models-preset", str(_preset_path(resolution.base_url)), "--models-max", "1", "--offline"]
    return LocalLLMSidecarCommand([binary, "serve", *endpoint, *preset], _preset_text(resolution, options))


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


def _fit_installed_launch(resolution: LLMServeProfileResolution) -> LLMServeProfileResolution:
    """Shrink the target context to what the GPU can hold now.

    A model that does not fit is split between GPU and system memory. Options the operator set are kept.
    """
    launch = dict(resolution.launch)
    fixed = resolution.fixed_launch
    if resolution.drafter is not None:
        with_drafter = _fitted_with_drafter(resolution, resolution.drafter.memory_bytes)
        if with_drafter is not None:
            return with_drafter
        resolution = replace(resolution, drafter=None)
    if resolution.accelerator == "cpu" or "ctx_size" not in launch or "gpu_layers" in fixed:
        return resolution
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
    unset = {"gpu_layers", "batch_size", "ubatch_size"}
    return {**{key: value for key, value in launch.items() if key not in unset}, "moe_cache_fit": True}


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
        self.release()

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
    if resolution.server == "geniex":
        return _GenieXServerProcess
    if resolution.server == "helper":
        # A helper build loads its backend libraries from its own folder.
        return partial(OwnedProcess, cwd=resolution.binary_path.parent)
    return OwnedProcess


def _resolution_signature(resolution: LLMServeProfileResolution) -> tuple[str, str, str]:
    return (resolution.model_id, resolution.serve_profile_id, str(resolution.local_model_path))


def _status_state(running: bool, restart_required: bool, last_error: str | None) -> str:
    if restart_required:
        return "restart-required"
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
