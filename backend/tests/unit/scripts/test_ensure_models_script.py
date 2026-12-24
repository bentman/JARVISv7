from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.tests.unit.scripts.conftest import _zip_bytes
from scripts import ensure_models


class _FakeResponse:
    def __init__(self, payload: bytes):
        self.content = payload

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str) -> _FakeResponse:
        return _FakeResponse(self._payload)


def test_verify_entry_url_zip_checks_required_files_and_extensions(tmp_path: Path) -> None:
    model_root = tmp_path / "models" / "stt" / "qualcomm-whisper"
    (model_root / "artifact").mkdir(parents=True)
    (model_root / "artifact" / "encoder_model.onnx").write_bytes(b"onnx")
    (model_root / "artifact" / "decoder_model_merged.onnx").write_bytes(b"onnx")
    (model_root / "artifact" / "weights.bin").write_bytes(b"bin")

    entry = ensure_models.ModelEntry(
        family="stt",
        name="qualcomm-whisper-test",
        config={
            "local_path": str(model_root),
            "source": {
                "type": "url_zip",
                "url": "https://example.invalid/model.zip",
                "required_files_anywhere": ["encoder_model.onnx", "decoder_model_merged.onnx"],
                "required_extensions_anywhere": [".onnx", ".bin"],
            },
        },
    )

    result = ensure_models._verify_entry(entry)

    assert result["ready"] is True
    assert result["missing"] == []
    assert any(path.endswith("encoder_model.onnx") for path in result["present"])
    assert any(path.endswith("weights.bin") for path in result["present"])


def test_download_url_zip_preserves_relative_layout(tmp_path: Path, monkeypatch) -> None:
    payload = _zip_bytes(
        {
            "models/encoder_model.onnx": b"enc",
            "models/decoder_model_merged.onnx": b"dec",
            "models/assets/weights.bin": b"bin",
        }
    )

    monkeypatch.setattr(ensure_models.httpx, "Client", lambda **kwargs: _FakeClient(payload))

    model_root = tmp_path / "models" / "stt" / "qualcomm-whisper"
    entry = ensure_models.ModelEntry(
        family="stt",
        name="qualcomm-whisper-test",
        config={
            "local_path": str(model_root),
            "source": {
                "type": "url_zip",
                "url": "https://example.invalid/model.zip",
                "required_files_anywhere": ["encoder_model.onnx", "decoder_model_merged.onnx"],
                "required_extensions_anywhere": [".onnx", ".bin"],
            },
        },
    )

    acquired = ensure_models._download_url_zip(entry, dry_run=False)

    assert "models/encoder_model.onnx" in acquired
    assert "models/decoder_model_merged.onnx" in acquired
    assert "models/assets/weights.bin" in acquired
    assert (model_root / "models" / "encoder_model.onnx").is_file()
    assert (model_root / "models" / "decoder_model_merged.onnx").is_file()
    assert (model_root / "models" / "assets" / "weights.bin").is_file()


@pytest.mark.parametrize(
    "member_name",
    [
        "../escape.bin",
        "/absolute.bin",
        "C:/drive.bin",
        r"C:\drive.bin",
        r"\\server\share\unc.bin",
        ".",
    ],
)
def test_download_url_zip_rejects_unsafe_member_before_writes(
    tmp_path: Path,
    monkeypatch,
    member_name: str,
) -> None:
    payload = _zip_bytes({member_name: b"unsafe"})
    monkeypatch.setattr(ensure_models.httpx, "Client", lambda **kwargs: _FakeClient(payload))
    model_root = tmp_path / "models" / "stt" / "unsafe"
    entry = ensure_models.ModelEntry(
        family="stt",
        name="unsafe-zip-test",
        config={
            "local_path": str(model_root),
            "source": {
                "type": "url_zip",
                "url": "https://example.invalid/model.zip",
            },
        },
    )

    with pytest.raises(RuntimeError, match="unsafe zip member path"):
        ensure_models._download_url_zip(entry, dry_run=False)

    assert not model_root.exists()


def test_ensure_entry_skips_missing_local_handoff_without_download(tmp_path: Path, monkeypatch) -> None:
    entry = ensure_models.ModelEntry(
        family="stt",
        name="whisper-qualcomm-qnn",
        config={
            "local_path": str(tmp_path / "models" / "stt" / "whisper-qualcomm-qnn"),
            "source": {
                "type": "url_zip",
                "handoff_package": "docs/temp/whisper-qnn.zip",
                "required_files_anywhere": ["model.onnx", "model.bin", "manifest.json"],
            },
        },
    )
    monkeypatch.setattr(
        ensure_models,
        "_download_url_zip",
        lambda entry, dry_run: (_ for _ in ()).throw(AssertionError("local handoff must not download")),
    )

    result = ensure_models._ensure_entry(entry, dry_run=False)

    assert result["ready"] is True
    assert result["acquired"] == []
    assert result["state"] == "skipped"
    assert result["degraded_reason"] == "SKIP-local-handoff-artifact-missing"


