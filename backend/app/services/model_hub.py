"""Search Hugging Face for chat models and describe what a repository offers this computer."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any, Literal

import httpx
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.llama_runtime import host_servers, memory_fit
from backend.app.models.catalog import load_catalog
from backend.app.models.drafters import (
    Drafter,
    _cached_matching_drafters,
    _repository_copies,
    _reviewed,
    make_drafter,
    original_model,
    ranked,
    recommended_drafter,
)
from backend.app.models.gguf import GgufDetails, parse_gguf_header
from backend.app.models.library import LocalModel, gguf_versions, is_drafter, is_weights
from backend.app.services.secret_store import SecretStore
from huggingface_hub import HfApi, get_token, hf_hub_url
from huggingface_hub.errors import (
    GatedRepoError,
    HfHubHTTPError,
    HFValidationError,
    RepositoryNotFoundError,
)
from huggingface_hub.utils import build_hf_headers

SearchOrder = Literal["trending_score", "downloads", "likes", "last_modified"]

TOKEN_OWNER = "service:huggingface"
_TOKEN_NAME = "token"
_SEARCH_LIMIT = 100
_SEARCH_RESULT_MAX = 60
# The file describes itself in its first few kilobytes; the tokenizer tables that follow are skipped.
_HEADER_BYTES = 256 * 1024
_TIMEOUT_SECONDS = 15.0
_COMPANION_ARCHITECTURES = frozenset({"dflash", "eagle3", "clip"})
_UNCOMPRESSED = frozenset({"F32", "F16", "BF16"})
# Below four bits answers get noticeably worse, so a smaller version is offered but never suggested.
_LOW_BITS = re.compile(r"Q[1-3]_")
_MOE_NAME = re.compile(r"-A\d+B\b|moe", re.IGNORECASE)
# Room for the conversation beside the model on the GPU.
_CONTEXT_BYTES = 2 * 1024**3
# A drafter list is read again each time a setting changes, but publishers rarely change it.
_DRAFTER_LIST_SECONDS = 600.0
_DRAFTER_LIST_MAX_ENTRIES = 64
_DRAFTER_REPOSITORIES = 6
_drafter_lists_lock = threading.Lock()
_drafter_lists: dict[str, tuple[float, list[tuple[str, str, int, str, str]]]] = {}


class ModelHubError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class HubModel:
    repository: str
    downloads: int
    likes: int
    updated_at: str | None
    gated: bool
    architecture: str | None
    parameters: int | None
    context_length: int | None
    is_moe: bool = False


@dataclass(frozen=True, slots=True)
class HubVersion:
    quantization: str
    files: tuple[str, ...]
    size_bytes: int
    fit: str
    recommended: bool = False
    installed_model_id: str | None = None


@dataclass(frozen=True, slots=True)
class HubRepository:
    model: HubModel
    license: str | None
    base_models: tuple[str, ...]
    details: GgufDetails | None
    versions: list[HubVersion] = field(default_factory=list)
    drafters: list[Drafter] = field(default_factory=list)
    recommended_drafter_id: str | None = None


class ModelHub:
    def __init__(self, store: SecretStore) -> None:
        self._store = store

    def token(self) -> str | None:
        """The token saved in JARVIS, or the one this computer already uses for Hugging Face."""
        return self._store.read_secret(TOKEN_OWNER, _TOKEN_NAME) or get_token()

    def token_source(self) -> str | None:
        if self._store.has_secret(TOKEN_OWNER, _TOKEN_NAME):
            return "jarvis"
        return "computer" if get_token() else None

    def save_token(self, token: str) -> None:
        cleaned = token.strip()
        if not cleaned:
            raise ModelHubError("Enter a Hugging Face token.")
        try:
            HfApi(token=cleaned).whoami()
        except HfHubHTTPError as exc:
            if exc.response is not None and exc.response.status_code in {401, 403}:
                raise ModelHubError("Hugging Face did not accept this token.") from exc
            raise ModelHubError("The token could not be checked with Hugging Face.") from exc
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise ModelHubError("Hugging Face could not be reached to check the token.") from exc
        self._store.write_secret(TOKEN_OWNER, _TOKEN_NAME, cleaned)

    def remove_token(self) -> None:
        self._store.delete_secret(TOKEN_OWNER, _TOKEN_NAME)

    def search(self, query: str, order: SearchOrder) -> list[HubModel]:
        with _hub_errors(query):
            found = HfApi(token=self._api_token()).list_models(
                search=_search_text(query) or None,
                filter="gguf",
                sort=order,
                limit=_SEARCH_LIMIT,
                expand=["downloads", "likes", "gated", "gguf", "lastModified", "siblings"],
            )
            models = [_hub_model(info) for info in found if _can_chat(info)]
            return models[:_SEARCH_RESULT_MAX]

    def repository(
        self,
        repository: str,
        profile: HardwareProfile,
        installed: list[LocalModel],
        *,
        include_drafters: bool = True,
    ) -> HubRepository:
        token = self._api_token()
        with _hub_errors(repository):
            info = HfApi(token=token).model_info(repository, files_metadata=True, timeout=_TIMEOUT_SECONDS)
        sizes = {sibling.rfilename: int(sibling.size or 0) for sibling in info.siblings or []}
        weights = [PurePosixPath(name) for name in sizes if name.endswith(".gguf")]
        local = {
            str(model.entry.source.get("file")): model.model_id
            for model in installed
            if model.repository.casefold() == info.id.casefold()
        }
        is_moe = bool(_MOE_NAME.search(info.id))
        versions = [
            HubVersion(
                quantization=quantization,
                files=tuple(str(file) for file in files),
                size_bytes=(size := sum(sizes[str(file)] for file in files)),
                fit=download_fit(profile, size, is_moe=is_moe),
                installed_model_id=local.get(files[0].name),
            )
            for quantization, files in gguf_versions(path for path in weights if is_weights(path)).items()
        ]
        versions.sort(key=lambda version: version.size_bytes)
        card: dict[str, Any] = info.card_data.to_dict() if info.card_data else {}
        details = None
        # A drafter is far smaller than its model, so only the smallest files can be one.
        while versions:
            details = _remote_details(info.id, str(info.sha), versions[0].files[0], token)
            if details is None or not is_drafter(details, versions[0].size_bytes):
                break
            versions.pop(0)
        if details and details.expert_count and not is_moe:
            versions = [
                replace(version, fit=download_fit(profile, version.size_bytes, is_moe=True))
                for version in versions
            ]
        base = card.get("base_model") or []
        base_models = tuple([base] if isinstance(base, str) else base)
        drafters = self._repository_drafters(info, details, base_models) if include_drafters else []
        recommended = recommended_drafter(drafters)
        return HubRepository(
            model=_described_by_file(_hub_model(info), details),
            license=str(card.get("license_name") or card.get("license") or "") or None,
            base_models=base_models,
            details=details,
            versions=_with_recommendation(versions, profile),
            drafters=drafters,
            recommended_drafter_id=recommended.drafter_id if recommended else None,
        )

    def _repository_drafters(
        self, info: Any, details: GgufDetails | None, base_models: tuple[str, ...]
    ) -> list[Drafter]:
        target, exact = _target_model(info.id, details, base_models)
        now = time.monotonic()
        with _drafter_lists_lock:
            read_at, cached = _drafter_lists.get(info.id, (0.0, []))
        if not read_at or now - read_at > _DRAFTER_LIST_SECONDS:
            try:
                cached = self._published_drafters_for(info, target, exact)
            except (ModelHubError, HfHubHTTPError, httpx.HTTPError, OSError):
                cached = [(info.id, file, size, "model", "") for file, size in _gguf_sizes(info).items()]
            else:
                with _drafter_lists_lock:
                    if len(_drafter_lists) >= _DRAFTER_LIST_MAX_ENTRIES and info.id not in _drafter_lists:
                        oldest = min(_drafter_lists, key=lambda key: _drafter_lists[key][0])
                        _drafter_lists.pop(oldest, None)
                    _drafter_lists[info.id] = (time.monotonic(), cached)
        found = [drafter for item in cached if (drafter := make_drafter(*item))]
        for name, entry in load_catalog("llm_serving").get("drafters", {}).items():
            if name.casefold() == target.casefold():
                reviewed = _reviewed(name, entry, exact)
                if reviewed is not None:
                    found.append(reviewed)
        target_stem = target.split("/")[-1]
        model_stem = info.id.split("/")[-1]
        for store, folder in _repository_copies(info.id):
            del store
            for path in folder.rglob("*.gguf"):
                own = make_drafter(info.id, path.relative_to(folder).as_posix(), path.stat().st_size, "model")
                if own is not None:
                    found.append(own)
        found.extend(_cached_matching_drafters_for_stems(info.id, target, (target_stem, model_stem)))
        return ranked(found)

    def drafters(self, model: LocalModel) -> list[Drafter]:
        """Drafters published with this model, or whose publisher declares them made for it."""
        now = time.monotonic()
        with _drafter_lists_lock:
            read_at, found = _drafter_lists.get(model.repository, (0.0, []))
        if not read_at or now - read_at > _DRAFTER_LIST_SECONDS:
            with _hub_errors(model.repository):
                found = self._published_drafters(model)
            with _drafter_lists_lock:
                if len(_drafter_lists) >= _DRAFTER_LIST_MAX_ENTRIES and model.repository not in _drafter_lists:
                    oldest = min(_drafter_lists, key=lambda key: _drafter_lists[key][0])
                    _drafter_lists.pop(oldest, None)
                _drafter_lists[model.repository] = (time.monotonic(), found)
        return [drafter for item in found if (drafter := make_drafter(*item))]

    def drafter(self, drafter_id: str) -> Drafter:
        repository, file = "/".join(drafter_id.split("/")[:2]), "/".join(drafter_id.split("/")[2:])
        with _hub_errors(repository):
            info = HfApi(token=self._api_token()).model_info(
                repository, files_metadata=True, timeout=_TIMEOUT_SECONDS
            )
        size = _gguf_sizes(info).get(file)
        drafter = make_drafter(info.id, file, size, "declared") if size else None
        if drafter is None:
            raise ModelHubError(f"{repository} has no drafter named {file or 'that'}.")
        return drafter

    def _published_drafters(self, model: LocalModel) -> list[tuple[str, str, int, str, str]]:
        api = HfApi(token=self._api_token())
        own = api.model_info(model.repository, files_metadata=True, timeout=_TIMEOUT_SECONDS)
        target, exact = original_model(model)
        return self._published_drafters_for(own, target, exact)

    def _published_drafters_for(
        self, own: Any, target: str, exact: bool
    ) -> list[tuple[str, str, int, str, str]]:
        api = HfApi(token=self._api_token())
        found = [(own.id, file, size, "model", "") for file, size in _gguf_sizes(own).items()]
        try:
            # Declarations are matched exactly, and a model file can spell the name differently.
            target = api.model_info(target, timeout=_TIMEOUT_SECONDS).id
        except RepositoryNotFoundError:
            return found
        if not hasattr(api, "list_models"):
            return found
        declared = api.list_models(
            filter=[f"base_model:drafter:{target}", "gguf"], sort="downloads", expand=["tags"],
            limit=_DRAFTER_REPOSITORIES,
        )
        for item in declared:
            if "superseded" in (item.tags or []):
                continue
            info = api.model_info(item.id, files_metadata=True, timeout=_TIMEOUT_SECONDS)
            source = "declared" if exact else "base"
            found.extend((info.id, file, size, source, target) for file, size in _gguf_sizes(info).items())
        return found

    def _api_token(self) -> str | bool:
        # False keeps the library from looking for a token again after none was found.
        return self.token() or False


def _gguf_sizes(info: Any) -> dict[str, int]:
    return {
        sibling.rfilename: int(sibling.size or 0)
        for sibling in info.siblings or []
        if sibling.rfilename.endswith(".gguf")
    }


def download_fit(profile: HardwareProfile, size_bytes: int, *, is_moe: bool = False) -> str:
    fit = memory_fit(profile, size_bytes, is_moe=is_moe)
    # The NPU shares system memory.
    return "npu" if fit != "too_large" and "geniex" in host_servers(profile) else fit


def _with_recommendation(versions: list[HubVersion], profile: HardwareProfile) -> list[HubVersion]:
    """Mark the version to try first: the closest to the original that stays quick here."""
    best = _recommended(versions, profile)
    return [
        HubVersion(v.quantization, v.files, v.size_bytes, v.fit, v is best, v.installed_model_id) for v in versions
    ]


def _recommended(versions: list[HubVersion], profile: HardwareProfile) -> HubVersion | None:
    named = {version.quantization: version for version in versions if version.fit != "too_large"}
    on_gpu = [
        version
        for version in versions
        if memory_fit(profile, version.size_bytes + _CONTEXT_BYTES) == "gpu"
        and version.quantization not in _UNCOMPRESSED
        and not _LOW_BITS.search(version.quantization)
    ]
    if on_gpu:
        return max(on_gpu, key=lambda version: version.size_bytes)
    if any(version.fit == "npu" for version in versions) and "Q4_0" in named:
        return named["Q4_0"]
    for quantization in ("Q4_K_M", "UD-Q4_K_XL", "Q4_K_S", "Q4_0"):
        if quantization in named:
            return named[quantization]
    # Nothing has a usual name, so the smallest that still answers well is the safe start.
    usual = (version for version in named.values() if not _LOW_BITS.search(version.quantization))
    return next(usual, None) or next(iter(named.values()), None)


def _remote_details(repository: str, revision: str, file: str, token: str | bool) -> GgufDetails | None:
    """The version's own description, read from the start of the file without downloading it."""
    chunks = bytearray()
    try:
        with httpx.stream(
            "GET",
            hf_hub_url(repository, file, revision=revision),
            headers={**build_hf_headers(token=token), "Range": f"bytes=0-{_HEADER_BYTES - 1}"},
            follow_redirects=True,
            timeout=_TIMEOUT_SECONDS,
        ) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                remaining = _HEADER_BYTES - len(chunks)
                if remaining <= 0:
                    break
                chunks.extend(chunk[:remaining])
    except httpx.HTTPError:
        return None
    return parse_gguf_header(bytes(chunks))


