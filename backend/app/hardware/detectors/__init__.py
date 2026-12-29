from __future__ import annotations

import importlib
import subprocess


def _load_psutil():
    try:
        return importlib.import_module("psutil")
    except Exception:
        return None


def _run_command(command: list[str]) -> str:
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        return ""
    return (completed.stdout or completed.stderr or "").strip()
