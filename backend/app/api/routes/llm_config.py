from __future__ import annotations

from backend.app.actions import catalog
from backend.app.api.app import ApiState
from backend.app.api.dependencies import get_api_state, get_optional_capability_service
from backend.app.api.schemas.llm_config import (
    LLMDiscoveredModel,
    LLMProviderConfigResponse,
    LLMProviderProfileResponse,
    LLMProviderProfileWrite,
    LLMProviderSelectionResponse,
    LLMProviderSelectionWrite,
    LLMProviderTestRequest,
    LLMProviderTestResponse,
    LocalModelChange,
    LocalModelChoice,
    LocalModelResponse,
    LocalModelSettingsWrite,
    LocalModelsResponse,
    SecretRotationResponse,
)
from backend.app.models.library import LocalModel, ModelSettingsError, resolve_settings
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.services.capability_service import CapabilityService, execute_operator_action
from backend.app.services.llm_provider_profiles import (
    BUILTIN_MANAGED_PROFILE_ID,
    LLMProviderProfileStore,
    ProviderConfigError,
    ProviderProfile,
    ProviderSelection,
    SecretStoreLockedError,
)
from backend.app.services.llm_provider_service import (
    provider_model_discovery,
    resolve_provider_test_target,
)
from backend.app.services.model_library import ModelLibrary
from fastapi import APIRouter, Depends, HTTPException

router = APIRouter()
PROFILE_STORE_FACTORY = LLMProviderProfileStore


def _store() -> LLMProviderProfileStore:
    return PROFILE_STORE_FACTORY()


def _profile_response(profile: ProviderProfile) -> LLMProviderProfileResponse:
    return LLMProviderProfileResponse(
        profile_id=profile.profile_id,
        name=profile.name,
        kind=profile.kind,
        endpoint=profile.endpoint,
        model=profile.model,
        context_window=profile.context_window,
        timeout_seconds=profile.timeout_seconds,
        has_secret=profile.has_secret,
        builtin=profile.builtin,
        cloud_eligible=profile.cloud_eligible,
        readiness_state=profile.readiness_state,
        updated_at=profile.updated_at,
        secret_updated_at=profile.secret_updated_at,
    )


def _selection_response(selection: ProviderSelection) -> LLMProviderSelectionResponse:
    return LLMProviderSelectionResponse(
        primary_profile_id=selection.primary_profile_id,
        local_fallback_profile_id=selection.local_fallback_profile_id,
        cloud_escalation_enabled=selection.cloud_escalation_enabled,
        cloud_profile_id=selection.cloud_profile_id,
        persisted=selection.persisted,
    )


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail={"error": "invalid_provider_configuration", "message": str(exc)})


def _profile_action_arguments(request: LLMProviderProfileWrite, profile_id: str | None = None) -> dict[str, object]:
    arguments: dict[str, object] = {
        "name": request.name,
        "kind": request.kind,
        "endpoint": request.endpoint,
        "model": request.model,
        "context_window": request.context_window,
        "timeout_seconds": request.timeout_seconds,
        "api_key": request.api_key,
        "clear_api_key": request.clear_api_key,
    }
    if profile_id is not None:
        arguments["profile_id"] = profile_id
    return arguments


@router.get("/config/llm", response_model=LLMProviderConfigResponse)
def get_llm_config() -> LLMProviderConfigResponse:
    store = _store()
    return LLMProviderConfigResponse(
        profiles=[_profile_response(profile) for profile in store.list_profiles()],
        selection=_selection_response(store.get_selection()),
    )


