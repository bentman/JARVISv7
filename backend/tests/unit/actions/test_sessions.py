from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import pytest
from backend.app.actions import sessions
from backend.app.actions.sessions import (
    SessionCallOutcomeUnknownError,
    SessionHandlers,
    SessionManager,
    SessionResourceDiedError,
)

DRAIN = 0.2


class _Server:
    """Stands in for a connected program: counts how it was opened, closed, and killed."""

    def __init__(
        self,
        *,
        opening: Callable[[], Awaitable[None]] | None = None,
        closing: Callable[[], Awaitable[None]] | None = None,
        killing: Callable[[], Awaitable[None]] | None = None,
        one_way_to_close: bool = False,
    ) -> None:
        self.opened = 0
        self.closed: list[int] = []
        self.killed: list[int] = []
        self._opening, self._closing, self._killing = opening, closing, killing
        close = self._close
        self.handlers: SessionHandlers[int] = SessionHandlers(
            open=self._open, close=close, terminate=close if one_way_to_close else self._kill
        )

    async def _open(self) -> int:
        if self._opening:
            await self._opening()
        self.opened += 1
        return self.opened

    async def _close(self, resource: int) -> None:
        self.closed.append(resource)
        if self._closing:
            await self._closing()

    async def _kill(self, resource: int) -> None:
        if self._killing:
            await self._killing()
        self.killed.append(resource)


async def _which(resource: int) -> int:
    return resource


async def _hang() -> None:
    await asyncio.sleep(30)


async def _ignore_cancellation() -> None:
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(DRAIN * 2)


async def _fail() -> None:
    raise RuntimeError("something broke")


@pytest.fixture
def manager() -> SessionManager:
    return SessionManager(drain_seconds=DRAIN)


@pytest.fixture
def background() -> Any:
    with ThreadPoolExecutor(4) as pool:
        yield pool


def _start(
    background: ThreadPoolExecutor, manager: SessionManager, server: _Server, body: Callable[[], Awaitable[None]]
) -> Future[int]:
    """Start a call and return once it is using the connection."""
    started = threading.Event()

    async def work(resource: int) -> int:
        started.set()
        await body()
        return resource

    call = background.submit(manager.call, "conn", server.handlers, work, timeout_s=5)
    assert started.wait(5)
    return call


def test_a_connection_is_reused_until_it_is_closed(manager: SessionManager) -> None:
    server = _Server()

    assert [manager.call("conn", server.handlers, _which) for _ in range(2)] == [1, 1]
    assert manager.is_open("conn")

    assert manager.close("conn") is True
    assert (server.closed, server.killed, manager.is_open("conn")) == ([1], [], False)
    assert manager.close("conn") is True

    assert manager.call("conn", server.handlers, _which) == 2
    manager.shutdown()


def test_calls_on_one_connection_take_turns(manager: SessionManager, background: ThreadPoolExecutor) -> None:
    server = _Server()
    order: list[str] = []

    async def body() -> None:
        order.append("start")
        await asyncio.sleep(0.05)
        order.append("end")

    first = _start(background, manager, server, body)
    second = _start(background, manager, server, body)

    assert (first.result(), second.result()) == (1, 1)
    assert order == ["start", "end"] * 2
    manager.shutdown()


def test_a_call_that_runs_out_of_time_has_an_unknown_outcome_and_frees_the_connection(manager: SessionManager) -> None:
    server = _Server()

    async def slow(resource: int) -> None:
        await _hang()

    with pytest.raises(SessionCallOutcomeUnknownError, match="did not finish"):
        manager.call("conn", server.handlers, slow, timeout_s=0.05)

    assert manager.call("conn", server.handlers, _which, timeout_s=2) == 1
    manager.shutdown()


@pytest.mark.parametrize("killing", [None, _fail], ids=["killed", "kill fails"])
def test_a_connection_that_died_is_cleaned_up_and_replaced(
    manager: SessionManager, killing: Callable[[], Awaitable[None]] | None
) -> None:
    server = _Server(killing=killing)

    async def dies(resource: int) -> None:
        raise SessionResourceDiedError("the server exited")

    with pytest.raises(SessionResourceDiedError, match="the server exited"):
        manager.call("conn", server.handlers, dies)
    assert not manager.is_open("conn")
    assert server.killed == ([] if killing else [1])

    assert manager.call("conn", server.handlers, _which) == 2
    manager.shutdown()


def test_closing_stops_a_stuck_call_and_refuses_the_one_waiting_behind_it(
    manager: SessionManager, background: ThreadPoolExecutor
) -> None:
    server = _Server()
    stuck = _start(background, manager, server, _hang)
    waiting = background.submit(manager.call, "conn", server.handlers, _which, timeout_s=5)
    time.sleep(0.05)

    started = time.monotonic()
    assert manager.close("conn") is True

    assert time.monotonic() - started < DRAIN + 1
    assert (server.closed, server.killed, manager.is_open("conn")) == ([], [1], False)
    with pytest.raises(SessionCallOutcomeUnknownError):
        stuck.result()
    with pytest.raises(SessionResourceDiedError, match="was closed"):
        waiting.result()
    assert server.opened == 1
    manager.shutdown()


