"""What a GGUF file says about itself: size limits, sampling settings, and chat support."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_STRING, _ARRAY = 8, 9
_MAX_STRING_BYTES = 4 * 1024 * 1024
_MAX_KEYS = 4096
_SAMPLING_KEYS = {
    "general.sampling.temp": "temperature",
    "general.sampling.top_p": "top_p",
    "general.sampling.top_k": "top_k",
    "general.sampling.min_p": "min_p",
    "general.sampling.penalty_repeat": "repeat_penalty",
    "general.sampling.penalty_present": "presence_penalty",
}


@dataclass(frozen=True, slots=True)
class GgufDetails:
    architecture: str = ""
    name: str = ""
    size_label: str = ""
    license: str = ""
    context_length: int | None = None
    layer_count: int | None = None
    expert_count: int | None = None
    base_models: tuple[str, ...] = ()
    base_repositories: tuple[str, ...] = ()
    # Layers that guess ahead, when the model has its own drafter inside.
    draft_layers: int | None = None
    sampling: dict[str, float | int] = field(default_factory=dict)
    has_chat_template: bool = False


def read_gguf_details(path: Path) -> GgufDetails | None:
    """The file's own description, or None when it is not a readable GGUF."""
    try:
        stat = path.stat()
        return _read(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, struct.error):
        return None


def parse_gguf_header(data: bytes) -> GgufDetails | None:
    """What the start of a GGUF says, as far as it goes."""
    values: dict[str, Any] = {}
    try:
        _read_values(io.BytesIO(data), 1 << 62, values)
    except (ValueError, struct.error):
        # The bytes end inside the tokenizer tables, after the model's description.
        pass
    return _details(values) if values else None


@lru_cache(maxsize=256)
def _read(path: Path, _modified_ns: int, file_size: int) -> GgufDetails:
    values: dict[str, Any] = {}
    with path.open("rb", buffering=1024 * 1024) as stream:
        _read_values(stream, file_size, values)
    return _details(values)


def _read_values(stream: BinaryIO, file_size: int, values: dict[str, Any]) -> None:
    if stream.read(4) != b"GGUF":
        raise ValueError("not a GGUF file")
    version, _tensors, key_count = struct.unpack("<IQQ", _take(stream, 20))
    if version not in (2, 3) or key_count > _MAX_KEYS:
        raise ValueError("unsupported GGUF header")
    for _ in range(key_count):
        key = _string(stream)
        (kind,) = struct.unpack("<I", _take(stream, 4))
        values[key] = _value(stream, kind, file_size)


def _details(values: dict[str, Any]) -> GgufDetails:
    architecture = str(values.get("general.architecture") or "")
    return GgufDetails(
        architecture=architecture,
        name=str(values.get("general.name") or ""),
        size_label=str(values.get("general.size_label") or ""),
        license=str(values.get("general.license") or ""),
        context_length=_positive_int(values.get(f"{architecture}.context_length")),
        layer_count=_positive_int(values.get(f"{architecture}.block_count")),
        expert_count=_positive_int(values.get(f"{architecture}.expert_count")),
        base_models=_base_models(values, "name"),
        base_repositories=tuple(
            url.removeprefix("https://huggingface.co/").strip("/")
            for url in _base_models(values, "repo_url")
            if url.startswith("https://huggingface.co/")
        ),
        draft_layers=_positive_int(values.get(f"{architecture}.nextn_predict_layers")),
        sampling={
            name: round(values[key], 4)
            for key, name in _SAMPLING_KEYS.items()
            if isinstance(values.get(key), int | float)
        },
        has_chat_template=bool(values.get("tokenizer.chat_template")),
    )


def _base_models(values: dict[str, Any], field_name: str) -> tuple[str, ...]:
    return tuple(
        str(values[key])
        for index in range(_positive_int(values.get("general.base_model.count")) or 0)
        if (key := f"general.base_model.{index}.{field_name}") in values
    )


def _value(stream: BinaryIO, kind: int, file_size: int) -> Any:
    if kind in _SCALARS:
        layout = f"<{_SCALARS[kind]}"
        return struct.unpack(layout, _take(stream, struct.calcsize(layout)))[0]
    if kind == _STRING:
        return _string(stream)
    if kind == _ARRAY:
        # Arrays hold the tokenizer and per-layer tables, which nothing here needs.
        item_kind, count = struct.unpack("<IQ", _take(stream, 12))
        if count > file_size:
            raise ValueError("GGUF array is longer than its file")
        if item_kind in _SCALARS:
            stream.seek(count * struct.calcsize(f"<{_SCALARS[item_kind]}"), 1)
        elif item_kind == _STRING:
            for _ in range(count):
                (length,) = struct.unpack("<Q", _take(stream, 8))
                _take(stream, _checked(length))
        else:
            raise ValueError("unsupported GGUF array")
        return None
    raise ValueError(f"unsupported GGUF value type {kind}")


def _string(stream: BinaryIO) -> str:
    (length,) = struct.unpack("<Q", _take(stream, 8))
    return _take(stream, _checked(length)).decode("utf-8", errors="replace")


def _checked(length: int) -> int:
    if length > _MAX_STRING_BYTES:
        raise ValueError("GGUF string is too long")
    return length


def _take(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) < size:
        raise ValueError("GGUF header is truncated")
    return data


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