def _local_model_response(
    model: LocalModel, library: ModelLibrary, state: ApiState
) -> LocalModelResponse:
    settings = resolve_settings(model, library.overrides(model.model_id))
    details = model.details
    return LocalModelResponse(
        model_id=model.model_id,
        title=model.title,
        repository=model.repository,
        quantization=model.quantization,
        size_bytes=model.size_bytes,
        store=model.store,
        shipped=model.shipped,
        installed=model.installed,
        fit=library.fit(model, state.profile),
        architecture=details.architecture if details else None,
        size_label=details.size_label if details else None,
        license=details.license if details else None,
        context_length=details.context_length if details else None,
        expert_count=details.expert_count if details else None,
        base_models=list(details.base_models) if details else [],
        settings=settings.values,
        setting_sources=settings.sources,
        overrides=settings.overrides,
    )


def _loaded_model_id(state: ApiState) -> str | None:
    status = state.local_llm_sidecar.status() if state.local_llm_sidecar else None
    return status.model_id if status and status.running else None


def _managed_runtime(state: ApiState) -> LlamaCppLLM | None:
    runtime = getattr(state.llm, "runtimes", {}).get(BUILTIN_MANAGED_PROFILE_ID)
    return runtime if isinstance(runtime, LlamaCppLLM) else None


@router.get("/config/llm/models", response_model=LocalModelsResponse)
def get_local_models(state: ApiState = Depends(get_api_state)) -> LocalModelsResponse:
    library = ModelLibrary(_store())
    loaded = _loaded_model_id(state)
    runtime = _managed_runtime(state) if loaded else None
    return LocalModelsResponse(
        models=[_local_model_response(model, library, state) for model in library.models()],
        selected_model_id=library.selected_id(state.profile),
        loaded_model_id=loaded,
        loaded_context=runtime.context_size if runtime else None,
        loaded_accelerator=runtime.accelerator if runtime else None,
        fixed_by_environment=library.fixed_by_environment,
        note=library.choice().note,
    )


