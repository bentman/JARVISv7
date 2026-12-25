from __future__ import annotations

import signal
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backend.app.actions.catalog import CapabilityObservation
from backend.app.api import app as app_module
from backend.app.api.app import ApiState, bind_session, create_app
from backend.app.api.routes import config as config_route
from backend.app.api.routes import daemon as daemon_route
from backend.app.api.service_status import ServiceStatus
from backend.app.artifacts.turn_artifact import TurnArtifact
from backend.app.conversation.session_manager import SessionManager
from backend.app.core.capabilities import CapabilityFlags, FullCapabilityReport, HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.memory.episodic import EpisodicMemory
from backend.app.memory.semantic import SemanticMemory
from backend.app.personality import loader
from backend.app.personality.loader import load_default_personality
from backend.app.routing.runtime_selector import SelectionTrace
from backend.app.runtimes.llm.base import LLMBase
from backend.app.services.audio_stream import ResidentAudioStream
from backend.app.services.capability_service import CapabilityService
from backend.app.services.daemon_registry import DaemonRegistry
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.resident_voice_invocation import (
    ResidentVoiceInvocationService,
    default_utterance_segmenter,
)
from backend.app.services.search_service import SearchService
from backend.app.services.session_service import SessionService
from backend.app.services.startup_context import StartupContext
from backend.app.services.wake_monitor import WakeMonitorService
from fastapi.testclient import TestClient

READY = {
    "stt": ("cpu", True, "stt ready"),
    "tts": ("cpu", True, "tts ready"),
    "llm": ("cpu", True, "llm ready"),
    "wake": ("cpu", True, "wake ready"),
}
PROFILE = HardwareProfile(os_name="windows", arch="amd64", profile_id="profile-test")
SERVICES = {
    "redis": ServiceStatus(reachable=True, reason="reachable", endpoint="127.0.0.1:6379"),
    "searxng": ServiceStatus(reachable=False, reason="not configured"),
}


class _STT:
    device = "cpu"

    def warmup(self) -> None:
        pass

    def runtime_name(self) -> str:
        return "small-stt"

    def is_available(self) -> bool:
        return True

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return "hello voice"


class _TTS:
    device = "cpu"

    def warmup(self) -> None:
        pass

    def runtime_name(self) -> str:
        return "small-tts"

    def is_available(self) -> bool:
        return False


class _LLM(LLMBase):
    def __init__(self, name: str = "small-llm", available: bool = True, **details: object) -> None:
        self.name = name
        self.available = available
        for key, value in details.items():
            setattr(self, key, value)

    def runtime_name(self) -> str:
        return self.name

    def is_available(self) -> bool:
        return self.available

    def generate(self, prompt: str, **kwargs: object) -> str:
        return "a short answer"


class _WakeRuntime:
    last_score = 0.0
    threshold = 0.5

    def is_available(self) -> bool:
        return True

    def detect(self, audio_chunk: np.ndarray) -> bool:
        return False


class _Sidecar:
    stopped = 0

    def stop(self) -> None:
        self.stopped += 1


def _quiet_room(stop_event) -> Iterator[np.ndarray]:
    while not stop_event.is_set():
        time.sleep(0.01)
        yield np.zeros(4)


@pytest.fixture
def mic() -> Iterator[ResidentAudioStream]:
    stream = ResidentAudioStream(chunk_source_factory=_quiet_room)
    yield stream
    stream.stop()


