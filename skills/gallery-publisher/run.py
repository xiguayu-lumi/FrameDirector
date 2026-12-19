#!/usr/bin/env python3
"""Append explicit image approval decisions without publishing files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SKILL = "gallery-publisher"
VALID_DECISIONS = {"approve", "reject"}
MEMORY_MIRROR_START = "<!-- framedirector-memory:start -->"
MEMORY_MIRROR_END = "<!-- framedirector-memory:end -->"
MEMORY_MARKDOWN_HEADER = "## Photographer Preference Memory"


class SkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def slugify(text: str | None, digest: str) -> str:
    if text:
        slug = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
        if slug:
            return slug[:64].rstrip("-")
    return f"event-{digest[:8]}"


def load_memory_store(path: Path) -> list[dict[str, Any]]:
    """Read the Skill-owned structured memory store; missing store is an empty list."""
    if not path.exists():
        return []
    if not path.is_file():
        raise SkillError("INVALID_MEMORY_FILE", "memory_file must be a file path.")
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SkillError("MEMORY_READ_FAILED", f"Cannot read memory store: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_MEMORY_FILE", f"memory_file is not valid JSON: {exc.msg}") from exc
    if isinstance(data, dict):
        data = data.get("rules", [])
    if not isinstance(data, list) or any(not isinstance(rule, dict) for rule in data):
        raise SkillError("INVALID_MEMORY_FILE", "memory_file must contain a list of rule objects.")
    return data


def save_memory_store(path: Path, rules: list[dict[str, Any]]) -> None:
    content = (json.dumps(
        {"schema_version": 1, "rules": rules},
        ensure_ascii=False, indent=2, allow_nan=False,
    ) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".gallery-memory-", suffix=".json", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_mirror_ids(mirror_path: Path) -> list[str]:
    """Extract Photographer Preference Memory rule IDs already present in the /init mirror."""
    if not mirror_path.exists() or not mirror_path.is_file():
        return []
    try:
        raw = mirror_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return []
    ids: list[str] = []
    for line in raw.splitlines():
        match = re.match(r"^\s*-\s*`([0-9a-fA-F-]{36})`\s*r\d+:", line)
        if match:
            ids.append(match.group(1))
    return ids


def append_memory_mirror(mirror_path: Path, rule_id: str, revision: int, markdown: str) -> None:
    """Append one rule line to the framedirector-memory block, preserving existing content."""
    entry = f"- `{rule_id}` r{revision}: {markdown}"
    if mirror_path.exists() and mirror_path.is_file():
        try:
            lines = mirror_path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            raise SkillError("MEMORY_READ_FAILED", f"Cannot read memory mirror: {exc}") from exc
    else:
        lines = []
    if MEMORY_MIRROR_START in lines and MEMORY_MIRROR_END in lines:
        end_index = lines.index(MEMORY_MIRROR_END)
        lines.insert(end_index, entry)
        content = "\n".join(lines).rstrip() + "\n"
    else:
        block = "\n".join([MEMORY_MIRROR_START, MEMORY_MARKDOWN_HEADER, entry, MEMORY_MIRROR_END])
        prefix = "\n".join(lines).rstrip()
        content = (prefix + "\n\n" + block + "\n") if prefix else (block + "\n")
    mirror_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".gallery-mirror-", suffix=".md", dir=mirror_path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, mirror_path)
    finally:
        temporary.unlink(missing_ok=True)


def write_memory_rules(
    memory_store_path: Path,
    mirror_path: Path,
    decisions: list[dict[str, Any]],
    actor: str | None,
) -> dict[str, Any]:
    """Write one structured rule + /init mirror entry per decision; return read/write trace."""
    store_rules = load_memory_store(memory_store_path)
    read_ids = list(dict.fromkeys([
        *[rule.get("id") for rule in store_rules if isinstance(rule.get("id"), str)],
        *read_mirror_ids(mirror_path),
    ]))
    written: list[dict[str, Any]] = []
    for decision in decisions:
        rule_id = str(uuid.uuid4())
        reason = (decision.get("reason") or "").strip()
        markdown = f"{decision['decision']}: {reason}".rstrip(":")
        rule_record = {
            "id": rule_id,
            "revision": 1,
            "rule": {
                "decision": decision["decision"],
                "reason": reason,
                "actor": decision.get("actor"),
                "source_image_sha256": decision["image_sha256"],
                "source_image_path": decision["image_path"],
                "decided_at": decision["decided_at"],
            },
            "markdown": markdown,
            "feedback_decision": decision["decision"],
            "active": 1,
            "created_at": decision["decided_at"],
            "updated_at": decision["decided_at"],
        }
        store_rules.append(rule_record)
        append_memory_mirror(mirror_path, rule_id, 1, markdown)
        decision["memory_rule_id"] = rule_id
        decision["memory_trace"] = {"read_ids": read_ids, "written_id": rule_id, "revision": 1}
        written.append({
            "rule_id": rule_id,
            "revision": 1,
            "decision": decision["decision"],
            "markdown": markdown,
        })
    save_memory_store(memory_store_path, store_rules)
    return {"read_ids": read_ids, "written": written}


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


def resolve_memory_paths(payload: dict[str, Any], args: argparse.Namespace) -> tuple[Path, Path]:
    memory_value = args.memory_file if args.memory_file is not None else payload.get("memory_file")
    mirror_value = args.memory_mirror if args.memory_mirror is not None else payload.get("memory_mirror")
    for field, value in (("memory_file", memory_value), ("memory_mirror", mirror_value)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise SkillError("INVALID_INPUT", f"{field} must be a nonempty file path when supplied.")
    memory_path = Path(memory_value).expanduser().resolve() if memory_value else Path("memory/memory_rules.json").resolve()
    mirror_path = Path(mirror_value).expanduser().resolve() if mirror_value else Path("memory/ASTUDIO_INIT.md").resolve()
    return memory_path, mirror_path


def record_decisions(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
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
    memory_path, mirror_path = resolve_memory_paths(payload, args)
    for label, memory_file in (("memory_file", memory_path), ("memory_mirror", mirror_path)):
        if any(Path(image["path"]) == memory_file for image in images):
            raise SkillError("PATH_COLLISION", f"{label} cannot be one of the image files.")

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
            added.append(record)
        memory = write_memory_rules(memory_path, mirror_path, added, actor)
        status["decisions"].extend(added)
        status["publication_enabled"] = False
        status["published"] = False
        write_status(status_path, status)

    return {
        "status_file": str(status_path),
        "status_lock_file": str(status_path.with_name(status_path.name + ".lock")),
        "memory": memory,
        "decisions": added,
        "publication_performed": False,
        "published": False,
    }


def _read_optional_json(path_value: Any, label: str) -> tuple[Any, str]:
    if path_value is None:
        return None, "not_provided"
    if not isinstance(path_value, str) or not path_value.strip():
        raise SkillError("INVALID_INPUT", f"{label} must be a nonempty file path when supplied.")
    path = Path(path_value).expanduser().resolve()
    if not path.exists():
        return None, "not_provided"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SkillError("REPORT_READ_FAILED", f"Cannot read {label}: {exc}") from exc
    return data, "provided"


def _blink_stats(data: Any) -> dict[str, Any]:
    alerts: list[Any] = []
    if isinstance(data, list):
        alerts = data
    elif isinstance(data, dict):
        for key in ("alerts", "blink_alerts", "blink_report"):
            value = data.get(key)
            if isinstance(value, list):
                alerts = value
                break
    closed_boxes = 0
    for alert in alerts:
        if isinstance(alert, dict):
            boxes = alert.get("closed_eye_boxes")
            if isinstance(boxes, list):
                closed_boxes += len(boxes)
            elif isinstance(alert.get("closed_eye_count"), int):
                closed_boxes += alert["closed_eye_count"]
    return {"count": len(alerts), "closed_eye_boxes": closed_boxes}


def _rescue_stats(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"attempted": None, "rescued": None, "hit_rate": None}
    attempted = data.get("attempted")
    rescued = data.get("rescued")
    nested = data.get("rescue")
    if isinstance(nested, dict):
        attempted = attempted if attempted is not None else nested.get("attempted")
        rescued = rescued if rescued is not None else nested.get("rescued")
    if not isinstance(attempted, int) or not isinstance(rescued, int):
        return {"attempted": None, "rescued": None, "hit_rate": None}
    hit_rate = data.get("hit_rate")
    if not isinstance(hit_rate, (int, float)):
        hit_rate = (rescued / attempted) if attempted else None
    return {"attempted": attempted, "rescued": rescued, "hit_rate": hit_rate}


def build_retrospective(
    event_name: str | None,
    decisions: list[dict[str, Any]],
    conflict_cards: list[dict[str, Any]],
    patches: list[dict[str, Any]],
    blink: dict[str, Any],
    rescue: dict[str, Any],
    blink_source: str,
    rescue_source: str,
    remember: list[str],
    memory_written: list[dict[str, Any]],
    generated_at: str,
) -> str:
    approve_count = sum(1 for item in decisions if item.get("decision") == "approve")
    reject_count = sum(1 for item in decisions if item.get("decision") == "reject")
    blockers = [card for card in conflict_cards if card.get("severity") == "blocker"]
    warnings = [card for card in conflict_cards if card.get("severity") != "blocker"]
    reject_reasons: list[str] = []
    for item in decisions:
        if item.get("decision") == "reject" and item.get("reason"):
            reject_reasons.append(str(item["reason"]))
    top_reject = "、".join(dict.fromkeys(reject_reasons)) or "无"
    lines = [
        f"# {event_name or '本场'} 摄影复盘笔记",
        "",
        f"生成时间：{generated_at}",
        "",
        "## 一、场次概览",
        f"- 审批决策：{len(decisions)} 张（通过 {approve_count} / 驳回 {reject_count}）",
        f"- 场次冲突：{len(conflict_cards)} 张卡片（高危 {len(blockers)} / 提醒 {len(warnings)}）",
        f"- 突发重排：{len(patches)} 次",
        f"- 闭眼快报：{blink.get('count', 0)} 次，涉及闭眼框 {blink.get('closed_eye_boxes', 0)} 个（来源：{blink_source}）",
        f"- 救片命中率：{rescue.get('hit_rate')}（尝试 {rescue.get('attempted')} / 救回 {rescue.get('rescued')}；来源：{rescue_source}）",
        "",
        "## 二、冲突与风险",
    ]
    if conflict_cards:
        for card in conflict_cards:
            lines.append(
                f"- [{card.get('severity')}] `{card.get('code')}`：{card.get('message')}｜依据：{card.get('basis')}｜化解：{card.get('recommendation')}"
            )
    else:
        lines.append("- 本场未命中四类硬冲突，方案可锁定。")
    lines.append("")
    lines.append("## 三、突发重排")
    if patches:
        for patch in patches:
            lines.append(
                f"- 第 {patch.get('patch')} 次：{patch.get('change') or '（未附指令）'}，新增 {patch.get('item_count', 0)} 个事项。"
            )
    else:
        lines.append("- 本场无突发重排记录。")
    lines.append("")
    lines.append("## 四、闭眼快报")
    if blink_source == "provided":
        lines.append(f"- 共 {blink.get('count', 0)} 次闭眼快报，闭眼框合计 {blink.get('closed_eye_boxes', 0)} 个。")
    else:
        lines.append("- 未提供闭眼快报数据源，本场该项未统计（不造数）。")
    lines.append("")
    lines.append("## 五、救片命中率")
    if rescue_source == "provided":
        lines.append(
            f"- 尝试 {rescue.get('attempted')} 张，救回 {rescue.get('rescued')} 张，命中率 {rescue.get('hit_rate')}。"
        )
    else:
        lines.append("- 未提供救片结果数据源，本场该项未统计（不造数）。")
    lines.append("")
    lines.append("## 六、审批偏好与记忆")
    lines.append(f"- 驳回高频原因：{top_reject}。")
    if memory_written:
        lines.append("- 本场写入记忆条目：" + "、".join(
            f"`{item.get('rule_id')}`（{item.get('markdown')}）" for item in memory_written
        ))
    else:
        lines.append("- 本场未新增长期记忆条目。")
    lines.append("")
    lines.append("## 七、下一场改进建议")
    suggestions: list[str] = []
    if blockers:
        suggestions.append(
            f"锁计划前必须解决 {len(blockers)} 项高危冲突，优先处理单人摄影师时段重叠，并落实禁闪暗场的补光与器材方案。"
        )
    if warnings:
        suggestions.append("LED/彩光与大合影缓冲需在进场前完成踩点、白平衡预设与补拍窗口预留。")
    if decisions and reject_count > approve_count:
        suggestions.append(f"本场驳回 {reject_count} 张、通过 {approve_count} 张，建议在分拣阶段收紧必拍项与构图要求，减少无效出片。")
    if blink_source == "not_provided" or rescue_source == "not_provided":
        suggestions.append("建议场后统一导出闭眼快报与救片结果，补全复盘数据源，避免关键指标缺失。")
    if not suggestions:
        suggestions.append("本场无高危冲突与异常偏好，按既有节奏继续，重点保持闭眼快报与救片数据的完整记录。")
    lines.extend(f"- {item}" for item in suggestions)
    lines.append("")
    if remember:
        lines.append("## 八、已沉淀长期记忆")
        lines.extend(f"- {item}" for item in remember)
        lines.append("")
    return "\n".join(lines)


def wrap_up_action(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    status_value = args.status_file if args.status_file is not None else payload.get("status_file")
    if not isinstance(status_value, str) or not status_value.strip():
        raise SkillError("INVALID_INPUT", "status_file must be a nonempty local file path for wrap-up.")
    status_path = Path(status_value).expanduser().resolve()
    status = read_status(status_path)
    decisions = status.get("decisions", [])
    operation_dir_value = args.operation_dir if args.operation_dir is not None else payload.get("operation_dir")
    blink_value = args.blink_report if args.blink_report is not None else payload.get("blink_report")
    rescue_value = args.rescue_report if args.rescue_report is not None else payload.get("rescue_report")
    event_name = args.event_name if args.event_name is not None else payload.get("event_name")
    remember = args.remember if args.remember is not None else payload.get("remember")
    if remember is None:
        remember = []
    if not isinstance(remember, list) or any(not isinstance(item, str) for item in remember):
        raise SkillError("INVALID_INPUT", "remember must be a list of strings.")
    if event_name is not None and (not isinstance(event_name, str) or not event_name.strip()):
        raise SkillError("INVALID_INPUT", "event_name must be a nonempty string when supplied.")
    memory_path, mirror_path = resolve_memory_paths(payload, args)

    conflict_cards: list[dict[str, Any]] = []
    patches: list[dict[str, Any]] = []
    if operation_dir_value:
        plan_path = Path(operation_dir_value).expanduser() / "shot_plan.json"
        if plan_path.exists():
            try:
                plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
                conflict_cards = plan.get("conflict_cards", []) if isinstance(plan, dict) else []
                source = plan.get("source", {}) if isinstance(plan, dict) else {}
                patches = source.get("patches", []) if isinstance(source, dict) else []
            except (OSError, UnicodeError, json.JSONDecodeError):
                conflict_cards = []
                patches = []
        else:
            conflict_cards = []
            patches = []
    blink_data, blink_source = _read_optional_json(blink_value, "blink_report")
    blink = _blink_stats(blink_data)
    rescue_data, rescue_source = _read_optional_json(rescue_value, "rescue_report")
    rescue = _rescue_stats(rescue_data)

    generated_at = datetime.now(timezone.utc).isoformat()
    memory = write_memory_rules(
        memory_path, mirror_path,
        [{"decision": "wrap_up", "reason": item, "actor": None, "image_sha256": None, "image_path": None, "decided_at": generated_at} for item in remember],
        None,
    )
    note = build_retrospective(
        event_name, decisions, conflict_cards, patches, blink, rescue,
        blink_source, rescue_source, remember, memory["written"], generated_at,
    )

    output_value = args.output_dir if args.output_dir is not None else payload.get("output_dir")
    if output_value is not None and (not isinstance(output_value, str) or not output_value.strip()):
        raise SkillError("INVALID_INPUT", "output_dir must be a nonempty string when supplied.")
    if output_value:
        output_dir = Path(output_value).expanduser().resolve()
    else:
        digest = hashlib.sha256((event_name or "framedirector").encode("utf-8")).hexdigest()
        output_dir = Path("operations") / slugify(event_name, digest)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "wrap_up.md"
    json_path = output_dir / "wrap_up.json"
    for path, content in ((report_path, note.encode("utf-8")), (json_path, (json.dumps(
        {
            "event_name": event_name,
            "generated_at": generated_at,
            "summary": {
                "decision_count": len(decisions),
                "approve_count": sum(1 for d in decisions if d.get("decision") == "approve"),
                "reject_count": sum(1 for d in decisions if d.get("decision") == "reject"),
                "conflict_count": len(conflict_cards),
                "blocker_count": len([c for c in conflict_cards if c.get("severity") == "blocker"]),
                "patch_count": len(patches),
                "blink_alert_count": blink["count"],
                "blink_source": blink_source,
                "rescue_attempted": rescue["attempted"],
                "rescue_rescued": rescue["rescued"],
                "rescue_hit_rate": rescue["hit_rate"],
                "rescue_source": rescue_source,
            },
            "memory_written": memory["written"],
        },
        ensure_ascii=False, indent=2, allow_nan=False,
    ) + "\n").encode("utf-8"))):
        descriptor, temporary_name = tempfile.mkstemp(prefix=".gallery-wrap-", suffix=path.suffix, dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    return {
        "action": "wrap_up",
        "event_name": event_name,
        "operation_dir": str(operation_dir_value) if operation_dir_value else None,
        "report_file": str(report_path),
        "json_file": str(json_path),
        "summary": {
            "decision_count": len(decisions),
            "approve_count": sum(1 for d in decisions if d.get("decision") == "approve"),
            "reject_count": sum(1 for d in decisions if d.get("decision") == "reject"),
            "conflict_count": len(conflict_cards),
            "blocker_count": len([c for c in conflict_cards if c.get("severity") == "blocker"]),
            "patch_count": len(patches),
            "blink_alert_count": blink["count"],
            "blink_source": blink_source,
            "rescue_attempted": rescue["attempted"],
            "rescue_rescued": rescue["rescued"],
            "rescue_hit_rate": rescue["hit_rate"],
            "rescue_source": rescue_source,
        },
        "markdown": note,
        "memory": memory,
        "memory_written": memory["written"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--json-stdin", action="store_true", help="Read one JSON object from stdin.")
    parser.add_argument("--json-file", dest="json_file", help="Read one UTF-8 JSON object from a file.")
    parser.add_argument("--action", choices=("decide", "wrap_up"), default=None)
    parser.add_argument("--image", dest="images", action="append")
    parser.add_argument("--status-file")
    parser.add_argument("--decision", choices=sorted(VALID_DECISIONS))
    parser.add_argument("--actor")
    parser.add_argument("--reason")
    parser.add_argument("--memory-file")
    parser.add_argument("--memory-mirror")
    parser.add_argument("--operation-dir")
    parser.add_argument("--blink-report")
    parser.add_argument("--rescue-report")
    parser.add_argument("--event-name")
    parser.add_argument("--output-dir")
    parser.add_argument("--remember", action="append")
    try:
        args = parser.parse_args(argv)
        payload: dict[str, Any] = {}
        if args.json_file:
            payload.update(read_json_file(args.json_file))
        if args.json_stdin:
            payload.update(read_payload(True))
        action = args.action if args.action is not None else payload.get("action")
        if action in (None, "decide"):
            result = record_decisions(payload, args)
        elif action == "wrap_up":
            result = wrap_up_action(payload, args)
        else:
            raise SkillError("INVALID_ACTION", "action must be decide or wrap_up.")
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
