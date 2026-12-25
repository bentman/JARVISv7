from __future__ import annotations

import numpy as np
from backend.app.runtimes.vad import EnergyVADRuntime, VADDecision


def test_only_audio_loud_enough_counts_as_speech() -> None:
    vad = EnergyVADRuntime(speech_rms_threshold=0.05, probability_rms_scale=0.1)
    nothing = VADDecision(speech=False, probability=0.0, rms=0.0)

    speech = vad.detect(np.full(8, 0.0625, dtype=np.float32), 16000)

    assert vad.detect(np.array([], dtype=np.float32), 16000) == nothing
    assert vad.detect(np.zeros(8, dtype=np.float32), 16000) == nothing
    assert speech == VADDecision(speech=True, probability=0.625, rms=0.0625)


def test_microphone_samples_are_scored_like_float_audio() -> None:
    vad = EnergyVADRuntime()

    for level, spoken in ((100, False), (3276, True)):
        from_microphone = vad.detect(np.full(160, level, dtype=np.int16), 16000)
        assert from_microphone.speech is spoken
        assert from_microphone == vad.detect(np.full(160, level / 32768, dtype=np.float32), 16000)
