from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.models import library
from backend.app.models.gguf import GgufDetails
from backend.app.models.library import list_local_models
from backend.app.services import model_downloads, model_hub, model_library
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.model_downloads import ModelDownloads, delete_local_model
from backend.app.services.model_hub import ModelHub, ModelHubError
from backend.app.services.model_library import ModelLibrary
from backend.tests.unit.models.test_library import write_gguf

_GPU = HardwareProfile(
    os_name="windows", arch="amd64", memory_total_gb=64.0, gpu_available=True, gpu_vendor="nvidia",
    cuda_available=True, gpu_vram_gb=12.0,
)
_NPU = HardwareProfile(
    os_name="windows", arch="arm64", memory_total_gb=16.0, npu_available=True, npu_vendor="qualcomm",
)
_FILES = {
    "M-UD-IQ2_M.gguf": 4.2, "M-Q4_0.gguf": 6.7, "M-Q4_K_M.gguf": 7.1, "M-Q5_K_M.gguf": 8.4, "M-Q6_K.gguf": 9.8,
    "BF16/M-BF16-00001-of-00002.gguf": 12.0, "BF16/M-BF16-00002-of-00002.gguf": 11.8, "mmproj-F16.gguf": 0.6, "dflash-M-Q4_0.gguf": 0.6,
    "README.md": 0.0,
}


