from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from backend.app.services.voice_service import diagnose_audio_ingress


@pytest.mark.parametrize(
    ("recorded", "usable", "reason"),
    [
        ([0.0, 0.25, -0.25], True, "capture succeeded with non-silent audio"),
        ([0.001] * 1600, False, "capture succeeded but is below resident speech threshold"),
        ([0.0] * 1600, False, "capture succeeded but audio is silent"),
        ([], False, "capture returned empty audio"),
        (None, False, "capture failed: audio capture failed: device unavailable"),
    ],
)
def test_the_microphone_check_says_what_is_wrong(monkeypatch, recorded, usable: bool, reason: str) -> None:
    finished: list[bool] = []

    def record(frames: int, samplerate: int, channels: int, dtype: str) -> np.ndarray:
        assert (frames, samplerate) == (16000, 16000)
        if recorded is None:
            raise RuntimeError("device unavailable")
        return np.array(recorded, dtype=dtype).reshape(-1, channels)

    microphone = SimpleNamespace(
        rec=record,
        wait=lambda: finished.append(True),
        default=SimpleNamespace(device=[4, 8]),
        query_devices=lambda index, kind: {"name": f"{kind}-{index}"},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", microphone)

    result = diagnose_audio_ingress(1.0)

    assert (result.usable, result.reason) == (usable, reason)
    assert result.resident_vad_speech is usable
    assert result.input_device == "4: input-4"
    assert result.sample_count == len(recorded or [])
    levels = np.abs(np.array(recorded or [0.0]))
    assert (result.rms, result.peak) == pytest.approx((np.sqrt(np.mean(levels**2)), levels.max()))
    assert finished == ([] if recorded is None else [True])
