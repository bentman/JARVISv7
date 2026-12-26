from __future__ import annotations

from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware.preflight import PreflightResult
from backend.app.hardware.readiness import (
    derive_llm_device_readiness,
    derive_stt_device_readiness,
    derive_tts_device_readiness,
    derive_wake_device_readiness,
)

PLAIN = HardwareProfile(os_name="windows", arch="amd64")
NVIDIA = HardwareProfile(
    os_name="windows", arch="amd64", gpu_available=True, gpu_vendor="nvidia", cuda_available=True
)
QUALCOMM = HardwareProfile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm")
CUDA, DIRECTML = "ep:CUDAExecutionProvider", "ep:DmlExecutionProvider"
QNN = ("import:onnxruntime-qnn", "ep:QNNExecutionProvider", "dll:QnnHtp")


def _preflight(*tokens: str) -> PreflightResult:
    return PreflightResult(tokens=list(tokens), dll_discovery_log=[], probe_errors={})


@pytest.mark.parametrize(
    ("derive", "package"),
    [(derive_stt_device_readiness, "import:onnxruntime"), (derive_tts_device_readiness, "import:kokoro_onnx")],
)
@pytest.mark.parametrize(
    ("profile", "tokens", "device", "why"),
    [
        (PLAIN, (), "cpu", "selecting cpu"),
        (NVIDIA, (CUDA,), "cuda", "CUDAExecutionProvider proven"),
        (NVIDIA, (), "cpu", "selecting cpu"),
        (NVIDIA, (CUDA, "dll:cudnn:MISSING"), "cpu", "dll:cudnn:MISSING rules out cuda"),
        (NVIDIA, (DIRECTML,), "directml", "DmlExecutionProvider proven"),
        (PLAIN, (DIRECTML,), "cpu", "selecting cpu"),
        (QUALCOMM, QNN, "qnn", "qnn prerequisites proven"),
        (QUALCOMM, QNN[:2], "cpu", ""),
    ],
)
def test_speech_runs_on_the_best_device_that_is_proven(derive, package, profile, tokens, device, why) -> None:
    selected, ready, reason = derive(_preflight(package, *tokens), profile)

    assert (selected, ready) == (device, True)
    assert why in reason


@pytest.mark.parametrize(
    ("derive", "package"),
    [
        (derive_stt_device_readiness, "onnxruntime"),
        (derive_tts_device_readiness, "kokoro_onnx"),
        (derive_wake_device_readiness, "onnxruntime"),
    ],
)
def test_speech_is_not_ready_without_its_package(derive, package) -> None:
    device, ready, reason = derive(_preflight(), PLAIN)

    assert (device, ready) == ("cpu", False)
    assert f"import:{package}:MISSING" in reason


def test_the_wake_word_runs_on_the_cpu() -> None:
    assert derive_wake_device_readiness(_preflight("import:onnxruntime"), NVIDIA)[:2] == ("cpu", True)


@pytest.mark.parametrize(
    ("setting", "device", "why"),
    [
        ({"use_local_model": False}, "disabled", "USE_LOCAL_MODEL=false"),
        ({"use_ollama": True}, "custom", "ollama provider configured"),
    ],
)
def test_the_built_in_model_steps_aside_for_the_operators_choice(setting, device, why) -> None:
    settings = Settings(**{"use_local_model": True, "use_ollama": False, **setting})  # type: ignore[arg-type]

    selected, ready, reason = derive_llm_device_readiness(_preflight(), PLAIN, settings=settings)

    assert (selected, ready) == (device, False)
    assert why in reason


@pytest.mark.parametrize(
    ("model", "degraded", "expected"),
    [
        (True, None, ("gpu.cuda", True, "selected gpu.cuda")),
        (True, "no server", ("cpu", False, "no server")),
        (False, None, ("cpu", False, "Degraded-no-local-model-artifact: nothing to serve")),
    ],
)
def test_the_local_model_reports_its_device_or_what_stops_it(monkeypatch, model, degraded, expected) -> None:
    def resolve(*_args, **_kwargs):
        return SimpleNamespace(
            accelerator="gpu.cuda", degraded_reason=degraded, selected_reason="selected gpu.cuda"
        )

    monkeypatch.setattr("backend.app.models.llm_profiles.resolve_llm_serve_profile", resolve)
    settings = Settings(use_local_model=True, use_ollama=False)  # type: ignore[call-arg]
    choice = SimpleNamespace(model=SimpleNamespace(entry=None) if model else None, note="nothing to serve")
    library = SimpleNamespace(choice=lambda: choice)

    assert derive_llm_device_readiness(_preflight(), NVIDIA, settings=settings, library=library) == expected  # type: ignore[arg-type]
