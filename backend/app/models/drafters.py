"""Drafters: small helper models that guess ahead so one particular model answers faster."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path, PurePath
from typing import Any

from backend.app.models.catalog import load_catalog
from backend.app.models.geniex_store import geniex_store
from backend.app.models.gguf import GgufDetails, read_gguf_details
from backend.app.models.library import (
    LocalModel,
    hugging_face_cache,
    is_drafter_name,
    snapshot_folders,
)

BUILT_IN = "built-in"
NO_DRAFTER = "none"

_MEBIBYTE = 1024**2


@dataclass(frozen=True, slots=True)
class _Method:
    label: str
    name: re.Pattern[str]
    option: str
    # How many tokens to guess, from the llama.cpp guide or the publisher's, unless a drafter has its own.
    draft_max: int
    # GPU memory beside the drafter's file at the contexts JARVIS serves.
    working_bytes: int


# Fastest first. `draft-dflash` runs whichever DFlash head the file holds.
_METHODS = (
    _Method("LiLiCorr", re.compile(r"lilicorr", re.IGNORECASE), "draft-lilicorr", 7, 1024 * _MEBIBYTE),
    _Method("DFlash2", re.compile(r"dflash2", re.IGNORECASE), "draft-dflash2", 7, 1024 * _MEBIBYTE),
    _Method("DSpark", re.compile(r"dspark", re.IGNORECASE), "draft-dspark", 7, 1024 * _MEBIBYTE),
    _Method("DFlash", re.compile(r"dflash", re.IGNORECASE), "draft-dflash", 15, 1024 * _MEBIBYTE),
    _Method("MTP", re.compile(r"(?:^|[-_.])mtp(?=[-_.]|$)", re.IGNORECASE), "draft-mtp", 2, 256 * _MEBIBYTE),
)
_SOURCES = ("model", "reviewed", BUILT_IN, "declared", "base")
_AUTOMATIC_SOURCES = frozenset({"model", "reviewed", BUILT_IN})


@dataclass(frozen=True, slots=True)
class Drafter:
    drafter_id: str
    repository: str
    file: str
    method: str
    option: str
    draft_max: int
    size_bytes: int
    # "model": published with the model. "reviewed": listed in llm_serving.yaml. "built-in": inside the model.
    # "declared": its publisher names this model. "base": made for the model this one was trained from.
    source: str
    target: str = ""
    path: Path | None = None
    # The store holding the file. JARVIS deletes drafters only from the Hugging Face cache.
    store: str = ""

    @property
    def installed(self) -> bool:
        return self.path is not None or self.drafter_id == BUILT_IN

    @property
    def automatic(self) -> bool:
        return self.source in _AUTOMATIC_SOURCES

    @property
    def memory_bytes(self) -> int:
        method = next(item for item in _METHODS if item.label == self.method)
        return self.size_bytes + method.working_bytes


def make_drafter(repository: str, file: str, size_bytes: int, source: str, target: str = "") -> Drafter | None:
    """A drafter file JARVIS can serve, or None when its name shows no method llama.cpp runs."""
    if not is_drafter_name(PurePath(file)):
        return None
    method = next((item for item in _METHODS if item.name.search(PurePath(file).stem)), None)
    if method is None:
        return None
    store, path = _on_this_computer(repository, file)
    return Drafter(
        drafter_id=f"{repository}/{file}",
        repository=repository,
        file=file,
        method=method.label,
        option=method.option,
        draft_max=method.draft_max,
        size_bytes=size_bytes,
        source=source,
        target=target,
        path=path,
        store=store,
    )


def _on_this_computer(repository: str, file: str) -> tuple[str, Path | None]:
    """The first readable copy in either store; it is served from there, never copied."""
    for store, folder in _repository_copies(repository):
        # GenieX can drop the folder a file has in its repository.
        for path in (folder / file, folder / PurePath(file).name):
            if read_gguf_details(path) is not None:
                return store, path
    return "", None


def _repository_copies(repository: str) -> Iterator[tuple[str, Path]]:
    """Each store holding files from this repository, and the folder they are in."""
    for folder in snapshot_folders(hugging_face_cache() / f"models--{repository.replace('/', '--')}"):
        yield "huggingface", folder
    if (folder := geniex_store() / "models" / repository).is_dir():
        yield "geniex", folder


def original_model(model: LocalModel) -> tuple[str, bool]:
    """The model this file was packaged from, and whether it is that model or one trained from it."""
    packaged = re.sub(r"-gguf$", "", model.repository, flags=re.IGNORECASE)
    bases = model.details.base_repositories if model.details else ()
    if not bases:
        return packaged, True
    name = packaged.split("/")[-1].casefold()
    return bases[0], name in {bases[0].split("/")[-1].casefold(), bases[0].replace("/", "_").casefold()}


def _local_drafter_repo_matches(model_stem: str, repo_name: str) -> bool:
    stem = re.sub(r"-gguf$", "", model_stem, flags=re.IGNORECASE).casefold()
    candidate = repo_name.split("/")[-1].casefold()
    return bool(
        re.match(rf"^{re.escape(stem)}-(?:dflash\d*|dspark\d*|eagle-?3|lilicorr|mtp|draft)(?=[-_.]|$)", candidate)
    )


def _cached_matching_drafters(model: LocalModel, target: str) -> list[Drafter]:
    """Drafters already downloaded into the Hugging Face cache named after this model."""
    target_stem = target.split("/")[-1]
    model_stem = model.repository.split("/")[-1]
    found: list[Drafter] = []
    cache_root = hugging_face_cache()
    if not cache_root.is_dir():
        return found
    for repo_dir in sorted(cache_root.glob("models--*--*")):
        owner, name = repo_dir.name.removeprefix("models--").split("--", 1)
        repo = f"{owner}/{name}"
        if repo.casefold() == model.repository.casefold():
            continue
        if not (
            _local_drafter_repo_matches(target_stem, repo)
            or _local_drafter_repo_matches(model_stem, repo)
        ):
            continue
        for folder in snapshot_folders(repo_dir):
            for path in sorted(folder.rglob("*.gguf")):
                drafter = make_drafter(repo, path.relative_to(folder).as_posix(), path.stat().st_size, "declared", target)
                if drafter is not None:
                    found.append(drafter)
    return found


def known_drafters(model: LocalModel) -> list[Drafter]:
    """The drafters this computer knows of without asking Hugging Face, best first."""
    found = [
        make_drafter(model.repository, path.relative_to(folder).as_posix(), path.stat().st_size, "model")
        for _store, folder in _repository_copies(model.repository)
        for path in folder.rglob("*.gguf")
    ]
    target, exact = original_model(model)
    for name, entry in load_catalog("llm_serving").get("drafters", {}).items():
        if name.casefold() == target.casefold():
            found.append(_reviewed(name, entry, exact))
    found.extend(_cached_matching_drafters(model, target))
    if model.details:
        found.append(_built_in(model.details))
    return ranked(drafter for drafter in found if drafter)


def ranked(drafters: Iterable[Drafter]) -> list[Drafter]:
    """One drafter of each method from each repository, in the order they should be tried."""
    labels = [method.label for method in _METHODS]
    ordered = sorted(
        drafters,
        # The smaller of two equal choices downloads faster and leaves more GPU memory.
        key=lambda item: (_SOURCES.index(item.source), labels.index(item.method), item.size_bytes),
    )
    kept: dict[tuple[str, str], Drafter] = {}
    for drafter in ordered:
        key = (drafter.repository.casefold(), drafter.method)
        first = kept.setdefault(key, drafter)
        if drafter.installed and not first.installed and drafter.source == first.source:
            kept[key] = drafter
    return list(kept.values())


def recommended_drafter(drafters: list[Drafter]) -> Drafter | None:
    return next((drafter for drafter in drafters if drafter.automatic), None)


def selected_drafter(model: LocalModel, choice: str | None) -> Drafter | None:
    """The drafter a model is served with: the operator's, or the best one on this computer."""
    if choice == NO_DRAFTER:
        return None
    known = known_drafters(model)
    if choice is None:
        return next((drafter for drafter in known if drafter.automatic and drafter.installed), None)
    drafter = next((item for item in known if item.drafter_id == choice), None) or installed_drafter(choice)
    return drafter if drafter and drafter.installed else None


