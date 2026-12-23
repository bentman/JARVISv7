"""What the installed GenieX CLI needs that llama.cpp does not: launch and load proof."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from backend.app.models.llm_profiles import openai_api_base, server_origin

# GenieX unloads an idle model after five minutes by default; JARVIS keeps its model loaded.
_KEEPALIVE_SECONDS = 365 * 24 * 3600
_DEVICE_PREFIXES = {"npu": "HTP", "gpu": "GPU"}


def server_argv(binary: Path, host: str, port: int, launch: dict[str, Any]) -> list[str]:
    return [
        str(binary),
        "--skip-update",
        # The only place GenieX states the context it allocated.
        "--log",
        "info",
        "serve",
        "--host",
        f"{host}:{port}",
        "--keepalive",
        str(_KEEPALIVE_SECONDS),
        "--nctx",
        str(launch["ctx_size"]),
        "--compute",
        str(launch["device"]),
        "--think=false",
    ]


def load_model(
    base_url: str,
    name: str,
    device: str,
    served_context: Callable[[], int | None],
    timeout_seconds: float = 90.0,
) -> tuple[int | None, str]:
    """Load the model and return the context the server allocated, proving it runs on the device.

    GenieX has no load request, so a one-token completion loads the model.
    """
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            response = client.post(
                f"{openai_api_base(base_url)}/chat/completions",
                json={
                    "model": name,
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 1,
                    "enable_think": False,
                },
            )
            response.raise_for_status()
            status = client.get(f"{server_origin(base_url)}/status")
            status.raise_for_status()
            loaded = {item["id"].split(":")[0]: item for item in status.json()["models"]}
        actual = str(loaded[name.split(":")[0]].get("device", ""))
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        return None, f"model load check failed: {exc}"
    expected = _DEVICE_PREFIXES.get(device, "")
    if not (actual.startswith(expected) if expected else not actual):
        return None, f"GenieX loaded the model on {actual or 'CPU'}, not on {device}"
    deadline = time.monotonic() + 5.0
    while (context := served_context()) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if context is None:
        return None, "GenieX did not report the context it allocated"
    return context, f"model loaded on {actual or 'CPU'}"
