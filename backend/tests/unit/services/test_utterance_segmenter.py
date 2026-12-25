from __future__ import annotations

import numpy as np
import pytest
from backend.app.runtimes.vad import EnergyVADRuntime
from backend.app.services.audio_stream import AudioChunk
from backend.app.services.utterance_segmenter import (
    WAKE_COMMAND_SILENCE_END_S,
    WAKE_COMMAND_TRAILING_PAD_S,
    UtteranceSegmenter,
)


def _audio_chunk(samples: np.ndarray, sequence: int, sample_rate: int = 16000) -> AudioChunk:
    return AudioChunk(
        samples=samples,
        sample_rate=sample_rate,
        sequence=sequence,
        captured_at=float(sequence),
        pcm16=(samples * 32767).astype(np.int16),
    )


def _chunk(value: float, sequence: int, samples: int = 4) -> AudioChunk:
    return _audio_chunk(np.full(samples, value, dtype=np.float32), sequence)


def test_segmenter_keeps_a_quiet_tail_but_does_not_start_on_one() -> None:
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05),
        sample_rate=16000,
        speech_start_s=0.00025,
        min_speech_s=0.00025,
        silence_end_s=0.0005,
        no_speech_timeout_s=1.0,
    )
    quiet = 0.045

    result = segmenter.capture([_chunk(0.2, 1), *(_chunk(quiet, n) for n in range(2, 6)), _chunk(0.03, 6), _chunk(0.03, 7)])

    assert result.reason == "silence"
    assert result.speech_chunks == 5
    assert segmenter.capture([_chunk(quiet, 1), _chunk(quiet, 2)]).speech_started is False


def test_segmenter_includes_bounded_pre_roll_before_speech() -> None:
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05),
        sample_rate=16000,
        pre_roll_s=0.0005,
        speech_start_s=0.00025,
        min_speech_s=0.00025,
        silence_end_s=0.00025,
    )

    result = segmenter.capture([_chunk(0.0, 1), _chunk(0.0, 2), _chunk(0.0, 3), _chunk(0.2, 4), _chunk(0.0, 5)])

    assert result.reason == "silence"
    assert result.audio.shape == (12,)
    assert np.array_equal(result.audio[:8], np.zeros(8, dtype=np.float32))
    assert np.array_equal(result.audio[8:12], np.full(4, 0.2, dtype=np.float32))


def test_segmenter_fixture_tolerates_operator_delay_with_resident_timeout() -> None:
    import wave
    from pathlib import Path

    fixture = Path("backend/tests/fixtures/hello_world.wav")
    with wave.open(str(fixture), "rb") as wav_file:
        sample_rate = wav_file.getframerate()
        audio = np.frombuffer(wav_file.readframes(wav_file.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    delayed = np.concatenate([np.zeros(int(2.5 * sample_rate), dtype=np.float32), audio])
    chunks = [
        _audio_chunk(delayed[index : index + 1280], index // 1280, sample_rate)
        for index in range(0, delayed.size, 1280)
    ]
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(),
        sample_rate=sample_rate,
        speech_start_s=0.08,
        no_speech_timeout_s=5.0,
        silence_end_s=0.5,
    )

    result = segmenter.capture(chunks)

    assert result.speech_started is True
    assert result.reason == "silence"
    assert result.diagnostics.speech_chunks > 0
    assert result.diagnostics.peak > 0.1


def test_segmenter_rejects_background_noise_below_adaptive_threshold() -> None:
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.015),
        sample_rate=16000,
        speech_start_s=0.0005,
        no_speech_timeout_s=0.001,
        noise_floor_multiplier=3.0,
        noise_floor_margin=0.003,
    )

    result = segmenter.capture([_chunk(0.012, 1), _chunk(0.018, 2), _chunk(0.018, 3), _chunk(0.018, 4)])

    assert result.speech_started is False
    assert result.reason == "no-speech"
    assert result.speech_chunks == 0
    assert result.diagnostics.effective_speech_threshold > 0.018


def test_segmenter_keeps_brief_hesitation_inside_utterance() -> None:
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05),
        sample_rate=16000,
        speech_start_s=0.0005,
        min_speech_s=0.0005,
        silence_end_s=0.00075,
    )

    result = segmenter.capture(
        [
            _chunk(0.2, 1),
            _chunk(0.2, 2),
            _chunk(0.0, 3),
            _chunk(0.2, 4),
            _chunk(0.2, 5),
            _chunk(0.0, 6),
            _chunk(0.0, 7),
            _chunk(0.0, 8),
        ]
    )

    assert result.speech_started is True
    assert result.reason == "silence"
    assert result.speech_chunks == 4
    assert result.audio.shape == (20,)


def test_wake_endpoint_keeps_natural_pause_and_complete_endpoint_window() -> None:
    sample_rate = 10
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05),
        sample_rate=sample_rate,
        pre_roll_s=0.0,
        speech_start_s=0.1,
        min_speech_s=0.2,
        silence_end_s=WAKE_COMMAND_SILENCE_END_S,
        trailing_pad_s=WAKE_COMMAND_TRAILING_PAD_S,
        max_duration_s=8.0,
        no_speech_timeout_s=3.0,
    )
    chunks = [
        _audio_chunk(np.full(2, 0.2, dtype=np.float32), 1, sample_rate),
        _audio_chunk(np.zeros(6, dtype=np.float32), 2, sample_rate),
        _audio_chunk(np.full(2, 0.2, dtype=np.float32), 3, sample_rate),
        _audio_chunk(np.zeros(8, dtype=np.float32), 4, sample_rate),
    ]

    result = segmenter.capture(chunks)

    assert result.reason == "silence"
    assert result.speech_chunks == 2
    assert result.audio.shape == (18,)
    assert np.array_equal(result.audio[-10:-8], np.full(2, 0.2, dtype=np.float32))
    assert np.array_equal(result.audio[-8:], np.zeros(8, dtype=np.float32))
    assert result.diagnostics.sample_count == 18
    assert result.diagnostics.duration_s == 1.8


@pytest.mark.parametrize(
    ("levels", "settings", "started", "reason", "speech_chunks"),
    [
        ([0.0, 0.0], {}, False, "no-speech", 0),
        ([0.0, 0.2, 0.0, 0.0], {}, False, "no-speech", 0),
        ([0.2], {}, True, "too-short", 1),
        ([0.2, 0.2], {"min_speech_s": 0.001}, True, "too-short", 2),
        ([0.2, 0.2], {}, True, "stream-ended", 2),
        ([0.2, 0.2, 0.0, 0.0], {}, True, "silence", 2),
        ([0.2, 0.2, 0.2, 0.2], {"max_duration_s": 0.00075}, True, "max-duration", 3),
    ],
)
def test_segmenter_reports_why_listening_ended(
    levels: list[float], settings: dict[str, float], started: bool, reason: str, speech_chunks: int
) -> None:
    options = {"speech_start_s": 0.0005, "min_speech_s": 0.0005, "silence_end_s": 0.0005, "no_speech_timeout_s": 0.0005}
    segmenter = UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05), sample_rate=16000, **{**options, **settings}
    )

    result = segmenter.capture([_chunk(level, index) for index, level in enumerate(levels, start=1)])

    assert (result.speech_started, result.reason, result.speech_chunks) == (started, reason, speech_chunks)
    assert result.diagnostics.reason == reason
    assert bool(result.audio.size) is started
