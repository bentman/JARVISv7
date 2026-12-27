from __future__ import annotations

import tomllib

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.paths import REPO_ROOT
from backend.app.hardware.provisioning import (
    explain_required_extras,
    resolve_required_requirement_specs,
)

NVIDIA = {"gpu_available": True, "gpu_vendor": "nvidia", "cuda_available": True}
QUALCOMM = {"npu_available": True, "npu_vendor": "qualcomm"}


@pytest.mark.parametrize(
    ("fields", "extras"),
    [
        ({"arch": "amd64"}, ["hw-x64-base", "hw-x64-ort-cpu"]),
        ({"arch": "arm64"}, ["hw-arm64-base", "hw-arm64-ort-cpu"]),
        # NVIDIA GPUs are reserved for llama.cpp; STT/TTS use CPU onnxruntime on Windows and Linux.
        ({"arch": "amd64", "os_name": "windows", **NVIDIA}, ["hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-nvidia-cuda"]),
        ({"arch": "amd64", "os_name": "linux", **NVIDIA}, ["hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-nvidia-cuda"]),
        (
            {"arch": "amd64", "os_name": "linux", "cuda_available": True},
            ["hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-nvidia-cuda"],
        ),
        ({"arch": "amd64", **NVIDIA, "cuda_available": False}, ["hw-x64-base", "hw-x64-ort-cpu"]),
        ({"arch": "amd64", "gpu_available": True, "gpu_vendor": "amd"}, ["hw-x64-base", "hw-gpu-amd"]),
        ({"arch": "amd64", "os_name": "linux", "gpu_available": True, "gpu_vendor": "amd"}, ["hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-amd"]),
        ({"arch": "amd64", "gpu_available": True, "gpu_vendor": "intel"}, ["hw-x64-base", "hw-gpu-intel"]),
        ({"arch": "amd64", "os_name": "linux", "gpu_available": True, "gpu_vendor": "intel"}, ["hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-intel"]),
        ({"arch": "arm64", **QUALCOMM}, ["hw-arm64-base", "hw-npu-qualcomm-qnn"]),
        ({"arch": "arm64", "npu_available": True, "npu_vendor": "intel"}, ["hw-arm64-base", "hw-arm64-ort-cpu"]),
    ],
)
def test_each_computer_installs_only_the_packages_it_can_use(fields, extras) -> None:
    selected = explain_required_extras(HardwareProfile(**fields))

    assert [extra for extra, _reason in selected] == ["hw-cpu-base", *extras]
    assert all(reason for _extra, reason in selected)
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert set(extras) <= project["optional-dependencies"].keys()


@pytest.mark.parametrize("os_name", ["windows", "linux"])
def test_x64_nvidia_requires_cpu_onnxruntime_not_gpu_ort(os_name: str) -> None:
    profile = HardwareProfile(arch="amd64", os_name=os_name, **NVIDIA)
    specs = resolve_required_requirement_specs(profile)

    assert "onnxruntime" in specs
    assert "onnxruntime-gpu" not in specs


@pytest.mark.parametrize("vendor", ["amd", "intel"])
def test_linux_x64_amd_and_intel_require_cpu_onnxruntime_not_directml(vendor: str) -> None:
    profile = HardwareProfile(arch="amd64", os_name="linux", gpu_available=True, gpu_vendor=vendor)
    specs = resolve_required_requirement_specs(profile)

    assert "onnxruntime" in specs
    assert "onnxruntime-directml" not in specs
