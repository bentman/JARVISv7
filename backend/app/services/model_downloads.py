"""Download models into the stores their servers read, and delete them from there."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.llama_runtime import (
    LlamaRuntimeError,
    host_servers,
    require_installed_geniex,
    require_installed_llama,
)
from backend.app.models.drafters import Drafter, installed_drafter
from backend.app.models.geniex_store import geniex_store, served_name, stored_file
from backend.app.models.library import (
    LocalModel,
    ModelSettingsError,
    hugging_face_cache,
    list_local_models,
    repository_folder,
)
from backend.app.services.local_llm_sidecar import OwnedProcess
from backend.app.services.model_hub import HubVersion, ModelHub, ModelHubError
from backend.app.services.model_library import ModelLibrary

# Room the computer keeps after a download.
_FREE_SPACE_MARGIN = 2 * 1024**3
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass(frozen=True, slots=True)
class DownloadStatus:
    repository: str
    quantization: str
    state: str
    total_bytes: int
    downloaded_bytes: int = 0
    error: str | None = None


class ModelDownloads:
    """One download at a time, in a process that stops with JARVIS."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status: DownloadStatus | None = None
        self._process: OwnedProcess | None = None
        self._folder = Path()
        self._existing_bytes = 0

    def status(self) -> DownloadStatus | None:
        with self._lock:
            if self._status is not None and self._status.state == "running":
                self._status = self._measured(self._status)
            return self._status

    def start(
        self, hub: ModelHub, repository_id: str, quantization: str, profile: HardwareProfile
    ) -> DownloadStatus:
        repository = hub.repository(repository_id, profile, list_local_models(), include_drafters=False)
        token = hub.token()
        name = repository.model.repository
        version = next((item for item in repository.versions if item.quantization == quantization), None)
        if version is None:
            raise ModelHubError(f"{name} has no {quantization} version.")
        geniex = _geniex_binary(profile)
        # A copy only llama.cpp has can still be fetched for the NPU.
        if version.installed_model_id and not (geniex and stored_file(name, version.files[0]) is None):
            raise ModelHubError(f"{name} {quantization} is already on this computer.")
        return self._start(name, version, token, geniex)

    def start_drafter(self, hub: ModelHub, drafter_id: str) -> DownloadStatus:
        drafter = hub.drafter(drafter_id)
        if drafter.installed:
            raise ModelHubError(f"{drafter.file} is already on this computer.")
        version = HubVersion("drafter", (drafter.file,), drafter.size_bytes, fit="gpu")
        return self._start(drafter.repository, version, hub.token(), None)

    def _start(self, name: str, version: HubVersion, token: str | None, geniex: Path | None) -> DownloadStatus:
        try:
            argv = pull_argv(name, version.quantization, geniex=geniex, file=version.files[0])
        except LlamaRuntimeError as exc:
            raise ModelHubError(str(exc)) from exc
        root = geniex_store() if geniex else hugging_face_cache()
        folder = geniex_store() / "models" / name if geniex else repository_folder(name)
        with self._lock:
            if self._status is not None and self._status.state == "running":
                raise ModelHubError(f"{self._status.repository} is still downloading.")
            _require_space(root, version.size_bytes)
            partial = _unfinished(folder)
            self._folder, self._existing_bytes = folder, _disk_bytes(folder)
            environment = {
                **os.environ,
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HUB_DISABLE_UPDATE_CHECK": "1",
                "HF_HUB_DISABLE_PROGRESS_BARS": "1",
                **({"HF_TOKEN": token} if token else {}),
            }
            try:
                process = OwnedProcess(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=environment,
                )
            except OSError as exc:
                raise ModelHubError(f"The download could not start: {exc}") from exc
            self._process = process
            self._status = DownloadStatus(name, version.quantization, "running", version.size_bytes)
            started = self._status
        threading.Thread(
            target=self._finish, args=(process, name, version, partial, geniex), name="model-download", daemon=True
        ).start()
        return started

    def cancel(self) -> None:
        with self._lock:
            process = self._process
            if process is None or self._status is None:
                return
            self._status = replace(self._measured(self._status), state="cancelled")
        process.terminate()

    def _finish(
        self, process: OwnedProcess, name: str, version: HubVersion, partial: set[Path], geniex: Path | None
    ) -> None:
        assert process.stdout is not None
        with process.stdout:
            lines = [
                line
                for raw in process.stdout
                if (line := _ANSI.sub("", raw.decode("utf-8", errors="replace")).strip().split("\r")[-1])
            ][-20:]
        process.wait()
        process.release()
        # The Linux process guard hides the exit code, so the file itself is the proof.
        present = stored_file(name, version.files[0]) is not None if geniex else _installed(name, version)
        with self._lock:
            self._process = None
            folder = self._folder
            status = self._status
            if status is None:
                return
            if present:
                self._status = replace(
                    self._measured(status), state="completed", downloaded_bytes=status.total_bytes
                )
            elif status.state != "cancelled":
                self._status = replace(self._measured(status), state="failed", error=_failure(name, lines))
        if not present:
            # A stopped download cannot be resumed, so its unfinished file is only wasted space.
            for path in _unfinished(folder) - partial:
                path.unlink(missing_ok=True)

    def _measured(self, status: DownloadStatus) -> DownloadStatus:
        written = max(0, _disk_bytes(self._folder) - self._existing_bytes)
        return replace(
            status,
            downloaded_bytes=min(written, status.total_bytes),
        )


