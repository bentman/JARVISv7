from __future__ import annotations

from backend.app.memory.working import WorkingMemory


def test_only_the_newest_entries_are_kept_until_cleared() -> None:
    memory = WorkingMemory(max_entries=2)
    for text in ("one", "two", "   ", "", "three"):
        memory.add(text)

    assert memory.as_list() == ["two", "three"]

    memory.clear()
    assert memory.as_list() == []
