from __future__ import annotations

from backend.app.actions.catalog import (
    MEMORY_RECORD_FORGET,
    OPERATOR_CONFIG_WRITE,
    SEARCH_PUBLIC_WEB,
    CapabilityObservation,
)
from backend.app.api.dependencies import get_capability_service
from backend.app.api.routes.actions import router
from backend.app.services.capability_service import CapabilityService
from fastapi import FastAPI
from fastapi.testclient import TestClient

READY = CapabilityObservation(
    search_providers=(("ddgs", True), ("searxng", True)),
    memory_service_present=True,
    operator_config_present=True,
    operator_config_keys=("USE_DDGS",),
)
FORGET = {
    "capability_id": MEMORY_RECORD_FORGET,
    "arguments": {"fact_id": "fact-1", "expected_revision": 1},
    "reason": "the model proposed forgetting a fact",
}


def _client(observation: CapabilityObservation = READY, **handlers) -> TestClient:
    service = CapabilityService(observe=lambda: observation, handlers=handlers)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_capability_service] = lambda: service
    return TestClient(app)


def _catalog(client: TestClient) -> dict[str, dict]:
    body = client.get("/actions/capabilities").json()
    assert body["problems"] == []
    return {item["capability_id"]: item for item in body["capabilities"]}


def test_the_catalog_says_what_is_available_and_what_needs_approval() -> None:
    capabilities = _catalog(_client())
    search = capabilities[SEARCH_PUBLIC_WEB]
    assert (search["availability"], search["approval_mode"]) == ("available", "turn_boundary")
    assert capabilities[OPERATOR_CONFIG_WRITE]["authorization_rule"] == "allow"
    assert capabilities[MEMORY_RECORD_FORGET]["authorization_rule"] == "requires_approval"

    disabled = _catalog(_client(CapabilityObservation()))[SEARCH_PUBLIC_WEB]
    assert disabled["availability"] == "disabled"
    assert "Enable DDGS, SearXNG, or Tavily" in disabled["unavailable_explanation"]


def test_an_action_runs_only_after_the_user_approves_it() -> None:
    calls: list[dict] = []
    client = _client(**{MEMORY_RECORD_FORGET: lambda args, op: calls.append(args) or {"ok": True}})  # type: ignore[func-returns-value]

    parked = client.post("/actions/propose", json={**FORGET, "proposed_by": "model"}).json()
    assert (parked["outcome"], parked["status"], parked["execution"]) == ("approval_required", "awaiting_approval", None)
    assert parked["reason"] and parked["approval_id"] and parked["expires_at"]
    [pending] = client.get("/actions/pending").json()["pending"]
    assert pending["proposal_id"] == parked["proposal_id"]
    assert calls == []

    decision = f"/actions/{parked['proposal_id']}/decision"
    approved = client.post(decision, json={"outcome": "approved"}).json()
    assert (approved["status"], approved["execution"]["result"]) == ("success", {"ok": True})
    assert client.post(decision, json={"outcome": "approved"}).status_code == 409
    assert client.get(f"/actions/{parked['proposal_id']}").json()["status"] == "success"

    second = client.post("/actions/propose", json=FORGET).json()["proposal_id"]
    denied = client.post(f"/actions/{second}/decision", json={"outcome": "denied", "reason": "not now"}).json()
    assert denied["status"] == "denied"
    third = client.post("/actions/propose", json=FORGET).json()["proposal_id"]
    assert client.post(f"/actions/{third}/cancel").json() == {"proposal_id": third, "cancelled": True}
    assert client.post(f"/actions/{third}/cancel").json()["cancelled"] is False
    assert len(calls) == 1
    assert client.get("/actions/pending").json()["pending"] == []

    assert len(client.get("/actions/audit", params={"limit": 2}).json()["records"]) == 2
    assert client.get("/actions/audit", params={"limit": 1000}).status_code == 422


def test_an_unknown_action_is_refused() -> None:
    client = _client()

    assert client.get("/actions/does-not-exist").status_code == 404
    assert client.post("/actions/propose", json={**FORGET, "capability_id": "no-such-thing"}).status_code == 404
