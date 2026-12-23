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
from backend.app.runtimes.llm.local_runtime import GenieXLLM, LlamaCppLLM
from backend.app.services.geniex_server import load_model, served_model_name
from backend.app.services.local_llm_sidecar import LocalLLMSidecarService, LocalLLMSidecarStatus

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
    installed_unavailable: str | None = None,
) -> ManagedLocalLLMStartup:
    resolved_settings = settings or load_settings()
    if not resolved_settings.use_local_model:
        return ManagedLocalLLMStartup(
            runtime=None,
            degraded_reason="local model disabled",
        )

    if (
        resolved_settings.llama_cpp_managed_explicit
        and not resolved_settings.llama_cpp_managed
        and resolved_settings.llama_cpp_base_url_explicit
        and resolved_settings.llama_cpp_base_url.strip()
    ):
        return ManagedLocalLLMStartup(
            runtime=LlamaCppLLM(
                base_url=resolved_settings.llama_cpp_base_url,
                model=resolved_settings.llama_cpp_model_name or "local-llama-cpp",
                timeout=resolved_settings.llama_cpp_timeout_seconds,
                managed=False,
                route=route,
                serve_profile_id="external",
                accelerator="external",
                selected_reason="operator-configured external llama.cpp endpoint",
                context_size=resolved_settings.llama_cpp_context_size,
            )
        )

    try:
        model_selection = select_llm_model(route, profile, settings=resolved_settings)
        resolution = resolve_llm_serve_profile(
            route,
            profile,
            preflight,
            settings=resolved_settings,
            flags=flags,
            model_name=model_selection.model_id,
            installed_unavailable=installed_unavailable,
        )
        if (
            resolution.accelerator == "cpu"
            and not getattr(model_selection, "override", False)
            and model_selection.role != "portable"
        ):
            model_selection = select_llm_model(
                route,
                HardwareProfile(os_name=profile.os_name, arch=profile.arch),
                settings=resolved_settings,
            )
            resolution = resolve_llm_serve_profile(
                route,
                profile,
                preflight,
                settings=resolved_settings,
                flags=flags,
                model_name=model_selection.model_id,
                installed_unavailable=installed_unavailable,
            )
    except ModelCatalogError as exc:
        return ManagedLocalLLMStartup(
            runtime=None,
            degraded_reason=str(exc),
        )
    resolution = replace(
        resolution,
        model_mode=model_selection.mode,
        model_policy=model_selection.policy,
        model_role=model_selection.role,
        model_selection_reason=model_selection.reason,
    )
    if resolution.degraded_reason:
        return ManagedLocalLLMStartup(
            runtime=None,
            resolution=resolution,
            degraded_reason=resolution.degraded_reason,
        )

    sidecar: LocalLLMSidecarService | None = None
    context_size = int(resolution.launch.get("ctx_size", 2048))
    geniex = resolution.installed_runtime and resolution.installed_command == "geniex"

    def fall_back_from_geniex(reason: str) -> ManagedLocalLLMStartup:
        if sidecar is not None:
            sidecar.stop()
        return prepare_managed_local_llm(
            profile,
            preflight,
            flags=flags,
            settings=resolved_settings,
            route=route,
            readiness_probe=readiness_probe,
            installed_unavailable=reason,
        )

    if resolved_settings.effective_llama_cpp_managed:
        sidecar = LocalLLMSidecarService()
        status = sidecar.start(resolution)
        if not status.running:
            # A held endpoint blocks the bundled runtime too, so only GenieX's own failures fall back.
            if geniex and (status.last_error or "").startswith(
                ("Degraded-geniex-", "Degraded-sidecar-start-failed")
            ):
                return fall_back_from_geniex(str(status.last_error))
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
        if ready and resolution.installed_runtime:
            served_context, reason = _load_installed(resolution, sidecar)
            ready = served_context is not None
            context_size = served_context or context_size
        if not ready:
            if geniex:
                return fall_back_from_geniex(reason)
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

    def recover_sidecar() -> LocalLLMSidecarStatus:
        if sidecar is None:
            raise RuntimeError("managed llama.cpp sidecar recovery requested without a sidecar service")
        status = sidecar.restart(resolution)
        if not status.running:
            return status
        ready, reason = _probe_startup_readiness(
            resolution.base_url,
            90.0,
            sidecar=sidecar,
            readiness_probe=readiness_probe,
        )
        if ready and resolution.installed_runtime:
            served_context, reason = _load_installed(resolution, sidecar)
            ready = served_context is not None
            runtime.context_size = served_context or runtime.context_size
        if not ready:
            sidecar.stop()
            return replace(sidecar.status(), last_error=f"Degraded-sidecar-unreachable: {reason}")
        return sidecar.status()

    client = GenieXLLM if geniex else LlamaCppLLM
    runtime = client(
        base_url=resolution.base_url,
        model=served_model_name(resolution.model_id) if geniex else resolution.model_id,
        generation_defaults=resolution.generation_defaults,
        sidecar_status=sidecar.status if sidecar is not None else None,
        sidecar_recover=recover_sidecar if sidecar is not None else None,
        managed=resolved_settings.effective_llama_cpp_managed,
        route=resolution.route,
        serve_profile_id=resolution.serve_profile_id,
        accelerator=resolution.accelerator,
        selected_reason=resolution.selected_reason,
        model_mode=resolution.model_mode,
        model_policy=resolution.model_policy,
        model_role=resolution.model_role,
        model_selection_reason=resolution.model_selection_reason,
        context_size=context_size,
    )
    return ManagedLocalLLMStartup(
        runtime=runtime,
        sidecar=sidecar,
        resolution=resolution,
    )


def _load_installed(
    resolution: LLMServeProfileResolution, sidecar: LocalLLMSidecarService
) -> tuple[int | None, str]:
    if resolution.installed_command == "geniex":
        return load_model(
            resolution.base_url,
            served_model_name(resolution.model_id),
            str(resolution.launch.get("device")),
            sidecar.served_context,
        )
    return load_installed_model(resolution.base_url, resolution.model_id)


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


def load_installed_model(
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
