from __future__ import annotations

from backend.app.artifacts.storage import read_session_artifact
from backend.app.conversation.engine import TurnEngine
from backend.app.conversation.session_manager import SessionManager
from backend.tests.fakes import StubLLM, StubSTT, StubTTS


def _engine(tmp_path, llm: StubLLM) -> tuple[TurnEngine, SessionManager]:
    manager = SessionManager(session_id="session-1", turns_base_dir=tmp_path / "turns", sessions_base_dir=tmp_path / "sessions")
    engine = TurnEngine(
        stt=StubSTT(transcript="unused"),
        tts=StubTTS(available=False),
        llm=llm,
        session_manager=manager,
    )
    return engine, manager


def test_session_close_writes_session_artifact(tmp_path):
    engine, manager = _engine(tmp_path, StubLLM(responses=["first response", "second response"]))
    first = engine.run_text_turn("first")
    second = engine.run_text_turn("second")

    session_path = manager.close_session()
    session_artifact = read_session_artifact("session-1", tmp_path / "sessions")

    assert session_path == tmp_path / "sessions" / "session-1" / "session.json"
    assert session_artifact is not None
    assert session_artifact.turn_ids == [first.turn_id, second.turn_id]
    assert session_artifact.final_state == "IDLE"
