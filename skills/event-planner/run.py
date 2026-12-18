#!/usr/bin/env python3
"""Build a source-traceable shot plan from an agenda."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SKILL = "event-planner"
TIME_PATTERN = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
TIME_LIKE_PATTERN = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)")
RANGE_PATTERN = re.compile(r"\s*(?:-|–|—|~|至|到|to)\s*", re.IGNORECASE)
AM_PM_PATTERN = re.compile(r"(?i)(?<!\w)\d{1,2}:\d{2}\s*(?:a\.?m\.?|p\.?m\.?)(?!\w)")
TABLE_SEPARATOR_PATTERN = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\([^)]+\)")


class SkillError(Exception):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details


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


def value_from(args: argparse.Namespace, payload: dict[str, Any], key: str) -> Any:
    cli_value = getattr(args, key, None)
    return cli_value if cli_value is not None else payload.get(key)


def require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SkillError("INVALID_INPUT", f"{field} must be a nonempty string.")
    return value


def clean_item(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"^\s*(?:[-+*]|\d+[.)])\s+", "", text)
    text = MARKDOWN_LINK_PATTERN.sub(r"\1", text)
    text = re.sub(r"(\*\*|__|~~|`)", "", text)
    if "|" in text:
        cells = [cell.strip() for cell in text.strip().strip("|").split("|")]
        text = " | ".join(cell for cell in cells if cell)
    return text.strip()


def parse_schedule(text: str) -> tuple[dict[str, Any], str | None]:
    matches = list(TIME_PATTERN.finditer(text))
    times = [match.groups() for match in matches]
    if AM_PM_PATTERN.search(text):
        return (
            {"start": None, "end": None, "source_text": None, "status": "ambiguous"},
            "AM/PM time needs review; this parser only normalizes explicit 24-hour times.",
        )
    if len(TIME_LIKE_PATTERN.findall(text)) > len(matches):
        return (
            {"start": None, "end": None, "source_text": None, "status": "invalid"},
            "A time-like value is not a valid 24-hour HH:MM time.",
        )
    if len(times) > 2:
        return (
            {"start": None, "end": None, "source_text": None, "status": "ambiguous"},
            "More than two times occur on this source line; review its schedule.",
        )
    if len(times) == 2 and not RANGE_PATTERN.fullmatch(text[matches[0].end() : matches[1].start()]):
        return (
            {"start": None, "end": None, "source_text": None, "status": "ambiguous"},
            "Two times occur without an explicit range separator; review their relationship.",
        )
    if len(times) == 0:
        return (
            {"start": None, "end": None, "source_text": None, "status": "not_stated"},
            None,
        )
    normalized = [f"{int(hour):02d}:{minute}" for hour, minute in times]
    schedule = {
        "start": normalized[0],
        "end": normalized[1] if len(normalized) == 2 else None,
        "source_text": " ".join(match.group(0) for match in TIME_PATTERN.finditer(text)),
        "status": "parsed",
    }
    warning = None
    if len(normalized) == 2 and normalized[1] <= normalized[0]:
        schedule["status"] = "needs_review"
        warning = "The stated end time is not later than the stated start time."
    return schedule, warning


def parse_agenda(source: str) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    in_fence = False
    for line_number, raw in enumerate(source.splitlines(), start=1):
        if raw.strip().startswith("```") or raw.strip().startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not raw.strip() or TABLE_SEPARATOR_PATTERN.fullmatch(raw):
            continue
        if re.match(r"^\s{0,3}#{1,6}\s+\S", raw):
            continue
        text = clean_item(raw)
        if not text or re.fullmatch(r"[-*_ ]{3,}", text):
            continue
        schedule, warning = parse_schedule(raw)
        item = {
            "shot_id": f"S{len(items) + 1:03d}",
            "source_line": line_number,
            "source_text": raw,
            "agenda_item": text,
            "schedule": schedule,
            "operator_decision_required": True,
            "capture_prompt": f"Cover only the agenda item stated on source line {line_number}.",
        }
        items.append(item)
        if warning:
            warnings.append(f"Line {line_number}: {warning}")
    return items, warnings


def slugify(text: str | None, digest: str) -> str:
    if text:
        slug = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
        if slug:
            return slug[:64].rstrip("-")
    return f"event-{digest[:8]}"


def make_json(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def write_new_file(path: Path, content: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(content)


def write_operation(target: Path, files: dict[str, bytes], overwrite: bool) -> None:
    target = target.resolve()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if not target.is_dir():
            raise SkillError("OUTPUT_CONFLICT", "The output path exists and is not a directory.")
        manifest_path = target / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise SkillError(
                "OUTPUT_CONFLICT",
                "Existing output directory is not a recognized event-planner operation directory.",
            )
        if not isinstance(manifest, dict) or manifest.get("generator") != SKILL or not overwrite:
            raise SkillError(
                "OUTPUT_CONFLICT",
                "Output directory already exists. Use --overwrite only for a directory created by this Skill.",
            )
        staged: dict[Path, Path] = {}
        try:
            for name, content in files.items():
                fd, temporary_name = tempfile.mkstemp(prefix=".event-planner-", dir=target)
                temporary = Path(temporary_name)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                staged[target / name] = temporary
            for destination, temporary in staged.items():
                os.replace(temporary, destination)
        finally:
            for temporary in staged.values():
                temporary.unlink(missing_ok=True)
        return

    staging = Path(tempfile.mkdtemp(prefix=".event-planner-", dir=parent))
    try:
        for name, content in files.items():
            write_new_file(staging / name, content)
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def build_plan(
    source: str, event_name: str | None, source_path: str | None
) -> tuple[dict[str, Any], list[str]]:
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    items, warnings = parse_agenda(source)
    if not items:
        raise SkillError("EMPTY_AGENDA", "The agenda contains no nonblank items.")
    line_count = len(source.splitlines())
    ids_unique = len({item["shot_id"] for item in items}) == len(items)
    lines_valid = all(1 <= item["source_line"] <= line_count for item in items)
    items_nonempty = all(item["agenda_item"] for item in items)
    plan = {
        "schema_version": 1,
        "event_name": event_name,
        "source": {
            "kind": "file" if source_path else "text",
            "path": source_path,
            "sha256": digest,
            "line_count": line_count,
        },
        "shots": items,
        "validation": {
            "valid": ids_unique and lines_valid and items_nonempty,
            "checks": {
                "shot_ids_unique": ids_unique,
                "source_lines_in_range": lines_valid,
                "agenda_items_nonempty": items_nonempty,
                "source_sha256_matches": hashlib.sha256(source.encode("utf-8")).hexdigest() == digest,
            },
            "warnings": warnings,
        },
    }
    return plan, warnings


def load_operation(operation_dir: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    directory = Path(operation_dir).expanduser().resolve()
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        plan = json.loads((directory / "shot_plan.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillError("OPERATION_READ_FAILED", f"Cannot read operation plan: {exc}") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("generator") != SKILL
        or not isinstance(plan, dict)
        or not isinstance(plan.get("shots"), list)
        or not isinstance(plan.get("source"), dict)
    ):
        raise SkillError("INVALID_OPERATION", "The directory is not a valid event-planner operation.")
    return directory, manifest, plan


def patch_plan(operation_dir: str, patch_text: str) -> dict[str, Any]:
    directory, manifest, plan = load_operation(operation_dir)
    patch_digest = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()
    patch_index = len(plan["source"].get("patches", [])) + 1
    items, warnings = parse_agenda(patch_text)
    if not items:
        raise SkillError("EMPTY_PATCH", "The plan patch contains no nonblank items.")
    existing_ids = {item.get("shot_id") for item in plan["shots"] if isinstance(item, dict)}
    for item in items:
        item["shot_id"] = f"P{patch_index:02d}-{item['shot_id']}"
        item["source_kind"] = "patch"
        item["source_patch"] = patch_index
        item["capture_prompt"] = (
            f"Cover only the agenda item stated on patch {patch_index}, "
            f"source line {item['source_line']}."
        )
        if item["shot_id"] in existing_ids:
            raise SkillError("DUPLICATE_SHOT_ID", f"Shot ID already exists: {item['shot_id']}")
    plan["shots"].extend(items)
    plan["source"].setdefault("patches", []).append({
        "patch": patch_index,
        "sha256": patch_digest,
        "line_count": len(patch_text.splitlines()),
        "item_count": len(items),
        "warnings": warnings,
    })
    plan["validation"]["valid"] = all(
        isinstance(item, dict) and item.get("agenda_item") and item.get("shot_id")
        for item in plan["shots"]
    )
    plan["validation"]["warnings"] = list(plan["validation"].get("warnings", [])) + warnings
    manifest["generated_at"] = datetime.now(timezone.utc).isoformat()
    manifest["files"] = list(dict.fromkeys(manifest.get("files", []) + [
        "shot_plan.json", "manifest.json", f"patch_{patch_index:02d}.md"
    ]))
    write_operation(directory, {
        "shot_plan.json": make_json(plan),
        "manifest.json": make_json(manifest),
        f"patch_{patch_index:02d}.md": patch_text.encode("utf-8"),
    }, overwrite=True)
    return {
        "operation_dir": str(directory),
        "patch": patch_index,
        "source_sha256": patch_digest,
        "added_shots": items,
        "warnings": warnings,
        "shot_plan": plan,
    }


def wrap_up(operation_dir: str) -> dict[str, Any]:
    directory, manifest, plan = load_operation(operation_dir)
    shots = plan["shots"]
    unresolved = [
        item["shot_id"] for item in shots
        if item.get("schedule", {}).get("status") in {"ambiguous", "invalid", "needs_review"}
        or item.get("operator_decision_required", False)
    ]
    report = {
        "schema_version": 1,
        "event_name": plan.get("event_name"),
        "source_sha256": plan["source"].get("sha256"),
        "patches": plan["source"].get("patches", []),
        "shot_count": len(shots),
        "timing_status_counts": {
            status: sum(1 for item in shots if item.get("schedule", {}).get("status") == status)
            for status in ("parsed", "not_stated", "ambiguous", "invalid", "needs_review")
        },
        "unresolved_shot_ids": unresolved,
        "agenda_facts_inferred": False,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    manifest["generated_at"] = report["generated_at"]
    manifest["files"] = list(dict.fromkeys(manifest.get("files", []) + [
        "manifest.json", "wrap_up.json"
    ]))
    write_operation(directory, {
        "manifest.json": make_json(manifest),
        "wrap_up.json": make_json(report),
    }, overwrite=True)
    return {"operation_dir": str(directory), "wrap_up": report}


def run(args: argparse.Namespace, payload: dict[str, Any]) -> dict[str, Any]:
    action = value_from(args, payload, "action") or "plan"
    if action == "patch":
        operation_dir = require_string(value_from(args, payload, "operation_dir"), "operation_dir")
        patch_text = require_string(value_from(args, payload, "patch_text"), "patch_text")
        return patch_plan(operation_dir, patch_text)
    if action == "wrap_up":
        operation_dir = require_string(value_from(args, payload, "operation_dir"), "operation_dir")
        return wrap_up(operation_dir)
    if action != "plan":
        raise SkillError("INVALID_ACTION", "action must be plan, patch, or wrap_up.")
    agenda_text = value_from(args, payload, "agenda_text")
    agenda_file = value_from(args, payload, "agenda_file")
    if (agenda_text is not None) == (agenda_file is not None):
        raise SkillError("INVALID_INPUT", "Provide exactly one of agenda_text or agenda_file.")
    source_path: str | None = None
    if agenda_file is not None:
        agenda_file = require_string(agenda_file, "agenda_file")
        path = Path(agenda_file).expanduser()
        try:
            source = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise SkillError("AGENDA_READ_FAILED", f"Cannot read agenda file: {exc}") from exc
        source_path = str(path.resolve())
    else:
        source = require_string(agenda_text, "agenda_text")

    event_name = value_from(args, payload, "event_name")
    if event_name is not None:
        event_name = require_string(event_name, "event_name")
    if event_name is None:
        first_heading = next(
            (
                re.sub(r"^\s{0,3}#{1,6}\s+", "", line).strip()
                for line in source.splitlines()
                if re.match(r"^\s{0,3}#{1,6}\s+\S", line)
            ),
            None,
        )
        event_name = first_heading or None
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    default_dir = Path("operations") / slugify(event_name, digest)
    output_value = value_from(args, payload, "output_dir")
    if output_value is not None and (not isinstance(output_value, str) or not output_value.strip()):
        raise SkillError("INVALID_INPUT", "output_dir must be a nonempty string when supplied.")
    output_dir = Path(output_value).expanduser() if output_value is not None else default_dir
    overwrite = value_from(args, payload, "overwrite")
    if overwrite is None:
        overwrite = False
    if not isinstance(overwrite, bool):
        raise SkillError("INVALID_INPUT", "overwrite must be a JSON boolean.")
    plan, warnings = build_plan(source, event_name, source_path)
    generated_at = datetime.now(timezone.utc).isoformat()
    manifest = {
        "schema_version": 1,
        "generator": SKILL,
        "generated_at": generated_at,
        "source_sha256": digest,
        "files": ["shot_plan.json", "source_agenda.md", "manifest.json"],
    }
    files = {
        "shot_plan.json": make_json(plan),
        "source_agenda.md": source.encode("utf-8"),
        "manifest.json": make_json(manifest),
    }
    write_operation(output_dir, files, overwrite)
    return {
        "operation_dir": str(output_dir.resolve()),
        "shot_plan": plan,
        "validation": plan["validation"],
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--json-stdin", action="store_true", help="Read one JSON object from stdin.")
    parser.add_argument("--action", choices=("plan", "patch", "wrap_up"), default=None)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--agenda-file", dest="agenda_file")
    source.add_argument("--agenda-text", dest="agenda_text")
    parser.add_argument("--operation-dir")
    parser.add_argument("--patch-text")
    parser.add_argument("--event-name")
    parser.add_argument("--output-dir")
    parser.add_argument("--overwrite", action=argparse.BooleanOptionalAction, default=None)
    try:
        args = parser.parse_args(argv)
        payload = read_payload(args.json_stdin)
        result = run(args, payload)
        emit({"ok": True, "skill": SKILL, "result": result})
        return 0
    except SkillError as exc:
        error = {"code": exc.code, "message": str(exc)}
        if exc.details is not None:
            error["details"] = exc.details
        emit({"ok": False, "skill": SKILL, "error": error})
        return 2
    except Exception as exc:
        emit(
            {
                "ok": False,
                "skill": SKILL,
                "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
