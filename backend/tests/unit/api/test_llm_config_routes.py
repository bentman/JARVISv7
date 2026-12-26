from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from backend.app.actions.catalog import CapabilityObservation
from backend.app.api.app import install_capability_error_handler
from backend.app.api.routes import llm_config
from backend.app.core.capabilities import HardwareProfile
from backend.app.core.paths import MODELS_DIR
from backend.app.models.catalog import ModelEntry
from backend.app.models.gguf import GgufDetails
from backend.app.models.library import LocalModel
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.services import model_library
from backend.app.services.capability_service import CapabilityService, build_capability_handlers
from backend.app.services.model_library import ModelLibrary
from backend.app.services.secret_store import SecretStore
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client(tmp_path, monkeypatch) -> tuple[TestClient, SecretStore]:
    monkeypatch.delenv("JARVIS_SECRET_STORE_KEY", raising=False)
    monkeypatch.delenv("JARVIS_SECRET_STORE_PREVIOUS_KEY", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text("KEEP=value\n", encoding="utf-8")
    store = SecretStore(tmp_path / "operator.sqlite", env_path)
    monkeypatch.setattr(llm_config, "SECRET_STORE_FACTORY", lambda: store)
    app = FastAPI()
    install_capability_error_handler(app)
    app.include_router(llm_config.router)
    return TestClient(app), store


def test_the_secret_store_key_is_rotated_on_request(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    store.write_secret("service:huggingface", "token", "kept-token")
    old = store.env_path.read_text(encoding="utf-8")

    rotated = client.post("/config/secrets/rotate")

    assert rotated.json() == {"rotated": True}
    assert store.env_path.read_text(encoding="utf-8") != old
    assert store.read_secret("service:huggingface", "token") == "kept-token"


def test_operator_chooses_a_local_model_and_its_settings(tmp_path, monkeypatch):
    client, store = _client(tmp_path, monkeypatch)
    entry = ModelEntry("llm", "org/Cached:Q4_K_M", {"source": {"repo_id": "org/Cached"}, "generation_defaults": {}})
    cached = LocalModel(
        entry=entry,
        title="Cached",
        quantization="Q4_K_M",
        size_bytes=3 * 1024**3,
        store="huggingface",
        details=GgufDetails(context_length=8192, sampling={"temperature": 0.3}),
        files=(MODELS_DIR / "llm" / "Cached.gguf",),
    )
    monkeypatch.setattr(model_library, "list_local_models", lambda: [cached])
    profile = HardwareProfile(os_name="windows", arch="amd64", memory_total_gb=32.0)
    monkeypatch.setattr("backend.app.hardware.profiler.run_profiler", lambda: SimpleNamespace(profile=profile))
    runtime = LlamaCppLLM(context_size=8192)
    loaded = SimpleNamespace(
        running=True, model_id="org/Cached:Q4_K_M", drafter_id=None, requested_drafter_id="org/D/d-dflash.gguf"
    )
    client.app.state.jarvis_state = SimpleNamespace(  # type: ignore[attr-defined]
        capability_service=CapabilityService(
            observe=lambda: CapabilityObservation(secret_store_present=True),
            handlers=build_capability_handlers(
                memory_service_provider=lambda: None, store_factory=lambda: store
            ),
        ),
        profile=profile,
        llm=runtime,
        local_llm_sidecar=SimpleNamespace(status=lambda: loaded),
    )

    refused = client.put("/config/llm/models/choice", json={"model_id": "org/Missing:Q8_0"})
    assert refused.status_code == 400
    assert "not on this computer" in refused.json()["detail"]["message"]
    chosen = client.put("/config/llm/models/choice", json={"model_id": "org/Cached:Q4_K_M"})
    assert chosen.json() == {"restart_required": False}

    path = "/config/llm/models/settings"
    live = client.put(path, json={"model_id": "org/Cached:Q4_K_M", "settings": {"temperature": 0.9}})
    assert live.json() == {"restart_required": False}
    # The server is already running this model, so the next reply uses the new value.
    assert runtime.generation_defaults["temperature"] == 0.9
    launch = client.put(path, json={"model_id": "org/Cached:Q4_K_M", "settings": {"context_size": 4096}})
    assert launch.json() == {"restart_required": True}
    too_big = client.put(path, json={"model_id": "org/Cached:Q4_K_M", "settings": {"context_size": 9000}})
    assert too_big.status_code == 400

    body = client.get("/config/llm/models").json()
    assert body["selected_model_id"] == body["loaded_model_id"] == "org/Cached:Q4_K_M"
    assert body["loaded_context"] == 8192
    shown = body["models"][0]
    assert shown["fit"] == "memory"
    assert shown["context_sizes"] == [4096, 6144, 8192]
    assert Path(shown["path"]) == MODELS_DIR / "llm" / "Cached.gguf"
    assert Path(shown["shown_path"]) == Path("models/llm/Cached.gguf")
    assert shown["settings"]["temperature"] == 0.3
    assert shown["setting_sources"] == {"max_tokens": "default", "temperature": "file", "context_size": "you"}
    assert shown["overrides"] == {"context_size": 4096}

    # Without a GPU to hold it, no drafter is offered.
    drafters = f"{path.removesuffix('settings')}drafters?model_id=org/Cached:Q4_K_M"
    assert client.get(drafters).json()["choices"] == []
    monkeypatch.setattr(ModelLibrary, "uses_drafters", staticmethod(lambda _profile: True))
    monkeypatch.setattr(ModelLibrary, "_memory", lambda *_args: None)
    monkeypatch.setattr(llm_config, "ModelHub", lambda _store: SimpleNamespace(drafters=lambda _model: []))
    offered = client.get(drafters).json()
    assert [(choice["drafter_id"], choice["active"]) for choice in offered["choices"]] == [("none", True)]
    # The server was started for a drafter that is no longer the choice.
    assert offered["restart_required"] is True
