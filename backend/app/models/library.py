"""The local models this computer can serve, and the settings each one is served with."""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, TypeVar

from backend.app.models.catalog import ModelEntry, load_catalog
from backend.app.models.geniex_store import geniex_store
from backend.app.models.gguf import GgufDetails, read_gguf_details

_SPLIT = re.compile(r"-(\d{5})-of-(\d{5})$", re.IGNORECASE)
_AnyPath = TypeVar("_AnyPath", bound=PurePath)
_QUANT = re.compile(
    r"(?:^|[-_.])((?:UD-)?(?:IQ[1-4]_(?:XXS|XS|S|M|NL)|Q[2-8]_(?:K(?:_(?:S|M|L|XL))?|[01])"
    r"|NVFP4|MXFP4|BF16|F16|F32))(?=[-_.]|$)",
    re.IGNORECASE,
)

DEFAULT_MAX_TOKENS = 1024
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
_MOE_MODES = ("auto", "gpu", "cpu_experts")
SETTING_FIELDS = (*_NUMBER_BOUNDS, "cache_type", "drafter", "moe_mode", "moe_cache_mib", "moe_cache_cpu_share", "n_cpu_moe")
_MOE_NUMBER_BOUNDS: dict[str, tuple[type, float, float]] = {
    "moe_cache_mib": (int, 0, 65536),
    "moe_cache_cpu_share": (float, 0.0, 1.0),
    "n_cpu_moe": (int, 0, 512),
}
# Every reply is generated without thinking and stops before a next turn begins.
_GENERATION_DEFAULTS: dict[str, Any] = {
    "chat_template_kwargs": {"enable_thinking": False},
    "stop": ["\nUser:", "\nAssistant:"],
}


class ModelSettingsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class LocalModel:
    entry: ModelEntry
    title: str
    quantization: str
    size_bytes: int
    store: str
    details: GgufDetails | None = None
    files: tuple[Path, ...] = ()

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


def repository_folder(repository: str) -> Path:
    return hugging_face_cache() / f"models--{repository.replace('/', '--')}"


# A drafter guesses ahead for one particular model and cannot answer on its own. "MTP" counts only
# at the start of a name: elsewhere it marks a full model with its drafter built in.
_DRAFTER_NAME = re.compile(
    r"^mtp[-_.]|(?:^|[-_.])(?:dflash\d*|dspark\d*|eagle-?3|lilicorr|draft|drafter|fastmtp)(?=[-_.]|$)", re.IGNORECASE
)
_DRAFTER_ARCHITECTURE = re.compile(r"^(?:dflash.*|eagle3|.*-assistant)$")
_PLAIN_SIZE = re.compile(r"^(\d+(?:\.\d+)?)([BM])$", re.IGNORECASE)


def is_drafter_name(path: PurePath) -> bool:
    return _DRAFTER_NAME.search(path.stem) is not None


def is_weights(path: PurePath) -> bool:
    """Whether a file's name fits a model, not a vision part, drafter, or calibration data."""
    name = path.name.casefold()
    if "mmproj" in name or is_drafter_name(path):
        return False
    # Calibration data has no quantization; a model's name can mention the data it was made with.
    return "imatrix" not in name or _QUANT.search(path.stem) is not None


def is_drafter(details: GgufDetails, size_bytes: int) -> bool:
    """What the header shows when the name does not."""
    if _DRAFTER_ARCHITECTURE.match(details.architecture):
        return True
    # A drafter can carry its model's own description, but holds under one bit for each parameter.
    size = _PLAIN_SIZE.match(details.size_label)
    parameters = float(size.group(1)) * (1e9 if size.group(2).upper() == "B" else 1e6) if size else 0
    return size_bytes * 8 < parameters


def gguf_versions(paths: Iterable[_AnyPath]) -> dict[str, list[_AnyPath]]:
    """Files grouped by quantization, with the parts of a split file together in order."""
    groups: dict[tuple[PurePath, str], list[_AnyPath]] = {}
    for path in sorted(paths):
        groups.setdefault((path.parent, _SPLIT.sub("", path.stem)), []).append(path)
    versions: dict[str, list[_AnyPath]] = {}
    for (_folder, stem), files in groups.items():
        quantization = _quantization(files[0])
        versions[stem if quantization in versions else quantization] = files
    return versions


def default_model_id() -> str:
    """The `repo:QUANT` that answers until the operator chooses a model."""
    return str(load_catalog("llm_serving")["default"])


def list_local_models(*, cache: Path | None = None) -> list[LocalModel]:
    """Every chat GGUF in the Hugging Face cache and the GenieX store."""
    found: dict[str, LocalModel] = {}
    for repository, weights, store in (
        *_cached_weights(cache or hugging_face_cache()),
        *_geniex_weights(geniex_store()),
    ):
        for model in _repository_models(repository, weights, store):
            # The two stores can hold the same file; the llama copy is listed and GenieX
            # still serves its own.
            found.setdefault(model.model_id, model)
    return sorted(found.values(), key=lambda model: model.model_id.casefold())


