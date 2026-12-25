from __future__ import annotations

import threading
import time
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from backend.app.runtimes.vad import EnergyVADRuntime
from backend.app.runtimes.wake.openwakeword_runtime import WAKE_CHUNK_SAMPLES, OpenWakeWordRuntime
from backend.app.services import wake_monitor
from backend.app.services.audio_stream import ResidentAudioStream
from backend.app.services.session_service import SessionService
from backend.app.services.utterance_segmenter import UtteranceSegmenter
from backend.app.services.wake_monitor import InvocationCallback, WakeMonitorService
from backend.tests.unit.services.test_session_service import _service


class _FakeWakeRuntime:
    def __init__(
        self, *, available: bool = True, detections: list[bool] | None = None, error: Exception | None = None
    ) -> None:
        self.available = available
        self.detections = detections or []
        self.error = error
        self.last_score = 0.0
        self.threshold = 0.5
        self.reset_called = False
        self.heard: list[np.ndarray] = []

    def is_available(self) -> bool:
        return self.available

    def reset(self) -> None:
        self.reset_called = True

    def detect(self, audio_chunk: np.ndarray) -> bool:
        if self.error is not None:
            self.last_score = 0.25
            raise self.error
        detected = self.detections.pop(0) if self.detections else False
        self.last_score = 0.8 if detected else 0.2
        self.heard.append(audio_chunk)
        return detected


