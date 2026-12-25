from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.drafters import make_drafter
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services import geniex_server, local_llm_startup
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.local_llm_startup import prepare_managed_local_llm
from backend.app.services.model_library import ModelLibrary


class _Response:
    def __init__(self, payload: dict[str, object] | None = None) -> None:
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return self._payload


def _settings(*, use_local_model: bool = True) -> Settings:
    return Settings(use_local_model=use_local_model)


def _preflight() -> PreflightResult:
    return PreflightResult(tokens=[], dll_discovery_log=[], probe_errors={})


def test_prepare_managed_local_llm_returns_no_candidate_when_local_model_disabled() -> None:
    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=_settings(use_local_model=False),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.degraded_reason == "local model disabled"


@pytest.mark.parametrize(
    ("small_model_downloaded", "expected"),
    [(True, "assistant-qwen3-4b-q4-portable"), (False, "assistant-qwen3-8b-q5-balanced")],
)
def test_cuda_host_served_by_cpu_drops_to_the_default_model_when_downloaded(
    monkeypatch, tmp_path: Path, small_model_downloaded: bool, expected: str
) -> None:
    def resolve(*args, **kwargs):
        missing = kwargs["model_name"] == "assistant-qwen3-4b-q4-portable" and not small_model_downloaded
        return LLMServeProfileResolution(
            model_id=kwargs["model_name"], route="voice_chat", serve_profile_id="linux_amd64_cpu",
            local_model_path=tmp_path / "model.gguf", binary_path=tmp_path / "llama-server",
            base_url="http://127.0.0.1:8080", accelerator="cpu", launch={"gpu_layers": 0}, generation_defaults={},
            selected_reason="selected current-host CPU serve profile linux_amd64_cpu",
            degraded_reasons=["Degraded-no-local-model-artifact"] if missing else [],
        )

    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", resolve)
    stopped = SimpleNamespace(running=False, degraded_reason="not started", last_error=None)
    monkeypatch.setattr(
        local_llm_startup, "LocalLLMSidecarService", lambda: SimpleNamespace(start=lambda _resolution: stopped)
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="amd64", gpu_available=True, gpu_vendor="nvidia", cuda_available=True),
        _preflight(),
        settings=_settings(),
    )

    assert result.resolution is not None
    assert result.resolution.model_id == expected
    assert result.degraded_reason == "not started"


def test_prepare_managed_local_llm_degrades_when_model_override_is_unknown() -> None:
    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="arm64"),
        _preflight(),
        settings=Settings(
            use_local_model=True,
            llm_model_id="nonexistent-model",
        ),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.resolution is None
    assert result.degraded_reason == "model 'nonexistent-model' not found in family 'llm'"


@pytest.mark.parametrize(("models", "ready"), [({"data": []}, True), ({}, False)])
def test_a_starting_server_is_waited_for_until_it_lists_models(monkeypatch, models: dict[str, object], ready: bool) -> None:
    health = iter([503])

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(next(health, 200))
        return httpx.Response(200, json=models)

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(local_llm_startup.httpx, "Client", lambda: client)

    outcome, reason = local_llm_startup.wait_for_llama_cpp_ready("http://127.0.0.1:8080", 5.0 if ready else 0.4)

    assert outcome is ready
    assert reason == ("health and /v1/models reachable" if ready else "/v1/models returned invalid payload")


@pytest.mark.parametrize(
    ("statuses", "expected", "reason"),
    [
        ([{"value": "loading"}, {"value": "loaded"}], 16384, "model loaded"),
        ([{"value": "loading"}, {"value": "unloaded", "failed": True, "exit_code": 1}], None, "failed to load"),
    ],
)
def test_installed_model_load_reports_the_context_really_served(
    monkeypatch, statuses: list[dict[str, object]], expected: int | None, reason: str
) -> None:
    remaining = iter(statuses)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "model-a", "status": next(remaining)}]})
        if request.url.path == "/props":
            assert request.url.params["model"] == "model-a"
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 16384}})
        return httpx.Response(200, json={"success": True})

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(local_llm_startup.httpx, "Client", lambda **_kwargs: client)

    context, message = local_llm_startup.load_llama_model("http://127.0.0.1:8080", "model-a")

    assert context == expected
    assert reason in message


