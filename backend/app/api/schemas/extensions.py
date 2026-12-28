from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictExtensionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtensionResponse(StrictExtensionModel):
    extension_id: str
    family: str
    local_id: str
    version: str
    display_name: str
    source: str
    provenance: str
    trust: str
    state: str
    readiness: str
    availability: str
    unavailable_explanation: str
    dependencies: list[str]
    collisions: list[str]
    metadata_claims: dict[str, Any]
    revision: int | None = None
    body_available: bool = False
    definition_available: bool = False


class ExtensionCatalogResponse(StrictExtensionModel):
    extensions: list[ExtensionResponse]
    families: dict[str, int]


class ExtensionLoadErrorResponse(StrictExtensionModel):
    family: str
    source: str
    reason: str


class ExtensionErrorListResponse(StrictExtensionModel):
    errors: list[ExtensionLoadErrorResponse]


class ExtensionStateRequest(StrictExtensionModel):
    state: Literal["enabled", "disabled", "retired"]
    expected_revision: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=256)


class ExtensionBodyResponse(StrictExtensionModel):
    extension_id: str
    body: str
    fingerprint: str = ""


class ExtensionDefinitionResponse(StrictExtensionModel):
    extension_id: str
    family: str
    local_id: str
    name: str
    version: str
    enabled: bool
    dependencies: list[str]
    metadata: dict[str, Any]
    definition: dict[str, Any]
    fingerprint: str


class ExtensionInvocationRequest(StrictExtensionModel):
    capability_id: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ExtensionInputRequest(StrictExtensionModel):
    request_id: str = Field(min_length=1, max_length=64)
    answer: dict[str, Any]


class ExtensionCredentialRequest(StrictExtensionModel):
    name: str = Field(min_length=1, max_length=64)
    secret: str = Field(min_length=1, max_length=8000)


class ExtensionOAuthCompletionRequest(StrictExtensionModel):
    code: str = Field(min_length=1, max_length=4000)
    state: str = Field(min_length=1, max_length=512)
    iss: str | None = Field(default=None, min_length=1, max_length=512)


class ExtensionRunsResponse(StrictExtensionModel):
    runs: list[dict[str, Any]]


class ExtensionAcceptedResponse(StrictExtensionModel):
    accepted: bool


class ExtensionRuntimeDetailResponse(StrictExtensionModel):
    extension_id: str
    operations: list[dict[str, Any]]
    snapshot: dict[str, Any] | None = None
    error: str | None = None
    connected: bool


class ExtensionStoredResponse(StrictExtensionModel):
    stored: bool


class ExtensionOAuthStatusResponse(StrictExtensionModel):
    extension_id: str
    configured: bool
    authorized: bool
    expires_at: str | None = None


class ExtensionOAuthAuthorizeResponse(StrictExtensionModel):
    extension_id: str
    authorization_url: str
    state: str


class ExtensionOAuthAuthorizedResponse(StrictExtensionModel):
    extension_id: str
    authorized: bool


class ExtensionDisconnectResponse(StrictExtensionModel):
    extension_id: str
    connected: bool
