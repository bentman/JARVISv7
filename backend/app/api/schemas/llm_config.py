from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, SecretStr, model_validator


class LocalModelResponse(BaseModel):
    model_id: str
    title: str
    repository: str
    quantization: str
    size_bytes: int
    store: str
    path: str | None
    shown_path: str | None
    npu_download: bool
    fit: str
    architecture: str | None
    size_label: str | None
    license: str | None
    context_length: int | None
    context_sizes: list[int]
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
    loaded_with_drafter: bool
    loaded_drafter_id: str | None = None
    loaded_moe_split: bool = False
    loaded_moe_cache_mib: int = 0
    note: str | None
    os_name: str


class MemoryEstimateResponse(BaseModel):
    gpu_bytes: int
    gpu_total_bytes: int
    ram_bytes: int
    context: int
    fits: bool
    moe_split: bool = False
    moe_cache_mib: int = 0
    auto_context: int | None = None
    drafter_bytes: int = 0
    kv_bytes: int = 0


class DrafterChoiceResponse(BaseModel):
    drafter_id: str
    repository: str
    method: str
    source: str
    target: str
    size_bytes: int
    installed: bool
    store: str
    recommended: bool
    active: bool
    memory: MemoryEstimateResponse | None


class DrafterChoicesResponse(BaseModel):
    choices: list[DrafterChoiceResponse]
    restart_required: bool
    note: str | None


class HubModelResponse(BaseModel):
    repository: str
    downloads: int
    likes: int
    updated_at: str | None
    gated: bool
    architecture: str | None
    parameters: int | None
    context_length: int | None
    is_moe: bool = False


class HubSearchResponse(BaseModel):
    models: list[HubModelResponse]


class HubVersionResponse(BaseModel):
    quantization: str
    size_bytes: int
    fit: str
    recommended: bool
    installed_model_id: str | None


class HubDrafterResponse(BaseModel):
    drafter_id: str
    repository: str
    method: str
    source: str
    target: str
    size_bytes: int
    installed: bool
    store: str
    recommended: bool = False


class HubRepositoryResponse(BaseModel):
    model: HubModelResponse
    license: str | None
    base_models: list[str]
    size_label: str | None
    expert_count: int | None
    versions: list[HubVersionResponse]
    drafters: list[HubDrafterResponse] = Field(default_factory=list)


class ModelDownloadRequest(BaseModel):
    repository: str | None = None
    quantization: str | None = None
    drafter_id: str | None = None

    @model_validator(mode="after")
    def validate_target(self) -> ModelDownloadRequest:
        version = bool(self.repository and self.quantization)
        if version == bool(self.drafter_id):
            raise ValueError("name either a model version or a drafter")
        return self


class ModelDownloadResponse(BaseModel):
    repository: str
    quantization: str
    state: str
    total_bytes: int
    downloaded_bytes: int
    error: str | None


class ModelDownloadStatusResponse(BaseModel):
    download: ModelDownloadResponse | None


class HubTokenWrite(BaseModel):
    token: SecretStr


class HubTokenResponse(BaseModel):
    source: str | None


class LocalModelChoice(BaseModel):
    model_id: str


class LocalModelSettingsWrite(BaseModel):
    model_id: str
    settings: dict[str, Any]


class LocalModelChange(BaseModel):
    restart_required: bool


class SecretRotationResponse(BaseModel):
    rotated: bool
