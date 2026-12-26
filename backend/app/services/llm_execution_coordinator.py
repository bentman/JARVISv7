from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass


@dataclass(slots=True)
class InteractiveTicket:
    _coordinator: LLMExecutionCoordinator
    sequence: int
    _released: bool = False
    _owned: bool = False

    @contextmanager
    def execution(self) -> Iterator[None]:
        self._coordinator._acquire(self)
        try:
            yield
        finally:
            self._coordinator._release_owner(self)

    def release(self) -> None:
        if self._released:
            return
        self._coordinator._release_ticket(self)
        self._released = True


class LLMExecutionCoordinator:
    """Serialize one LLM slot in the order turns were admitted."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._next_sequence = 0
        self._waiters: deque[int] = deque()
        self._active = False

    def register_interactive(self) -> InteractiveTicket:
        with self._condition:
            self._next_sequence += 1
            ticket = InteractiveTicket(self, self._next_sequence)
            self._waiters.append(ticket.sequence)
            self._condition.notify_all()
        return ticket

    def snapshot(self) -> dict[str, object]:
        with self._condition:
            return {"interactive_waiters": len(self._waiters), "interactive_active": self._active}

    def _acquire(self, ticket: InteractiveTicket) -> None:
        with self._condition:
            if ticket._released:
                raise RuntimeError("interactive ticket was already released")
            while self._active or not self._waiters or self._waiters[0] != ticket.sequence:
                self._condition.wait()
            self._waiters.popleft()
            self._active = True
            ticket._owned = True

    def _release_owner(self, ticket: InteractiveTicket) -> None:
        with self._condition:
            if ticket._owned:
                ticket._owned = False
                self._active = False
                self._condition.notify_all()

    def _release_ticket(self, ticket: InteractiveTicket) -> None:
        with self._condition:
            self._release_owner(ticket)
            with suppress(ValueError):
                self._waiters.remove(ticket.sequence)
            self._condition.notify_all()
