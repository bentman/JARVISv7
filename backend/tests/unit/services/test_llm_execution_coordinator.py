from __future__ import annotations

import threading
import time

from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator


def test_a_second_turn_waits_until_the_active_one_finishes() -> None:
    coordinator = LLMExecutionCoordinator()
    first = coordinator.register_interactive()
    second = coordinator.register_interactive()
    events: list[str] = []

    with first.execution():
        thread = threading.Thread(target=lambda: _run_ticket(second, events), daemon=True)
        thread.start()
        time.sleep(0.02)
        assert events == []
        events.append("first-finish")
    first.release()
    thread.join(1)

    assert events == ["first-finish", "second-start"]


def test_interactive_tickets_are_fifo() -> None:
    coordinator = LLMExecutionCoordinator()
    first = coordinator.register_interactive()
    second = coordinator.register_interactive()
    events: list[int] = []
    first_thread = threading.Thread(
        target=lambda: _run_numbered_ticket(first, 1, events),
        daemon=True,
    )
    second_thread = threading.Thread(
        target=lambda: _run_numbered_ticket(second, 2, events),
        daemon=True,
    )
    second_thread.start()
    first_thread.start()
    first_thread.join(1)
    second_thread.join(1)

    assert events == [1, 2]


def _run_ticket(ticket, events: list[str]) -> None:
    try:
        with ticket.execution():
            events.append("second-start")
    finally:
        ticket.release()


def _run_numbered_ticket(ticket, number: int, events: list[int]) -> None:
    try:
        with ticket.execution():
            events.append(number)
    finally:
        ticket.release()
