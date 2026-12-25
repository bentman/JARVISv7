from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from backend.app.actions import catalog
from backend.app.api.app import ApiState, loaded_model_id
from backend.app.api.dependencies import get_api_state, get_optional_capability_service
from backend.app.api.schemas.llm_config import (
    DrafterChoiceResponse,
    DrafterChoicesResponse,
    HubModelResponse,
    HubRepositoryResponse,
    HubSearchResponse,
    HubTokenResponse,
    HubTokenWrite,
    HubVersionResponse,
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
    MemoryEstimateResponse,
    ModelDownloadRequest,
    ModelDownloadResponse,
    ModelDownloadStatusResponse,
    SecretRotationResponse,
)
from backend.app.core.paths import REPO_ROOT
from backend.app.hardware.llama_runtime import context_sizes
from backend.app.models.drafters import NO_DRAFTER
from backend.app.models.library import (
    LocalModel,
    ModelSettingsError,
    list_local_models,
    resolve_settings,
)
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
from backend.app.services.model_downloads import DownloadStatus
from backend.app.services.model_downloads import delete_local_model as delete_model_files
from backend.app.services.model_hub import ModelHub, ModelHubError, SearchOrder
from backend.app.services.model_library import DrafterChoice, ModelLibrary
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
    path = model.files[0] if model.installed and model.files else None
    return LocalModelResponse(
        model_id=model.model_id,
        title=model.title,
        repository=model.repository,
        quantization=model.quantization,
        size_bytes=model.size_bytes,
        store=model.store,
        path=str(path) if path else None,
        shown_path=_shown_path(path) if path else None,
        shipped=model.shipped,
        installed=model.installed,
        fit=library.fit(model, state.profile),
        architecture=details.architecture if details else None,
        size_label=details.size_label if details else None,
        license=details.license if details else None,
        context_length=details.context_length if details else None,
        context_sizes=context_sizes(details.context_length) if details and details.context_length else [],
        expert_count=details.expert_count if details else None,
        base_models=list(details.base_models) if details else [],
        settings=settings.values,
        setting_sources=settings.sources,
        overrides=settings.overrides,
    )


def _shown_path(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path)


def _managed_runtime(state: ApiState) -> LlamaCppLLM | None:
    runtime = getattr(state.llm, "runtimes", {}).get(BUILTIN_MANAGED_PROFILE_ID)
    return runtime if isinstance(runtime, LlamaCppLLM) else None


@router.get("/config/llm/models", response_model=LocalModelsResponse)
def get_local_models(state: ApiState = Depends(get_api_state)) -> LocalModelsResponse:
    library = ModelLibrary(_store())
    loaded = loaded_model_id(state)
    runtime = _managed_runtime(state) if loaded else None
    status = state.local_llm_sidecar.status() if state.local_llm_sidecar else None
    return LocalModelsResponse(
        models=[_local_model_response(model, library, state) for model in library.models()],
        selected_model_id=library.selected_id(state.profile),
        loaded_model_id=loaded,
        loaded_context=runtime.context_size if runtime else None,
        loaded_accelerator=runtime.accelerator if runtime else None,
        loaded_with_drafter=bool(loaded and status and status.drafter_id),
        fixed_by_environment=library.fixed_by_environment,
        note=library.choice().note,
        os_name=state.profile.os_name,
    )


def _drafter_response(choice: DrafterChoice, gpu_total_bytes: int) -> DrafterChoiceResponse:
    drafter, memory = choice.drafter, choice.memory
    return DrafterChoiceResponse(
        drafter_id=drafter.drafter_id if drafter else NO_DRAFTER,
        repository=drafter.repository if drafter else "",
        method=drafter.method if drafter else "",
        source=drafter.source if drafter else "",
        target=drafter.target if drafter else "",
        size_bytes=drafter.size_bytes if drafter else 0,
        installed=drafter.installed if drafter else True,
        store=drafter.store if drafter else "",
        recommended=choice.recommended,
        active=choice.active,
        memory=MemoryEstimateResponse(**asdict(memory), gpu_total_bytes=gpu_total_bytes) if memory else None,
    )


@router.get("/config/llm/models/drafters", response_model=DrafterChoicesResponse)
def get_model_drafters(model_id: str, state: ApiState = Depends(get_api_state)) -> DrafterChoicesResponse:
    library = ModelLibrary(_store())
    try:
        model = library.model(model_id)
    except ModelSettingsError as exc:
        raise _model_error(exc) from exc
    if not library.uses_drafters(state.profile):
        return DrafterChoicesResponse(choices=[], restart_required=False, note=None)
    note = None
    try:
        published = ModelHub(_store()).drafters(model)
    except (ModelHubError, SecretStoreLockedError) as exc:
        published, note = [], f"Only the drafters JARVIS already knows are listed. {exc}"
    choices = library.drafter_choices(model, state.profile, published)
    status = state.local_llm_sidecar.status() if state.local_llm_sidecar else None
    active = next((choice for choice in choices if choice.active), None)
    active_id = active.drafter.drafter_id if active and active.drafter else None
    total = int((state.profile.gpu_vram_gb or 0) * 1024**3)
    return DrafterChoicesResponse(
        choices=[_drafter_response(choice, total) for choice in choices],
        restart_required=bool(
            status and status.running and status.model_id == model_id and status.requested_drafter_id != active_id
        ),
        note=note,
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
    return LocalModelChange(restart_required=chosen != loaded_model_id(state))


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
    loaded = request.model_id == loaded_model_id(state)
    if loaded and (runtime := _managed_runtime(state)) is not None:
        runtime.use_generation(library.generation(request.model_id))
    return LocalModelChange(restart_required=loaded and launch_changed)


def _model_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail={"error": "model_library", "message": str(exc)})


