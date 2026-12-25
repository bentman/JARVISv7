from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SelectionTrace:
    runtime_name: str
    reason: str
    model_id: str | None = None
    route: str | None = None
    serve_profile_id: str | None = None
    accelerator: str | None = None
    base_url: str | None = None
    selected_reason: str | None = None
    degraded_reason: str | None = None