def installed_drafter(drafter_id: str) -> Drafter | None:
    owner, _, rest = drafter_id.partition("/")
    name, _, file = rest.partition("/")
    path = _on_this_computer(f"{owner}/{name}", file)[1] if file else None
    return make_drafter(f"{owner}/{name}", file, path.stat().st_size, "declared") if path else None


def drafter_options(drafter: Drafter) -> dict[str, Any]:
    """The llama.cpp options that load a drafter beside its model on the GPU."""
    options: dict[str, Any] = {"spec-type": drafter.option, "spec-draft-n-max": drafter.draft_max}
    if drafter.path is not None:
        options |= {"spec-draft-model": drafter.path.as_posix(), "spec-draft-ngl": "all"}
    return options


def _reviewed(target: str, entry: dict[str, Any], exact: bool) -> Drafter | None:
    drafter = make_drafter(
        str(entry["repo_id"]),
        str(entry["file"]),
        int(entry["size_mb"]) * 1_000_000,
        "reviewed" if exact else "base",
        target,
    )
    return replace(drafter, draft_max=int(entry["draft_max"])) if drafter else None


def _built_in(details: GgufDetails) -> Drafter | None:
    if not details.draft_layers:
        return None
    method = next(item for item in _METHODS if item.label == "MTP")
    return Drafter(BUILT_IN, "", "", method.label, method.option, method.draft_max, 0, BUILT_IN)

