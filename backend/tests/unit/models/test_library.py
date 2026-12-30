from __future__ import annotations

import struct
from pathlib import Path

import pytest
from backend.app.models import library
from backend.app.models.gguf import parse_gguf_header, read_gguf_details
from backend.app.models.library import (
    ModelSettingsError,
    generation_settings,
    launch_settings,
    list_local_models,
    resolve_settings,
    validate_overrides,
)


def _text(value: str) -> bytes:
    data = value.encode()
    return struct.pack("<Q", len(data)) + data


def write_gguf(path: Path, **extra: str | int | float) -> Path:
    """A real GGUF header without tensors; `__` in a key stands for a dot."""
    values: dict[str, str | int | float | list[str]] = {
        "general.architecture": "test",
        "tokenizer.tokens": ["a", "bc"],
        "tokenizer.chat_template": "{{ messages }}",
        "test.context_length": 8192,
        **{key.replace("__", "."): value for key, value in extra.items()},
    }
    body = b""
    for key, value in values.items():
        body += _text(key)
        if isinstance(value, str):
            body += struct.pack("<I", 8) + _text(value)
        elif isinstance(value, list):
            body += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(map(_text, value))
        elif isinstance(value, float):
            body += struct.pack("<If", 6, value)
        else:
            body += struct.pack("<II", 4, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(values)) + body)
    return path


@pytest.fixture
def cache(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(library, "geniex_store", lambda: tmp_path / "geniex")
    return tmp_path / "hub"


def _snapshot(cache: Path, repository: str) -> Path:
    folder = cache / f"models--{repository.replace('/', '--')}"
    (folder / "refs").mkdir(parents=True, exist_ok=True)
    (folder / "refs" / "main").write_text("abc", encoding="utf-8")
    return folder / "snapshots" / "abc"


def _cached(cache: Path):
    return {model.model_id: model for model in list_local_models(cache=cache)}


def test_a_truncated_or_foreign_file_has_no_details(tmp_path: Path) -> None:
    whole = write_gguf(tmp_path / "whole.gguf").read_bytes()
    (tmp_path / "cut.gguf").write_bytes(whole[:-3])
    (tmp_path / "other.gguf").write_bytes(b"not a model")

    assert read_gguf_details(tmp_path / "cut.gguf") is None
    assert read_gguf_details(tmp_path / "other.gguf") is None
    assert read_gguf_details(tmp_path / "missing.gguf") is None


def test_library_lists_each_chat_quantization_and_skips_the_rest(cache: Path, tmp_path: Path) -> None:
    snapshot = _snapshot(cache, "org/Some-Model-GGUF")
    write_gguf(snapshot / "Some-Model-Q4_K_M.gguf")
    write_gguf(snapshot / "Some-Model-UD-Q5_K_XL.gguf")
    write_gguf(snapshot / "mmproj-F16.gguf")
    write_gguf(snapshot / "Some-Model-MTP-Q4_0.gguf", general__architecture="gemma4-assistant")
    write_gguf(snapshot / "Some-Model-Q8_0-00001-of-00002.gguf")
    write_gguf(_snapshot(cache, "org/Embedder") / "embed-F16.gguf", tokenizer__chat_template="")
    stored = tmp_path / "geniex" / "models" / "org" / "Npu-GGUF"
    write_gguf(stored / "Npu-Q4_0.gguf")
    (stored / "geniex.json").write_text("{}", encoding="utf-8")

    models = _cached(cache)

    # The split file's second part is missing, so it cannot be served.
    assert set(models) == {
        "org/Some-Model-GGUF:Q4_K_M",
        "org/Some-Model-GGUF:UD-Q5_K_XL",
        "org/Npu-GGUF:Q4_0",
    }
    assert models["org/Npu-GGUF:Q4_0"].store == "geniex"
    assert models["org/Some-Model-GGUF:Q4_K_M"].title == "Some-Model"


def test_settings_come_from_the_operator_then_the_file_then_the_template(cache: Path) -> None:
    write_gguf(
        _snapshot(cache, "org/Fine-Tune") / "Fine-Tune-Q4_K_M.gguf",
        general__base_model__count=1,
        general__base_model__0__name="Qwen3 8B",
        general__sampling__temp=0.25,
    )
    model = _cached(cache)["org/Fine-Tune:Q4_K_M"]

    settings = resolve_settings(model, {"top_k": 5, "context_size": 4096})

    assert settings.values["temperature"] == 0.25
    assert settings.sources["temperature"] == "file"
    assert settings.values["top_p"] == 0.8
    assert settings.sources["top_p"] == "template"
    assert settings.values["top_k"] == 5
    assert settings.sources["top_k"] == "you"
    generation = generation_settings(model, settings)
    assert generation["top_k"] == 5
    assert generation["chat_template_kwargs"] == {"enable_thinking": False}
    assert generation["stop"] == ["\nUser:", "\nAssistant:"]
    assert "context_size" not in generation
    launch = {"ctx_size": 16384, "gpu_layers": 999}
    assert launch_settings(model, settings, launch)["ctx_size"] == 4096
    # Without a choice, the device's context is held to what the model supports.
    assert launch_settings(model, resolve_settings(model), launch)["ctx_size"] == 8192
    assert launch_settings(model, resolve_settings(model), {"ctx_size": 0})["ctx_size"] == 8192


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"seed": 1}, "unknown model setting"),
        ({"temperature": 9}, "between 0 and 2"),
        ({"temperature": True}, "must be a number"),
        ({"top_k": 1.5}, "whole number"),
        ({"context_size": 9000}, "between 1024 and 8192"),
        ({"cache_type": "q2"}, "must be one of"),
        ({"max_tokens": 4096, "context_size": 2048}, "smaller than context_size"),
    ],
)
def test_a_setting_the_model_cannot_use_is_refused(cache: Path, raw: dict, message: str) -> None:
    write_gguf(_snapshot(cache, "org/M") / "M-Q4_K_M.gguf")
    model = _cached(cache)["org/M:Q4_K_M"]

    with pytest.raises(ModelSettingsError, match=message):
        validate_overrides(model, raw)

    assert validate_overrides(model, {"temperature": 1, "top_k": None, "top_p": ""}) == {"temperature": 1.0}


