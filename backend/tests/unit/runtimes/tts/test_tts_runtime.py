from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.runtimes.tts import playback
from backend.app.runtimes.tts.kokoro_onnx_runtime import KOKORO_SAMPLE_RATE, KokoroOnnxRuntime
from backend.app.runtimes.tts.tts_runtime import (
    NullTTSRuntime,
    select_tts_runtime,
    validate_tts_voice,
)


def test_a_ready_host_speaks_with_the_configured_voice() -> None:
    preflight = PreflightResult(tokens=["import:kokoro_onnx"], dll_discovery_log=[], probe_errors={})

    runtime = select_tts_runtime(preflight, HardwareProfile())

    assert isinstance(runtime, KokoroOnnxRuntime)
    assert (runtime.device, runtime.voice) == ("cpu", "bf_isabella")


def test_a_host_that_cannot_speak_stays_silent_and_says_why() -> None:
    preflight = PreflightResult(tokens=[], dll_discovery_log=[], probe_errors={})

    runtime = select_tts_runtime(preflight, HardwareProfile())

    assert isinstance(runtime, NullTTSRuntime)
    assert not runtime.is_available()
    assert "kokoro_onnx" in runtime.reason
    assert runtime.synthesize("hello world").size == 0
    assert runtime.sample_rate() == KOKORO_SAMPLE_RATE


@pytest.mark.parametrize(
    ("device", "loaded_with"),
    [
        ("cpu", None),
        ("cuda", ["CUDAExecutionProvider", "CPUExecutionProvider"]),
        ("directml", ["DmlExecutionProvider", "CPUExecutionProvider"]),
        ("qnn", "npu, processor allowed for the rest"),
    ],
)
def test_kokoro_speaks_from_the_model_loaded_on_its_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, device: str, loaded_with: object
) -> None:
    model, voices = tmp_path / "kokoro-v1.0.onnx", tmp_path / "voices-v1.0.bin"
    spoken: list[tuple[str, str, str]] = []

    class Kokoro:
        def __init__(self, model_path: str, voices_path: str, session: object = None) -> None:
            assert (model_path, voices_path, session) == (str(model), str(voices), loaded_with)

        @classmethod
        def from_session(cls, session: tuple[str, object], voices_path: str) -> Kokoro:
            return cls(session[0], voices_path, session[1])

        def create(self, text: str, *, voice: str, lang: str = "en-us") -> tuple[list[float], int]:
            spoken.append((text, voice, lang))
            return [1.0] * 4, 22050

    def create_qnn_session(path: Path, *, disable_cpu_fallback: bool) -> tuple[tuple[str, object], str]:
        return (str(path), None if disable_cpu_fallback else loaded_with), "qnn-init"

    monkeypatch.setitem(
        sys.modules, "onnxruntime", SimpleNamespace(InferenceSession=lambda path, providers: (path, providers))
    )
    monkeypatch.setitem(sys.modules, "kokoro_onnx", SimpleNamespace(Kokoro=Kokoro))
    monkeypatch.setattr("backend.app.hardware.qnn_provider.create_qnn_session", create_qnn_session)
    runtime = KokoroOnnxRuntime(device=device, model_path=tmp_path, voice="af_heart")
    for path in (model, voices):
        assert not runtime.is_available()
        path.write_text("x", encoding="utf-8")

    audio = runtime.synthesize("hello world")

    assert (audio.dtype, audio.shape) == (np.dtype("float32"), (4,))
    assert runtime.sample_rate() == 22050
    assert spoken == [("hello world", "af_heart", "en-us")]


def test_blank_text_is_not_sent_to_the_model(tmp_path: Path) -> None:
    runtime = KokoroOnnxRuntime(model_path=tmp_path)

    assert runtime.synthesize("   ").size == 0
    assert list(runtime.synthesize_stream("   ")) == []
    assert runtime.sample_rate() == KOKORO_SAMPLE_RATE


def test_only_a_voice_the_model_has_can_be_chosen() -> None:
    assert validate_tts_voice(" af_bella ") == "af_bella"
    with pytest.raises(ValueError, match="unsupported tts voice"):
        validate_tts_voice("not_a_voice")


