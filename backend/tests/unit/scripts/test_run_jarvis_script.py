from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backend.app.routing.runtime_selector import SelectionTrace
from backend.app.runtimes.llm.base import LLMBase
from backend.app.services.startup_context import StartupContext
from backend.app.services.voice_service import AudioCaptureError
from scripts import run_jarvis


class _STT:
    device = "cpu"

    def is_available(self) -> bool:
        return True

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return f"heard {audio.size} samples at {sample_rate}"


class _TTS:
    device = "cpu"

    def is_available(self) -> bool:
        return False


class _LLM(LLMBase):
    device = "cpu"
    reason = "server refused the connection"
    available = True
    answers = True

    def runtime_name(self) -> str:
        return "small-llm"

    def is_available(self) -> bool:
        return self.available

    def generate(self, prompt: str, **kwargs: object) -> str:
        if not self.answers:
            raise RuntimeError("the model stopped")
        return "a short answer"


class _Sidecar:
    stopped = 0

    def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def llm() -> _LLM:
    return _LLM()


@pytest.fixture
def sidecar(context: StartupContext, llm: _LLM, monkeypatch: pytest.MonkeyPatch) -> _Sidecar:
    """Runs the real turn engine with stand-ins only for the microphone, speech, and the language model."""
    server = _Sidecar()
    trace = SelectionTrace("small-llm", "selected", model_id="small-model")

    def prepare(profile: object, preflight: object, *, flags: object) -> SimpleNamespace:
        assert (profile, preflight, flags) == (context.profile, context.preflight, context.report.flags)
        return SimpleNamespace(runtime=llm, sidecar=server, trace=trace)

    monkeypatch.setattr(run_jarvis, "load_startup_context", lambda: context)
    monkeypatch.setattr(run_jarvis, "select_stt_runtime", lambda preflight, profile: _STT())
    monkeypatch.setattr(run_jarvis, "select_tts_runtime", lambda preflight, profile: _TTS())
    monkeypatch.setattr(run_jarvis, "prepare_llm_providers", prepare)
    monkeypatch.setattr(run_jarvis.voice_service, "capture_audio", lambda duration_s: (np.zeros(160), 16000))
    return server


@pytest.mark.parametrize("option", ["--dry-run", "--profile"])
def test_the_startup_plan_is_shown_without_starting_anything(
    context: StartupContext, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    monkeypatch.setattr(run_jarvis, "load_startup_context", lambda: context)
    monkeypatch.setattr(run_jarvis, "prepare_llm_providers", lambda *args, **kwargs: pytest.fail("a model was started"))

    assert run_jarvis.main([option]) == 0

    output = capsys.readouterr().out
    assert output.startswith("[fingerprint]")
    for part in ("profile_id=profile-test", "supports_local_stt=True", "extra hw-cpu-base", "preflight tokens=1"):
        assert part in output
    for family in ("stt", "tts", "llm", "wake"):
        assert f"readiness {family} " in output


def test_text_turns_are_answered_traced_and_the_model_server_stopped(
    sidecar: _Sidecar, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run_jarvis.main(["--text-only", "--turns", "2", "--trace-to", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "llm_selected runtime=small-llm" in output
    assert output.count("final_state=IDLE") == output.count("response_text=a short answer") == 2
    traces = [path.read_text(encoding="utf-8") for path in tmp_path.glob("*/*.txt")]
    assert len(traces) == 2
    assert all("response_text=a short answer" in trace for trace in traces)
    assert sidecar.stopped == 1


def test_a_voice_turn_goes_from_the_microphone_to_an_answer(
    sidecar: _Sidecar, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run_jarvis.main(["--voice-only", "--trace-to", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "transcript=heard 160 samples at 16000" in output
    assert "response_text=a short answer" in output
    assert "TTS_UNAVAILABLE" in output
    assert len(list(tmp_path.glob("*/*.txt"))) == 1
    assert sidecar.stopped == 1


@pytest.mark.parametrize(
    ("mode", "broken", "message", "started"),
    [
        ("--voice-only", "speech", "STT_UNAVAILABLE speech model missing", 0),
        ("--voice-only", "microphone", "AUDIO_DEVICE_ERROR no microphone", 1),
        ("--voice-only", "model", "LLM_UNAVAILABLE server refused the connection", 1),
        ("--text-only", "model", "LLM_UNAVAILABLE server refused the connection", 1),
        ("--voice-only", "hearing", "STT_UNAVAILABLE hearing stopped", 1),
        ("--voice-only", "answer", "LLM_UNAVAILABLE the model stopped", 1),
        ("--voice-only", "speaking", "TTS_UNAVAILABLE speaking stopped", 1),
        ("--text-only", "answer", "LLM_UNAVAILABLE the model stopped", 1),
        ("--text-only", "hardware check", "READINESS_UNVERIFIED onnxruntime: import failed", 0),
    ],
)
def test_a_failure_is_named_and_the_model_server_stopped(
    context: StartupContext,
    sidecar: _Sidecar,
    llm: _LLM,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    broken: str,
    message: str,
    started: int,
) -> None:
    def no_microphone(duration_s: float) -> None:
        raise AudioCaptureError("no microphone")

    def stop(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(f"{broken} stopped")

    if broken == "speech":
        context.readiness["stt"] = ("cpu", False, "speech model missing")
    elif broken == "microphone":
        monkeypatch.setattr(run_jarvis.voice_service, "capture_audio", no_microphone)
    elif broken == "hearing":
        monkeypatch.setattr(_STT, "transcribe", stop)
    elif broken == "speaking":
        monkeypatch.setattr(_TTS, "is_available", lambda self: True)
        monkeypatch.setattr(_TTS, "synthesize", stop, raising=False)
    elif broken == "model":
        llm.available = False
    elif broken == "answer":
        llm.answers = False
    else:
        context.preflight.probe_errors["onnxruntime"] = "import failed"

    assert run_jarvis.main([mode]) == 1
    assert message in capsys.readouterr().out
    assert sidecar.stopped == started
