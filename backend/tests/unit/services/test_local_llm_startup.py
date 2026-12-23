from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings
from backend.app.hardware.preflight import PreflightResult
from backend.app.models.catalog import ModelCatalogError, ModelEntry
from backend.app.models.llm_profiles import LLMServeProfileResolution
from backend.app.services import geniex_server, local_llm_startup
from backend.app.services.local_llm_startup import prepare_managed_local_llm


class _Response:
    def __init__(self, payload: dict[str, object] | None = None) -> None:
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return self._payload


def _settings(*, use_local_model: bool = True, managed: bool = True) -> Settings:
    return Settings(
        use_local_model=use_local_model,
        llama_cpp_managed=managed,
        llama_cpp_managed_explicit=True,
        llama_cpp_base_url="",
        llama_cpp_model_path=None,
        llama_cpp_binary_path=None,
    )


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


def test_prepare_managed_local_llm_returns_external_runtime_without_local_artifacts() -> None:
    settings = Settings(
        use_local_model=True,
        llama_cpp_managed=False,
        llama_cpp_managed_explicit=True,
        llama_cpp_base_url="http://127.0.0.1:8888/v1",
        llama_cpp_base_url_explicit=True,
        llama_cpp_model_name="unsloth-model",
        llama_cpp_context_size=65536,
        llama_cpp_timeout_seconds=45,
        llama_cpp_model_path=None,
        llama_cpp_binary_path=None,
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=settings,
    )

    assert result.sidecar is None
    assert result.resolution is None
    assert result.runtime is not None
    assert result.runtime.managed is False
    assert result.runtime.api_base_url == "http://127.0.0.1:8888/v1"
    assert result.runtime.model == "unsloth-model"
    assert result.runtime.context_window() == 65536


def test_prepare_managed_local_llm_reports_profile_degraded_reason(
    monkeypatch,
    tmp_path: Path,
) -> None:
    degraded_resolution = LLMServeProfileResolution(
        model_id="assistant-small-q4",
        route="voice_chat",
        serve_profile_id="windows_amd64_cpu",
        local_model_path=tmp_path / "missing.gguf",
        binary_path=tmp_path / "missing.exe",
        base_url="http://127.0.0.1:8080",
        accelerator="cpu",
        launch={},
        generation_defaults={},
        selected_reason="selected current-host CPU serve profile windows_amd64_cpu",
        degraded_reasons=["Degraded-no-local-model-artifact"],
    )
    monkeypatch.setattr(
        local_llm_startup,
        "resolve_llm_serve_profile",
        lambda *args, **kwargs: degraded_resolution,
    )
    monkeypatch.setattr(
        local_llm_startup,
        "select_llm_model",
        lambda *args, **kwargs: type(
            "Selection",
            (),
            {
                "model_id": "assistant-small-q4",
                "mode": "dev",
                "policy": "auto",
                "role": "portable",
                "reason": "policy auto selected assistant-small-q4",
            },
        )(),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=_settings(),
        route="voice_chat",
        flags=CapabilityFlags(),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.degraded_reason == "Degraded-no-local-model-artifact"


def test_prepare_managed_local_llm_uses_linux_amd64_cpu_profile(monkeypatch, tmp_path: Path) -> None:
    resolution = LLMServeProfileResolution(
        model_id="assistant-small-q4",
        route="voice_chat",
        serve_profile_id="linux_amd64_cpu",
        local_model_path=tmp_path / "model.gguf",
        binary_path=tmp_path / "llama-server",
        base_url="http://127.0.0.1:8080",
        accelerator="cpu",
        launch={"gpu_layers": 0},
        generation_defaults={},
        selected_reason="selected current-host CPU serve profile linux_amd64_cpu",
    )
    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", lambda *args, **kwargs: resolution)
    monkeypatch.setattr(
        local_llm_startup,
        "select_llm_model",
        lambda *args, **kwargs: type(
            "Selection",
            (),
            {"model_id": "assistant-small-q4", "mode": "dev", "policy": "auto", "role": "dev", "reason": "test"},
        )(),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="amd64"),
        _preflight(),
        settings=_settings(managed=False),
    )

    assert result.runtime is not None
    assert result.sidecar is None
    assert result.resolution is not None
    assert result.resolution.serve_profile_id == "linux_amd64_cpu"
    assert result.degraded_reason is None


