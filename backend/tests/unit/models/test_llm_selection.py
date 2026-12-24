from __future__ import annotations

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.models.catalog import ModelCatalogError, load_catalog
from backend.app.models.llm_selection import select_llm_model


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        pytest.param(
            {"os_name": "windows", "arch": "amd64", "gpu_vendor": "nvidia", "cuda_available": True},
            "assistant-qwen3-8b-q5-balanced",
            id="windows-cuda",
        ),
        pytest.param(
            {"os_name": "linux", "arch": "amd64", "gpu_vendor": "nvidia", "cuda_available": True},
            "assistant-qwen3-8b-q5-balanced",
            id="linux-cuda",
        ),
        pytest.param(
            {"os_name": "windows", "arch": "amd64", "gpu_vendor": "nvidia", "gpu_available": True},
            "assistant-qwen3-4b-q4-portable",
            id="nvidia-without-cuda",
        ),
        pytest.param(
            {"os_name": "windows", "arch": "amd64", "gpu_vendor": "amd", "gpu_available": True},
            "assistant-qwen3-4b-q4-portable",
            id="amd-gpu",
        ),
        pytest.param({"os_name": "linux", "arch": "amd64"}, "assistant-qwen3-4b-q4-portable", id="cpu"),
        pytest.param(
            {"os_name": "windows", "arch": "arm64", "npu_vendor": "qualcomm", "npu_available": True},
            "assistant-qwen3-4b-q4-portable",
            id="qualcomm-npu",
        ),
    ],
)
def test_host_hardware_selects_the_model(profile, expected) -> None:
    assert select_llm_model(HardwareProfile(**profile), settings=Settings()) == expected


def test_model_id_overrides_the_host_model() -> None:
    settings = Settings(llm_model_id=" assistant-qwen3-8b-q5-balanced ")

    assert select_llm_model(HardwareProfile(arch="arm64"), settings=settings) == "assistant-qwen3-8b-q5-balanced"


def test_unknown_model_id_fails_closed() -> None:
    with pytest.raises(ModelCatalogError, match="missing-model"):
        select_llm_model(HardwareProfile(), settings=Settings(llm_model_id="missing-model"))


def test_catalog_encodes_qwen3_sampling_and_host_contexts() -> None:
    models = load_catalog("llm")["models"]

    expected_quants = {
        "assistant-qwen3-4b-q4-portable": "q4_k_m",
        "assistant-qwen3-8b-q5-balanced": "q5_k_m",
    }
    expected_contexts = {
        "linux_amd64_cpu": 4096,
        "linux_arm64_cpu": 4096,
        "linux_amd64_gpu_nvidia_cuda": 32768,
        "linux_amd64_gpu_nvidia_cuda_helper": 8192,
        "windows_amd64_cpu": 4096,
        "windows_arm64_cpu": 4096,
        "windows_amd64_gpu_nvidia_cuda": 32768,
        "windows_arm64_npu_qualcomm_base": 8192,
        "windows_arm64_gpu_qualcomm_adreno_opencl": 4096,
        "windows_arm64_npu_qualcomm_qnn": 4096,
    }
    for model_id, quantization in expected_quants.items():
        model = models[model_id]
        assert model["quantization"] == quantization
        assert model["generation_defaults"] == {
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "repeat_penalty": 1.0,
            "max_tokens": 256,
            "chat_template_kwargs": {"enable_thinking": False},
            "stop": ["\nUser:", "\nAssistant:", "User:", "Assistant:"],
        }
        profiles = model["serve_profiles"]
        assert {
            profile_id: profile["launch"]["ctx_size"]
            for profile_id, profile in profiles.items()
        } == expected_contexts
