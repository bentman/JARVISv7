"""What preflight proves on this computer, and on an ARM one with a Qualcomm NPU."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import onnxruntime
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware import preflight, qnn_provider
from backend.app.hardware.preflight import run_preflight

X64 = ["hw-cpu-base", "hw-x64-base"]
QNN = ["hw-cpu-base", "hw-arm64-base", "hw-npu-qualcomm-qnn"]
QUALCOMM = HardwareProfile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm")


@pytest.fixture(autouse=True)
def dll_folders(monkeypatch) -> list[str]:
    """The folders Windows was told to load libraries from."""
    folders: list[str] = []
    monkeypatch.setattr(os, "add_dll_directory", folders.append, raising=False)
    monkeypatch.setattr(preflight, "_CACHE", {})
    return folders


def test_installed_packages_are_proven_and_a_missing_one_is_named(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "onnx_asr", None)

    result = run_preflight(HardwareProfile(os_name="linux"), X64)

    assert {"import:onnxruntime", "import:kokoro_onnx", "ep:CPUExecutionProvider"} <= set(result.tokens)
    assert "import:onnx_asr:MISSING" in result.tokens
    assert list(result.probe_errors) == ["onnx_asr"]


@pytest.mark.parametrize(("library", "token"), [(None, "dll:cudnn:MISSING"), ("cudnn64_9.dll", "dll:cudnn")])
def test_windows_cuda_speech_needs_the_cudnn_library(monkeypatch, library, token) -> None:
    # ONNX Runtime offers CUDA without cuDNN, then fails to load the speech models.
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: ["CUDAExecutionProvider"])
    monkeypatch.setattr(preflight.ctypes.util, "find_library", lambda _name: library)

    result = run_preflight(HardwareProfile(os_name="windows"), X64)

    assert [item for item in result.tokens if "cudnn" in item] == [token]


@pytest.mark.parametrize(("files", "token"), [
    (("llama-server.exe", "OpenCL.dll"), "opencl:adreno"), (("llama-server.exe",), "opencl:adreno:MISSING"),
])
def test_the_adreno_build_is_used_only_when_complete(monkeypatch, tmp_path, dll_folders, files, token) -> None:
    folder = tmp_path / "runtimes" / "llama.cpp" / "windows-arm64-adreno-opencl"
    folder.mkdir(parents=True)
    for name in files:
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(preflight, "REPO_ROOT", tmp_path)
    profile = HardwareProfile(os_name="windows", arch="arm64", gpu_available=True, gpu_vendor="qualcomm")

    tokens = run_preflight(profile, ["hw-cpu-base"]).tokens

    assert [item for item in tokens if item.startswith("opencl")] == [token]
    assert dll_folders == ([str(folder)] if token == "opencl:adreno" else [])


@pytest.fixture
def qnn(monkeypatch, tmp_path, dll_folders) -> SimpleNamespace:
    """The Qualcomm package as installed on an ARM computer, and what ONNX Runtime does with it."""
    package = tmp_path / "onnxruntime_qnn"
    package.mkdir()
    for name in ("__init__.py", "onnxruntime_providers_qnn.dll", "QnnHtp.dll"):
        (package / name).write_text("", encoding="utf-8")
    providers = ["CPUExecutionProvider"]
    versions = {"onnxruntime-qnn": "2.3.0"}
    host = SimpleNamespace(package=package, providers=providers, versions=versions, registered=[], refuses=False)

    def register(name: str, library: str) -> None:
        host.registered.append((name, library, list(dll_folders)))
        if not host.refuses:
            providers.append(name)

    def version(name: str) -> str:
        if name in versions:
            return versions[name]
        raise preflight.importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setitem(sys.modules, "onnxruntime_qnn", SimpleNamespace(
        __file__=str(package / "__init__.py"),
        LIB_DIR_FULL_PATH=str(package),
        get_library_path=lambda: str(package / "onnxruntime_providers_qnn.dll"),
        get_qnn_htp_path=lambda: str(package / "QnnHtp.dll"),
    ))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace())
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: list(providers))
    monkeypatch.setattr(onnxruntime, "register_execution_provider_library", register, raising=False)
    monkeypatch.setattr(onnxruntime, "__file__", str(tmp_path / "onnxruntime" / "__init__.py"))
    monkeypatch.setattr(preflight.importlib.metadata, "version", version)
    monkeypatch.delenv("QAIRT_SDK_PATH", raising=False)
    return host


def test_the_npu_is_proven_once_its_provider_is_registered(qnn) -> None:
    result = run_preflight(QUALCOMM, QNN)

    assert {"import:onnxruntime-qnn", "ep:QNNExecutionProvider", "dll:QnnHtp"} <= set(result.tokens)
    assert result.probe_errors == {}
    library = qnn.package / "onnxruntime_providers_qnn.dll"
    assert qnn.registered == [("QNNExecutionProvider", str(library), [str(qnn.package)])]
    assert qnn_provider.get_qnn_provider_options() == {"backend_path": str(qnn.package / "QnnHtp.dll")}


@pytest.mark.parametrize(
    ("removed", "missing", "error"),
    [
        ("onnxruntime_providers_qnn.dll", "ep:QNNExecutionProvider:MISSING", "provider library not found"),
        ("QnnHtp.dll", "dll:QnnHtp:MISSING", None),
        ("package", "import:onnxruntime-qnn:MISSING", None),
        ("registration", "ep:QNNExecutionProvider:MISSING", "not exposed after registration"),
    ],
)
def test_an_incomplete_npu_install_says_what_is_missing(qnn, removed, missing, error) -> None:
    if removed == "package":
        qnn.versions.clear()
    elif removed == "registration":
        qnn.refuses = True
    else:
        (qnn.package / removed).unlink()

    result = run_preflight(QUALCOMM, QNN)

    assert missing in result.tokens
    if error:
        assert error in result.probe_errors["onnxruntime.qnn.provider_activation"]


def test_a_separate_qualcomm_sdk_can_supply_the_npu_library(monkeypatch, qnn, tmp_path, dll_folders) -> None:
    (qnn.package / "QnnHtp.dll").unlink()
    library = tmp_path / "sdk" / "lib" / "QnnHtp.dll"
    library.parent.mkdir(parents=True)
    library.write_text("", encoding="utf-8")
    monkeypatch.setenv("QAIRT_SDK_PATH", str(tmp_path / "sdk"))

    assert "dll:QnnHtp" in run_preflight(QUALCOMM, QNN).tokens
    assert str(library.parent) in dll_folders
    assert qnn_provider.get_qnn_provider_options() == {"backend_path": str(library)}


class _Options:
    def __init__(self) -> None:
        self.entries: dict[str, str] = {}
        self.devices: list[object] = []

    def add_session_config_entry(self, key: str, value: str) -> None:
        self.entries[key] = value

    def add_provider_for_devices(self, devices: list[object], _options: dict[str, str]) -> None:
        self.devices = devices


@pytest.mark.parametrize(("offers_device", "method"), [
    (True, "ep_device_with_backend_path"), (False, "provider_list_with_backend_path"),
])
def test_a_model_loads_on_the_npu_and_never_quietly_on_the_cpu(monkeypatch, qnn, offers_device, method) -> None:
    device = SimpleNamespace(ep_name="QNNExecutionProvider")
    other = SimpleNamespace(ep_name="CPUExecutionProvider")
    loaded: list[tuple[_Options, dict]] = []

    def session(_path: str, *, sess_options: _Options, **rest):
        loaded.append((sess_options, rest))
        return SimpleNamespace()

    monkeypatch.setattr(onnxruntime, "SessionOptions", _Options)
    monkeypatch.setattr(onnxruntime, "InferenceSession", session)
    monkeypatch.setattr(
        onnxruntime, "get_ep_devices", lambda: [other, device] if offers_device else [other], raising=False
    )

    _session, used = qnn_provider.create_qnn_session("model.onnx")

    [(options, rest)] = loaded
    assert used == method
    assert options.entries == {"session.disable_cpu_ep_fallback": "1"}
    assert options.devices == ([device] if offers_device else [])
    assert rest.get("providers") == (None if offers_device else ["QNNExecutionProvider"])


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("nodes that are assigned to the default CPU EP, but fallback is disabled", "qnn-epcontext-not-claimed"),
        ("no kernel for com.microsoft.EPContext(1) (ep:'CPUExecutionProvider')", "qnn-epcontext-not-claimed"),
        ("out of memory", "qnn-session-create-failed"),
    ],
)
def test_a_model_the_npu_cannot_load_says_why(monkeypatch, qnn, failure, reason) -> None:
    def refuse(*_args, **_kwargs):
        raise RuntimeError(failure)

    monkeypatch.setattr(onnxruntime, "InferenceSession", refuse)
    monkeypatch.setattr(onnxruntime, "get_ep_devices", lambda: [], raising=False)

    with pytest.raises(RuntimeError, match=f"reason={reason}"):
        qnn_provider.create_qnn_session("model.onnx")
