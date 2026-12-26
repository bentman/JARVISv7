from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

import pytest
from backend.app.services.secret_store import (
    SCHEMA_VERSION,
    SecretStore,
    SecretStoreError,
    SecretStoreLockedError,
)

_OWNER = "extension:mcp:example"


def _store(tmp_path, monkeypatch) -> SecretStore:
    monkeypatch.delenv("JARVIS_SECRET_STORE_KEY", raising=False)
    monkeypatch.delenv("JARVIS_SECRET_STORE_PREVIOUS_KEY", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text("KEEP=value\n", encoding="utf-8")
    return SecretStore(tmp_path / "operator.sqlite", env_path)


def _key(store: SecretStore) -> str:
    return store.env_path.read_text(encoding="utf-8").split("JARVIS_SECRET_STORE_KEY=", 1)[1].splitlines()[0]


def test_secret_storage_encrypts_replaces_deletes_and_rotates(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "first-plaintext-secret")
    assert b"first-plaintext-secret" not in store.db_path.read_bytes()
    assert store.has_secret(_OWNER, "bearer") is True

    with sqlite3.connect(store.db_path) as connection:
        first_nonce = connection.execute("SELECT nonce FROM operator_secret").fetchone()[0]
    store.write_secret(_OWNER, "bearer", "replacement-secret")
    with sqlite3.connect(store.db_path) as connection:
        second_nonce = connection.execute("SELECT nonce FROM operator_secret").fetchone()[0]
    assert first_nonce != second_nonce
    assert store.read_secret(_OWNER, "bearer") == "replacement-secret"

    old_key = _key(store)
    store.write_secret("service:huggingface", "token", "service-private-token")
    assert b"service-private-token" not in store.db_path.read_bytes()
    store.rotate_key()
    assert old_key != _key(store)
    assert store.read_secret(_OWNER, "bearer") == "replacement-secret"
    assert store.read_secret("service:huggingface", "token") == "service-private-token"
    assert "JARVIS_SECRET_STORE_PREVIOUS_KEY" not in store.env_path.read_text(encoding="utf-8")

    store.delete_secret(_OWNER, "bearer")
    assert store.read_secret(_OWNER, "bearer") is None
    assert store.has_secret(_OWNER, "bearer") is False

    with pytest.raises(SecretStoreError, match="owner"):
        store.write_secret("anything-else", "token", "value")


def test_secrets_lock_when_their_key_is_missing_or_wrong(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "secret")
    store.env_path.write_text("KEEP=value\n", encoding="utf-8")
    monkeypatch.delenv("JARVIS_SECRET_STORE_KEY", raising=False)

    with pytest.raises(SecretStoreLockedError, match="unavailable"):
        store.read_secret(_OWNER, "bearer")
    with pytest.raises(SecretStoreLockedError, match="unavailable"):
        store.write_secret(_OWNER, "bearer", "new-secret")

    wrong_key = base64.urlsafe_b64encode(b"x" * 32).decode("ascii")
    store.env_path.write_text(f"JARVIS_SECRET_STORE_KEY={wrong_key}\n", encoding="utf-8")
    with pytest.raises(SecretStoreLockedError, match="cannot decrypt"):
        store.read_secret(_OWNER, "bearer")


def test_rotation_rejects_process_environment_key_override(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "secret")
    override = base64.urlsafe_b64encode(b"x" * 32).decode("ascii")
    monkeypatch.setenv("JARVIS_SECRET_STORE_KEY", override)

    with pytest.raises(SecretStoreLockedError, match=r"outside \.env"):
        store.rotate_key()


def test_store_resumes_interrupted_rotation(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "survives-rotation")
    old_key = _key(store)
    new_key = base64.urlsafe_b64encode(b"n" * 32).decode("ascii")
    store.env_path.write_text(
        f"KEEP=value\nJARVIS_SECRET_STORE_KEY={new_key}\nJARVIS_SECRET_STORE_PREVIOUS_KEY={old_key}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("JARVIS_SECRET_STORE_KEY", raising=False)
    monkeypatch.delenv("JARVIS_SECRET_STORE_PREVIOUS_KEY", raising=False)

    recovered = SecretStore(store.db_path, store.env_path)

    assert recovered.read_secret(_OWNER, "bearer") == "survives-rotation"
    assert "JARVIS_SECRET_STORE_PREVIOUS_KEY" not in recovered.env_path.read_text(encoding="utf-8")


def test_store_refuses_rotation_recovery_with_process_key_override(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "secret")
    old_key = _key(store)
    new_key = base64.urlsafe_b64encode(b"n" * 32).decode("ascii")
    override = base64.urlsafe_b64encode(b"x" * 32).decode("ascii")
    store.env_path.write_text(
        f"JARVIS_SECRET_STORE_KEY={new_key}\nJARVIS_SECRET_STORE_PREVIOUS_KEY={old_key}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JARVIS_SECRET_STORE_KEY", override)

    with pytest.raises(SecretStoreLockedError, match="cannot resume"):
        SecretStore(store.db_path, store.env_path)


def _v1_database(db_path: Path) -> None:
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE operator_schema (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1), version INTEGER NOT NULL);
        INSERT INTO operator_schema(singleton, version) VALUES (1, 1);
        CREATE TABLE llm_provider_profile (
            profile_id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, kind TEXT NOT NULL,
            endpoint TEXT, model TEXT, context_window INTEGER NOT NULL, timeout_seconds REAL NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE operator_secret (
            owner_id TEXT NOT NULL, secret_name TEXT NOT NULL, nonce BLOB NOT NULL,
            ciphertext BLOB NOT NULL, key_version INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL,
            PRIMARY KEY(owner_id, secret_name),
            FOREIGN KEY(owner_id) REFERENCES llm_provider_profile(profile_id) ON DELETE CASCADE);
        CREATE TABLE llm_provider_selection (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1), primary_profile_id TEXT NOT NULL,
            local_fallback_profile_id TEXT, cloud_escalation_enabled INTEGER NOT NULL,
            cloud_profile_id TEXT, updated_at TEXT NOT NULL);
        """
    )
    connection.execute(
        "INSERT INTO llm_provider_profile VALUES "
        "('p1','Existing Cloud','openai','https://api.openai.com/v1','gpt-4',8192,30.0,'t','t')"
    )
    connection.execute("INSERT INTO operator_secret VALUES ('p1','api_key',X'00',X'11',1,'t')")
    connection.execute("INSERT INTO llm_provider_selection VALUES (1,'p1',NULL,0,NULL,'t')")
    connection.commit()
    connection.close()


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')")}


def test_opening_a_version_one_database_reaches_the_current_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "operator.sqlite"
    _v1_database(db_path)

    SecretStore(db_path=db_path, env_path=tmp_path / ".env")

    connection = sqlite3.connect(db_path)
    assert connection.execute("SELECT version FROM operator_schema WHERE singleton = 1").fetchone()[0] == SCHEMA_VERSION
    assert connection.execute("SELECT owner_id FROM operator_secret").fetchall() == []
    tables = _tables(connection)
    assert {"extension_overlay", "extension_event", "local_model_choice"} <= tables
    assert not {"llm_provider_profile", "llm_provider_selection"} & tables
    connection.close()


def test_removing_the_provider_tables_keeps_extension_and_service_secrets(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path, monkeypatch)
    store.write_secret(_OWNER, "bearer", "extension-token")
    store.write_secret("service:huggingface", "token", "service-token")
    store.choose_model("owner/model:Q4_K_M")
    with sqlite3.connect(store.db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE llm_provider_profile (profile_id TEXT PRIMARY KEY);
            CREATE TABLE llm_provider_selection (singleton INTEGER PRIMARY KEY, primary_profile_id TEXT);
            CREATE TRIGGER delete_provider_secrets AFTER DELETE ON llm_provider_profile
            BEGIN DELETE FROM operator_secret WHERE owner_id = OLD.profile_id; END;
            INSERT INTO llm_provider_profile VALUES ('p1');
            INSERT INTO operator_secret VALUES ('p1','api_key',X'00',X'11',1,'t');
            UPDATE operator_schema SET version = 5;
            """
        )

    migrated = SecretStore(store.db_path, store.env_path)

    assert migrated.read_secret(_OWNER, "bearer") == "extension-token"
    assert migrated.read_secret("service:huggingface", "token") == "service-token"
    assert migrated.has_secret("p1", "api_key") is False
    assert migrated.chosen_model() == "owner/model:Q4_K_M"
    with sqlite3.connect(store.db_path) as connection:
        assert not {"llm_provider_profile", "llm_provider_selection", "delete_provider_secrets"} & _tables(connection)


def test_a_newer_database_schema_is_refused_rather_than_downgraded(tmp_path: Path) -> None:
    db_path = tmp_path / "operator.sqlite"
    SecretStore(db_path=db_path, env_path=tmp_path / ".env")
    connection = sqlite3.connect(db_path)
    connection.execute("UPDATE operator_schema SET version = 99 WHERE singleton = 1")
    connection.commit()
    connection.close()

    with pytest.raises(SecretStoreError, match="unsupported operator database schema version 99"):
        SecretStore(db_path=db_path, env_path=tmp_path / ".env")