def test_prepare_managed_local_llm_reselects_portable_model_for_cuda_cpu_fallback(monkeypatch, tmp_path: Path) -> None:
    model_path = tmp_path / "model.gguf"
    binary_path = tmp_path / "llama-server"
    model_path.write_bytes(b"gguf")
    binary_path.write_bytes(b"server")
    selections = iter(
        (
            type("Selection", (), {
                "model_id": "assistant-qwen3-8b-q5-balanced", "mode": "prod", "policy": "auto",
                "role": "balanced", "reason": "CUDA selected balanced", "override": False,
            })(),
            type("Selection", (), {
                "model_id": "assistant-qwen3-4b-q4-portable", "mode": "prod", "policy": "auto",
                "role": "portable", "reason": "CPU selected portable", "override": False,
            })(),
        )
    )
    requested_models: list[str] = []
    monkeypatch.setattr(local_llm_startup, "select_llm_model", lambda *args, **kwargs: next(selections))

    def resolve(*args, **kwargs):
        requested_models.append(kwargs["model_name"])
        return LLMServeProfileResolution(
            model_id=kwargs["model_name"], route="voice_chat", serve_profile_id="linux_amd64_cpu",
            local_model_path=model_path, binary_path=binary_path, base_url="http://127.0.0.1:8080",
            accelerator="cpu", launch={"gpu_layers": 0}, generation_defaults={},
            selected_reason="selected current-host CPU serve profile linux_amd64_cpu",
        )

    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", resolve)

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="amd64", gpu_available=True, gpu_vendor="nvidia", cuda_available=True),
        _preflight(),
        settings=_settings(managed=False),
    )

    assert requested_models == ["assistant-qwen3-8b-q5-balanced", "assistant-qwen3-4b-q4-portable"]
    assert result.resolution is not None
    assert result.resolution.model_id == "assistant-qwen3-4b-q4-portable"
    assert result.resolution.model_role == "portable"


def test_prepare_managed_local_llm_degrades_when_model_override_is_unknown() -> None:
    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="arm64"),
        _preflight(),
        settings=Settings(
            use_local_model=True,
            llama_cpp_managed=True,
            llama_cpp_base_url="",
            llama_cpp_model_path=None,
            llama_cpp_binary_path=None,
            llm_model_id="nonexistent-model",
        ),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.resolution is None
    assert result.degraded_reason == "model 'nonexistent-model' not found in family 'llm'"


def test_prepare_managed_local_llm_degrades_for_expected_profile_metadata_error(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        local_llm_startup,
        "resolve_llm_serve_profile",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ModelCatalogError("LLM model 'assistant-small-q4' has invalid serve_profiles metadata")
        ),
    )
    monkeypatch.setattr(
        local_llm_startup,
        "select_llm_model",
        lambda *args, **kwargs: type("Selection", (), {"model_id": "assistant-small-q4"})(),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="linux", arch="amd64"),
        _preflight(),
        settings=_settings(),
    )

    assert result.runtime is None
    assert result.sidecar is None
    assert result.degraded_reason == (
        "LLM model 'assistant-small-q4' has invalid serve_profiles metadata"
    )


def test_prepare_managed_local_llm_propagates_unexpected_profile_error(monkeypatch) -> None:
    monkeypatch.setattr(
        local_llm_startup,
        "resolve_llm_serve_profile",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("unexpected profile bug")),
    )
    monkeypatch.setattr(
        local_llm_startup,
        "select_llm_model",
        lambda *args, **kwargs: type("Selection", (), {"model_id": "assistant-small-q4"})(),
    )

    with pytest.raises(ValueError, match="unexpected profile bug"):
        prepare_managed_local_llm(
            HardwareProfile(os_name="linux", arch="amd64"),
            _preflight(),
            settings=_settings(),
        )


