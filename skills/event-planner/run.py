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
HARD_CONFLICT_CODES = frozenset({
    "flash_low_light_conflict",
    "single_photographer_overlap",
    "group_photo_zero_buffer",
    "lighting_risk",
})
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
    output = (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(output.decode("utf-8"))
    else:
        stream.write(output)


def read_payload(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {}
    try:
        stream = getattr(sys.stdin, "buffer", None)
        raw = stream.read().decode("utf-8-sig") if stream is not None else sys.stdin.read()
    except UnicodeDecodeError as exc:
        raise SkillError("INVALID_ENCODING", "stdin JSON must be encoded as UTF-8.") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", f"stdin is not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "JSON stdin must contain one object.")
    return value


def read_json_file(path_value: Any) -> dict[str, Any]:
    """Read one JSON object from a UTF-8 file (survives PowerShell 5.1 pipe encoding)."""
    if not isinstance(path_value, str) or not path_value.strip():
        raise SkillError("INVALID_INPUT", "json_file must be a nonempty file path.")
    path = Path(path_value).expanduser()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SkillError("JSON_FILE_READ_FAILED", f"Cannot read JSON file: {exc}") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", f"json_file is not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "json_file must contain one JSON object.")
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


_LABEL_FIELD_STOP = (
    r"(?:[，,；;|]"
    r"|必拍|必须拍摄|器材|设备|缓冲|摄影师|摄影"
    r"|LED|大屏|彩光|逆光|背光|背景屏光|暗场|低照度|弱光|禁闪"
    r"|合影|全体合照|全体"
    r"|venue|equipment|buffer|must[- ]?have|photographer)"
)


