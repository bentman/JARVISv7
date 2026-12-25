from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.states import ConversationState
from backend.app.personality.loader import load_default_personality
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.runtimes.llm.ollama_runtime import OllamaLLM
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.stt.onnx_whisper_runtime import OnnxWhisperRuntime
from backend.app.runtimes.tts.tts_runtime import NullTTSRuntime
from backend.tests.conftest import (
    LLAMA_CPP_READY_PROMPT,
    SKIP_UNLESS_LIVE,
    SKIP_UNLESS_OLLAMA,
    assert_llama_cpp_ready_contract,
    ollama_base_url,
)

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "hello_world.wav"


class UnusedSTT(STTBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        raise AssertionError("text turn must not call STT")

    def is_available(self) -> bool:
        return False


@dataclass(frozen=True)
class OllamaTurnCase:
    mode: str


def _load_mono_pcm16_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav_file:
        raw_audio = wav_file.readframes(wav_file.getnframes())
        sample_rate = wav_file.getframerate()
        channels = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
    if channels != 1 or sample_width != 2:
        raise ValueError("expected mono 16-bit PCM WAV fixture")
    return np.frombuffer(raw_audio, dtype="<i2").astype(np.float32) / 32768.0, sample_rate


def _live_llama_cpp_runtime(live_llama_cpp_sidecar) -> LlamaCppLLM:
    resolution = live_llama_cpp_sidecar.resolution
    generation_defaults = {
        **resolution.generation_defaults,
        "max_tokens": 24,
        "temperature": 0,
    }
    runtime = LlamaCppLLM(
        base_url=resolution.base_url,
        model=resolution.server_model,
        sidecar_status=live_llama_cpp_sidecar.service.status,
        generation_defaults=generation_defaults,
        route=resolution.route,
        serve_profile_id=resolution.serve_profile_id,
        accelerator=resolution.accelerator,
        selected_reason=resolution.selected_reason,
    )
    assert runtime.is_available(), runtime.reason
    return runtime


def _text_engine(llm: LlamaCppLLM) -> TurnEngine:
    return TurnEngine(
        stt=UnusedSTT(),
        tts=NullTTSRuntime(reason="not used by text turn"),
        llm=llm,
        personality=load_default_personality(),
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(OllamaTurnCase(mode="text"), id="text"),
        pytest.param(OllamaTurnCase(mode="voice"), marks=pytest.mark.stt, id="voice"),
    ],
)
@pytest.mark.live
@pytest.mark.turn
@pytest.mark.requires_ollama
@pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set")
@pytest.mark.skipif(SKIP_UNLESS_OLLAMA, reason="OLLAMA_BASE_URL not set")
def test_ollama_turn_returns_response(case: OllamaTurnCase):
    llm = OllamaLLM(base_url=ollama_base_url())
    if case.mode == "text":
        engine = TurnEngine(
            stt=UnusedSTT(),
            tts=NullTTSRuntime(reason="text turn does not use TTS"),
            llm=llm,
            personality=load_default_personality(),
        )
        result = engine.run_text_turn("Reply with exactly: ready")

        assert result.final_state == ConversationState.IDLE
        assert result.response_text is not None
        assert result.response_text.strip()
        assert result.failure_reason is None
        return

    engine = TurnEngine(
        stt=OnnxWhisperRuntime(device="cpu"),
        tts=NullTTSRuntime(reason="text turn does not use TTS"),
        llm=llm,
        personality=load_default_personality(),
    )
    audio, sample_rate = _load_mono_pcm16_wav(FIXTURE_PATH)

    result = engine.run_voice_turn(audio, sample_rate)

    assert result.final_state == ConversationState.IDLE
    assert result.transcript is not None
    assert "hello" in result.transcript.lower()
    assert result.response_text is not None
    assert result.response_text.strip()
    assert result.failure_reason is None
    assert result.tts_degraded is True
    assert result.tts_degraded_reason == "TTS runtime is unavailable"


@pytest.mark.live
@pytest.mark.turn
@pytest.mark.llm
@pytest.mark.requires_llama_cpp
@pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set")
def test_text_turn_returns_deterministic_response_via_llama_cpp(live_llama_cpp_sidecar):
    runtime = _live_llama_cpp_runtime(live_llama_cpp_sidecar)
    engine = _text_engine(runtime)

    result = engine.run_text_turn(LLAMA_CPP_READY_PROMPT)

    assert result.final_state == ConversationState.IDLE
    assert result.response_text is not None
    assert result.failure_reason is None
    assert runtime.model == live_llama_cpp_sidecar.resolution.server_model
    assert runtime.serve_profile_id == live_llama_cpp_sidecar.resolution.serve_profile_id
    assert runtime.accelerator == live_llama_cpp_sidecar.resolution.accelerator
    assert_llama_cpp_ready_contract(result.response_text, runtime=runtime)
