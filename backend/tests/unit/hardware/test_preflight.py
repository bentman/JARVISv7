from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware import preflight


def _make_profile(**overrides) -> HardwareProfile:
    return HardwareProfile(**overrides)


def _make_module(*providers: str):
    return SimpleNamespace(get_available_providers=lambda: list(providers))


def test_preflight_emits_import_token_for_installed_package(monkeypatch) -> None:
    preflight._CACHE.clear()

    def fake_import(name: str):
        if name == "pytest":
            return SimpleNamespace(__name__=name)
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(_make_profile(os_name="linux"), ["dev"])

    assert "import:pytest" in result.tokens


def test_preflight_emits_missing_token_for_uninstalled_package(monkeypatch) -> None:
    preflight._CACHE.clear()

    def fake_import(name: str):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(_make_profile(os_name="linux"), ["dev"])

    assert "import:pytest:MISSING" in result.tokens
    assert "pytest" in result.probe_errors


def test_preflight_is_idempotent_in_same_process(monkeypatch) -> None:
    preflight._CACHE.clear()
    calls = {"bootstrap": 0, "imports": 0}

    def fake_bootstrap(profile, tokens, log):
        calls["bootstrap"] += 1

    def fake_imports(installed_extras, tokens, probe_errors, profile):
        calls["imports"] += 1
        tokens.append("import:pytest")

    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", fake_bootstrap)
    monkeypatch.setattr(preflight, "_probe_imports", fake_imports)
    monkeypatch.setattr(preflight, "_probe_execution_providers", lambda tokens, errors: None)

    first = preflight.run_preflight(_make_profile(os_name="linux"), ["dev"])
    second = preflight.run_preflight(_make_profile(os_name="linux"), ["dev"])

    assert first.tokens == second.tokens
    assert calls == {"bootstrap": 1, "imports": 1}


def test_preflight_dll_bootstrap_survives_windows_missing_dll_without_raising(monkeypatch) -> None:
    preflight._CACHE.clear()
    monkeypatch.setattr(
        preflight,
        "_candidate_dll_roots",
        lambda profile: [("cuda", Path("C:/missing-sdk"))],
    )
    monkeypatch.setattr(
        preflight.importlib,
        "import_module",
        lambda name: SimpleNamespace(__name__=name),
    )

    result = preflight.run_preflight(
        _make_profile(
            os_name="windows",
            arch="amd64",
            gpu_available=True,
            gpu_vendor="nvidia",
            cuda_available=True,
        ),
        ["hw-cpu-base"],
    )

    assert any(entry.startswith("cuda:missing:") for entry in result.dll_discovery_log)


