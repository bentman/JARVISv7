from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import psutil
import pytest
from backend.app.models.drafters import make_drafter
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services import local_llm_sidecar
from backend.app.services.local_llm_sidecar import (
    LocalLLMSidecarService,
    build_server_command,
)
from backend.tests.unit.models.test_library import write_gguf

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


@pytest.fixture(autouse=True)
def _isolated_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda _url: False)
    monkeypatch.setattr(local_llm_sidecar, "_preset_path", lambda _url: tmp_path / "preset.ini")


def _hold_endpoint(monkeypatch: pytest.MonkeyPatch, *, healthy: bool) -> None:
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", lambda _url: True)
    monkeypatch.setattr(local_llm_sidecar, "_probe_endpoint_healthy", lambda *_args: (healthy, "listed models"))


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
    model_path = tmp_path / "models" / "assistant-qwen3-4b-q4-portable" / "model.gguf"
    if binary_exists:
        _write_file(binary_path, b"exe")
    if model_exists:
        _write_file(model_path, b"gguf")
    return LLMServeProfileResolution(
        model_id="assistant-qwen3-4b-q4-portable",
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
            "gpu_layers": 0,
        },
        generation_defaults={"temperature": 0.4},
        selected_reason=f"selected current-host CPU serve profile {profile_id}",
    )


def test_helper_build_command_passes_its_launch_options_and_turn_isolation(tmp_path: Path) -> None:
    resolution = replace(
        _resolution(
            tmp_path,
            launch={"ctx_size": 8192, "gpu_layers": "all", "flash_attn": "on", "cache_type_k": "f16", "warmup": True},
        ),
        server="helper",
    )

    command = build_server_command(resolution)

    assert command.preset is None
    assert command.argv == [
        str(resolution.binary_path),
        "--model", str(resolution.local_model_path),
        "--alias", "assistant-qwen3-4b-q4-portable",
        "--host", "127.0.0.1",
        "--port", "8080",
        "--ctx-size", "8192",
        "--gpu-layers", "all",
        "--flash-attn", "on",
        "--cache-type-k", "f16",
        "--warmup",
        "--cache-ram", "0",
        "--parallel", "1",
        "--no-cont-batching",
    ]  # fmt: skip


def test_invalid_base_url_fails_before_command_is_returned(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"invalid llama\.cpp base URL"):
        build_server_command(_resolution(tmp_path, base_url="not-a-url"))


def test_lifecycle_start_uses_mocked_process_creation_and_records_status(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    process = _FakeProcess(pid=2468)
    service = LocalLLMSidecarService(process_factory=lambda argv: calls.append(argv) or process)  # type: ignore[func-returns-value]
    resolution = _resolution(tmp_path)

    status = service.start(resolution)

    assert status.state == "running"
    assert status.running is True
    assert status.pid == 2468
    assert status.model_id == "assistant-qwen3-4b-q4-portable"
    assert status.serve_profile_id == "windows_amd64_cpu"
    assert status.last_command == calls[0]
    assert calls[0][0] == str(resolution.binary_path)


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
    service = LocalLLMSidecarService(process_factory=lambda argv: process)
    service.start(_resolution(tmp_path))

    stopped = service.stop()
    stopped_again = service.stop()

    assert process.terminated is True
    assert process.wait_calls == 1
    assert stopped.state == "stopped"
    assert stopped.running is False
    assert stopped_again.state == "stopped"
    assert stopped_again.running is False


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
    monotonic_values = iter((0.001, 0.003, 0.010, 0.012))
    monkeypatch.setattr(local_llm_sidecar.time, "monotonic", lambda: next(monotonic_values))
    service = LocalLLMSidecarService(process_factory=lambda argv: _FakeProcess())

    status = service.start(_resolution(tmp_path))

    assert status.startup_phase_durations_ms == {
        "endpoint_adoption_probe": pytest.approx(2.0),
        "sidecar_process_launch": pytest.approx(2.0),
        "health_readiness": 0.0,
        "models_readiness": 0.0,
    }


def test_endpoint_adoption_skips_http_probe_when_no_listener_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    http_probes: list[tuple[str, str | None]] = []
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

    _hold_endpoint(monkeypatch, healthy=True)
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

    _hold_endpoint(monkeypatch, healthy=True)
    resolution = _resolution(tmp_path, base_url="http://127.0.0.1:18080")

    started = service.start(resolution)
    status = service.status()

    assert started.running is True
    assert status.state == "stopped"
    assert status.running is False
    assert status.health_ready is False
    assert status.health_reason == "unhealthy:http://127.0.0.1:18080"


def test_endpoint_adoption_stop_leaves_the_external_server_alone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    spawned: list[list[str]] = []
    service = LocalLLMSidecarService(
        process_factory=lambda argv: spawned.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
        health_probe=lambda base_url: (True, f"healthy:{base_url}"),
    )

    _hold_endpoint(monkeypatch, healthy=True)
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


@pytest.mark.parametrize(
    ("fitted", "experts", "fixed", "expected", "absent"),
    [
        (16384, 0, frozenset(), ["ctx-size = 16384", "gpu-layers = all", "ubatch-size = 512"], ["moe-cache-fit"]),
        (None, 0, frozenset(), ["ctx-size = 32768", "moe-cache-fit = true"], ["gpu-layers", "ubatch-size"]),
        (None, 8, frozenset(), ["ctx-size = 131072", "moe-cache-fit = true"], ["gpu-layers", "ubatch-size"]),
        (None, 0, frozenset({"ctx_size"}), ["ctx-size = 262144", "moe-cache-fit = true"], ["gpu-layers", "ubatch-size"]),
    ],
)
def test_installed_llama_serves_a_preset_fitted_to_the_gpu(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fitted: int | None,
    experts: int,
    fixed: frozenset[str],
    expected: list[str],
    absent: list[str],
) -> None:
    preset = tmp_path / "preset.ini"
    calls: list[list[str]] = []
    fit_options: list[list[str]] = []
    monkeypatch.setattr(
        local_llm_sidecar,
        "fitted_context",
        lambda _binary, _model, options, _longest: fit_options.append(options) or fitted,  # type: ignore[func-returns-value]
    )
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess(),  # type: ignore[func-returns-value]
    )

    resolution = _resolution(
        tmp_path,
        accelerator="gpu.cuda",
        launch={"ctx_size": 262144, "gpu_layers": "all", "cache_type_k": "q8_0", "ubatch_size": 512},
    )
    write_gguf(resolution.local_model_path, test__expert_count=experts)

    started = service.start(replace(resolution, model_id="org/M-GGUF:UD-Q4_K_S", fixed_launch=fixed))

    assert started.running is True
    assert fit_options == [["--cache-type-k", "q8_0", "--ubatch-size", "512"]]
    assert calls[0][1] == "serve"
    assert calls[0][calls[0].index("--models-preset") + 1] == str(preset)
    assert "--model" not in calls[0]
    lines = preset.read_text(encoding="utf-8").splitlines()
    assert "[org/M-GGUF@UD-Q4_K_S]" in lines
    for line in [*expected, "cache-type-k = q8_0", "cache-ram = 0", "parallel = 1", "cont-batching = false"]:
        assert line in lines
    assert not [line for line in lines if line.startswith(tuple(absent))]


