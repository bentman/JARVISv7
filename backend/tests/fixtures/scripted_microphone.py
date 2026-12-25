"""Recorded speech that arrives in real time where the microphone would be."""

from __future__ import annotations

import queue
import threading
import time
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np

_CHUNK_SAMPLES = 1280
_SAMPLE_RATE = 16000


class ScriptedMicrophone:
    """A `ResidentAudioStream` chunk source: silence, until a recording is spoken into it."""

    def __init__(self) -> None:
        self._chunks: queue.Queue[np.ndarray] = queue.Queue()

    def speak(self, *recordings: str) -> None:
        for name in recordings:
            samples = _read_recording(name)
            padded = np.concatenate([samples, np.zeros(-samples.size % _CHUNK_SAMPLES, dtype=np.float32)])
            for chunk in padded.reshape(-1, _CHUNK_SAMPLES):
                self._chunks.put(chunk)

    def __call__(self, stop_event: threading.Event) -> Iterator[np.ndarray]:
        due = time.monotonic()
        while not stop_event.is_set():
            due += _CHUNK_SAMPLES / _SAMPLE_RATE
            time.sleep(max(0.0, due - time.monotonic()))
            try:
                yield self._chunks.get_nowait()
            except queue.Empty:
                yield np.zeros(_CHUNK_SAMPLES, dtype=np.float32)


def _read_recording(name: str) -> np.ndarray:
    with wave.open(str(Path(__file__).with_name(name)), "rb") as recording:
        layout = (recording.getnchannels(), recording.getsampwidth(), recording.getframerate())
        if layout != (1, 2, _SAMPLE_RATE):
            raise ValueError(f"{name} must be mono 16-bit PCM at {_SAMPLE_RATE} Hz")
        frames = recording.readframes(recording.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