def test_prepare_managed_local_llm_starts_managed_sidecar_and_returns_wired_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    model_path = tmp_path / "model.gguf"
    binary_path = tmp_path / "llama-server.exe"
    model_path.write_bytes(b"gguf")
    binary_path.write_bytes(b"exe")

    class FakeSidecar:
        def __init__(self) -> None:
            self.started = False

        def start(self, resolution):
            self.started = True
            return type(
                "Status",
                (),
                {"running": True, "degraded_reason": None, "last_error": None},
            )()

        def status(self):
            return type(
                "Status",
                (),
                {
                    "running": True,
                    "base_url": "http://127.0.0.1:8080",
                    "model_id": "assistant-small-q4",
                    "route": "voice_chat",
                    "serve_profile_id": "windows_amd64_cpu",
                    "accelerator": "cpu",
                },
            )()

    sidecars: list[FakeSidecar] = []

    def fake_sidecar_factory() -> FakeSidecar:
        sidecar = FakeSidecar()
        sidecars.append(sidecar)
        return sidecar

    monkeypatch.setattr(local_llm_startup, "LocalLLMSidecarService", fake_sidecar_factory)

    entry = ModelEntry(
        family="llm",
        name="assistant-small-q4",
        config={
            "local_path": str(model_path),
            "routes": ["voice_chat"],
            "generation_defaults": {"max_tokens": 16},
            "serve_profiles": {
                "windows_amd64_cpu": {
                    "os": "windows",
                    "arch": "amd64",
                    "accelerator": "cpu",
                    "binary_path": str(binary_path),
                    "base_url": "http://127.0.0.1:8080",
                },
            },
        },
    )
    monkeypatch.setattr(
        local_llm_startup,
        "resolve_llm_serve_profile",
        lambda *args, **kwargs: __import__("backend.app.models.llm_profiles", fromlist=["resolve_llm_serve_profile"]).resolve_llm_serve_profile(
            *args,
            **{**kwargs, "entry": entry},
        ),
    )
    monkeypatch.setattr(
        local_llm_startup,
        "select_llm_model",
        lambda *args, **kwargs: type(
            "Selection",
            (),
            {
                "model_id": "assistant-small-q4",
                "mode": "dev",
                "policy": "auto",
                "role": "portable",
                "reason": "policy auto selected assistant-small-q4",
            },
        )(),
    )

    result = prepare_managed_local_llm(
        HardwareProfile(os_name="windows", arch="amd64"),
        _preflight(),
        settings=_settings(managed=True),
        readiness_probe=lambda base_url, timeout: (True, "ready"),
    )

    assert result.runtime is not None
    assert result.sidecar is sidecars[0]
    assert sidecars[0].started is True
    assert result.runtime.model == "assistant-small-q4"
    assert result.runtime.serve_profile_id == "windows_amd64_cpu"
    assert result.runtime.model_mode == "dev"
    assert result.runtime.model_policy == "auto"
    assert result.runtime.model_role == "portable"


def test_wait_for_llama_cpp_ready_reports_health_and_models_phase_durations(monkeypatch) -> None:
    monotonic_values = iter((0.0, 0.0, 0.001, 0.004, 0.005, 0.011))
    # Replaces the clock in this module only, so other threads cannot consume its values.
    monkeypatch.setattr(local_llm_startup, "time", SimpleNamespace(monotonic=lambda: next(monotonic_values)))
    monkeypatch.setattr(
        local_llm_startup.httpx,
        "get",
        lambda url, timeout: _Response({"data": []}) if url.endswith("/v1/models") else _Response(),
    )
    durations: dict[str, float] = {}

    ready, reason = local_llm_startup.wait_for_llama_cpp_ready(
        "http://127.0.0.1:8080",
        90.0,
        phase_durations_ms=durations,
    )

    assert ready is True
    assert reason == "health and /v1/models reachable"
    assert durations == {
        "health_readiness": pytest.approx(4.0),
        "models_readiness": pytest.approx(6.0),
    }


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

    context, message = local_llm_startup.load_installed_model("http://127.0.0.1:8080", "model-a")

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
def test_prepare_managed_local_llm_falls_back_to_the_bundled_runtime_when_geniex_fails(
    monkeypatch, tmp_path: Path, failure: str, fallback_reason: str | None
) -> None:
    unavailable: list[str | None] = []

    def fake_resolve(*_args, installed_unavailable=None, **_kwargs):
        unavailable.append(installed_unavailable)
        geniex = installed_unavailable is None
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
            installed_runtime=geniex,
            installed_command="geniex" if geniex else "llama",
            installed_model="org/model-GGUF:Q4_K_M" if geniex else None,
        )

    class FakeSidecar:
        def start(self, resolution):
            running = not resolution.installed_runtime
            return SimpleNamespace(running=running, degraded_reason=None, last_error=None if running else failure)

        def stop(self):
            return None

        def status(self):
            return None

    monkeypatch.setattr(local_llm_startup, "resolve_llm_serve_profile", fake_resolve)
    monkeypatch.setattr(local_llm_startup, "LocalLLMSidecarService", FakeSidecar)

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
