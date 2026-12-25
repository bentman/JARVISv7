from __future__ import annotations

from pathlib import Path

import pytest
from backend.app.api.dependencies import get_extension_service
from backend.app.api.routes.extensions import router
from backend.app.extensions.catalog import ExtensionObservation
from backend.app.extensions.discovery import definition_fingerprint, parse_definition_manifest
from backend.app.extensions.prompts import list_prompt_templates_with_errors
from backend.app.extensions.skills import list_skills_with_errors
from backend.app.extensions.store import ExtensionOverlayStore
from backend.app.services.extension_service import ExtensionService
from fastapi import FastAPI
from fastapi.testclient import TestClient

WEATHER = (
    "id: weather\nname: Weather\nversion: '1'\ndefinition:\n"
    "  transport: streamable_http\n  url: https://weather.example.test/mcp\n"
)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """The routes over a folder with one skill, one broken prompt, and one MCP server."""
    files = {
        "extensions/skills/notes/SKILL.md":
            "---\nname: Notes\ndescription: d\nversion: '2'\nrequested_tools: [search-public-web]\n---\nThe body.",
        "prompts/broken.yaml":
            "prompt_id: broken\nversion: '1'\ntitle: B\ndescription: d\nauthority: application\nbody: x\n",
        "extensions/mcp/weather.yaml": WEATHER,
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    prompts = list_prompt_templates_with_errors(tmp_path)
    observed = ExtensionObservation(
        prompts=tuple(prompts.templates),
        prompt_errors=tuple(prompts.errors),
        skills=tuple(list_skills_with_errors(tmp_path).skills),
        search_providers=(("ddgs", True), ("searxng", False)),
        definitions=(_weather(),),
    )
    service = ExtensionService(
        observe=lambda: observed,
        store=ExtensionOverlayStore(db_path=tmp_path / "operator.sqlite"),
        config_dir=tmp_path / "config",
        data_dir=tmp_path,
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_extension_service] = lambda: service
    return TestClient(app)


def _weather():
    return parse_definition_manifest(
        "mcp", WEATHER, "data/extensions/mcp/weather.yaml", "data/extensions", "operator"
    )


def test_the_catalog_says_what_each_extension_is_and_why_one_is_off(client: TestClient) -> None:
    listing = client.get("/extensions")
    assert listing.json()["families"] == {"mcp": 1, "search_provider": 2, "skill": 1}
    shown = {item["extension_id"]: item for item in listing.json()["extensions"]}
    assert (shown["skill:notes"]["trust"], shown["skill:notes"]["version"]) == ("external", "2")
    assert "The body." not in listing.text

    [error] = client.get("/extensions/errors").json()["errors"]
    assert error["family"] == "prompt" and "authority must be one of" in error["reason"]
    searxng = client.get("/extensions/search_provider:searxng").json()
    assert searxng["state"] == "disabled"
    assert "Enable DDGS, SearXNG, or Tavily" in searxng["unavailable_explanation"]
    assert client.get("/extensions/skill:nope").status_code == 404

    assert client.get("/extensions/skill:notes/body").json()["body"].strip() == "The body."
    assert client.get("/extensions/search_provider:ddgs/body").status_code == 404


def test_the_users_own_definition_is_readable_for_editing(client: TestClient) -> None:
    assert client.get("/extensions/mcp:weather").json()["definition_available"] is True

    assert client.get("/extensions/mcp:weather/definition").json() == {
        "extension_id": "mcp:weather", "family": "mcp", "local_id": "weather",
        "name": "Weather", "version": "1", "enabled": True, "dependencies": [], "metadata": {},
        "definition": {"transport": "streamable_http", "url": "https://weather.example.test/mcp"},
        "fingerprint": definition_fingerprint(_weather()),
    }


def test_an_extension_is_switched_off_and_a_stale_change_is_refused(client: TestClient) -> None:
    path = "/extensions/skill:notes/state"

    first = client.post(path, json={"state": "disabled", "reason": "not vetted"}).json()
    assert (first["state"], first["revision"]) == ("disabled", 1)
    assert client.get("/extensions/skill:notes").json()["state"] == "disabled"

    stale = client.post(path, json={"state": "enabled", "expected_revision": 99})
    assert stale.status_code == 409
    assert stale.json()["detail"]["current_revision"] == 1
    assert client.post(path, json={"state": "banished"}).status_code == 422
