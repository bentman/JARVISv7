from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services import geniex_server, local_llm_sidecar
from backend.app.services.local_llm_sidecar import (
    LocalLLMSidecarService,
    build_llama_server_command,
)

_ENDPOINT_LISTENER_AVAILABLE = local_llm_sidecar._endpoint_listener_available


class _FakeProcess:
    def __init__(self, pid: int = 1234) -> None:
        self.pid = pid
        self.terminated = False
        self.killed = False
        self.wait_calls = 0

    def poll(self) -> int | None:
        return 0 if self.terminated or self.killed else None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        return 0

    def kill(self) -> None:
        self.killed = True


class _SlowStopProcess(_FakeProcess):
    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if self.terminated and not self.killed:
            raise subprocess.TimeoutExpired(cmd="llama-server", timeout=timeout)  # type: ignore[arg-type]
        return 0


def _write_file(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


_REAL_REAP_FOR_BINARY = local_llm_sidecar._reap_processes_for_binary


@pytest.fixture(autouse=True)
def _default_unhealthy_endpoint_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._endpoint_listener_available",
        lambda base_url: True,
    )
    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (False, f"endpoint unavailable:{base_url}"),
    )
    monkeypatch.setattr(local_llm_sidecar, "_reap_processes_for_binary", lambda *args, **kwargs: None)
    monkeypatch.setattr(local_llm_sidecar, "_reap_processes_on_port", lambda *args: None)


def _resolution(
    tmp_path: Path,
    *,
    profile_id: str = "windows_amd64_cpu",
    accelerator: str = "cpu",
    base_url: str = "http://127.0.0.1:8080",
    binary_exists: bool = True,
    model_exists: bool = True,
    launch: dict[str, object] | None = None,
) -> LLMServeProfileResolution:
    binary_path = tmp_path / "bin" / profile_id / "llama-server.exe"
    model_path = tmp_path / "models" / "assistant-small-q4" / "model.gguf"
    if binary_exists:
        _write_file(binary_path, b"exe")
    if model_exists:
        _write_file(model_path, b"gguf")
    return LLMServeProfileResolution(
        model_id="assistant-small-q4",
        route="voice_chat",
        serve_profile_id=profile_id,
        local_model_path=model_path,
        binary_path=binary_path,
        base_url=base_url,
        accelerator=accelerator,
        launch=launch
        if launch is not None
        else {
            "ctx_size": 4096,
            "threads": 6,
            "threads_batch": 12,
            "batch_size": 512,
            "ubatch_size": 128,
            "gpu_layers": 0,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "parallel": 1,
            "cont_batching": True,
            "warmup": True,
        },
        generation_defaults={"temperature": 0.4},
        selected_reason=f"selected current-host CPU serve profile {profile_id}",
    )


def test_builds_windows_amd64_cpu_argv_without_launching(tmp_path: Path) -> None:
    resolution = _resolution(tmp_path)

    command = build_llama_server_command(resolution)

    assert command.ready is True
    assert command.degraded_reasons == []
    assert command.warnings == []
    assert command.argv == [
        str(resolution.binary_path),
        "--model",
        str(resolution.local_model_path),
        "--host",
        "127.0.0.1",
        "--port",
        "8080",
        "--ctx-size",
        "4096",
        "--threads",
        "6",
        "--threads-batch",
        "12",
        "--batch-size",
        "512",
        "--ubatch-size",
        "128",
        "--gpu-layers",
        "0",
        "--cache-type-k",
        "q8_0",
        "--cache-type-v",
        "q8_0",
        "--warmup",
        "--cache-ram",
        "0",
        "--parallel",
        "1",
        "--no-cont-batching",
    ]


def test_builds_windows_arm64_cpu_argv(tmp_path: Path) -> None:
    resolution = _resolution(
        tmp_path,
        profile_id="windows_arm64_cpu",
        launch={
            "ctx_size": 4096,
            "gpu_layers": 0,
            "cache_ram_mb": 4096,
            "parallel": 1,
            "cont_batching": True,
            "warmup": True,
        },
    )

    command = build_llama_server_command(resolution)

    assert command.ready is True
    assert command.argv[:7] == [
        str(resolution.binary_path),
        "--model",
        str(resolution.local_model_path),
        "--host",
        "127.0.0.1",
        "--port",
        "8080",
    ]
    assert "--cache-ram" in command.argv
    assert command.argv[command.argv.index("--cache-ram") + 1] == "0"
    assert "--no-cont-batching" in command.argv
    assert "--cont-batching" not in command.argv


