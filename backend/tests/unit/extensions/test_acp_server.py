from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from backend.app.api.routes.acp_server import router
from backend.app.extensions.acp_server import AcpServer, AcpServerConfig
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _Engine:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def run_text_turn(self, text: str, *, origin: str) -> SimpleNamespace:
        self.asked.append((text, origin))
        if text == "break":
            raise RuntimeError("the model stopped")
        return SimpleNamespace(turn_id=f"turn-{len(self.asked)}", response_text="pong", final_state="IDLE")


def _send(port: int, line: bytes) -> dict[str, Any]:
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as client:
        client.sendall(line + b"\n")
        return json.loads(client.makefile("rb").readline())


def _request(port: int, method: str, **params: Any) -> dict[str, Any]:
    return _send(port, json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).encode())


@pytest.fixture
def server() -> Iterator[tuple[AcpServer, int, _Engine]]:
    engine = _Engine()
    acp = AcpServer(AcpServerConfig(max_sessions=1), turn_engine_getter=lambda: engine)
    yield acp, acp.start(), engine
    acp.stop()


def test_the_operator_starts_inspects_and_stops_the_server_over_http() -> None:
    engine = _Engine()
    app = FastAPI()
    app.include_router(router)
    app.state.jarvis_state = SimpleNamespace(engine=None)
    client = TestClient(app)

    assert client.get("/acp/server/status").json()["running"] is False
    assert client.post("/acp/server/stop").json() == {"running": False, "closed_sessions": 0}

    started = client.post("/acp/server/start", json={"max_sessions": 2}).json()
    try:
        port = started["port"]
        assert started["running"] is True and port > 0
        assert client.post("/acp/server/start", json={}).status_code == 409
        status = client.get("/acp/server/status").json()
        assert (status["running"], status["port"], status["max_sessions"]) == (True, port, 2)

        opened = _request(port, "initialize", client_info={"name": "editor"})
        assert (opened["jsonrpc"], opened["id"]) == ("2.0", 7)
        session_id = opened["result"]["session_id"]
        unavailable = _request(port, "prompt", session_id=session_id, message={"text": "ping"})
        assert unavailable["error"]["message"] == "turn engine is not available"

        # The engine is resolved per prompt, so a session rebuilt after start is the one used.
        app.state.jarvis_state.engine = engine
        answered = _request(port, "prompt", session_id=session_id, message={"text": "ping"})
        assert answered["result"] == {"turn_id": "turn-1", "response": "pong", "state": "IDLE"}
        assert engine.asked == [("ping", "acp")]
        [session] = client.get("/acp/server/sessions").json()["sessions"]
        assert (session["session_id"], session["turn_ids"]) == (session_id, ["turn-1"])
        assert session["client_info"] == {"name": "editor"}
    finally:
        stopped = client.post("/acp/server/stop").json()

    assert stopped == {"running": False, "closed_sessions": 1}
    assert client.get("/acp/server/status").json()["running"] is False
    assert client.get("/acp/server/sessions").json()["sessions"] == []


def test_the_server_listens_on_the_chosen_port_of_this_computer_only() -> None:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    acp = AcpServer(AcpServerConfig(port=port), turn_engine_getter=lambda: None)
    try:
        assert acp.start() == port
        assert acp._server is not None
        assert [bound.getsockname() for bound in acp._server.sockets] == [("127.0.0.1", port)]  # type: ignore[attr-defined]
    finally:
        acp.stop()


def test_a_client_is_told_what_was_wrong_with_its_request(server: tuple[AcpServer, int, _Engine]) -> None:
    _, port, _ = server
    session_id = _request(port, "initialize")["result"]["session_id"]

    refused = {
        "not json": _send(port, b"this is not json"),
        "method": _request(port, "unknown_method"),
        "no session": _request(port, "prompt", message={"text": "hi"}),
        "other session": _request(port, "prompt", session_id="missing", message={"text": "hi"}),
        "empty text": _request(port, "prompt", session_id=session_id, message={"text": " "}),
        "failed turn": _request(port, "prompt", session_id=session_id, message={"text": "break"}),
        "close": _request(port, "close_session", session_id="missing"),
    }

    assert {name: reply["error"]["code"] for name, reply in refused.items()} == {
        "not json": -32700, "method": -32601, "no session": -32602, "other session": -32001,
        "empty text": -32602, "failed turn": -32603, "close": -32001,
    }


def test_a_full_server_accepts_a_client_once_a_session_closes_or_expires(
    server: tuple[AcpServer, int, _Engine],
) -> None:
    acp, port, _ = server
    first = _request(port, "initialize")["result"]["session_id"]
    assert _request(port, "initialize")["error"]["message"] == "max sessions reached"

    assert _request(port, "close_session", session_id=first)["result"] == {"closed": True}
    assert "error" in _request(port, "prompt", session_id=first, message={"text": "hi"})
    second = _request(port, "initialize")["result"]["session_id"]

    acp._sessions[second].created_at = "2020-01-01T00:00:00+00:00"
    assert "result" in _request(port, "initialize")
    assert [session["status"] for session in acp.list_sessions()] == ["closed", "timed_out", "active"]