@router.put("/config/llm/models/choice", response_model=LocalModelChange)
def choose_local_model(
    request: LocalModelChoice,
    state: ApiState = Depends(get_api_state),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LocalModelChange:
    try:
        chosen = execute_operator_action(
            actions,
            catalog.LOCAL_MODEL_CHOOSE,
            {"model_id": request.model_id},
            lambda: ModelLibrary(_store()).choose(request.model_id, state.profile),
        )
    except ModelSettingsError as exc:
        raise _bad_request(exc) from exc
    return LocalModelChange(restart_required=chosen != _loaded_model_id(state))


@router.put("/config/llm/models/settings", response_model=LocalModelChange)
def save_local_model_settings(
    request: LocalModelSettingsWrite,
    state: ApiState = Depends(get_api_state),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LocalModelChange:
    library = ModelLibrary(_store())
    try:
        _, launch_changed = execute_operator_action(
            actions,
            catalog.LOCAL_MODEL_SETTINGS,
            {"model_id": request.model_id, "settings": request.settings},
            lambda: library.save_settings(request.model_id, request.settings),
        )
    except ModelSettingsError as exc:
        raise _bad_request(exc) from exc
    loaded = request.model_id == _loaded_model_id(state)
    if loaded and (runtime := _managed_runtime(state)) is not None:
        runtime.use_generation(library.generation(request.model_id))
    return LocalModelChange(restart_required=loaded and launch_changed)


@router.post("/config/llm/profiles", response_model=LLMProviderProfileResponse)
def create_llm_profile(
    request: LLMProviderProfileWrite,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LLMProviderProfileResponse:
    try:
        profile = execute_operator_action(
            actions,
            catalog.PROVIDER_PROFILE_WRITE,
            _profile_action_arguments(request),
            lambda: _store().create_profile(
                name=request.name,
                kind=request.kind,
                endpoint=request.endpoint,
                model=request.model,
                context_window=request.context_window,
                timeout_seconds=request.timeout_seconds,
                api_key=request.api_key,
            ),
        )
        return _profile_response(profile)
    except (ProviderConfigError, SecretStoreLockedError) as exc:
        raise _bad_request(exc) from exc


@router.put("/config/llm/profiles/{profile_id}", response_model=LLMProviderProfileResponse)
def update_llm_profile(
    profile_id: str,
    request: LLMProviderProfileWrite,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LLMProviderProfileResponse:
    try:
        profile = execute_operator_action(
            actions,
            catalog.PROVIDER_PROFILE_WRITE,
            _profile_action_arguments(request, profile_id),
            lambda: _store().update_profile(
                profile_id,
                name=request.name,
                kind=request.kind,
                endpoint=request.endpoint,
                model=request.model,
                context_window=request.context_window,
                timeout_seconds=request.timeout_seconds,
                api_key=request.api_key,
                clear_api_key=request.clear_api_key,
            ),
        )
        return _profile_response(profile)
    except (ProviderConfigError, SecretStoreLockedError) as exc:
        raise _bad_request(exc) from exc


@router.delete("/config/llm/profiles/{profile_id}")
def delete_llm_profile(
    profile_id: str,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> dict[str, bool]:
    try:
        execute_operator_action(
            actions,
            catalog.PROVIDER_PROFILE_DELETE,
            {"profile_id": profile_id},
            lambda: _store().delete_profile(profile_id),
        )
        return {"deleted": True}
    except ProviderConfigError as exc:
        raise _bad_request(exc) from exc


@router.post("/config/llm/profiles/{profile_id}/test", response_model=LLMProviderTestResponse)
def test_llm_profile(
    profile_id: str,
    payload: LLMProviderTestRequest | None = None,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LLMProviderTestResponse:
    store = _store()

    draft = payload.model_dump(exclude_none=True) if payload else {}

    def run() -> LLMProviderTestResponse:
        profile, api_key = resolve_provider_test_target(store, profile_id, draft)
        if profile.kind == "managed_llama_cpp":
            return LLMProviderTestResponse(status="configured", reason="managed profile readiness is reported by /readiness")
        models = provider_model_discovery(store, profile, api_key=api_key)
        return LLMProviderTestResponse(
            status="ready",
            reason="provider models endpoint reachable",
            models=[LLMDiscoveredModel.model_validate(item) for item in models],
        )

    try:
        return execute_operator_action(
            actions,
            catalog.PROVIDER_CONNECTIVITY_TEST,
            {"profile_id": profile_id, **draft},
            run,
        )
    except Exception as exc:
        message = str(exc)
        reason = (
            "provider credential is not configured"
            if "credential" in message.casefold()
            else "provider model discovery is unavailable; manual model entry remains available"
        )
        return LLMProviderTestResponse(status="unverified", reason=reason)


@router.put("/config/llm/selection", response_model=LLMProviderSelectionResponse)
def update_llm_selection(
    request: LLMProviderSelectionWrite,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LLMProviderSelectionResponse:
    try:
        selection = execute_operator_action(
            actions,
            catalog.PROVIDER_SELECTION_UPDATE,
            {
                "primary_profile_id": request.primary_profile_id,
                "local_fallback_profile_id": request.local_fallback_profile_id,
                "cloud_escalation_enabled": request.cloud_escalation_enabled,
                "cloud_profile_id": request.cloud_profile_id,
            },
            lambda: _store().set_selection(
                primary_profile_id=request.primary_profile_id,
                local_fallback_profile_id=request.local_fallback_profile_id,
                cloud_escalation_enabled=request.cloud_escalation_enabled,
                cloud_profile_id=request.cloud_profile_id,
            ),
        )
        return _selection_response(selection)
    except ProviderConfigError as exc:
        raise _bad_request(exc) from exc


@router.post("/config/secrets/rotate", response_model=SecretRotationResponse)
def rotate_secret_store_key(
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> SecretRotationResponse:
    try:
        execute_operator_action(
            actions,
            catalog.PROVIDER_SECRET_ROTATE,
            {},
            lambda: _store().rotate_key(),
        )
        return SecretRotationResponse(rotated=True)
    except (ProviderConfigError, SecretStoreLockedError) as exc:
        raise _bad_request(exc) from exc
