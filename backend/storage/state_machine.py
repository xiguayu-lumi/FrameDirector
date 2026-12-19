"""Transactional photo lifecycle transitions and append-only event history."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .db import database


class PhotoState(str, Enum):
    RECEIVED = "RECEIVED"
    STABLE = "STABLE"
    NORMALIZED = "NORMALIZED"
    FAST_SCORED = "FAST_SCORED"
    GROUPED = "GROUPED"
    VLM_SCORED = "VLM_SCORED"
    KEEP = "KEEP"
    RESCUE = "RESCUE"
    REJECT = "REJECT"
    UNKNOWN = "UNKNOWN"
    RESCUED = "RESCUED"
    CRITIC_PASS = "CRITIC_PASS"
    CRITIC_FAIL = "CRITIC_FAIL"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class Classification(str, Enum):
    KEEP = "KEEP"
    RESCUE = "RESCUE"
    RESHOOT = "RESHOOT"
    REJECT = "REJECT"
    AGENDA_OUT = "AGENDA_OUT"
    OFF_TOPIC = "OFF_TOPIC"
    UNKNOWN = "UNKNOWN"


class InvalidTransition(ValueError):
    pass


class PhotoNotFound(LookupError):
    pass


TRANSITIONS: dict[PhotoState, frozenset[PhotoState]] = {
    PhotoState.RECEIVED: frozenset({PhotoState.STABLE}),
    PhotoState.STABLE: frozenset({PhotoState.NORMALIZED}),
    PhotoState.NORMALIZED: frozenset({PhotoState.FAST_SCORED}),
    PhotoState.FAST_SCORED: frozenset({PhotoState.GROUPED}),
    PhotoState.GROUPED: frozenset({PhotoState.VLM_SCORED}),
    PhotoState.VLM_SCORED: frozenset(
        {PhotoState.KEEP, PhotoState.RESCUE, PhotoState.REJECT, PhotoState.UNKNOWN}
    ),
    PhotoState.KEEP: frozenset({PhotoState.PENDING_REVIEW}),
    PhotoState.RESCUE: frozenset({PhotoState.RESCUED}),
    PhotoState.RESCUED: frozenset(
        {PhotoState.CRITIC_PASS, PhotoState.CRITIC_FAIL}
    ),
    PhotoState.CRITIC_PASS: frozenset({PhotoState.PENDING_REVIEW}),
    PhotoState.CRITIC_FAIL: frozenset({PhotoState.REJECT}),
    PhotoState.UNKNOWN: frozenset({PhotoState.PENDING_REVIEW, PhotoState.REJECT}),
    PhotoState.PENDING_REVIEW: frozenset(
        {PhotoState.APPROVED, PhotoState.REJECT}
    ),
    PhotoState.APPROVED: frozenset({PhotoState.PUBLISHED, PhotoState.REJECT}),
    PhotoState.REJECT: frozenset(),
    PhotoState.PUBLISHED: frozenset(),
    PhotoState.FAILED: frozenset({PhotoState.RECEIVED}),
}

CLASSIFICATION_FOR_STATE = {
    PhotoState.KEEP: Classification.KEEP.value,
    PhotoState.RESCUE: Classification.RESCUE.value,
    PhotoState.REJECT: Classification.REJECT.value,
    PhotoState.UNKNOWN: Classification.UNKNOWN.value,
}
PRIVATE_EVENT_KEYS = {
    "api_key",
    "access_token",
    "refresh_token",
    "code_verifier",
    "authorization",
    "secret",
    "raw_response",
    "provider_response",
    "response_body",
    "model_response",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sanitize_event_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: sanitize_event_payload(item)
            for key, item in value.items()
            if str(key).casefold().replace("-", "_") not in PRIVATE_EVENT_KEYS
        }
    if isinstance(value, list):
        return [sanitize_event_payload(item) for item in value]
    return value


def record_received(
    sha1: str,
    source_path: str,
    *,
    photo_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Create RECEIVED photo once; duplicate SHA-1 attempts only append an event."""
    if len(sha1) != 40 or any(char not in "0123456789abcdefABCDEF" for char in sha1):
        raise ValueError("sha1 must contain exactly 40 hexadecimal characters.")
    photo_id = photo_id or str(uuid.uuid4())
    now = utc_now()
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id, state FROM photos WHERE sha1 = ?",
            (sha1,),
        ).fetchone()
        if existing:
            connection.execute(
                """
                INSERT INTO events (
                    photo_id, event_type, from_state, to_state, actor, reason,
                    payload_json, created_at
                ) VALUES (?, 'photo.duplicate_ignored', ?, ?, 'ingest', 'sha1_duplicate', ?, ?)
                """,
                (
                    existing["id"],
                    existing["state"],
                    existing["state"],
                    _json({"attempted_path": source_path, "sha1": sha1}),
                    now,
                ),
            )
            connection.commit()
            return str(existing["id"]), False

        connection.execute(
            """
            INSERT INTO photos (
                id, sha1, source_path, state, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, 'RECEIVED', ?, ?, ?)
            """,
            (photo_id, sha1, source_path, _json(metadata or {}), now, now),
        )
        connection.execute(
            """
            INSERT INTO events (
                photo_id, event_type, from_state, to_state, actor, payload_json, created_at
            ) VALUES (?, 'photo.received', NULL, 'RECEIVED', 'ingest', ?, ?)
            """,
            (
                photo_id,
                _json(sanitize_event_payload({"sha1": sha1, "source_path": source_path})),
                now,
            ),
        )
        connection.commit()
    return photo_id, True


