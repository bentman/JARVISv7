from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


class LocalModelResponse(BaseModel):
    model_id: str
    title: str
    repository: str
    quantization: str
    size_bytes: int
    store: str
    shipped: bool
    installed: bool
    fit: str
    architecture: str | None
    size_label: str | None
    license: str | None
    context_length: int | None
    expert_count: int | None
    base_models: list[str]
    settings: dict[str, Any]
    setting_sources: dict[str, str]
    overrides: dict[str, Any]


class LocalModelsResponse(BaseModel):
    models: list[LocalModelResponse]
    selected_model_id: str
    loaded_model_id: str | None
    loaded_context: int | None
    loaded_accelerator: str | None
    fixed_by_environment: bool
    note: str | None


class LocalModelChoice(BaseModel):
    model_id: str


class LocalModelSettingsWrite(BaseModel):
    model_id: str
    settings: dict[str, Any]


class LocalModelChange(BaseModel):
    restart_required: bool


class LLMProviderProfileWrite(BaseModel):
    name: str
    kind: str
    endpoint: str | None = None
    model: str | None = None
    context_window: int = 8192
    timeout_seconds: float = 60.0
    api_key: str | None = None
    clear_api_key: bool = False

    @model_validator(mode="after")
    def validate_secret_action(self) -> LLMProviderProfileWrite:
        if self.api_key and self.clear_api_key:
            raise ValueError("credential replace and delete cannot be requested together")
        return self


class LLMProviderProfileResponse(BaseModel):
    profile_id: str
    name: str
    kind: str
    endpoint: str | None
    model: str | None
    context_window: int
    timeout_seconds: float
    has_secret: bool
    builtin: bool
    cloud_eligible: bool
    readiness_state: str
    updated_at: str | None
    secret_updated_at: str | None


class LLMProviderSelectionWrite(BaseModel):
    primary_profile_id: str
    local_fallback_profile_id: str | None = None
    cloud_escalation_enabled: bool = False
    cloud_profile_id: str | None = None


class LLMProviderSelectionResponse(LLMProviderSelectionWrite):
    persisted: bool


class LLMProviderConfigResponse(BaseModel):
    profiles: list[LLMProviderProfileResponse]
    selection: LLMProviderSelectionResponse
    restart_required: bool = True


class LLMDiscoveredModel(BaseModel):
    id: str
    display_name: str | None = None
    context_window: int | None = None


class LLMProviderTestRequest(BaseModel):
    name: str | None = None
    kind: str | None = None
    endpoint: str | None = None
    model: str | None = None
    context_window: int | None = None
    timeout_seconds: float | None = None
    api_key: str | None = None


class LLMProviderTestResponse(BaseModel):
    status: str
    reason: str
    models: list[LLMDiscoveredModel] = Field(default_factory=list)


class SecretRotationResponse(BaseModel):
    rotated: bool
