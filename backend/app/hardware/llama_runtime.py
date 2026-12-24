from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from backend.app.core.capabilities import HardwareProfile

_PROBE_TIMEOUT_SECONDS = 15.0
_BUILD = re.compile(r"build (\d+), commit ([0-9a-f]+)")
_FITTED = re.compile(r"-c (\d+) -ngl (-?\d+)")
_GENIEX_VERSION = re.compile(r"GenieX CLI Version:\s*(v?[\d.]+[\w.-]*)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# GenieX has no device listing; each compute unit is a backend library shipped beside it.
_GENIEX_DEVICE_LIBRARIES = {"npu": "ggml-hexagon.dll", "gpu": "ggml-opencl.dll", "cpu": "ggml-cpu.dll"}
_INSTALL_HINT = "run scripts/provision.py install"


class LlamaRuntimeError(RuntimeError):
    """Raised when an installed command cannot be used, with a reason the operator can act on."""


@dataclass(frozen=True, slots=True)
class InstalledLlama:
    path: Path
    build: str
    commit: str
    devices: str


@dataclass(frozen=True, slots=True)
class InstalledGeniex:
    path: Path
    version: str


def find_installed_llama() -> Path | None:
    """Locate the operator's `llama` command, including the installer's folder when PATH omits it."""
    found = shutil.which("llama")
    if found:
        return Path(found)
    if sys.platform == "linux":
        candidate = Path.home() / ".local" / "bin" / "llama"
        return candidate if os.access(candidate, os.X_OK) and candidate.is_file() else None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "Microsoft" / "WindowsApps" / "llama.exe"
        if candidate.is_file():
            return candidate
    return None


def require_installed_llama(
    path: Path | None = None,
    *,
    device: str | None = None,
    version: str | None = None,
) -> InstalledLlama:
    """Prove the installed command runs, sees the device, and matches a requested version."""
    selected = path or find_installed_llama()
    if selected is None or not selected.is_file():
        raise LlamaRuntimeError(f"llama.cpp is not installed; {_INSTALL_HINT}")
    stat = selected.stat()
    installed = _probe(selected, stat.st_mtime_ns, stat.st_size)
    if version and not _matches_version(installed, version):
        raise LlamaRuntimeError(
            f"installed llama.cpp is b{installed.build} but LLAMA_CPP_VERSION is {version}; "
            f"{_INSTALL_HINT}"
        )
    if device and not re.search(rf"^\s*{re.escape(device)}\d+:", installed.devices, re.MULTILINE):
        raise LlamaRuntimeError(f"installed llama.cpp b{installed.build} reports no {device} device")
    return installed


def host_servers(profile: HardwareProfile) -> tuple[str, ...]:
    """The installed commands that can serve the LLM here, preferred first."""
    if (
        (profile.os_name, profile.arch) == ("windows", "arm64")
        and profile.npu_vendor == "qualcomm"
        and profile.npu_available
    ):
        return ("geniex", "llama")
    return ("llama",)


def install_argv(command: str, os_name: str) -> list[str]:
    if command == "geniex":
        return [
            "winget", "install", "--id", "Qualcomm.GenieX.CLI", "--exact", "--source", "winget", "--silent",
            "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity",
        ]
    if os_name == "windows":
        script = "irm https://llama.app/install.ps1 | iex"
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]
    return ["sh", "-c", "curl -fsSL https://llama.app/install.sh | sh"]


def llama_install_env(profile: HardwareProfile, version: str | None = None) -> dict[str, str]:
    """Have the llama.app installer pick its CUDA build on x64 NVIDIA hosts and its CPU build elsewhere."""
    env = {"SKIP_ROCM": "1", "SKIP_VULKAN": "1"}
    if not uses_cuda(profile):
        env["SKIP_CUDA"] = "1"
    if version:
        env["LLAMA_VERSION"] = version
    return env


def uses_cuda(profile: HardwareProfile) -> bool:
    return profile.arch == "amd64" and profile.gpu_vendor == "nvidia" and profile.gpu_available


def find_installed_geniex() -> Path | None:
    """Locate the operator's `geniex` command, including the installer's folder when PATH omits it."""
    found = shutil.which("geniex")
    if found:
        return Path(found)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "GenieX CLI" / "geniex.exe"
        if candidate.is_file():
            return candidate
    return None


def require_installed_geniex(path: Path | None = None, *, device: str) -> InstalledGeniex:
    """Prove the installed command runs and ships the backend for the requested device."""
    selected = path or find_installed_geniex()
    if selected is None or not selected.is_file():
        raise LlamaRuntimeError(f"GenieX is not installed; {_INSTALL_HINT}")
    library = _GENIEX_DEVICE_LIBRARIES.get(device)
    if library is None or not (selected.parent / "llama_cpp" / library).is_file():
        raise LlamaRuntimeError(
            f"the installed GenieX has no {device} backend; reinstall it with winget"
        )
    stat = selected.stat()
    return _probe_geniex(selected, stat.st_mtime_ns, stat.st_size)


def fitted_context(binary: Path, model: Path, options: list[str]) -> int | None:
    """Largest context that keeps the whole model on the GPU now, or None when it does not fit."""
    try:
        output = _run(binary, "fit-params", "--model", str(model), *options)
    except LlamaRuntimeError:
        return None
    match = _FITTED.search(output)
    if match is None or match.group(2) != "-1":
        return None
    return int(match.group(1))


@lru_cache(maxsize=4)
def _probe(path: Path, _modified_ns: int, _size: int) -> InstalledLlama:
    match = _BUILD.search(_run(path, "version"))
    if match is None:
        raise LlamaRuntimeError(f"{path} did not report a llama.cpp build")
    return InstalledLlama(
        path=path,
        build=match.group(1),
        commit=match.group(2),
        devices=_run(path, "serve", "--list-devices"),
    )


@lru_cache(maxsize=4)
def _probe_geniex(path: Path, _modified_ns: int, _size: int) -> InstalledGeniex:
    match = _GENIEX_VERSION.search(_ANSI.sub("", _run(path, "version", "--skip-update")))
    if match is None:
        raise LlamaRuntimeError(f"{path} did not report a GenieX version")
    return InstalledGeniex(path=path, version=match.group(1))


def _matches_version(installed: InstalledLlama, version: str) -> bool:
    requested = version.strip().lower()
    if requested.startswith("g"):
        commit = requested[1:]
        return bool(commit) and (installed.commit.startswith(commit) or commit.startswith(installed.commit))
    return requested.removeprefix("b") == installed.build


def _run(binary: Path, *arguments: str) -> str:
    try:
        result = subprocess.run(
            [str(binary), *arguments],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LlamaRuntimeError(f"{binary} {arguments[0]} failed: {exc}") from exc
    if result.returncode != 0:
        raise LlamaRuntimeError(f"{binary} {arguments[0]} exited with {result.returncode}")
    return result.stdout