def _labelled_value(text: str, labels: str) -> str | None:
    """Extract a bounded value after a label, stopping at the next field/risk keyword."""
    match = re.search(
        rf"(?:{labels})\s*[:：]\s*((?:(?!{_LABEL_FIELD_STOP}).)+)",
        text,
        flags=re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def extract_requirements(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    requirements = []
    for shot in shots:
        text = shot["source_text"]
        schedule = shot["schedule"]
        must_have_text = _labelled_value(text, r"必拍|必须拍摄|must[- ]?have")
        must_haves = (
            [part.strip() for part in re.split(r"[,，、/]+", must_have_text) if part.strip()]
            if must_have_text else []
        )
        venue = _labelled_value(text, r"地点|会场|场地|venue")
        equipment = _labelled_value(text, r"器材|设备|equipment")
        buffer_text = _labelled_value(text, r"缓冲|buffer")
        buffer_match = re.search(r"\d+", buffer_text or "")
        photographer_match = re.search(
            r"(?:(?:单人|一人|一名|1\s*人|1\s*名|1)\s*(?:摄影师|摄影|photographer))"
            r"|(?:(?:摄影师|摄影|photographer)\s*[:：]?\s*(?:单人|一人|一名|1\s*人|1\s*名|one))",
            text,
            re.IGNORECASE,
        )
        risks = []
        if re.search(r"禁闪|禁止闪光|不可闪光|no flash", text, re.IGNORECASE):
            risks.append("no_flash")
        if re.search(r"暗场|低照度|弱光|low light", text, re.IGNORECASE):
            risks.append("low_light")
        if re.search(r"\bLED\b|大屏|彩光|彩色舞台灯|死光", text, re.IGNORECASE):
            risks.append("led_or_color_lighting")
        if re.search(r"逆光|背光|背景屏光|backlight", text, re.IGNORECASE):
            risks.append("backlight")
        if re.search(r"合影|全体合照|group photo", text, re.IGNORECASE):
            risks.append("group_photo")
        if schedule["status"] in {"ambiguous", "invalid", "needs_review"}:
            boundary_status = "human_confirmation_required"
        else:
            boundary_status = "source_bounded"
        extraction = {
            "agenda_item": shot["agenda_item"],
            "start": schedule["start"],
            "end": schedule["end"],
            "venue": venue,
            "equipment": equipment,
            "buffer_minutes": int(buffer_match.group()) if buffer_match else None,
            "must_haves": must_haves,
            "photographer_count": 1 if photographer_match else None,
            "risk_tags": risks,
        }
        boundary = {
            "agent": ["extract_explicit_source_facts", "retain_source_line", "flag_deterministic_conflicts"],
            "human": ["confirm_missing_or_ambiguous_details", "approve_schedule_or_venue_changes"],
            "status": boundary_status,
        }
        shot["extraction"] = extraction
        shot["execution_boundary"] = boundary
        requirements.append({
            "requirement_id": f"R-{shot['shot_id']}",
            "source_line": shot["source_line"],
            "source_text": text,
            "kind": (
                "must_have" if must_haves
                else "schedule" if schedule["status"] == "parsed"
                else "constraint" if risks or venue or equipment or buffer_match
                else "agenda_item"
            ),
            "extraction": extraction,
            "execution_boundary": boundary,
        })
    return requirements


def build_conflict_cards(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for shot in shots:
        extracted = shot.get("extraction", {})
        tags = set(extracted.get("risk_tags", []))
        line = shot["source_line"]
        if {"no_flash", "low_light"} <= tags:
            cards.append({
                "code": "flash_low_light_conflict",
                "severity": "blocker",
                "stage_id": shot["shot_id"],
                "source_lines": [line],
                "evidence": shot["source_text"],
                "equipment_stated": extracted.get("equipment"),
                "basis": "原文同一事项同时写明“禁闪”和“暗场/低照度”，二者在未补充光方案时无法同时满足。",
                "message": "原文同时写明禁闪和暗场/低照度；照明与器材方案需人工确认。",
                "recommendation": (
                    "确认大光圈镜头、可用 ISO 上限与机身防抖是否覆盖现场照度；"
                    "若禁闪不可放宽，提前与场地方确认离机持续光/常亮补光方案，"
                    "并把可接受噪点上限写进拍摄计划，锁定前必须定案。"
                ),
            })
            if not extracted.get("equipment"):
                cards.append({
                    "code": "low_light_equipment_unspecified",
                    "severity": "warning",
                    "stage_id": shot["shot_id"],
                    "source_lines": [line],
                    "evidence": shot["source_text"],
                    "basis": "原文未说明低照度条件下的镜头、机身或补光器材安排。",
                    "message": "原文未说明低照度条件下的器材安排。",
                    "recommendation": "器材未说明：请在计划中补写大光圈/高感/防抖方案，并复核现场照度后再锁定。",
                })
        if "group_photo" in tags and extracted.get("buffer_minutes") is None:
            cards.append({
                "code": "group_photo_zero_buffer",
                "severity": "warning",
                "stage_id": shot["shot_id"],
                "source_lines": [line],
                "evidence": shot["source_text"],
                "basis": "大合影事项未写明任何前后缓冲时间。",
                "message": "大合影事项没有明确写出缓冲时间。",
                "recommendation": (
                    "合影前预留 5–15 分钟完成布光、站位与人数清点；"
                    "合影后预留 5–10 分钟补拍窗口，避免与下一环节贴脸。"
                ),
            })
        if "led_or_color_lighting" in tags:
            cards.append({
                "code": "lighting_risk",
                "severity": "warning",
                "stage_id": shot["shot_id"],
                "source_lines": [line],
                "evidence": shot["source_text"],
                "basis": "原文提及 LED 大屏或高饱和彩色舞台灯光。",
                "message": "原文提及 LED 屏或彩色灯光；建议人工排查频闪与偏色风险。",
                "recommendation": (
                    "现场用试拍排查频闪，预设白平衡并锁定色温；"
                    "高饱和彩光场景关闭自动白平衡，必要时用灰卡或控光罩，"
                    "调整快门避开 LED 频闪、压制肤色偏色。"
                ),
            })
        if "backlight" in tags:
            cards.append({
                "code": "backlight",
                "severity": "warning",
                "stage_id": shot["shot_id"],
                "source_lines": [line],
                "evidence": shot["source_text"],
                "basis": "原文提及人物逆光、背光或背景屏光。",
                "message": "存在领导逆光或背景屏光风险，需现场复核人物曝光。",
                "recommendation": "试拍并检查人物面部曝光与高光余量；必要时调整机位、测光或使用受控补光。",
            })
    timed = [
        shot for shot in shots
        if shot.get("schedule", {}).get("start")
        and shot.get("schedule", {}).get("end")
    ]
    for index, left in enumerate(timed):
        for right in timed[index + 1:]:
            left_schedule, right_schedule = left["schedule"], right["schedule"]
            left_venue = left["extraction"].get("venue")
            right_venue = right["extraction"].get("venue")
            if (
                left_schedule["start"] < right_schedule["end"]
                and right_schedule["start"] < left_schedule["end"]
                and not (
                    left_venue
                    and right_venue
                    and left_venue.casefold() == right_venue.casefold()
                )
            ):
                single_operator = (
                    left["extraction"].get("photographer_count") == 1
                    or right["extraction"].get("photographer_count") == 1
                )
                code = (
                    "single_photographer_overlap"
                    if single_operator
                    else "parallel_venue_overlap"
                    if left_venue and right_venue
                    else "schedule_overlap_venue_unknown"
                )
                severity = "blocker" if single_operator else "warning"
                if single_operator:
                    basis = "时段物理重叠，且原文写明单名摄影师或至少一项缺少会场信息，需先排除无法兼顾的安排。"
                    recommendation = (
                        "为重叠时段增配第二摄影师，或把其中一项整体顺延至不冲突时段；"
                        "锁定前必须二选一确认，不能以“跑快一点”掩盖物理冲突。"
                    )
                    message = "原文时段重叠且摄影师为单人或会场缺失，需人工确认排程。"
                else:
                    basis = "两个不同会场的时段物理重叠，原文未明确摄影师人数。"
                    recommendation = "确认并场摄影师配置；若实际仍为单人，按单人重叠的高危冲突处置。"
                    message = "原文中的时段在不同会场重叠，需确认并场安排及人员配置。"
                cards.append({
                    "code": code,
                    "severity": severity,
                    "stage_ids": [left["shot_id"], right["shot_id"]],
                    "source_lines": [left["source_line"], right["source_line"]],
                    "venues": [left_venue, right_venue],
                    "overlap": {
                        "start": max(left_schedule["start"], right_schedule["start"]),
                        "end": min(left_schedule["end"], right_schedule["end"]),
                    },
                    "evidence": [left["source_text"], right["source_text"]],
                    "basis": basis,
                    "message": message,
                    "recommendation": recommendation,
                })
    return cards


def audit_conflicts(source: str) -> dict[str, Any]:
    """Deterministic conflict self-check producing structured cards and lock status."""
    items, warnings = parse_agenda(source)
    if not items:
        raise SkillError("EMPTY_AGENDA", "The agenda contains no nonblank items.")
    requirements = extract_requirements(items)
    cards = build_conflict_cards(items)
    blockers = [card for card in cards if card.get("severity") == "blocker"]
    hard_conflicts = [card for card in cards if card.get("code") in HARD_CONFLICT_CODES]
    summary = {
        "blocker": len(blockers),
        "warning": len(cards) - len(blockers),
        "total": len(cards),
    }
    return {
        "conflict_cards": cards,
        "summary": summary,
        "blockers": blockers,
        "hard_conflicts": hard_conflicts,
        "locked": not blockers,
        "warnings": warnings,
    }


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


def write_operation(target: Path, files: dict[str, bytes], overwrite: bool | None) -> None:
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
        if not isinstance(manifest, dict) or manifest.get("generator") != SKILL:
            raise SkillError(
                "OUTPUT_CONFLICT",
                "Output directory already exists and is not an event-planner operation. "
                "Choose a different --output-dir.",
            )
        if overwrite is False:
            raise SkillError(
                "OUTPUT_CONFLICT",
                "Output directory already exists. Re-runs of an event-planner operation "
                "are allowed by default; pass --no-overwrite to reject, or choose another --output-dir.",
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
    requirements = extract_requirements(items)
    conflict_cards = build_conflict_cards(items)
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
        "requirements": requirements,
        "conflict_cards": conflict_cards,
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


def read_agenda_input(args: argparse.Namespace, payload: dict[str, Any]) -> tuple[str, str | None]:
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
    return source, source_path


_EXPLICIT_EVENT_NAME_LABELS = r"(?:活动名称|活动|event name|event)"
_EXPLICIT_EVENT_NAME_STOP = (
    r"(?:[，,；;|]"
    r"|摄影师|摄影|器材|设备|场地|地点|时间|备注"
    r"|venue|equipment|buffer|photographer|date|time|note)"
)


def extract_explicit_event_name(source: str) -> str | None:
    """只从「活动名称：xxx」「活动：xxx」字段或 Markdown 标题行抽取活动名。

    以摄影师 / 器材 / 场地 / 备注开头的行一律不视为标题；无任何线索时返回 None，
    由调用方保留既有 event_name 或采用默认活动名。
    """
    for line in source.splitlines():
        match = re.search(
            rf"^\s*{_EXPLICIT_EVENT_NAME_LABELS}\s*[:：]\s*((?:(?!{_EXPLICIT_EVENT_NAME_STOP}).)+)",
            line,
            flags=re.IGNORECASE,
        )
        if match:
            name = match.group(1).strip()
            if name:
                return name
    heading = next(
        (
            re.sub(r"^\s{0,3}#{1,6}\s+", "", line).strip()
            for line in source.splitlines()
            if re.match(r"^\s{0,3}#{1,6}\s+\S", line)
        ),
        None,
    )
    return heading if heading and not re.match(r"^(?:摄影师|器材|场地|备注|议程$|流程$|\d{1,2}:)",heading) else None


def resolve_event_output(
    source: str, args: argparse.Namespace, payload: dict[str, Any]
) -> tuple[str | None, Path, bool | None, str]:
    event_name = value_from(args, payload, "event_name")
    if event_name is not None:
        event_name = require_string(event_name, "event_name")
    if event_name is None:
        # 仅接受「活动名称：xxx」/「活动：xxx」显式字段或 Markdown 标题行，
        # 绝不把摄影师 / 器材 / 场地 / 备注等议程备注行当成活动名。
        event_name = extract_explicit_event_name(source)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    default_dir = Path("operations") / slugify(event_name, digest)
    output_value = value_from(args, payload, "output_dir")
    if output_value is not None and (not isinstance(output_value, str) or not output_value.strip()):
        raise SkillError("INVALID_INPUT", "output_dir must be a nonempty string when supplied.")
    output_dir = Path(output_value).expanduser() if output_value is not None else default_dir
    overwrite = value_from(args, payload, "overwrite")
    if overwrite is not None and not isinstance(overwrite, bool):
        raise SkillError("INVALID_INPUT", "overwrite must be a JSON boolean when supplied.")
    return event_name, output_dir, overwrite, digest


def audit_action(
    source: str, event_name: str | None, source_path: str | None,
    output_dir: Path, overwrite: bool | None,
) -> dict[str, Any]:
    audit = audit_conflicts(source)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    generated_at = datetime.now(timezone.utc).isoformat()
    manifest = {
        "schema_version": 1,
        "generator": SKILL,
        "generated_at": generated_at,
        "source_sha256": digest,
        "files": ["audit.json", "source_agenda.md", "manifest.json"],
    }
    files = {
        "audit.json": make_json(audit),
        "source_agenda.md": source.encode("utf-8"),
        "manifest.json": make_json(manifest),
    }
    write_operation(output_dir, files, overwrite)
    resolved_dir = output_dir.resolve()
    return {
        "action": "audit",
        "operation_dir": str(resolved_dir),
        "locked": audit["locked"],
        "summary": audit["summary"],
        "hard_conflicts": audit["hard_conflicts"],
        "conflict_cards": audit["conflict_cards"],
        "warnings": audit["warnings"],
        "source": {
            "kind": "file" if source_path else "text",
            "path": source_path,
            "sha256": digest,
            "line_count": len(source.splitlines()),
        },
    }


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


def patch_plan(operation_dir: str, patch_text: str, change: str | None = None) -> dict[str, Any]:
    directory, manifest, plan = load_operation(operation_dir)
    patch_digest = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()
    patch_index = len(plan["source"].get("patches", [])) + 1
    items, warnings = parse_agenda(patch_text)
    if not items:
        raise SkillError("EMPTY_PATCH", "The plan patch contains no nonblank items.")
    if change is not None and (not isinstance(change, str) or not change.strip()):
        raise SkillError("INVALID_INPUT", "change must be a nonempty string when supplied.")
    existing_ids = {item.get("shot_id") for item in plan["shots"] if isinstance(item, dict)}
    retained_shot_ids = [item.get("shot_id") for item in plan["shots"] if isinstance(item, dict)]
    added_shot_ids: list[str] = []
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
        added_shot_ids.append(item["shot_id"])
    plan["shots"].extend(items)
    plan["requirements"] = extract_requirements(plan["shots"])
    plan["conflict_cards"] = build_conflict_cards(plan["shots"])
    plan["source"].setdefault("patches", []).append({
        "patch": patch_index,
        "sha256": patch_digest,
        "line_count": len(patch_text.splitlines()),
        "item_count": len(items),
        "warnings": warnings,
        "change": change,
    })
    plan["validation"]["valid"] = all(
        isinstance(item, dict) and item.get("agenda_item") and item.get("shot_id")
        for item in plan["shots"]
    )
    plan["validation"]["warnings"] = list(plan["validation"].get("warnings", [])) + warnings
    manifest["generated_at"] = datetime.now(timezone.utc).isoformat()
    manifest["files"] = list(dict.fromkeys(manifest.get("files", []) + [
        "shot_plan.json", "manifest.json", f"patch_{patch_index:02d}.md",
        f"patch_{patch_index:02d}.json",
    ]))
    blockers = [card for card in plan["conflict_cards"] if card.get("severity") == "blocker"]
    diff = {
        "operation_dir": str(directory),
        "patch": patch_index,
        "change": change,
        "added_shot_ids": added_shot_ids,
        "added_shot_count": len(added_shot_ids),
        "removed_shot_ids": [],
        "changed_shot_ids": [],
        "retained_shot_ids": retained_shot_ids,
        "retained_shot_count": len(retained_shot_ids),
        "completed_quota_retained": True,
        "locked": not blockers,
        "note": "局部重排：仅追加新增事项；已拍照片与已完成配额原样保留，未被清空。",
    }
    patch_record_json = make_json(diff)
    write_operation(directory, {
        "shot_plan.json": make_json(plan),
        "manifest.json": make_json(manifest),
        f"patch_{patch_index:02d}.md": patch_text.encode("utf-8"),
        f"patch_{patch_index:02d}.json": patch_record_json,
    }, overwrite=True)
    return {
        "operation_dir": str(directory),
        "patch": patch_index,
        "source_sha256": patch_digest,
        "diff": diff,
        "locked": diff["locked"],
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
        change = value_from(args, payload, "change")
        return patch_plan(operation_dir, patch_text, change=change)
    if action == "wrap_up":
        operation_dir = require_string(value_from(args, payload, "operation_dir"), "operation_dir")
        return wrap_up(operation_dir)
    if action == "audit":
        source, source_path = read_agenda_input(args, payload)
        event_name, output_dir, overwrite, _digest = resolve_event_output(source, args, payload)
        return audit_action(source, event_name, source_path, output_dir, overwrite)
    if action != "plan":
        raise SkillError("INVALID_ACTION", "action must be plan, patch, wrap_up, or audit.")
    source, source_path = read_agenda_input(args, payload)
    event_name, output_dir, overwrite, digest = resolve_event_output(source, args, payload)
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
    parser.add_argument("--json-file", dest="json_file", help="Read one UTF-8 JSON object from a file.")
    parser.add_argument("--action", choices=("plan", "patch", "wrap_up", "audit"), default=None)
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
        payload: dict[str, Any] = {}
        if args.json_file:
            payload.update(read_json_file(args.json_file))
        if args.json_stdin:
            payload.update(read_payload(True))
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
