from __future__ import annotations

from dataclasses import replace

import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware.llama_runtime import LlamaRuntimeError
from scripts import provision


@pytest.fixture(autouse=True)
def _llm_server_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provision, "load_settings", lambda: Settings(use_local_model=True))
    monkeypatch.setattr(provision, "_installed_llm_server", lambda *_args: "present")
    monkeypatch.setattr(
        provision, "_run_server_install", lambda *_args: pytest.fail("a present server must not be installed")
    )


def _profile(arch: str) -> HardwareProfile:
    return HardwareProfile(arch=arch)


def _arm64_qnn_profile() -> HardwareProfile:
    return HardwareProfile(arch="arm64", npu_available=True, npu_vendor="qualcomm")


def _linux_cuda_profile() -> HardwareProfile:
    return HardwareProfile(
        os_name="linux",
        arch="amd64",
        gpu_available=True,
        gpu_vendor="nvidia",
        cuda_available=True,
    )


def _windows_cuda_profile() -> HardwareProfile:
    return HardwareProfile(
        os_name="windows",
        arch="amd64",
        gpu_available=True,
        gpu_vendor="nvidia",
        cuda_available=True,
    )


def _report_for(profile: HardwareProfile):
    return type("R", (), {"profile": profile, "flags": None})()


def test_dry_run_prints_plan_and_does_not_install(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(
        provision,
        "_run_pip_install",
        lambda command: (_ for _ in ()).throw(AssertionError("install called")),
    )

    exit_code = provision.main(["dry-run"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "pip install -e" in output
    assert "hw-x64-base" in output


def test_linux_cuda_dry_run_keeps_cpu_ort_voice_extra(monkeypatch, capsys) -> None:
    profile = _linux_cuda_profile()
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(profile))

    exit_code = provision.main(["dry-run"])
    output = capsys.readouterr().out
    names = {
        provision._normalize_requirement_name(requirement)
        for requirement in provision._selected_requirement_specs(profile)
    }

    assert exit_code == 0
    assert "hw-x64-ort-cpu" in output
    assert "hw-gpu-nvidia-cuda" in output
    assert "onnxruntime" in names
    assert "onnxruntime_gpu" not in names


def test_explain_prints_reasons_for_each_extra(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("arm64")))

    exit_code = provision.main(["explain"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "hw-arm64-base" in output
    assert "arch=arm64" in output


def test_install_composes_correct_pip_command_from_resolver(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(provision, "_run_pip_install", lambda command: 0)

    exit_code = provision.main(["install", "--dry-run"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert provision._build_pip_install_command(["hw-cpu-base", "hw-x64-base", "hw-x64-ort-cpu", "dev"]) == [
        provision.sys.executable,
        "-m",
        "pip",
        "install",
        "-e",
        ".[hw-cpu-base,hw-x64-base,hw-x64-ort-cpu,dev]",
    ]
    assert "pip install -e" in output


def test_arm64_qnn_install_uses_only_editable_install(monkeypatch) -> None:
    commands: list[list[str]] = []
    profile = _arm64_qnn_profile()

    monkeypatch.setattr(provision, "_run_pip_install", lambda command: commands.append(command) or 0)  # type: ignore[func-returns-value]

    exit_code = provision._run_install(
        profile,
        ["hw-cpu-base", "hw-arm64-base", "hw-npu-qualcomm-qnn", "dev"],
    )

    assert exit_code == 0
    assert commands == [
        provision._build_pip_install_command(
            ["hw-cpu-base", "hw-arm64-base", "hw-npu-qualcomm-qnn", "dev"]
        )
    ]


def test_lock_emits_requirements_txt_with_generated_marker_comment(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    target = tmp_path / "requirements.txt"
    monkeypatch.setattr(provision, "REQUIREMENTS_PATH", target)
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(provision, "_read_base_requirements", lambda: ["fastapi>=0.110"])

    for dry_run in (["lock", "--dry-run"], ["--dry-run", "lock"]):
        assert provision.main(dry_run) == 0
        assert not target.exists()

    exit_code = provision.main(["lock"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert target.exists()
    assert target.read_text(encoding="utf-8").startswith("# Generated by scripts/provision.py lock")
    assert "fastapi>=0.110" in target.read_text(encoding="utf-8")
    assert "wrote" in output


def test_base_requirements_keep_sounddevice_without_soundfile() -> None:
    base_requirements = provision._read_base_requirements()
    requirement_names = {provision._normalize_requirement_name(req) for req in base_requirements}

    assert "sounddevice" in requirement_names
    assert "soundfile" not in requirement_names


def test_openwakeword_requirement_applies_to_linux_x64_and_windows_hosts() -> None:
    requirement = "openwakeword==0.6.0; sys_platform=='win32' or sys_platform=='linux'"

    assert provision._requirement_applies_to_profile(
        requirement,
        HardwareProfile(os_name="windows", arch="amd64"),
    )
    assert provision._requirement_applies_to_profile(
        requirement,
        HardwareProfile(os_name="windows", arch="arm64"),
    )
    assert provision._requirement_applies_to_profile(
        requirement,
        HardwareProfile(os_name="linux", arch="amd64"),
    )
    assert not provision._requirement_applies_to_profile(
        requirement,
        HardwareProfile(os_name="darwin", arch="amd64"),
    )


def test_linux_install_uses_no_deps_only_for_openwakeword(monkeypatch) -> None:
    commands: list[list[str]] = []
    profile = HardwareProfile(os_name="linux", arch="amd64")
    extras = ["hw-cpu-base", "hw-x64-base", "hw-x64-ort-cpu", "dev"]
    requirements = [
        "fastapi>=0.110",
        "onnxruntime>=1.17; platform_machine=='AMD64' or platform_machine=='x86_64'",
        "openwakeword==0.6.0; sys_platform=='win32' or sys_platform=='linux'",
    ]
    monkeypatch.setattr(provision, "_selected_requirement_specs", lambda *args: requirements)
    monkeypatch.setattr(provision, "_run_pip_install", lambda command: commands.append(command) or 0)  # type: ignore[func-returns-value]

    exit_code = provision._run_install(profile, extras)

    assert exit_code == 0
    assert commands == [
        [provision.sys.executable, "-m", "pip", "uninstall", "-y", "openwakeword"],
        [*provision._build_pip_install_command(extras), "--no-deps"],
        [provision.sys.executable, "-m", "pip", "install", *requirements[:-1]],
        [provision.sys.executable, "-m", "pip", "install", "--no-deps", "openwakeword==0.6.0"],
    ]


def test_linux_cuda_install_does_not_swap_cpu_ort_for_gpu_ort(monkeypatch) -> None:
    commands: list[list[str]] = []
    profile = _linux_cuda_profile()
    extras = ["hw-cpu-base", "hw-x64-base", "hw-x64-ort-cpu", "hw-gpu-nvidia-cuda", "dev"]
    monkeypatch.setattr(provision, "_run_pip_install", lambda command: commands.append(command) or 0)  # type: ignore[func-returns-value]

    exit_code = provision._run_install(profile, extras)

    assert exit_code == 0
    assert commands[0] == [provision.sys.executable, "-m", "pip", "uninstall", "-y", "openwakeword"]
    assert [provision.sys.executable, "-m", "pip", "uninstall", "-y", "onnxruntime"] not in commands
    assert not any("--force-reinstall" in command for command in commands)


def test_linux_arm64_resolves_openwakeword_without_x64_requirements() -> None:
    requirements = provision._selected_requirement_specs(
        HardwareProfile(os_name="linux", arch="arm64")
    )
    names = {provision._normalize_requirement_name(requirement) for requirement in requirements}

    assert {
        "onnxruntime",
        "onnx_asr",
        "kokoro_onnx",
        "openwakeword",
        "tqdm",
        "scipy",
        "scikit_learn",
        "requests",
    } <= names
    assert "onnxruntime_gpu" not in names
    assert "tflite_runtime" not in names


def test_linux_cuda_selected_requirements_keep_cpu_ort_and_openwakeword_without_gpu_ort() -> None:
    requirements = provision._selected_requirement_specs(_linux_cuda_profile())
    names = {provision._normalize_requirement_name(requirement) for requirement in requirements}

    assert "onnxruntime" in names
    assert "kokoro_onnx" in names
    assert "onnxruntime_gpu" not in names
    assert "openwakeword" in names
    assert "tflite_runtime" not in names


def test_windows_cuda_selected_requirements_keep_gpu_ort() -> None:
    requirements = provision._selected_requirement_specs(_windows_cuda_profile())
    names = {provision._normalize_requirement_name(requirement) for requirement in requirements}

    assert "onnxruntime_gpu" in names
    assert "onnxruntime" not in names
    assert "openwakeword" in names


def test_windows_openwakeword_resolution_keeps_the_editable_install_path() -> None:
    for arch, extra in (("amd64", "hw-x64-base"), ("arm64", "hw-arm64-base")):
        profile = HardwareProfile(os_name="windows", arch=arch)
        requirements = provision._selected_requirement_specs(profile)
        names = {provision._normalize_requirement_name(requirement) for requirement in requirements}

        assert "openwakeword" in names
        assert {"scipy", "scikit_learn", "tflite_runtime"} & names == set()
        assert provision._install_commands(profile, ["hw-cpu-base", extra, "dev"]) == [
            provision._build_pip_install_command(["hw-cpu-base", extra, "dev"])
        ]


def test_verify_reports_drift_when_installed_set_differs(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(provision, "_installed_distribution_versions", lambda: {"fastapi": "1.0", "uvicorn": "1.0"})
    monkeypatch.setattr(provision, "_run_pip_check", lambda: (0, "No broken requirements found."))

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "missing" in output


def test_verify_reports_version_drift_for_exact_pins(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(
        provision,
        "_expected_distribution_names",
        lambda profile: {"example_exact"},
    )
    monkeypatch.setattr(
        provision,
        "_expected_exact_distribution_versions",
        lambda profile: {
            "example_exact": "1.0.0",
        },
    )
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {"example_exact": "2.0.0"},
    )
    monkeypatch.setattr(provision, "_run_pip_check", lambda: (0, "No broken requirements found."))

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "version_mismatches" in output
    assert "example_exact" in output


def test_verify_reports_pip_check_failure(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("amd64")))
    monkeypatch.setattr(provision, "_expected_distribution_names", lambda profile: set())
    monkeypatch.setattr(provision, "_expected_exact_distribution_versions", lambda profile: {})
    monkeypatch.setattr(provision, "_installed_distribution_versions", lambda: {})
    monkeypatch.setattr(
        provision,
        "_run_pip_check",
        lambda: (1, "kokoro-onnx 0.5.0 requires onnxruntime, which is not installed."),
    )

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "pip_check=FAIL" in output
    assert "kokoro-onnx" in output


def test_verify_waives_only_linux_openwakeword_unused_tflite_metadata(monkeypatch, capsys) -> None:
    profile = _linux_cuda_profile()
    expected_names = provision._expected_distribution_names(profile)
    expected_versions = provision._expected_exact_distribution_versions(profile)

    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(profile))
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {name: expected_versions.get(name, "1.0.0") for name in expected_names},
    )
    monkeypatch.setattr(
        provision,
        "_package_importable",
        lambda name: name in {"openwakeword", "onnxruntime"},
    )
    monkeypatch.setattr(
        provision,
        "_run_pip_check",
        lambda: (1, "openwakeword 0.6.0 requires tflite-runtime, which is not installed."),
    )

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "pip_check=PASS" in output
    assert "pip_check_waived" in output


def test_verify_does_not_waive_openwakeword_missing_onnxruntime(monkeypatch, capsys) -> None:
    profile = _linux_cuda_profile()

    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(profile))
    monkeypatch.setattr(
        provision,
        "_expected_distribution_names",
        lambda selected_profile: {"openwakeword", "onnxruntime"},
    )
    monkeypatch.setattr(provision, "_expected_exact_distribution_versions", lambda selected_profile: {})
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {"openwakeword": "0.6.0", "onnxruntime": "1.28.0"},
    )
    monkeypatch.setattr(provision, "_package_importable", lambda name: True)
    monkeypatch.setattr(
        provision,
        "_run_pip_check",
        lambda: (1, "openwakeword 0.6.0 requires onnxruntime, which is not installed."),
    )

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "pip_check=FAIL" in output


def test_verify_accepts_linux_cuda_selected_dependency_set(monkeypatch, capsys) -> None:
    profile = _linux_cuda_profile()
    expected_names = provision._expected_distribution_names(profile)
    expected_versions = provision._expected_exact_distribution_versions(profile)

    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(profile))
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {name: expected_versions.get(name, "1.0.0") for name in expected_names},
    )
    monkeypatch.setattr(provision, "_run_pip_check", lambda: (0, "No broken requirements found."))

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "onnxruntime" in output
    assert "onnxruntime_gpu" not in output
    assert "openwakeword" in output
    assert "missing" not in output


def test_verify_accepts_paired_onnxruntime_with_arm64_qnn(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_arm64_qnn_profile()))
    monkeypatch.setattr(
        provision,
        "_expected_distribution_names",
        lambda profile: {"onnxruntime", "onnxruntime_qnn"},
    )
    monkeypatch.setattr(
        provision,
        "_expected_exact_distribution_versions",
        lambda profile: {},
    )
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {"onnxruntime": "1.24.4", "onnxruntime_qnn": "2.3.0"},
    )
    monkeypatch.setattr(provision, "_run_pip_check", lambda: (0, "No broken requirements found."))

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "conflicts" not in output
    assert "present=['onnxruntime', 'onnxruntime_qnn']" in output


def test_verify_normalizes_hyphen_underscore_and_dot_names(monkeypatch, capsys) -> None:
    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(_profile("arm64")))
    monkeypatch.setattr(
        provision,
        "_expected_distribution_names",
        lambda profile: {"pytest_cov", "huggingface_hub", "python_dotenv"},
    )
    monkeypatch.setattr(
        provision,
        "_installed_distribution_versions",
        lambda: {"pytest_cov": "1.0", "huggingface_hub": "1.0", "python_dotenv": "1.0"},
    )
    monkeypatch.setattr(provision, "_run_pip_check", lambda: (0, "No broken requirements found."))

    exit_code = provision.main(["verify"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "missing" not in output


@pytest.mark.parametrize(
    ("profile", "installable", "exit_code", "installs"),
    [
        (_windows_cuda_profile(), {"llama"}, 0, [("powershell", False)]),
        (_linux_cuda_profile(), {"llama"}, 0, [("sh", False)]),
        (HardwareProfile(os_name="linux", arch="arm64"), {"llama"}, 0, [("sh", True)]),
        (HardwareProfile(os_name="windows", arch="amd64", gpu_vendor="amd", gpu_available=True), {"llama"}, 0, [("powershell", True)]),
        (replace(_arm64_qnn_profile(), os_name="windows"), {"geniex", "llama"}, 0, [("winget", None)]),
        (replace(_arm64_qnn_profile(), os_name="windows"), {"llama"}, 0, [("winget", None), ("powershell", True)]),
        (HardwareProfile(os_name="windows", arch="amd64"), set(), 1, [("powershell", True)]),
    ],
)
def test_install_adds_the_hosts_missing_llm_server(
    monkeypatch, profile: HardwareProfile, installable: set[str], exit_code: int, installs: list[tuple[str, bool | None]]
) -> None:
    """The second value of each install says whether the llama.app installer is kept off CUDA."""
    present: set[str] = set()
    calls: list[tuple[str, bool | None]] = []

    def installed(_profile, command):
        if command not in present:
            raise LlamaRuntimeError(f"{command} is not installed")
        return command

    def install(argv, environment):
        command = "geniex" if argv[0] == "winget" else "llama"
        calls.append((argv[0], environment.get("SKIP_CUDA") == "1" if command == "llama" else None))
        present.update({command} & installable)
        return 0

    monkeypatch.setattr(provision, "_load_profiler", lambda: lambda: _report_for(profile))
    monkeypatch.setattr(provision, "_run_pip_install", lambda _command: 0)
    monkeypatch.setattr(provision, "_installed_llm_server", installed)
    monkeypatch.setattr(provision, "_run_server_install", install)

    for dry_run in (["install", "--dry-run"], ["--dry-run", "install"]):
        assert provision.main(dry_run) == 0
        assert calls == []
    assert provision.main(["install"]) == exit_code
    assert calls == installs
