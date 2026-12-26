"""Who the assistant is for this user: a shipped profile with the user's changes over it.

`config/profiles/<id>/` is what ships. `data/profiles/<id>/` holds the user's own files, and
anything set there wins.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from backend.app.core.paths import CONFIG_DIR, DATA_DIR

DEFAULT_PROFILE_ID = "default"


@dataclass(frozen=True, slots=True)
class Profile:
    profile_id: str
    display_name: str
    memory_path: Path


def load_profile(
    profile_id: str = DEFAULT_PROFILE_ID, *, config_dir: Path | None = None, data_dir: Path | None = None
) -> Profile:
    own = (data_dir or DATA_DIR) / "profiles" / profile_id
    settings = {
        **_read((config_dir or CONFIG_DIR) / "profiles" / profile_id / "profile.yaml"),
        **_read(own / "profile.yaml"),
    }
    return Profile(
        profile_id=profile_id,
        display_name=str(settings.get("display_name") or profile_id),
        memory_path=own / "memory.md",
    )


def _read(path: Path) -> dict[str, object]:
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return content if isinstance(content, dict) else {}
