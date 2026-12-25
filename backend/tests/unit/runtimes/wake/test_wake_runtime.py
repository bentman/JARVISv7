from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.preflight import PreflightResult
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


def test_a_ready_host_listens_for_the_wake_phrase() -> None:
    preflight = PreflightResult(tokens=["import:onnxruntime"], dll_discovery_log=[], probe_errors={})

    assert isinstance(select_wake_runtime(preflight, HardwareProfile()), OpenWakeWordRuntime)


def test_a_host_that_cannot_listen_never_wakes_and_says_why() -> None:
    preflight = PreflightResult(tokens=[], dll_discovery_log=[], probe_errors={})

    runtime = select_wake_runtime(preflight, HardwareProfile())

    assert isinstance(runtime, NullWakeRuntime)
    assert not runtime.is_available()
    assert runtime.detect(np.ones(WAKE_CHUNK_SAMPLES, dtype=np.int16)) is False
    assert "onnxruntime" in runtime.reason


@pytest.mark.parametrize("chunk_samples", [WAKE_CHUNK_SAMPLES, 512, 3000])
def test_real_models_detect_only_the_wake_phrase_at_any_chunk_size(chunk_samples: int) -> None:
    runtime = OpenWakeWordRuntime(device="cpu")
    if not runtime.is_available():
        pytest.skip(f"wake model files are unavailable at {runtime.model_path}")

    for fixture, spoken in (("hey_jarvis_ref.wav", True), ("hello_world.wav", False), ("hey_jarvis.wav", True)):
        runtime.reset()
        audio = _load_wav_int16(FIXTURE_DIR / fixture)
        detections = []
        for start in range(0, len(audio), chunk_samples):
            detections.append(runtime.detect(audio[start : start + chunk_samples]))
            assert detections[-1] is (runtime.last_score >= runtime.threshold)
        assert any(detections) is spoken, fixture

    # What was heard before a reset must not count afterwards.
    assert runtime.detect(np.zeros(WAKE_CHUNK_SAMPLES, dtype=np.int16)) is not None
    assert runtime.last_score > 0.0
    runtime.reset()
    runtime.detect(np.zeros(WAKE_CHUNK_SAMPLES, dtype=np.int16))
    assert runtime.last_score == 0.0