def resolve_settings(model: LocalModel, overrides: dict[str, Any] | None = None) -> ModelSettings:
    """The operator's value wins, then the file's own, then the model family's template."""
    layers: list[tuple[str, dict[str, Any]]] = [("default", {"max_tokens": DEFAULT_MAX_TOKENS})]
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
        if key == "drafter":
            cleaned[key] = str(value)
            continue
        if key == "moe_mode":
            if value not in _MOE_MODES:
                raise ModelSettingsError(f"moe_mode must be one of: {', '.join(_MOE_MODES)}")
            if value != "auto":
                cleaned[key] = value
            continue
        kind, low, high = _MOE_NUMBER_BOUNDS.get(key) or _NUMBER_BOUNDS[key]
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
    generation = dict(model.entry.config.get("generation_defaults", {}))
    for key in (*SAMPLING_FIELDS, "max_tokens"):
        if key in settings.values:
            generation[key] = settings.values[key]
    return generation


def launch_settings(model: LocalModel, settings: ModelSettings, launch: dict[str, Any]) -> dict[str, Any]:
    """The device's launch options with this model's limits and the operator's choices."""
    adjusted = dict(launch)
    limit = model.details.context_length if model.details else None
    if "ctx_size" in adjusted and limit:
        adjusted["ctx_size"] = min(int(adjusted["ctx_size"]) or limit, limit)
    if "context_size" in settings.overrides:
        adjusted["ctx_size"] = settings.overrides["context_size"]
    # A device without these options serves on a device or server that has no use for them.
    if "gpu_layers" in settings.overrides and adjusted.get("gpu_layers"):
        adjusted["gpu_layers"] = settings.overrides["gpu_layers"]
    if "cache_type" in settings.overrides and "cache_type_k" in adjusted:
        adjusted["cache_type_k"] = adjusted["cache_type_v"] = settings.overrides["cache_type"]
    if adjusted.get("device") != "none" and adjusted.get("device") != "npu":
        if settings.overrides.get("moe_mode") == "cpu_experts" and "n_cpu_moe" not in settings.overrides:
            adjusted["cpu_moe"] = True
        if "n_cpu_moe" in settings.overrides:
            adjusted["n_cpu_moe"] = settings.overrides["n_cpu_moe"]
        if "moe_cache_mib" in settings.overrides:
            adjusted["moe_cache_mib"] = settings.overrides["moe_cache_mib"]
        if "moe_cache_cpu_share" in settings.overrides:
            adjusted["moe_cache_cpu_share"] = settings.overrides["moe_cache_cpu_share"]
    return adjusted


def _template(model: LocalModel) -> dict[str, Any]:
    """The most specific family template matching the repository or a model it was made from."""
    names = [model.repository, model.title, *(model.details.base_models if model.details else ())]
    candidates = [re.sub(r"[\s_]+", "-", name).casefold() for name in names if name]
    templates = load_catalog("llm_serving").get("templates", {})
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


def _repository_models(repository: str, weights: list[Path], store: str) -> list[LocalModel]:
    models: list[LocalModel] = []
    for quantization, parts in gguf_versions(weights).items():
        path = parts[0]
        split = _SPLIT.search(path.stem)
        details = read_gguf_details(path)
        # Speech and embedding models have no chat template and cannot hold a conversation.
        if (split and len(parts) != int(split.group(2))) or details is None or not details.has_chat_template:
            continue
        size_bytes = sum(part.stat().st_size for part in parts)
        if is_drafter(details, size_bytes):
            continue
        models.append(
            LocalModel(
                entry=_entry(repository, quantization, path),
                title=repository.split("/")[-1].removesuffix("-GGUF").removesuffix("-gguf"),
                quantization=quantization,
                size_bytes=size_bytes,
                store=store,
                details=details,
                files=tuple(parts),
            )
        )
    return models


def _entry(repository: str, quantization: str, path: Path) -> ModelEntry:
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
            "generation_defaults": dict(_GENERATION_DEFAULTS),
        },
    )


def _quantization(path: PurePath) -> str:
    for text in (_SPLIT.sub("", path.stem), path.parent.name):
        if match := _QUANT.search(text):
            return match.group(1).upper()
    return _SPLIT.sub("", path.stem)


def _cached_weights(root: Path) -> list[tuple[str, list[Path], str]]:
    found: list[tuple[str, list[Path], str]] = []
    for folder in sorted(root.glob("models--*--*")):
        owner, name = folder.name.removeprefix("models--").split("--", 1)
        weights: dict[Path, Path] = {}
        for snapshot in snapshot_folders(folder):
            for path in snapshot.rglob("*.gguf"):
                # A version downloaded before the repository last changed is still on this computer.
                if is_weights(path):
                    weights.setdefault(path.relative_to(snapshot), path)
        found.append((f"{owner}/{name}", list(weights.values()), "huggingface"))
    return found


def snapshot_folders(folder: Path) -> list[Path]:
    """The repository's revisions on this computer, the current one first."""
    try:
        current = (folder / "refs" / "main").read_text(encoding="utf-8").strip()
    except OSError:
        current = ""
    found = [path for path in (folder / "snapshots").glob("*") if path.is_dir()]
    return sorted(found, key=lambda path: (path.name == current, path.stat().st_mtime), reverse=True)


def _geniex_weights(store: Path) -> list[tuple[str, list[Path], str]]:
    return [
        (
            f"{manifest.parent.parent.name}/{manifest.parent.name}",
            sorted(path for path in manifest.parent.glob("*.gguf") if is_weights(path)),
            "geniex",
        )
        for manifest in sorted((store / "models").glob("*/*/geniex.json"))
    ]
