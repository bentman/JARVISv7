from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from backend.app.extensions.mcp import McpConnectionDefinition
from backend.app.extensions.mcp_oauth import (
    McpOAuthFlow,
    McpOAuthToken,
    config_from_definition,
    load_oauth_token,
    reconnect_message_from_challenge,
    resolve_oauth_bearer,
    save_oauth_token,
)
from backend.app.services.extension_runtime_service import ExtensionRuntimeService

RESOURCE = "https://mcp.example.test/mcp"
OAUTH: dict[str, Any] = {
    "authorization_url": "https://auth.example.test/authorize",
    "token_url": "https://auth.example.test/token",
    "client_id": "jarvis",
    "scopes": ["read", "write"],
}
PROCESS = {
    "subprocess": True, "argv_allowlist": ["/bin/echo"], "env_passthrough": ["API_TOKEN"], "working_root": "data",
}


class _SecretStore:
    """Stands in for the application's encrypted operator secret store."""

    def __init__(self) -> None:
        self.secrets: dict[tuple[str, str], str] = {}

    def write_secret(self, owner_id: str, secret_name: str, value: str) -> None:
        self.secrets[(owner_id, secret_name)] = value

    def read_secret(self, owner_id: str, secret_name: str) -> str | None:
        return self.secrets.get((owner_id, secret_name))


class _TokenServer:
    """Answers token requests in place of the authorization server, keeping what was sent."""

    def __init__(self, **reply: Any) -> None:
        self.reply = reply
        self.forms: list[dict[str, str]] = []

    def __call__(self, *, follow_redirects: bool, timeout: float) -> _TokenServer:
        assert follow_redirects is False
        assert timeout > 0
        return self

    def __enter__(self) -> _TokenServer:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def post(self, url: str, *, data: dict[str, str], headers: dict[str, str]) -> httpx.Response:
        assert url == OAUTH["token_url"]
        assert headers["Content-Type"] == "application/x-www-form-urlencoded"
        self.forms.append(dict(data))
        return httpx.Response(200, json=self.reply, request=httpx.Request("POST", url))


def _token(hours_left: float | None = 1.0, refresh_token: str | None = "refresh-1") -> McpOAuthToken:
    expires = None if hours_left is None else (datetime.now(UTC) + timedelta(hours=hours_left)).isoformat()
    return McpOAuthToken(access_token="access-1", refresh_token=refresh_token, expires_at=expires)


