from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware import llama_runtime
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.catalog import ModelCatalogError, ModelEntry, get_model_entry, list_models
from backend.app.models.llm_profiles import LLMServeProfileResolution, resolve_llm_serve_profile
from backend.app.services.local_llm_sidecar import build_server_command

_FLAGS = CapabilityFlags(supports_cuda_llm=True, qnn_available=True)
_CUDA = "  CUDA0: GPU (1 MiB)"
_WINDOWS = HardwareProfile(os_name="windows", arch="amd64")
_LINUX = HardwareProfile(os_name="linux", arch="amd64")
_ARM64 = HardwareProfile(os_name="windows", arch="arm64")
_NVIDIA = {"gpu_available": True, "gpu_vendor": "nvidia", "cuda_available": True}
_SNAPDRAGON = replace(
    _ARM64, npu_available=True, npu_vendor="qualcomm", gpu_available=True, gpu_vendor="qualcomm"
)


def test_the_context_shrinks_in_steps_before_the_model_leaves_the_gpu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = tmp_path / "llama.exe"
    binary.write_bytes(b"x")
    model = tmp_path / "model.gguf"
    free = 0
    monkeypatch.setattr(llama_runtime, "find_installed_llama", lambda: binary)

    def run(_binary: Path, *arguments: str) -> str:
        if "--fit-print" not in arguments:
            spare = int(arguments[arguments.index("--fit-target") + 1])
            return f"-c {(free - spare) // 100 * 1024} -ngl -1"
        # 5300 MiB for the model and 100 MiB for every 1024 tokens.
        context = int(arguments[arguments.index("--ctx-size") + 1])
        return f"printing...\nCUDA0 5000 {context // 1024 * 100} 300\nHost 400 0 50\n"

    monkeypatch.setattr(llama_runtime, "_run", run)
    mebibyte = 1024**2

    def estimate(
        gpu_mib: int, *, longest: int = 40960, extra: int = 0, fixed: bool = False
    ) -> tuple[int, int, int, bool]:
        found = llama_runtime.memory_estimate(
            model, [], longest, fixed_context=fixed, extra_gpu_bytes=extra * mebibyte,
            gpu_total_bytes=gpu_mib * mebibyte,
        )
        assert found is not None
        return found.gpu_bytes // mebibyte, found.ram_bytes // mebibyte, found.context, found.fits

    # The server leaves 1 GiB free and other programs hold about as much. Past 32K it leaves half as much again.
    assert estimate(12288) == (9300, 450, 40960, True)
    assert estimate(12288, longest=262144) == (8500, 450, 32768, True)
    assert estimate(12800, longest=262144) == (10100, 450, 49152, True)
    assert estimate(12288, extra=1700) == (10200, 450, 32768, True)
    assert estimate(10240, extra=1700, fixed=True) == (8192, 3258, 40960, False)
    assert estimate(6144) == (4096, 2054, 4096, False)

    def fitted(memory: int, longest: int, *, extra: int = 0) -> int | None:
        nonlocal free
        free = memory
        return llama_runtime.fitted_context(binary, model, [], longest, extra_gpu_bytes=extra * mebibyte)

    # A start measures the free memory instead, and takes the same steps.
    assert fitted(1024 + 512 + 25600, 262144) == 262144
    assert fitted(1024 + 512 + 25500, 262144) == 196608
    assert fitted(1024 + 512 + 4000, 40960) == 40960
    assert fitted(1024 + 4000, 40960) == 32768
    assert fitted(1024 + 3200 + 700, 40960, extra=700) == 32768
    assert fitted(1024 + 2500, 40960) == 24576