def transition_photo(
    photo_id: str,
    target: PhotoState | str,
    *,
    expected_state: PhotoState | str,
    actor: str = "system",
    reason: str | None = None,
    payload: dict[str, Any] | None = None,
    classification: Classification | str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Apply one checked transition and its event log entry atomically."""
    try:
        target_state = PhotoState(target)
        expected = PhotoState(expected_state)
    except ValueError as exc:
        raise InvalidTransition(f"Unknown photo state: {exc}") from exc
    if target_state == PhotoState.FAILED and not (reason and reason.strip()):
        raise InvalidTransition("FAILED transitions require a nonempty reason.")
    try:
        selected_classification = (
            Classification(classification).value if classification is not None else None
        )
    except ValueError as exc:
        raise InvalidTransition(f"Unknown classification: {classification}") from exc
    allowed_classifications = {
        PhotoState.KEEP: {Classification.KEEP.value},
        PhotoState.RESCUE: {Classification.RESCUE.value},
        PhotoState.REJECT: {
            Classification.REJECT.value,
            Classification.RESHOOT.value,
            Classification.OFF_TOPIC.value,
        },
        PhotoState.UNKNOWN: {
            Classification.UNKNOWN.value,
            Classification.AGENDA_OUT.value,
            Classification.OFF_TOPIC.value,
            Classification.RESHOOT.value,
        },
    }
    if (
        selected_classification is not None
        and target_state in allowed_classifications
        and selected_classification not in allowed_classifications[target_state]
    ):
        raise InvalidTransition(
            f"{selected_classification} is not valid for lifecycle state {target_state.value}."
        )
    if target_state != PhotoState.FAILED and target_state not in TRANSITIONS[expected]:
        raise InvalidTransition(f"{expected.value} cannot transition to {target_state.value}.")

    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if idempotency_key:
            prior = connection.execute(
                "SELECT photo_id FROM events WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if prior:
                if prior["photo_id"] != photo_id:
                    raise InvalidTransition("Idempotency key was already used for another photo.")
                row = connection.execute(
                    "SELECT * FROM photos WHERE id = ?",
                    (photo_id,),
                ).fetchone()
                connection.commit()
                if row is None:
                    raise PhotoNotFound(photo_id)
                return dict(row)

        row = connection.execute(
            "SELECT state, version, classification FROM photos WHERE id = ?",
            (photo_id,),
        ).fetchone()
        if row is None:
            raise PhotoNotFound(photo_id)
        current = PhotoState(row["state"])
        if current != expected:
            raise InvalidTransition(
                f"Expected {expected.value}, current state is {current.value}."
            )
        if target_state != PhotoState.FAILED and target_state not in TRANSITIONS[current]:
            raise InvalidTransition(f"{current.value} cannot transition to {target_state.value}.")
        if (
            target_state == PhotoState.PUBLISHED
            and row["classification"] in {
                Classification.OFF_TOPIC.value,
                Classification.REJECT.value,
            }
        ):
            raise InvalidTransition(
                f"Classification {row['classification']} is not publishable."
            )

        classification_value = selected_classification or CLASSIFICATION_FOR_STATE.get(target_state)
        now = utc_now()
        changed = connection.execute(
            """
            UPDATE photos
            SET state = ?,
                classification = CASE
                    WHEN ? = 'RECEIVED' THEN NULL
                    ELSE COALESCE(?, classification)
                END,
                failure_reason = ?,
                version = version + 1,
                updated_at = ?
            WHERE id = ? AND state = ? AND version = ?
            """,
            (
                target_state.value,
                target_state.value,
                classification_value,
                reason if target_state == PhotoState.FAILED else None,
                now,
                photo_id,
                expected.value,
                row["version"],
            ),
        ).rowcount
        if changed != 1:
            raise InvalidTransition("Photo state changed concurrently; reload before retrying.")
        event_payload = sanitize_event_payload(dict(payload or {}))
        if classification_value:
            event_payload.setdefault("classification", classification_value)
        connection.execute(
            """
            INSERT INTO events (
                photo_id, event_type, from_state, to_state, actor, reason,
                payload_json, idempotency_key, created_at
            ) VALUES (?, 'photo.state_changed', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                photo_id,
                current.value,
                target_state.value,
                actor,
                reason,
                _json(event_payload),
                idempotency_key,
                now,
            ),
        )
        updated = connection.execute(
            "SELECT * FROM photos WHERE id = ?",
            (photo_id,),
        ).fetchone()
        connection.commit()
    return dict(updated)


def list_events(*, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    if after_id < 0 or not 1 <= limit <= 1000:
        raise ValueError("after_id must be nonnegative and limit must be from 1 to 1000.")
    with database() as connection:
        rows = connection.execute(
            "SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?",
            (after_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]
