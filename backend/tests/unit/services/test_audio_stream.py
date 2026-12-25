from __future__ import annotations

import threading
import time

import numpy as np
from backend.app.services.audio_stream import ResidentAudioStream


def _wait_for(predicate, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not reached")


def test_stream_opens_the_microphone_once_until_it_is_stopped() -> None:
    opened: list[threading.Event] = []

    def source(stop_event: threading.Event):
        opened.append(stop_event)
        yield np.zeros(4, dtype=np.float32)
        stop_event.wait()

    stream = ResidentAudioStream(sample_rate=16000, chunk_samples=4, chunk_source_factory=source)

    assert stream.start().running is True
    _wait_for(lambda: stream.status().sequence == 1)
    assert stream.start().running is True
    assert len(opened) == 1

    assert stream.stop().running is False
    assert stream.stop().running is False


def test_stream_publishes_canonical_float32_and_cached_pcm16_once() -> None:
    stream = ResidentAudioStream(sample_rate=16000, chunk_samples=4)
    source = np.array([[-1.2, -0.5], [0.25, 1.2]], dtype=np.float64).T

    chunk = stream.publish_for_test(source)

    assert chunk.samples.dtype == np.float32
    assert chunk.samples.flags.c_contiguous is True
    assert np.shares_memory(chunk.samples, source) is False
    assert np.array_equal(chunk.samples, np.array([-1.2, 0.25, -0.5, 1.2], dtype=np.float32))
    assert chunk.pcm16 is not None
    assert chunk.pcm16.dtype == np.int16
    assert chunk.pcm16.flags.c_contiguous is True
    assert np.array_equal(chunk.pcm16, np.array([-32767, 8191, -16383, 32767], dtype=np.int16))


def test_stream_buffer_replay_keeps_newest_chunks_when_subscriber_queue_is_smaller() -> None:
    stream = ResidentAudioStream(buffer_chunks=4, subscriber_queue_size=2)

    for sequence_value in range(1, 5):
        stream.publish_for_test(np.array([sequence_value], dtype=np.float32))

    replay = stream.subscribe(include_buffer=True)

    assert [replay.get_nowait().sequence, replay.get_nowait().sequence] == [3, 4]
    assert stream.status().dropped_chunks == 0


def test_stream_counts_dropped_chunks_for_full_subscriber_queue() -> None:
    stream = ResidentAudioStream(subscriber_queue_size=1)
    subscriber = stream.subscribe()

    stream.publish_for_test(np.array([1], dtype=np.float32))
    stream.publish_for_test(np.array([2], dtype=np.float32))

    assert subscriber.get_nowait().sequence == 1
    assert stream.status().dropped_chunks == 1


def test_stream_records_source_errors() -> None:
    def source(_stop_event: threading.Event):
        raise RuntimeError("input failed")
        yield np.array([], dtype=np.float32)

    stream = ResidentAudioStream(chunk_source_factory=source)
    stream.start()

    _wait_for(lambda: stream.status().last_error == "input failed")
    status = stream.stop()

    assert status.last_error == "input failed"
