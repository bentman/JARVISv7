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

class MemoryNotesResponse(BaseModel):
    path: str