def test_builds_amd64_cuda_argv_when_files_exist(tmp_path: Path) -> None:
    resolution = _resolution(
        tmp_path,
        profile_id="windows_amd64_cuda",
        accelerator="gpu.cuda",
        launch={
            "ctx_size": 8192,
            "gpu_layers": "all",
            "split_mode": "layer",
            "main_gpu": 0,
            "flash_attn": "on",
            "batch_size": 2048,
            "ubatch_size": 512,
            "cache_type_k": "f16",
            "cache_type_v": "f16",
            "cache_ram_mb": 8192,
        },
    )

    command = build_llama_server_command(resolution)

    assert command.ready is True
    assert command.argv[command.argv.index("--ctx-size") + 1] == "8192"
    assert "--gpu-layers" in command.argv
    assert command.argv[command.argv.index("--gpu-layers") + 1] == "all"
    assert "--split-mode" in command.argv
    assert "--main-gpu" in command.argv
    assert "--flash-attn" in command.argv
    assert command.argv[command.argv.index("--flash-attn") + 1] == "on"
    assert command.argv[command.argv.index("--batch-size") + 1] == "2048"
    assert command.argv[command.argv.index("--ubatch-size") + 1] == "512"
    assert command.argv[command.argv.index("--cache-ram") + 1] == "0"
    assert command.argv[command.argv.index("--parallel") + 1] == "1"
    assert "--no-cont-batching" in command.argv


def test_builds_arm64_adreno_opencl_argv_without_hardcoded_device(tmp_path: Path) -> None:
    resolution = _resolution(
        tmp_path,
        profile_id="windows_arm64_gpu_qualcomm_adreno_opencl",
        accelerator="gpu.opencl.adreno",
        launch={
            "ctx_size": 4096,
            "batch_size": 128,
            "ubatch_size": 32,
            "gpu_layers": "all",
            "flash_attn": "off",
            "cache_ram_mb": 4096,
            "parallel": 1,
            "cont_batching": True,
            "warmup": True,
        },
    )

    command = build_llama_server_command(resolution)

    assert command.ready is True
    assert "--gpu-layers" in command.argv
    assert command.argv[command.argv.index("--gpu-layers") + 1] == "all"
    assert command.argv[command.argv.index("--batch-size") + 1] == "128"
    assert command.argv[command.argv.index("--ubatch-size") + 1] == "32"
    assert command.argv[command.argv.index("--flash-attn") + 1] == "off"
    assert "--device" not in command.argv
    assert command.argv[command.argv.index("--cache-ram") + 1] == "0"
    assert command.argv[command.argv.index("--parallel") + 1] == "1"
    assert "--no-cont-batching" in command.argv


def test_managed_launch_isolation_overrides_profile_cache_and_slot_reuse(tmp_path: Path) -> None:
    resolution = _resolution(
        tmp_path,
        launch={
            "ctx_size": 4096,
            "cache_ram_mb": 4096,
            "parallel": 4,
            "cont_batching": True,
        },
    )

    command = build_llama_server_command(resolution)

    assert command.ready is True
    assert command.warnings == []
    assert command.argv.count("--cache-ram") == 1
    assert command.argv[command.argv.index("--cache-ram") + 1] == "0"
    assert command.argv.count("--parallel") == 1
    assert command.argv[command.argv.index("--parallel") + 1] == "1"
    assert "--no-cont-batching" in command.argv
    assert "--cont-batching" not in command.argv


def test_arm64_qnn_missing_binary_closes_as_degraded(tmp_path: Path) -> None:
    command = build_llama_server_command(
        _resolution(
            tmp_path,
            profile_id="windows_arm64_qnn",
            accelerator="npu.qnn",
            binary_exists=False,
            launch={
                "ctx_size": 4096,
                "device": "qnn",
                "cache_ram_mb": 4096,
            },
        )
    )

    assert command.ready is False
    assert command.argv == []
    assert command.degraded_reasons == ["Degraded-no-sidecar-binary"]


def test_missing_model_path_closes_as_degraded(tmp_path: Path) -> None:
    command = build_llama_server_command(_resolution(tmp_path, model_exists=False))

    assert command.ready is False
    assert command.argv == []
    assert command.degraded_reasons == ["Degraded-no-local-model-artifact"]


