from __future__ import annotations

import socket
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
    binary_path = tmp_path / "bin" / profile_id / "llama.exe"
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


@pytest.mark.parametrize(
    ("binary_exists", "reason"),
    [(False, "Degraded-no-sidecar-binary"), (True, "Degraded-sidecar-start-failed: spawn failed")],
)
def test_a_server_that_cannot_start_says_why(tmp_path: Path, binary_exists: bool, reason: str) -> None:
    def fail_start(_argv: list[str]) -> _FakeProcess:
        raise RuntimeError("spawn failed")

    status = LocalLLMSidecarService(process_factory=fail_start).start(
        _resolution(tmp_path, binary_exists=binary_exists)
    )

    assert (status.state, status.running) == ("degraded", False)
    assert status.degraded_reason == status.last_error == reason


def test_a_taken_port_is_noticed_and_a_free_one_is_not() -> None:
    with socket.create_server(("127.0.0.1", 0)) as program:
        url = f"http://127.0.0.1:{program.getsockname()[1]}"
        assert _ENDPOINT_LISTENER_AVAILABLE(url) is True
    assert _ENDPOINT_LISTENER_AVAILABLE(url) is False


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
    for line in [*expected, "cache-type-k = q8_0", "parallel = 1", "cont-batching = false"]:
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


def test_an_moe_model_keeps_its_drafter_by_splitting_experts_into_ram(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    drafter = make_drafter("org/D", "m-dflash2-Q4_0.gguf", 500 * 1024**2, "reviewed")
    assert drafter is not None
    drafter = replace(drafter, path=tmp_path / "m-dflash2-Q4_0.gguf")

    def fake_fitted(_binary, _model, options, _longest, extra_gpu_bytes=0):
        return 131072 if "--cpu-moe" in options else None

    monkeypatch.setattr(local_llm_sidecar, "fitted_context", fake_fitted)
    monkeypatch.setattr(local_llm_sidecar, "fitted_gpu_bytes", lambda *_args: (4000 * 1024**2, 18000 * 1024**2))
    resolution = _resolution(
        tmp_path,
        accelerator="gpu.cuda",
        launch={"ctx_size": 262144, "gpu_layers": "all", "cache_type_k": "q8_0"},
    )
    write_gguf(resolution.local_model_path, test__expert_count=256)
    service = LocalLLMSidecarService(process_factory=lambda _argv: _FakeProcess())

    started = service.start(
        replace(resolution, drafter=drafter, gpu_total_bytes=12288 * 1024**2)
    )

    preset = (tmp_path / "preset.ini").read_text(encoding="utf-8").splitlines()
    assert started.drafter_id == drafter.drafter_id
    assert started.moe_split is True
    assert started.moe_cache_mib > 0
    assert "cpu-moe = true" in preset
    assert "ctx-size = 131072" in preset
    assert "spec-type = draft-dflash2" in preset
    assert f"moe-cache-mib = {started.moe_cache_mib}" in preset
    assert not [line for line in preset if line.startswith("moe-cache-fit")]


def test_operator_moe_split_options_are_preserved_in_preset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(local_llm_sidecar, "fitted_context", lambda *_args, **_kwargs: 65536)
    resolution = _resolution(
        tmp_path,
        accelerator="gpu.cuda",
        launch={
            "ctx_size": 131072,
            "gpu_layers": "all",
            "n_cpu_moe": 20,
            "moe_cache_mib": 2048,
            "moe_cache_cpu_share": 0.25,
        },
    )
    write_gguf(resolution.local_model_path, test__expert_count=128)
    service = LocalLLMSidecarService(process_factory=lambda _argv: _FakeProcess())

    started = service.start(replace(resolution, fixed_launch=frozenset({"n_cpu_moe", "moe_cache_mib"})))

    preset = (tmp_path / "preset.ini").read_text(encoding="utf-8").splitlines()
    assert started.moe_split is True
    assert started.moe_cache_mib == 2048
    assert {"n-cpu-moe = 20", "moe-cache-mib = 2048", "moe-cache-cpu-share = 0.25"} <= set(preset)
    assert not [line for line in preset if line.startswith("moe-cache-fit")]


def _geniex_resolution(tmp_path: Path) -> LLMServeProfileResolution:
    return replace(
        _resolution(tmp_path),
        server="geniex",
        accelerator="npu.hexagon",
        launch={"device": "npu", "ctx_size": 8192},
    )


@pytest.mark.parametrize("build", [_resolution, _geniex_resolution])
def test_an_endpoint_held_by_another_program_is_reported_and_never_taken_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, build
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(local_llm_sidecar, "_endpoint_listener_available", _ENDPOINT_LISTENER_AVAILABLE)
    service = LocalLLMSidecarService(
        process_factory=lambda argv: calls.append(argv) or _FakeProcess()  # type: ignore[func-returns-value]
    )

    with socket.create_server(("127.0.0.1", 0)) as program:
        url = f"http://127.0.0.1:{program.getsockname()[1]}"
        status = service.start(replace(build(tmp_path), base_url=url))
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


def test_standalone_llama_server_omits_serve_subcommand_and_keeps_opencl_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(local_llm_sidecar, "fitted_context", lambda *_args, **_kwargs: None)
    calls: list[list[str]] = []
    service = LocalLLMSidecarService(process_factory=lambda argv: calls.append(argv) or _FakeProcess())
    llama_server = tmp_path / "llama-server.exe"
    llama_server.write_bytes(b"mz")
    res = replace(
        _resolution(
            tmp_path,
            accelerator="gpu.opencl",
            launch={"device": "GPUOpenCL", "ctx_size": 8192, "gpu_layers": "all"},
        ),
        binary_path=llama_server,
    )

    started = service.start(res)

    assert started.running
    assert calls[0][0] == str(llama_server)
    assert "serve" not in calls[0]
    preset = (tmp_path / "preset.ini").read_text(encoding="utf-8").splitlines()
    assert "device = GPUOpenCL" in preset
    assert "ctx-size = 8192" in preset