def _speakers(monkeypatch: pytest.MonkeyPatch, **behavior: object) -> None:
    """Stands in for the host's speakers."""
    speakers = {
        "default": SimpleNamespace(device=[2, 7]),
        "query_devices": lambda index, kind: {"name": f"{kind}-{index}"},
        "play": lambda _audio, samplerate: None,
        "wait": lambda: None,
        **behavior,
    }
    monkeypatch.setattr(playback, "_sounddevice", SimpleNamespace(**speakers))
    monkeypatch.setattr(playback, "_sounddevice_error", None)
    monkeypatch.setattr(playback, "_last_output_device", None)


def test_a_host_without_audio_support_says_so_when_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(playback, "_sounddevice", None)
    monkeypatch.setattr(playback, "_sounddevice_error", RuntimeError("missing"))

    with pytest.raises(RuntimeError, match="playback cannot be used"):
        playback.play(np.zeros(4, dtype=np.float32), 24000)


def test_playing_follows_the_speakers(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = SimpleNamespace(active=False)
    _speakers(monkeypatch, get_stream=lambda: stream)

    assert playback.is_playing() is False
    stream.active = True
    assert playback.is_playing() is True


def test_playback_reports_the_device_it_used(monkeypatch: pytest.MonkeyPatch) -> None:
    played: list[tuple[int, int]] = []
    _speakers(monkeypatch, play=lambda audio, samplerate: played.append((audio.size, samplerate)))

    playback.play(np.zeros(4, dtype=np.float32), 24000)

    assert playback.last_output_device() == "7: output-7"
    assert played == [(4, 24000)]
    no_default = SimpleNamespace(default=SimpleNamespace(device=[None, -1]))
    assert playback.describe_output_device(no_default) == "sounddevice default output"


def test_speakers_that_never_finish_are_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped = threading.Event()
    _speakers(monkeypatch, wait=lambda: stopped.wait(5.0), stop=stopped.set)

    started = time.monotonic()
    playback.play(np.zeros(4, dtype=np.float32), 24000)

    assert stopped.is_set()
    assert time.monotonic() - started < 2.0


def test_a_playback_error_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise RuntimeError("speakers unplugged")

    _speakers(monkeypatch, wait=fail)

    with pytest.raises(RuntimeError, match="speakers unplugged"):
        playback.play(np.zeros(4, dtype=np.float32), 24000)


def test_iterable_player_wait_survives_underrun_until_sentinel_and_buffer_drain(monkeypatch: pytest.MonkeyPatch) -> None:
    class CallbackStop(Exception):  # noqa: N818
        pass

    _speakers(monkeypatch, CallbackStop=CallbackStop)
    player = playback.IterablePlayer(sample_rate=16000)
    first = np.array([0.1, 0.2], dtype=np.float32)
    second = np.array([0.3, 0.4], dtype=np.float32)
    player.put(first)
    first_output = np.zeros((2, 1), dtype=np.float32)
    player._callback(first_output, 2, None, None)

    waiter = threading.Thread(target=player.wait, kwargs={"timeout_s": 1.0})
    waiter.start()
    time.sleep(0.05)

    assert waiter.is_alive()
    assert player.active is True

    player.put(second)
    second_output = np.zeros((2, 1), dtype=np.float32)
    player._callback(second_output, 2, None, None)
    assert waiter.is_alive()
    player.put(None)
    with pytest.raises(CallbackStop):
        player._callback(np.zeros((2, 1), dtype=np.float32), 2, None, None)
    waiter.join(timeout=1.0)

    assert not waiter.is_alive()
    assert np.array_equal(first_output[:, 0], first)
    assert np.array_equal(second_output[:, 0], second)
    assert player.active is False


def test_iterable_player_gives_up_when_speech_stops_arriving(monkeypatch: pytest.MonkeyPatch) -> None:
    _speakers(monkeypatch)
    player = playback.IterablePlayer(sample_rate=16000)
    player.put(np.array([0.1, 0.2], dtype=np.float32))
    player._callback(np.zeros((2, 1), dtype=np.float32), 2, None, None)

    started_at = time.monotonic()
    player.wait(timeout_s=0.05)

    assert time.monotonic() - started_at < 0.5
    assert player.active is False