def test_missing_binary_and_model_paths_close_as_degraded(tmp_path: Path) -> None:
    command = build_llama_server_command(
        _resolution(tmp_path, binary_exists=False, model_exists=False)
    )

    assert command.ready is False
    assert command.argv == []
    assert command.degraded_reasons == [
        "Degraded-no-sidecar-binary",
        "Degraded-no-local-model-artifact",
    ]


def test_unsupported_launch_keys_are_reported_without_silent_noop(tmp_path: Path) -> None:
    command = build_llama_server_command(
        _resolution(
            tmp_path,
            launch={
                "ctx_size": 4096,
                "unsupported_future_flag": "value",
                "threads": ["bad"],
            },
        )
    )

    assert command.ready is True
    assert command.warnings == [
        "unsupported launch key: unsupported_future_flag",
        "unsupported launch value: threads=['bad']",
    ]
    assert "--ctx-size" in command.argv
    assert "--threads" not in command.argv


def test_invalid_base_url_fails_before_command_is_returned(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"invalid llama\.cpp base URL"):
        build_llama_server_command(_resolution(tmp_path, base_url="not-a-url"))


def test_lifecycle_start_uses_mocked_process_creation_and_records_status(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    process = _FakeProcess(pid=2468)
    service = LocalLLMSidecarService(process_factory=lambda argv: calls.append(argv) or process)  # type: ignore[func-returns-value]
    resolution = _resolution(tmp_path)

    status = service.start(resolution)

    assert status.state == "running"
    assert status.running is True
    assert status.pid == 2468
    assert status.model_id == "assistant-small-q4"
    assert status.serve_profile_id == "windows_amd64_cpu"
    assert status.last_command == calls[0]
    assert calls[0][0] == str(resolution.binary_path)


def test_default_process_factory_uses_binary_parent_as_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}
    binary_path = _write_file(tmp_path / "runtime" / "llama-server.exe")

    class DummyProcess:
        pid = 123

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_popen(argv: list[str], *, cwd: Path | None = None) -> DummyProcess:
        captured["argv"] = argv
        captured["cwd"] = cwd
        return DummyProcess()

    monkeypatch.setattr(local_llm_sidecar.subprocess, "Popen", fake_popen)

    process = local_llm_sidecar._default_process_factory([str(binary_path), "--help"])

    assert process.pid == 123
    assert captured["argv"] == [str(binary_path), "--help"]
    assert captured["cwd"] == binary_path.parent


def test_lifecycle_start_is_idempotent_for_same_running_profile(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(pid=1111)  # type: ignore[func-returns-value]
    )
    resolution = _resolution(tmp_path)

    first = service.start(resolution)
    second = service.start(resolution)

    assert first.state == "running"
    assert second.state == "running"
    assert second.pid == 1111
    assert len(calls) == 1


def test_lifecycle_stop_is_idempotent(tmp_path: Path) -> None:
    process = _FakeProcess()
    binary_reaped: list[Path] = []
    port_reaped: list[tuple[int, str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: process,
        process_reaper=lambda path, timeout: binary_reaped.append(path),
        port_reaper=lambda port, name, timeout: port_reaped.append((port, name)),
    )
    resolution = _resolution(tmp_path)
    service.start(resolution)
    binary_reaped.clear()
    port_reaped.clear()

    stopped = service.stop()
    stopped_again = service.stop()

    assert process.terminated is True
    assert process.wait_calls == 1
    assert binary_reaped == [resolution.binary_path]
    assert port_reaped == [(8080, "llama-server.exe")]
    assert stopped.state == "stopped"
    assert stopped.running is False
    assert stopped_again.state == "stopped"
    assert stopped_again.running is False


def test_lifecycle_stop_reaps_selected_binary_process(tmp_path: Path) -> None:
    process = _FakeProcess()
    reaped: list[tuple[Path, float]] = []
    port_reaped: list[tuple[int, str, float]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: process,
        process_reaper=lambda path, timeout: reaped.append((path, timeout)),
        port_reaper=lambda port, name, timeout: port_reaped.append((port, name, timeout)),
        stop_timeout_seconds=3.0,
    )
    resolution = _resolution(tmp_path)
    service.start(resolution)
    port_reaped.clear()

    stopped = service.stop()

    assert process.terminated is True
    assert reaped == [(resolution.binary_path, 3.0)]
    assert port_reaped == [(8080, "llama-server.exe", 3.0)]
    assert stopped.state == "stopped"
    assert stopped.running is False


def test_lifecycle_stop_reaps_even_when_launcher_handle_exited(tmp_path: Path) -> None:
    process = _FakeProcess()
    reaped: list[Path] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: process,
        process_reaper=lambda path, timeout: reaped.append(path),
    )
    resolution = _resolution(tmp_path, profile_id="windows_arm64_cpu")
    service.start(resolution)
    process.terminated = True

    stopped = service.stop()

    assert process.wait_calls == 0
    assert reaped == [resolution.binary_path]
    assert stopped.state == "stopped"
    assert stopped.running is False


