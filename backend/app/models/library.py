"""The local models this computer can serve, and the settings each one is served with."""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.app.models.catalog import ModelCatalogError, ModelEntry, list_models, load_catalog
from backend.app.models.geniex_store import geniex_store, served_name, stored_model
from backend.app.models.gguf import GgufDetails, read_gguf_details

_SPLIT = re.compile(r"-(\d{5})-of-(\d{5})$", re.IGNORECASE)
_QUANT = re.compile(
    r"(?:^|[-_.])((?:UD-)?(?:IQ[1-4]_(?:XXS|XS|S|M|NL)|Q[2-8]_(?:K(?:_(?:S|M|L|XL))?|[01])"
    r"|NVFP4|MXFP4|BF16|F16|F32))(?=[-_.]|$)",
    re.IGNORECASE,
)

DEFAULT_MAX_TOKENS = 512
SAMPLING_FIELDS = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty", "presence_penalty")
_NUMBER_BOUNDS: dict[str, tuple[type, float, float]] = {
    "temperature": (float, 0, 2),
    "top_p": (float, 0.01, 1),
    "top_k": (int, 0, 500),
    "min_p": (float, 0, 1),
    "repeat_penalty": (float, 0.5, 2),
    "presence_penalty": (float, -2, 2),
    "max_tokens": (int, 32, 8192),
    "context_size": (int, 1024, 16_777_216),
    "gpu_layers": (int, 0, 999),
}
_CACHE_TYPES = ("f16", "q8_0")
SETTING_FIELDS = (*_NUMBER_BOUNDS, "cache_type")


class ModelSettingsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class LocalModel:
    entry: ModelEntry
    title: str
    quantization: str
    size_bytes: int
    store: str
    shipped: bool = False
    installed: bool = True
    details: GgufDetails | None = None

    @property
    def model_id(self) -> str:
        return self.entry.name

    @property
    def repository(self) -> str:
        return str(self.entry.source.get("repo_id") or "")


@dataclass(frozen=True, slots=True)
class ModelSettings:
    """What a model is served with, and where each value came from."""

    values: dict[str, Any]
    sources: dict[str, str]
    overrides: dict[str, Any] = field(default_factory=dict)