def test_invalid_url_zip_definition_without_handoff_still_fails(tmp_path: Path) -> None:
    entry = ensure_models.ModelEntry(
        family="stt",
        name="broken-download",
        config={
            "local_path": str(tmp_path / "models" / "stt" / "broken-download"),
            "source": {"type": "url_zip", "required_files_anywhere": ["model.onnx"]},
        },
    )

    with pytest.raises(ValueError, match="invalid url for url_zip source"):
        ensure_models._ensure_entry(entry, dry_run=False)


def test_verify_llm_single_file_artifact_reports_present_when_file_exists(tmp_path: Path) -> None:
    model_file = tmp_path / "models" / "llm" / "assistant-small-q4" / "model-q4.gguf"
    model_file.parent.mkdir(parents=True)
    model_file.write_bytes(b"gguf")
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {
                "type": "huggingface",
                "repo_id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
                "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
            },
        },
    )

    result = ensure_models._verify_entry(entry)

    assert result["ready"] is True
    assert result["present"] == ["model-q4.gguf"]
    assert result["missing"] == []
    assert result["degraded_reason"] is None


def test_ensure_entry_skips_ready_llm_artifact(tmp_path: Path, monkeypatch) -> None:
    model_file = tmp_path / "models" / "llm" / "assistant-small-q4" / "model-q4.gguf"
    model_file.parent.mkdir(parents=True)
    model_file.write_bytes(b"gguf")
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {
                "type": "huggingface",
                "repo_id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
                "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
            },
        },
    )
    monkeypatch.setattr(
        ensure_models,
        "_download_huggingface",
        lambda entry, dry_run: (_ for _ in ()).throw(AssertionError("ready model must not be downloaded")),
    )

    result = ensure_models._ensure_entry(entry, dry_run=False)

    assert result["ready"] is True
    assert result["acquired"] == []


def test_verify_entry_directory_with_dot_in_name_reports_present_files(tmp_path: Path) -> None:
    model_root = tmp_path / "models" / "tts" / "kokoro-v1.0-onnx"
    model_root.mkdir(parents=True)
    (model_root / "kokoro-v1.0.onnx").write_bytes(b"onnx")
    (model_root / "voices-v1.0.bin").write_bytes(b"voices")
    entry = ensure_models.ModelEntry(
        family="tts",
        name="kokoro-v1.0-onnx",
        config={
            "local_path": str(model_root),
            "source": {
                "type": "url",
                "files": {
                    "kokoro-v1.0.onnx": "https://example.invalid/kokoro-v1.0.onnx",
                    "voices-v1.0.bin": "https://example.invalid/voices-v1.0.bin",
                },
            },
        },
    )

    result = ensure_models._verify_entry(entry)

    assert result["ready"] is True
    assert result["present"] == ["kokoro-v1.0.onnx", "voices-v1.0.bin"]
    assert result["missing"] == []


def test_verify_llm_single_file_artifact_reports_degraded_when_missing(tmp_path: Path) -> None:
    model_file = tmp_path / "models" / "llm" / "assistant-small-q4" / "model-q4.gguf"
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {
                "type": "huggingface",
                "repo_id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
                "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
            },
        },
    )

    result = ensure_models._verify_entry(entry)

    assert result["ready"] is False
    assert result["missing"] == ["model-q4.gguf"]
    assert result["degraded_reason"] == "Degraded-no-local-model-artifact"


def test_ensure_llm_single_file_huggingface_dry_run_uses_catalog_file(tmp_path: Path) -> None:
    model_file = tmp_path / "models" / "llm" / "assistant-small-q4" / "model-q4.gguf"
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {
                "type": "huggingface",
                "repo_id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
                "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
            },
        },
    )

    result = ensure_models._ensure_entry(entry, dry_run=True)

    assert result["family"] == "llm"
    assert result["model"] == "assistant-small-q4"
    assert result["dry_run"] is True
    assert result["acquired"] == ["model-q4.gguf"]
    assert result["ready"] is True


def test_ensure_family_acquires_wake_model_on_linux_host(monkeypatch) -> None:
    entry = ensure_models.ModelEntry(
        family="wake",
        name="openwakeword-hey-jarvis",
        config={
            "source": {"type": "url", "files": {}},
            "local_path": "models/wake/openwakeword",
        },
    )
    monkeypatch.setattr(ensure_models, "list_models", lambda family: {entry.name: entry.config})
    monkeypatch.setattr(
        ensure_models,
        "_ensure_entry",
        lambda entry, dry_run: {
            "family": entry.family,
            "model": entry.name,
            "acquired": ["hey_jarvis_v0.1.onnx"],
            "missing": [],
            "ready": True,
        },
    )

    code, result = ensure_models._ensure_family(
        "wake",
        None,
        dry_run=False,
        hardware_profile=HardwareProfile(os_name="linux", arch="amd64"),
    )

    assert code == 0
    assert result["models"][0]["ready"] is True
    assert result["models"][0]["acquired"] == ["hey_jarvis_v0.1.onnx"]