def test_lifecycle_stop_kills_process_when_terminate_times_out(tmp_path: Path) -> None:
    process = _SlowStopProcess()
    service = LocalLLMSidecarService(process_factory=lambda argv: process)
    service.start(_resolution(tmp_path))

    stopped = service.stop()

    assert process.terminated is True
    assert process.killed is True
    assert process.wait_calls == 2
    assert stopped.state == "stopped"
    assert stopped.running is False


def test_process_matching_rejects_same_name_at_different_concrete_path(tmp_path: Path) -> None:
    selected_binary = (tmp_path / "selected" / "llama-server.exe").resolve()
    other_binary = (tmp_path / "other" / "llama-server.exe").resolve()

    class HostProcess:
        def __init__(self) -> None:
            self.info = {
                "exe": str(other_binary),
                "cmdline": [str(other_binary), "--port", "8080"],
                "name": "llama-server.exe",
            }

    assert local_llm_sidecar._process_matches_binary(HostProcess(), selected_binary) is False  # type: ignore[arg-type]


def test_process_matching_accepts_exact_concrete_path(tmp_path: Path) -> None:
    selected_binary = (tmp_path / "selected" / "llama-server.exe").resolve()

    class HostProcess:
        def __init__(self) -> None:
            self.info = {
                "exe": str(selected_binary),
                "cmdline": [str(selected_binary), "--port", "8080"],
                "name": "llama-server.exe",
            }

    assert local_llm_sidecar._process_matches_binary(HostProcess(), selected_binary) is True  # type: ignore[arg-type]


def test_lifecycle_start_failure_reports_degraded_reason(tmp_path: Path) -> None:
    def fail_start(argv: list[str]) -> _FakeProcess:
        raise RuntimeError("spawn failed")

    service = LocalLLMSidecarService(process_factory=fail_start)

    status = service.start(_resolution(tmp_path))

    assert status.state == "degraded"
    assert status.running is False
    assert status.degraded_reason == "Degraded-sidecar-start-failed: spawn failed"
    assert status.last_error == "Degraded-sidecar-start-failed: spawn failed"


def test_lifecycle_start_with_missing_command_inputs_reports_degraded_without_spawn(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess()  # type: ignore[func-returns-value]
    )

    status = service.start(_resolution(tmp_path, binary_exists=False))

    assert status.state == "degraded"
    assert status.running is False
    assert status.degraded_reason == "Degraded-no-sidecar-binary"
    assert calls == []


def test_lifecycle_changed_profile_reports_restart_required(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(pid=3333)  # type: ignore[func-returns-value]
    )
    service.start(_resolution(tmp_path, profile_id="windows_amd64_cpu"))

    status = service.start(_resolution(tmp_path, profile_id="windows_arm64_cpu"))

    assert status.state == "restart-required"
    assert status.running is True
    assert status.restart_required is True
    assert status.degraded_reason == "restart-required"
    assert len(calls) == 1


def test_lifecycle_restart_replaces_running_process_deterministically(tmp_path: Path) -> None:
    processes = [_FakeProcess(pid=1001), _FakeProcess(pid=1002)]
    calls: list[list[str]] = []

    def factory(argv: list[str]) -> _FakeProcess:
        calls.append(argv)
        return processes[len(calls) - 1]

    service = LocalLLMSidecarService(process_factory=factory)
    service.start(_resolution(tmp_path, profile_id="windows_amd64_cpu"))

    status = service.restart(_resolution(tmp_path, profile_id="windows_arm64_cpu"))

    assert processes[0].terminated is True
    assert status.state == "running"
    assert status.pid == 1002
    assert status.serve_profile_id == "windows_arm64_cpu"
    assert len(calls) == 2


