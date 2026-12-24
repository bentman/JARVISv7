from __future__ import annotations

import pytest
from backend.app.core.settings import load_settings
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    require_installed_llama,
)
from backend.app.models.llm_profiles import resolve_llm_serve_profile


@pytest.mark.llm
def test_current_host_llm_serve_profile_resolution_uses_real_evidence(profiler_fixture, preflight_fixture) -> None:
    profile, settings = profiler_fixture.profile, load_settings()
    resolution = resolve_llm_serve_profile(
        "voice_chat", profile, preflight_fixture, settings=settings, flags=profiler_fixture.flags
    )

    assert resolution.serve_profile_id.startswith(f"{profile.os_name}_{profile.arch}_")
    assert resolution.local_model_path.name.endswith(".gguf")
    assert resolution.server in {*host_servers(profile), "helper"}
    if resolution.server != "llama" or settings.llama_cpp_binary_path:
        return
    try:
        installed = require_installed_llama(version=settings.llama_cpp_version)
    except LlamaRuntimeError as exc:
        assert str(exc) in (resolution.degraded_reason or "")
        return
    serves_cuda = (
        profile.arch == "amd64" and profiler_fixture.flags.supports_cuda_llm and "CUDA0:" in installed.devices
    )
    assert resolution.binary_path == installed.path
    assert resolution.accelerator == ("gpu.cuda" if serves_cuda else "cpu")
