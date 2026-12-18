#!/usr/bin/env python3
"""Append explicit image approval decisions without publishing files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SKILL = "gallery-publisher"
VALID_DECISIONS = {"approve", "reject"}


class SkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SkillError("ARGUMENT_ERROR", message)


def emit(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")


def read_payload(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {}
    try:
        value = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", f"stdin is not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "JSON stdin must contain one object.")
    return value


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_images(values: Any) -> list[dict[str, str]]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list) or not values:
        raise SkillError("INVALID_INPUT", "images must be a nonempty list of local file paths.")
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise SkillError("INVALID_INPUT", "Every image path must be a nonempty string.")
    try:
        from PIL import Image
    except ImportError as exc:
        raise SkillError(
            "DEPENDENCY_MISSING",
            "Image verification requires Pillow. Install the project image dependency and retry.",
        ) from exc

    result: list[dict[str, str]] = []
    seen: set[Path] = set()
    for value in values:
        path = Path(value).expanduser()
        if not path.is_file():
            raise SkillError("IMAGE_NOT_FOUND", f"Image file does not exist: {path}")
        resolved = path.resolve()
        if resolved in seen:
            continue
        try:
            with Image.open(resolved) as image:
                image.verify()
        except Exception as exc:
            raise SkillError("IMAGE_INVALID", f"Cannot verify image {resolved}: {exc}") from exc
        try:
            digest = sha256_file(resolved)
        except OSError as exc:
            raise SkillError("IMAGE_READ_FAILED", f"Cannot read image {resolved}: {exc}") from exc
        result.append({"path": str(resolved), "sha256": digest})
        seen.add(resolved)
    return result


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    lock_path = path.with_name(path.name + ".lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def read_status(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {
            "schema_version": 1,
            "publication_enabled": False,
            "published": False,
            "decisions": [],
        }
    if not path.is_file():
        raise SkillError("INVALID_STATUS_FILE", "status_file must be a file path.")
    try:
        status = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SkillError("INVALID_STATUS_FILE", f"Cannot read status JSON: {exc}") from exc
    if (
        not isinstance(status, dict)
        or status.get("schema_version") != 1
        or not isinstance(status.get("decisions"), list)
        or any(not isinstance(record, dict) for record in status.get("decisions", []))
    ):
        raise SkillError("INVALID_STATUS_FILE", "status_file does not match schema version 1.")
    if status.get("publication_enabled", False) is not False or status.get("published", False) is not False:
        raise SkillError(
            "PUBLICATION_DISABLED_INVARIANT",
            "This Skill cannot edit a status file that enables or records publication.",
        )
    status.setdefault("publication_enabled", False)
    status.setdefault("published", False)
    return status


def write_status(path: Path, status: dict[str, Any]) -> None:
    content = (json.dumps(status, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(prefix=".gallery-status-", suffix=".json", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    images_value = args.images if args.images is not None else payload.get("images", payload.get("image"))
    images = validate_images(images_value)
    decision = args.decision if args.decision is not None else payload.get("decision")
    if decision not in VALID_DECISIONS:
        raise SkillError("INVALID_DECISION", "decision is required and must be approve or reject.")
    status_value = args.status_file if args.status_file is not None else payload.get("status_file")
    if not isinstance(status_value, str) or not status_value.strip():
        raise SkillError("INVALID_INPUT", "status_file must be a nonempty local file path.")
    status_path = Path(status_value).expanduser().resolve()
    if any(Path(image["path"]) == status_path for image in images):
        raise SkillError("PATH_COLLISION", "status_file cannot be one of the image files.")

    actor = args.actor if args.actor is not None else payload.get("actor")
    reason = args.reason if args.reason is not None else payload.get("reason")
    for field, value in (("actor", actor), ("reason", reason)):
        if value is not None and not isinstance(value, str):
            raise SkillError("INVALID_INPUT", f"{field} must be a string when supplied.")
    status_path.parent.mkdir(parents=True, exist_ok=True)

    with exclusive_lock(status_path):
        status = read_status(status_path)
        decided_at = datetime.now(timezone.utc).isoformat()
        added: list[dict[str, Any]] = []
        for image in images:
            record = {
                "image_path": image["path"],
                "image_sha256": image["sha256"],
                "decision": decision,
                "actor": actor,
                "reason": reason,
                "decided_at": decided_at,
                "publication_performed": False,
            }
            status["decisions"].append(record)
            added.append(record)
        status["publication_enabled"] = False
        status["published"] = False
        write_status(status_path, status)

    return {
        "status_file": str(status_path),
        "status_lock_file": str(status_path.with_name(status_path.name + ".lock")),
        "decisions": added,
        "publication_performed": False,
        "published": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--json-stdin", action="store_true", help="Read one JSON object from stdin.")
    parser.add_argument("--image", dest="images", action="append")
    parser.add_argument("--status-file")
    parser.add_argument("--decision", choices=sorted(VALID_DECISIONS))
    parser.add_argument("--actor")
    parser.add_argument("--reason")
    try:
        args = parser.parse_args(argv)
        payload = read_payload(args.json_stdin)
        result = run(payload, args)
        emit({"ok": True, "skill": SKILL, "result": result})
        return 0
    except SkillError as exc:
        emit(
            {
                "ok": False,
                "skill": SKILL,
                "error": {"code": exc.code, "message": str(exc), "publication_performed": False},
            }
        )
        return 2
    except Exception as exc:
        emit(
            {
                "ok": False,
                "skill": SKILL,
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": str(exc),
                    "publication_performed": False,
                },
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