def test_lifecycle_status_delegates_health_probe_when_running(tmp_path: Path) -> None:
    service = LocalLLMSidecarService(
        process_factory=lambda argv: _FakeProcess(),
        health_probe=lambda base_url: (True, f"healthy:{base_url}"),
    )
    resolution = _resolution(tmp_path, base_url="http://127.0.0.1:18080")

    service.start(resolution)
    status = service.status()

    assert status.health_ready is True
    assert status.health_reason == "healthy:http://127.0.0.1:18080"


def test_startup_status_exposes_all_bounded_phase_durations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monotonic_values = iter((0.001, 0.003, 0.004, 0.009, 0.010, 0.012))
    monkeypatch.setattr(local_llm_sidecar.time, "monotonic", lambda: next(monotonic_values))
    monkeypatch.setattr(local_llm_sidecar, "_reap_processes_on_port", lambda *args: None)
    service = LocalLLMSidecarService(process_factory=lambda argv: _FakeProcess())

    status = service.start(_resolution(tmp_path))

    assert status.startup_phase_durations_ms == {
        "endpoint_adoption_probe": pytest.approx(2.0),
        "stale_port_cleanup": pytest.approx(5.0),
        "sidecar_process_launch": pytest.approx(2.0),
        "health_readiness": 0.0,
        "models_readiness": 0.0,
    }


def test_endpoint_adoption_skips_http_probe_when_no_listener_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    http_probes: list[tuple[str, str | None]] = []
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda base_url: False)
    monkeypatch.setattr(
        local_llm_sidecar,
        "_probe_endpoint_healthy",
        lambda base_url, target_model_id=None: http_probes.append((base_url, target_model_id)),
    )
    service = LocalLLMSidecarService(process_factory=lambda argv: _FakeProcess(pid=4321))

    status = service.start(_resolution(tmp_path))

    assert status.running is True
    assert status.pid == 4321
    assert http_probes == []


def test_endpoint_listener_check_uses_bounded_connect_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[tuple[tuple[str, int], float]] = []

    def refuse_connection(address: tuple[str, int], timeout: float):
        attempts.append((address, timeout))
        raise ConnectionRefusedError

    monkeypatch.setattr(local_llm_sidecar.socket, "create_connection", refuse_connection)

    assert _ENDPOINT_LISTENER_AVAILABLE("http://127.0.0.1:8080") is False
    assert attempts == [(('127.0.0.1', 8080), 0.1)]


def test_endpoint_adoption_does_not_spawn_when_endpoint_already_healthy(
    monkeypatch, tmp_path: Path
) -> None:
    """When endpoint is already healthy, start() adopts without spawning a process."""
    calls: list[list[str]] = []

    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
    )

    # Mock the endpoint probe to return healthy
    def fake_probe(base_url: str, target_model_id: str | None = None) -> tuple[bool, str]:
        return True, f"adopted existing endpoint at {base_url}"

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        fake_probe,
    )

    resolution = _resolution(tmp_path)
    status = service.start(resolution)

    # Should report running but no process spawned
    assert status.state == "running"
    assert status.running is True
    assert status.pid is None  # No managed process
    assert status.health_ready is True
    assert status.health_reason is not None
    assert "adopted existing endpoint" in status.health_reason
    assert len(calls) == 0  # No spawn occurred


def test_start_reaps_only_orphaned_servers_of_its_own_binary_before_adopting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resolution = _resolution(tmp_path)
    reaped: list[Path] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: _FakeProcess(),
        orphan_reaper=lambda path, timeout: reaped.append(path),
    )
    monkeypatch.setattr(
        local_llm_sidecar,
        "_probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (True, "external"),
    )
    service.start(resolution)
    assert reaped == [resolution.binary_path]

    class _Proc:
        def __init__(self, parent, binary):
            self._parent, self.info = parent, {"pid": id(self), "exe": str(binary)}
            self.terminated = False

        def parent(self):
            return self._parent

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.terminated = True

    orphan = _Proc(None, resolution.binary_path)
    owned = _Proc(object(), resolution.binary_path)
    foreign = _Proc(None, tmp_path / "other-server.exe")
    monkeypatch.setattr(local_llm_sidecar.psutil, "process_iter", lambda attrs: [orphan, owned, foreign])
    monkeypatch.setattr(local_llm_sidecar.psutil, "wait_procs", lambda procs, timeout: ([], []))
    monkeypatch.setattr(local_llm_sidecar, "_reap_processes_for_binary", _REAL_REAP_FOR_BINARY)
    local_llm_sidecar._reap_orphaned_processes_for_binary(resolution.binary_path, 1.0)
    assert (orphan.terminated, owned.terminated, foreign.terminated) == (True, False, False)


