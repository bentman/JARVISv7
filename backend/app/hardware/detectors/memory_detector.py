from __future__ import annotations

from backend.app.hardware.detectors import _load_psutil


def _bytes_to_gb(value: int | float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) / (1024**3), 2)


def detect_memory_info() -> dict[str, float | None]:
    psutil = _load_psutil()
    memory = psutil.virtual_memory() if psutil is not None else None
    return {
        "memory_total_gb": _bytes_to_gb(getattr(memory, "total", None)),
        "memory_available_gb": _bytes_to_gb(getattr(memory, "available", None)),
    }
