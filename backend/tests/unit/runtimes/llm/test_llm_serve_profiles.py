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

_SETTINGS = Settings(llama_cpp_model_path=None, llama_cpp_binary_path=None, llama_cpp_version=None)
_FLAGS = CapabilityFlags(supports_cuda_llm=True, qnn_available=True)
_CUDA = "  CUDA0: GPU (1 MiB)"
_WINDOWS = HardwareProfile(os_name="windows", arch="amd64")
_LINUX = HardwareProfile(os_name="linux", arch="amd64")
_ARM64 = HardwareProfile(os_name="windows", arch="arm64")
_NVIDIA = {"gpu_available": True, "gpu_vendor": "nvidia", "cuda_available": True}
_SNAPDRAGON = replace(
    _ARM64, npu_available=True, npu_vendor="qualcomm", gpu_available=True, gpu_vendor="qualcomm"
)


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
        return self.devices if name == "serve" else "version: 1.2 (build 13499, commit 79513e8fb)"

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
        settings: Settings = _SETTINGS,
        route: str = "voice_chat",
        geniex_unavailable: str | None = None,
    ) -> LLMServeProfileResolution:
        return resolve_llm_serve_profile(
            route,
            profile,
            PreflightResult(tokens=list(tokens), dll_discovery_log=[], probe_errors={}),
            settings=settings,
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
    ("version", "reason"),
    [("b13499", None), ("g79513e8fb", None), ("b9999", "LLAMA_CPP_VERSION is b9999; run scripts/provision.py install")],
)
def test_a_requested_llama_version_must_match(host: _Host, version: str, reason: str | None) -> None:
    host.write(host.llama)

    resolution = host.resolve(_WINDOWS, settings=replace(_SETTINGS, llama_cpp_version=version))

    assert (reason or "") in (resolution.degraded_reason or "")
    assert (resolution.degraded_reason is None) is (reason is None)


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


def test_the_operator_binary_path_puts_the_profile_it_names_first(host: _Host) -> None:
    host.write(host.llama)
    host.devices = _CUDA
    nvidia = replace(_LINUX, **_NVIDIA)
    helper = host.write(host.helper("linux_amd64_gpu_nvidia_cuda_helper"))
    other = host.write(host.root / "elsewhere" / "llama.exe")

    def resolve(path: Path) -> LLMServeProfileResolution:
        return host.resolve(nvidia, settings=replace(_SETTINGS, llama_cpp_binary_path=str(path)))

    assert host.resolve(nvidia).binary_path == host.llama
    assert resolve(helper).binary_path == helper
    assert resolve(other).binary_path == other
    unknown = resolve(host.root / "old" / "llama-server")
    assert unknown.binary_path == host.llama
    assert "LLAMA_CPP_BINARY_PATH names no server usable here" in unknown.selected_reason


def test_missing_server_and_model_are_reported_together(host: _Host) -> None:
    host.entry.local_path.unlink()

    resolution = host.resolve(replace(_WINDOWS, **_NVIDIA))

    assert resolution.serve_profile_id == "windows_amd64_cpu"
    assert resolution.degraded_reasons == [
        "Degraded-no-local-model-artifact",
        "Degraded-no-sidecar-binary: llama.cpp is not installed; run scripts/provision.py install",
    ]


def test_managed_endpoint_ignores_the_external_server_url(host: _Host) -> None:
    host.write(host.llama)
    settings = replace(_SETTINGS, llama_cpp_base_url="http://127.0.0.1:8888", llama_cpp_port=18080)

    assert host.resolve(_WINDOWS, settings=settings).base_url == "http://127.0.0.1:18080"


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