@router.get("/config/llm/hub/search", response_model=HubSearchResponse)
def search_model_hub(query: str = "", order: SearchOrder = "trending_score") -> HubSearchResponse:
    try:
        found = ModelHub(_store()).search(query, order)
    except (ModelHubError, SecretStoreLockedError) as exc:
        raise _model_error(exc) from exc
    return HubSearchResponse(models=[HubModelResponse(**asdict(model)) for model in found])


@router.get("/config/llm/hub/repository", response_model=HubRepositoryResponse)
def get_hub_repository(repository: str, state: ApiState = Depends(get_api_state)) -> HubRepositoryResponse:
    try:
        found = ModelHub(_store()).repository(repository, state.profile, list_local_models())
    except (ModelHubError, SecretStoreLockedError) as exc:
        raise _model_error(exc) from exc
    return HubRepositoryResponse(
        model=HubModelResponse(**asdict(found.model)),
        license=found.license,
        base_models=list(found.base_models),
        size_label=(found.details.size_label or None) if found.details else None,
        expert_count=found.details.expert_count if found.details else None,
        versions=[
            HubVersionResponse(
                quantization=version.quantization,
                size_bytes=version.size_bytes,
                fit=version.fit,
                recommended=version.recommended,
                installed_model_id=version.installed_model_id,
            )
            for version in found.versions
        ],
    )


@router.get("/config/llm/hub/token", response_model=HubTokenResponse)
def get_hub_token() -> HubTokenResponse:
    return HubTokenResponse(source=ModelHub(_store()).token_source())


@router.put("/config/llm/hub/token", response_model=HubTokenResponse)
def save_hub_token(
    request: HubTokenWrite,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> HubTokenResponse:
    hub, token = ModelHub(_store()), request.token.get_secret_value()
    try:
        execute_operator_action(
            actions, catalog.MODEL_HUB_TOKEN_WRITE, {"token": token}, lambda: hub.save_token(token)
        )
    except (ModelHubError, SecretStoreLockedError) as exc:
        raise _model_error(exc) from exc
    return HubTokenResponse(source=hub.token_source())


@router.delete("/config/llm/hub/token", response_model=HubTokenResponse)
def delete_hub_token(
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> HubTokenResponse:
    hub = ModelHub(_store())
    execute_operator_action(actions, catalog.MODEL_HUB_TOKEN_DELETE, {}, hub.remove_token)
    return HubTokenResponse(source=hub.token_source())


def _download_response(status: DownloadStatus | None) -> ModelDownloadStatusResponse:
    return ModelDownloadStatusResponse(download=ModelDownloadResponse(**asdict(status)) if status else None)


@router.get("/config/llm/download", response_model=ModelDownloadStatusResponse)
def get_model_download(state: ApiState = Depends(get_api_state)) -> ModelDownloadStatusResponse:
    return _download_response(state.model_downloads.status())


def _start_download(request: ModelDownloadRequest, state: ApiState) -> DownloadStatus:
    hub = ModelHub(_store())
    if request.drafter_id:
        return state.model_downloads.start_drafter(hub, request.drafter_id)
    return state.model_downloads.start(hub, str(request.repository), str(request.quantization), state.profile)


@router.post("/config/llm/download", response_model=ModelDownloadStatusResponse)
def start_model_download(
    request: ModelDownloadRequest,
    state: ApiState = Depends(get_api_state),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> ModelDownloadStatusResponse:
    try:
        started = execute_operator_action(
            actions,
            catalog.LOCAL_MODEL_DOWNLOAD,
            request.model_dump(exclude_none=True),
            lambda: _start_download(request, state),
        )
    except (ModelHubError, SecretStoreLockedError) as exc:
        raise _model_error(exc) from exc
    return _download_response(started)


@router.post("/config/llm/download/cancel", response_model=ModelDownloadStatusResponse)
def cancel_model_download(state: ApiState = Depends(get_api_state)) -> ModelDownloadStatusResponse:
    state.model_downloads.cancel()
    return _download_response(state.model_downloads.status())


@router.delete("/config/llm/models", response_model=LocalModelsResponse)
def delete_local_model(
    model_id: str,
    state: ApiState = Depends(get_api_state),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> LocalModelsResponse:
    library = ModelLibrary(_store())
    try:
        execute_operator_action(
            actions,
            catalog.LOCAL_MODEL_DELETE,
            {"model_id": model_id},
            lambda: delete_model_files(library, model_id, state.profile, loaded_model_id(state)),
        )
    except (ModelSettingsError, ModelHubError) as exc:
        raise _model_error(exc) from exc
    return get_local_models(state)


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
