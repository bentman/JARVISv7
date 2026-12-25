from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from backend.app.core.capabilities import CapabilityFlags, FullCapabilityReport, HardwareProfile
from backend.app.models.catalog import ModelEntry, list_models
from backend.app.models.llm_selection import select_llm_model
from scripts import ensure_models

WINDOWS = HardwareProfile(os_name="windows", arch="amd64")
ZIP = {
    "type": "url_zip",
    "url": "https://models.test/voice.zip",
    "required_files_anywhere": ["encoder.onnx"],
    "required_extensions_anywhere": [".bin"],
}


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _cut_off() -> Iterator[bytes]:
    yield b"half"
    raise httpx.ReadError("connection lost")


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes | Iterator[bytes]]:
    """Pages the real HTTP client can download; anything else answers 404."""
    pages: dict[str, bytes | Iterator[bytes]] = {}

    def answer(request: httpx.Request) -> httpx.Response:
        content = pages.get(str(request.url))
        return httpx.Response(404) if content is None else httpx.Response(200, content=content)

    monkeypatch.setattr(ensure_models.httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(answer)))
    return pages


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Hugging Face downloads land in the requested cache as the real client lays them out."""
    monkeypatch.setenv("LLAMA_CACHE", str(tmp_path / "shared"))
    monkeypatch.setattr(ensure_models, "STAGING_CACHE", tmp_path / "staging")
    downloads: list[tuple[str, str]] = []

    def download(*, repo_id: str, filename: str, cache_dir: Path) -> str:
        downloads.append((cache_dir.name, filename))
        path = cache_dir / f"models--{repo_id.replace('/', '--')}" / "snapshots" / "main" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(filename.encode())
        return str(path)

    monkeypatch.setattr(ensure_models, "hf_hub_download", download)
    return downloads


def _entry(tmp_path: Path, source: dict[str, object], family: str = "stt") -> ModelEntry:
    return ModelEntry(family=family, name="small", config={"local_path": str(tmp_path / "voice-v1.0"), "source": source})


@pytest.mark.parametrize(
    ("source", "pages", "files"),
    [
        (
            {"type": "url", "files": {"voice.onnx": "https://models.test/a", "voices.bin": "https://models.test/b"}},
            {"https://models.test/a": b"onnx", "https://models.test/b": b"voices"},
            {"voice.onnx": b"onnx", "voices.bin": b"voices"},
        ),
        (
            ZIP,
            {ZIP["url"]: _zip({"pack/encoder.onnx": b"encoder", "pack/data/weights.bin": b"weights"})},
            {"pack/encoder.onnx": b"encoder", "pack/data/weights.bin": b"weights"},
        ),
    ],
    ids=["files", "archive"],
)
def test_speech_models_are_downloaded_once(
    tmp_path: Path,
    web: dict[str, bytes | Iterator[bytes]],
    source: dict[str, object],
    pages: dict[str, bytes],
    files: dict[str, bytes],
) -> None:
    entry = _entry(tmp_path, source)

    planned = ensure_models._ensure_entry(entry, dry_run=True)
    assert planned["acquired"] and planned["ready"] is True
    assert not entry.local_path.exists()
    assert ensure_models._verify_entry(entry)["ready"] is False

    with pytest.raises(httpx.HTTPStatusError):
        ensure_models._ensure_entry(entry, dry_run=False)
    assert ensure_models._verify_entry(entry)["present"] == []

    for url in pages:
        web.update({**pages, url: _cut_off()})
        with pytest.raises(httpx.ReadError):
            ensure_models._ensure_entry(entry, dry_run=False)
        assert ensure_models._verify_entry(entry)["ready"] is False

    web.update(pages)
    fetched = ensure_models._ensure_entry(entry, dry_run=False)
    assert (sorted(fetched["acquired"]), fetched["ready"]) == (sorted(files), True)
    assert {name: (entry.local_path / name).read_bytes() for name in files} == files

    web.clear()
    assert ensure_models._ensure_entry(entry, dry_run=False)["acquired"] == []

    first = entry.local_path / next(iter(files))
    first.write_bytes(b"")
    verified = ensure_models._verify_entry(entry)
    assert (verified["ready"], verified["missing"]) == (False, [first.name])


def test_an_archive_cannot_write_outside_the_model_folder(
    tmp_path: Path, web: dict[str, bytes | Iterator[bytes]]
) -> None:
    entry = _entry(tmp_path, ZIP)

    for name in ("../escape.bin", "/absolute.bin", "C:/drive.bin", r"C:\drive.bin", r"\\server\share\unc.bin", "."):
        web[str(ZIP["url"])] = _zip({"good.bin": b"good", name: b"unsafe"})
        with pytest.raises(RuntimeError, match="unsafe zip member path"):
            ensure_models._ensure_entry(entry, dry_run=False)
        assert list(tmp_path.iterdir()) == [], name


def test_a_hand_built_model_is_optional_but_a_broken_download_address_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {"type": "url_zip", "required_files_anywhere": ["model.onnx"]}

    entry = _entry(tmp_path, {**source, "handoff_package": "mine.zip"})
    monkeypatch.setattr(ensure_models, "list_models", lambda _family: {entry.name: entry.config})
    monkeypatch.setattr(ensure_models, "get_model_entry", lambda *_args: entry)

    result = ensure_models._ensure_entry(entry, dry_run=False)
    assert (result["ready"], result["state"], result["missing"]) == (True, "skipped", ["model.onnx"])
    assert result["degraded_reason"] == "SKIP-local-handoff-artifact-missing"
    code, payload = ensure_models._verify_family("stt")
    assert (code, payload["models"][0]["state"]) == (0, "skipped")
    # Someone who asks for it by name wants to know whether it is there.
    code, payload = ensure_models._verify_family("stt", entry.name)
    assert (code, payload["models"][0]["missing"]) == (1, ["model.onnx"])

    with pytest.raises(ValueError, match="invalid url"):
        ensure_models._ensure_entry(_entry(tmp_path, source), dry_run=False)


def test_hugging_face_speech_models_are_copied_into_the_models_folder(
    tmp_path: Path, hub: list[tuple[str, str]]
) -> None:
    entry = _entry(
        tmp_path, {"type": "huggingface", "repo_id": "org/voice", "subfolder": "onnx", "files": ["a.onnx", "b.json"]}
    )

    result = ensure_models._ensure_entry(entry, dry_run=False)

    assert (result["acquired"], result["ready"]) == (["a.onnx", "b.json"], True)
    assert hub == [("staging", "onnx/a.onnx"), ("staging", "onnx/b.json")]
    assert (entry.local_path / "a.onnx").read_bytes() == b"onnx/a.onnx"


@pytest.mark.parametrize("npu_vendor", ["qualcomm", None])
def test_the_language_model_is_fetched_once_into_the_store_that_serves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: list[tuple[str, str]], npu_vendor: str | None
) -> None:
    entry = ModelEntry(
        family="llm",
        name="portable",
        config={
            "local_path": str(tmp_path / "models" / "m-Q4_K_M.gguf"),
            "quantization": "q4_k_m",
            "source": {"type": "huggingface", "repo_id": "org/m-GGUF", "file": "m-Q4_K_M.gguf"},
        },
    )
    folder = tmp_path / "store" / "models" / "org" / "m-GGUF"
    pulls: list[list[str]] = []

    def pull(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        pulls.append(argv)
        if len(pulls) == 1:
            return SimpleNamespace(returncode=1)
        folder.mkdir(parents=True)
        (folder / "m-Q4_K_M.gguf").write_bytes(b"gguf")
        (folder / "geniex.json").write_text("{}", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("GENIEX_DATADIR", str(tmp_path / "store"))
    monkeypatch.setattr(ensure_models, "get_model_entry", lambda *_args: entry)
    monkeypatch.setattr(ensure_models, "require_installed_geniex", lambda **_kw: SimpleNamespace(path=Path("geniex")))
    monkeypatch.setattr(ensure_models.subprocess, "run", pull)
    host = HardwareProfile(os_name="windows", arch="arm64", npu_available=npu_vendor is not None, npu_vendor=npu_vendor)
    ensure = partial(ensure_models._ensure_family, "llm", entry.name, hardware_profile=host)

    code, payload = ensure_models._verify_family("llm", entry.name, hardware_profile=host)
    assert (code, payload["models"][0]["missing"]) == (1, ["m-Q4_K_M.gguf"])
    assert payload["models"][0]["degraded_reason"] == "Degraded-no-local-model-artifact"
    code, payload = ensure(dry_run=True)
    assert (code, payload["models"][0]["acquired"]) == (0, ["m-Q4_K_M.gguf"])
    assert (pulls, hub) == ([], [])

    if npu_vendor:
        with pytest.raises(RuntimeError, match="geniex pull org/m-GGUF:Q4_K_M exited with 1"):
            ensure(dry_run=False)
    for _attempt in range(2):
        assert ensure(dry_run=False)[0] == 0
    assert ensure_models._verify_family("llm", entry.name, hardware_profile=host)[0] == 0

    if npu_vendor:
        assert [argv[2:4] for argv in pulls] == [["pull", "org/m-GGUF:Q4_K_M"]] * 2
        assert hub == []
    else:
        assert pulls == []
        assert hub == [("shared", "m-Q4_K_M.gguf")]
        # A model file the user placed in the models folder counts too.
        monkeypatch.setenv("LLAMA_CACHE", str(tmp_path / "empty"))
        assert ensure_models._verify_family("llm", entry.name, hardware_profile=host)[0] == 1
        entry.local_path.parent.mkdir()
        entry.local_path.write_bytes(b"gguf")
        code, payload = ensure_models._verify_family("llm", entry.name, hardware_profile=host)
        assert (code, payload["models"][0]["present"]) == (0, ["m-Q4_K_M.gguf"])


def test_setup_covers_the_models_this_computer_uses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = FullCapabilityReport(profile=WINDOWS, flags=CapabilityFlags())
    monkeypatch.setattr(ensure_models, "_load_profiler", lambda: lambda: report)

    def models(*options: str) -> tuple[int, dict[str, dict[str, dict[str, object]]]]:
        code = ensure_models.main(list(options))
        payload = json.loads(capsys.readouterr().out.splitlines()[-1])
        return code, {
            family["family"]: {model["model"]: model for model in family["models"]} for family in payload["families"]
        }

    code, planned = models("--dry-run")
    assert code == 0
    assert set(planned) == {"stt", "tts", "wake", "llm"}
    assert set(planned["llm"]) == {select_llm_model(WINDOWS)}
    # Models built for the Snapdragon NPU are left out here without counting as missing.
    skipped = {name for name, model in planned["stt"].items() if model.get("state") == "skipped"}
    assert skipped == {name for name, config in list_models("stt").items() if "supported_hosts" in config} != set()

    for options, expected in (([], {select_llm_model(WINDOWS)}), (["--all-llm"], set(list_models("llm")))):
        assert set(models("--verify-only", "--family", "llm", *options)[1]["llm"]) == expected
