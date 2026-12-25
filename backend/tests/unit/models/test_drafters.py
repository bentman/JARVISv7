from __future__ import annotations

import json
from pathlib import Path

import pytest
from backend.app.models import drafters, library
from backend.app.models.drafters import (
    NO_DRAFTER,
    known_drafters,
    make_drafter,
    ranked,
    recommended_drafter,
    selected_drafter,
)
from backend.app.models.library import LocalModel, list_local_models
from backend.tests.unit.models.test_library import write_gguf

_REVIEWED = "org/D-GGUF/base-dflash2-Q4_0.gguf"


@pytest.fixture(autouse=True)
def cache(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("LLAMA_CACHE", str(tmp_path / "hub"))
    monkeypatch.setattr(library, "geniex_store", lambda: tmp_path / "geniex")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    entry = {"repo_id": "org/D-GGUF", "file": "base-dflash2-Q4_0.gguf", "size_mb": 700, "draft_max": 11}
    monkeypatch.setattr(drafters, "load_catalog", lambda _family: {"drafters": {"Lab/Base-8B": entry}})
    return tmp_path / "hub"


def _file(cache: Path, repository: str, file: str, **header: str | int | float) -> Path:
    path = cache / f"models--{repository.replace('/', '--')}" / "snapshots" / "abc" / file
    return write_gguf(path, **header)


def _model(cache: Path, repository: str, **header: str | int | float) -> LocalModel:
    _file(
        cache, repository, "M-Q4_K_M.gguf", general__base_model__count=1, general__base_model__0__name="Base 8B",
        general__base_model__0__repo_url="https://huggingface.co/lab/base-8b", **header,
    )
    return next(model for model in list_local_models() if model.repository == repository)


def test_the_models_own_drafter_comes_first_then_the_reviewed_one_then_the_built_in_one(cache: Path) -> None:
    model = _model(cache, "packer/Base-8B-GGUF", test__nextn_predict_layers=1)
    assert [item.source for item in known_drafters(model)] == ["reviewed", "built-in"]
    # Nothing is downloaded yet, so only the drafter inside the model can be used.
    assert selected_drafter(model, None).drafter_id == "built-in"  # type: ignore[union-attr]
    assert recommended_drafter(known_drafters(model)).drafter_id == _REVIEWED  # type: ignore[union-attr]

    _file(cache, "org/D-GGUF", "base-dflash2-Q4_0.gguf")
    reviewed = selected_drafter(model, None)
    assert reviewed is not None and (reviewed.drafter_id, reviewed.draft_max) == (_REVIEWED, 11)

    _file(cache, "packer/Base-8B-GGUF", "MTP/mtp-Base-8B-Q8_0.gguf")
    own = selected_drafter(model, None)
    assert own is not None and (own.source, own.option) == ("model", "draft-mtp")
    assert selected_drafter(model, _REVIEWED).source == "reviewed"  # type: ignore[union-attr]
    assert selected_drafter(model, NO_DRAFTER) is None
    assert selected_drafter(model, "org/Gone/x-dflash.gguf") is None


def test_a_model_trained_from_the_target_gets_its_drafter_only_when_asked(cache: Path) -> None:
    model = _model(cache, "packer/Tuned-8B-GGUF")
    _file(cache, "org/D-GGUF", "base-dflash2-Q4_0.gguf")

    (offered,) = known_drafters(model)

    assert (offered.source, offered.target) == ("base", "Lab/Base-8B")
    assert recommended_drafter([offered]) is None
    assert selected_drafter(model, None) is None
    assert selected_drafter(model, _REVIEWED) == offered


@pytest.mark.parametrize(
    ("app", "settings", "folder"),
    [
        ("magnitude", None, ".magnitude/models/hub/models--org--D-GGUF/snapshots/abc"),
        ("magnitude", (".magnitude/config.json", "modelsDirectory"), "moved/hub/models--org--D-GGUF/snapshots/abc"),
        ("lmstudio", None, ".lmstudio/models/org/D-GGUF"),
        ("lmstudio", (".lmstudio/settings.json", "downloadsFolder"), "moved/org/D-GGUF"),
    ],
)
def test_a_drafter_another_app_downloaded_is_used_where_it_is(
    cache: Path, tmp_path: Path, app: str, settings: tuple[str, str] | None, folder: str
) -> None:
    model = _model(cache, "packer/Base-8B-GGUF")
    if settings:
        file, key = settings
        (tmp_path / file).parent.mkdir()
        (tmp_path / file).write_text(json.dumps({key: str(tmp_path / "moved")}), encoding="utf-8")
    path = write_gguf(tmp_path / folder / "base-dflash2-Q4_0.gguf")

    drafter = selected_drafter(model, None)

    assert drafter is not None
    assert (drafter.source, drafter.store, drafter.path) == ("reviewed", app, path)
    # A copy that was cut short cannot be served.
    path.write_bytes(path.read_bytes()[:-3])
    assert selected_drafter(model, None) is None


def test_one_drafter_of_each_kind_is_offered_smallest_first_unless_another_is_downloaded(cache: Path) -> None:
    def published(file: str, size: int):
        drafter = make_drafter("org/P", file, size, "declared")
        assert drafter is not None
        return drafter

    def offered() -> list[str]:
        files = {"m-dflash-Q4_0.gguf": 5, "m-dflash-Q8_0.gguf": 9, "m-dflash2-Q8_0.gguf": 20}
        return [item.file for item in ranked(published(*item) for item in files.items())]

    assert offered() == ["m-dflash2-Q8_0.gguf", "m-dflash-Q4_0.gguf"]
    _file(cache, "org/P", "m-dflash-Q8_0.gguf")
    assert set(offered()) == {"m-dflash2-Q8_0.gguf", "m-dflash-Q8_0.gguf"}
    # A full model and a kind llama.cpp cannot run are not drafters JARVIS can offer.
    assert make_drafter("org/P", "M-MTP-Q4_K_M.gguf", 9, "model") is None
    assert make_drafter("org/P", "m-fastmtp-Q4_0.gguf", 9, "model") is None
