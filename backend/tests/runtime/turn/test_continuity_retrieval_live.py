from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from backend.app.actions.catalog import CapabilityObservation
from backend.app.artifacts import storage
from backend.app.artifacts.storage import read_turn_artifact
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.engine import TurnEngine, TurnResult
from backend.app.conversation.session_manager import SessionManager
from backend.app.conversation.states import ConversationState
from backend.app.memory.index import ConversationIndex
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.tts.tts_runtime import NullTTSRuntime
from backend.app.services.capability_service import CapabilityService, build_capability_handlers
from backend.tests.conftest import (
    LLAMA_CPP_READY_PROMPT,
    SKIP_UNLESS_LIVE,
    assert_llama_cpp_ready_contract,
)

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "hello_world.wav"


class UnusedSTT(STTBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=Path("unused"))

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        raise AssertionError("text turn must not call STT")

    def is_available(self) -> bool:
        return False


def _load_mono_pcm16_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav_file:
        raw_audio = wav_file.readframes(wav_file.getnframes())
        sample_rate = wav_file.getframerate()
        channels = wav_file.getnchannels()
        sample_width = wav_file.getsampwidth()
    if channels != 1 or sample_width != 2:
        raise ValueError("expected mono 16-bit PCM WAV fixture")
    return np.frombuffer(raw_audio, dtype="<i2").astype(np.float32) / 32768.0, sample_rate


def _live_llama_cpp_runtime(live_llama_cpp_sidecar, max_tokens: int = 24) -> LlamaCppLLM:
    resolution = live_llama_cpp_sidecar.resolution
    generation_defaults = {
        **resolution.generation_defaults,
        "max_tokens": max_tokens,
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


def _text_engine(llm: LlamaCppLLM, *, session_manager: SessionManager | None = None) -> TurnEngine:
    return TurnEngine(
        stt=UnusedSTT(),
        tts=NullTTSRuntime(reason="not used by text turn"),
        llm=llm,
        session_manager=session_manager,
    )


def _engine(tmp_path: Path, preflight, profile, llm: LlamaCppLLM) -> tuple[TurnEngine, SessionManager]:
    session_manager = SessionManager(
        session_id="runtime-multiturn-session",
        turns_base_dir=tmp_path / "turns",
        sessions_base_dir=tmp_path / "sessions",
    )
    from backend.app.runtimes.stt.stt_runtime import select_stt_runtime
    stt = select_stt_runtime(preflight, profile)
    engine = TurnEngine(
        stt=stt,
        tts=NullTTSRuntime(reason="continuity test uses explicit TTS degradation"),
        llm=llm,
        session_manager=session_manager,
    )
    return engine, session_manager


def _run_two_spoken_turns(
    tmp_path: Path, preflight, profile, llm: LlamaCppLLM
) -> tuple[TurnResult, TurnResult, SessionManager]:
    engine, session_manager = _engine(tmp_path, preflight, profile, llm)
    audio, sample_rate = _load_mono_pcm16_wav(FIXTURE_PATH)
    first = engine.run_voice_turn(audio, sample_rate)

    second_audio_path = FIXTURE_PATH.parent / "hey_jarvis.wav"
    second_audio, second_sample_rate = _load_mono_pcm16_wav(second_audio_path)
    second = engine.run_voice_turn(second_audio, second_sample_rate)

    return first, second, session_manager


def _assert_completed_degraded_voice_turn(result: TurnResult, expected_substring: str = "hello") -> None:
    assert result.final_state == ConversationState.IDLE
    assert result.failure_reason is None
    assert result.transcript is not None
    assert expected_substring in result.transcript.lower()
    assert result.response_text is not None
    assert result.response_text.strip()
    assert result.tts_degraded is True
    assert result.tts_degraded_reason == "TTS runtime is unavailable"


@pytest.mark.live
@pytest.mark.turn
@pytest.mark.llm
@pytest.mark.requires_llama_cpp
@pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set")
def test_text_turn_latest_request_beats_prior_turn_with_continuity(live_llama_cpp_sidecar, tmp_path: Path):
    runtime = _live_llama_cpp_runtime(live_llama_cpp_sidecar)
    manager = SessionManager(
        session_id="live-llama-cpp-stale-guard",
        turns_base_dir=tmp_path / "turns",
        sessions_base_dir=tmp_path / "sessions",
    )
    engine = _text_engine(runtime, session_manager=manager)

    first = engine.run_text_turn("Answer with exactly one word: blue")
    second = engine.run_text_turn(LLAMA_CPP_READY_PROMPT)

    assert first.final_state == ConversationState.IDLE
    assert first.failure_reason is None
    assert second.final_state == ConversationState.IDLE
    assert second.response_text is not None
    assert second.failure_reason is None
    assert_llama_cpp_ready_contract(second.response_text, runtime=runtime)


@pytest.mark.live
@pytest.mark.turn
@pytest.mark.stt
@pytest.mark.tts
@pytest.mark.requires_llama_cpp
@pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set")
def test_two_spoken_turns_in_one_session_write_artifacts_and_share_history(
    preflight_fixture, profiler_fixture, live_llama_cpp_sidecar, tmp_path: Path
):
    first, second, session_manager = _run_two_spoken_turns(
        tmp_path,
        preflight_fixture,
        profiler_fixture.profile,
        _live_llama_cpp_runtime(live_llama_cpp_sidecar),
    )

    _assert_completed_degraded_voice_turn(first, "hello")
    _assert_completed_degraded_voice_turn(second, "jarvis")
    assert len(session_manager.turn_artifacts) == 2
    assert (tmp_path / "turns" / session_manager.session_id / f"{first.turn_id}.json").exists()
    assert (tmp_path / "turns" / session_manager.session_id / f"{second.turn_id}.json").exists()
    assert not (Path("data") / "turns" / session_manager.session_id).exists()
    second_artifact = read_turn_artifact(session_manager.session_id, second.turn_id, tmp_path / "turns")
    assert second_artifact is not None
    assert second_artifact.final_prompt_text is not None
    assert f"user: {first.transcript}" in second_artifact.final_prompt_text
    assert f"assistant: {first.response_text}" in second_artifact.final_prompt_text


@pytest.mark.live
@pytest.mark.turn
@pytest.mark.llm
@pytest.mark.requires_llama_cpp
@pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set")
def test_the_model_answers_from_an_earlier_conversation(live_llama_cpp_sidecar, tmp_path: Path):
    turns = tmp_path / "turns"
    storage.write_turn_artifact(TurnArtifact(
        turn_id="old", session_id="garden", input_modality="text", final_state="IDLE",
        transcript="Remember that my tomato plants are a variety called Brandywine.", response_text="I will.",
    ), turns)
    capabilities = CapabilityService(
        observe=lambda: CapabilityObservation(conversation_index_present=True),
        handlers=build_capability_handlers(conversation_index=ConversationIndex(turns, tmp_path / "index.sqlite")),
    )
    runtime = _live_llama_cpp_runtime(live_llama_cpp_sidecar, max_tokens=256)
    manager = SessionManager(session_id="now", turns_base_dir=turns, sessions_base_dir=tmp_path / "sessions")
    engine = TurnEngine(
        stt=UnusedSTT(), tts=NullTTSRuntime(reason="not used"), llm=runtime,
        session_manager=manager, capability_service=capabilities,
    )

    result = engine.run_text_turn("What variety of tomatoes did I tell you I was growing?")

    assert result.failure_reason is None
    assert manager.turn_artifacts[0].tools_invoked == ["memory-search"], result.response_text
    assert "brandywine" in (result.response_text or "").lower()
