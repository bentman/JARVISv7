from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from backend.app.core.paths import REPO_ROOT
from backend.app.core.settings import Settings
from backend.app.services.service_status import _probe_redis, _probe_searxng


@pytest.fixture
def search_server() -> Iterator[ThreadingHTTPServer]:
    """A local server that answers /healthz, and /search as the test sets it."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, body = (200, "OK") if self.path == "/healthz" else self.server.search  # type: ignore[attr-defined]
            if status is None:
                time.sleep(0.7)
                return
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _settings(port: int) -> Settings:
    return Settings(use_searxng=True, searxng_base_url=f"http://127.0.0.1:{port}/")


@pytest.mark.parametrize(
    ("answer", "usable", "reason"),
    [
        ((200, '{"results": []}'), True, "container reachable; json usable"),
        ((400, '{"error": "No query"}'), True, "container reachable; json usable"),
        ((403, '{"error": "forbidden"}'), False, "container reachable; json unavailable: HTTP 403"),
        ((200, "<html>"), False, "container reachable; json unavailable: invalid JSON"),
        ((None, ""), False, "container reachable; json probe timeout: ReadTimeout"),
    ],
    ids=["results", "asks for a query", "JSON not allowed", "a web page", "too slow"],
)
def test_searxng_status_says_whether_search_will_work(
    search_server: ThreadingHTTPServer, answer: tuple[int | None, str], usable: bool, reason: str
) -> None:
    search_server.search = answer  # type: ignore[attr-defined]

    status = _probe_searxng(_settings(search_server.server_port))

    assert (status.reachable, status.reason) == (usable, reason)


def test_services_that_are_off_or_unused_are_reported_not_raised() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    settings = _settings(port)

    off = _probe_searxng(settings)

    assert off.reachable is False and off.reason.startswith("unreachable: ")
    settings.redis_host, settings.redis_port = "127.0.0.1", port
    redis = _probe_redis(settings)
    assert (redis.reachable, redis.endpoint) == (False, f"127.0.0.1:{port}")
    assert redis.reason.startswith("unreachable: ")
    settings.use_searxng = False
    assert _probe_searxng(settings).reason == "not configured"


def test_the_shipped_searxng_container_answers_in_json() -> None:
    settings = yaml.safe_load((REPO_ROOT / "config/search/searxng/settings.yml").read_text(encoding="utf-8"))
    container = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["searxng"]

    assert settings["use_default_settings"] is True
    assert "json" in settings["search"]["formats"]
    assert "SEARXNG_SETTINGS_PATH=/etc/searxng/settings.yml" in container["environment"]
    assert "./config/search/searxng:/etc/searxng:rw" in container["volumes"]