def delete_local_model(
    library: ModelLibrary, model_id: str, profile: HardwareProfile, loaded_model_id: str | None
) -> None:
    if drafter := installed_drafter(model_id):
        _delete_drafter(library, drafter, {loaded_model_id, library.selected_id()})
        return
    model = library.model(model_id)
    if model_id == loaded_model_id:
        raise ModelSettingsError("this model is answering now; use another one before deleting it")
    if model_id == library.selected_id():
        raise ModelSettingsError("this model answers after a restart; choose another one before deleting it")
    _delete_files(model, profile)


def _delete_drafter(library: ModelLibrary, drafter: Drafter, in_use: set[str | None]) -> None:
    for model in library.models():
        used = library.drafter(model) if model.model_id in in_use else None
        if used and used.drafter_id == drafter.drafter_id:
            raise ModelSettingsError(f"{model.title} uses this drafter; choose another one before deleting it")
    if drafter.store != "huggingface":
        raise ModelSettingsError("another app keeps this drafter; delete it there")
    assert drafter.path is not None
    try:
        _delete_cached(drafter.repository, (drafter.path,))
    except OSError as exc:
        raise ModelHubError(f"The drafter could not be deleted; restart JARVIS and try again: {exc}") from exc


def _delete_files(model: LocalModel, profile: HardwareProfile) -> None:
    """Other versions from the same repository stay."""
    if model.store == "geniex":
        binary = _geniex_binary(profile)
        if binary is None:
            raise ModelHubError("GenieX is not installed, so its models cannot be removed.")
        result = subprocess.run(
            [str(binary), "remove", str(served_name(model.entry)), "-y"],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        if model.files[0].exists():
            output = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
            raise ModelHubError(f"GenieX could not remove the model: {output[-300:] or result.returncode}")
        return
    try:
        _delete_cached(model.repository, model.files)
    except OSError as exc:
        raise ModelHubError(f"The model could not be deleted; another program may be using it: {exc}") from exc


def _delete_cached(repository: str, files: tuple[Path, ...]) -> None:
    folder = repository_folder(repository)
    snapshots = folder / "snapshots"
    blobs: set[Path] = set()
    for file in files:
        relative = Path(*file.relative_to(snapshots).parts[1:])
        # An older snapshot holding the same file would bring the model back into the list.
        for snapshot in snapshots.iterdir():
            path = snapshot / relative
            if path.is_symlink():
                blobs.add(path.resolve())
            path.unlink(missing_ok=True)
    remaining = [path for path in snapshots.rglob("*") if path.is_symlink() or path.is_file()]
    if not remaining:
        shutil.rmtree(folder)
        return
    in_use = {path.resolve() for path in remaining}
    for blob in blobs - in_use:
        if blob.parent == (folder / "blobs").resolve():
            blob.unlink(missing_ok=True)


def _geniex_binary(profile: HardwareProfile) -> Path | None:
    if "geniex" not in host_servers(profile):
        return None
    try:
        return require_installed_geniex(device="npu").path
    except LlamaRuntimeError:
        return None


def pull_argv(repository: str, quantization: str, *, geniex: Path | None, file: str | None = None) -> list[str]:
    """The command that fetches a model into its server's own store.

    Without a `file`, llama.cpp picks the file for the quantization.
    """
    if geniex:
        target = f"{repository}:{quantization}"
        return [str(geniex), "--skip-update", "pull", target, "--model-hub", "hf", "--model-type", "llm"]
    source = ["-hf", repository, "-hff", file] if file else ["-hf", f"{repository}:{quantization}"]
    # llama.cpp fetches a repository's vision projector too unless told not to.
    return [str(require_installed_llama().path), "download", *source, "--no-mmproj"]


def _unfinished(folder: Path) -> set[Path]:
    return {path for pattern in ("*.incomplete", "*.downloadInProgress") for path in folder.rglob(pattern)}


def _installed(name: str, version: HubVersion) -> bool:
    if version.quantization == "drafter":
        return installed_drafter(f"{name}/{version.files[0]}") is not None
    file = Path(version.files[0]).name
    return any(
        model.repository.casefold() == name.casefold() and model.entry.source.get("file") == file
        for model in list_local_models()
    )


def _require_space(root: Path, size_bytes: int) -> None:
    folder = next(path for path in (root, *root.parents) if path.exists())
    free = shutil.disk_usage(folder).free
    if free < size_bytes + _FREE_SPACE_MARGIN:
        raise ModelHubError(
            f"Not enough disk space: this needs {size_bytes / 1e9:.1f} GB and {free / 1e9:.1f} GB is free."
        )


def _disk_bytes(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except OSError:
            # The file was moved into place while it was being counted.
            continue
    return total


def _failure(name: str, lines: list[str]) -> str:
    text = " ".join(lines)
    if re.search(r"\b(401|403)\b|gated|unauthorized|forbidden", text, re.IGNORECASE):
        return f"{name} asks you to accept its terms on Hugging Face, and to save a token here."
    errors = [line for line in lines if not line.startswith("Hint:")]
    return (errors[-1] if errors else "The download stopped before it finished.")[:300]