def test_signing_in_binds_the_token_to_this_app_and_this_server() -> None:
    flow = McpOAuthFlow(config_from_definition(OAUTH, resource_url=RESOURCE))
    url, state = flow.start_authorization()
    asked = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}

    assert url.startswith(f"{OAUTH['authorization_url']}?")
    assert (asked["client_id"], asked["scope"], asked["resource"]) == ("jarvis", "read write", RESOURCE)
    assert (asked["response_type"], asked["state"], asked["code_challenge_method"]) == ("code", state, "S256")

    server = _TokenServer(access_token="access-1", refresh_token="refresh-1", expires_in=3600)
    with patch("backend.app.extensions.mcp_oauth.httpx.Client", server):
        token = flow.exchange_code("code-1", state)
        with pytest.raises(ValueError, match="unknown or already used"):
            flow.exchange_code("code-1", state)

    [sent] = server.forms
    assert (sent["grant_type"], sent["code"], sent["resource"]) == ("authorization_code", "code-1", RESOURCE)
    assert sent["redirect_uri"] == asked["redirect_uri"]
    digest = hashlib.sha256(sent["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == asked["code_challenge"]
    assert (token.access_token, token.refresh_token, token.is_expired()) == ("access-1", "refresh-1", False)
    assert token.expires_at is not None


def test_a_sign_in_answered_by_another_issuer_is_refused() -> None:
    flow = McpOAuthFlow(config_from_definition({**OAUTH, "issuer": "https://auth.example.test"}))
    _, state = flow.start_authorization()

    with pytest.raises(ValueError, match="issuer does not match"):
        flow.exchange_code("code-1", state, "https://evil.example.test")

    _, state2 = flow.start_authorization()
    with pytest.raises(ValueError, match="issuer does not match"):
        flow.exchange_code("code-1", state2, None)


def test_oauth_hardening_rejects_bad_expiry_and_missing_access_token() -> None:
    assert McpOAuthToken(access_token="a", expires_at="not-a-date").is_expired() is True
    flow = McpOAuthFlow(config_from_definition(OAUTH, resource_url=RESOURCE))
    _, state = flow.start_authorization()
    with (
        patch("backend.app.extensions.mcp_oauth.httpx.Client", _TokenServer(token_type="Bearer")),
        pytest.raises(ValueError, match="missing access_token"),
    ):
        flow.exchange_code("code-1", state)


@pytest.mark.parametrize("hours_left", [1.0, None])
def test_a_current_token_is_used_as_it_is_and_only_by_its_own_connection(hours_left: float | None) -> None:
    store = _SecretStore()
    save_oauth_token(store, "conn", _token(hours_left))

    assert resolve_oauth_bearer(store, "conn", OAUTH) == "access-1"
    with pytest.raises(ValueError, match="not authorized"):
        resolve_oauth_bearer(store, "other", OAUTH)


def test_an_expired_token_is_refreshed_once_and_kept() -> None:
    store = _SecretStore()
    save_oauth_token(store, "conn", _token(-1.0))
    server = _TokenServer(access_token="access-2", refresh_token="refresh-2", expires_in=3600)

    with patch("backend.app.extensions.mcp_oauth.httpx.Client", server):
        for _ in range(2):
            assert resolve_oauth_bearer(store, "conn", OAUTH, resource_url=RESOURCE) == "access-2"

    assert server.forms == [{
        "grant_type": "refresh_token", "refresh_token": "refresh-1", "client_id": "jarvis", "resource": RESOURCE,
    }]
    kept = load_oauth_token(store, "conn")
    assert kept is not None and kept.refresh_token == "refresh-2"


def test_an_expired_token_that_cannot_refresh_asks_the_operator_to_reconnect() -> None:
    store = _SecretStore()
    save_oauth_token(store, "conn", _token(-1.0, refresh_token=None))

    with pytest.raises(ValueError, match="reconnect"):
        resolve_oauth_bearer(store, "conn", OAUTH)


@pytest.mark.parametrize("server_metadata", ["oauth-authorization-server", "openid-configuration"])
def test_sign_in_addresses_are_found_from_the_server_when_the_definition_omits_them(server_metadata: str) -> None:
    pages = {
        "https://mcp.example.test/.well-known/oauth-protected-resource/mcp": {
            "authorization_servers": ["https://auth.example.test"], "scopes_supported": ["read"],
        },
        f"https://auth.example.test/.well-known/{server_metadata}": {
            "authorization_endpoint": OAUTH["authorization_url"], "token_endpoint": OAUTH["token_url"],
        },
    }
    with patch("backend.app.extensions.mcp_oauth._fetch_json", side_effect=lambda url: pages[url]):
        config = config_from_definition({"client_id": "jarvis"}, resource_url=RESOURCE)

        assert (config.authorization_url, config.token_url) == (OAUTH["authorization_url"], OAUTH["token_url"])
        assert (config.scopes, config.resource, config.issuer) == (("read",), RESOURCE, "https://auth.example.test")

        pages[f"https://auth.example.test/.well-known/{server_metadata}"]["token_endpoint"] = "http://auth.example.test/token"
        with pytest.raises(ValueError, match="token_url must be a valid HTTPS URL"):
            config_from_definition({"client_id": "jarvis"}, resource_url=RESOURCE)

        pages["https://mcp.example.test/.well-known/oauth-protected-resource/mcp"] = {}
        with pytest.raises(ValueError, match="no authorization server"):
            config_from_definition({"client_id": "jarvis"}, resource_url=RESOURCE)


def test_a_missing_permission_names_the_scopes_to_reconnect_with() -> None:
    exc = RuntimeError("forbidden")
    exc.response = SimpleNamespace(  # type: ignore[attr-defined]
        headers={"www-authenticate": 'Bearer error="insufficient_scope", scope="read write"'}
    )

    assert reconnect_message_from_challenge(exc) == (
        "MCP authorization requires reconnecting this connection with scope(s): read write"
    )


@pytest.mark.parametrize(("change", "reason"), [
    ({"client_id": ""}, "client_id must be a non-empty string"),
    ({"token_url": "http://auth.example.test/token"}, "token_url must be a valid HTTPS URL"),
    ({"scopes": [""]}, "scopes must be a list of non-empty strings"),
    ({"redirect_port": 80}, "redirect_port must be an integer between 1024 and 65535"),
    ({"pkce": False}, "unsupported fields: pkce"),
])
def test_bad_sign_in_settings_are_refused_with_the_reason(change: dict[str, Any], reason: str) -> None:
    definition = {"transport": "streamable_http", "url": RESOURCE}

    assert McpConnectionDefinition.from_mapping("conn", {**definition, "oauth": OAUTH}).oauth == OAUTH
    with pytest.raises(ValueError, match=reason):
        McpConnectionDefinition.from_mapping("conn", {**definition, "oauth": {**OAUTH, **change}})


def test_a_connection_gets_its_stored_credential_or_the_reason_it_cannot() -> None:
    """The host resolves MCP credentials; a dropped secret must never look like success."""
    store = _SecretStore()
    store.write_secret("extension:mcp:conn", "API_TOKEN", "s3cret")
    save_oauth_token(store, "conn", _token())
    service = ExtensionRuntimeService.__new__(ExtensionRuntimeService)
    service.runs = SimpleNamespace(store=store)  # type: ignore[assignment]
    local = {"transport": "stdio", "command": ["/bin/echo"], "process": PROCESS, "credential_ref": "API_TOKEN"}

    def credentials(definition: dict[str, Any]) -> dict[str, str]:
        return service.mcp_credentials(McpConnectionDefinition.from_mapping("conn", definition), "conn")

    assert credentials(local) == {"API_TOKEN": "s3cret"}
    assert credentials({"transport": "streamable_http", "url": RESOURCE, "oauth": OAUTH}) == {
        "Authorization": "Bearer access-1"
    }
    with pytest.raises(ValueError, match="env_passthrough"):
        credentials({**local, "process": {**PROCESS, "env_passthrough": []}})
