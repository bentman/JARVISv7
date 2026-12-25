from __future__ import annotations

from pathlib import Path

import pytest
from backend.app.api.dependencies import get_memory_service
from backend.app.api.routes.memory import router
from backend.app.memory.curation import LifecycleState
from backend.app.memory.semantic import SemanticMemory
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.memory_curation_service import MemoryCurationService
from backend.app.services.memory_service import MemoryService
from backend.tests.unit.memory.facts import remember
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def memory(tmp_path: Path) -> SemanticMemory:
    return SemanticMemory(tmp_path / "memory.sqlite")


@pytest.fixture
def client(memory: SemanticMemory, tmp_path: Path) -> TestClient:
    curation = MemoryCurationService(
        semantic_memory=memory,
        sessions_root=tmp_path / "sessions",
        turns_root=tmp_path / "turns",
        coordinator=LLMExecutionCoordinator(),
        session_is_active=lambda: False,
        processor=None,
    )
    service = MemoryService(semantic_memory=memory, curation_service=curation)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_memory_service] = lambda: service
    return TestClient(app)


def test_facts_are_searched_opened_and_reviewed(client: TestClient, memory: SemanticMemory) -> None:
    tea = remember(memory, "The user likes tea.", LifecycleState.PENDING_REVIEW)
    remember(memory, "The user has a boat.", LifecycleState.PENDING_REVIEW)
    old = remember(memory, "The user lives in Rome.")

    assert client.get("/memory").json()["returned_count"] == 3
    for query, found in (
        ({"query": "tea"}, [tea]), ({"state": "active"}, [old]),
        ({"limit": 1, "offset": 5}, []), ({"kind": "user_preference"}, []),
    ):
        assert [item["fact_id"] for item in client.get("/memory", params=query).json()["records"]] == found
    detail = client.get(f"/memory/{tea}", params={"evidence_limit": 1, "events_limit": 2}).json()
    assert detail["record"]["text"] == "The user likes tea."
    assert (detail["evidence_limit"], detail["events_limit"]) == (1, 2)

    confirmed = client.post(f"/memory/{tea}/confirm", json={"expected_revision": 1}).json()
    assert confirmed["lifecycle_state"] == "active"
    stale = client.post(f"/memory/{tea}/dispute", json={"expected_revision": 1})
    assert stale.status_code == 409
    assert stale.json()["detail"]["error"] == "conflict"
    assert stale.json()["detail"]["current_revision"] == confirmed["revision"]
    disputed = client.post(f"/memory/{tea}/dispute", json={"expected_revision": confirmed["revision"]}).json()
    assert disputed["lifecycle_state"] == "disputed"


def test_a_corrected_fact_replaces_the_old_one_and_can_be_forgotten(
    client: TestClient, memory: SemanticMemory
) -> None:
    fact_id = remember(memory, "The user lives in Chicago.")
    correction = {"expected_revision": 1, "replacement_text": "The user lives in Boston.", "replacement_value": "Boston"}

    # Only the wording can be corrected; the app decides what kind of fact it is and who said it.
    assert client.post(f"/memory/{fact_id}/correct", json={**correction, "kind": "project_fact"}).status_code == 422
    corrected = client.post(f"/memory/{fact_id}/correct", json=correction).json()
    replacement = corrected["replacement"]
    assert replacement["text"] == "The user lives in Boston."
    assert corrected["original"]["superseded_by_fact_id"] == replacement["fact_id"]

    path = f"/memory/{replacement['fact_id']}"
    assert client.delete(path).status_code == 422, "forgetting needs the revision the user was looking at"
    forgotten = client.delete(path, params={"expected_revision": replacement["revision"]}).json()
    assert forgotten["record"]["lifecycle_state"] == "forgotten"
    assert "erased by this operation" in forgotten["forgetting_scope"]


def test_automatic_memory_is_switched_and_its_last_result_shown_without_private_details(
    client: TestClient, memory: SemanticMemory
) -> None:
    policy = client.get("/memory/policy").json()
    change = {"automatic_curation_enabled": True, "expected_revision": policy["revision"]}
    enabled = client.put("/memory/policy", json=change).json()
    assert (policy["automatic_curation_enabled"], enabled["automatic_curation_enabled"]) == (False, True)
    assert client.put("/memory/policy", json=change).status_code == 409

    memory.enqueue_curation_job(
        session_id="session-1", artifact_ref="C:/private/source.json", policy_revision=enabled["revision"]
    )
    claimed = memory.claim_curation_job(worker_id="boot", boot_id="boot", max_attempts=3, lease_seconds=30)
    assert claimed.value is not None and claimed.value.claim_token is not None
    memory.complete_curation_job(
        session_id="session-1", lease_token=claimed.value.claim_token, boot_id="boot",
        reason="review_only_candidates_resolved", candidates_proposed=3, candidates_rejected=1, pending_review_created=2,
    )

    response = client.get("/memory/curation/status")
    result = response.json()["last_result"]
    assert (result["candidates_proposed"], result["candidates_rejected"], result["pending_review_created"]) == (3, 1, 2)
    assert response.json()["recent_jobs"][0]["result"] == result
    assert "private" not in response.text


def test_a_broken_memory_database_is_reported_without_its_path(client: TestClient, memory: SemanticMemory) -> None:
    memory._schema_ready = False
    memory.schema_error = "sqlite failed at C:/private/memory.sqlite"

    response = client.get("/memory")

    assert response.status_code == 503
    assert response.json()["detail"] == {"error": "unavailable", "message": "list memory is unavailable"}