def hugging_face_cache() -> Path:
    """The cache `llama` and Hugging Face tools share."""
    for name in ("LLAMA_CACHE", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if value := os.environ.get(name):
            return Path(value)
    if value := os.environ.get("HF_HOME"):
        return Path(value) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def list_local_models(*, cache: Path | None = None) -> list[LocalModel]:
    """Shipped models first, then every chat GGUF in the Hugging Face cache and the GenieX store."""
    models = [_shipped_model(name, config) for name, config in list_models("llm").items()]
    known = {served_name(model.entry) for model in models if model.installed}
    found: dict[str, LocalModel] = {}
    for repository, weights, store in (
        *_cached_weights(cache or hugging_face_cache()),
        *_geniex_weights(geniex_store()),
    ):
        for model in _repository_models(repository, weights, store):
            if served_name(model.entry) not in known:
                # The two stores can hold the same file; the llama copy is listed and GenieX
                # still serves its own.
                found.setdefault(model.model_id, model)
    return [*models, *sorted(found.values(), key=lambda model: model.model_id.casefold())]


def resolve_settings(model: LocalModel, overrides: dict[str, Any] | None = None) -> ModelSettings:
    """The operator's value wins, then the file's own, then the model family's template."""
    layers: list[tuple[str, dict[str, Any]]] = [("default", {"max_tokens": DEFAULT_MAX_TOKENS})]
    if model.shipped:
        defaults = model.entry.config.get("generation_defaults", {})
        layers.append(("template", {key: defaults[key] for key in _NUMBER_BOUNDS if key in defaults}))
    else:
        layers.append(("template", _template(model)))
        layers.append(("file", dict(model.details.sampling) if model.details else {}))
    saved = dict(overrides or {})
    layers.append(("you", saved))
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for source, layer in layers:
        values.update(layer)
        sources.update(dict.fromkeys(layer, source))
    return ModelSettings(values=values, sources=sources, overrides=saved)


def validate_overrides(model: LocalModel, raw: dict[str, Any]) -> dict[str, Any]:
    """The operator's settings that are set, or an explanation of the first one that is wrong."""
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in SETTING_FIELDS:
            raise ModelSettingsError(f"unknown model setting: {key}")
        if value is None or value == "":
            continue
        if key == "cache_type":
            if value not in _CACHE_TYPES:
                raise ModelSettingsError(f"cache_type must be one of: {', '.join(_CACHE_TYPES)}")
            cleaned[key] = value
            continue
        kind, low, high = _NUMBER_BOUNDS[key]
        if key == "context_size" and model.details and model.details.context_length:
            high = model.details.context_length
        if isinstance(value, bool) or not isinstance(value, int | float) or (kind is int and value != int(value)):
            raise ModelSettingsError(f"{key} must be a {'whole ' if kind is int else ''}number")
        if not low <= value <= high:
            raise ModelSettingsError(f"{key} must be between {low:g} and {high:.0f}")
        cleaned[key] = kind(value)
    if cleaned.get("max_tokens", 0) >= cleaned.get("context_size", float("inf")):
        raise ModelSettingsError("max_tokens must be smaller than context_size")
    return cleaned


def generation_settings(model: LocalModel, settings: ModelSettings) -> dict[str, Any]:
    """The request fields every reply is generated with."""
    generation = {
        key: value
        for key, value in model.entry.config.get("generation_defaults", {}).items()
        if key not in _NUMBER_BOUNDS
    }
    for key in (*SAMPLING_FIELDS, "max_tokens"):
        if key in settings.values:
            generation[key] = settings.values[key]
    return generation


def launch_settings(model: LocalModel, settings: ModelSettings, launch: dict[str, Any]) -> dict[str, Any]:
    """The serve profile's launch options with this model's limits and the operator's choices."""
    adjusted = dict(launch)
    limit = model.details.context_length if model.details else None
    if "ctx_size" in adjusted and limit:
        adjusted["ctx_size"] = min(int(adjusted["ctx_size"]), limit)
    if "context_size" in settings.overrides:
        adjusted["ctx_size"] = settings.overrides["context_size"]
    # A profile without these options serves on a device or server that has no use for them.
    if "gpu_layers" in settings.overrides and adjusted.get("gpu_layers"):
        adjusted["gpu_layers"] = settings.overrides["gpu_layers"]
    if "cache_type" in settings.overrides and "cache_type_k" in adjusted:
        adjusted["cache_type_k"] = adjusted["cache_type_v"] = settings.overrides["cache_type"]
    return adjusted


def _template(model: LocalModel) -> dict[str, Any]:
    """The most specific family template matching the repository or a model it was made from."""
    names = [model.repository, model.title, *(model.details.base_models if model.details else ())]
    candidates = [re.sub(r"[\s_]+", "-", name).casefold() for name in names if name]
    templates = load_catalog("llm").get("templates", {})
    # The repository is checked before its base models, so a fine-tune can have its own template.
    for name in candidates:
        matches = [
            (len(pattern), template)
            for template in templates.values()
            for pattern in template["match"]
            if fnmatch.fnmatchcase(name, pattern)
        ]
        if matches:
            return dict(max(matches, key=lambda item: item[0])[1]["settings"])
    return {}


def _shipped_model(name: str, config: dict[str, Any]) -> LocalModel:
    entry = ModelEntry("llm", name, config)
    stored = stored_model(entry)
    path = entry.local_path if entry.local_path.is_file() else stored
    return LocalModel(
        entry=entry,
        title=str(entry.source.get("repo_id") or name).split("/")[-1].removesuffix("-GGUF"),
        quantization=str(config.get("quantization") or "").upper(),
        size_bytes=path.stat().st_size if path else int(entry.source.get("expected_size_mb", 0)) * 1_000_000,
        store="geniex" if path is not None and path == stored else "jarvis",
        shipped=True,
        installed=path is not None,
        details=read_gguf_details(path) if path else None,
    )


def _repository_models(repository: str, weights: list[Path], store: str) -> list[LocalModel]:
    models: list[LocalModel] = []
    taken: set[str] = set()
    for path in weights:
        split = _SPLIT.search(path.stem)
        if split and int(split.group(1)) != 1:
            continue
        parts = _split_parts(path, split) if split else [path]
        details = read_gguf_details(path)
        # Speech, embedding, and draft models have no chat template and cannot hold a conversation.
        if not all(part.is_file() for part in parts) or details is None or not details.has_chat_template:
            continue
        quantization = _quantization(path)
        if quantization in taken:
            quantization = path.stem
        taken.add(quantization)
        models.append(
            LocalModel(
                entry=_entry(repository, quantization, path),
                title=repository.split("/")[-1].removesuffix("-GGUF").removesuffix("-gguf"),
                quantization=quantization,
                size_bytes=sum(part.stat().st_size for part in parts),
                store=store,
                details=details,
            )
        )
    return models


def _entry(repository: str, quantization: str, path: Path) -> ModelEntry:
    shipped = next(iter(list_models("llm").values()), None)
    if shipped is None:
        raise ModelCatalogError("llm.yaml declares no models")
    defaults = shipped["generation_defaults"]
    return ModelEntry(
        "llm",
        f"{repository}:{quantization}",
        {
            "family": "llm",
            "runtime": "llama_cpp",
            "format": "gguf",
            "quantization": quantization,
            "local_path": str(path),
            "source": {"type": "huggingface", "repo_id": repository, "file": path.name},
            "routes": shipped["routes"],
            "serve_profiles": shipped["serve_profiles"],
            "generation_defaults": {key: value for key, value in defaults.items() if key not in _NUMBER_BOUNDS},
        },
    )


def _quantization(path: Path) -> str:
    for text in (_SPLIT.sub("", path.stem), path.parent.name):
        if match := _QUANT.search(text):
            return match.group(1).upper()
    return _SPLIT.sub("", path.stem)


def _split_parts(path: Path, split: re.Match[str]) -> list[Path]:
    prefix = path.stem[: split.start()]
    total = split.group(2)
    return [path.with_name(f"{prefix}-{index:05d}-of-{total}.gguf") for index in range(1, int(total) + 1)]


def _is_weights(path: Path) -> bool:
    name = path.name.casefold()
    return "mmproj" not in name and "imatrix" not in name and not name.startswith("mtp-")


def _cached_weights(root: Path) -> list[tuple[str, list[Path], str]]:
    found: list[tuple[str, list[Path], str]] = []
    for folder in sorted(root.glob("models--*--*")):
        snapshot = _snapshot(folder)
        if snapshot is None:
            continue
        owner, name = folder.name.removeprefix("models--").split("--", 1)
        weights = sorted(path for path in snapshot.rglob("*.gguf") if _is_weights(path))
        found.append((f"{owner}/{name}", weights, "huggingface"))
    return found


def _snapshot(folder: Path) -> Path | None:
    snapshots = folder / "snapshots"
    try:
        current = snapshots / (folder / "refs" / "main").read_text(encoding="utf-8").strip()
        if current != snapshots and current.is_dir():
            return current
    except OSError:
        pass
    others = [path for path in snapshots.glob("*") if path.is_dir()]
    return max(others, key=lambda path: path.stat().st_mtime, default=None)


def _geniex_weights(store: Path) -> list[tuple[str, list[Path], str]]:
    return [
        (
            f"{manifest.parent.parent.name}/{manifest.parent.name}",
            sorted(path for path in manifest.parent.glob("*.gguf") if _is_weights(path)),
            "geniex",
        )
        for manifest in sorted((store / "models").glob("*/*/geniex.json"))
    ]