def test_endpoint_adoption_status_remains_running_while_endpoint_is_healthy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []
    health_checks: list[str] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
        health_probe=lambda base_url: health_checks.append(base_url) or (True, f"healthy:{base_url}"),  # type: ignore[func-returns-value]
    )

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (True, f"adopted existing endpoint at {base_url}"),
    )
    resolution = _resolution(tmp_path, base_url="http://127.0.0.1:18080")

    started = service.start(resolution)
    status = service.status()

    assert started.running is True
    assert started.pid is None
    assert status.state == "running"
    assert status.running is True
    assert status.pid is None
    assert status.health_ready is True
    assert status.health_reason == "healthy:http://127.0.0.1:18080"
    assert health_checks == ["http://127.0.0.1:18080"]
    assert calls == []


def test_endpoint_adoption_status_reports_stopped_when_endpoint_becomes_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service = LocalLLMSidecarService(
        process_factory=lambda argv: _FakeProcess(),
        health_probe=lambda base_url: (False, f"unhealthy:{base_url}"),
    )

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (True, f"adopted existing endpoint at {base_url}"),
    )
    resolution = _resolution(tmp_path, base_url="http://127.0.0.1:18080")

    started = service.start(resolution)
    status = service.status()

    assert started.running is True
    assert status.state == "stopped"
    assert status.running is False
    assert status.health_ready is False
    assert status.health_reason == "unhealthy:http://127.0.0.1:18080"


def test_endpoint_adoption_stop_clears_adoption_without_reaping_external_processes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    spawned: list[list[str]] = []
    reaped: list[Path] = []
    port_reaped: list[tuple[int, str, float]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: spawned.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
        health_probe=lambda base_url: (True, f"healthy:{base_url}"),
        process_reaper=lambda path, timeout: reaped.append(path),
    )

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (True, f"adopted existing endpoint at {base_url}"),
    )
    monkeypatch.setattr(
        local_llm_sidecar,
        "_reap_processes_on_port",
        lambda port, binary_name, timeout: port_reaped.append((port, binary_name, timeout)),
    )
    resolution = _resolution(tmp_path)

    started = service.start(resolution)
    stopped = service.stop()
    after_stop = service.status()

    assert started.running is True
    assert started.pid is None
    assert stopped.state == "stopped"
    assert stopped.running is False
    assert after_stop.state == "stopped"
    assert after_stop.running is False
    assert spawned == []
    assert reaped == []
    assert port_reaped == []


def test_endpoint_adoption_restart_attempts_transition_without_reaping_external_process(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    probe_results = iter(
        (
            (True, "adopted external endpoint"),
            (False, "requested target is not served"),
        )
    )
    spawned: list[list[str]] = []
    binary_reaped: list[Path] = []
    port_reaped: list[tuple[int, str, float]] = []
    monkeypatch.setattr(
        local_llm_sidecar,
        "_probe_endpoint_healthy",
        lambda base_url, target_model_id=None: next(probe_results),
    )
    monkeypatch.setattr(
        local_llm_sidecar,
        "_reap_processes_on_port",
        lambda port, binary_name, timeout: port_reaped.append((port, binary_name, timeout)),
    )
    service = LocalLLMSidecarService(
        process_factory=lambda argv: spawned.append(argv) or _FakeProcess(pid=9876),  # type: ignore[func-returns-value]
        process_reaper=lambda path, timeout: binary_reaped.append(path),
    )

    adopted = service.start(_resolution(tmp_path, profile_id="windows_amd64_cpu"))
    restarted = service.restart(_resolution(tmp_path, profile_id="windows_arm64_cpu"))

    assert adopted.running is True
    assert adopted.pid is None
    assert restarted.running is True
    assert restarted.pid == 9876
    assert len(spawned) == 1
    assert binary_reaped == []
    assert port_reaped == []


def test_endpoint_adoption_spawns_when_endpoint_unhealthy(
    monkeypatch, tmp_path: Path
) -> None:
    """When endpoint is not healthy, start() spawns a new process as normal."""
    calls: list[list[str]] = []

    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(pid=4321),  # type: ignore[func-returns-value]
    )

    # Mock the endpoint probe to return unhealthy
    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        lambda base_url, target_model_id=None: (False, "endpoint unreachable"),
    )

    resolution = _resolution(tmp_path)
    status = service.start(resolution)

    # Should spawn and report running with pid
    assert status.state == "running"
    assert status.running is True
    assert status.pid == 4321
    assert len(calls) == 1  # Spawn occurred
    assert calls[0][0].endswith("llama-server.exe")