def test_preflight_marks_adreno_opencl_when_sidecar_artifacts_are_staged(monkeypatch, tmp_path) -> None:
    preflight._CACHE.clear()
    runtime_dir = tmp_path / "runtimes" / "llama.cpp" / "windows-arm64-adreno-opencl"
    runtime_dir.mkdir(parents=True)
    (runtime_dir / "llama-server.exe").write_bytes(b"exe")
    (runtime_dir / "OpenCL.dll").write_bytes(b"dll")
    added_paths: list[str] = []

    monkeypatch.setattr(preflight, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(preflight, "_available_dll_directory_api", lambda: added_paths.append)

    result = preflight.run_preflight(
        _make_profile(
            os_name="windows",
            arch="arm64",
            gpu_available=True,
            gpu_vendor="qualcomm",
        ),
        ["hw-cpu-base"],
    )

    assert "opencl:adreno" in result.tokens
    assert "dll:OpenCL" in result.tokens
    assert added_paths == [str(runtime_dir)]
    assert any(entry.startswith("OpenCL:added:") for entry in result.dll_discovery_log)


def test_preflight_marks_adreno_opencl_missing_when_sidecar_artifacts_are_absent(monkeypatch, tmp_path) -> None:
    preflight._CACHE.clear()
    monkeypatch.setattr(preflight, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(
        _make_profile(
            os_name="windows",
            arch="arm64",
            gpu_available=True,
            gpu_vendor="qualcomm",
        ),
        ["hw-cpu-base"],
    )

    assert "opencl:adreno:MISSING" in result.tokens
    assert "opencl:adreno" not in result.tokens
    assert any(entry.startswith("OpenCL:missing:") for entry in result.dll_discovery_log)


def test_preflight_ep_probe_emits_ep_tokens_when_onnxruntime_available(monkeypatch) -> None:
    preflight._CACHE.clear()

    def fake_import(name: str):
        modules = {
            "onnxruntime": _make_module("CUDAExecutionProvider", "DmlExecutionProvider"),
            "onnx_asr": SimpleNamespace(__name__=name),
            "kokoro_onnx": SimpleNamespace(__name__=name),
            "openwakeword": SimpleNamespace(__name__=name),
        }
        if name in modules:
            return modules[name]
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(_make_profile(os_name="linux"), ["hw-x64-base"])

    assert "import:onnxruntime" in result.tokens
    assert "ep:CUDAExecutionProvider" in result.tokens
    assert "ep:DmlExecutionProvider" in result.tokens


def test_preflight_reports_whether_windows_cuda_provider_has_cudnn(monkeypatch) -> None:
    monkeypatch.setattr(preflight.importlib, "import_module", lambda name: _make_module("CUDAExecutionProvider"))
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    for found, expected in ((None, "dll:cudnn:MISSING"), ("C:/cudnn/cudnn64_9.dll", "dll:cudnn")):
        preflight._CACHE.clear()
        monkeypatch.setattr(preflight.ctypes.util, "find_library", lambda name, found=found: found)
        result = preflight.run_preflight(_make_profile(os_name="windows"), ["hw-x64-base"])
        assert [token for token in result.tokens if "cudnn" in token] == [expected]
        assert any(entry.startswith("cudnn:missing:") for entry in result.dll_discovery_log) == (found is None)
        assert result.probe_errors == {}


def test_preflight_probes_linux_openwakeword_import(monkeypatch) -> None:
    preflight._CACHE.clear()
    calls: list[str] = []

    def fake_import(name: str):
        calls.append(name)
        if name in {"onnxruntime", "onnx_asr", "kokoro_onnx", "openwakeword"}:
            return _make_module()
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(_make_profile(os_name="linux", arch="amd64"), ["hw-x64-base"])

    assert "openwakeword" in calls
    assert "import:openwakeword" in result.tokens


def test_preflight_ep_probe_skipped_when_onnxruntime_not_imported(monkeypatch) -> None:
    preflight._CACHE.clear()
    calls: list[str] = []

    def fake_import(name: str):
        calls.append(name)
        if name == "onnxruntime":
            raise AssertionError("onnxruntime should not be probed without the import token")
        if name in {"pytest", "pytest_cov", "httpx2", "ruff", "mypy"}:
            return SimpleNamespace(__name__=name)
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)

    result = preflight.run_preflight(_make_profile(os_name="linux"), ["dev"])

    assert "onnxruntime" not in calls
    assert "ep:CUDAExecutionProvider" not in result.tokens


def test_qnn_preflight_probes_transformers_import(monkeypatch) -> None:
    preflight._CACHE.clear()
    calls: list[str] = []

    def fake_import(name: str):
        calls.append(name)
        if name == "onnxruntime":
            return _make_module()
        if name == "transformers":
            return SimpleNamespace(__name__=name)
        if name == "onnxruntime_qnn":
            raise ModuleNotFoundError(name)
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(
        preflight,
        "_activate_qnn_execution_provider_if_applicable",
        lambda profile, extras, tokens, errors, log: None,
    )
    monkeypatch.setattr(
        preflight.importlib.metadata,
        "version",
        lambda name: "2.0" if name == "onnxruntime-qnn" else "0.0",
    )

    result = preflight.run_preflight(
        _make_profile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm"),
        ["hw-npu-qualcomm-qnn"],
    )

    assert "transformers" in calls
    assert "import:transformers" in result.tokens


def test_qnn_preflight_discovers_htp_dll_from_qnn_package(
    monkeypatch,
    tmp_path,
) -> None:
    preflight._CACHE.clear()
    module_root = tmp_path / "onnxruntime"
    qnn_module_root = tmp_path / "onnxruntime_qnn"
    module_root.mkdir()
    qnn_module_root.mkdir()
    module_file = module_root / "__init__.py"
    qnn_module_file = qnn_module_root / "__init__.py"
    module_file.write_text("", encoding="utf-8")
    qnn_module_file.write_text("", encoding="utf-8")
    htp_path = qnn_module_root / "QnnHtp.dll"
    htp_path.write_text("", encoding="utf-8")

    def fake_import(name: str):
        if name == "onnxruntime_qnn":
            return SimpleNamespace(__file__=str(qnn_module_file))
        if name == "onnxruntime":
            return SimpleNamespace(
                __file__=str(module_file),
                get_available_providers=lambda: ["QNNExecutionProvider", "CPUExecutionProvider"],
            )
        if name == "transformers":
            return SimpleNamespace(__name__=name)
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(
        preflight,
        "_activate_qnn_execution_provider_if_applicable",
        lambda profile, extras, tokens, errors, log: None,
    )
    monkeypatch.setattr(
        preflight.importlib.metadata,
        "version",
        lambda name: "2.3.0" if name == "onnxruntime-qnn" else "0.0",
    )

    result = preflight.run_preflight(
        _make_profile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm"),
        ["hw-npu-qualcomm-qnn"],
    )

    assert "ep:QNNExecutionProvider" in result.tokens
    assert "dll:QnnHtp" in result.tokens
    assert "qnn:htp_path" in result.tokens
    assert f"qnn:backend_path:{htp_path}" in result.tokens
    assert "onnxruntime.qnn.plugin" not in result.probe_errors


def test_qnn_preflight_marks_qnn_ep_missing_when_provider_absent(monkeypatch, tmp_path) -> None:
    preflight._CACHE.clear()
    module_root = tmp_path / "onnxruntime"
    qnn_module_root = tmp_path / "onnxruntime_qnn"
    module_root.mkdir()
    qnn_module_root.mkdir()
    module_file = module_root / "__init__.py"
    qnn_module_file = qnn_module_root / "__init__.py"
    module_file.write_text("", encoding="utf-8")
    qnn_module_file.write_text("", encoding="utf-8")
    htp_path = qnn_module_root / "QnnHtp.dll"
    htp_path.write_text("", encoding="utf-8")

    def fake_import(name: str):
        if name == "onnxruntime_qnn":
            return SimpleNamespace(__file__=str(qnn_module_file))
        if name == "onnxruntime":
            return SimpleNamespace(
                __file__=str(module_file),
                get_available_providers=lambda: ["AzureExecutionProvider", "CPUExecutionProvider"],
            )
        if name == "transformers":
            return SimpleNamespace(__name__=name)
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(
        preflight,
        "_activate_qnn_execution_provider_if_applicable",
        lambda profile, extras, tokens, errors, log: None,
    )
    monkeypatch.setattr(
        preflight.importlib.metadata,
        "version",
        lambda name: "2.3.0" if name == "onnxruntime-qnn" else "0.0",
    )

    result = preflight.run_preflight(
        _make_profile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm"),
        ["hw-npu-qualcomm-qnn"],
    )

    assert "ep:QNNExecutionProvider:MISSING" in result.tokens
    assert "qnn:htp_path" in result.tokens
    assert f"qnn:backend_path:{htp_path}" in result.tokens


def test_qnn_preflight_surfaces_missing_transformers(monkeypatch) -> None:
    preflight._CACHE.clear()

    def fake_import(name: str):
        if name == "onnxruntime":
            return _make_module()
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(
        preflight,
        "_activate_qnn_execution_provider_if_applicable",
        lambda profile, extras, tokens, errors, log: None,
    )
    monkeypatch.setattr(
        preflight.importlib.metadata,
        "version",
        lambda name: "2.0" if name == "onnxruntime-qnn" else "0.0",
    )

    result = preflight.run_preflight(
        _make_profile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm"),
        ["hw-npu-qualcomm-qnn"],
    )

    assert "import:transformers:MISSING" in result.tokens
    assert "transformers" in result.probe_errors


def test_qnn_preflight_activates_provider_before_provider_probe(monkeypatch) -> None:
    preflight._CACHE.clear()
    providers = ["CPUExecutionProvider"]

    def fake_import(name: str):
        if name == "onnxruntime":
            return SimpleNamespace(
                __file__="C:/site-packages/onnxruntime/__init__.py",
                get_available_providers=lambda: list(providers),
            )
        if name == "transformers":
            return SimpleNamespace(__name__=name)
        if name == "onnxruntime_qnn":
            return SimpleNamespace(__file__="C:/site-packages/onnxruntime_qnn/__init__.py")
        return SimpleNamespace(__name__=name)

    def fake_activate(profile, extras, tokens, errors, log):
        providers.append("QNNExecutionProvider")
        tokens.append("qnn:provider_library_registered")
        log.append("QNNProvider:library:C:/site-packages/onnxruntime_qnn/onnxruntime_providers_qnn.dll")

    monkeypatch.setattr(preflight.importlib, "import_module", fake_import)
    monkeypatch.setattr(preflight, "_bootstrap_windows_dlls", lambda profile, tokens, log: None)
    monkeypatch.setattr(preflight, "_activate_qnn_execution_provider_if_applicable", fake_activate)
    monkeypatch.setattr(preflight.importlib.metadata, "version", lambda name: "2.3.0")
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: iter(()))

    result = preflight.run_preflight(
        _make_profile(os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm"),
        ["hw-npu-qualcomm-qnn"],
    )

    assert "qnn:provider_library_registered" in result.tokens
    assert "ep:QNNExecutionProvider" in result.tokens
    assert "ep:QNNExecutionProvider:MISSING" not in result.tokens