def _describes_companion(info: Any) -> bool:
    """Hugging Face describes a repository by one of its files, which can be a drafter or vision part."""
    return str((info.gguf or {}).get("architecture")) in _COMPANION_ARCHITECTURES


def _can_chat(info: Any) -> bool:
    files = [PurePosixPath(sibling.rfilename) for sibling in info.siblings or []]
    if not any(file.suffix == ".gguf" and is_weights(file) for file in files):
        return False
    # Embedding, speech, and image models have no chat template.
    return _describes_companion(info) or bool((info.gguf or {}).get("chat_template"))


def _described_by_file(model: HubModel, details: GgufDetails | None) -> HubModel:
    if model.architecture or details is None:
        return model
    return replace(model, architecture=details.architecture, context_length=details.context_length)


def _target_model(repository: str, details: GgufDetails | None, base_models: tuple[str, ...]) -> tuple[str, bool]:
    packaged = re.sub(r"-gguf$", "", repository, flags=re.IGNORECASE)
    bases = details.base_repositories if details and details.base_repositories else base_models
    if not bases:
        return packaged, True
    target = bases[0].removeprefix("https://huggingface.co/").strip("/")
    name = packaged.split("/")[-1].casefold()
    return target, name in {target.split("/")[-1].casefold(), target.replace("/", "_").casefold()}


