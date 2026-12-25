from __future__ import annotations

import json
import os
import platform
import shutil

import psutil
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware import profiler
from backend.app.hardware.detectors import cpu_detector, cuda_detector, gpu_detector, npu_detector


def test_the_profile_describes_this_computer() -> None:
    profile = profiler.run_profiler().profile

    assert profile.os_name == platform.system().lower()
    assert profile.arch in {"amd64", "arm64"}
    assert (profile.cpu_physical_cores, profile.cpu_logical_cores) == (
        psutil.cpu_count(logical=False), os.cpu_count(),
    )
    assert profile.memory_total_gb == pytest.approx(psutil.virtual_memory().total / 1024**3, abs=0.01)
    assert 0 < profile.memory_available_gb < profile.memory_total_gb
    if shutil.which("nvidia-smi"):
        assert (profile.gpu_vendor, profile.cuda_available) == ("nvidia", True)
        assert profile.gpu_vram_gb > 1


def test_a_detector_that_fails_leaves_the_rest_of_the_profile(monkeypatch) -> None:
    def broken() -> dict[str, object]:
        raise RuntimeError("no answer")

    monkeypatch.setattr(profiler, "detect_gpu_info", broken)

    profile = profiler.run_profiler().profile

    assert profile.gpu_available is False
    assert profile.os_name == platform.system().lower()


@pytest.mark.parametrize(
    ("machine", "arch"),
    [("AMD64", "amd64"), ("x86_64", "amd64"), ("ARM64", "arm64"), ("aarch64", "arm64"), ("riscv64", "unknown")],
)
def test_each_name_for_a_processor_type_is_recognized(machine: str, arch: str) -> None:
    assert cpu_detector.normalize_arch(machine) == arch


def _commands(monkeypatch, module, system: str, outputs: dict[str, str]) -> None:
    """Answer the detector's commands as another computer would."""
    monkeypatch.setattr(module, "_run_command", lambda command: outputs.get(command[0], ""))
    if hasattr(module, "platform"):
        monkeypatch.setattr(module.platform, "system", lambda: system)


@pytest.mark.parametrize(
    ("system", "outputs", "vendor", "name", "vram"),
    [
        ("Linux", {"nvidia-smi": "NVIDIA GeForce RTX 3060, 12288"}, "nvidia", "NVIDIA GeForce RTX 3060", 12.0),
        (
            "Windows",
            {"powershell": json.dumps({"Name": "AMD Radeon RX 6600", "AdapterRAM": 2 * 1024**3})},
            "amd", "AMD Radeon RX 6600", 2.0,
        ),
        (
            "Windows",
            {"powershell": json.dumps([{"Name": None}, {"Name": "Qualcomm(R) Adreno(TM) X1-85 GPU"}])},
            "qualcomm", "Qualcomm(R) Adreno(TM) X1-85 GPU", None,
        ),
        # Over remote desktop, Windows lists its own adapter first.
        (
            "Windows",
            {"powershell": json.dumps([
                {"Name": "Microsoft Remote Display Adapter"}, {"Name": "Qualcomm(R) Adreno(TM) X1-85 GPU"},
            ])},
            "qualcomm", "Qualcomm(R) Adreno(TM) X1-85 GPU", None,
        ),
        (
            "Windows", {"powershell": json.dumps([{"Name": "Virtual Display"}, {"Name": "Other Display"}])},
            "unknown", "Virtual Display", None,
        ),
        ("Windows", {"powershell": "not json"}, None, None, None),
        ("Linux", {}, None, None, None),
    ],
)
def test_the_gpu_is_read_from_the_vendor_tool_or_windows(
    monkeypatch, system, outputs, vendor, name, vram
) -> None:
    _commands(monkeypatch, gpu_detector, system, outputs)

    gpu = gpu_detector.detect_gpu_info()

    assert (gpu["gpu_available"], gpu["gpu_vendor"], gpu["gpu_name"], gpu["gpu_vram_gb"]) == (
        vendor is not None, vendor, name, vram,
    )


@pytest.mark.parametrize(
    ("outputs", "available"),
    [
        ({"nvidia-smi": "621.47"}, True),
        ({"nvcc": "Cuda compilation tools, release 12.4, V12.4.131"}, True),
        ({}, False),
    ],
)
def test_cuda_needs_an_nvidia_tool_that_answers(monkeypatch, outputs, available) -> None:
    _commands(monkeypatch, cuda_detector, "", outputs)

    assert cuda_detector.detect_cuda_info()["cuda_available"] is available


@pytest.mark.parametrize(
    ("machine", "devices", "vendor"),
    [
        ("ARM64", "Snapdragon(R) X Plus - X1P64100 - Qualcomm(R) Hexagon(TM) NPU", "qualcomm"),
        # Ordinary PCs can have Qualcomm Wi-Fi.
        ("AMD64", "Qualcomm FastConnect 7800 Dual Bluetooth Adapter", None),
        ("AMD64", "HID-compliant system controller", None),
    ],
)
def test_the_npu_is_read_from_the_device_list(monkeypatch, machine, devices, vendor) -> None:
    _commands(monkeypatch, npu_detector, "Windows", {"powershell": devices})
    monkeypatch.setattr(npu_detector.platform, "processor", lambda: "")
    monkeypatch.setattr(npu_detector.platform, "machine", lambda: machine)

    npu = npu_detector.detect_npu_info()

    assert (npu["npu_available"], npu["npu_vendor"]) == (vendor is not None, vendor)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"gpu_available": True, "gpu_vendor": "nvidia", "cuda_available": True},
            {"supports_cuda_llm": True, "qnn_available": False, "requires_degraded_mode": False},
        ),
        (
            {"arch": "arm64", "npu_available": True, "npu_vendor": "qualcomm"},
            {"supports_cuda_llm": False, "qnn_available": True, "requires_degraded_mode": False},
        ),
        (
            {"memory_total_gb": 6.0},
            {"supports_local_llm": False, "supports_local_stt": True, "requires_degraded_mode": True},
        ),
        ({"memory_total_gb": 2.0}, {"supports_local_stt": False, "supports_local_tts": False}),
        ({"cpu_physical_cores": 2}, {"supports_local_llm": False, "requires_degraded_mode": True}),
        ({"os_name": "unknown"}, {"supports_wake_word": False, "requires_degraded_mode": True}),
    ],
)
def test_what_the_computer_can_run_follows_from_its_hardware(fields, expected) -> None:
    profile = HardwareProfile(**{
        "os_name": "windows", "arch": "amd64", "cpu_physical_cores": 8, "memory_total_gb": 16.0, **fields,
    })

    flags = profiler.derive_capability_flags(profile)

    assert {name: getattr(flags, name) for name in expected} == expected
