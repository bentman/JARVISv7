from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from time import monotonic

import numpy as np
from backend.app.runtimes.wake.base import WakeBase
from backend.app.runtimes.wake.openwakeword_runtime import WAKE_CHUNK_SAMPLES
from backend.app.services.audio_stream import AudioChunk, ResidentAudioStream
from backend.app.services.session_service import SessionService
from backend.app.services.utterance_segmenter import UtteranceSegmenter
from backend.app.services.voice_service import wake_chunk_source
from backend.app.services.wake_status import WAKE_PROVIDER, WakeMonitorStatus

WakeRuntimeFactory = Callable[[], WakeBase]
WakeChunkSource = Callable[[threading.Event], Iterable[np.ndarray]]
InvocationCallback = Callable[[str, np.ndarray | None, int | None, dict[str, object] | None], object]
WAKE_SAMPLE_RATE = 16000
WAKE_COMMAND_SECONDS = 3.0
WAKE_IDLE_REASON = "wake listening"
WAKE_IDLE_REFRESH_SECONDS = 1.0
WAKE_ACTIVATION_WINDOW_CHUNKS = 3
WAKE_ACTIVATION_MIN_HITS = 2
WakeAudioChunk = AudioChunk | np.ndarray


def _runtime_score(runtime: WakeBase) -> float | None:
    return getattr(runtime, "last_score", None)


def _runtime_threshold(runtime: WakeBase) -> float | None:
    return getattr(runtime, "threshold", None)