@pytest.mark.parametrize("npu_vendor", ["qualcomm", None])
def test_geniex_pulls_the_catalog_model_once_only_where_it_serves_it(
    tmp_path: Path, monkeypatch, npu_vendor: str | None
) -> None:
    entry = ensure_models.ModelEntry(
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
    downloads: list[str] = []

    def fake_run(argv, **_kwargs):
        pulls.append(argv)
        folder.mkdir(parents=True)
        (folder / "m-Q4_K_M.gguf").write_bytes(b"gguf")
        (folder / "geniex.json").write_text("{}", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    def fake_download(model, dry_run):
        downloads.append(model.name)
        if not dry_run:
            model.local_path.parent.mkdir(parents=True)
            model.local_path.write_bytes(b"gguf")
        return [model.local_path.name]

    monkeypatch.setenv("GENIEX_DATADIR", str(tmp_path / "store"))
    monkeypatch.setattr(ensure_models, "get_model_entry", lambda *_args: entry)
    monkeypatch.setattr(ensure_models, "require_installed_geniex", lambda **_kw: SimpleNamespace(path=Path("geniex")))
    monkeypatch.setattr(ensure_models.subprocess, "run", fake_run)
    monkeypatch.setattr(ensure_models, "_download_huggingface", fake_download)
    host = HardwareProfile(
        os_name="windows", arch="arm64", npu_available=npu_vendor is not None, npu_vendor=npu_vendor
    )

    assert ensure_models._verify_family("llm", entry.name, hardware_profile=host)[0] == 1
    for dry_run in (True, False, False):
        code, _payload = ensure_models._ensure_family(
            "llm", entry.name, dry_run, hardware_profile=host
        )
        assert code == 0
    assert ensure_models._verify_family("llm", entry.name, hardware_profile=host)[0] == 0

    if npu_vendor:
        assert [argv[2:4] for argv in pulls] == [["pull", "org/m-GGUF:Q4_K_M"]]
        assert downloads == []
    else:
        assert pulls == []
        assert downloads == ["portable", "portable"]


def test_verify_family_llm_defaults_to_selected_model(monkeypatch, tmp_path: Path) -> None:
    model_file = tmp_path / "model.gguf"
    model_file.write_bytes(b"gguf")
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {"type": "huggingface", "repo_id": "org/m-GGUF", "file": "model.gguf"},
        },
    )
    selected: list[tuple[str, str | None]] = []

    monkeypatch.setattr(ensure_models, "get_model_entry", lambda family, model_name=None: entry)
    monkeypatch.setattr(
        ensure_models,
        "select_llm_model",
        lambda route, profile, policy=None: selected.append((route, policy)) or type(  # type: ignore[func-returns-value]
            "Selection",
            (),
            {
                "model_id": "assistant-small-q4",
                "mode": "prod",
                "policy": policy or "auto",
                "role": "balanced",
                "hardware_selector": "windows_amd64_gpu_nvidia_cuda",
            },
        )(),
    )

    code, result = ensure_models._verify_family(
        "llm",
        None,
        hardware_profile=HardwareProfile(os_name="windows", arch="amd64"),
        llm_policy="balanced",
    )

    assert code == 0
    assert selected == [("voice_chat", "balanced")]
    assert result["selection"] == {
        "policy": "balanced",
        "model": "assistant-small-q4",
        "mode": "prod",
        "role": "balanced",
        "hardware_selector": "windows_amd64_gpu_nvidia_cuda",
    }
    assert [model["model"] for model in result["models"]] == ["assistant-small-q4"]


def test_verify_family_all_llm_keeps_full_catalog(monkeypatch, tmp_path: Path) -> None:
    model_file = tmp_path / "model.gguf"
    model_file.write_bytes(b"gguf")
    entry = ensure_models.ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "source": {"type": "huggingface", "repo_id": "org/m-GGUF", "file": "model.gguf"},
        },
    )
    monkeypatch.setattr(ensure_models, "list_models", lambda family: {entry.name: entry.config})

    code, result = ensure_models._verify_family(
        "llm",
        None,
        hardware_profile=HardwareProfile(os_name="windows", arch="amd64"),
        all_llm=True,
    )

    assert code == 0
    assert "selection" not in result
    assert [model["model"] for model in result["models"]] == ["assistant-small-q4"]
