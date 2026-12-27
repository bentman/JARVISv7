"""The operator database: encrypted secrets, extension records and local model choices."""

from __future__ import annotations

import base64
import json
import os
import secrets
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.app.core.paths import DATA_DIR, REPO_ROOT
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SECRET_KEY_NAME = "JARVIS_SECRET_STORE_KEY"
PREVIOUS_SECRET_KEY_NAME = "JARVIS_SECRET_STORE_PREVIOUS_KEY"
SCHEMA_VERSION = 6
SECRET_OWNER_PREFIXES = ("extension:", "service:")


class SecretStoreError(ValueError):
    pass


class SecretStoreLockedError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


_VERSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_schema (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    version INTEGER NOT NULL
);
"""

_SECRET_SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_secret (
    owner_id TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    key_version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(owner_id, secret_name)
);
"""

_EXTENSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS extension_overlay (
    extension_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('enabled', 'disabled', 'retired')),
    trust TEXT,
    reason TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS extension_event (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    extension_id TEXT NOT NULL,
    prior_state TEXT,
    resulting_state TEXT NOT NULL,
    reason TEXT,
    occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS extension_event_by_extension
    ON extension_event(extension_id, occurred_at);
"""

_EXTENSION_RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS extension_run (
    run_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
"""

# Version 2 databases tie each secret to a provider profile; rebuild the table without that key.
_SECRET_OWNER_MIGRATION = (
    """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS shared_operator_secret (
    owner_id TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    key_version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(owner_id, secret_name)
);
INSERT OR IGNORE INTO shared_operator_secret SELECT * FROM operator_secret;
DROP TABLE operator_secret;
ALTER TABLE shared_operator_secret RENAME TO operator_secret;
"""
    + _EXTENSION_RUN_SCHEMA
)

_MCP_SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_discovery_snapshot (
    extension_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    discovered_at TEXT NOT NULL
);
"""

_MODEL_LIBRARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS local_model_choice (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    model_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_model_settings (
    model_id TEXT PRIMARY KEY,
    settings TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_PROVIDER_REMOVAL_MIGRATION = """
DELETE FROM operator_secret WHERE owner_id NOT LIKE 'extension:%' AND owner_id NOT LIKE 'service:%';
DROP TABLE IF EXISTS llm_provider_selection;
DROP TABLE IF EXISTS llm_provider_profile;
"""

_SCHEMA = (
    _VERSION_SCHEMA
    + _SECRET_SCHEMA
    + _EXTENSION_SCHEMA
    + _EXTENSION_RUN_SCHEMA
    + _MCP_SNAPSHOT_SCHEMA
    + _MODEL_LIBRARY_SCHEMA
)

_MIGRATIONS: dict[int, str] = {
    1: _EXTENSION_SCHEMA,
    2: _SECRET_OWNER_MIGRATION,
    3: _MCP_SNAPSHOT_SCHEMA,
    4: _MODEL_LIBRARY_SCHEMA,
    5: _PROVIDER_REMOVAL_MIGRATION,
}


class SecretStore:
    def __init__(self, db_path: Path | None = None, env_path: Path | None = None) -> None:
        self.db_path = db_path or DATA_DIR / "operator.sqlite"
        self.env_path = env_path or REPO_ROOT / ".env"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._resume_rotation()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _init_schema(self) -> None:
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'operator_schema'"
            ).fetchone()
            if existing is not None:
                version = connection.execute("SELECT version FROM operator_schema WHERE singleton = 1").fetchone()
                if version is not None:
                    self._migrate(connection, int(version[0]))
                    return
            connection.executescript(_SCHEMA)
            connection.execute("INSERT OR REPLACE INTO operator_schema VALUES (1, ?)", (SCHEMA_VERSION,))

    def _migrate(self, connection: sqlite3.Connection, version: int) -> None:
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise SecretStoreError(f"unsupported operator database schema version {version}")
        # Every step is idempotent DDL, so a crash between the script and the version bump
        # simply re-runs the step on the next open rather than leaving a half-migrated file.
        while version < SCHEMA_VERSION:
            script = _MIGRATIONS.get(version)
            if script is None:
                raise SecretStoreError(
                    f"no migration path from operator database schema version {version}"
                )
            connection.executescript(script)
            version += 1
            connection.execute(
                "UPDATE operator_schema SET version = ? WHERE singleton = 1", (version,)
            )

    def chosen_model(self) -> str | None:
        """The local model the operator picked, or None for this host's standard one."""
        with self._connect() as connection:
            row = connection.execute("SELECT model_id FROM local_model_choice WHERE singleton = 1").fetchone()
        return str(row["model_id"]) if row else None

    def choose_model(self, model_id: str | None) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM local_model_choice")
            if model_id is not None:
                connection.execute("INSERT INTO local_model_choice VALUES (1, ?, ?)", (model_id, _now()))

    def model_settings(self, model_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT settings FROM local_model_settings WHERE model_id = ?", (model_id,)
            ).fetchone()
        return dict(json.loads(row["settings"])) if row else {}

    def save_model_settings(self, model_id: str, settings: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM local_model_settings WHERE model_id = ?", (model_id,))
            if settings:
                connection.execute(
                    "INSERT INTO local_model_settings VALUES (?, ?, ?)",
                    (model_id, json.dumps(settings, sort_keys=True), _now()),
                )

    def write_secret(self, owner_id: str, secret_name: str, value: str) -> None:
        if not value:
            raise SecretStoreError("secret value cannot be empty")
        if not owner_id.startswith(SECRET_OWNER_PREFIXES):
            raise SecretStoreError("secret owner is not an extension or a service")
        key = self._master_key(generate=True)
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), self._aad(owner_id, secret_name))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO operator_secret(owner_id, secret_name, nonce, ciphertext, key_version, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(owner_id, secret_name) DO UPDATE SET
                    nonce = excluded.nonce,
                    ciphertext = excluded.ciphertext,
                    key_version = excluded.key_version,
                    updated_at = excluded.updated_at
                """,
                (owner_id, secret_name, nonce, ciphertext, _now()),
            )

    def has_secret(self, owner_id: str, secret_name: str) -> bool:
        with self._connect() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM operator_secret WHERE owner_id = ? AND secret_name = ?", (owner_id, secret_name)
                ).fetchone()
                is not None
            )

    def read_secret(self, owner_id: str, secret_name: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT nonce, ciphertext FROM operator_secret WHERE owner_id = ? AND secret_name = ?",
                (owner_id, secret_name),
            ).fetchone()
        if row is None:
            return None
        keys = self._available_keys()
        if not keys:
            raise SecretStoreLockedError("secret store key is unavailable")
        for key in keys:
            try:
                plaintext = AESGCM(key).decrypt(row["nonce"], row["ciphertext"], self._aad(owner_id, secret_name))
                return plaintext.decode("utf-8")
            except InvalidTag:
                continue
        raise SecretStoreLockedError("secret store key cannot decrypt stored credentials")

    def delete_secret(self, owner_id: str, secret_name: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM operator_secret WHERE owner_id = ? AND secret_name = ?",
                (owner_id, secret_name),
            )

    def rotate_key(self) -> None:
        file_encoded = self._env_value(SECRET_KEY_NAME)
        current_encoded = os.getenv(SECRET_KEY_NAME) or file_encoded
        if not current_encoded:
            if self._secret_count():
                raise SecretStoreLockedError("secret store key is unavailable")
            self._master_key(generate=True)
            return
        if file_encoded != current_encoded:
            raise SecretStoreLockedError("secret store key is supplied outside .env and cannot be rotated automatically")
        current = self._decode_key(current_encoded)
        replacement = self._encode_key(secrets.token_bytes(32))
        self._write_env_values({SECRET_KEY_NAME: replacement, PREVIOUS_SECRET_KEY_NAME: current_encoded})
        os.environ[SECRET_KEY_NAME] = replacement
        os.environ[PREVIOUS_SECRET_KEY_NAME] = current_encoded
        replacement_key = self._decode_key(replacement)
        with self._connect() as connection:
            rows = connection.execute("SELECT owner_id, secret_name, nonce, ciphertext FROM operator_secret").fetchall()
            for row in rows:
                plaintext = AESGCM(current).decrypt(
                    row["nonce"], row["ciphertext"], self._aad(row["owner_id"], row["secret_name"])
                )
                nonce = secrets.token_bytes(12)
                ciphertext = AESGCM(replacement_key).encrypt(
                    nonce, plaintext, self._aad(row["owner_id"], row["secret_name"])
                )
                connection.execute(
                    "UPDATE operator_secret SET nonce = ?, ciphertext = ?, key_version = key_version + 1, updated_at = ? WHERE owner_id = ? AND secret_name = ?",
                    (nonce, ciphertext, _now(), row["owner_id"], row["secret_name"]),
                )
            self._verify_rows(connection, replacement_key)
        self._write_env_values({PREVIOUS_SECRET_KEY_NAME: None})
        os.environ.pop(PREVIOUS_SECRET_KEY_NAME, None)

    def _resume_rotation(self) -> None:
        file_previous = self._env_value(PREVIOUS_SECRET_KEY_NAME)
        file_current = self._env_value(SECRET_KEY_NAME)
        process_current = os.getenv(SECRET_KEY_NAME)
        previous_encoded = file_previous or os.getenv(PREVIOUS_SECRET_KEY_NAME)
        current_encoded = file_current or process_current
        if not previous_encoded or not current_encoded:
            return
        if file_current and process_current and file_current != process_current:
            raise SecretStoreLockedError(
                "secret store key is supplied outside .env and interrupted rotation cannot resume automatically"
            )
        if not self._secret_count():
            if file_previous:
                self._write_env_values({PREVIOUS_SECRET_KEY_NAME: None})
            os.environ.pop(PREVIOUS_SECRET_KEY_NAME, None)
            return
        current = self._decode_key(current_encoded)
        previous = self._decode_key(previous_encoded)
        with self._connect() as connection:
            rows = connection.execute("SELECT owner_id, secret_name, nonce, ciphertext FROM operator_secret").fetchall()
            pending: list[tuple[bytes, bytes, str, str]] = []
            for row in rows:
                aad = self._aad(row["owner_id"], row["secret_name"])
                try:
                    AESGCM(current).decrypt(row["nonce"], row["ciphertext"], aad)
                    continue
                except InvalidTag:
                    plaintext = AESGCM(previous).decrypt(row["nonce"], row["ciphertext"], aad)
                    nonce = secrets.token_bytes(12)
                    ciphertext = AESGCM(current).encrypt(nonce, plaintext, aad)
                    pending.append((nonce, ciphertext, row["owner_id"], row["secret_name"]))
            for nonce, ciphertext, owner_id, secret_name in pending:
                connection.execute(
                    "UPDATE operator_secret SET nonce = ?, ciphertext = ?, key_version = key_version + 1, updated_at = ? WHERE owner_id = ? AND secret_name = ?",
                    (nonce, ciphertext, _now(), owner_id, secret_name),
                )
            self._verify_rows(connection, current)
        if self._env_value(PREVIOUS_SECRET_KEY_NAME):
            self._write_env_values({PREVIOUS_SECRET_KEY_NAME: None})
        os.environ.pop(PREVIOUS_SECRET_KEY_NAME, None)

    def _master_key(self, *, generate: bool) -> bytes:
        encoded = os.getenv(SECRET_KEY_NAME) or self._env_value(SECRET_KEY_NAME)
        if encoded:
            return self._decode_key(encoded)
        if self._secret_count():
            raise SecretStoreLockedError("secret store key is unavailable")
        if not generate:
            raise SecretStoreLockedError("secret store key is unavailable")
        encoded = self._encode_key(secrets.token_bytes(32))
        self._write_env_values({SECRET_KEY_NAME: encoded})
        os.environ[SECRET_KEY_NAME] = encoded
        return self._decode_key(encoded)

    def _available_keys(self) -> list[bytes]:
        values = [
            os.getenv(SECRET_KEY_NAME) or self._env_value(SECRET_KEY_NAME),
            os.getenv(PREVIOUS_SECRET_KEY_NAME) or self._env_value(PREVIOUS_SECRET_KEY_NAME),
        ]
        return [self._decode_key(value) for value in values if value]

    @staticmethod
    def _encode_key(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii")

    @staticmethod
    def _decode_key(value: str) -> bytes:
        try:
            decoded = base64.urlsafe_b64decode(value.encode("ascii"))
        except Exception as exc:
            raise SecretStoreLockedError("secret store key is invalid") from exc
        if len(decoded) != 32:
            raise SecretStoreLockedError("secret store key must decode to 32 bytes")
        return decoded

    @staticmethod
    def _aad(owner_id: str, secret_name: str) -> bytes:
        # Encryption identity remains stable across database-only migrations.
        return f"jarvisv7:2:{owner_id}:{secret_name}".encode()

    def _secret_count(self) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM operator_secret").fetchone()[0])

    def _verify_rows(self, connection: sqlite3.Connection, key: bytes) -> None:
        rows = connection.execute(
            "SELECT owner_id, secret_name, nonce, ciphertext FROM operator_secret"
        ).fetchall()
        for row in rows:
            AESGCM(key).decrypt(
                row["nonce"],
                row["ciphertext"],
                self._aad(row["owner_id"], row["secret_name"]),
            )

    def _env_value(self, name: str) -> str | None:
        if not self.env_path.is_file():
            return None
        for line in self.env_path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == name:
                return value.strip() or None
        return None

    def _write_env_values(self, updates: dict[str, str | None]) -> None:
        if not self.env_path.is_file():
            raise SecretStoreLockedError(".env is required before credentials can be stored")
        lines = self.env_path.read_text(encoding="utf-8").splitlines(keepends=True)
        remaining = dict(updates)
        rendered: list[str] = []
        for line in lines:
            if "=" not in line or line.lstrip().startswith("#"):
                rendered.append(line)
                continue
            key = line.split("=", 1)[0].strip()
            if key not in remaining:
                rendered.append(line)
                continue
            value = remaining.pop(key)
            if value is not None:
                newline = "\r\n" if line.endswith("\r\n") else "\n"
                rendered.append(f"{key}={value}{newline}")
        for key, value in remaining.items():
            if value is not None:
                if rendered and not rendered[-1].endswith(("\n", "\r")):
                    rendered[-1] += "\n"
                rendered.append(f"{key}={value}\n")
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".env.", dir=self.env_path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                handle.writelines(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.env_path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