def _chunk_count(duration_s: float) -> int:
    samples = int(WAKE_SAMPLE_RATE * duration_s)
    return max(1, (samples + WAKE_CHUNK_SAMPLES - 1) // WAKE_CHUNK_SAMPLES)


def _chunks_to_stt_audio(chunks: list[WakeAudioChunk]) -> np.ndarray:
    if not chunks:
        return np.asarray([], dtype=np.float32)
    return np.concatenate([_chunk_to_float32(chunk) for chunk in chunks]).astype(np.float32, copy=False)


@dataclass(slots=True)
class _WakeActivationGate:
    window_chunks: int = WAKE_ACTIVATION_WINDOW_CHUNKS
    min_hits: int = WAKE_ACTIVATION_MIN_HITS
    scores: deque[float] = field(default_factory=deque)

    def update(self, *, detected: bool, score: float | None, threshold: float | None) -> bool:
        if threshold is None:
            return detected

        score_value = float(score if score is not None else (threshold if detected else 0.0))
        self.scores.append(score_value)
        while len(self.scores) > self.window_chunks:
            self.scores.popleft()

        hits = sum(1 for value in self.scores if value >= threshold)
        average_score = sum(self.scores) / float(len(self.scores)) if self.scores else 0.0
        return detected and hits >= self.min_hits and average_score >= threshold

    def reset(self) -> None:
        self.scores.clear()


class WakeMonitorService:
    def __init__(
        self,
        *,
        session_service: SessionService,
        runtime_factory: WakeRuntimeFactory,
        chunk_source: WakeChunkSource = wake_chunk_source,
        invocation_callback: InvocationCallback | None = None,
        resident_stream: ResidentAudioStream | None = None,
        utterance_segmenter: UtteranceSegmenter | None = None,
        provider: str = WAKE_PROVIDER,
    ) -> None:
        self._session_service = session_service
        self._runtime_factory = runtime_factory
        self._chunk_source = chunk_source
        self._invocation_callback = invocation_callback
        self._resident_stream = resident_stream
        self._utterance_segmenter = utterance_segmenter
        self._provider = provider
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._runtime: WakeBase | None = None
        self._discard_runtime_on_exit = False
        self._last_idle_signature: tuple[str, float | None, float | None] | None = None
        self._last_idle_recorded_at: float | None = None

    def status(self) -> WakeMonitorStatus:
        return self._session_service.wake_status()

    def warmup(self) -> None:
        """Eagerly initialize and warm up the wake word runtime."""
        with self._lock:
            if self._runtime is None:
                try:
                    self._runtime = self._runtime_factory()
                    self._runtime.warmup()
                except Exception:
                    pass

    def start(self) -> WakeMonitorStatus:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._session_service.wake_status()
            self._reset_idle_telemetry()
            if self._resident_stream is not None and not self._resident_stream.status().running:
                return self._session_service.record_wake_unavailable(
                    "resident audio stream is stopped; start resident voice stream before wake monitoring"
                )
            try:
                if self._runtime is None:
                    self._runtime = self._runtime_factory()
                runtime = self._runtime
                available = runtime.is_available()
            except Exception as exc:
                return self._session_service.record_wake_error(exc, reason="wake runtime initialization failed; PTT-only fallback is active")
            if not available:
                return self._session_service.record_wake_unavailable()
            if hasattr(runtime, "reset"):
                with suppress(Exception):
                    runtime.reset()
            self._stop_event.clear()
            self._runtime = runtime
            self._discard_runtime_on_exit = False
            self._session_service.start_wake_monitor(provider=self._provider, available=True, reason="wake monitoring active")
            self._thread = threading.Thread(target=self._run, args=(runtime,), name="jarvis-wake-monitor", daemon=True)
            self._thread.start()
            return self._session_service.wake_status()

    def stop(self) -> WakeMonitorStatus:
        with self._lock:
            self._reset_idle_telemetry()
            self._discard_runtime_on_exit = True
            self._stop_event.set()
            thread = self._thread
            if thread is None:
                self._runtime = None
                self._discard_runtime_on_exit = False
                self._stop_event.clear()
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
            if thread.is_alive():
                return self._session_service.stop_wake_monitor()
        return self._session_service.stop_wake_monitor()

    def pause_for_voice_invocation(self) -> bool:
        with self._lock:
            self._reset_idle_telemetry()
            status = self._session_service.wake_status()
            should_resume = status.active or status.monitoring
            self._discard_runtime_on_exit = False
            self._stop_event.set()
            thread = self._thread
            if thread is None:
                self._stop_event.clear()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
            if thread.is_alive():
                if should_resume:
                    self._session_service.pause_wake_monitor()
                return should_resume
        if should_resume:
            self._session_service.pause_wake_monitor()
        return should_resume

    def resume_after_voice_invocation(self, should_resume: bool) -> WakeMonitorStatus:
        if not should_resume:
            return self._session_service.wake_status()
        return self.start()

    def toggle(self) -> WakeMonitorStatus:
        status = self._session_service.wake_status()
        if status.active or status.monitoring:
            return self.stop()
        return self.start()

    def _run(self, runtime: WakeBase) -> None:
        subscriber = None
        activation_gate = _WakeActivationGate()
        try:
            source: Iterator[WakeAudioChunk]
            if self._resident_stream is not None and self._resident_stream.status().running:
                subscriber = self._resident_stream.subscribe()
                source = _resident_wake_chunks(subscriber, self._stop_event)
            else:
                source = iter(self._chunk_source(self._stop_event))
            for chunk in source:
                if self._stop_event.is_set():
                    break
                chunk_audio = _wake_detection_audio(chunk)
                detected = runtime.detect(chunk_audio)
                if activation_gate.update(
                    detected=detected,
                    score=_runtime_score(runtime),
                    threshold=_runtime_threshold(runtime),
                ):
                    self._reset_idle_telemetry()
                    activation_gate.reset()
                    self._session_service.record_wake_detection(
                        last_score=_runtime_score(runtime),
                        threshold=_runtime_threshold(runtime),
                    )
                    if self._invocation_callback is not None:
                        command_audio, capture_diagnostics = self._collect_command_audio(source, initial_chunk=chunk)
                        if command_audio is None:
                            command_audio = np.asarray([], dtype=np.float32)
                        self._invocation_callback(
                            "wake",
                            command_audio,
                            WAKE_SAMPLE_RATE,
                            capture_diagnostics,
                        )
                else:
                    self._record_wake_idle_if_due(runtime)
        except Exception as exc:
            if not self._stop_event.is_set():
                self._reset_idle_telemetry()
                self._session_service.record_wake_error(
                    exc,
                    last_score=_runtime_score(runtime),
                    threshold=_runtime_threshold(runtime),
                )
        finally:
            if subscriber is not None and self._resident_stream is not None:
                self._resident_stream.unsubscribe(subscriber)
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    if self._discard_runtime_on_exit:
                        self._runtime = None
                    self._discard_runtime_on_exit = False
                    self._stop_event.clear()

    def _record_wake_idle_if_due(self, runtime: WakeBase) -> None:
        signature = (WAKE_IDLE_REASON, _runtime_score(runtime), _runtime_threshold(runtime))
        recorded_at = self._last_idle_recorded_at
        now = monotonic()
        if (
            signature == self._last_idle_signature
            and recorded_at is not None
            and now - recorded_at < WAKE_IDLE_REFRESH_SECONDS
        ):
            return
        self._session_service.record_wake_idle(
            WAKE_IDLE_REASON,
            last_score=signature[1],
            threshold=signature[2],
        )
        self._last_idle_signature = signature
        self._last_idle_recorded_at = now

    def _reset_idle_telemetry(self) -> None:
        self._last_idle_signature = None
        self._last_idle_recorded_at = None

    def _collect_command_audio(
        self,
        source: Iterator[WakeAudioChunk],
        *,
        initial_chunk: WakeAudioChunk,
    ) -> tuple[np.ndarray | None, dict[str, object] | None]:
        if self._utterance_segmenter is None:
            return _chunks_to_stt_audio([initial_chunk, *self._collect_post_wake_chunks(source)]), None
        segment = self._utterance_segmenter.capture(_wake_audio_chunks(_prepend_chunk(initial_chunk, source)))
        diagnostics: dict[str, object] = dict(segment.diagnostics.as_dict())
        if not segment.speech_started or segment.audio.size == 0:
            return None, diagnostics
        return segment.audio, diagnostics

    def _collect_post_wake_chunks(self, source: Iterator[WakeAudioChunk]) -> list[WakeAudioChunk]:
        chunks: list[WakeAudioChunk] = []
        for _ in range(_chunk_count(WAKE_COMMAND_SECONDS)):
            if self._stop_event.is_set():
                break
            try:
                chunk = next(source)
            except StopIteration:
                break
            chunks.append(chunk)
        return chunks


def _prepend_chunk(first: WakeAudioChunk, source: Iterator[WakeAudioChunk]) -> Iterator[WakeAudioChunk]:
    yield first
    yield from source


def _resident_wake_chunks(subscriber, stop_event: threading.Event) -> Iterator[AudioChunk]:
    while not stop_event.is_set():
        try:
            chunk = subscriber.get(timeout=0.1)
        except Exception:
            continue
        yield chunk


def _wake_audio_chunks(source: Iterator[WakeAudioChunk]) -> Iterator[AudioChunk]:
    for sequence, chunk in enumerate(source, start=1):
        if isinstance(chunk, AudioChunk):
            yield chunk
            continue
        pcm16 = np.asarray(chunk, dtype=np.int16).reshape(-1)
        samples = pcm16.astype(np.float32) / 32768.0
        yield AudioChunk(
            samples=samples,
            sample_rate=WAKE_SAMPLE_RATE,
            sequence=sequence,
            captured_at=0.0,
            pcm16=pcm16,
        )


def _wake_detection_audio(chunk: WakeAudioChunk) -> np.ndarray:
    if isinstance(chunk, AudioChunk) and chunk.pcm16 is not None:
        return chunk.pcm16
    if isinstance(chunk, AudioChunk):
        return _float_to_int16(chunk.samples)
    return np.asarray(chunk, dtype=np.int16).reshape(-1)


def _chunk_to_float32(chunk: WakeAudioChunk) -> np.ndarray:
    if isinstance(chunk, AudioChunk):
        return chunk.samples
    audio = np.asarray(chunk).reshape(-1)
    if np.issubdtype(audio.dtype, np.integer):
        return audio.astype(np.float32) / 32768.0
    return audio.astype(np.float32, copy=False)


def _float_to_int16(samples: np.ndarray) -> np.ndarray:
    audio = np.asarray(samples).reshape(-1)
    if np.issubdtype(audio.dtype, np.integer):
        return audio.astype(np.int16, copy=False)
    clipped = np.clip(audio.astype(np.float32, copy=False), -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16)
