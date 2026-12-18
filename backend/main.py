"""Minimal FastAPI service for health, Skill execution, and SSE events."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .llm_client import (
    InsufficientBalanceError,
    LLMClient,
    LLMRequestError,
)
from .skill_runner import SkillRunError, run_skill
from .storage.db import (
    claim_retry_request,
    create_retry_request,
    database,
    initialize,
    load_retry_request,
    update_retry_request,
)
from .storage.state_machine import (
    InvalidTransition,
    PhotoNotFound,
    PhotoState,
    list_events,
    sanitize_event_payload,
    transition_photo,
)
from .tokenpay_oauth import get_active_api_key, router as tokenpay_router
from .pipeline.core import PROJECT_ROOT, rescue_preview, validate_image
from .pipeline.service import PhotoPipeline, _event, _write_memory_mirror, record_feedback
from .storage.state_machine import record_received


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    initialize()
    yield


app = FastAPI(title="FrameDirector API", lifespan=lifespan)
app.include_router(tokenpay_router)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
ALLOWED_UPLOAD_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff"}


async def _process_upload(path: Path, photo_id: str) -> None:
    await PhotoPipeline(
        work_dir=os.getenv("FRAMEDIRECTOR_WORK_DIR", "data/photos")
    ).process(path, registered_photo_id=photo_id)


class ChatRequest(BaseModel):
    messages: list[dict[str, Any]] = Field(min_length=1)
    model: str | None = None
    temperature: float = Field(default=0.2, ge=0, le=2)
    response_format: dict[str, Any] | None = None


class SessionInitialize(BaseModel):
    event_name: str
    agenda: dict[str, Any]


class DecisionRequest(BaseModel):
    decision: str
    reason: str
    expected_state: str = "PENDING_REVIEW"


class PublishRequest(BaseModel):
    expected_state: str = "APPROVED"


class PlanPatchRequest(BaseModel):
    change: str = Field(min_length=3)
    base_agenda: dict[str, Any] | None = None


class WrapUpRequest(BaseModel):
    remember: list[str] = Field(default_factory=list)


def _photo_dict(row: Any) -> dict[str, Any]:
    value = dict(row)
    for field in ("metadata_json", "fast_result_json", "vlm_result_json", "memory_rule_ids_json"):
        raw = value.pop(field, None)
        try:
            value[field.removesuffix("_json")] = json.loads(raw) if raw else None
        except (TypeError, json.JSONDecodeError):
            value[field.removesuffix("_json")] = None
    return value


def _record_event(event_type: str, payload: dict[str, Any], *, reason: str | None = None) -> int:
    with database() as connection:
        cursor = connection.execute(
            "INSERT INTO events(event_type,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?)",
            (event_type, "operator", reason, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
        )
        return int(cursor.lastrowid)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "storage": "sqlite-wal"}


@app.post("/api/session/initialize")
async def initialize_session(body: SessionInitialize) -> dict[str, Any]:
    conflicts = _audit_plan(body.agenda)
    blockers = [card for card in conflicts if card["severity"] == "blocker"]
    if blockers:
        raise HTTPException(
            status_code=409,
            detail={"code": "plan_conflicts", "conflicts": conflicts},
        )
    now = datetime.now(timezone.utc).isoformat()
    stages = body.agenda.get("stages", [])
    current = stages[0].get("id") if stages and isinstance(stages[0], dict) else None
    with database() as connection:
        connection.execute(
            """INSERT INTO app_session(id,event_name,agenda_json,current_stage_id,initialized_at,updated_at)
            VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            event_name=excluded.event_name, agenda_json=excluded.agenda_json,
            current_stage_id=excluded.current_stage_id, initialized_at=excluded.initialized_at,
            updated_at=excluded.updated_at""",
            (body.event_name, json.dumps(body.agenda, ensure_ascii=False), current, now, now),
        )
    _record_event("session.initialized", {"event_name": body.event_name, "stages": len(stages)})
    return {"session": {"event_name": body.event_name}, "stages": stages}


@app.get("/api/session")
async def get_session() -> dict[str, Any]:
    with database() as connection:
        row = connection.execute("SELECT * FROM app_session WHERE id=1").fetchone()
        photos = connection.execute(
            "SELECT stage_id,classification,COUNT(*) AS count FROM photos GROUP BY stage_id,classification"
        ).fetchall()
    if row is None:
        return {"event_name": None, "agenda": {}, "current_stage_id": None, "quotas": []}
    return {
        "event_name": row["event_name"],
        "agenda": json.loads(row["agenda_json"]),
        "current_stage_id": row["current_stage_id"],
        "quotas": [dict(item) for item in photos],
    }


@app.post("/api/stages/{stage_id}/patrol")
async def patrol_stage(stage_id: str) -> dict[str, Any]:
    with database() as connection:
        session = connection.execute("SELECT agenda_json FROM app_session WHERE id=1").fetchone()
        rows = connection.execute(
            "SELECT * FROM photos WHERE stage_id=? ORDER BY created_at",
            (stage_id,),
        ).fetchall()
    agenda = json.loads(session["agenda_json"]) if session else {}
    stage = next(
        (item for item in agenda.get("stages", []) if item.get("id", item.get("stage_id")) == stage_id),
        None,
    )
    if stage is None:
        raise HTTPException(status_code=404, detail={"code": "stage_not_found"})
    required = set(stage.get("must_haves", []))
    covered: set[str] = set()
    for row in rows:
        try:
            result = json.loads(row["vlm_result_json"] or "{}")
            covered.update(result.get("must_have_hits", []))
        except (TypeError, json.JSONDecodeError):
            continue
    missing = sorted(required - covered)
    target = int(stage.get("target_count", stage.get("quota", 0)) or 0)
    qualified = sum(row["classification"] in {"KEEP", "RESCUE"} for row in rows)
    rescue_candidates = [
        row for row in rows
        if row["classification"] == "RESCUE" and row["normalized_path"]
        and not row["preview_path"] and row["state"] in {"RESCUE", "VLM_SCORED"}
    ]
    rescues = []
    for row in rescue_candidates:
        preview = Path(os.getenv("FRAMEDIRECTOR_WORK_DIR", "data/photos")) / "previews" / f"{row['id']}-patrol.jpg"
        outcome = await asyncio.to_thread(rescue_preview, Path(row["normalized_path"]), preview)
        if outcome.get("rescued"):
            try:
                transition_photo(
                    row["id"], PhotoState.RESCUED, expected_state=row["state"],
                    actor="stage_patrol", payload=outcome,
                )
                transition_photo(
                    row["id"], PhotoState.CRITIC_PASS, expected_state=PhotoState.RESCUED,
                    actor="stage_patrol", payload=outcome["critic"],
                )
                with database() as connection:
                    connection.execute(
                        "UPDATE photos SET preview_path=?,updated_at=? WHERE id=?",
                        (str(preview), datetime.now(timezone.utc).isoformat(), row["id"]),
                    )
            except InvalidTransition:
                preview.unlink(missing_ok=True)
                outcome = {"rescued": False, "reason": "state_changed_during_patrol", "rollback": True}
        else:
            _event("photo.patrol_rescue_rolled_back", photo_id=row["id"],
                   reason=outcome.get("reason"), payload=outcome)
        rescues.append({"photo_id": row["id"], **outcome})
    event_id = None
    if missing or (target and qualified < target):
        event_id = _event(
            "session.gap_alert",
            reason="stage_coverage_gap",
            payload={"stage_id": stage_id, "missing_must_haves": missing,
                     "qualified_count": qualified, "target_count": target},
        )
    return {
        "stage_id": stage_id, "missing_must_haves": missing,
        "qualified_count": qualified, "target_count": target,
        "gap_alert_event_id": event_id, "rescue_results": rescues,
    }


@app.get("/api/photos")
async def list_photos(
    stage_id: str | None = None,
    classification: str | None = None,
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    after_id: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    clauses, values = [], []
    for column, value in (("stage_id", stage_id), ("classification", classification), ("state", state)):
        if value is not None:
            clauses.append(f"{column}=?")
            values.append(value)
    if after_id:
        clauses.append("rowid>?")
        values.append(after_id)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with database() as connection:
        rows = connection.execute(
            f"SELECT rowid AS cursor,* FROM photos{where} ORDER BY rowid LIMIT ?",
            (*values, limit + 1),
        ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_photo_dict(row) for row in rows],
        "next_after_id": int(rows[-1]["cursor"]) if more and rows else None,
    }


@app.get("/api/bursts")
async def list_bursts(stage_id: str | None = None) -> dict[str, Any]:
    clauses = ["fast_result_json IS NOT NULL"]
    params: list[Any] = []
    if stage_id:
        clauses.append("stage_id=?")
        params.append(stage_id)
    with database() as connection:
        rows = connection.execute(
            f"SELECT id,stage_id,capture_time,fast_result_json FROM photos WHERE {' AND '.join(clauses)} ORDER BY capture_time,id",
            params,
        ).fetchall()
    groups: dict[tuple[str | None, str], list[str]] = {}
    for row in rows:
        try:
            hint = json.loads(row["fast_result_json"]).get("duplicate_hint")
        except (TypeError, json.JSONDecodeError):
            hint = None
        if hint:
            groups.setdefault((row["stage_id"], hint[:8]), []).append(row["id"])
    return {
        "items": [
            {"stage_id": key[0], "burst_hint": key[1], "photo_ids": photo_ids}
            for key, photo_ids in groups.items() if len(photo_ids) > 1
        ]
    }


@app.get("/api/photos/{photo_id}")
async def get_photo(photo_id: str) -> dict[str, Any]:
    with database() as connection:
        row = connection.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        rules = connection.execute(
            "SELECT id,revision,rule_json,markdown_text FROM memory_rules WHERE source_photo_id=? ORDER BY created_at",
            (photo_id,),
        ).fetchall()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"})
    photo = _photo_dict(row)
    photo["memory_rules"] = [
        {"rule_id": item["id"], "revision": item["revision"],
         "rule": json.loads(item["rule_json"]), "markdown": item["markdown_text"]}
        for item in rules
    ]
    return photo


@app.get("/api/photos/{photo_id}/events")
async def photo_events(photo_id: str, after_id: int = Query(default=0, ge=0)) -> dict[str, Any]:
    with database() as connection:
        exists = connection.execute("SELECT 1 FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"})
    return {"items": [item for item in list_events(after_id=after_id) if item["photo_id"] == photo_id]}


@app.post("/api/photos/{photo_id}/blink-report")
async def blink_report(photo_id: str) -> dict[str, Any]:
    with database() as connection:
        row = connection.execute("SELECT fast_result_json FROM photos WHERE id=?", (photo_id,)).fetchone()
        event = connection.execute(
            "SELECT id,payload_json FROM events WHERE photo_id=? AND event_type='photo.blink_alert' ORDER BY id DESC LIMIT 1",
            (photo_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"})
    if event is None:
        raise HTTPException(status_code=404, detail={"code": "blink_alert_not_found"})
    payload = json.loads(event["payload_json"])
    fast = json.loads(row["fast_result_json"] or "{}")
    return {
        "photo_id": photo_id,
        "annotated_thumbnail_path": payload.get("thumbnail_url"),
        "closed_eye_boxes": payload.get("closed_eye_boxes", []),
        "next_reshoot_at": payload.get("next_reshoot_at"),
        "event_id": event["id"],
        "detector_status": (fast.get("face_detection") or {}).get("status"),
    }


@app.post("/api/photos/{photo_id}/decision")
async def decide_photo(photo_id: str, body: DecisionRequest) -> dict[str, Any]:
    if body.decision not in {"approve", "reject"} or body.expected_state != "PENDING_REVIEW":
        raise HTTPException(status_code=422, detail={"code": "invalid_decision"})
    try:
        result = await asyncio.to_thread(record_feedback, photo_id, body.decision, body.reason)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"}) from exc
    except (ValueError, InvalidTransition) as exc:
        raise HTTPException(status_code=409, detail={"code": "state_conflict", "message": str(exc)}) from exc
    return {"photo": await get_photo(photo_id), "memory_updates": [result], "event_id": result["event_id"]}


@app.post("/api/photos/{photo_id}/publish")
async def publish_photo(photo_id: str, body: PublishRequest) -> dict[str, Any]:
    if body.expected_state != "APPROVED":
        raise HTTPException(status_code=422, detail={"code": "expected_state_must_be_approved"})
    try:
        row = await asyncio.to_thread(
            transition_photo, photo_id, PhotoState.PUBLISHED,
            expected_state=PhotoState.APPROVED, actor="gallery",
        )
    except PhotoNotFound as exc:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"}) from exc
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail={"code": "approval_required", "message": str(exc)}) from exc
    with database() as connection:
        event = connection.execute(
            "SELECT id FROM events WHERE photo_id=? AND to_state='PUBLISHED' ORDER BY id DESC LIMIT 1",
            (photo_id,),
        ).fetchone()
    return {"photo_id": photo_id, "state": row["state"], "event_id": event["id"]}


@app.get("/live")
async def live_gallery() -> dict[str, Any]:
    with database() as connection:
        rows = connection.execute(
            "SELECT * FROM photos WHERE state='PUBLISHED' ORDER BY updated_at DESC"
        ).fetchall()
    return {"items": [_photo_dict(row) for row in rows]}


@app.post("/api/photos/{photo_id}/export-xmp")
async def export_photo_xmp(photo_id: str) -> dict[str, Any]:
    with database() as connection:
        row = connection.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        session = connection.execute("SELECT agenda_json FROM app_session WHERE id=1").fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "photo_not_found"})
    agenda = json.loads(session["agenda_json"]) if session else {}
    must_haves: list[str] = []
    for stage in agenda.get("stages", []):
        if stage.get("id") == row["stage_id"]:
            must_haves = stage.get("must_haves", [])
            break
    from .pipeline.core import export_xmp
    sidecar = await asyncio.to_thread(
        export_xmp, Path(row["normalized_path"] or row["source_path"]),
        classification=row["classification"] or "UNKNOWN", stage_id=row["stage_id"],
        must_haves=must_haves,
    )
    return {"photo_id": photo_id, "xmp_path": str(sidecar), "stars": 0, "label": "None", "keywords": must_haves}


@app.get("/api/costs")
async def costs(photo_id: str | None = None) -> dict[str, Any]:
    with database() as connection:
        where = " WHERE photo_id=?" if photo_id else ""
        values = (photo_id,) if photo_id else ()
        rows = connection.execute(f"SELECT * FROM cost_records{where}", values).fetchall()
    priced = [row for row in rows if row["amount"] is not None and row["currency"]]
    currencies = {row["currency"] for row in priced}
    total = None
    if priced and len(currencies) == 1:
        total = str(sum((float(row["amount"]) for row in priced), 0.0))
    return {
        "calls": len(rows), "priced_calls": len(priced),
        "input_tokens": sum(row["input_tokens"] or 0 for row in rows) if rows else None,
        "output_tokens": sum(row["output_tokens"] or 0 for row in rows) if rows else None,
        "total_cost": total, "currency": next(iter(currencies)) if len(currencies) == 1 else None,
        "pricing_status": "priced" if total is not None else "unpriced",
        "per_photo": [],
    }


def _audit_plan(agenda: dict[str, Any]) -> list[dict[str, Any]]:
    stages = agenda.get("stages", [])
    cards: list[dict[str, Any]] = []
    for stage in stages:
        text = json.dumps(stage, ensure_ascii=False).casefold()
        if any(term in text for term in ("禁闪", "禁止闪光", "no flash")) and any(
            term in text for term in ("暗场", "低照度", "low light")
        ):
            cards.append({"code": "flash_low_light_conflict", "severity": "blocker",
                          "stage_id": stage.get("id"), "message": "禁闪条件与暗场低照度同时出现，需确认补光方案。"})
        if any(term in text for term in ("led", "大屏", "彩光", "死光")):
            cards.append({"code": "lighting_risk", "severity": "warning",
                          "stage_id": stage.get("id"), "message": "LED 大屏或彩色舞台光可能造成频闪、偏色或肤色异常。"})
        if any(term in text for term in ("大合影", "全体合影", "group photo")) and not stage.get("buffer_minutes"):
            cards.append({"code": "group_photo_zero_buffer", "severity": "warning",
                          "stage_id": stage.get("id"), "message": "大合影没有明确缓冲时间。"})
    locations: dict[str, list[dict[str, Any]]] = {}
    for stage in stages:
        if stage.get("photographer_count", 1) == 1 and stage.get("start") and stage.get("end"):
            locations.setdefault(str(stage["start"]), []).append(stage)
    for start, overlaps in locations.items():
        venues = {item.get("venue") for item in overlaps if item.get("venue")}
        if len(overlaps) > 1 and len(venues) > 1:
            cards.append({"code": "single_photographer_overlap", "severity": "blocker",
                          "start": start, "stage_ids": [item.get("id") for item in overlaps],
                          "message": "单人摄影师在同一时段被安排到多个会场。"})
    return cards


@app.post("/api/plan/audit")
async def audit_plan(body: dict[str, Any]) -> dict[str, Any]:
    agenda = body.get("agenda", body)
    if not isinstance(agenda, dict) or not isinstance(agenda.get("stages", []), list):
        raise HTTPException(status_code=422, detail={"code": "invalid_agenda"})
    cards = _audit_plan(agenda)
    return {"valid": not any(card["severity"] == "blocker" for card in cards), "conflicts": cards}


@app.post("/api/plan/patch")
async def patch_plan(body: PlanPatchRequest) -> dict[str, Any]:
    with database() as connection:
        row = connection.execute("SELECT agenda_json FROM app_session WHERE id=1").fetchone()
    before = body.base_agenda if body.base_agenda is not None else (
        json.loads(row["agenda_json"]) if row else {}
    )
    after = json.loads(json.dumps(before))
    stages = after.get("stages", [])
    text = body.change.casefold()
    minutes = 20 if "20" in text else 0
    if "拖堂" in text and minutes:
        for stage in stages:
            if stage.get("start") and stage.get("end"):
                for key in ("start", "end"):
                    try:
                        parsed = datetime.strptime(stage[key], "%H:%M") + timedelta(minutes=minutes)
                        stage[key] = parsed.strftime("%H:%M")
                    except (ValueError, TypeError):
                        pass
        after.setdefault("risks", []).append("议程拖堂导致下游时间整体顺延，请现场确认。")
    if "下雨" in text or "室外" in text or "大厅" in text:
        for stage in stages:
            if "合影" in json.dumps(stage, ensure_ascii=False):
                stage["venue"] = "大厅"
                stage["flash_allowed"] = False
                stage.setdefault("risks", []).append("雨天转入大厅；禁闪条件待现场确认曝光方案。")
    diff = {"change": body.change, "before": before, "after": after}
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE app_session SET agenda_json=?,updated_at=? WHERE id=1",
            (json.dumps(after, ensure_ascii=False), now),
        )
        cursor = connection.execute(
            "INSERT INTO events(event_type,actor,reason,payload_json,created_at) VALUES('plan.patched','operator',?,?,?)",
            (body.change, json.dumps(diff, ensure_ascii=False), now),
        )
        connection.commit()
    return {"diff": diff, "event_id": cursor.lastrowid, "conflicts": _audit_plan(after)}


@app.post("/api/event/wrap-up")
async def wrap_up(body: WrapUpRequest) -> dict[str, Any]:
    with database() as connection:
        events = connection.execute("SELECT event_type,reason,payload_json,created_at FROM events ORDER BY id").fetchall()
        session = connection.execute("SELECT event_name,memory_markdown_path FROM app_session WHERE id=1").fetchone()
        rules = connection.execute(
            "SELECT id,revision,markdown_text AS markdown FROM memory_rules WHERE active=1 ORDER BY created_at"
        ).fetchall()
        photos = connection.execute(
            "SELECT classification,state,COUNT(*) AS count FROM photos GROUP BY classification,state"
        ).fetchall()
        for memo in body.remember:
            rule_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO memory_rules(id,rule_json,markdown_text,active,revision,created_at,updated_at) VALUES(?,?,?,1,1,?,?)",
                (rule_id, json.dumps({"lesson": memo}, ensure_ascii=False), memo, datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()),
            )
        if body.remember:
            rules = connection.execute(
                "SELECT id,revision,markdown_text AS markdown FROM memory_rules WHERE active=1 ORDER BY created_at"
            ).fetchall()
    counts = [dict(item) for item in photos]
    activity = [dict(item) for item in events]
    note = "\n".join([
        f"# {session['event_name'] if session else '本场'}摄影复盘笔记",
        "",
        f"生成时间：{datetime.now(timezone.utc).isoformat()}",
        "",
        "## 照片结果",
        *[f"- {item['classification'] or '未分类'} / {item['state']}: {item['count']} 张" for item in counts],
        "",
        "## 事件记录",
        *[f"- {item['created_at']} `{item['event_type']}`: {item['reason'] or item['payload_json']}" for item in activity],
        "",
        "## 写入长期记忆",
        *[f"- {item}" for item in body.remember],
    ])
    if body.remember and session:
        _write_memory_mirror(session["memory_markdown_path"], [dict(item) for item in rules])
    return {"markdown": note, "memory_written": len(body.remember), "event_count": len(activity)}


@app.post("/api/photos/upload", status_code=202)
async def upload_photo(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise HTTPException(status_code=400, detail={"code": "unsupported_format"})

    upload_dir = PROJECT_ROOT / "incoming_photos"
    upload_dir.mkdir(parents=True, exist_ok=True)
    destination = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    digest = hashlib.sha1()
    size = 0
    try:
        with destination.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail={"code": "file_too_large"})
                digest.update(chunk)
                output.write(chunk)
        try:
            await asyncio.to_thread(validate_image, destination)
        except Exception as exc:
            _event(
                "photo.ingest_rejected",
                reason=str(exc),
                payload={"filename": Path(file.filename or "upload").name},
            )
            code = "unsupported_format" if str(exc).startswith("unsupported_format:") else "decode_failed"
            raise HTTPException(status_code=400, detail={"code": code, "message": str(exc)}) from exc

        photo_id, created = record_received(
            digest.hexdigest(),
            str(destination),
            metadata={"ingest": "upload_api", "bytes": size},
        )
        if not created:
            destination.unlink(missing_ok=True)
            return {"photo_id": photo_id, "state": "existing", "duplicate": True}

        background_tasks.add_task(_process_upload, destination, photo_id)
        return {"photo_id": photo_id, "state": "RECEIVED", "duplicate": False}
    except HTTPException:
        destination.unlink(missing_ok=True)
        raise
    except OSError as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail={"code": "upload_storage_failed"}) from exc
    finally:
        await file.close()


@app.post("/api/skills/{skill_name}/run")
async def run_skill_endpoint(
    skill_name: str,
    payload: dict[str, Any],
) -> JSONResponse:
    try:
        result = await asyncio.to_thread(run_skill, skill_name, payload)
    except SkillRunError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "ok": False,
                "skill": skill_name,
                "error": {"code": exc.code, "message": exc.message},
                "stdout": exc.stdout,
                "stderr": exc.stderr,
                "exit_code": exc.exit_code,
            },
        )

    response: dict[str, Any] = {
        "ok": result.exit_code == 0,
        "skill": skill_name,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "exit_code": result.exit_code,
    }
    if result.exit_code != 0:
        response["error"] = {
            "code": "skill_failed",
            "message": f"Skill '{skill_name}' exited with code {result.exit_code}.",
        }

    return JSONResponse(
        status_code=200 if result.exit_code == 0 else 502,
        content=response,
    )


@app.post("/api/llm/chat")
async def llm_chat(body: ChatRequest) -> JSONResponse:
    try:
        client = LLMClient.from_env(api_key_override=get_active_api_key())
        result = await client.chat(
            body.messages,
            model=body.model,
            temperature=body.temperature,
            response_format=body.response_format,
        )
    except LLMRequestError as exc:
        if exc.needs_top_up and exc.request_payload is not None:
            request_id = secrets.token_urlsafe(18)
            _store_retry_request(request_id, exc)
            return JSONResponse(
                status_code=402,
                content={
                    "error": {
                        "code": "insufficient_balance",
                        "message": str(exc),
                        "recovery_action": "top_up_balance",
                        "request_id": request_id,
                        "retry_url": f"/api/llm/retry/{request_id}",
                    }
                },
            )
        return JSONResponse(
            status_code=exc.status_code or 502,
            content={
                "error": {
                    "code": "model_request_failed",
                    "message": str(exc),
                    "recovery_action": exc.recovery_action,
                }
            },
        )
    except (ValueError, RuntimeError) as exc:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "model_not_configured", "message": str(exc)}},
        )
    return JSONResponse(
        content={
            "content": result.content,
            "model": result.model,
            "dev_fallback": result.is_fallback,
        }
    )


@app.post("/api/llm/retry/{request_id}")
async def retry_llm_chat(request_id: str) -> JSONResponse:
    entry = claim_retry_request(request_id)
    if entry is None:
        existing = load_retry_request(request_id)
        if existing and existing["status"] == "RETRYING":
            return JSONResponse(
                status_code=409,
                content={
                    "error": {
                        "code": "retry_in_progress",
                        "message": "This saved model request is already being retried.",
                        "request_id": request_id,
                    }
                },
            )
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "retry_expired",
                    "message": "The saved request is missing or expired. Submit it again.",
                }
            },
        )
    request_payload = entry["request_payload"]
    previous_error = LLMRequestError(
        str(entry.get("last_error") or "Retrying saved request after TokenPay recovery."),
        status_code=402,
        recovery_action="top_up_balance",
        request_payload=request_payload,  # type: ignore[arg-type]
    )
    try:
        client = LLMClient.from_env(api_key_override=get_active_api_key())
        result = await client.retry(previous_error)
    except LLMRequestError as exc:
        update_retry_request(
            request_id,
            "PENDING_PAYMENT" if exc.needs_top_up else "FAILED",
            last_error=str(exc),
        )
        return JSONResponse(
            status_code=402 if exc.needs_top_up else (exc.status_code or 502),
            content={
                "error": {
                    "code": (
                        "insufficient_balance"
                        if exc.needs_top_up
                        else "model_request_failed"
                    ),
                    "message": str(exc),
                    "recovery_action": exc.recovery_action,
                    "request_id": request_id,
                }
            },
        )
    except (ValueError, RuntimeError) as exc:
        update_retry_request(
            request_id,
            "PENDING_PAYMENT",
            last_error=str(exc),
        )
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "model_not_configured", "message": str(exc)}},
        )
    update_retry_request(request_id, "COMPLETE")
    return JSONResponse(
        content={
            "content": result.content,
            "model": result.model,
            "dev_fallback": result.is_fallback,
        }
    )


def _store_retry_request(request_id: str, error: LLMRequestError) -> None:
    if error.request_payload is None:
        raise ValueError("Cannot persist a retry request without its request payload.")
    model = str(error.request_payload.get("model", ""))
    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=30)
    ).isoformat()
    create_retry_request(
        request_id,
        error.request_payload,
        model,
        expires_at,
        str(error),
    )


async def _event_stream(request: Request, after_id: int) -> AsyncIterator[str]:
    cursor = after_id
    keepalive_at = asyncio.get_running_loop().time() + 15
    while not await request.is_disconnected():
        events = await asyncio.to_thread(list_events, after_id=cursor, limit=200)
        for event in events:
            cursor = int(event["id"])
            try:
                payload = json.loads(str(event["payload_json"]))
            except (TypeError, json.JSONDecodeError):
                payload = {}
            payload = sanitize_event_payload(payload)
            data = {
                **(payload if isinstance(payload, dict) else {"details": payload}),
                "event_id": cursor,
                "photo_id": event["photo_id"],
                "from_state": event["from_state"],
                "to_state": event["to_state"],
                "reason": event["reason"],
            }
            yield (
                f"id: {cursor}\n"
                f"event: {event['event_type']}\n"
                f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )
        now = asyncio.get_running_loop().time()
        if not events and now >= keepalive_at:
            yield ": keep-alive\n\n"
            keepalive_at = now + 15
        if not events:
            await asyncio.sleep(0.5)


@app.get("/api/events/stream")
async def events_stream(
    request: Request,
    after_id: int = Query(default=0, ge=0),
) -> StreamingResponse:
    header_cursor = request.headers.get("last-event-id")
    if header_cursor:
        try:
            after_id = int(header_cursor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Last-Event-ID must be an integer.") from exc
        if after_id < 0:
            raise HTTPException(status_code=400, detail="Last-Event-ID must be nonnegative.")
    return StreamingResponse(
        _event_stream(request, after_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