class _Host:
    """The shipped catalog on a host whose installed commands and helper builds the test chooses."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.monkeypatch = monkeypatch
        config = deepcopy(get_model_entry("llm").config)
        config["local_path"] = str(root / "models" / "model.gguf")
        for profile_id, profile in config["serve_profiles"].items():
            if "binary_path" in profile:
                profile["binary_path"] = str(self.helper(profile_id))
        self.entry = ModelEntry(family="llm", name="model", config=config)
        self.write(self.entry.local_path)
        self.llama = root / "installed" / "llama.exe"
        self.geniex = root / "GenieX CLI" / "geniex.exe"
        self.devices = ""
        monkeypatch.setenv("GENIEX_DATADIR", str(root / "store"))
        monkeypatch.setattr(llama_runtime, "find_installed_llama", lambda: self.llama)
        monkeypatch.setattr(llama_runtime, "find_installed_geniex", lambda: self.geniex)
        monkeypatch.setattr(llama_runtime, "_run", self._run)

    def _run(self, binary: Path, name: str, *_arguments: str) -> str:
        if binary == self.geniex:
            return "\x1b[32mGenieX CLI Version:     v0.13.0"
        return self.devices if name == "serve" else "version: 1.2 (build 13499, commit 0)"

    def helper(self, profile_id: str) -> Path:
        return self.root / "helpers" / profile_id / "llama-server"

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"file")
        return path

    def resolve(
        self,
        profile: HardwareProfile,
        *,
        tokens: tuple[str, ...] = (),
        settings: Settings | None = None,
        route: str = "voice_chat",
        geniex_unavailable: str | None = None,
    ) -> LLMServeProfileResolution:
        return resolve_llm_serve_profile(
            route,
            profile,
            PreflightResult(tokens=list(tokens), dll_discovery_log=[], probe_errors={}),
            settings=settings or Settings(),
            flags=_FLAGS,
            entry=self.entry,
            geniex_unavailable=geniex_unavailable,
        )


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Host:
    return _Host(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("profile", "devices", "profile_id", "reason"),
    [
        (replace(_WINDOWS, **_NVIDIA), _CUDA, "windows_amd64_gpu_nvidia_cuda", "installed llama.cpp b13499"),
        (replace(_LINUX, **_NVIDIA), _CUDA, "linux_amd64_gpu_nvidia_cuda", "installed llama.cpp b13499"),
        (replace(_WINDOWS, **_NVIDIA), "", "windows_amd64_cpu", "reports no CUDA device"),
        (_WINDOWS, "", "windows_amd64_cpu", "installed llama.cpp b13499"),
        (_LINUX, "", "linux_amd64_cpu", "installed llama.cpp b13499"),
        (replace(_LINUX, gpu_available=True, gpu_vendor="amd"), "", "linux_amd64_cpu", "installed llama.cpp"),
        (replace(_WINDOWS, gpu_available=True, gpu_vendor="intel"), "", "windows_amd64_cpu", "installed llama.cpp"),
        (_ARM64, "", "windows_arm64_cpu", "installed llama.cpp b13499"),
        (replace(_LINUX, arch="arm64"), "", "linux_arm64_cpu", "installed llama.cpp b13499"),
    ],
)
def test_installed_llama_serves_cuda_hosts_and_every_other_host_on_cpu(
    host: _Host, profile: HardwareProfile, devices: str, profile_id: str, reason: str
) -> None:
    host.write(host.llama)
    host.devices = devices

    resolution = host.resolve(profile)

    assert resolution.serve_profile_id == profile_id
    assert (resolution.server, resolution.binary_path) == ("llama", host.llama)
    assert resolution.degraded_reason is None
    assert reason in resolution.selected_reason
    assert (resolution.launch.get("device") == "none") is (resolution.accelerator == "cpu")


@pytest.mark.parametrize(
    ("profile", "tokens", "profile_id"),
    [
        (replace(_LINUX, **_NVIDIA), (), "linux_amd64_gpu_nvidia_cuda_helper"),
        (_SNAPDRAGON, ("opencl:adreno",), "windows_arm64_gpu_qualcomm_adreno_opencl"),
        (_SNAPDRAGON, ("ep:QNNExecutionProvider", "dll:QnnHtp"), "windows_arm64_npu_qualcomm_qnn"),
    ],
)
def test_a_helper_build_is_used_only_when_present_and_its_hardware_is_ready(
    host: _Host, profile: HardwareProfile, tokens: tuple[str, ...], profile_id: str
) -> None:
    host.write(host.llama)

    without_build = host.resolve(profile, tokens=tokens)
    host.write(host.helper(profile_id))
    with_build = host.resolve(profile, tokens=tokens)
    other_hardware = host.resolve(HardwareProfile(os_name=profile.os_name, arch=profile.arch), tokens=tokens)

    assert (without_build.server, without_build.accelerator) == ("llama", "cpu")
    assert "helpers" not in without_build.selected_reason
    assert (with_build.serve_profile_id, with_build.server) == (profile_id, "helper")
    assert with_build.binary_path == host.helper(profile_id)
    assert other_hardware.accelerator == "cpu"


@pytest.mark.parametrize(
    ("installed", "library", "stored", "unavailable", "served", "reason"),
    [
        (True, "ggml-hexagon.dll", True, None, True, "installed GenieX v0.13.0 on npu"),
        (True, "ggml-hexagon.dll", False, None, False, "GenieX does not have"),
        (True, "ggml-cpu.dll", True, None, False, "has no npu backend"),
        (True, "ggml-hexagon.dll", True, "start failed", False, "start failed"),
        (False, "ggml-hexagon.dll", True, None, False, "GenieX is not installed; run scripts/provision.py install"),
    ],
)
def test_geniex_serves_the_npu_only_when_it_can_and_otherwise_says_why(
    host: _Host,
    installed: bool,
    library: str,
    stored: bool,
    unavailable: str | None,
    served: bool,
    reason: str,
) -> None:
    host.write(host.llama)
    host.write(host.geniex.parent / "llama_cpp" / library)
    if installed:
        host.write(host.geniex)
    model = host.entry.local_path
    if stored:
        # The only copy, so llama.cpp has to read it from the GenieX store too.
        model.unlink()
        source = host.entry.config["source"]
        model = host.write(host.root / "store" / "models" / source["repo_id"] / source["file"])
        (model.parent / "geniex.json").write_text("{}", encoding="utf-8")

    resolution = host.resolve(_SNAPDRAGON, geniex_unavailable=unavailable)

    assert resolution.serve_profile_id == ("windows_arm64_npu_qualcomm_base" if served else "windows_arm64_cpu")
    assert resolution.server == ("geniex" if served else "llama")
    assert resolution.served_model == ("Qwen/Qwen3-4B-GGUF:Q4_K_M" if served else None)
    assert resolution.local_model_path == model
    assert resolution.degraded_reason is None
    assert reason in resolution.selected_reason


def test_missing_server_and_model_are_reported_together(host: _Host) -> None:
    host.entry.local_path.unlink()

    resolution = host.resolve(replace(_WINDOWS, **_NVIDIA))

    assert resolution.serve_profile_id == "windows_amd64_cpu"
    assert resolution.degraded_reasons == [
        "Degraded-no-local-model-artifact",
        "Degraded-no-sidecar-binary: llama.cpp is not installed; run scripts/provision.py install",
    ]


def test_the_server_listens_on_the_configured_port(host: _Host) -> None:
    host.write(host.llama)

    assert host.resolve(_WINDOWS).base_url == "http://127.0.0.1:8080"
    assert host.resolve(_WINDOWS, settings=Settings(llm_serve_port=18080)).base_url == "http://127.0.0.1:18080"


def test_resolve_rejects_routes_not_declared_in_catalog(host: _Host) -> None:
    with pytest.raises(ModelCatalogError, match="not declared"):
        host.resolve(_WINDOWS, route="unsupported")


def test_every_catalog_profile_builds_a_server_command(host: _Host) -> None:
    base = host.resolve(_WINDOWS)
    for name, config in list_models("llm").items():
        hosts = {(item["os"], item["arch"]) for item in config["serve_profiles"].values()}
        cpu_hosts = {
            (item["os"], item["arch"])
            for item in config["serve_profiles"].values()
            if item["accelerator"] == "cpu" and item["command"] == "llama"
        }
        assert hosts == cpu_hosts == {(os, arch) for os in ("windows", "linux") for arch in ("amd64", "arm64")}, name
        for item in config["serve_profiles"].values():
            assert ("command" in item) is not ("binary_path" in item)
            server = item.get("command", "helper")
            assert build_server_command(replace(base, server=server, launch=item["launch"])).argv


@pytest.mark.parametrize(
    ("platform", "relative_path"),
    [("win32", "Microsoft/WindowsApps/llama.exe"), ("linux", ".local/bin/llama")],
)
def test_installed_llama_is_found_where_the_host_installer_puts_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, relative_path: str
) -> None:
    monkeypatch.setattr(llama_runtime, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(llama_runtime.shutil, "which", lambda _name: None)
    monkeypatch.setattr(llama_runtime.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    command = tmp_path / relative_path

    assert llama_runtime.find_installed_llama() is None
    command.parent.mkdir(parents=True)
    command.write_bytes(b"exe")
    command.chmod(0o755)

    assert llama_runtime.find_installed_llama() == command
