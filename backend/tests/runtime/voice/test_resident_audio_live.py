"""Voice conversations on this host's own wake, speech, and language models, without a person."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.app.personality.loader import load_default_personality
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.runtimes.stt.barge_in import BargeInDetector
from backend.app.runtimes.stt.stt_runtime import select_stt_runtime
from backend.app.runtimes.tts.tts_runtime import select_tts_runtime
from backend.app.runtimes.vad import EnergyVADRuntime
from backend.app.runtimes.wake.wake_runtime import select_wake_runtime
from backend.app.services.audio_stream import ResidentAudioStream
from backend.app.services.resident_voice_invocation import (
    ResidentVoiceInvocationService,
    default_utterance_segmenter,
    resident_interruption_chunks,
)
from backend.app.services.session_service import SessionService
from backend.app.services.utterance_segmenter import (
    WAKE_COMMAND_SILENCE_END_S,
    WAKE_COMMAND_TRAILING_PAD_S,
)
from backend.app.services.wake_monitor import WakeMonitorService
from backend.tests.conftest import SKIP_UNLESS_LIVE
from backend.tests.fixtures.scripted_microphone import ScriptedMicrophone

pytestmark = [
    pytest.mark.live,
    pytest.mark.turn,
    pytest.mark.stt,
    pytest.mark.tts,
    pytest.mark.requires_llama_cpp,
    pytest.mark.skipif(SKIP_UNLESS_LIVE, reason="JARVISV7_LIVE_TESTS not set"),
]


@dataclass(frozen=True)
class Conversation:
    microphone: ScriptedMicrophone
    session: SessionService
    voice: ResidentVoiceInvocationService
    wake: WakeMonitorService

    def heard(self, source: str) -> str:
        """What JARVIS understood, once it has answered a request that arrived this way."""
        self.wait_until(lambda: self.session.status().invocation_source == source, f"no {source} request")
        self.wait_until(lambda: self.session.status().state in {"IDLE", "FAILED"}, "the reply did not finish")
        status = self.session.status()
        assert status.failure_reason is None
        assert status.last_response
        return str(status.last_transcript).lower()

    def wait_until(self, reached: Callable[[], bool], reason: str) -> None:
        deadline = time.monotonic() + 60.0
        while not reached():
            assert time.monotonic() < deadline, f"{reason}: {self.session.status()}"
            time.sleep(0.02)


@pytest.fixture(scope="module")
def models(live_llama_cpp_sidecar, profiler_fixture, preflight_fixture) -> SimpleNamespace:
    resolution = live_llama_cpp_sidecar.resolution
    stt = select_stt_runtime(preflight_fixture, profiler_fixture.profile)
    tts = select_tts_runtime(preflight_fixture, profiler_fixture.profile)
    for runtime in (stt, tts):
        assert runtime.is_available()
        runtime.warmup()
    llm = LlamaCppLLM(
        base_url=resolution.base_url,
        model=resolution.server_model,
        generation_defaults=resolution.generation_defaults,
        sidecar_status=live_llama_cpp_sidecar.service.status,
    )
    return SimpleNamespace(
        stt=stt, tts=tts, llm=llm,
        wake=lambda: select_wake_runtime(preflight_fixture, profiler_fixture.profile),
    )


@pytest.fixture
def conversation(models: SimpleNamespace, tmp_path) -> Iterator[Conversation]:
    microphone = ScriptedMicrophone()
    stream = ResidentAudioStream(chunk_source_factory=microphone)
    stream.start()

    def engine(manager: SessionManager) -> TurnEngine:
        return TurnEngine(
            stt=models.stt,
            tts=models.tts,
            llm=models.llm,
            personality=load_default_personality(),
            session_manager=manager,
            barge_in_detector=BargeInDetector(vad=EnergyVADRuntime(), min_speech_s=0.2, min_speech_chunks=2),
            interruption_audio_chunks=resident_interruption_chunks(stream),
        )

    manager = SessionManager(turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")
    session = SessionService(session_manager=manager, engine=engine(manager), engine_factory=engine)
    segmenter = default_utterance_segmenter()
    voice = ResidentVoiceInvocationService(
        session_service=session,
        engine_provider=session.engine,
        resident_stream=stream,
        utterance_segmenter=segmenter,
    )
    wake = WakeMonitorService(
        session_service=session,
        runtime_factory=models.wake,
        invocation_callback=voice.enqueue,
        resident_stream=stream,
        utterance_segmenter=replace(
            segmenter, silence_end_s=WAKE_COMMAND_SILENCE_END_S, trailing_pad_s=WAKE_COMMAND_TRAILING_PAD_S
        ),
    )
    voice.set_invocation_hooks(
        before_invocation=wake.pause_for_voice_invocation,
        after_invocation=wake.resume_after_voice_invocation,
    )
    try:
        yield Conversation(microphone, session, voice, wake)
    finally:
        wake.stop()
        stream.stop()


def test_a_push_to_talk_request_is_heard_and_answered(conversation: Conversation) -> None:
    conversation.microphone.speak("hello_world.wav")
    conversation.voice.ptt()

    assert "hello" in conversation.heard("ptt")


@pytest.mark.wake
def test_the_wake_word_opens_a_request(conversation: Conversation) -> None:
    conversation.voice.set_mode("ptt+wake")
    assert conversation.wake.start().available

    conversation.microphone.speak("hey_jarvis_ref.wav", "hello_world.wav")

    assert "hello" in conversation.heard("wake")


def test_hands_free_hears_a_follow_up_without_another_invocation(conversation: Conversation) -> None:
    conversation.voice.set_mode("hands-free")
    conversation.microphone.speak("hello_world.wav")
    conversation.voice.ptt()
    conversation.wait_until(lambda: conversation.voice.follow_up_status().listening, "no follow-up listening")

    conversation.microphone.speak("hello_world.wav")

    assert "hello" in conversation.heard("hands_free")


def test_speaking_over_a_reply_stops_it_and_every_word_is_heard(conversation: Conversation) -> None:
    conversation.voice.set_mode("hands-free")
    conversation.microphone.speak("tell_me_a_story.wav")
    conversation.voice.ptt()
    conversation.wait_until(lambda: conversation.session.status().state == "SPEAKING", "no spoken reply")

    conversation.microphone.speak("hello_world.wav")

    assert "hello world" in conversation.heard("barge_in")