@pytest.fixture
def new_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], SessionManager]:
    build = partial(SessionManager, turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")
    monkeypatch.setattr("backend.app.services.session_service.SessionManager", build)
    monkeypatch.setattr("backend.app.api.routes.readiness.collect_service_statuses", lambda: SERVICES)
    return build


@pytest.fixture
def state(new_session: Callable[[], SessionManager], mic: ResidentAudioStream) -> ApiState:
    """The app's state with small stand-ins only for the speech, wake, and language models."""
    manager = new_session()
    state = ApiState(
        report=FullCapabilityReport(profile=PROFILE, flags=CapabilityFlags()),
        profile=PROFILE,
        extras=["hw-cpu-base"],
        preflight=PreflightResult(tokens=["import:onnxruntime"], dll_discovery_log=[], probe_errors={}),
        readiness=dict(READY),
        personality=load_default_personality(),
        stt=_STT(),  # type: ignore[arg-type]
        tts=_TTS(),  # type: ignore[arg-type]
        llm=_LLM(),
        session_manager=manager,
        engine=None,  # type: ignore[arg-type]
        session_service=None,  # type: ignore[arg-type]
        wake_monitor=None,  # type: ignore[arg-type]
        cache_manager=None,  # type: ignore[arg-type]
        resident_audio_stream=mic,
        utterance_segmenter=default_utterance_segmenter(),
        capability_service=CapabilityService(
            observe=lambda: CapabilityObservation(
                operator_config_present=True,
                operator_config_keys=tuple(spec.key for spec in config_route.OPERATOR_FIELD_SPECS),
            )
        ),
    )
    state.session_service = SessionService(
        session_manager=manager,
        engine=bind_session(state, manager),
        engine_factory=lambda new_manager: bind_session(state, new_manager),
    )
    state.resident_voice = ResidentVoiceInvocationService(
        session_service=state.session_service,
        engine_provider=state.session_service.engine,
        audio_capture=lambda: (np.ones(8, dtype=np.float32), 16000),
    )
    state.wake_monitor = WakeMonitorService(
        session_service=state.session_service,
        runtime_factory=lambda: _WakeRuntime(),  # type: ignore[arg-type, return-value]
        resident_stream=mic,
        utterance_segmenter=default_utterance_segmenter(),
        invocation_callback=state.resident_voice.enqueue,
    )
    state.resident_voice.set_invocation_hooks(
        before_invocation=state.wake_monitor.pause_for_voice_invocation,
        after_invocation=state.wake_monitor.resume_after_voice_invocation,
    )
    return state


@pytest.fixture
def client(state: ApiState) -> TestClient:
    return TestClient(create_app(state))


def test_the_app_starts_answers_and_shuts_down_cleanly(
    tmp_path: Path, new_session: Callable[[], SessionManager], mic: ResidentAudioStream, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = FullCapabilityReport(profile=PROFILE, flags=CapabilityFlags())
    sidecar = _Sidecar()
    memory = SemanticMemory(tmp_path / "memory.sqlite")
    stand_ins = {
        "load_startup_context": lambda: StartupContext(
            report=report, profile=PROFILE, extras=[], readiness=dict(READY),
            preflight=PreflightResult(tokens=[], dll_discovery_log=[], probe_errors={}),
        ),
        "select_stt_runtime": lambda preflight, profile: _STT(),
        "select_tts_runtime": lambda preflight, profile: _TTS(),
        "select_wake_runtime": lambda preflight, profile: _WakeRuntime(),
        "prepare_llm_providers": lambda profile, preflight, *, flags, settings: SimpleNamespace(
            runtime=_LLM(), sidecar=sidecar, trace=SelectionTrace("small-llm", "selected", selected_reason="first choice")
        ),
        "ResidentAudioStream": lambda: mic,
        "CacheManager": lambda: None,
        # Everything the app stores goes to tmp_path, never to this computer's data folder.
        "DATA_DIR": tmp_path,
        "SessionManager": new_session,
        "SemanticMemory": lambda: memory,
        "EpisodicMemory": lambda: EpisodicMemory(tmp_path / "episodic", tmp_path / "sessions"),
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(app_module, name, stand_in)
    for module in ("extensions.store", "services.extension_runtime_service", "services.llm_provider_profiles"):
        monkeypatch.setattr(f"backend.app.{module}.DATA_DIR", tmp_path)

    state = app_module.build_startup_state()
    with TestClient(create_app(state)) as client:
        assert client.get("/health").json() == {"status": "ok", "service": "jarvisv7-backend"}
        for path in (
            "/readiness", "/status/desktop", "/actions/capabilities", "/agents", "/extensions", "/personality/list",
            "/memory/policy", "/memory/layers", "/memory/retention/policy", "/memory/curation/status",
            "/config/llm", "/daemon/status",
        ):
            assert client.get(path).status_code == 200, path
        # The first session and a later one both reach the same model and memory.
        for start_another in (False, True):
            if start_another:
                client.post("/session/create", json={})
            reply = client.post("/task/text", json={"text": "good morning"}).json()
            assert reply.get("response_text") == "a short answer", reply
            engine = state.session_service.engine()
            assert (engine.semantic, engine.episodic) == (memory, state.episodic_memory)
            assert engine.capability_service is state.capability_service
            assert engine.agent_registry is state.agent_registry
            assert engine.barge_in_detector is not None
        assert client.post("/status/resident-voice/start").json()["available"] is True
        assert client.get("/readiness").json()["families"]["llm"]["selected_reason"] == "first choice"
        # A command after the wake word may pause longer than ordinary speech.
        assert state.wake_monitor._utterance_segmenter.silence_end_s > state.utterance_segmenter.silence_end_s  # type: ignore[union-attr]
        # The desktop drains memory work before it closes the app; no turn can start after that.
        assert client.post("/memory/curation/drain").json()["outcome"]
        assert client.post("/task/text", json={"text": "one more"}).status_code == 400

    assert (tmp_path / "sessions" / reply["session_id"] / "session.json").exists()
    assert state.memory_curation_service.status().worker_running is False  # type: ignore[union-attr]
    assert mic.status().running is False
    assert (sidecar.stopped, state.local_llm_sidecar) == (1, None)


def test_only_the_desktop_holding_the_token_can_shut_the_backend_down(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = DaemonRegistry(
        repo_root=tmp_path, metadata_path=tmp_path / "backend.json", lock_path=tmp_path / "backend.lock"
    )
    registry.acquire("127.0.0.1", 8765, token="secret-token")
    client.app.state.daemon_registry = registry  # type: ignore[attr-defined]
    calls: list[str] = []
    client.app.state.daemon_shutdown = lambda: calls.append("shutdown")  # type: ignore[attr-defined]

    status = client.get("/daemon/status")
    assert status.json()["base_url"] == "http://127.0.0.1:8765"
    assert status.json()["token_present"] is True
    assert "secret-token" not in status.text

    for headers in ({}, {"X-JARVIS-DAEMON-TOKEN": "wrong"}):
        assert client.post("/daemon/shutdown", headers=headers).status_code == 401
    assert calls == []
    for headers in ({"X-JARVIS-DAEMON-TOKEN": "secret-token"}, {"Authorization": "Bearer secret-token"}):
        assert client.post("/daemon/shutdown", headers=headers).json()["accepted"] is True
    assert calls == ["shutdown", "shutdown"]

    # The default shutdown raises an in-process signal so the server stops the language model
    # server too; os.kill with SIGINT ends the process at once on Windows.
    raised: list[int] = []
    monkeypatch.setattr(signal, "raise_signal", raised.append)
    daemon_route._default_shutdown()
    assert raised == [signal.SIGINT]


def test_readiness_says_what_is_running_and_what_is_missing(client: TestClient, state: ApiState) -> None:
    payload = client.get("/readiness").json()

    assert payload["status"] == "ready"
    assert {name: family["runtime"] for name, family in payload["families"].items()} == {
        "stt": "small-stt", "tts": "small-tts", "llm": "small-llm", "wake": "onnx-wakeword",
    }
    assert payload["services"]["redis"] == {"reachable": True, "reason": "reachable", "endpoint": "127.0.0.1:6379"}
    assert payload["services"]["searxng"]["reachable"] is False
    assert payload["resident_audio"]["stream_present"] is True
    assert payload["resident_audio"]["degraded_reasons"] == ["resident audio stream is stopped"]

    state.readiness["stt"] = ("cpu", False, "speech model missing")
    payload = client.get("/readiness").json()
    assert payload["status"] == "degraded"
    assert payload["families"]["stt"]["reason"] == "speech model missing"


@pytest.mark.parametrize(
    ("llm", "at_startup", "shown"),
    [
        pytest.param(
            _LLM("llama.cpp", accelerator="gpu.cuda", serve_profile_id="cuda", model="qwen", reason="reachable"),
            SelectionTrace("llama.cpp", "available", accelerator="cpu", serve_profile_id="cpu"),
            {"ready": True, "device": "gpu.cuda", "serve_profile_id": "cuda", "model": "qwen", "reason": "reachable"},
            id="the server moved to the GPU",
        ),
        pytest.param(
            _LLM("llama.cpp", available=False, reason="sidecar is not running"),
            SelectionTrace("llama.cpp", "available", degraded_reason="reachable"),
            {"ready": False, "reason": "sidecar is not running", "degraded_reason": "sidecar is not running"},
            id="the server died",
        ),
        pytest.param(
            _LLM("ollama"),
            SelectionTrace("ollama", "ollama available", degraded_reason="no local model"),
            {"ready": True, "reason": "ollama available", "degraded_reason": "no local model"},
            id="Ollama stands in for the local model",
        ),
        pytest.param(
            _LLM("openai_compatible", available=False, reason="provider request failed"),
            SelectionTrace("openai_compatible", "selected", accelerator="external", base_url="http://127.0.0.1:8080/v1"),
            {"ready": False, "reason": "provider request failed", "device": "external",
             "base_url": "http://127.0.0.1:8080/v1", "degraded_reason": "provider request failed"},
            id="an outside server stopped answering",
        ),
    ],
)
def test_readiness_shows_the_language_model_as_it_is_now(
    client: TestClient, state: ApiState, llm: _LLM, at_startup: SelectionTrace, shown: dict[str, object]
) -> None:
    state.llm, state.llm_trace = llm, at_startup

    payload = client.get("/readiness").json()

    family = payload["families"]["llm"]
    assert {key: family[key] for key in shown} == shown
    assert payload["active_llm_runtime"] == family["runtime"] == llm.name
    assert payload["status"] == ("ready" if llm.available else "degraded")


def test_readiness_names_the_chosen_provider_and_cloud_escalation(client: TestClient, state: ApiState) -> None:
    state.llm = _LLM(
        selection=SimpleNamespace(
            primary_profile_id="mine", cloud_escalation_enabled=True, cloud_profile_id="cloud"
        ),
        profiles={"mine": SimpleNamespace(kind="ollama")},
    )

    payload = client.get("/readiness").json()

    assert (payload["active_llm_profile_id"], payload["active_llm_provider"]) == ("mine", "ollama")
    assert (payload["cloud_escalation_enabled"], payload["cloud_escalation_profile_id"]) == (True, "cloud")


def test_personalities_are_listed_and_a_broken_one_is_explained(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "personality"
    folder.mkdir()
    shipped = (loader.CONFIG_DIR / "personality" / "default.yaml").read_text(encoding="utf-8")
    (folder / "default.yaml").write_text(shipped, encoding="utf-8")
    (folder / "broken.yaml").write_text("profile_id: broken\n", encoding="utf-8")
    monkeypatch.setattr(loader, "CONFIG_DIR", tmp_path)

    payload = client.get("/personality/list").json()

    assert payload["active_profile_id"] == "default"
    assert [(item["profile_id"], item["enabled"]) for item in payload["profiles"]] == [("default", True)]
    assert payload["profiles"][0]["description"]
    [error] = payload["profile_errors"]
    assert error["profile_path"] == "broken.yaml" and error["reason"]


def test_choosing_a_personality_keeps_the_conversation(client: TestClient, state: ApiState) -> None:
    session_id = client.post("/task/text", json={"text": "good morning"}).json()["session_id"]

    chosen = client.post("/personality/select", json={"profile_id": "warm"})

    assert chosen.json()["active"]["profile_id"] == "warm"
    assert client.get("/readiness").json()["active_personality_profile_id"] == "warm"
    turn = client.post("/task/text", json={"text": "and now?"}).json()
    assert (turn["session_id"], turn["active_personality_profile_id"]) == (session_id, "warm")
    # A session started afterwards keeps the choice.
    client.post("/session/create", json={})
    assert state.session_service.engine().personality.profile_id == "warm"
    assert client.post("/personality/select", json={"profile_id": "missing"}).status_code == 404


def test_a_text_conversation_from_start_to_close(client: TestClient) -> None:
    created = client.post("/session/create", json={}).json()
    session_id = created["session_id"]
    assert (created["state"], created["turn_count"]) == ("IDLE", 0)

    first = client.post("/task/text", json={"text": "hello", "session_id": session_id, "origin": "desktop"}).json()
    assert (first["session_id"], first["transcript"], first["response_text"]) == (session_id, "hello", "a short answer")
    assert (first["final_state"], first["origin"]) == ("IDLE", "desktop")
    second = client.post("/task/text", json={"text": "again"}).json()

    status = client.get("/session/status").json()
    assert (status["session_id"], status["active"], status["turn_count"]) == (session_id, True, 2)
    assert status["latest_turn"]["turn_id"] == second["turn_id"]
    assert status["latest_turn"]["runtime_context"]["llm"]
    assert Path(status["latest_turn"]["artifact_path"]).name == f"{second['turn_id']}.json"
    history = client.get("/session/turns").json()
    assert [(turn["turn_id"], turn["origin"]) for turn in history["turns"]] == [
        (first["turn_id"], "desktop"), (second["turn_id"], "api"),
    ]

    assert client.post("/task/text", json={"text": "hello", "session_id": "other"}).status_code == 400
    assert client.post("/task/text", json={"text": "   "}).status_code == 400
    assert client.post("/session/close", json={"session_id": "other"}).status_code == 404
    closed = client.post("/session/close", json={"session_id": session_id}).json()
    assert closed["closed"] is True and Path(closed["artifact_path"]).exists()
    assert client.get("/session/status").json()["active"] is False


def test_turn_history_after_a_cursor_shows_who_answered_and_what_awaits_approval(
    client: TestClient, state: ApiState
) -> None:
    session_id = state.session_manager.session_id
    state.session_manager.turn_artifacts.extend([
        TurnArtifact(turn_id="t1", session_id=session_id, input_modality="text", final_state="IDLE"),
        TurnArtifact(turn_id="t2", session_id=session_id, input_modality="text", final_state="IDLE",
                     origin="acp", transcript="tidy", response_text="Done.",
                     phase_timestamps={"IDLE": "2026-09-29T10:00:01+00:00", "REASONING": "2026-09-29T10:00:02+00:00"},
                     agent={"profile_id": "notes", "display_name": "Notes"},
                     action_proposals=[{"proposal_id": "p1", "capability_id": "agent-invoke-notes"},
                                       {"proposal_id": "p2", "capability_id": "extension-write"}],
                     authorization_decisions=[{"proposal_id": "p2", "outcome": "approval_required"}],
                     action_execution_results=[{"proposal_id": "p1", "status": "success"}]),
    ])

    [turn] = client.get("/session/turns", params={"after": "t1"}).json()["turns"]

    assert (turn["turn_id"], turn["origin"], turn["agent"]["display_name"]) == ("t2", "acp", "Notes")
    assert turn["started_at"] == "2026-09-29T10:00:01+00:00"
    assert turn["actions"] == [
        {"proposal_id": "p1", "capability_id": "agent-invoke-notes", "status": "success"},
        {"proposal_id": "p2", "capability_id": "extension-write", "status": "awaiting_approval"},
    ]


@pytest.mark.search
def test_a_search_is_cancelled_only_by_its_own_turn(client: TestClient, state: ApiState) -> None:
    search = SearchService([])
    state.engine.search_service = search
    session_id = state.session_manager.session_id

    def cancel(session: str, turn: str) -> bool:
        return client.post("/session/search/cancel", json={"session_id": session, "turn_id": turn}).json()["cancelled"]

    with search.operation(session_id, "active-turn") as operation:
        assert client.get("/session/status").json()["active_search"]["stage"] == "planning"
        assert cancel(session_id, "stale") is False
        assert cancel("stale-session", "active-turn") is False
        assert not operation.cancel.is_set()
        assert cancel(session_id, "active-turn") is True
        assert operation.cancel.is_set()
        assert client.get("/session/status").json()["active_search"]["cancel_requested"]


def test_push_to_talk_works_while_the_wake_word_is_listening(
    client: TestClient, mic: ResidentAudioStream
) -> None:
    mic.start()
    assert client.post("/status/wake/start").json()["active"] is True

    pressed = client.post("/session/ptt").json()
    assert (pressed["state"], pressed["invocation_source"]) == ("LISTENING", "ptt")

    deadline = time.monotonic() + 5.0
    status = client.get("/session/status").json()
    while (status["last_response"], status["state"]) != ("a short answer", "IDLE") and time.monotonic() < deadline:
        time.sleep(0.01)
        status = client.get("/session/status").json()
    assert (status["last_transcript"], status["last_response"]) == ("hello voice", "a short answer")
    assert status["failure_reason"] is None
    while not (wake := client.get("/status/wake").json())["active"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert wake["active"] is True


def test_the_wake_word_can_be_switched_and_the_desktop_snapshot_agrees(
    client: TestClient, mic: ResidentAudioStream
) -> None:
    mic.start()
    wake = client.get("/status/wake").json()
    assert (wake["provider"], wake["available"], wake["reason"], wake["active"]) == (
        "onnx-wakeword", True, "wake ready", False,
    )

    for action, listening in (("start", True), ("stop", False), ("toggle", True), ("toggle", False)):
        wake = client.post(f"/status/wake/{action}").json()
        assert (wake["active"], wake["enabled"], wake["monitoring"]) == (listening,) * 3
        snapshot = client.get("/status/desktop").json()
        assert snapshot["wake"]["active"] is snapshot["resident_voice"]["wake_active"] is listening
        assert snapshot["session"] == client.get("/session/status").json()


def test_wake_status_shows_the_latest_detection_and_error(client: TestClient, state: ApiState) -> None:
    client.get("/status/wake")
    state.session_service.record_wake_detection(last_score=0.7, threshold=0.5)
    wake = client.get("/status/wake").json()
    assert (wake["detection_count"], wake["last_score"], wake["threshold"]) == (1, 0.7, 0.5)
    assert wake["last_detected"]

    state.session_service.record_wake_error(RuntimeError("wake failed"), last_score=0.25, threshold=0.5)
    wake = client.get("/status/wake").json()
    assert (wake["available"], wake["enabled"], wake["last_error"]) == (False, False, "wake failed")
    assert wake["reason"] == "wake detection error; PTT-only fallback is active"


def test_starting_and_stopping_the_microphone_turns_interruption_on_and_off(
    client: TestClient, state: ApiState, mic: ResidentAudioStream
) -> None:
    assert client.get("/status/resident-voice").json()["degraded_reasons"] == ["resident audio stream is stopped"]

    for _ in range(2):
        started = client.post("/status/resident-voice/start").json()
        assert (started["available"], started["stream_running"], started["degraded_reasons"]) == (True, True, [])
        assert (started["barge_in_wired"], started["barge_in_supported"]) == (True, False)
        chunks = state.engine.interruption_audio_chunks()  # type: ignore[operator, misc]
        assert mic.status().subscribers == 1, "interruption listens to the running microphone"
        chunks.close()

        stopped = client.post("/status/resident-voice/stop").json()
        assert (stopped["available"], stopped["stream"]["running"], stopped["barge_in_wired"]) == (False, False, False)
        assert state.engine.interruption_audio_chunks is None


def test_a_voice_mode_decides_interruption_and_whether_the_wake_word_stays_on(
    client: TestClient, mic: ResidentAudioStream
) -> None:
    client.post("/status/resident-voice/start")
    client.post("/status/wake/start")

    def choose(mode: str) -> tuple[object, ...]:
        shown = client.put("/status/resident-voice/mode", json={"mode": mode}).json()
        return tuple(shown[key] for key in ("mode", "barge_in_supported", "continuous_active", "wake_active"))

    assert choose("ptt+wake") == ("ptt+wake", False, False, True)
    assert choose("hands-free") == ("hands-free", True, False, True)
    assert choose("continuous") == ("continuous", True, True, True)
    assert choose("ptt-only") == ("ptt-only", False, False, False)
    refused = client.put("/status/resident-voice/mode", json={"mode": "ambient"})
    assert refused.status_code == 400
    assert "unsupported resident voice mode" in refused.json()["detail"]


def test_voice_without_a_microphone_says_so(client: TestClient, state: ApiState) -> None:
    state.resident_audio_stream = state.utterance_segmenter = None

    status = client.get("/status/resident-voice").json()

    assert (status["available"], status["stream_present"], status["vad_configured"]) == (False, False, False)
    assert status["degraded_reasons"] == [
        "resident audio stream is not configured", "utterance segmenter is not configured",
    ]
    for action in ("start", "stop"):
        assert client.post(f"/status/resident-voice/{action}").status_code == 409


def test_choosing_a_voice_changes_the_next_reply(client: TestClient, state: ApiState) -> None:
    before = client.get("/status/resident-voice").json()
    assert before["tts_voice"] in before["tts_supported_voices"]

    chosen = client.put("/status/resident-voice/tts-voice", json={"voice": "af_bella"}).json()

    assert (chosen["tts_voice"], chosen["tts_voice_restart_required"]) == ("af_bella", False)
    assert state.engine.tts.voice == "af_bella"  # type: ignore[attr-defined]
    refused = client.put("/status/resident-voice/tts-voice", json={"voice": "not_a_voice"})
    assert refused.status_code == 400
    assert "unsupported tts voice" in refused.json()["detail"]


def test_operator_settings_are_shown_without_secrets_or_unknown_keys(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    monkeypatch.setattr(config_route, "ENV_FILE", env_file)
    missing = client.get("/config/operator")
    assert (missing.status_code, missing.json()["detail"]) == (409, {"error": "env_file_missing"})
    assert not env_file.exists()

    env_file.write_text("TAVILY_API_KEY=secret-token\nREDIS_HOST=box\nUNRELATED=value\n", encoding="utf-8")
    response = client.get("/config/operator")

    fields = {field["key"]: field for field in response.json()["fields"]}
    assert set(fields) == {spec.key for spec in config_route.OPERATOR_FIELD_SPECS}
    assert fields["REDIS_HOST"]["value"] == "box"
    secret = fields["TAVILY_API_KEY"]
    assert (secret["secret"], secret["has_value"], secret["value"]) == (True, True, "***")
    assert "secret-token" not in response.text


def test_saving_settings_changes_only_allowed_lines_of_the_env_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# mine\nUNRELATED=value\nTAVILY_API_KEY=old\nREDIS_PORT=6379\n", encoding="utf-8")
    monkeypatch.setattr(config_route, "ENV_FILE", env_file)

    def save(**fields: str) -> dict:
        return client.post("/config/operator", json={"fields": fields}).json()

    assert save(TAVILY_API_KEY="***", REDIS_PORT="6380") == {"written": ["REDIS_PORT"], "rejected": []}
    assert save(TAVILY_API_KEY="new", USE_DDGS="false", CONFIG_PATH="x", REDIS_HOST="box\r\nINJECTED=1") == {
        "written": ["TAVILY_API_KEY", "USE_DDGS"],
        "rejected": [
            {"key": "CONFIG_PATH", "reason": "not_allowlisted"},
            {"key": "REDIS_HOST", "reason": "value_contains_line_break"},
        ],
    }
    assert env_file.read_text(encoding="utf-8") == (
        "# mine\nUNRELATED=value\nTAVILY_API_KEY=new\nREDIS_PORT=6380\nUSE_DDGS=false\n"
    )


@pytest.mark.parametrize(
    ("service", "path", "operation"),
    [
        ("capability_service", "/actions/capabilities", "action"),
        ("extension_service", "/extensions", "extension"),
        ("memory_service", "/memory/policy", "memory"),
    ],
)
def test_a_failing_service_is_reported_without_private_details(
    state: ApiState, service: str, path: str, operation: str
) -> None:
    class Broken:
        def fail(self) -> object:
            raise RuntimeError("C:/private/state.sqlite exploded")

        catalog = read_policy = fail

    client = TestClient(create_app(state), raise_server_exceptions=False)

    setattr(state, service, Broken())
    failed = client.get(path)
    assert (failed.status_code, failed.json()["detail"]) == (
        500, {"error": "internal_error", "message": f"{operation} operation failed"},
    )
    setattr(state, service, None)
    missing = client.get(path)
    assert (missing.status_code, missing.json()["detail"]["error"]) == (503, "unavailable")


def test_closing_the_app_leaves_the_model_running_while_memory_work_uses_it(state: ApiState) -> None:
    sidecar = _Sidecar()
    state.local_llm_sidecar = sidecar  # type: ignore[assignment]
    state.llm_coordinator = LLMExecutionCoordinator()
    assert state.llm_coordinator.try_acquire_background(session_inactive=True, policy_enabled=True, llm_ready=True)

    with TestClient(create_app(state)):
        pass
    assert sidecar.stopped == 0

    state.llm_coordinator.release_background()
    with TestClient(create_app(state)):
        pass
    assert sidecar.stopped == 1
