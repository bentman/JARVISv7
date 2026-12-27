from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import TypeVar

from backend.app.actions import catalog
from backend.app.api.dependencies import (
    get_extension_service,
    get_optional_capability_service,
)
from backend.app.api.schemas.actions import ActionProposalResponse
from backend.app.api.schemas.extensions import (
    ExtensionAcceptedResponse,
    ExtensionBodyResponse,
    ExtensionCatalogResponse,
    ExtensionCredentialRequest,
    ExtensionDefinitionResponse,
    ExtensionDisconnectResponse,
    ExtensionErrorListResponse,
    ExtensionInputRequest,
    ExtensionInvocationRequest,
    ExtensionOAuthAuthorizedResponse,
    ExtensionOAuthAuthorizeResponse,
    ExtensionOAuthCompletionRequest,
    ExtensionOAuthStatusResponse,
    ExtensionResponse,
    ExtensionRunsResponse,
    ExtensionRuntimeDetailResponse,
    ExtensionStateRequest,
    ExtensionStoredResponse,
)
from backend.app.services.capability_service import CapabilityService, execute_operator_action
from backend.app.services.extension_service import ExtensionService, ExtensionServiceError
from fastapi import APIRouter, Depends, HTTPException, Path, Request

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/extensions")

T = TypeVar("T")


def get_runtime(request: Request):
    service = getattr(request.app.state.jarvis_state, "extension_runtime", None)
    if service is None:
        raise HTTPException(503, "extension runtime unavailable")
    return service


@router.get("/runs", response_model=ExtensionRunsResponse)
def list_extension_runs(service=Depends(get_runtime)) -> ExtensionRunsResponse:
    return ExtensionRunsResponse(runs=service.list_runs())


@router.post("/runs/{run_id}/input", response_model=ExtensionAcceptedResponse)
def answer_extension_input(
    run_id: str, payload: ExtensionInputRequest, service=Depends(get_runtime)
) -> ExtensionAcceptedResponse:
    try:
        service.answer(run_id, payload.request_id, payload.answer)
        return ExtensionAcceptedResponse(accepted=True)
    except ValueError as exc:
        raise HTTPException(409, "extension input is no longer valid") from exc


@router.get("/{extension_id}/runtime", response_model=ExtensionRuntimeDetailResponse)
def read_extension_runtime(
    extension_id: str, service=Depends(get_runtime)
) -> ExtensionRuntimeDetailResponse:
    return ExtensionRuntimeDetailResponse.model_validate(service.detail(extension_id))


@router.post("/{extension_id}/invoke", response_model=ActionProposalResponse)
def invoke_extension(
    extension_id: str, payload: ExtensionInvocationRequest, service=Depends(get_runtime)
) -> ActionProposalResponse:
    try:
        return ActionProposalResponse.model_validate(
            asdict(service.invoke(extension_id, payload.capability_id, payload.arguments))
        )
    except ValueError as exc:
        raise HTTPException(422, "invalid extension operation") from exc


@router.post("/{extension_id}/credentials", response_model=ExtensionStoredResponse)
def write_extension_credential(
    extension_id: str, payload: ExtensionCredentialRequest, service=Depends(get_runtime)
) -> ExtensionStoredResponse:
    try:
        service.credential(extension_id, payload.name, payload.secret)
        return ExtensionStoredResponse(stored=True)
    except ValueError as exc:
        raise HTTPException(422, "invalid extension credential") from exc


@router.get("/{extension_id}/oauth", response_model=ExtensionOAuthStatusResponse)
def read_extension_oauth(
    extension_id: str, service=Depends(get_runtime)
) -> ExtensionOAuthStatusResponse:
    try:
        return ExtensionOAuthStatusResponse.model_validate(service.oauth_status(extension_id))
    except ValueError as exc:
        raise HTTPException(404, "unknown MCP connection") from exc