def test_endpoint_adoption_verifies_model_matching_successfully(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
    )

    # Mock the endpoint probe to return healthy and match model ID
    def fake_probe(base_url: str, target_model_id: str | None = None) -> tuple[bool, str]:
        if target_model_id == "assistant-small-q4":
            return True, f"adopted existing endpoint at {base_url} with model {target_model_id}"
        return False, "model mismatch"

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        fake_probe,
    )

    resolution = _resolution(tmp_path)
    status = service.start(resolution)

    assert status.state == "running"
    assert status.running is True
    assert status.pid is None
    assert status.health_ready is True
    assert "adopted existing endpoint" in status.health_reason
    assert len(calls) == 0


def test_endpoint_adoption_fails_when_model_mismatches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(pid=999),  # type: ignore[func-returns-value]
    )

    # Mock the endpoint probe to return model mismatch
    def fake_probe(base_url: str, target_model_id: str | None = None) -> tuple[bool, str]:
        return False, "endpoint model mismatch"

    monkeypatch.setattr(
        "backend.app.services.local_llm_sidecar._probe_endpoint_healthy",
        fake_probe,
    )

    resolution = _resolution(tmp_path)
    status = service.start(resolution)

    assert status.state == "running"
    assert status.running is True
    assert status.pid == 999
    assert len(calls) == 1


def _installed_resolution(tmp_path: Path) -> LLMServeProfileResolution:
    return replace(
        _resolution(
            tmp_path,
            profile_id="windows_amd64_gpu_nvidia_cuda",
            accelerator="gpu.cuda",
            launch={"ctx_size": 32768, "gpu_layers": "all", "cache_type_k": "q8_0"},
        ),
        installed_runtime=True,
    )


@pytest.mark.parametrize(
    ("fitted", "expected", "absent"),
    [
        (40960, ["ctx-size = 32768", "gpu-layers = all"], []),
        (16384, ["ctx-size = 16384", "gpu-layers = all"], []),
        (None, [], ["ctx-size", "gpu-layers"]),
    ],
)
def test_installed_runtime_serves_a_fitted_preset_without_touching_other_llama_processes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fitted: int | None,
    expected: list[str],
    absent: list[str],
) -> None:
    preset = tmp_path / "preset.ini"
    process = _FakeProcess()
    reaped: list[object] = []
    calls: list[list[str]] = []
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda _url: False)
    monkeypatch.setattr(local_llm_sidecar, "_preset_path", lambda _url: preset)
    fit_options: list[list[str]] = []
    monkeypatch.setattr(
        local_llm_sidecar,
        "fitted_context",
        lambda _binary, _model, options: fit_options.append(options) or fitted,  # type: ignore[func-returns-value]
    )
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or process,  # type: ignore[func-returns-value]
        process_reaper=lambda *args: reaped.append(args),
        orphan_reaper=lambda *args: reaped.append(args),
        port_reaper=lambda *args: reaped.append(args),
    )

    started = service.start(_installed_resolution(tmp_path))
    stopped = service.stop()

    assert started.running is True
    assert fit_options == [["--cache-type-k", "q8_0"]]
    assert calls[0][1] == "serve"
    assert calls[0][calls[0].index("--models-preset") + 1] == str(preset)
    assert "--model" not in calls[0]
    lines = preset.read_text(encoding="utf-8").splitlines()
    assert "[assistant-small-q4]" in lines
    for line in [*expected, "cache-type-k = q8_0", "cache-ram = 0", "parallel = 1", "cont-batching = false"]:
        assert line in lines
    assert not [line for line in lines if line.startswith(tuple(absent))] or not absent
    assert process.terminated is True
    assert reaped == []
    assert stopped.running is False


def _geniex_resolution(tmp_path: Path) -> LLMServeProfileResolution:
    return replace(
        _installed_resolution(tmp_path),
        installed_command="geniex",
        accelerator="npu.hexagon",
        launch={"device": "npu", "ctx_size": 16384},
    )


