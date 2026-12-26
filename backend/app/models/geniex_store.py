"""Where the GenieX CLI keeps its models."""

from __future__ import annotations

import os
from pathlib import Path

from backend.app.models.catalog import ModelEntry


def geniex_store() -> Path:
    return Path(os.environ.get("GENIEX_DATADIR") or Path.home() / ".cache" / "geniex")


def served_name(entry: ModelEntry) -> str | None:
    """The `org/repo:PRECISION` GenieX pulls and serves, or None when it cannot fetch the entry."""
    source = entry.source
    repo_id, precision = source.get("repo_id"), entry.config.get("quantization")
    if source.get("type") != "huggingface" or not repo_id or not source.get("file") or not precision:
        return None
    return f"{repo_id}:{str(precision).upper()}"


def stored_model(entry: ModelEntry) -> Path | None:
    """The catalog's model file inside the GenieX store, once GenieX has finished pulling it."""
    if served_name(entry) is None:
        return None
    return stored_file(str(entry.source["repo_id"]), str(entry.source["file"]))


def stored_file(repository: str, file: str) -> Path | None:
    folder = geniex_store() / "models" / repository
    model = folder / Path(file).name
    if (folder / "geniex.json").is_file() and model.is_file() and model.stat().st_size > 0:
        return model
    return None