class _BusyWakeRuntime(_FakeWakeRuntime):
    """Stays inside its first detection until it is released."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def detect(self, audio_chunk: np.ndarray) -> bool:
        self.entered.set()
        self.release.wait(timeout=10.0)
        return super().detect(audio_chunk)


def _wait_for(predicate, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not reached")


def _silent_microphone(stop_event: threading.Event) -> Iterator[np.ndarray]:
    stop_event.wait()
    yield from ()


@pytest.fixture
def stream() -> Iterator[ResidentAudioStream]:
    resident = ResidentAudioStream(sample_rate=16000, chunk_samples=4, chunk_source_factory=_silent_microphone)
    resident.start()
    yield resident
    resident.stop()


def _speak(stream: ResidentAudioStream, *levels: float) -> None:
    for level in levels:
        stream.publish_for_test(np.full(4, level, dtype=np.float32))


def _segmenter() -> UtteranceSegmenter:
    return UtteranceSegmenter(
        vad=EnergyVADRuntime(speech_rms_threshold=0.05),
        sample_rate=16000,
        pre_roll_s=0.00025,
        speech_start_s=0.0005,
        min_speech_s=0.0005,
        silence_end_s=0.0005,
        no_speech_timeout_s=0.0005,
    )


def _monitor(
    service: SessionService,
    stream: ResidentAudioStream,
    runtime: _FakeWakeRuntime,
    invoke: InvocationCallback | None = None,
) -> WakeMonitorService:
    return WakeMonitorService(
        session_service=service,
        runtime_factory=lambda: runtime,  # type: ignore[arg-type, return-value]
        resident_stream=stream,
        utterance_segmenter=_segmenter(),
        invocation_callback=invoke,
    )


def _load_wav_int16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getframerate() == 16000
        assert wav_file.getsampwidth() == 2
        return np.frombuffer(wav_file.readframes(wav_file.getnframes()), dtype="<i2").copy()


def test_wake_monitor_never_runs_two_listeners_when_the_first_is_slow_to_stop(
    tmp_path: Path, stream: ResidentAudioStream
) -> None:
    service = _service(tmp_path)
    runtime = _BusyWakeRuntime()
    monitor = _monitor(service, stream, runtime)
    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    _speak(stream, 0.0)
    assert runtime.entered.wait(timeout=1.0)

    should_resume = monitor.pause_for_voice_invocation()
    paused = service.wake_status()
    resumed_too_soon = monitor.resume_after_voice_invocation(should_resume)

    assert should_resume is True
    assert paused.active is True
    assert paused.monitoring is False
    assert resumed_too_soon.monitoring is False
    assert stream.status().subscribers == 1

    assert monitor.stop().active is False
    assert monitor.start().monitoring is False
    assert stream.status().subscribers == 1

    runtime.release.set()
    _wait_for(lambda: stream.status().subscribers == 0 and monitor._thread is None)
    assert monitor.start().monitoring is True
    _wait_for(lambda: stream.status().subscribers == 1)
    monitor.stop()


def test_wake_word_sends_only_the_command_that_follows_it(tmp_path: Path, stream: ResidentAudioStream) -> None:
    service = _service(tmp_path)
    invocations: list[tuple[str, np.ndarray | None, int | None, dict[str, object] | None]] = []
    runtime = _FakeWakeRuntime(detections=[False, True, True])
    monitor = _monitor(service, stream, runtime, lambda *invocation: invocations.append(invocation))

    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    _speak(stream, 0.0, 0.1, 0.2, 0.2, 0.0, 0.0)
    published = stream.buffered_chunks()
    _wait_for(lambda: len(invocations) == 1)
    status = service.wake_status()
    monitor.stop()

    assert status.detection_count == 1
    assert status.last_detected is not None
    assert [chunk.dtype for chunk in runtime.heard] == [np.int16] * 3
    source, audio, sample_rate, diagnostics = invocations[0]
    assert (source, sample_rate) == ("wake", 16000)
    assert audio is not None
    assert np.array_equal(audio, np.concatenate([chunk.samples for chunk in published[2:4]]))
    assert diagnostics is not None
    assert diagnostics["reason"] == "silence"
    assert diagnostics["speech_chunks"] == 2


def test_wake_monitor_reports_no_speech_after_the_wake_word(tmp_path: Path, stream: ResidentAudioStream) -> None:
    invocations: list[tuple[str, np.ndarray | None, int | None, dict[str, object] | None]] = []
    monitor = _monitor(
        _service(tmp_path),
        stream,
        _FakeWakeRuntime(detections=[True, True]),
        lambda *invocation: invocations.append(invocation),
    )

    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    _speak(stream, 0.0, 0.0, 0.0, 0.0, 0.0)
    _wait_for(lambda: len(invocations) == 1)
    monitor.stop()

    source, audio, sample_rate, diagnostics = invocations[0]
    assert (source, sample_rate) == ("wake", 16000)
    assert audio is not None and audio.size == 0
    assert diagnostics is not None and diagnostics["reason"] == "no-speech"


def test_wake_monitor_ignores_a_single_positive_spike(tmp_path: Path, stream: ResidentAudioStream) -> None:
    service = _service(tmp_path)
    runtime = _FakeWakeRuntime(detections=[False, True, False])
    monitor = _monitor(service, stream, runtime)

    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    _speak(stream, 0.0, 0.1, 0.0)
    _wait_for(lambda: len(runtime.heard) == 3)
    monitor.stop()

    assert service.wake_status().detection_count == 0


def test_wake_activation_gate_accepts_reference_fixtures_with_real_model() -> None:
    runtime = OpenWakeWordRuntime(device="cpu")
    if not runtime.is_available():
        pytest.skip(f"wake model files are unavailable at {runtime.model_path}")

    fixture_dir = Path(__file__).resolve().parents[2] / "fixtures"
    for fixture_name in ("hey_jarvis.wav", "hey_jarvis_ref.wav"):
        runtime.reset()
        gate = wake_monitor._WakeActivationGate()
        audio = _load_wav_int16(fixture_dir / fixture_name)
        confirmed = False
        for start in range(0, len(audio), WAKE_CHUNK_SAMPLES):
            detected = runtime.detect(audio[start : start + WAKE_CHUNK_SAMPLES])
            confirmed = gate.update(
                detected=detected,
                score=runtime.last_score,
                threshold=runtime.threshold,
            )
            if confirmed:
                break

        assert confirmed, f"{fixture_name} did not pass wake activation gate; score={runtime.last_score:.6f}"


def test_wake_monitor_says_why_it_cannot_listen(tmp_path: Path, stream: ResidentAudioStream) -> None:
    unavailable = _monitor(_service(tmp_path / "a"), stream, _FakeWakeRuntime(available=False)).start()
    stopped = _monitor(_service(tmp_path / "b"), ResidentAudioStream(), _FakeWakeRuntime()).start()

    assert (unavailable.available, unavailable.active, unavailable.monitoring) == (False, False, False)
    assert unavailable.reason == "wake runtime is unavailable; PTT-only fallback is active"
    assert (stopped.available, stopped.active, stopped.monitoring) == (False, False, False)
    assert stopped.reason == "resident audio stream is stopped; start resident voice stream before wake monitoring"


def test_a_wake_error_turns_monitoring_off_and_is_reported(tmp_path: Path, stream: ResidentAudioStream) -> None:
    service = _service(tmp_path)
    monitor = _monitor(service, stream, _FakeWakeRuntime(error=RuntimeError("wake failed")))

    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    _speak(stream, 0.0)
    _wait_for(lambda: service.wake_status().last_error is not None)
    status = service.wake_status()

    assert (status.available, status.active, status.monitoring) == (False, False, False)
    assert status.last_error == "wake failed"
    assert (status.last_score, status.threshold) == (0.25, 0.5)


def test_pausing_wake_frees_the_shared_stream_without_stopping_it(
    tmp_path: Path, stream: ResidentAudioStream
) -> None:
    service = _service(tmp_path)
    runtime = _FakeWakeRuntime()
    monitor = _monitor(service, stream, runtime)

    monitor.start()
    _wait_for(lambda: stream.status().subscribers == 1)
    should_resume = monitor.pause_for_voice_invocation()

    assert should_resume is True
    assert service.wake_status().monitoring is False
    assert stream.status().running is True
    assert stream.status().subscribers == 0

    runtime.reset_called = False
    assert monitor.resume_after_voice_invocation(should_resume).active is True
    assert runtime.reset_called is True
    _wait_for(lambda: stream.status().subscribers == 1)
    monitor.stop()