@pytest.mark.parametrize(
    ("device", "context", "expected", "reason"),
    [
        ("HTP0", 16384, 16384, "model loaded on HTP0"),
        ("GPUOpenCL", 16384, None, "not on npu"),
        ("", 16384, None, "loaded the model on CPU"),
    ],
)
def test_geniex_model_load_proves_the_device_and_reports_the_allocated_context(
    monkeypatch, device: str, context: int, expected: int | None, reason: str
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status":
            return httpx.Response(200, json={"models": [{"id": "org/model-GGUF:Q4_K_M", "device": device}]})
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(200, json={"choices": []})

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(geniex_server.httpx, "Client", lambda **_kwargs: client)

    served, message = geniex_server.load_model(
        "http://127.0.0.1:8080", "org/model-GGUF:Q4_K_M", "npu", lambda: context
    )

    assert served == expected
    assert reason in message


@pytest.mark.parametrize(
    ("failure", "fallback_reason"),
    [
        ("Degraded-sidecar-start-failed: blocked", "Degraded-sidecar-start-failed: blocked"),
        ("Degraded-endpoint-in-use: taken", None),
    ],
)
def test_prepare_managed_local_llm_falls_back_to_llama_when_geniex_fails(
    monkeypatch, tmp_path: Path, failure: str, fallback_reason: str | None
) -> None:
    unavailable: list[str | None] = []

    def fake_resolve(*_args, geniex_unavailable=None, **_kwargs):
        unavailable.append(geniex_unavailable)
        geniex = geniex_unavailable is None
        return LLMServeProfileResolution(
            model_id="assistant-qwen3-4b-q4-portable",
            route="voice_chat",
            serve_profile_id="windows_arm64_npu_qualcomm_base" if geniex else "windows_arm64_cpu",
            local_model_path=tmp_path / "model.gguf",
            binary_path=tmp_path / "server.exe",
            base_url="http://127.0.0.1:8080",
            accelerator="npu.hexagon" if geniex else "cpu",
            launch={"ctx_size": 8192 if geniex else 4096},
            generation_defaults={},
            selected_reason="selected",
            server="geniex" if geniex else "llama",
            served_model="org/model-GGUF:Q4_K_M" if geniex else None,
        )

    class FakeSidecar:
        def start(self, resolution):
            running = resolution.server != "geniex"
            return SimpleNamespace(running=running, degraded_reason=None, last_error=None if running else failure)

        def stop(self):
            return None

        def status(self):
            return None

    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", fake_resolve)
    monkeypatch.setattr(local_llm_startup, "LocalLLMSidecarService", FakeSidecar)
    monkeypatch.setattr(local_llm_startup, "load_llama_model", lambda *_args: (4096, "model loaded"))

    startup = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="arm64"),
        _preflight(),
        settings=_settings(),
        readiness_probe=lambda *_args: (True, "ready"),
    )

    if fallback_reason is None:
        assert unavailable == [None]
        assert startup.runtime is None
    else:
        assert unavailable[0] is None
        assert set(unavailable[1:]) == {fallback_reason}
        assert startup.runtime is not None
        assert startup.runtime.context_window() == 4096


def test_a_drafter_the_server_cannot_load_leaves_the_model_answering_alone(monkeypatch, tmp_path: Path) -> None:
    resolution = LLMServeProfileResolution(
        model_id="org/M-GGUF:UD-Q4_K_S", route="voice_chat", serve_profile_id="windows_amd64_gpu_nvidia_cuda",
        local_model_path=tmp_path / "model.gguf", binary_path=tmp_path / "llama.exe",
        base_url="http://127.0.0.1:8080", accelerator="gpu.cuda", launch={"ctx_size": 8192},
        generation_defaults={}, selected_reason="selected",
        drafter=make_drafter("org/D", "m-dflash-Q4_0.gguf", 1, "reviewed"),
    )
    started: list[str | None] = []

    class FakeSidecar:
        def start(self, resolution):
            started.append(resolution.drafter and resolution.drafter.drafter_id)
            return SimpleNamespace(running=True, degraded_reason=None, last_error=None, drafter_id=started[-1])

        def stop(self):
            return None

        def status(self):
            return None

    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", lambda *_args, **_kwargs: resolution)
    monkeypatch.setattr(local_llm_startup, "LocalLLMSidecarService", FakeSidecar)
    monkeypatch.setattr(
        local_llm_startup, "load_llama_model", lambda *_args: (None, "bad head") if started[-1] else (8192, "loaded")
    )

    startup = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"), _preflight(), settings=_settings(),
        library=SimpleNamespace(choice=lambda: SimpleNamespace(model=None, note=None), configure=lambda item: item),
        readiness_probe=lambda *_args: (True, "ready"),
    )

    assert started == ["org/D/m-dflash-Q4_0.gguf", None]
    assert startup.runtime is not None
    assert startup.runtime.model == "org/M-GGUF@UD-Q4_K_S"
    assert startup.sidecar is not None
    assert startup.resolution is not None
    assert "without its drafter: bad head" in startup.resolution.selected_reason


def test_a_chosen_model_that_was_removed_gives_way_to_the_standard_one(monkeypatch, tmp_path: Path) -> None:
    store = LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env")
    store.choose_model("org/Removed:Q4_K_M")
    settings = Settings(use_local_model=True, llm_model_id=None)
    monkeypatch.setattr(
        local_llm_startup,
        "LocalLLMSidecarService",
        lambda: SimpleNamespace(
            start=lambda _resolution: SimpleNamespace(running=False, degraded_reason="not started", last_error=None)
        ),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=settings,
        library=ModelLibrary(store, settings),
    )

    assert result.resolution is not None
    assert result.resolution.model_id == "assistant-qwen3-4b-q4-portable"
    assert "org/Removed:Q4_K_M; using the standard model" in result.resolution.selected_reason
