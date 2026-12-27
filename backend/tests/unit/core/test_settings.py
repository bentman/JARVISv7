from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest
from backend.app.core import settings as settings_module
from backend.app.core.paths import REPO_ROOT
from backend.app.core.settings import SETTING_ENV_CLASSIFICATION, Settings, load_settings
from dotenv import dotenv_values

SETTING_NAMES = {field.name.upper() for field in fields(Settings)}


@pytest.fixture
def env_files(tmp_path: Path, monkeypatch) -> Path:
    for name in SETTING_ENV_CLASSIFICATION:
        # Set first, so a value the loader puts in the environment is removed afterwards.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(settings_module, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings_module, "ENV_EXAMPLE_FILE", tmp_path / ".env.example")
    return tmp_path


@pytest.mark.parametrize(
    ("sources", "model"),
    [
        (("shell", ".env", ".env.example"), "shell"),
        ((".env", ".env.example"), ".env"),
        ((".env.example",), ".env.example"),
    ],
)
def test_the_shell_wins_over_env_which_replaces_the_example(env_files: Path, monkeypatch, sources: tuple[str, ...], model: str) -> None:
    for source in sources:
        if source == "shell":
            monkeypatch.setenv("QAIRT_SDK_PATH", source)
        else:
            (env_files / source).write_text(f"QAIRT_SDK_PATH={source}\n", encoding="utf-8")

    assert load_settings().qairt_sdk_path == model


def test_every_setting_can_be_changed_in_env(env_files: Path) -> None:
    changed: dict[str, object] = {}
    for field in fields(Settings):
        default = field.default
        if isinstance(default, bool):
            changed[field.name] = not default
        elif isinstance(default, int | float):
            changed[field.name] = default + 3
        else:
            changed[field.name] = f"changed-{field.name}"
    (env_files / ".env").write_text("".join(f"{name.upper()}={value}\n" for name, value in changed.items()), encoding="utf-8")

    assert load_settings() == Settings(**changed)  # type: ignore[arg-type]


@pytest.mark.parametrize("names", [(), tuple(SETTING_ENV_CLASSIFICATION)], ids=["absent", "blank"])
def test_an_empty_setting_keeps_its_default(env_files: Path, names: tuple[str, ...]) -> None:
    (env_files / ".env").write_text("".join(f"{name}=\n" for name in names), encoding="utf-8")

    assert load_settings() == Settings()


@pytest.mark.parametrize(("written", "enabled"), [("1", True), ("Yes", True), ("on", True), ("0", False), ("no", False), ("off", False)])
def test_a_switch_accepts_the_usual_words(env_files: Path, written: str, enabled: bool) -> None:
    (env_files / ".env").write_text(f"USE_DDGS={written}\n", encoding="utf-8")

    assert load_settings().use_ddgs is enabled


def test_service_addresses_follow_the_port(env_files: Path) -> None:
    (env_files / ".env").write_text("SEARXNG_PORT=9999\n", encoding="utf-8")

    assert load_settings().searxng_base_url == "http://127.0.0.1:9999"


def test_explicit_zero_overrides_default(env_files: Path) -> None:
    (env_files / ".env").write_text("RESIDENT_VOICE_PRE_ROLL_SECONDS=0\nREDIS_SOCKET_TIMEOUT=0.0\n", encoding="utf-8")

    loaded = load_settings()
    assert loaded.resident_voice_pre_roll_seconds == 0.0
    assert loaded.redis_socket_timeout == 0.0


def test_every_setting_is_classified_and_secrets_are_marked_and_shipped_empty() -> None:
    assert set(SETTING_ENV_CLASSIFICATION) == SETTING_NAMES
    secrets = {name for name, kind in SETTING_ENV_CLASSIFICATION.items() if kind == "secret"}
    assert secrets == {name for name in SETTING_NAMES if name.endswith("_KEY")}

    example = dotenv_values(REPO_ROOT / ".env.example")
    assert set(example) <= SETTING_NAMES
    assert not [name for name in secrets if example.get(name)]