def test_a_version_from_an_older_revision_is_still_listed(cache: Path) -> None:
    current = _snapshot(cache, "org/M")
    write_gguf(current / "M-Q4_K_M.gguf")
    write_gguf(current.parent / "older" / "M-Q8_0.gguf")

    assert set(_cached(cache)) == {"org/M:Q4_K_M", "org/M:Q8_0"}


def test_the_start_of_a_file_is_enough_to_describe_it(tmp_path: Path) -> None:
    data = write_gguf(tmp_path / "m.gguf", general__size_label="8B").read_bytes()

    details = parse_gguf_header(data[: data.index(b"tokenizer.tokens") + 30])

    assert details is not None
    assert details.architecture == "test"
    assert parse_gguf_header(b"not a model") is None


def test_non_chat_ggufs_are_excluded(cache: Path) -> None:
    from backend.app.models.gguf import GgufDetails, is_chat_compatible

    assert is_chat_compatible(GgufDetails(architecture="qwen35", has_chat_template=True))
    assert not is_chat_compatible(GgufDetails(architecture="bert", has_chat_template=True))
    assert not is_chat_compatible(GgufDetails(architecture="whisper", has_chat_template=True))
    assert not is_chat_compatible(GgufDetails(architecture="qwen2", pooling_type=1, has_chat_template=True))
    assert not is_chat_compatible(GgufDetails(architecture="llama", general_type="embedding", has_chat_template=True))

    write_gguf(_snapshot(cache, "org/Chat") / "Chat-Q4_K_M.gguf")
    write_gguf(_snapshot(cache, "org/Embed") / "Embed-Q4_K_M.gguf", general__architecture="bert")
    write_gguf(_snapshot(cache, "org/Audio") / "Audio-Q4_K_M.gguf", general__architecture="whisper")

    assert set(_cached(cache)) == {"org/Chat:Q4_K_M"}