@pytest.fixture
def cache(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("LLAMA_CACHE", str(tmp_path / "hub"))
    monkeypatch.setattr(library, "geniex_store", lambda: tmp_path / "geniex")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(model_hub, "_remote_details", lambda *_args: None)
    monkeypatch.setattr(model_hub, "get_token", lambda: None)
    return tmp_path / "hub"


@pytest.fixture
def hub(tmp_path: Path, monkeypatch) -> ModelHub:
    return _hub(tmp_path, monkeypatch, _FILES)


def _hub(tmp_path: Path, monkeypatch, files: dict[str, float]) -> ModelHub:
    info = SimpleNamespace(
        id="org/M-GGUF", sha="abc", gguf={"chat_template": "x"}, downloads=1, likes=1, last_modified=None,
        gated=False, card_data=None,
        siblings=[SimpleNamespace(rfilename=name, size=int(size * 1e9)) for name, size in files.items()],
    )
    monkeypatch.setattr(model_hub, "HfApi", lambda token: SimpleNamespace(model_info=lambda *_a, **_k: info))
    return ModelHub(LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env"))


@pytest.mark.parametrize(("profile", "expected"), [(_GPU, "Q5_K_M"), (_NPU, "Q4_0")])
def test_the_suggested_version_leaves_room_to_talk_and_suits_the_processor(
    cache: Path, hub: ModelHub, profile: HardwareProfile, expected: str
) -> None:
    versions = {version.quantization: version for version in hub.repository("org/M-GGUF", profile, []).versions}

    assert [name for name, version in versions.items() if version.recommended] == [expected]
    assert len(versions["BF16"].files) == 2
    assert versions["BF16"].size_bytes == 23_800_000_000


@pytest.mark.parametrize("four_bits", ["Q4_K_M", "IQ4_XS"])
def test_a_model_too_big_for_the_gpu_suggests_four_bits_over_a_tiny_version(
    cache: Path, tmp_path: Path, monkeypatch, four_bits: str
) -> None:
    hub = _hub(tmp_path, monkeypatch, {"M-UD-IQ2_XXS.gguf": 7.0, f"M-{four_bits}.gguf": 22.0, "M-Q8_0.gguf": 37.0})

    versions = hub.repository("org/M-GGUF", _GPU, []).versions

    assert [version.quantization for version in versions if version.recommended] == [four_bits]


def test_a_drafter_is_never_offered_as_a_version(cache: Path, tmp_path: Path, monkeypatch) -> None:
    files = {
        "dspark/dspark-M-Q4_0.gguf": 0.5, "M-DSpark.gguf": 0.5, "M-DFlash2-Q8_0.gguf": 2.0, "mtp-M-Q5_K_M.gguf": 1.0,
        "M-FastMTP-32K.gguf": 0.9, "M-imatrix.gguf": 0.1, "M-helper-Q8_0.gguf": 0.6,
        "M-MTP-Q4_K_M.gguf": 17.0, "M-iMatrix-NVFP4-MTP.gguf": 18.0,
    }
    hub = _hub(tmp_path, monkeypatch, files)
    # The unnamed drafter carries its model's description, and only its size gives it away.
    details = GgufDetails(architecture="qwen35", size_label="27B")
    monkeypatch.setattr(model_hub, "_remote_details", lambda *_args: details)

    versions = hub.repository("org/M-GGUF", _GPU, []).versions

    assert [version.quantization for version in versions] == ["Q4_K_M", "NVFP4"]


@pytest.mark.parametrize(
    ("header", "files", "found"),
    [
        ({"architecture": "llama", "chat_template": "x"}, ["M-Q4_0.gguf"], True),
        ({"architecture": "bert"}, ["M-Q4_0.gguf"], False),
        ({"architecture": "dflash", "total": 4}, ["M-Q4_0.gguf", "M-DFlash2-BF16.gguf"], True),
        ({"architecture": "dflash", "chat_template": "x"}, ["M-DFlash2-BF16.gguf"], False),
    ],
)
def test_search_finds_models_whichever_file_describes_the_repository(
    tmp_path: Path, monkeypatch, header: dict[str, object], files: list[str], found: bool
) -> None:
    hub = _hub(tmp_path, monkeypatch, {})
    info = SimpleNamespace(
        id="org/M-GGUF", gguf=header, downloads=1, likes=1, last_modified=None, gated=False,
        siblings=[SimpleNamespace(rfilename=name) for name in files],
    )
    monkeypatch.setattr(model_hub, "HfApi", lambda token: SimpleNamespace(list_models=lambda **_k: [info]))

    models = hub.search("m", "downloads")

    assert bool(models) is found
    # A drafter's size would be shown as the model's.
    assert all(model.parameters is None for model in models)


def _wait(downloads: ModelDownloads, state: str) -> model_downloads.DownloadStatus:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = downloads.status()
        assert status is not None
        if status.state == state and downloads._process is None:
            return status
        time.sleep(0.05)
    raise AssertionError(f"download did not become {state}: {downloads.status()}")


def _downloader(monkeypatch, script: str) -> None:
    monkeypatch.setattr(model_downloads, "pull_argv", lambda *_args, **_kwargs: [sys.executable, "-c", script])


def test_a_download_is_done_only_when_the_model_is_on_this_computer(
    cache: Path, hub: ModelHub, monkeypatch
) -> None:
    downloads = ModelDownloads()
    monkeypatch.setattr(model_downloads, "_require_space", lambda *_args: None)
    _downloader(monkeypatch, "print('finished')")
    downloads.start(hub, "org/M-GGUF", "Q4_K_M", _GPU)
    assert _wait(downloads, "failed").error == "finished"

    source = write_gguf(cache.parent / "source.gguf")
    target = cache / "models--org--M-GGUF" / "snapshots" / "abc" / "M-Q4_K_M.gguf"
    _downloader(
        monkeypatch,
        f"import pathlib,shutil; p=pathlib.Path({str(target)!r}); p.parent.mkdir(parents=True); "
        f"shutil.copy({str(source)!r}, p)",
    )
    downloads.start(hub, "org/M-GGUF", "Q4_K_M", _GPU)
    done = _wait(downloads, "completed")
    assert done.downloaded_bytes == done.total_bytes
    with pytest.raises(ModelHubError, match="already on this computer"):
        downloads.start(hub, "org/M-GGUF", "Q4_K_M", _GPU)


def test_a_model_llama_has_can_still_be_fetched_for_the_npu(cache: Path, hub: ModelHub, monkeypatch) -> None:
    write_gguf(cache / "models--org--M-GGUF" / "snapshots" / "abc" / "M-Q4_0.gguf")
    monkeypatch.setenv("GENIEX_DATADIR", str(cache.parent / "geniex"))
    monkeypatch.setattr(model_downloads, "_require_space", lambda *_args: None)
    monkeypatch.setattr(model_downloads, "_geniex_binary", lambda _profile: Path("geniex"))
    downloads = ModelDownloads()

    _downloader(monkeypatch, "print('finished')")
    downloads.start(hub, "org/M-GGUF", "Q4_0", _NPU)
    # The llama.cpp copy is not proof that GenieX has the model.
    assert _wait(downloads, "failed").error == "finished"

    stored = cache.parent / "geniex" / "models" / "org" / "M-GGUF"
    _downloader(
        monkeypatch,
        f"import pathlib; p=pathlib.Path({str(stored)!r}); p.mkdir(parents=True); "
        f"(p/'M-Q4_0.gguf').write_bytes(b'gguf'); (p/'geniex.json').write_text('{{}}')",
    )
    downloads.start(hub, "org/M-GGUF", "Q4_0", _NPU)
    _wait(downloads, "completed")
    with pytest.raises(ModelHubError, match="already on this computer"):
        downloads.start(hub, "org/M-GGUF", "Q4_0", _NPU)


def test_cancelling_stops_the_download_and_removes_its_unfinished_file(
    cache: Path, hub: ModelHub, monkeypatch
) -> None:
    blobs = cache / "models--org--M-GGUF" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "other.incomplete").write_bytes(b"another program's download")
    monkeypatch.setattr(model_downloads, "_require_space", lambda *_args: None)
    _downloader(
        monkeypatch,
        f"import time; f=open({str(blobs / 'mine.incomplete')!r},'wb'); f.write(b'x'*5000); f.close(); time.sleep(60)",
    )
    downloads = ModelDownloads()
    downloads.start(hub, "org/M-GGUF", "Q4_K_M", _GPU)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and downloads.status().downloaded_bytes < 5000:  # type: ignore[union-attr]
        time.sleep(0.05)
    with pytest.raises(ModelHubError, match="still downloading"):
        downloads.start(hub, "org/M-GGUF", "Q6_K", _GPU)

    downloads.cancel()

    assert _wait(downloads, "cancelled").downloaded_bytes == 5000
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (blobs / "mine.incomplete").exists():
        time.sleep(0.05)
    assert [path.name for path in blobs.iterdir()] == ["other.incomplete"]


def test_a_download_that_would_fill_the_disk_is_refused(cache: Path, hub: ModelHub, monkeypatch) -> None:
    monkeypatch.setattr(model_downloads.shutil, "disk_usage", lambda _path: SimpleNamespace(free=int(8e9)))

    with pytest.raises(ModelHubError, match="Not enough disk space"):
        ModelDownloads().start(hub, "org/M-GGUF", "Q4_K_M", _GPU)


def test_deleting_one_version_keeps_the_others_and_never_the_model_in_use(
    cache: Path, tmp_path: Path, hub: ModelHub
) -> None:
    folder = cache / "models--org--M-GGUF"
    write_gguf(folder / "snapshots" / "abc" / "M-Q4_K_M.gguf")
    write_gguf(folder / "snapshots" / "older" / "M-Q4_K_M.gguf")
    write_gguf(folder / "snapshots" / "abc" / "M-Q8_0.gguf")
    models = ModelLibrary(LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env"))

    def listed() -> set[str]:
        return {model.model_id for model in list_local_models() if model.store == "huggingface"}

    with pytest.raises(ValueError, match="answering now"):
        delete_local_model(models, "org/M-GGUF:Q4_K_M", _GPU, "org/M-GGUF:Q4_K_M")
    delete_local_model(models, "org/M-GGUF:Q4_K_M", _GPU, None)
    assert listed() == {"org/M-GGUF:Q8_0"}
    delete_local_model(models, "org/M-GGUF:Q8_0", _GPU, None)
    assert not folder.exists()


def test_declared_drafters_are_offered_downloaded_and_kept_while_in_use(
    cache: Path, tmp_path: Path, monkeypatch
) -> None:
    def repository(name: str, files: dict[str, int]) -> SimpleNamespace:
        return SimpleNamespace(
            id=name, tags=["superseded"] if "Old" in name else [],
            siblings=[SimpleNamespace(rfilename=file, size=size) for file, size in files.items()],
        )

    found = {
        "org/M-GGUF": repository("org/M-GGUF", {"M-Q4_K_M.gguf": 9000}),
        "org/M": repository("org/M", {}),
        "org/D": repository("org/D", {"m-dflash-Q8_0.gguf": 900, "m-dflash-Q4_0.gguf": 500}),
        "org/Old": repository("org/Old", {"m-dflash2-Q4_0.gguf": 500}),
    }
    asked: list[object] = []

    def declared(**search):
        asked.append(search["filter"])
        return [found["org/Old"], found["org/D"]]

    monkeypatch.setattr(model_hub, "_drafter_lists", {})
    monkeypatch.setattr(
        model_hub, "HfApi",
        lambda token: SimpleNamespace(model_info=lambda name, **_k: found[name], list_models=declared),
    )
    monkeypatch.setattr(model_library, "draft_methods", lambda: frozenset({"draft-dflash"}))
    monkeypatch.setattr(model_library, "memory_estimate", lambda *_a, **_k: None)
    write_gguf(cache / "models--org--M-GGUF" / "snapshots" / "abc" / "M-Q4_K_M.gguf")
    store = LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env")
    hub, models = ModelHub(store), ModelLibrary(store)
    model_id, drafter_id = "org/M-GGUF:Q4_K_M", "org/D/m-dflash-Q4_0.gguf"
    model = models.model(model_id)

    choices = models.drafter_choices(model, _GPU, hub.drafters(model))
    assert asked == [["base_model:drafter:org/M", "gguf"]]
    assert [(item.drafter.drafter_id if item.drafter else None, item.active) for item in choices] == [
        (None, True), (drafter_id, False),
    ]
    with pytest.raises(ValueError, match="not downloaded"):
        models.save_settings(model_id, {"drafter": drafter_id})

    target = cache / "models--org--D" / "snapshots" / "abc" / "m-dflash-Q4_0.gguf"
    source = write_gguf(tmp_path / "source.gguf")
    _downloader(
        monkeypatch,
        f"import pathlib,shutil; p=pathlib.Path({str(target)!r}); p.parent.mkdir(parents=True); "
        f"shutil.copy({str(source)!r}, p)",
    )
    downloads = ModelDownloads()
    monkeypatch.setattr(model_downloads, "_require_space", lambda *_args: None)
    with pytest.raises(ModelHubError, match="no drafter named"):
        downloads.start_drafter(hub, "org/M-GGUF/M-Q4_K_M.gguf")
    downloads.start_drafter(hub, drafter_id)
    _wait(downloads, "completed")

    # A publisher's own claim is offered, never chosen for the operator.
    assert models.drafter(model) is None
    assert models.save_settings(model_id, {"drafter": drafter_id}) == ({"drafter": drafter_id}, True)
    with pytest.raises(ValueError, match="uses this drafter"):
        delete_local_model(models, drafter_id, _GPU, model_id)
    models.save_settings(model_id, {"drafter": "none"})
    delete_local_model(models, drafter_id, _GPU, model_id)
    assert not target.exists()

    # Magnitude's copy is used where it is, never downloaded again, and never deleted from here.
    kept = write_gguf(tmp_path / ".magnitude/models/hub/models--org--D/snapshots/abc/m-dflash-Q4_0.gguf")
    with pytest.raises(ModelHubError, match="already on this computer"):
        downloads.start_drafter(hub, drafter_id)
    models.save_settings(model_id, {"drafter": drafter_id})
    assert models.drafter(model).path == kept  # type: ignore[union-attr]
    models.save_settings(model_id, {"drafter": "none"})
    with pytest.raises(ValueError, match="another app keeps"):
        delete_local_model(models, drafter_id, _GPU, model_id)
    assert kept.exists()


def test_a_refused_token_is_not_stored(cache: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_SECRET_STORE_KEY", raising=False)
    monkeypatch.delenv("JARVIS_SECRET_STORE_PREVIOUS_KEY", raising=False)
    (tmp_path / ".env").write_text("", encoding="utf-8")
    hub = ModelHub(LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env"))

    def refuse() -> None:
        raise OSError("offline")

    monkeypatch.setattr(model_hub, "HfApi", lambda token: SimpleNamespace(whoami=refuse))
    with pytest.raises(ModelHubError):
        hub.save_token("hf_x")
    assert hub.token_source() is None

    monkeypatch.setattr(model_hub, "HfApi", lambda token: SimpleNamespace(whoami=lambda: {}))
    hub.save_token(" hf_x ")
    assert (hub.token(), hub.token_source()) == ("hf_x", "jarvis")
    hub.remove_token()
    assert hub.token() is None
