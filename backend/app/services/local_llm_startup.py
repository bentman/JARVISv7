from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.catalog import ModelCatalogError
from backend.app.models.llm_profiles import (
    LLMServeProfileResolution,
    openai_api_base,
    resolve_llm_serve_profile,
    server_origin,
)
from backend.app.models.llm_selection import select_llm_model
from backend.app.runtimes.llm.local_runtime import GenieXLLM, LlamaCppLLM, reply_timeout
from backend.app.services.geniex_server import load_model
from backend.app.services.local_llm_sidecar import LocalLLMSidecarService, LocalLLMSidecarStatus
from backend.app.services.model_library import ModelChoice, ModelLibrary

_ORIGINAL_GET = httpx.get


ReadinessProbe = Callable[[str, float], tuple[bool, str]]


@dataclass(slots=True)
class ManagedLocalLLMStartup:
    runtime: LlamaCppLLM | None
    sidecar: LocalLLMSidecarService | None = None
    resolution: LLMServeProfileResolution | None = None
    degraded_reason: str | None = None


def prepare_managed_local_llm(
    profile: HardwareProfile,
    preflight: PreflightResult,
    *,
    flags: CapabilityFlags | None = None,
    settings: Settings | None = None,
    route: str = "voice_chat",
    readiness_probe: ReadinessProbe | None = None,
    geniex_unavailable: str | None = None,
    drafter_unavailable: str | None = None,
    library: ModelLibrary | None = None,
) -> ManagedLocalLLMStartup:
    resolved_settings = settings or load_settings()
    if not resolved_settings.use_local_model:
        return ManagedLocalLLMStartup(
            runtime=None,
            degraded_reason="local model disabled",
        )

    try:
        choice = library.choice() if library else ModelChoice(None)
        model_id = choice.model.model_id if choice.model else select_llm_model(profile, settings=resolved_settings)
        resolution = resolve_llm_serve_profile(
            route,
            profile,
            preflight,
            settings=resolved_settings,
            flags=flags,
            model_name=model_id,
            entry=choice.model.entry if choice.model else None,
            geniex_unavailable=geniex_unavailable,
        )
        cpu_model_id = select_llm_model(
            HardwareProfile(os_name=profile.os_name, arch=profile.arch), settings=resolved_settings
        )
        if choice.model is None and resolution.accelerator == "cpu" and cpu_model_id != model_id:
            cpu_resolution = resolve_llm_serve_profile(
                route,
                profile,
                preflight,
                settings=resolved_settings,
                flags=flags,
                model_name=cpu_model_id,
                geniex_unavailable=geniex_unavailable,
            )
            # The larger model still answers on the CPU when the smaller one was never downloaded.
            if resolution.degraded_reason or not cpu_resolution.degraded_reason:
                resolution = cpu_resolution
        if library:
            resolution = library.configure(resolution)
        if drafter_unavailable and resolution.drafter:
            resolution = replace(
                resolution,
                drafter=None,
                selected_reason=f"{resolution.selected_reason}; without its drafter: {drafter_unavailable}",
            )
        if choice.note:
            resolution = replace(resolution, selected_reason=f"{resolution.selected_reason}; {choice.note}")
    except ModelCatalogError as exc:
        return ManagedLocalLLMStartup(
            runtime=None,
            degraded_reason=str(exc),
        )
    if resolution.degraded_reason:
        return ManagedLocalLLMStartup(
            runtime=None,
            resolution=resolution,
            degraded_reason=resolution.degraded_reason,
        )

    sidecar = LocalLLMSidecarService()
    context_size = int(resolution.launch.get("ctx_size", 2048))
    geniex = resolution.server == "geniex"

    def fall_back(*, geniex_reason: str | None = None, drafter_reason: str | None = None) -> ManagedLocalLLMStartup:
        sidecar.stop()
        return prepare_managed_local_llm(
            profile,
            preflight,
            flags=flags,
            settings=resolved_settings,
            route=route,
            readiness_probe=readiness_probe,
            geniex_unavailable=geniex_reason or geniex_unavailable,
            drafter_unavailable=drafter_reason or drafter_unavailable,
            library=library,
        )

    status = sidecar.start(resolution)
    if not status.running:
        # A held endpoint blocks llama.cpp too, so only GenieX's own failures fall back.
        if geniex and (status.last_error or "").startswith("Degraded-sidecar-start-failed"):
            return fall_back(geniex_reason=str(status.last_error))
        return ManagedLocalLLMStartup(
            runtime=None,
            sidecar=sidecar,
            resolution=resolution,
            degraded_reason=status.degraded_reason or status.last_error or "managed llama.cpp sidecar did not start",
        )

    ready, reason = _probe_startup_readiness(
        resolution.base_url,
        90.0,
        sidecar=sidecar,
        readiness_probe=readiness_probe,
    )
    if ready:
        served_context, reason = _load_model(resolution, sidecar)
        ready = served_context is not None
        context_size = served_context or context_size
    if not ready:
        if geniex:
            return fall_back(geniex_reason=reason)
        if status.drafter_id:
            return fall_back(drafter_reason=reason)
        sidecar.stop()
        return ManagedLocalLLMStartup(
            runtime=None,
            resolution=resolution,
            degraded_reason=f"Degraded-sidecar-unreachable: {reason}",
        )
    if geniex:
        # Readiness shows this reason, so it states the context the server allocated.
        resolution = replace(
            resolution, selected_reason=f"{resolution.selected_reason}, {context_size}-token context"
        )

    if resolution.drafter:
        used = f"with drafter {status.drafter_id}" if status.drafter_id else "its drafter does not fit on the GPU"
        resolution = replace(resolution, selected_reason=f"{resolution.selected_reason}, {used}")

    def recover_sidecar() -> LocalLLMSidecarStatus:
        status = sidecar.restart(resolution)
        if not status.running:
            return status
        ready, reason = _probe_startup_readiness(
            resolution.base_url,
            90.0,
            sidecar=sidecar,
            readiness_probe=readiness_probe,
        )
        if ready:
            served_context, reason = _load_model(resolution, sidecar)
            ready = served_context is not None
            runtime.context_size = served_context or runtime.context_size
        if not ready:
            sidecar.stop()
            return replace(sidecar.status(), last_error=f"Degraded-sidecar-unreachable: {reason}")
        return sidecar.status()

    client = GenieXLLM if geniex else LlamaCppLLM
    runtime = client(
        base_url=resolution.base_url,
        model=resolution.served_model or resolution.model_id,
        generation_defaults=resolution.generation_defaults,
        timeout=reply_timeout(resolution.generation_defaults),
        sidecar_status=sidecar.status,
        sidecar_recover=recover_sidecar,
        route=resolution.route,
        serve_profile_id=resolution.serve_profile_id,
        accelerator=resolution.accelerator,
        selected_reason=resolution.selected_reason,
        context_size=context_size,
    )
    return ManagedLocalLLMStartup(
        runtime=runtime,
        sidecar=sidecar,
        resolution=resolution,
    )


