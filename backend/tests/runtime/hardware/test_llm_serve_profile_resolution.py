from __future__ import annotations

import pytest
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    require_installed_llama,
)
from backend.app.models.llm_profiles import resolve_llm_serve_profile
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.model_library import ModelLibrary


@pytest.mark.llm
def test_current_host_llm_serve_profile_resolution_uses_real_evidence(profiler_fixture) -> None:
    profile = profiler_fixture.profile
    choice = ModelLibrary(LLMProviderProfileStore()).choice()
    if choice.model is None:
        pytest.skip(f"requires the selected local model: {choice.note}")
    resolution = resolve_llm_serve_profile("voice_chat", choice.model.entry, profile, flags=profiler_fixture.flags)

    assert resolution.serve_profile_id.startswith(f"{resolution.server}-")
    assert resolution.local_model_path.name.endswith(".gguf")
    assert resolution.server in host_servers(profile)
    if resolution.server != "llama":
        return
    try:
        installed = require_installed_llama()
    except LlamaRuntimeError as exc:
        assert str(exc) in (resolution.degraded_reason or "")
        return
    serves_cuda = (
        profile.arch == "amd64" and profiler_fixture.flags.supports_cuda_llm and "CUDA0:" in installed.devices
    )
    assert resolution.binary_path == installed.path
    assert resolution.accelerator == ("gpu.cuda" if serves_cuda else "cpu")
