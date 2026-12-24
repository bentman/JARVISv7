from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.runtimes.wake.base import WakeBase
from backend.app.runtimes.wake.openwakeword_runtime import (
    WAKE_CHUNK_SAMPLES,
    OpenWakeWordRuntime,
)
from backend.app.runtimes.wake.wake_runtime import NullWakeRuntime, select_wake_runtime

FIXTURE_DIR = Path(__file__).resolve().parents[3] / "fixtures"


def _load_wav_int16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getframerate() == 16000
        assert wav_file.getsampwidth() == 2
        return np.frombuffer(wav_file.readframes(wav_file.getnframes()), dtype="<i2").copy()


def test_selector_returns_openwakeword_runtime_when_ready():
    preflight = PreflightResult(tokens=["import:onnxruntime"], dll_discovery_log=[], probe_errors={})

    runtime = select_wake_runtime(preflight, HardwareProfile())

    assert isinstance(runtime, OpenWakeWordRuntime)
    assert runtime.device == "cpu"


def test_selector_returns_null_runtime_when_wake_not_ready():
    preflight = PreflightResult(tokens=[], dll_discovery_log=[], probe_errors={})

    runtime = select_wake_runtime(preflight, HardwareProfile())

    assert isinstance(runtime, NullWakeRuntime)
    assert runtime.detect(np.zeros(WAKE_CHUNK_SAMPLES, dtype=np.int16)) is False
    assert "onnxruntime" in runtime.reason


def test_wake_base_raises_on_non_cpu_device():
    class ConcreteWake(WakeBase):
        def detect(self, audio_chunk: np.ndarray) -> bool:
            return False

        def is_available(self) -> bool:
            return True

    with pytest.raises(ValueError, match="cpu"):
        ConcreteWake(device="cuda", model_path=Path("unused"))


def test_openwakeword_runtime_is_available_false_when_model_missing(tmp_path):
    runtime = OpenWakeWordRuntime(model_path=tmp_path)

    assert not runtime.is_available()
    with pytest.raises(RuntimeError, match="wake model files"):
        runtime.detect(np.zeros(WAKE_CHUNK_SAMPLES, dtype=np.int16))


def test_detect_scores_every_chunk_and_applies_the_threshold(tmp_path):
    class FakeModel:
        def __init__(self) -> None:
            self.sizes: list[int] = []

        def predict(self, chunk: np.ndarray) -> float:
            self.sizes.append(len(chunk))
            return 0.7 if len(self.sizes) == 1 else 0.1

    audio = np.zeros(WAKE_CHUNK_SAMPLES * 2 + 100, dtype=np.int16)
    for threshold, expected in ((0.5, True), (0.8, False)):
        runtime = OpenWakeWordRuntime(model_path=tmp_path, threshold=threshold)
        model = FakeModel()
        runtime._model = model  # type: ignore[assignment]

        assert runtime.detect(audio) is expected
        assert runtime.last_score == 0.7
        assert model.sizes == [WAKE_CHUNK_SAMPLES, WAKE_CHUNK_SAMPLES, 100]


@pytest.mark.parametrize("chunk_samples", [WAKE_CHUNK_SAMPLES, 512, 700])
def test_real_models_detect_only_the_wake_phrase_at_any_chunk_size(chunk_samples):
    runtime = OpenWakeWordRuntime(device="cpu")
    if not runtime.is_available():
        pytest.skip(f"wake model files are unavailable at {runtime.model_path}")

    for fixture, spoken in (("hey_jarvis_ref.wav", True), ("hello_world.wav", False), ("hey_jarvis.wav", True)):
        runtime.reset()
        audio = _load_wav_int16(FIXTURE_DIR / fixture)
        detections = [
            runtime.detect(audio[start : start + chunk_samples]) for start in range(0, len(audio), chunk_samples)
        ]
        assert any(detections) is spoken, fixture


def test_null_wake_runtime_detect_always_returns_false():
    runtime = NullWakeRuntime(reason="not ready")

    assert not runtime.is_available()
    assert runtime.detect(np.ones(WAKE_CHUNK_SAMPLES, dtype=np.int16)) is False


def test_openwakeword_runtime_reset_clears_model_history(tmp_path):
    class MockModel:
        def __init__(self):
            self.reset_called = False
        def reset(self):
            self.reset_called = True

    runtime = OpenWakeWordRuntime(model_path=tmp_path)
    mock_model = MockModel()
    runtime._model = mock_model

    runtime.reset()
    assert mock_model.reset_called is True
