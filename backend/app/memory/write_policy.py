from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WritePolicy:
    write_to_episodic_memory: bool = True
    episodic_min_response_length: int = 10
    episodic_skip_failed_turns: bool = True
    episodic_retention_sessions: int = 20

    def __post_init__(self) -> None:
        for name in (
            "episodic_min_response_length",
            "episodic_retention_sessions",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
