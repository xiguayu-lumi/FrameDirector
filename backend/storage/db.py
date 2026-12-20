"""SQLite WAL connection and schema initialization."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1
_INITIALIZED_PATHS: set[Path] = set()
_SCHEMA_LOCK = threading.Lock()


def database_path(path: str | Path | None = None) -> Path:
    value = path or os.getenv("FRAMEDIRECTOR_DB", "data/framedirector.sqlite3")
    resolved = Path(value).expanduser()
    if not resolved.is_absolute():
        resolved = PROJECT_ROOT / resolved
    return resolved.resolve()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    target = database_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        target,
        timeout=30.0,
        isolation_level=None,
        check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        if str(journal_mode).lower() != "wal":
            connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        with _SCHEMA_LOCK:
            if target not in _INITIALIZED_PATHS:
                schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
                if schema_version > SCHEMA_VERSION:
                    raise RuntimeError(
                        f"Database schema {schema_version} is newer than supported "
                        f"schema {SCHEMA_VERSION}."
                    )
                connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
                if schema_version < SCHEMA_VERSION:
                    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                _INITIALIZED_PATHS.add(target)
    except Exception:
        connection.close()
        raise
    return connection


@contextmanager
def database(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


def initialize(path: str | Path | None = None) -> Path:
    target = database_path(path)
    now = datetime.now(timezone.utc).isoformat()
    with database(target) as connection:
        connection.execute(
            """
            INSERT INTO app_session (id, initialized_at, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO NOTHING
            """,
            (now, now),
        )
    if os.name != "nt":
        target.chmod(0o600)
    return target


def record_cost(
    *,
    request_id: str,
    provider: str,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    amount: str | None,
    currency: str | None,
    pricing_source: str,
    photo_id: str | None = None,
    trace_id: str | None = None,
    delta: int | None = None,
    matched: bool | None = None,
) -> bool:
    if pricing_source not in {"provider_receipt", "balance_delta", "unpriced"}:
        raise ValueError("Unsupported pricing source.")
    if pricing_source == "unpriced":
        amount = None
        currency = None
    elif amount is None or not currency:
        raise ValueError("A priced record requires a provider amount and currency.")
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO cost_records(
                request_id,provider,model,input_tokens,output_tokens,
                amount,currency,pricing_source,created_at,photo_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                request_id,
                provider,
                model,
                input_tokens,
                output_tokens,
                amount,
                currency,
                pricing_source,
                now,photo_id,
            ),
        )
        if cursor.rowcount and (trace_id or delta is not None):
            connection.execute("INSERT INTO cost_reconciliation VALUES(?,?,?,?)",(request_id,trace_id,delta,matched))
        connection.commit()
    return cursor.rowcount == 1


def _vault():
    from cryptography.fernet import Fernet
    path = database_path().with_suffix(".vault")
    if not path.exists():
        with path.open("xb") as f:
            if os.name!="nt":
                path.chmod(0o600)
            f.write(Fernet.generate_key())
    return Fernet(path.read_bytes())

def save_tokenpay_credentials(api_key: str, app_url: str, state=None) -> None:
    if not api_key.strip() or not app_url.strip():
        raise ValueError("api_key and app_url must be nonempty.")
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if state and not connection.execute("DELETE FROM oauth_pending WHERE state=? AND app_url=?",(state,app_url)).rowcount:
            raise ValueError("授权已被消费")
        api_key="vault:"+_vault().encrypt(api_key.encode()).decode()
        connection.execute(
            """
            INSERT INTO tokenpay_credentials (id, api_key, app_url, created_at, updated_at)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                api_key = excluded.api_key,
                app_url = excluded.app_url,
                updated_at = excluded.updated_at
            """,
            (api_key, app_url, now, now),
        )
        connection.commit()


def load_tokenpay_credentials() -> dict[str, str] | None:
    with database() as connection:
        row = connection.execute(
            "SELECT api_key, app_url,updated_at FROM tokenpay_credentials WHERE id = 1"
        ).fetchone()
    if not row:
        return None
    result=dict(row)
    if result["api_key"].startswith("vault:"):
        result["api_key"]=_vault().decrypt(result["api_key"][6:].encode()).decode()
    else:
        save_tokenpay_credentials(result["api_key"],result["app_url"])
    return result


def store_oauth_pending(
    state: str,
    verifier: str,
    app_url: str,
    expires_at: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute(
            """
            INSERT INTO oauth_pending (
                state, code_verifier, app_url, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (state, verifier, app_url, expires_at, now),
        )


def consume_oauth_pending(state: str, *, peek=False) -> dict[str, str] | None:
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT code_verifier, app_url, expires_at FROM oauth_pending WHERE state = ?",
            (state,),
        ).fetchone()
        if not peek:
            connection.execute("DELETE FROM oauth_pending WHERE state = ?", (state,))
        connection.commit()
    return dict(row) if row else None


def expire_oauth_pending(now: str | None = None) -> int:
    now = now or datetime.now(timezone.utc).isoformat()
    with database() as connection:
        return connection.execute(
            "DELETE FROM oauth_pending WHERE expires_at <= ?",
            (now,),
        ).rowcount


def create_retry_request(
    request_id: str,
    request_payload: dict[str, object],
    model: str,
    expires_at: str,
    last_error: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    payload_json = json.dumps(
        request_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    with database() as connection:
        connection.execute(
            """
            INSERT INTO llm_retry_requests (
                id, request_payload_json, model, status, last_error,
                expires_at, created_at, updated_at
            ) VALUES (?, ?, ?, 'PENDING_PAYMENT', ?, ?, ?, ?)
            """,
            (request_id, payload_json, model, last_error, expires_at, now, now),
        )


def claim_retry_request(request_id: str) -> dict[str, object] | None:
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM llm_retry_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if row is None or row["status"] != "PENDING_PAYMENT":
            connection.commit()
            return None
        if row["expires_at"] <= now:
            connection.execute(
                "UPDATE llm_retry_requests SET status = 'EXPIRED', request_payload_json='{}', updated_at = ? WHERE id = ?",
                (now, request_id),
            )
            connection.commit()
            return None
        connection.execute(
            """
            UPDATE llm_retry_requests
            SET status = 'RETRYING', attempts = attempts + 1, updated_at = ?
            WHERE id = ? AND status = 'PENDING_PAYMENT'
            """,
            (now, request_id),
        )
        connection.commit()
        result = dict(row)
        result["attempts"] = int(row["attempts"]) + 1
        result["status"] = "RETRYING"
    result["request_payload"] = json.loads(str(result.pop("request_payload_json")))
    return result


def load_retry_request(request_id: str) -> dict[str, object] | None:
    with database() as connection:
        row = connection.execute(
            "SELECT * FROM llm_retry_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
    if row is None:
        return None
    result: dict[str, object] = dict(row)
    result["request_payload"] = json.loads(
        str(result.pop("request_payload_json"))
    )
    return result


def update_retry_request(
    request_id: str,
    status: str,
    *,
    last_error: str | None = None,
) -> None:
    allowed = {"PENDING_PAYMENT", "COMPLETE", "FAILED", "EXPIRED"}
    if status not in allowed:
        raise ValueError(f"Unsupported retry status: {status}")
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute(
            """
            UPDATE llm_retry_requests
            SET status = ?, last_error = ?, updated_at = ?,
                request_payload_json = CASE WHEN ? IN ('COMPLETE','EXPIRED','FAILED') THEN '{}' ELSE request_payload_json END
            WHERE id = ?
            """,
            (status, last_error, now, status, request_id),
        )
