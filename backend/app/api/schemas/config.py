from __future__ import annotations

from pydantic import BaseModel


class OperatorConfigField(BaseModel):
    key: str
    value: str
    has_value: bool
    editable: bool
    secret: bool
    restart_required: bool
    description: str
    options: list[str] | None = None
    section: str | None = None
    advanced: bool = False


class OperatorConfigResponse(BaseModel):
    fields: list[OperatorConfigField]


class OperatorConfigWriteRequest(BaseModel):
    fields: dict[str, str]


class OperatorConfigRejectedField(BaseModel):
    key: str
    reason: str


class OperatorConfigWriteResponse(BaseModel):
    written: list[str]
    rejected: list[OperatorConfigRejectedField]

class ProfileResponse(BaseModel):
    profile_id: str
    display_name: str
    memory: str
    memory_limit: int


class ProfileMemoryWriteRequest(BaseModel):
    memory: str
    # The notes as they were read, so an edit cannot overwrite a note saved since.
    previous: str