def test_closing_waits_for_the_kill_even_when_the_call_ignores_being_stopped(
    manager: SessionManager, background: ThreadPoolExecutor
) -> None:
    async def slow_kill() -> None:
        assert not call.done()
        await asyncio.sleep(DRAIN * 2)

    server = _Server(killing=slow_kill)
    call = _start(background, manager, server, _ignore_cancellation)

    assert manager.close("conn") is True
    assert server.killed == [1]
    assert call.result() == 1
    manager.shutdown()


def test_closing_while_the_connection_is_still_opening_leaves_nothing_running(
    manager: SessionManager, background: ThreadPoolExecutor
) -> None:
    opening = threading.Event()

    async def slow_open() -> None:
        opening.set()
        await _hang()

    server = _Server(opening=slow_open)
    call = background.submit(manager.call, "conn", server.handlers, _which, timeout_s=5)
    assert opening.wait(5)

    assert manager.close("conn") is True
    with pytest.raises(SessionCallOutcomeUnknownError, match="open for connection"):
        call.result()
    assert (server.opened, server.killed, manager.is_open("conn")) == (0, [], False)
    manager.shutdown()


def test_closing_lets_a_call_that_is_about_to_finish_complete(background: ThreadPoolExecutor) -> None:
    manager = SessionManager(drain_seconds=2)
    opening = threading.Event()
    closed_during_call: list[list[int]] = []

    async def quick_open() -> None:
        opening.set()
        await asyncio.sleep(0.05)

    server = _Server(opening=quick_open)

    async def work(resource: int) -> int:
        await asyncio.sleep(0.2)
        closed_during_call.append([*server.closed, *server.killed])
        return resource

    call = background.submit(manager.call, "conn", server.handlers, work, timeout_s=5)
    assert opening.wait(5)

    assert manager.close("conn") is True
    assert call.result() == 1
    assert closed_during_call == [[]]
    assert (server.closed, server.killed) == ([1], [])
    manager.shutdown()


@pytest.mark.parametrize("closing", [_hang, _ignore_cancellation, _fail])
def test_a_connection_that_does_not_close_is_killed(
    manager: SessionManager, closing: Callable[[], Awaitable[None]]
) -> None:
    ended = threading.Event()

    async def close() -> None:
        try:
            await closing()
        finally:
            ended.set()

    server = _Server(closing=close)
    manager.call("conn", server.handlers, _which)

    started = time.monotonic()
    assert manager.close("conn") is True

    assert time.monotonic() - started < DRAIN * 2 + 1
    assert (server.killed, manager.is_open("conn")) == ([1], False)
    assert ended.wait(2)
    manager.shutdown()


@pytest.mark.parametrize("stuck", [False, True], ids=["idle", "during a call"])
def test_a_failed_kill_is_reported_and_can_be_tried_again(
    manager: SessionManager, background: ThreadPoolExecutor, stuck: bool
) -> None:
    attempts: list[bool] = []

    async def fail_once() -> None:
        attempts.append(True)
        if len(attempts) == 1:
            await _fail()

    server = _Server(closing=_hang, killing=fail_once)
    if stuck:
        call = _start(background, manager, server, _hang)
    else:
        manager.call("conn", server.handlers, _which)

    assert manager.close_prefix("conn") is False
    assert manager.is_open("conn") and manager.is_open_prefix("co")

    assert manager.close_prefix("conn") is True
    assert (len(attempts), manager.is_open("conn"), manager.is_open_prefix("co")) == (2, False, False)
    # The retry goes straight to the kill; asking nicely already failed.
    assert server.closed == ([] if stuck else [1])
    if stuck:
        with pytest.raises(SessionCallOutcomeUnknownError):
            call.result()
    manager.shutdown()


async def _slower_than_the_drain() -> None:
    await asyncio.sleep(DRAIN * 2)


async def _cancel_scope() -> None:
    # Raised by the MCP library after it has already stopped the program.
    raise RuntimeError("Attempted to exit cancel scope in a different task than it was entered in")


@pytest.mark.parametrize(
    ("closing", "confirmed"),
    [(_slower_than_the_drain, True), (_cancel_scope, True), (_fail, False), (_hang, False)],
)
def test_a_connection_with_one_way_to_close_gets_one_attempt_and_an_honest_answer(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch, closing: Callable[[], Awaitable[None]], confirmed: bool
) -> None:
    monkeypatch.setattr(sessions, "_NO_SEPARATE_TERMINATE_SECONDS", DRAIN * 5)
    server = _Server(closing=closing, one_way_to_close=True)
    manager.call("conn", server.handlers, _which)

    for _attempt in range(2):
        assert manager.close("conn") is confirmed
        assert manager.is_open("conn") is not confirmed
    assert server.closed == [1]
    manager.shutdown()


def test_connections_close_by_owner_and_all_together_at_shutdown(manager: SessionManager) -> None:
    server = _Server()
    names = ["acp:writer:one", "acp:writer:two", "acp:coder:one", "mcp:files"]
    for name in names:
        manager.call(name, server.handlers, _which)

    assert manager.close_prefix("acp:writer:") is True
    assert [name for name in names if manager.is_open(name)] == ["acp:coder:one", "mcp:files"]

    manager.shutdown()
    assert not [name for name in names if manager.is_open(name)]
    assert sorted(server.closed) == [1, 2, 3, 4]
    assert "session-manager-loop" not in {thread.name for thread in threading.enumerate()}