@pytest.mark.parametrize(
    ("fitted", "fixed", "context", "with_drafter"),
    [
        (20480, frozenset(), "20480", True),
        (4096, frozenset(), "32768", False),
        (None, frozenset(), "32768", False),
        (20480, frozenset({"ctx_size"}), "32768", False),
    ],
)
def test_a_drafter_is_served_only_when_it_fits_on_the_gpu_with_its_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fitted: int | None, fixed: frozenset[str], context: str,
    with_drafter: bool,
) -> None:
    drafter = make_drafter("org/D", "m-dflash2-Q4_0.gguf", 700 * 1024**2, "reviewed")
    assert drafter is not None
    drafter = replace(drafter, path=tmp_path / "m-dflash2-Q4_0.gguf")
    monkeypatch.setattr(
        local_llm_sidecar,
        "fitted_context",
        lambda _binary, _model, _options, _longest, extra_gpu_bytes=0: fitted if extra_gpu_bytes > 700 * 1024**2 else 32768,
    )
    service = LocalLLMSidecarService(process_factory=lambda _argv: _FakeProcess())

    started = service.start(
        replace(
            _resolution(tmp_path, accelerator="gpu.cuda", launch={"ctx_size": 32768, "gpu_layers": "all"}),
            drafter=drafter,
            fixed_launch=fixed,
        )
    )

    preset = (tmp_path / "preset.ini").read_text(encoding="utf-8").splitlines()
    assert f"ctx-size = {context}" in preset
    expected = {"spec-type = draft-dflash2", "spec-draft-ngl = all", f"spec-draft-model = {drafter.path.as_posix()}"}
    assert expected <= set(preset) if with_drafter else not [line for line in preset if line.startswith("spec")]
    assert (started.drafter_id, started.requested_drafter_id) == (
        drafter.drafter_id if with_drafter else None, drafter.drafter_id,
    )


def _geniex_resolution(tmp_path: Path) -> LLMServeProfileResolution:
    return replace(
        _resolution(tmp_path),
        server="geniex",
        accelerator="npu.hexagon",
        launch={"device": "npu", "ctx_size": 8192},
    )


@pytest.mark.parametrize(("build", "healthy"), [(_resolution, False), (_geniex_resolution, True)])
def test_an_endpoint_held_by_another_program_is_reported_and_never_taken_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, build, healthy: bool
) -> None:
    calls: list[list[str]] = []
    # A GenieX server lists every cached model, so even a healthy listing must not adopt it.
    _hold_endpoint(monkeypatch, healthy=healthy)
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess()  # type: ignore[func-returns-value]
    )

    status = service.start(build(tmp_path))
    service.stop()

    assert status.running is False
    assert (status.degraded_reason or "").startswith("Degraded-endpoint-in-use")
    assert calls == []


def test_geniex_command_serves_the_store_on_the_requested_device_and_context(tmp_path: Path) -> None:
    argv = build_server_command(_geniex_resolution(tmp_path)).argv

    assert argv[argv.index("--compute") + 1] == "npu"
    assert argv[argv.index("--nctx") + 1] == "8192"
    assert "--think=false" in argv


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
            "from backend.app.services.local_llm_sidecar import OwnedProcess\n"
            "owned = []\n"
            f"argv = [sys.executable, '-c', {server_code!r}]\n"
            "starter = threading.Thread(target=lambda: owned.append(OwnedProcess(argv)))\n"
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
