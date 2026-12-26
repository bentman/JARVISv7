from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.settings import Settings
from backend.app.models.drafters import make_drafter
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services import geniex_server, local_llm_startup
from backend.app.services.llm_provider_profiles import LLMProviderProfileStore
from backend.app.services.local_llm_startup import prepare_managed_local_llm
from backend.app.services.model_library import ModelLibrary
from backend.tests.unit.models.test_library import write_gguf


class _Response:
    def __init__(self, payload: dict[str, object] | None = None) -> None:
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return self._payload


def _settings(*, use_local_model: bool = True) -> Settings:
    return Settings(use_local_model=use_local_model)


# Stands in for the library where the test replaces how the model is resolved.
_ANY_MODEL = SimpleNamespace(
    choice=lambda: SimpleNamespace(model=SimpleNamespace(entry=None), note=None), configure=lambda item: item
)


def test_prepare_managed_local_llm_returns_no_candidate_when_local_model_disabled() -> None:
    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        settings=_settings(use_local_model=False),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.degraded_reason == "local model disabled"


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
        settings=_settings(),
        readiness_probe=lambda *_args: (True, "ready"),
        library=_ANY_MODEL,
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
        HardwareProfile(os_name="windows", arch="amd64"), settings=_settings(),
        library=_ANY_MODEL,
        readiness_probe=lambda *_args: (True, "ready"),
    )

    assert started == ["org/D/m-dflash-Q4_0.gguf", None]
    assert startup.runtime is not None
    assert startup.runtime.model == "org/M-GGUF@UD-Q4_K_S"
    assert startup.sidecar is not None
    assert startup.resolution is not None
    assert "without its drafter: bad head" in startup.resolution.selected_reason


@pytest.mark.parametrize("default_downloaded", [True, False])
def test_a_chosen_model_that_was_removed_gives_way_to_the_default(
    monkeypatch, tmp_path: Path, default_downloaded: bool
) -> None:
    monkeypatch.setenv("LLAMA_CACHE", str(tmp_path / "hub"))
    monkeypatch.setenv("GENIEX_DATADIR", str(tmp_path / "geniex"))
    if default_downloaded:
        snapshot = tmp_path / "hub" / "models--unsloth--Qwen3.5-2B-GGUF" / "snapshots" / "abc"
        write_gguf(snapshot / "Qwen3.5-2B-Q4_K_M.gguf")
    store = LLMProviderProfileStore(tmp_path / "operator.sqlite", tmp_path / ".env")
    store.choose_model("org/Removed:Q4_K_M")
    monkeypatch.setattr(
        local_llm_startup,
        "LocalLLMSidecarService",
        lambda: SimpleNamespace(
            start=lambda _resolution: SimpleNamespace(running=False, degraded_reason="not started", last_error=None)
        ),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="arm64"),
        settings=_settings(),
        library=ModelLibrary(store, _settings()),
    )

    assert result.runtime is None
    if default_downloaded:
        assert result.resolution is not None
        assert result.resolution.model_id == "unsloth/Qwen3.5-2B-GGUF:Q4_K_M"
        assert "org/Removed:Q4_K_M; using the default model" in result.resolution.selected_reason
    else:
        assert result.resolution is None
        assert "Qwen3.5-2B-GGUF:Q4_K_M is not downloaded" in str(result.degraded_reason)
