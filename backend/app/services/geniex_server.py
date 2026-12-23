"""What the installed GenieX CLI needs that llama.cpp does not: model import, launch, load proof."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from backend.app.core.paths import DATA_DIR
from backend.app.models.llm_profiles import openai_api_base, server_origin

_MODEL_PREFIX = "local/jarvis-"
# GenieX unloads an idle model after five minutes by default; JARVIS keeps its model loaded.
_KEEPALIVE_SECONDS = 365 * 24 * 3600
_FREE_SPACE_MARGIN_BYTES = 1024**3
_IMPORT_TIMEOUT_SECONDS = 900.0
_DEVICE_PREFIXES = {"npu": "HTP", "gpu": "GPU"}


class GenieXModelError(RuntimeError):
    """Raised when the model cannot be placed in the GenieX store."""


def served_model_name(model_id: str) -> str:
    return f"{_MODEL_PREFIX}{model_id}"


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


def ensure_model(binary: Path, model_path: Path, model_id: str) -> bool:
    """Import the model into the GenieX store when missing or changed. True when it was imported."""
    name = served_model_name(model_id)
    folder = model_path.parent
    if [path.name for path in folder.glob("*.gguf")] != [model_path.name]:
        # GenieX imports a whole folder and cannot be pointed at one file in it.
        raise GenieXModelError(f"GenieX import needs {model_path.name} to be the only .gguf in {folder}")

    store = Path(os.environ.get("GENIEX_DATADIR") or Path.home() / ".cache" / "geniex")
    stored_dir = store / "models" / Path(name)
    stored = stored_dir / model_path.name
    source = model_path.stat()
    record = {"path": str(stored), "size": source.st_size, "mtime_ns": source.st_mtime_ns}
    records = _read_records()
    if (
        records.get(name) == record
        and (stored_dir / "geniex.json").is_file()
        and stored.is_file()
        and stored.stat().st_size == source.st_size
    ):
        return False

    replaced = sum(path.stat().st_size for path in stored_dir.glob("*.gguf"))
    existing = next(path for path in (store, *store.parents) if path.exists())
    needed = source.st_size + _FREE_SPACE_MARGIN_BYTES
    free = shutil.disk_usage(existing).free + replaced
    if free < needed:
        raise GenieXModelError(
            f"importing the model needs {needed / 1024**3:.1f} GiB free for {store}; "
            f"{free / 1024**3:.1f} GiB is available"
        )
    if stored_dir.exists():
        _geniex(binary, "remove", "--yes", name)
    _geniex(
        binary,
        "pull",
        name,
        "--model-hub",
        "localfs",
        "--local-path",
        str(folder),
        "--model-type",
        "llm",
    )
    if not stored.is_file() or stored.stat().st_size != source.st_size:
        raise GenieXModelError(f"GenieX reported an import but {stored} is missing or incomplete")
    records[name] = record
    path = _records_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return True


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
        actual = str(loaded[name].get("device", ""))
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


def _records_path() -> Path:
    return DATA_DIR / "geniex_imports.json"


def _read_records() -> dict[str, Any]:
    try:
        records = json.loads(_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def _geniex(binary: Path, *arguments: str) -> None:
    try:
        result = subprocess.run(
            [str(binary), "--skip-update", *arguments],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_IMPORT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GenieXModelError(f"geniex {arguments[0]} failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stdout.strip().splitlines() or ["no output"])[-1][:300]
        raise GenieXModelError(f"geniex {arguments[0]} failed: {detail}")
