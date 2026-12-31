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
from backend.app.models.gguf import read_gguf_details

_PROBE_TIMEOUT_SECONDS = 15.0
# Contexts to choose between, from the shortest `fit-params` settles for. Steps leave spare memory
# and keep the context the same from one start to the next.
_CONTEXT_SIZES = (*(size for power in range(12, 20) for size in (2**power, 2**power * 3 // 2)), 2**20)
_BUILD = re.compile(r"build (\d+)")
_FITTED = re.compile(r"-c (\d+) -ngl (-?\d+)")
# Each line of `--fit-print` is a device, then its MiB for the model, its context, and its work space.
_MEMORY_USE = re.compile(r"^(\S+) (\d+) (\d+) (\d+)\s*$", re.MULTILINE)
_DRAFT_METHOD = re.compile(r"\bdraft-[a-z0-9]+")
# GPU memory `fit-params` leaves free by default.
_FIT_MARGIN_BYTES = 1024**3
# A tight fit is worth it up to this context. A longer one has to leave more memory for other programs.
_TIGHT_FIT_CONTEXT = 32768
_LONG_CONTEXT_MARGIN_BYTES = 512 * 1024**2
# The longest context for a model too big for the GPU. More pushes further layers of a dense model
# off the GPU; a mixture-of-experts model gives up only part of its expert cache.
_SPLIT_CONTEXT = 32768
_SPLIT_EXPERTS_CONTEXT = 131072
# GPU memory other programs and the desktop usually hold.
_SHARED_GPU_BYTES = 1024**3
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
    devices: str


@dataclass(frozen=True, slots=True)
class MemoryEstimate:
    gpu_bytes: int
    ram_bytes: int
    context: int
    fits: bool
    moe_split: bool = False
    moe_cache_mib: int = 0
    auto_context: int | None = None
    drafter_bytes: int = 0
    kv_bytes: int = 0


@dataclass(frozen=True, slots=True)
class InstalledGeniex:
    path: Path
    version: str


def is_standalone_llama_server(path: Path) -> bool:
    """True when `path` is standalone `llama-server` rather than `llama.app`'s `llama` CLI."""
    return path.name.casefold() in {"llama-server.exe", "llama-server"}


def llama_server_prefix(path: Path) -> list[str]:
    """Command prefix for server mode (`llama-server` or `llama serve`)."""
    return [str(path)] if is_standalone_llama_server(path) else [str(path), "serve"]


def _fit_params_binary(binary: Path) -> Path | None:
    if not is_standalone_llama_server(binary):
        return binary
    name = "llama-fit-params.exe" if sys.platform == "win32" else "llama-fit-params"
    sibling = binary.with_name(name)
    return sibling if sibling.is_file() else None


def find_installed_llama() -> Path | None:
    """Locate `llama` or standalone `llama-server`, including WinGet/WindowsApps folders."""
    names = ("llama-server", "llama") if os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() == "ARM64" else ("llama", "llama-server")
    for cmd in names:
        found = shutil.which(cmd)
        if found:
            return Path(found)
    if sys.platform == "linux":
        for cmd in names:
            candidate = Path.home() / ".local" / "bin" / cmd
            if os.access(candidate, os.X_OK) and candidate.is_file():
                return candidate
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        local_path = Path(local_app_data)
        exe_names = ("llama-server.exe", "llama.exe") if names[0] == "llama-server" else ("llama.exe", "llama-server.exe")
        for exe in exe_names:
            for candidate in (
                local_path / "Microsoft" / "WinGet" / "Links" / exe,
                local_path / "Microsoft" / "WindowsApps" / exe,
            ):
                if candidate.is_file():
                    return candidate
        winget_pkgs = local_path / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.is_dir():
            for pkg_dir in sorted(winget_pkgs.glob("ggml.llamacpp*")):
                for found_exe in sorted(pkg_dir.rglob("llama-server.exe")):
                    if found_exe.is_file():
                        return found_exe
    return None


def require_installed_llama(*, device: str | None = None) -> InstalledLlama:
    """Prove the installed command runs and sees the device."""
    selected = find_installed_llama()
    if selected is None or not selected.is_file():
        raise LlamaRuntimeError(f"llama.cpp is not installed; {_INSTALL_HINT}")
    stat = selected.stat()
    installed = _probe(selected, stat.st_mtime_ns, stat.st_size)
    if device and not re.search(rf"^\s*{re.escape(device)}\d*:", installed.devices, re.MULTILINE):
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


def llama_install_env(profile: HardwareProfile) -> dict[str, str]:
    """Have the llama.app installer pick its CUDA build on x64 NVIDIA hosts and its CPU build elsewhere."""
    env = {"SKIP_ROCM": "1", "SKIP_VULKAN": "1"}
    if not uses_cuda(profile):
        env["SKIP_CUDA"] = "1"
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


def require_installed_geniex(*, device: str) -> InstalledGeniex:
    """Prove the installed command runs and ships the backend for the requested device."""
    selected = find_installed_geniex()
    if selected is None or not selected.is_file():
        raise LlamaRuntimeError(f"GenieX is not installed; {_INSTALL_HINT}")
    library = _GENIEX_DEVICE_LIBRARIES.get(device)
    if library is None or not (selected.parent / "llama_cpp" / library).is_file():
        raise LlamaRuntimeError(
            f"the installed GenieX has no {device} backend; reinstall it with winget"
        )
    stat = selected.stat()
    return _probe_geniex(selected, stat.st_mtime_ns, stat.st_size)


def memory_fit(profile: HardwareProfile, model_bytes: int, *, is_moe: bool = False) -> str:
    """Where a model of this size should sit here: "gpu", "moe_split", "split", "memory", or "too_large".

    An estimate from total memory, for display only. The server fits the model to free memory.
    """
    gibibyte = 1024**3
    needed = model_bytes * 1.05 / gibibyte
    gpu = (profile.gpu_vram_gb or 0.0) if uses_cuda(profile) else 0.0
    if gpu and needed + 1.5 <= gpu:
        return "gpu"
    if needed + 4.0 <= (profile.memory_total_gb or 0.0) + gpu:
        if gpu:
            return "moe_split" if is_moe else "split"
        return "memory"
    return "too_large"


def draft_methods() -> frozenset[str]:
    """The kinds of drafter the installed llama.cpp can run."""
    installed = find_installed_llama()
    if installed is None:
        return frozenset()
    stat = installed.stat()
    return _probe_draft_methods(installed, stat.st_mtime_ns, stat.st_size)


def moe_cache_budget_mib(gpu_bytes: int, gpu_total_bytes: int, *, extra_gpu_bytes: int = 0) -> int:
    """GPU expert-cache size in MiB that leaves room for OS, driver, and compute spikes."""
    usable = max(0, gpu_total_bytes - _FIT_MARGIN_BYTES - _SHARED_GPU_BYTES - extra_gpu_bytes)
    headroom_mib = max(0, (usable - gpu_bytes) // 1024**2)
    if headroom_mib >= 512:
        return max(256, headroom_mib // 2)
    return headroom_mib // 2


def memory_estimate(
    model: Path,
    options: list[str],
    context: int,
    *,
    fixed_context: bool,
    extra_gpu_bytes: int,
    gpu_total_bytes: int,
    cpu_moe: bool = False,
) -> MemoryEstimate | None:
    """What the model needs here, with the context shortened to fit the GPU when it may be.

    When `cpu_moe` is True, routed experts stay in host memory and remaining VRAM budgets an expert cache.
    An estimate from total memory, for display only. The server fits the model to free memory.
    """
    installed = find_installed_llama()
    if installed is None:
        return None
    probe_options = (*options, "--cpu-moe") if cpu_moe and "--cpu-moe" not in options else tuple(options)
    usable = gpu_total_bytes - _FIT_MARGIN_BYTES - _SHARED_GPU_BYTES - extra_gpu_bytes
    sizes = [context] if fixed_context else context_sizes(context)
    served, used = sizes[0], _memory_use(installed, model, probe_options, sizes[0])
    if used is None:
        return None
    if used[0] <= usable:
        for size in reversed(sizes[1:]):
            longer = _memory_use(installed, model, probe_options, size)
            spare = _LONG_CONTEXT_MARGIN_BYTES if size > _TIGHT_FIT_CONTEXT else 0
            if longer and longer[0] + spare <= usable:
                served, used = size, longer
                break
    elif not fixed_context:
        served = split_context(model, context)
        used = _memory_use(installed, model, probe_options, served) or used
    gpu_bytes, ram_bytes = used
    # What the GPU cannot hold stays in system memory.
    spilled = max(0, gpu_bytes - usable)
    fits = not spilled
    cache_mib = moe_cache_budget_mib(gpu_bytes, gpu_total_bytes, extra_gpu_bytes=extra_gpu_bytes) if cpu_moe and fits else 0
    return MemoryEstimate(
        gpu_bytes + extra_gpu_bytes - spilled + cache_mib * 1024**2,
        ram_bytes + spilled,
        served,
        fits,
        moe_split=cpu_moe,
        moe_cache_mib=cache_mib,
    )


def context_sizes(longest: int) -> list[int]:
    """The contexts to offer for a model that holds this many tokens."""
    return [size for size in _CONTEXT_SIZES if size < longest] + [longest]


def split_context(model: Path, longest: int) -> int:
    """The context, up to `longest`, for a model the GPU cannot hold. 0 stands for no known limit."""
    details = read_gguf_details(model)
    context = _SPLIT_EXPERTS_CONTEXT if details and details.expert_count else _SPLIT_CONTEXT
    return min(longest or context, context)


def fitted_gpu_bytes(
    binary: Path, model: Path, options: list[str], context: int
) -> tuple[int, int] | None:
    """GPU and host bytes required by `model` at `context` with `options`."""
    return _memory_use(binary, model, tuple(options), context)


def fitted_context(
    binary: Path, model: Path, options: list[str], longest: int, *, extra_gpu_bytes: int = 0
) -> int | None:
    """Largest context, up to `longest`, that keeps the whole model on the GPU now, or None when none does."""
    fit_bin = _fit_params_binary(binary)
    if fit_bin is None:
        return None

    def fit(margin_bytes: int) -> int | None:
        target = str((margin_bytes + extra_gpu_bytes) // 1024**2)
        try:
            output = _run(fit_bin, "fit-params", "--model", str(model), "--fit-target", target, *options)
        except LlamaRuntimeError:
            return None
        match = _FITTED.search(output)
        return int(match.group(1)) if match and match.group(2) == "-1" else None

    fitted = fit(_FIT_MARGIN_BYTES)
    if fitted is None:
        return None
    if min(fitted, longest or fitted) > _TIGHT_FIT_CONTEXT:
        fitted = max(_TIGHT_FIT_CONTEXT, fit(_FIT_MARGIN_BYTES + _LONG_CONTEXT_MARGIN_BYTES) or 0)
    return next((size for size in reversed(context_sizes(longest or fitted)) if size <= fitted), fitted)


@lru_cache(maxsize=4)
def _probe(path: Path, _modified_ns: int, _size: int) -> InstalledLlama:
    version_out = _run(path, "--version") if is_standalone_llama_server(path) else _run(path, "version")
    match = _BUILD.search(version_out)
    if match is None:
        raise LlamaRuntimeError(f"{path} did not report a llama.cpp build")
    return InstalledLlama(
        path=path,
        build=match.group(1),
        devices=_run(*llama_server_prefix(path), "--list-devices"),
    )


@lru_cache(maxsize=4)
def _probe_draft_methods(path: Path, _modified_ns: int, _size: int) -> frozenset[str]:
    try:
        return frozenset(_DRAFT_METHOD.findall(_run(*llama_server_prefix(path), "--help")))
    except LlamaRuntimeError:
        return frozenset()


@lru_cache(maxsize=64)
def _memory_use(binary: Path, model: Path, options: tuple[str, ...], context: int) -> tuple[int, int] | None:
    """The GPU and system memory bytes the model takes at this context."""
    fit_bin = _fit_params_binary(binary)
    if fit_bin is None:
        return None
    try:
        output = _run(
            fit_bin, "fit-params", "--model", str(model), "--fit-print", "on",
            "--ctx-size", str(context), *options,
        )
    except LlamaRuntimeError:
        return None
    gpu = ram = 0
    for device, *amounts in _MEMORY_USE.findall(output):
        size = sum(int(amount) for amount in amounts) * 1024**2
        if device == "Host":
            ram += size
        else:
            gpu += size
    return (gpu, ram) if gpu else None


@lru_cache(maxsize=4)
def _probe_geniex(path: Path, _modified_ns: int, _size: int) -> InstalledGeniex:
    match = _GENIEX_VERSION.search(_ANSI.sub("", _run(path, "version", "--skip-update")))
    if match is None:
        raise LlamaRuntimeError(f"{path} did not report a GenieX version")
    return InstalledGeniex(path=path, version=match.group(1))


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