@pytest.mark.parametrize("build", [_installed_resolution, _geniex_resolution])
def test_installed_runtime_reports_an_endpoint_held_by_another_program(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, build
) -> None:
    calls: list[list[str]] = []
    if build is _geniex_resolution:
        # A GenieX server lists every cached model, so a healthy listing must not adopt it.
        monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda _url: True)
        monkeypatch.setattr(local_llm_sidecar, "_probe_endpoint_healthy", lambda *_args: (True, "healthy"))
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess()  # type: ignore[func-returns-value]
    )

    status = service.start(build(tmp_path))
    service.stop()

    assert status.running is False
    assert (status.degraded_reason or "").startswith("Degraded-endpoint-in-use")
    assert calls == []


def test_geniex_server_starts_from_an_import_made_once_and_again_only_on_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resolution = _geniex_resolution(tmp_path)
    stored_dir = tmp_path / "store" / "models" / "local" / f"jarvis-{resolution.model_id}"
    commands: list[str] = []

    def fake_geniex(_binary: Path, verb: str, *_args: str) -> None:
        commands.append(verb)
        stored_dir.mkdir(parents=True, exist_ok=True)
        if verb == "pull":
            (stored_dir / "geniex.json").write_text("{}", encoding="utf-8")
            (stored_dir / resolution.local_model_path.name).write_bytes(resolution.local_model_path.read_bytes())

    monkeypatch.setenv("GENIEX_DATADIR", str(tmp_path / "store"))
    monkeypatch.setattr(geniex_server, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(geniex_server, "_geniex", fake_geniex)
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda _url: False)
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess()  # type: ignore[func-returns-value]
    )

    for content in (None, None, b"changed model"):
        if content is not None:
            resolution.local_model_path.write_bytes(content)
        assert service.start(resolution).running is True
        service.stop()

    assert commands == ["pull", "remove", "pull"]
    assert calls[0][calls[0].index("--compute") + 1] == "npu"
    assert calls[0][calls[0].index("--nctx") + 1] == "16384"
    assert "--think=false" in calls[0]

    monkeypatch.setattr(geniex_server.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    resolution.local_model_path.write_bytes(b"changed again, with no room for it")
    status = service.start(resolution)
    assert (status.degraded_reason or "").startswith("Degraded-geniex-import-failed: importing the model needs")
    assert commands == ["pull", "remove", "pull"]


@pytest.mark.skipif(sys.platform not in {"win32", "linux"}, reason="requires a supported desktop host")
def test_geniex_server_process_reads_the_allocated_context_from_its_log() -> None:
    server = local_llm_sidecar._GenieXServerProcess(
        [sys.executable, "-c", "print('INF [Optimise] context params: n_ctx=12288, n_batch=2048', flush=True)"]
    )
    server.wait(timeout=30)
    deadline = time.monotonic() + 10
    while server.context_size is None and time.monotonic() < deadline:
        time.sleep(0.01)
    server.release()

    assert server.context_size == 12288


@pytest.mark.skipif(sys.platform not in {"win32", "linux"}, reason="requires a supported desktop host")
def test_owned_server_and_its_model_process_stop_with_a_killed_backend() -> None:
    server_code = (
        "import os, subprocess, sys, time\n"
        "model = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(os.getpid(), model.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    # The starting thread ends first: the server belongs to the backend process, not to a thread.
    backend = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, threading, time\n"
            "from backend.app.services.local_llm_sidecar import _OwnedServerProcess\n"
            "owned = []\n"
            f"argv = [sys.executable, '-c', {server_code!r}]\n"
            "starter = threading.Thread(target=lambda: owned.append(_OwnedServerProcess(argv)))\n"
            "starter.start()\n"
            "starter.join()\n"
            "time.sleep(60)\n",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    owned: list[psutil.Process] = []
    try:
        assert backend.stdout is not None
        owned = [psutil.Process(int(pid)) for pid in backend.stdout.readline().split()]
        assert len(owned) == 2
        assert all(process.is_running() for process in owned)
        backend.kill()
        _, alive = psutil.wait_procs(owned, timeout=10)
        assert alive == []
    finally:
        backend.kill()
        backend.wait(timeout=10)
        for process in owned:
            if process.is_running():
                process.kill()
