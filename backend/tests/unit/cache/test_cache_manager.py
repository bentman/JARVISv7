from __future__ import annotations

import socketserver
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from backend.app.cache import redis_client
from backend.app.cache.manager import CacheManager


class _Redis(socketserver.ThreadingTCPServer):
    """Speaks enough of the Redis protocol for the real client to use it as a cache."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port: int) -> None:
        self.saved: dict[bytes, bytes] = {}
        self.commands: list[list[bytes]] = []
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                while header := self.rfile.readline():
                    command = [self.rfile.read(int(self.rfile.readline()[1:]) + 2)[:-2] for _ in range(int(header[1:]))]
                    outer.commands.append(command)
                    self.wfile.write(outer.answer(*command))

        super().__init__(("127.0.0.1", port), Handler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def answer(self, name: bytes, *parts: bytes) -> bytes:
        if name == b"PING":
            return b"+PONG\r\n"
        if name == b"SET":
            self.saved[parts[0]] = parts[1]
        if name == b"GET":
            return b"$%d\r\n%s\r\n" % (len(self.saved[parts[0]]), self.saved[parts[0]])
        if name == b"HELLO":
            return b"%1\r\n$5\r\nproto\r\n:" + parts[0] + b"\r\n"
        return b"+OK\r\n" if name in {b"SET", b"SELECT", b"CLIENT"} else b"-ERR unknown command\r\n"


@pytest.fixture
def port(monkeypatch) -> Iterator[int]:
    """A port nothing listens on, which the settings name as the Redis port."""
    with socketserver.TCPServer(("127.0.0.1", 0), socketserver.BaseRequestHandler) as unused:
        free = unused.server_address[1]
    settings = SimpleNamespace(
        redis_host="127.0.0.1", redis_port=free, redis_db=3, redis_max_connections=4, redis_socket_timeout=5.0
    )
    monkeypatch.setattr(redis_client, "load_settings", lambda: settings)
    monkeypatch.setattr(redis_client, "_CLIENT", None)
    monkeypatch.setattr(redis_client, "_NEXT_RETRY_AT", None)
    yield free
    if redis_client._CLIENT is not None:
        redis_client._CLIENT.close()


def test_a_redis_that_is_off_barely_delays_a_reply_and_is_tried_again_later(port: int, monkeypatch) -> None:
    cache = CacheManager()
    started = time.monotonic()
    assert (cache.get("k"), cache.set("k", "v", 60), cache.is_available()) == (None, False, False)
    # Only the first use waits for a connection.
    assert time.monotonic() - started < 1.5

    server = _Redis(port)
    try:
        assert not cache.is_available()
        assert server.commands == []
        later = time.monotonic() + redis_client._RETRY_COOLDOWN_SECONDS
        monkeypatch.setattr(redis_client, "time", SimpleNamespace(monotonic=lambda: later))
        assert cache.is_available()
    finally:
        server.shutdown()
        server.server_close()


def test_an_answer_is_kept_for_its_lifetime_until_redis_goes_away(port: int) -> None:
    server = _Redis(port)
    cache = CacheManager()
    try:
        assert cache.set("k", "é", 60)
        assert cache.get("k") == "é"
        assert [b"SELECT", b"3"] in server.commands
        [saved] = [command for command in server.commands if command[0] == b"SET"]
        assert saved[3:] == [b"EX", b"60"]
        server.answer = lambda *command: b"-ERR out of memory\r\n"  # type: ignore[method-assign]
        assert (cache.get("k"), cache.set("k", "v", 60), cache.is_available()) == (None, False, False)
    finally:
        server.shutdown()
        server.server_close()
