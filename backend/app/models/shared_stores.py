"""Where the apps on this computer keep GGUF files that JARVIS can read in place."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from backend.app.models.geniex_store import geniex_store
from backend.app.models.library import hugging_face_cache, snapshot_folders


def repository_copies(repository: str) -> Iterator[tuple[str, Path]]:
    """Each app holding files from this repository, and the folder they are in, JARVIS's own first."""
    hub_name = f"models--{repository.replace('/', '--')}"
    for app, cache in (("huggingface", hugging_face_cache()), ("magnitude", _magnitude_models() / "hub")):
        for folder in snapshot_folders(cache / hub_name):
            yield app, folder
    for app, models in (("lmstudio", _lm_studio_models()), ("geniex", geniex_store() / "models")):
        if (folder := models / repository).is_dir():
            yield app, folder


def _magnitude_models() -> Path:
    home = Path.home() / ".magnitude"
    return _configured(home / "config.json", "modelsDirectory") or home / "models"


def _lm_studio_models() -> Path:
    home = Path.home() / ".lmstudio"
    return _configured(home / "settings.json", "downloadsFolder") or home / "models"


def _configured(file: Path, key: str) -> Path | None:
    """The folder an app's own settings name, or None to use its usual one."""
    try:
        value = json.loads(file.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return Path(value).expanduser() if isinstance(value, str) and value.strip() else None
