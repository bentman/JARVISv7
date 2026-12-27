from __future__ import annotations

from dataclasses import asdict

from backend.app.actions import catalog
from backend.app.api.dependencies import get_optional_capability_service
from backend.app.api.schemas.config import (
    OperatorConfigResponse,
    OperatorConfigWriteRequest,
    OperatorConfigWriteResponse,
    ProfileMemoryWriteRequest,
    ProfileResponse,
)
from backend.app.memory.notes import NOTES_CHARS, MemoryNotes, NotesChangedError
from backend.app.services.capability_service import CapabilityService, execute_operator_action
from backend.app.services.operator_config_service import (
    ENV_FILE,
    OPERATOR_FIELD_SPECS,
    OperatorConfigError,
    OperatorConfigService,
    OperatorFieldSpec,
)
from backend.app.services.profile_service import load_profile
from fastapi import APIRouter, Depends, HTTPException

router = APIRouter()

__all__ = ["ENV_FILE", "OPERATOR_FIELD_SPECS", "OperatorFieldSpec", "router"]

def get_operator_config_service() -> OperatorConfigService:
    return OperatorConfigService()


def _execute(operation):
    try:
        return operation()
    except OperatorConfigError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.error}) from exc


@router.get("/config/operator", response_model=OperatorConfigResponse)
def get_operator_config(
    service: OperatorConfigService = Depends(get_operator_config_service),
) -> OperatorConfigResponse:
    view = _execute(lambda: service.read(env_file=ENV_FILE))
    return OperatorConfigResponse.model_validate(asdict(view))


@router.post("/config/operator", response_model=OperatorConfigWriteResponse)
def write_operator_config(
    request: OperatorConfigWriteRequest,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
    service: OperatorConfigService = Depends(get_operator_config_service),
) -> OperatorConfigWriteResponse:
    view = _execute(
        lambda: execute_operator_action(
            actions,
            catalog.OPERATOR_CONFIG_WRITE,
            {"fields": request.fields},
            lambda: service.write(request.fields, env_file=ENV_FILE),
        )
    )
    return OperatorConfigWriteResponse.model_validate(asdict(view))


@router.get("/profile", response_model=ProfileResponse)
def get_profile() -> ProfileResponse:
    profile = load_profile()
    return ProfileResponse(
        profile_id=profile.profile_id,
        display_name=profile.display_name,
        memory=MemoryNotes(profile.memory_path).text(),
        memory_limit=NOTES_CHARS,
    )


@router.put("/profile/memory", response_model=ProfileResponse)
def write_profile_memory(
    request: ProfileMemoryWriteRequest,
    actions: CapabilityService | None = Depends(get_optional_capability_service),
) -> ProfileResponse:
    notes = MemoryNotes(load_profile().memory_path)
    try:
        execute_operator_action(
            actions,
            catalog.MEMORY_NOTES_WRITE,
            {"characters": len(request.memory)},
            lambda: notes.replace(request.memory, previous=request.previous),
        )
    except ValueError as exc:
        status = 409 if isinstance(exc, NotesChangedError) else 422
        raise HTTPException(status_code=status, detail={"message": str(exc)}) from exc
    return get_profile()
