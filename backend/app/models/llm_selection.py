from __future__ import annotations

from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.models.catalog import ModelCatalogError, get_model_entry, load_catalog


def select_llm_model(profile: HardwareProfile, *, settings: Settings | None = None) -> str:
    """Name this host's catalog model: `LLM_MODEL_ID` when set, else the CUDA or default model."""
    override = ((settings or load_settings()).llm_model_id or "").strip()
    if override:
        return get_model_entry("llm", override).name
    cuda = profile.arch == "amd64" and profile.gpu_vendor == "nvidia" and profile.cuda_available
    key = "cuda_model" if cuda else "default_model"
    model_id = load_catalog("llm").get(key)
    if not isinstance(model_id, str):
        raise ModelCatalogError(f"llm.yaml must name a {key}")
    return get_model_entry("llm", model_id).name
