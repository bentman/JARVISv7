from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware import llama_runtime
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.catalog import ModelCatalogError, ModelEntry
from backend.app.models.llm_profiles import resolve_llm_serve_profile


def _entry(tmp_path: Path) -> ModelEntry:
    model_file = tmp_path / "models" / "assistant-small-q4" / "model.gguf"
    return ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_file),
            "routes": [
                "voice_chat",
                "text_chat",
                "research",
                "code_plan",
                "tool_plan",
            ],
            "generation_defaults": {
                "temperature": 0.7,
                "max_tokens": 256,
            },
            "serve_profiles": {
                "hardware_profiles": {
                    "windows_amd64_cpu": {
                        "profile_id": "windows_amd64_cpu",
                        "os": "windows",
                        "arch": "amd64",
                        "provisioning_extras": ["hw-cpu-base", "hw-x64-base", "hw-x64-ort-cpu"],
                        "accelerator": "cpu",
                        "runtime_artifact": {
                            "source": {"type": "pending-pinned-release", "reason": "S-G1-pending"},
                            "binary_path": str(tmp_path / "bin" / "amd64-cpu" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "amd64-cpu" / "llama-server.exe"),
                        "base_url": "http://127.0.0.1:8080",
                        "launch": {
                            "ctx_size": 4096,
                            "threads": 6,
                            "threads_batch": 12,
                            "batch_size": 512,
                            "ubatch_size": 128,
                            "gpu_layers": 0,
                            "cache_type_k": "q8_0",
                            "cache_type_v": "q8_0",
                        },
                    },
                    "windows_arm64_cpu": {
                        "profile_id": "windows_arm64_cpu",
                        "os": "windows",
                        "arch": "arm64",
                        "provisioning_extras": ["hw-cpu-base", "hw-arm64-base", "hw-arm64-ort-cpu"],
                        "accelerator": "cpu",
                        "runtime_artifact": {
                            "source": {"type": "pending-pinned-release", "reason": "S-G1-pending"},
                            "binary_path": str(tmp_path / "bin" / "arm64-cpu" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "arm64-cpu" / "llama-server.exe"),
                        "base_url": "http://127.0.0.1:8080",
                        "launch": {
                            "ctx_size": 4096,
                            "threads": 4,
                            "threads_batch": 8,
                            "batch_size": 512,
                            "ubatch_size": 128,
                            "gpu_layers": 0,
                            "cache_type_k": "q4_0",
                            "cache_type_v": "q4_0",
                        },
                    },
                    "windows_amd64_gpu_nvidia_cuda": {
                        "profile_id": "windows_amd64_gpu_nvidia_cuda",
                        "os": "windows",
                        "arch": "amd64",
                        "provisioning_extras": ["hw-gpu-nvidia-cuda"],
                        "accelerator": "gpu.cuda",
                        "runtime_artifact": {
                            "source": {"type": "pending-pinned-release", "reason": "S-G1-pending"},
                            "binary_path": str(tmp_path / "bin" / "amd64-cuda" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "amd64-cuda" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-accelerator-unavailable",
                        "launch": {
                            "ctx_size": 8192,
                            "gpu_layers": "all",
                            "split_mode": "layer",
                            "main_gpu": 0,
                            "flash_attn": "on",
                            "batch_size": 2048,
                            "ubatch_size": 512,
                        },
                    },
                    "windows_amd64_gpu_amd": {
                        "profile_id": "windows_amd64_gpu_amd",
                        "os": "windows",
                        "arch": "amd64",
                        "provisioning_extras": ["hw-gpu-amd"],
                        "accelerator": "gpu.vulkan",
                        "runtime_artifact": {
                            "source": {
                                "type": "pending-pinned-release",
                                "reason": "S-G1-pending",
                                "candidate_artifact_families": ["vulkan", "hip"],
                            },
                            "binary_path": str(tmp_path / "bin" / "amd64-amd" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "amd64-amd" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-accelerator-unavailable",
                    },
                    "windows_amd64_gpu_intel": {
                        "profile_id": "windows_amd64_gpu_intel",
                        "os": "windows",
                        "arch": "amd64",
                        "provisioning_extras": ["hw-gpu-intel"],
                        "accelerator": "gpu.vulkan",
                        "runtime_artifact": {
                            "source": {
                                "type": "pending-pinned-release",
                                "reason": "S-G1-pending",
                                "candidate_artifact_families": ["vulkan", "openvino", "sycl"],
                            },
                            "binary_path": str(tmp_path / "bin" / "amd64-intel" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "amd64-intel" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-accelerator-unavailable",
                    },
                    "windows_arm64_npu_qualcomm_base": {
                        "profile_id": "windows_arm64_npu_qualcomm_base",
                        "os": "windows",
                        "arch": "arm64",
                        "provisioning_extras": ["hw-npu-qualcomm-qnn"],
                        "accelerator": "npu.hexagon_candidate",
                        "runtime_artifact": {
                            "source": {
                                "type": "pending-viability",
                                "reason": "S-G1-pending",
                                "candidate_runtime_findings": {
                                    "windows_on_snapdragon": "build-package-flow",
                                    "device_examples": ["cpu", "adreno-opencl", "hexagon-htp"],
                                    "release_asset": "none-confirmed",
                                },
                            },
                            "binary_path": str(tmp_path / "bin" / "arm64-hexagon" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "arm64-hexagon" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-accelerator-unavailable",
                    },
                    "windows_arm64_gpu_qualcomm_adreno_opencl": {
                        "profile_id": "windows_arm64_gpu_qualcomm_adreno_opencl",
                        "os": "windows",
                        "arch": "arm64",
                        "provisioning_extras": ["hw-arm64-base"],
                        "accelerator": "gpu.opencl.adreno",
                        "runtime_artifact": {
                            "source": {
                                "type": "build-required",
                                "reason": "no-pinned-release-asset",
                                "upstream": {
                                    "backend": "llama.cpp Adreno OpenCL",
                                    "build_flag": "GGML_OPENCL=ON",
                                    "platform": "Windows on Snapdragon",
                                },
                                "candidate_runtime_findings": {
                                    "windows_on_snapdragon": "build-flow",
                                    "gpu_backend": "adreno-opencl",
                                    "release_asset": "none-confirmed",
                                    "optimized_quantization": "Q4_0",
                                    "current_model_quantization": "Q4_K_M",
                                },
                            },
                            "binary_path": str(tmp_path / "bin" / "arm64-adreno-opencl" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "arm64-adreno-opencl" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-opencl-build-required",
                        "launch": {
                            "ctx_size": 4096,
                            "batch_size": 128,
                            "ubatch_size": 32,
                            "gpu_layers": "all",
                            "flash_attn": "off",
                        },
                    },
                    "windows_arm64_npu_qualcomm_qnn": {
                        "profile_id": "windows_arm64_npu_qualcomm_qnn",
                        "os": "windows",
                        "arch": "arm64",
                        "provisioning_extras": ["hw-npu-qualcomm-qnn"],
                        "accelerator": "npu.qnn",
                        "runtime_artifact": {
                            "source": {
                                "type": "pending-viability",
                                "reason": "S-G1-pending",
                                "project_label": "npu.qnn",
                                "runtime_mapping": "pending-hexagon-qnn-viability",
                                "candidate_runtime_findings": {
                                    "windows_on_snapdragon": "build-package-flow",
                                    "device_examples": ["cpu", "adreno-opencl", "hexagon-htp"],
                                    "release_asset": "none-confirmed",
                                },
                            },
                            "binary_path": str(tmp_path / "bin" / "arm64-qnn" / "llama-server.exe"),
                            "required_files": ["llama-server.exe"],
                        },
                        "binary_path": str(tmp_path / "bin" / "arm64-qnn" / "llama-server.exe"),
                        "close_if_unavailable": "Degraded-no-sidecar-binary",
                        "launch": {
                            "ctx_size": 4096,
                            "device": "qnn",
                            "batch_size": 128,
                            "ubatch_size": 128,
                        },
                    },
                },
            },
        },
    )


def _settings() -> Settings:
    return Settings(
        llama_cpp_base_url="",
        llama_cpp_model_path=None,
        llama_cpp_binary_path=None,
    )


def _with_linux_cpu_profiles(entry: ModelEntry, tmp_path: Path) -> ModelEntry:
    profiles = entry.config["serve_profiles"]["hardware_profiles"]
    for arch in ("amd64", "arm64"):
        binary_path = tmp_path / "bin" / f"linux-{arch}-cpu" / "llama-server"
        profiles[f"linux_{arch}_cpu"] = {
            "profile_id": f"linux_{arch}_cpu",
            "os": "linux",
            "arch": arch,
            "accelerator": "cpu",
            "runtime_artifact": {
                "source": {"type": "url_tar_gz", "url": "https://example.invalid/llama.tar.gz"},
                "binary_path": str(binary_path),
                "required_files": ["llama-server"],
            },
            "binary_path": str(binary_path),
            "base_url": "http://127.0.0.1:8080",
            "launch": {"ctx_size": 4096, "gpu_layers": 0},
        }
    return entry


def _preflight(tokens: list[str] | None = None) -> PreflightResult:
    return PreflightResult(tokens=tokens or [], dll_discovery_log=[], probe_errors={})


def test_resolve_windows_amd64_cpu_profile_with_existing_artifacts(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    binary_path = tmp_path / "bin" / "amd64-cpu" / "llama-server.exe"
    binary_path.parent.mkdir(parents=True)
    binary_path.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "voice_chat",
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=_settings(),
        entry=entry,
    )

    assert resolution.model_id == "assistant-small-q4"
    assert resolution.route == "voice_chat"
    assert resolution.serve_profile_id == "windows_amd64_cpu"
    assert resolution.local_model_path == entry.local_path
    assert resolution.binary_path == binary_path
    assert resolution.base_url == "http://127.0.0.1:8080"
    assert resolution.accelerator == "cpu"
    assert resolution.launch["gpu_layers"] == 0
    assert resolution.generation_defaults["temperature"] == 0.7
    assert resolution.degraded_reason is None


def test_resolve_windows_arm64_cpu_profile_first(tmp_path: Path) -> None:
    resolution = resolve_llm_serve_profile(
        "text_chat",
        HardwareProfile(os_name="windows", arch="arm64"),
        _preflight(),
        settings=_settings(),
        entry=_entry(tmp_path),
    )

    assert resolution.serve_profile_id == "windows_arm64_cpu"
    assert resolution.accelerator == "cpu"
    assert resolution.selected_reason == "selected current-host CPU serve profile windows_arm64_cpu"
    assert resolution.degraded_reasons == [
        "Degraded-no-local-model-artifact",
        "Degraded-no-sidecar-binary",
    ]


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_resolve_linux_cpu_profile_with_existing_artifacts(tmp_path: Path, arch: str) -> None:
    entry = _with_linux_cpu_profiles(_entry(tmp_path), tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    binary_path = tmp_path / "bin" / f"linux-{arch}-cpu" / "llama-server"
    binary_path.parent.mkdir(parents=True)
    binary_path.write_bytes(b"server")
    binary_path.chmod(0o755)

    resolution = resolve_llm_serve_profile(
        "voice_chat",
        HardwareProfile(os_name="linux", arch=arch),
        _preflight(),
        settings=_settings(),
        entry=entry,
    )

    assert resolution.serve_profile_id == f"linux_{arch}_cpu"
    assert resolution.accelerator == "cpu"
    assert resolution.binary_path == binary_path
    assert resolution.degraded_reason is None


def test_resolve_reports_amd64_cuda_as_degraded_until_evidence_exists(tmp_path: Path) -> None:
    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(
            os_name="windows",
            arch="amd64",
            gpu_available=True,
            gpu_vendor="nvidia",
            cuda_available=True,
        ),
        _preflight(),
        settings=_settings(),
        flags=CapabilityFlags(supports_cuda_llm=True),
        entry=_entry(tmp_path),
    )

    assert [(candidate.profile_id, candidate.reason) for candidate in resolution.degraded_candidates] == [
        ("windows_amd64_gpu_nvidia_cuda", "Degraded-no-sidecar-binary"),
        ("windows_amd64_gpu_amd", "Degraded-accelerator-unavailable"),
        ("windows_amd64_gpu_intel", "Degraded-accelerator-unavailable"),
    ]


def test_non_cuda_gpu_profiles_do_not_block_cpu_fallback(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    cpu_binary = tmp_path / "bin" / "amd64-cpu" / "llama-server.exe"
    cpu_binary.parent.mkdir(parents=True)
    cpu_binary.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(os_name="windows", arch="amd64", gpu_available=True, gpu_vendor="amd"),
        _preflight(),
        settings=_settings(),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_amd64_cpu"
    assert resolution.accelerator == "cpu"
    assert resolution.binary_path == cpu_binary
    assert resolution.degraded_reason is None
    assert [(candidate.profile_id, candidate.reason) for candidate in resolution.degraded_candidates] == [
        ("windows_amd64_gpu_nvidia_cuda", "Degraded-accelerator-unavailable"),
        ("windows_amd64_gpu_amd", "Degraded-accelerator-unavailable"),
        ("windows_amd64_gpu_intel", "Degraded-accelerator-unavailable"),
    ]


def test_non_cuda_gpu_profiles_are_not_selected_for_unrelated_hardware(tmp_path: Path) -> None:
    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(os_name="windows", arch="arm64"),
        _preflight(),
        settings=_settings(),
        entry=_entry(tmp_path),
    )

    assert resolution.serve_profile_id == "windows_arm64_cpu"
    assert {candidate.profile_id for candidate in resolution.degraded_candidates} == {
        "windows_arm64_gpu_qualcomm_adreno_opencl",
        "windows_arm64_npu_qualcomm_base",
        "windows_arm64_npu_qualcomm_qnn",
    }


def test_resolve_selects_amd64_cuda_when_runtime_evidence_exists(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    cuda_binary = tmp_path / "bin" / "amd64-cuda" / "llama-server.exe"
    cuda_binary.parent.mkdir(parents=True)
    cuda_binary.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(
            os_name="windows",
            arch="amd64",
            gpu_available=True,
            gpu_vendor="nvidia",
            cuda_available=True,
        ),
        _preflight(),
        settings=_settings(),
        flags=CapabilityFlags(supports_cuda_llm=True),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_amd64_gpu_nvidia_cuda"
    assert resolution.accelerator == "gpu.cuda"
    assert resolution.binary_path == cuda_binary
    assert resolution.degraded_reason is None
    assert "windows_amd64_gpu_nvidia_cuda" not in {
        candidate.profile_id for candidate in resolution.degraded_candidates
    }


def test_resolve_reports_arm64_qnn_as_skipped_until_viable_binary_exists(tmp_path: Path) -> None:
    resolution = resolve_llm_serve_profile(
        "tool_plan",
        HardwareProfile(
            os_name="windows",
            arch="arm64",
            npu_available=True,
            npu_vendor="qualcomm",
        ),
        _preflight(["ep:QNNExecutionProvider", "dll:QnnHtp"]),
        settings=_settings(),
        flags=CapabilityFlags(qnn_available=True),
        entry=_entry(tmp_path),
    )

    assert [(candidate.profile_id, candidate.reason) for candidate in resolution.degraded_candidates] == [
        ("windows_arm64_npu_qualcomm_base", "Degraded-accelerator-unavailable"),
        ("windows_arm64_gpu_qualcomm_adreno_opencl", "Degraded-opencl-build-required"),
        ("windows_arm64_npu_qualcomm_qnn", "Degraded-no-sidecar-binary"),
    ]
    assert resolution.serve_profile_id == "windows_arm64_cpu"
    assert resolution.accelerator == "cpu"


def test_qualcomm_npu_base_profile_is_separate_from_qnn_sidecar(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    profiles = entry.config["serve_profiles"]["hardware_profiles"]
    base_profile = profiles["windows_arm64_npu_qualcomm_base"]
    qnn_profile = profiles["windows_arm64_npu_qualcomm_qnn"]
    adreno_profile = profiles["windows_arm64_gpu_qualcomm_adreno_opencl"]

    assert base_profile["accelerator"] == "npu.hexagon_candidate"
    assert qnn_profile["accelerator"] == "npu.qnn"
    assert adreno_profile["accelerator"] == "gpu.opencl.adreno"
    assert base_profile["runtime_artifact"]["source"]["candidate_runtime_findings"] == {
        "windows_on_snapdragon": "build-package-flow",
        "device_examples": ["cpu", "adreno-opencl", "hexagon-htp"],
        "release_asset": "none-confirmed",
    }
    assert qnn_profile["runtime_artifact"]["source"]["runtime_mapping"] == "pending-hexagon-qnn-viability"
    assert adreno_profile["runtime_artifact"]["source"]["candidate_runtime_findings"] == {
        "windows_on_snapdragon": "build-flow",
        "gpu_backend": "adreno-opencl",
        "release_asset": "none-confirmed",
        "optimized_quantization": "Q4_0",
        "current_model_quantization": "Q4_K_M",
    }


def test_resolve_selects_arm64_adreno_opencl_when_runtime_evidence_exists(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    adreno_binary = tmp_path / "bin" / "arm64-adreno-opencl" / "llama-server.exe"
    adreno_binary.parent.mkdir(parents=True)
    adreno_binary.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "tool_plan",
        HardwareProfile(
            os_name="windows",
            arch="arm64",
            gpu_available=True,
            gpu_vendor="qualcomm",
            npu_available=True,
            npu_vendor="qualcomm",
        ),
        _preflight(["opencl:adreno"]),
        settings=_settings(),
        flags=CapabilityFlags(qnn_available=True),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_arm64_gpu_qualcomm_adreno_opencl"
    assert resolution.accelerator == "gpu.opencl.adreno"
    assert resolution.binary_path == adreno_binary
    assert "device" not in resolution.launch
    assert resolution.degraded_reason is None
    assert "windows_arm64_gpu_qualcomm_adreno_opencl" not in {
        candidate.profile_id for candidate in resolution.degraded_candidates
    }


def test_resolve_selects_arm64_qnn_when_runtime_evidence_exists(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    qnn_binary = tmp_path / "bin" / "arm64-qnn" / "llama-server.exe"
    qnn_binary.parent.mkdir(parents=True)
    qnn_binary.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "tool_plan",
        HardwareProfile(
            os_name="windows",
            arch="arm64",
            npu_available=True,
            npu_vendor="qualcomm",
        ),
        _preflight(["ep:QNNExecutionProvider", "dll:QnnHtp"]),
        settings=_settings(),
        flags=CapabilityFlags(qnn_available=True),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_arm64_npu_qualcomm_qnn"
    assert resolution.accelerator == "npu.qnn"
    assert resolution.binary_path == qnn_binary
    assert resolution.launch["device"] == "qnn"
    assert (
        resolution.selected_reason
        == "selected current-host npu.qnn serve profile windows_arm64_npu_qualcomm_qnn"
    )
    assert resolution.degraded_reason is None
    assert "windows_arm64_npu_qualcomm_qnn" not in {
        candidate.profile_id for candidate in resolution.degraded_candidates
    }


def test_global_binary_override_does_not_make_arm64_qnn_candidate_viable(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    cpu_binary = tmp_path / "bin" / "arm64-cpu" / "llama-server.exe"
    cpu_binary.parent.mkdir(parents=True)
    cpu_binary.write_bytes(b"exe")

    resolution = resolve_llm_serve_profile(
        "tool_plan",
        HardwareProfile(
            os_name="windows",
            arch="arm64",
            npu_available=True,
            npu_vendor="qualcomm",
        ),
        _preflight(["ep:QNNExecutionProvider", "dll:QnnHtp"]),
        settings=Settings(
            llama_cpp_base_url="",
            llama_cpp_model_path=None,
            llama_cpp_binary_path=str(cpu_binary),
        ),
        flags=CapabilityFlags(qnn_available=True),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_arm64_cpu"
    assert resolution.accelerator == "cpu"
    assert resolution.binary_path == cpu_binary
    assert [(candidate.profile_id, candidate.reason) for candidate in resolution.degraded_candidates] == [
        ("windows_arm64_npu_qualcomm_base", "Degraded-accelerator-unavailable"),
        ("windows_arm64_gpu_qualcomm_adreno_opencl", "Degraded-opencl-build-required"),
        ("windows_arm64_npu_qualcomm_qnn", "Degraded-no-sidecar-binary"),
    ]


def test_resolve_rejects_routes_not_declared_in_catalog(tmp_path: Path) -> None:
    with pytest.raises(ModelCatalogError, match="not declared"):
        resolve_llm_serve_profile(
            "unsupported",
            HardwareProfile(os_name="windows", arch="amd64"),
            _preflight(),
            settings=_settings(),
            entry=_entry(tmp_path),
        )


@pytest.mark.parametrize(
    ("devices", "version", "binary_override", "installed", "reason"),
    [
        ("  CUDA0: GPU (1 MiB)", None, None, True, "installed llama.cpp b13499"),
        ("  CUDA0: GPU (1 MiB)", "b13499", None, True, "installed llama.cpp b13499"),
        ("  CUDA0: GPU (1 MiB)", "g79513e8fb", None, True, "installed llama.cpp b13499"),
        ("  CUDA0: GPU (1 MiB)", "b9999", None, False, "LLAMA_CPP_VERSION is b9999"),
        ("  Vulkan0: GPU (1 MiB)", None, None, False, "reports no CUDA device"),
        ("  CUDA0: GPU (1 MiB)", None, "bin/amd64-cuda/llama-server.exe", False, "gpu.cuda serve profile"),
    ],
)
def test_installed_llama_is_used_only_when_device_and_requested_version_match(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    devices: str,
    version: str | None,
    binary_override: str | None,
    installed: bool,
    reason: str,
) -> None:
    entry = _entry(tmp_path)
    entry.local_path.parent.mkdir(parents=True)
    entry.local_path.write_bytes(b"gguf")
    profile = entry.config["serve_profiles"]["hardware_profiles"]["windows_amd64_gpu_nvidia_cuda"]
    profile["installed_runtime"] = {"launch": {"ctx_size": 32768}}
    bundled = tmp_path / "bin" / "amd64-cuda" / "llama-server.exe"
    if not installed:
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b"exe")
    command = tmp_path / "llama.exe"
    command.write_bytes(b"exe")
    monkeypatch.setattr(llama_runtime, "find_installed_llama", lambda: command)
    monkeypatch.setattr(
        llama_runtime,
        "_run",
        lambda _path, name, *_args: devices if name == "serve" else "version: 1.2 (build 13499, commit 79513e8fb)",
    )

    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(
            os_name="windows", arch="amd64", gpu_available=True, gpu_vendor="nvidia", cuda_available=True
        ),
        _preflight(),
        settings=replace(
            _settings(),
            llama_cpp_version=version,
            llama_cpp_binary_path=str(tmp_path / binary_override) if binary_override else None,
        ),
        flags=CapabilityFlags(supports_cuda_llm=True),
        entry=entry,
    )

    assert resolution.serve_profile_id == "windows_amd64_gpu_nvidia_cuda"
    assert resolution.degraded_reason is None
    assert resolution.installed_runtime is installed
    assert resolution.binary_path == (command if installed else bundled)
    assert resolution.launch["ctx_size"] == (32768 if installed else 8192)
    assert reason in resolution.selected_reason


@pytest.mark.parametrize(
    ("platform", "relative_path", "latest", "pinned"),
    [
        (
            "win32",
            "Microsoft/WindowsApps/llama.exe",
            "irm https://llama.app/install.ps1 | iex",
            "$env:LLAMA_VERSION='b9999'; irm https://llama.app/install.ps1 | iex",
        ),
        (
            "linux",
            ".local/bin/llama",
            "curl -fsSL https://llama.app/install.sh | sh",
            "curl -fsSL https://llama.app/install.sh | LLAMA_VERSION=b9999 sh",
        ),
    ],
)
def test_installed_llama_is_found_where_the_host_installer_puts_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    relative_path: str,
    latest: str,
    pinned: str,
) -> None:
    monkeypatch.setattr(llama_runtime, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(llama_runtime.shutil, "which", lambda _name: None)
    monkeypatch.setattr(llama_runtime.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    with pytest.raises(llama_runtime.LlamaRuntimeError) as missing:
        llama_runtime.require_installed_llama(version="b9999")
    command = tmp_path / relative_path
    command.parent.mkdir(parents=True)
    command.write_bytes(b"exe")
    command.chmod(0o755)

    assert str(missing.value) == f"llama.cpp is not installed; run: {pinned}"
    assert llama_runtime.install_command() == latest
    assert llama_runtime.find_installed_llama() == command


@pytest.mark.parametrize(
    ("library", "npu_vendor", "binary_override", "unavailable", "stored", "profile_id", "reason"),
    [
        ("ggml-hexagon.dll", "qualcomm", None, None, True, "windows_arm64_npu_qualcomm_base", "installed GenieX v0.13.0"),
        ("ggml-hexagon.dll", "qualcomm", None, None, False, "windows_arm64_cpu", "does not have org/m-GGUF:Q4_K_M; run"),
        (None, "qualcomm", None, None, True, "windows_arm64_cpu", "GenieX is not installed; get it from https://"),
        ("ggml-cpu.dll", "qualcomm", None, None, True, "windows_arm64_cpu", "has no npu backend"),
        ("ggml-hexagon.dll", "qualcomm", None, "start failed", True, "windows_arm64_cpu", "bundled runtime: start failed"),
        ("ggml-hexagon.dll", "qualcomm", "bin/arm64-cpu/llama-server.exe", None, True, "windows_arm64_cpu", "CPU serve"),
        ("ggml-hexagon.dll", None, None, None, True, "windows_arm64_cpu", "CPU serve"),
    ],
)
def test_geniex_serves_the_npu_profile_only_when_it_can_and_otherwise_says_why(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    library: str | None,
    npu_vendor: str | None,
    binary_override: str | None,
    unavailable: str | None,
    stored: bool,
    profile_id: str,
    reason: str,
) -> None:
    entry = _entry(tmp_path)
    entry.config["quantization"] = "q4_k_m"
    entry.config["source"] = {"type": "huggingface", "repo_id": "org/m-GGUF", "file": "m-Q4_K_M.gguf"}
    model = entry.local_path
    if stored:
        # The only copy, so the bundled runtime has to read it from the GenieX store.
        model = tmp_path / "store" / "models" / "org" / "m-GGUF" / "m-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"gguf")
    (model.parent / "geniex.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GENIEX_DATADIR", str(tmp_path / "store"))
    profiles = entry.config["serve_profiles"]["hardware_profiles"]
    profiles["windows_arm64_npu_qualcomm_base"]["installed_runtime"] = {
        "command": "geniex",
        "launch": {"device": "npu", "ctx_size": 8192},
    }
    bundled = tmp_path / "bin" / "arm64-cpu" / "llama-server.exe"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"exe")
    command = tmp_path / "GenieX CLI" / "geniex.exe"
    if library is not None:
        (command.parent / "llama_cpp").mkdir(parents=True)
        (command.parent / "llama_cpp" / library).write_bytes(b"dll")
        command.write_bytes(b"exe")
    monkeypatch.setattr(llama_runtime.shutil, "which", lambda _name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(llama_runtime, "_run", lambda *_args: "\x1b[32mGenieX CLI Version:     v0.13.0")

    resolution = resolve_llm_serve_profile(
        "research",
        HardwareProfile(os_name="windows", arch="arm64", npu_available=bool(npu_vendor), npu_vendor=npu_vendor),
        _preflight(),
        settings=replace(
            _settings(),
            llama_cpp_binary_path=str(tmp_path / binary_override) if binary_override else None,
        ),
        entry=entry,
        installed_unavailable=unavailable,
    )

    selected = resolution.serve_profile_id == "windows_arm64_npu_qualcomm_base"
    assert resolution.serve_profile_id == profile_id
    assert resolution.degraded_reason is None
    assert resolution.installed_runtime is selected
    assert resolution.local_model_path == model
    assert resolution.installed_model == ("org/m-GGUF:Q4_K_M" if selected else None)
    assert resolution.binary_path == (command if selected else bundled)
    assert (resolution.launch == {"device": "npu", "ctx_size": 8192}) is selected
    assert reason in resolution.selected_reason

    if resolution.binary_path == bundled and npu_vendor and binary_override is None:
        adreno = tmp_path / "bin" / "arm64-adreno-opencl" / "llama-server.exe"
        adreno.parent.mkdir(parents=True)
        adreno.write_bytes(b"exe")
        fallback = resolve_llm_serve_profile(
            "research",
            HardwareProfile(
                os_name="windows", arch="arm64", npu_available=True, npu_vendor="qualcomm",
                gpu_available=True, gpu_vendor="qualcomm",
            ),
            _preflight(["opencl:adreno"]),
            settings=_settings(),
            entry=entry,
            installed_unavailable=unavailable,
        )
        assert fallback.binary_path == adreno
        assert reason in fallback.selected_reason