@router.post("/{extension_id}/oauth/authorize", response_model=ExtensionOAuthAuthorizeResponse)
def start_extension_oauth(
    extension_id: str, service=Depends(get_runtime)
) -> ExtensionOAuthAuthorizeResponse:
    try:
        return ExtensionOAuthAuthorizeResponse.model_validate(service.oauth_authorize(extension_id))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{extension_id}/oauth/complete", response_model=ExtensionOAuthAuthorizedResponse)
def complete_extension_oauth(
    extension_id: str, payload: ExtensionOAuthCompletionRequest, service=Depends(get_runtime)
) -> ExtensionOAuthAuthorizedResponse:
    try:
        return ExtensionOAuthAuthorizedResponse.model_validate(
            service.oauth_complete(extension_id, payload.code, payload.state, payload.iss)
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{extension_id}/oauth/forget", response_model=ExtensionOAuthAuthorizedResponse)
def forget_extension_oauth(
    extension_id: str, service=Depends(get_runtime)
) -> ExtensionOAuthAuthorizedResponse:
    try:
        return ExtensionOAuthAuthorizedResponse.model_validate(service.oauth_forget(extension_id))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{extension_id}/disconnect", response_model=ExtensionDisconnectResponse)
def disconnect_extension(
    extension_id: str,
    service=Depends(get_runtime),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> ExtensionDisconnectResponse:
    try:
        return ExtensionDisconnectResponse.model_validate(
            execute_operator_action(
                actions,
                catalog.EXTENSION_MCP_DISCONNECT,
                {"extension_id": extension_id},
                lambda: service.disconnect(extension_id),
            )
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _execute(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except ExtensionServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from exc
    except Exception as exc:
        logger.exception("extension operation failed")
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_error", "message": "extension operation failed"},
        ) from exc


@router.get("", response_model=ExtensionCatalogResponse)
def list_extensions(
    service: ExtensionService = Depends(get_extension_service),
) -> ExtensionCatalogResponse:
    return ExtensionCatalogResponse.model_validate(asdict(_execute(service.catalog)))


@router.get("/errors", response_model=ExtensionErrorListResponse)
def list_extension_errors(
    service: ExtensionService = Depends(get_extension_service),
) -> ExtensionErrorListResponse:
    return ExtensionErrorListResponse.model_validate(asdict(_execute(service.errors)))


@router.get("/{extension_id}", response_model=ExtensionResponse)
def read_extension(
    extension_id: str = Path(min_length=1, max_length=128),
    service: ExtensionService = Depends(get_extension_service),
) -> ExtensionResponse:
    return ExtensionResponse.model_validate(asdict(_execute(lambda: service.read(extension_id))))


@router.get("/{extension_id}/body", response_model=ExtensionBodyResponse)
def read_extension_body(
    extension_id: str = Path(min_length=1, max_length=128),
    service: ExtensionService = Depends(get_extension_service),
) -> ExtensionBodyResponse:
    return ExtensionBodyResponse.model_validate(asdict(_execute(lambda: service.body(extension_id))))


@router.get("/{extension_id}/definition", response_model=ExtensionDefinitionResponse)
def read_extension_definition(
    extension_id: str = Path(min_length=1, max_length=128),
    service: ExtensionService = Depends(get_extension_service),
) -> ExtensionDefinitionResponse:
    return ExtensionDefinitionResponse.model_validate(
        asdict(_execute(lambda: service.definition(extension_id)))
    )


@router.post("/{extension_id}/state", response_model=ExtensionResponse)
def set_extension_state(
    request: ExtensionStateRequest,
    extension_id: str = Path(min_length=1, max_length=128),
    service: ExtensionService = Depends(get_extension_service),
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> ExtensionResponse:
    view = _execute(
        lambda: execute_operator_action(
            actions,
            catalog.EXTENSION_STATE_UPDATE,
            {"extension_id": extension_id, "state": request.state},
            lambda: service.set_state(
                extension_id=extension_id,
                state=request.state,
                expected_revision=request.expected_revision,
                reason=request.reason,
            ),
        )
    )
    return ExtensionResponse.model_validate(asdict(view))