def _cached_matching_drafters_for_stems(
    repository: str, target: str, stems: tuple[str, ...]
) -> list[Drafter]:
    from backend.app.models.catalog import ModelEntry

    entry = ModelEntry("llm", repository, {"source": {"repo_id": repository}})
    dummy = LocalModel(
        entry=entry,
        title=stems[-1],
        quantization="",
        size_bytes=0,
        store="huggingface",
    )
    return _cached_matching_drafters(dummy, target)


def _hub_model(info: Any) -> HubModel:
    header = {} if _describes_companion(info) else info.gguf or {}
    arch = header.get("architecture")
    is_moe = bool(
        (isinstance(arch, str) and "moe" in arch.casefold())
        or _MOE_NAME.search(info.id)
    )
    return HubModel(
        repository=info.id,
        downloads=int(info.downloads or 0),
        likes=int(info.likes or 0),
        updated_at=info.last_modified.isoformat() if info.last_modified else None,
        gated=bool(info.gated),
        architecture=arch,
        parameters=header.get("total"),
        context_length=header.get("context_length"),
        is_moe=is_moe,
    )


def _search_text(query: str) -> str:
    """Also accepts a pasted model page address."""
    text = query.strip().removeprefix("https://").removeprefix("http://").removeprefix("www.")
    if not text.startswith("huggingface.co/"):
        return text
    return "/".join(text.removeprefix("huggingface.co/").split("?")[0].split("/")[:2])


@contextmanager
def _hub_errors(subject: str) -> Iterator[None]:
    try:
        yield
    except GatedRepoError as exc:
        raise ModelHubError(f"{subject} asks you to accept its terms on Hugging Face first.") from exc
    except (RepositoryNotFoundError, HFValidationError) as exc:
        raise ModelHubError(f"{subject} was not found on Hugging Face.") from exc
    except HfHubHTTPError as exc:
        code = exc.response.status_code if exc.response is not None else "an error"
        raise ModelHubError(f"Hugging Face answered with {code}. Try again in a moment.") from exc
    except (httpx.HTTPError, OSError) as exc:
        raise ModelHubError("Hugging Face could not be reached.") from exc