def _load_model(
    resolution: LLMServeProfileResolution, sidecar: LocalLLMSidecarService
) -> tuple[int | None, str]:
    if resolution.server == "geniex":
        return load_model(
            resolution.base_url,
            str(resolution.served_model),
            str(resolution.launch.get("device")),
            sidecar.served_context,
        )
    return load_llama_model(resolution.base_url, resolution.model_id)


def _probe_startup_readiness(
    base_url: str,
    timeout_seconds: float,
    *,
    sidecar: LocalLLMSidecarService,
    readiness_probe: ReadinessProbe | None,
) -> tuple[bool, str]:
    if readiness_probe is not None:
        return readiness_probe(base_url, timeout_seconds)
    phase_durations_ms: dict[str, float] = {}
    result = wait_for_llama_cpp_ready(
        base_url,
        timeout_seconds,
        phase_durations_ms=phase_durations_ms,
    )
    sidecar.update_startup_phase_durations(phase_durations_ms)
    return result


def wait_for_llama_cpp_ready(
    base_url: str,
    timeout_seconds: float = 90.0,
    *,
    phase_durations_ms: dict[str, float] | None = None,
) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_seconds
    last_reason = "not probed"
    url = base_url.rstrip("/")
    durations = phase_durations_ms if phase_durations_ms is not None else {}
    durations.setdefault("health_readiness", 0.0)
    durations.setdefault("models_readiness", 0.0)
    health_phase_started_at = time.monotonic()
    models_phase_started_at: float | None = None
    health_ready = False
    with httpx.Client() as client:
        while time.monotonic() < deadline:
            get_func = httpx.get if httpx.get is not _ORIGINAL_GET else client.get
            if not health_ready:
                try:
                    health = get_func(f"{server_origin(url)}/health", timeout=2.0)
                    health.raise_for_status()
                except Exception as exc:
                    last_reason = str(exc)
                    time.sleep(0.25)
                    continue
                health_ready = True
                durations["health_readiness"] = _elapsed_ms(health_phase_started_at)
                models_phase_started_at = time.monotonic()
            try:
                models = get_func(f"{openai_api_base(url)}/models", timeout=2.0)
                models.raise_for_status()
                payload = models.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    if models_phase_started_at is not None:
                        durations["models_readiness"] = _elapsed_ms(models_phase_started_at)
                    return True, "health and /v1/models reachable"
                last_reason = "/v1/models returned invalid payload"
            except Exception as exc:
                last_reason = str(exc)
            time.sleep(0.25)
    if health_ready and models_phase_started_at is not None:
        durations["models_readiness"] = _elapsed_ms(models_phase_started_at)
    else:
        durations["health_readiness"] = _elapsed_ms(health_phase_started_at)
    return False, last_reason


def load_llama_model(
    base_url: str, model_id: str, timeout_seconds: float = 90.0
) -> tuple[int | None, str]:
    """Load the model and return the context the server really allocated.

    The router reports healthy before any model is loaded, so its health is not proof.
    """
    deadline = time.monotonic() + timeout_seconds
    origin = server_origin(base_url)
    reason = "model did not load"
    with httpx.Client(timeout=10.0) as client:
        try:
            client.post(f"{origin}/models/load", json={"model": model_id})
            while time.monotonic() < deadline:
                models = client.get(f"{openai_api_base(base_url)}/models")
                models.raise_for_status()
                statuses = {item.get("id"): item.get("status") for item in models.json()["data"]}
                status = statuses.get(model_id) or {}
                if status.get("failed"):
                    return None, f"{model_id} failed to load (exit code {status.get('exit_code')})"
                if status.get("value", "loaded") == "loaded":
                    props = client.get(f"{origin}/props", params={"model": model_id})
                    props.raise_for_status()
                    return int(props.json()["default_generation_settings"]["n_ctx"]), "model loaded"
                reason = f"{model_id} is still {status['value']}"
                time.sleep(0.25)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            return None, f"model load check failed: {exc}"
    return None, reason


def _elapsed_ms(started_at: float) -> float:
    return max(0.0, (time.monotonic() - started_at) * 1000.0)
