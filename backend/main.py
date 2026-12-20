'''Minimal FastAPI service for health, Skill execution, and SSE events.'''

from __future__ import annotations
import asyncio
import hashlib
import json
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from datetime import (datetime, timedelta, timezone)
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote
from fastapi import (BackgroundTasks, FastAPI, File, HTTPException, Query, Request, UploadFile)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.staticfiles import StaticFiles
from .llm_client import (InsufficientBalanceError, LLMClient, LLMRequestError)
from .skill_runner import SkillRunError, run_skill
from .storage.db import (claim_retry_request, create_retry_request, database, initialize, load_retry_request, update_retry_request)
from .storage.state_machine import (InvalidTransition, PhotoNotFound, PhotoState, list_events, sanitize_event_payload, transition_photo)
from .tokenpay_oauth import get_active_api_key, router as tokenpay_router
from .pipeline.core import (PROJECT_ROOT, validate_image, warm_face_landmarker)
from .pipeline.service import (PhotoPipeline, _event, _write_memory_mirror, record_feedback)
from .pipeline import blink_report as pipeline_blink_report, patrol_stage as run_stage_patrol
from .storage.state_machine import record_received

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if os.getenv('PUBLIC_BASE_URL') and not os.getenv('DIRECTOR_ACCESS_KEY','').strip():
        raise RuntimeError('公网部署必须设置 DIRECTOR_ACCESS_KEY')
    initialize()
    app.state.public_frames={}
    WORK_DIR.mkdir(parents=True,exist_ok=True)
    INCOMING_DIR.mkdir(parents=True,exist_ok=True)
    await asyncio.to_thread(warm_face_landmarker)
    pipeline = PhotoPipeline(incoming_dir=INCOMING_DIR, work_dir=WORK_DIR, max_concurrency=int(os.getenv('FRAMEDIRECTOR_VLM_CONCURRENCY', '4')))
    pipeline.recover = wait_for_recovery
    # Keep WAL open between short transactions to avoid checkpointing on each last close.
    from .storage.db import connect
    anchor=connect()
    watcher = asyncio.create_task(pipeline.watch())
    app.state.photo_pipeline = pipeline
    try:
        yield
    finally:
        anchor.close()
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
        for task in list(getattr(app.state, 'upload_tasks', set())):
            task.cancel()
        if getattr(app.state, 'upload_tasks', None):
            await asyncio.gather(*app.state.upload_tasks, return_exceptions=True)

app = FastAPI(title='FrameDirector API', lifespan=lifespan)
from .access import install
from .gallery import prepare
from .pipeline.core import FACE_STATUS
from .tokenpay_oauth import oauth_status
from .llm_client import LLMSettings, LLMConfigurationError
install(app)
app.include_router(tokenpay_router)

@app.get("/favicon.ico",include_in_schema=False)
async def favicon():
    from fastapi import Response
    return Response(status_code=204)
MAX_UPLOAD_BYTES = 52428800
ALLOWED_UPLOAD_SUFFIXES = {'.jpg', '.png', '.tif', '.heic', '.heif', '.jpeg', '.tiff', '.webp'}
FRONTEND_DIR = PROJECT_ROOT / 'frontend'
def _configured_directory(name, default):
    path = Path(os.getenv(name, default)).expanduser()
    return (PROJECT_ROOT / path).resolve() if not path.is_absolute() else path.resolve()

WORK_DIR = _configured_directory('FRAMEDIRECTOR_WORK_DIR', 'data/photos')
INCOMING_DIR = _configured_directory('FRAMEDIRECTOR_INCOMING_DIR', 'incoming_photos')

app.mount('/assets', StaticFiles(directory=FRONTEND_DIR, check_dir=False), name='frontend-assets')
app.mount(
    '/media/photos',
    StaticFiles(directory=WORK_DIR, check_dir=False),
    name='photo-media',
)
app.mount(
    '/media/incoming',
    StaticFiles(directory=INCOMING_DIR, check_dir=False),
    name='incoming-media',
)


@app.get('/', include_in_schema=False)
async def director_console() -> FileResponse:
    return FileResponse(FRONTEND_DIR / 'index.html', media_type='text/html')

@app.get("/api/live/qr",include_in_schema=False)
def gallery_qr(request: Request):
    from fastapi import Response
    import io,qrcode
    base=os.getenv("PUBLIC_BASE_URL","").strip().rstrip("/") or str(request.base_url).rstrip("/")
    buf=io.BytesIO()
    qrcode.make(base+"/live").save(buf,format="PNG")
    return Response(buf.getvalue(),media_type="image/png")

@app.get('/live', include_in_schema=False)
@app.get('/live/kiosk', include_in_schema=False)
async def live_gallery_page() -> FileResponse:
    return FileResponse(FRONTEND_DIR / 'live.html', media_type='text/html')

def _asset_response(name):
    return FileResponse(FRONTEND_DIR / name)

def _asset_endpoint(name):
    async def serve_asset():
        return _asset_response(name)
    return serve_asset

for _asset_name in ('app.css', 'app.js', 'live.css', 'live.js', 'tokens.css'):
    app.add_api_route(
        f'/{_asset_name}',
        _asset_endpoint(_asset_name),
        methods=['GET'],
        include_in_schema=False,
        name=f'root_asset_{_asset_name.replace(".", "_")}',
    )

@app.get("/media/public/{name}",include_in_schema=False)
def public_image(name: str,request: Request):
    from fastapi import Response
    if not re.fullmatch(r"[0-9a-f]{64}\.(jpg|webp)",name):
        raise HTTPException(404)
    with database() as db:
        found = db.execute("""SELECT 1 FROM renditions r JOIN photos p ON p.id=r.photo_id
            WHERE (r.hd=? OR r.thumb=?) AND p.state='PUBLISHED' LIMIT 1""",(name,name)).fetchone()
    if not found:
        raise HTTPException(404)
    headers={"Cache-Control":"public, max-age=31536000, immutable","ETag":'"'+name.split('.')[0]+'"'}
    if request.headers.get("if-none-match")==headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return FileResponse(WORK_DIR/"renditions"/name,headers=headers)

@app.get('/media/{media_path:path}', include_in_schema=False)
async def media_fallback(media_path: str) -> FileResponse:
    requested = Path(media_path)
    if not requested.parts or requested.parts[0] not in {'photos', 'incoming'}:
        raise HTTPException(status_code=404, detail='Media not found.')
    root = WORK_DIR if requested.parts[0] == 'photos' else INCOMING_DIR
    relative = Path(*requested.parts[1:])
    target = (root / relative).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail='Media not found.')
    return FileResponse(target)

def _media_url(path_value):
    if not path_value:
        return None
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        return None
    for root, prefix in ((WORK_DIR, '/media/photos/'), (INCOMING_DIR, '/media/incoming/')):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        return prefix + quote(relative.as_posix(), safe='/')
    return None


def _photo_media_urls(photo_id, normalized_path, source_path, preview_path):
    """Return standard POSIX /media/* web URL fields for one serialized photo."""
    return {
        'image_url': _media_url(normalized_path) or _media_url(source_path),
        'rescued_url': _media_url(preview_path),
        'blink_annotated_url': (
            _media_url(str(WORK_DIR / 'alerts' / f'{photo_id}.jpg'))
            if photo_id
            else None
        ),
    }

async def _process_upload(path, photo_id):
    pipeline = getattr(app.state, 'photo_pipeline', None)
    if pipeline is None:
        pipeline = PhotoPipeline(work_dir=WORK_DIR, max_concurrency=int(os.getenv('FRAMEDIRECTOR_VLM_CONCURRENCY', '4')))
    await pipeline.process(path, registered_photo_id=photo_id)

def _schedule_upload(path, photo_id):
    task = asyncio.create_task(_process_upload(path, photo_id))
    tasks = getattr(app.state, 'upload_tasks', None)
    if tasks is None:
        tasks = set()
        app.state.upload_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)

class ChatRequest(BaseModel):
    messages: 'list[dict[str, Any]]' = Field(min_length=1)
    model: 'str | None' = None
    temperature: 'float' = Field(default=0.2, ge=0, le=2)
    response_format: 'dict[str, Any] | None' = None

_EVENT_NAME_LABELS = r"(?:活动名称|活动|event name|event)"
_EVENT_NAME_LABEL_STOP = (
    r"(?:[，,；;|]"
    r"|摄影师|摄影|器材|设备|场地|地点|时间|备注"
    r"|venue|equipment|buffer|photographer|date|time|note)"
)
_DEFAULT_EVENT_NAME = 'HackFlows S1 · 青岛'


def _valid_title(value):
    if isinstance(value,str) and not re.match(r"^(?:摄影师|器材|场地|备注|未命名活动|议程$|流程$|\d{1,2}:)",value.strip()):
        return value.strip() or None

def _extract_event_name(source: str) -> str | None:
    for line in (source or '').splitlines():
        match = re.search(
            rf"^\s*{_EVENT_NAME_LABELS}\s*[:：]\s*((?:(?!{_EVENT_NAME_LABEL_STOP}).)+)",
            line,
            flags=re.IGNORECASE,
        )
        if match:
            name = match.group(1).strip()
            if name:
                return _valid_title(name)
    heading = next(
        (
            re.sub(r'^\s{0,3}#{1,6}\s+', '', line).strip()
            for line in (source or '').splitlines()
            if re.match(r'^\s{0,3}#{1,6}\s+\S', line)
        ),
        None,
    )
    return _valid_title(heading)


class SessionInitialize(BaseModel):
    event_name: 'str | None' = None
    agenda: 'dict[str, Any]'

class StageRestoreRequest(BaseModel):
    restore_to_stage_id: str = Field(min_length=1)
    expected_current_stage_id: str = Field(min_length=1)

class DecisionRequest(BaseModel):
    decision: 'str'
    reason: 'str'
    expected_state: 'str' = 'PENDING_REVIEW'

class PublishRequest(BaseModel):
    expected_state: 'str' = 'APPROVED'

class PlanPatchRequest(BaseModel):
    change: 'str' = Field(min_length=3)
    base_agenda: 'dict[str, Any] | None' = None

class ConflictAudit(BaseModel):
    conflicts: 'list[dict[str, Any]]' = Field(default_factory=list)

class WrapUpRequest(BaseModel):
    remember: 'list[str]' = Field(default_factory=list)

def _photo_dict(row):
    value = dict(row)
    for field in ('metadata_json', 'fast_result_json', 'vlm_result_json', 'memory_rule_ids_json'):
        raw = value.pop(field, None)
        try:
            value[field.removesuffix('_json')] = json.loads(raw) if raw else None
        except (TypeError, json.JSONDecodeError):
            value[field.removesuffix('_json')] = None
            continue
    value.update(_photo_media_urls(
        value.get('id'),
        value.get('normalized_path'),
        value.get('source_path'),
        value.get('preview_path'),
    ))
    for field in ('normalized_path', 'source_path', 'preview_path'):
        value.pop(field, None)
    return value

def _record_event(event_type, payload, *, reason=None):
    with database() as connection:
        cursor = connection.execute('INSERT INTO events(event_type,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?)', (event_type, 'operator', reason, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat()))
        return int(cursor.lastrowid)

@app.get('/api/health')
async def health():
    with database() as db:
        row = db.execute("""SELECT COUNT(*),AVG(json_extract(fast_result_json,'$.elapsed_ms')),AVG(json_extract(fast_result_json,'$.blink_elapsed_ms'))
            FROM photos WHERE fast_result_json IS NOT NULL""").fetchone()
    try:
        settings = LLMSettings.from_env()
        ready = settings.base_url and settings.model and (settings.api_key or settings.provider=="local") and (settings.provider!="tokendance" or settings.app_url)
        vlm = "configured" if ready else "not_configured"
    except LLMConfigurationError:
        vlm = "not_configured"
    return {"status":"ok","storage":"sqlite-wal","mediapipe":dict(FACE_STATUS),
            "vlm":vlm,"tokenpay_connected":(await oauth_status())["connected"],
            "processed":row[0],"avg_blink_ms":round(row[2],1) if row[2] is not None else None,"avg_fast_ms":round(row[1],1) if row[1] is not None else None}

@app.post('/api/session/initialize')
async def initialize_session(body: SessionInitialize):
    # 锁定议程时活动名按优先级裁决：显式 event_name > 议程内
    # 「活动名称：xxx」字段 / 标题行 > 保留既有会话活动名 > 默认活动名。
    # 摄影师 / 器材 / 场地 / 备注开头的行绝不作为活动名。
    prior_name = None
    with database() as connection:
        prior = connection.execute('SELECT event_name FROM app_session WHERE id=1').fetchone()
        prior_name = prior['event_name'] if prior and isinstance(prior['event_name'], str) else None
    event_name = (
        _valid_title(body.event_name) or _valid_title(body.agenda.get('event_name'))
        or _extract_event_name(body.agenda.get('source_text') or '')
        or prior_name
        or _DEFAULT_EVENT_NAME
    )
    conflicts = _audit_plan(body.agenda)
    blockers = [
        card for card in conflicts
        if card['severity'] == 'blocker' and not card.get('resolved')
    ]
    if blockers:
        raise HTTPException(status_code=409, detail={'code': 'plan_conflicts', 'conflicts': conflicts})
    now = datetime.now(timezone.utc).isoformat()
    stages = body.agenda.get('stages', [])
    current = stages[0].get('id') if stages and isinstance(stages[0], dict) else None
    with database() as connection:
        connection.execute(
            """
            INSERT INTO app_session(
                id,event_name,agenda_json,current_stage_id,initialized_at,updated_at
            )
            VALUES(1,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                event_name=excluded.event_name,
                agenda_json=excluded.agenda_json,
                current_stage_id=excluded.current_stage_id,
                initialized_at=excluded.initialized_at,
                updated_at=excluded.updated_at
            """,
            (event_name, json.dumps(body.agenda, ensure_ascii=False), current, now, now),
        )
    _record_event('session.initialized', {'event_name': event_name, 'stages': len(stages)})
    return {'session': {'event_name': event_name}, 'stages': stages}

@app.get('/api/session')
async def get_session():
    with database() as connection:
        row = connection.execute('SELECT * FROM app_session WHERE id=1').fetchone()
        photos = connection.execute('SELECT stage_id,classification,COUNT(*) AS count FROM photos GROUP BY stage_id,classification').fetchall()
    if row is None:
        return {'event_name': None, 'agenda': {}, 'current_stage_id': None, 'quotas': []}
    return {'event_name': row['event_name'], 'agenda': json.loads(row['agenda_json']), 'current_stage_id': row['current_stage_id'], 'quotas': [dict(item) for item in photos]}

@app.post('/api/session/stage/revert')
async def restore_session_stage(body: StageRestoreRequest):
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute(
            'SELECT agenda_json,current_stage_id FROM app_session WHERE id=1'
        ).fetchone()
        if row is None or not row['agenda_json']:
            connection.rollback()
            raise HTTPException(status_code=409, detail={'code': 'session_not_initialized'})
        current = str(row['current_stage_id'] or '')
        if current != body.expected_current_stage_id:
            connection.rollback()
            raise HTTPException(
                status_code=409,
                detail={
                    'code': 'stage_pointer_conflict',
                    'current_stage_id': current or None,
                },
            )
        agenda = json.loads(row['agenda_json'])
        valid_stage_ids = {
            str(stage.get('id', stage.get('stage_id')))
            for stage in agenda.get('stages', [])
            if isinstance(stage, dict) and stage.get('id', stage.get('stage_id')) is not None
        }
        if body.restore_to_stage_id not in valid_stage_ids:
            connection.rollback()
            raise HTTPException(status_code=422, detail={'code': 'stage_not_in_agenda'})
        if body.restore_to_stage_id == current:
            connection.rollback()
            return {'current_stage_id': current, 'changed': False}
        reason = 'operator_restore'
        connection.execute(
            'UPDATE app_session SET current_stage_id=?,updated_at=? WHERE id=1',
            (body.restore_to_stage_id, now),
        )
        cursor = connection.execute(
            """
            INSERT INTO events(event_type,actor,reason,payload_json,created_at)
            VALUES('session.stage_corrected','operator',?,?,?)
            """,
            (
                reason,
                json.dumps({
                    'previous_stage_id': current,
                    'current_stage_id': body.restore_to_stage_id,
                    'reason': reason,
                }, ensure_ascii=False),
                now,
            ),
        )
        connection.commit()
    return {
        'previous_stage_id': current,
        'current_stage_id': body.restore_to_stage_id,
        'event_id': int(cursor.lastrowid),
        'changed': True,
    }

@app.post('/api/stages/{stage_id}/patrol')
async def patrol_stage(stage_id: str):
    try:
        return await asyncio.to_thread(run_stage_patrol, stage_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={'code': 'stage_not_found'}) from exc

@app.get('/api/photos')
async def list_photos(
    stage_id: str | None = None,
    classification: str | None = None,
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    after_id: int = Query(default=0, ge=0),
):
    clauses, values = [], []
    for column, value in ('stage_id', stage_id), ('classification', classification), ('state', state):
        if value is not None:
            clauses.append(f'{column}=?')
            values.append(value)
    if after_id:
        clauses.append('rowid>?')
        values.append(after_id)
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    with database() as connection:
        rows = connection.execute(f'SELECT rowid AS cursor,* FROM photos{where} ORDER BY rowid LIMIT ?', (*values, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {'items': [_photo_dict(row) for row in rows], 'next_after_id': int(rows[-1]['cursor']) if more and rows else None}

@app.get('/api/bursts')
async def list_bursts(stage_id: str | None = None):
    clauses = ['fast_result_json IS NOT NULL']
    params = []
    if stage_id:
        clauses.append('stage_id=?')
        params.append(stage_id)
    with database() as connection:
        rows = connection.execute(f'SELECT id,stage_id,capture_time,fast_result_json FROM photos WHERE {" AND ".join(clauses)} ORDER BY capture_time,id', params).fetchall()
    groups = {}
    for row in rows:
        try:
            hint = json.loads(row['fast_result_json']).get('duplicate_hint')
        except (TypeError, json.JSONDecodeError):
            hint = None
        if hint:
            groups.setdefault((row['stage_id'], hint[:8]), []).append(row['id'])
    return {'items': [{'stage_id': key[0], 'burst_hint': key[1], 'photo_ids': photo_ids} for key, photo_ids in groups.items() if len(photo_ids) > 1]}

@app.get('/api/photos/{photo_id}')
async def get_photo(photo_id: str):
    with database() as connection:
        row = connection.execute('SELECT * FROM photos WHERE id=?', (photo_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'})
    photo = _photo_dict(row)
    applied_ids = photo.get('memory_rule_ids') or []
    vlm = photo.get('vlm_result') or {}
    read_trace = vlm.get('memory_trace', []) if isinstance(vlm, dict) else []
    ids = list(dict.fromkeys([*applied_ids, *[item.get('rule_id') for item in read_trace if item.get('rule_id')]]))
    with database() as connection:
        rules = connection.execute(f'SELECT id,revision,rule_json,markdown_text FROM memory_rules WHERE id IN ({",".join(("?" for _ in ids))}) OR source_photo_id=? ORDER BY created_at', (*ids, photo_id)).fetchall() if ids else connection.execute('SELECT id,revision,rule_json,markdown_text FROM memory_rules WHERE source_photo_id=? ORDER BY created_at', (photo_id,)).fetchall()
    photo['memory_rules'] = [{'rule_id': item['id'], 'revision': item['revision'], 'rule': json.loads(item['rule_json']), 'markdown': item['markdown_text'], 'trace': 'applied' if item['id'] in applied_ids else 'read' if item['id'] in ids else 'write'} for item in rules]
    return photo

@app.get('/api/photos/{photo_id}/events')
async def photo_events(photo_id: str, after_id: int = Query(default=0, ge=0)):
    with database() as connection:
        exists = connection.execute('SELECT 1 FROM photos WHERE id=?', (photo_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'})
    return {'items': [item for item in list_events(after_id=after_id) if item['photo_id'] == photo_id]}

@app.post('/api/photos/{photo_id}/blink-report')
async def blink_report(photo_id: str):
    try:
        result = await asyncio.to_thread(pipeline_blink_report, photo_id)
        thumbnail_url = _media_url(result.get('thumbnail_url'))
        result['thumbnail_url'] = thumbnail_url
        result['blink_annotated_url'] = thumbnail_url
        return result
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'}) from exc

@app.post('/api/photos/{photo_id}/decision')
async def decide_photo(photo_id: str, body: DecisionRequest):
    if body.decision not in {'reject', 'approve'} or body.expected_state != 'PENDING_REVIEW':
        raise HTTPException(status_code=422, detail={'code': 'invalid_decision'})
    try:
        result = await asyncio.to_thread(record_feedback, photo_id, body.decision, body.reason)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'}) from exc
    except (ValueError, InvalidTransition) as exc:
        raise HTTPException(status_code=409, detail={'code': 'state_conflict', 'message': str(exc)}) from exc
    return {'photo': await get_photo(photo_id), 'memory_updates': [result], 'event_id': result['event_id']}

@app.post('/api/photos/{photo_id}/publish')
async def publish_photo(photo_id: str, body: PublishRequest):
    if body.expected_state != 'APPROVED':
        raise HTTPException(status_code=422, detail={'code': 'expected_state_must_be_approved'})
    with database() as connection:
        photo = connection.execute(
            'SELECT * FROM photos WHERE id=?',
            (photo_id,),
        ).fetchone()
    if photo is None:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'})
    if photo['classification'] in {'OFF_TOPIC', 'REJECT'}:
        raise HTTPException(
            status_code=409,
            detail={'code': 'classification_not_publishable'},
        )
    if photo["state"]=="APPROVED":
        source=photo["preview_path"] or photo["normalized_path"] or photo["source_path"]
        if not source or not Path(source).is_file():
            raise HTTPException(409,detail={"code":"missing_media"})
        with database() as db:
            ready = db.execute("SELECT 1 FROM renditions WHERE photo_id=? AND source=?",(photo_id,source)).fetchone()
        if not ready:
            await asyncio.to_thread(prepare,photo_id,source,WORK_DIR)
    try:
        row = await asyncio.to_thread(transition_photo, photo_id, PhotoState.PUBLISHED, expected_state=PhotoState.APPROVED, actor='gallery')
    except PhotoNotFound as exc:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'}) from exc
    except InvalidTransition as exc:
        code = (
            'classification_not_publishable'
            if 'not publishable' in str(exc)
            else 'approval_required'
        )
        raise HTTPException(status_code=409, detail={'code': code, 'message': str(exc)}) from exc
    with database() as connection:
        event = connection.execute("SELECT id FROM events WHERE photo_id=? AND to_state='PUBLISHED' ORDER BY id DESC LIMIT 1", (photo_id,)).fetchone()
    return {'photo_id': photo_id, 'state': row['state'], 'event_id': event['id']}

@app.get('/api/live')
def live_gallery():
    with database() as connection:
        session = connection.execute(
            'SELECT event_name,agenda_json FROM app_session WHERE id=1'
        ).fetchone()
        rows = connection.execute(
            """
            SELECT id,stage_id,normalized_path,preview_path,source_path,
                   capture_time,metadata_json,vlm_result_json,updated_at
                   ,r.hd,r.thumb FROM photos LEFT JOIN renditions r ON r.photo_id=photos.id WHERE state='PUBLISHED'
            ORDER BY updated_at DESC,id
            """
        ).fetchall()
        publication_events = connection.execute(
            """
            SELECT photo_id,MAX(created_at) AS published_at
            FROM events WHERE to_state='PUBLISHED' GROUP BY photo_id
            """
        ).fetchall()
    agenda = json.loads(session['agenda_json']) if session else {}
    stage_rows = []
    stage_names = {}
    for item in agenda.get('stages', []):
        if not isinstance(item, dict):
            continue
        stage_id = item.get('id', item.get('stage_id'))
        if stage_id is None:
            continue
        stage_name = item.get('name') or item.get('stage_name')
        if not isinstance(stage_name, str):
            stage_name = str(stage_id)
        stage_names[str(stage_id)] = stage_name
        stage_rows.append({
            'stage_id': str(stage_id),
            'stage_name': stage_name,
            'start': item.get('start') if isinstance(item.get('start'), str) else None,
            'end': item.get('end') if isinstance(item.get('end'), str) else None,
        })
    published_at = {row['photo_id']: row['published_at'] for row in publication_events}
    items = []
    for row in rows:
        try:
            metadata = json.loads(row['metadata_json'] or '{}')
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        try:
            vlm = json.loads(row['vlm_result_json'] or '{}')
        except (TypeError, json.JSONDecodeError):
            vlm = {}
        dimensions = (
            metadata.get('normalized_dimensions')
            or metadata.get('original_dimensions')
            or [None, None]
        )
        if not isinstance(dimensions, (list, tuple)):
            dimensions = [None, None]
        width = dimensions[0] if len(dimensions) > 0 else None
        height = dimensions[1] if len(dimensions) > 1 else None
        width = width if isinstance(width, int) and not isinstance(width, bool) and width > 0 else None
        height = height if isinstance(height, int) and not isinstance(height, bool) and height > 0 else None
        image_path = row['preview_path'] or row['normalized_path'] or row['source_path']
        if not row["hd"] and (not image_path or not Path(image_path).is_file()):
            import logging
            logging.warning("已发布照片缺少可读副本 %s",row["id"])
            continue
        hd,thumb = (row['hd'],row['thumb']) if row['hd'] else prepare(row['id'],image_path,WORK_DIR)
        items.append({
            'photo_id': row['id'],
            'stage_id': row['stage_id'],
            'stage_name': stage_names.get(str(row['stage_id'])) if row['stage_id'] else None,
            'image_url': '/media/public/'+hd, 'thumbnail_url':'/media/public/'+thumb,
            'width': width,
            'height': height,
            'captured_at': row['capture_time'],
            'published_at': published_at.get(row['id']) or row['updated_at'],
            'caption': (
                vlm.get('caption')
                if isinstance(vlm, dict) and isinstance(vlm.get('caption'), str)
                else None
            ),
        })
    groups = {}
    for item in items:
        key = item['stage_id']
        if key not in groups:
            groups[key] = {
                'stage_id': key,
                'stage_name': item['stage_name'],
                'items': [],
            }
        groups[key]['items'].append(item)
    return {
        'event_name': (
            session['event_name']
            if session and isinstance(session['event_name'], str)
            else None
        ),
        'event_date': next(
            (
                value for value in (
                    agenda.get('event_date'),
                    agenda.get('date'),
                )
                if isinstance(value, str)
            ),
            None,
        ),
        'stages': stage_rows,
        'items': items,
        'by_stage': list(groups.values()),
    }

@app.post('/api/photos/{photo_id}/export-xmp')
async def export_photo_xmp(photo_id: str):
    with database() as connection:
        row = connection.execute('SELECT * FROM photos WHERE id=?', (photo_id,)).fetchone()
        session = connection.execute('SELECT agenda_json FROM app_session WHERE id=1').fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={'code': 'photo_not_found'})
    agenda = json.loads(session['agenda_json']) if session else {}
    must_haves = []
    for stage in agenda.get('stages', []):
        if stage.get('id') == row['stage_id']:
            must_haves = stage.get('must_haves', [])
            break
    from .pipeline.core import export_xmp
    sidecar = await asyncio.to_thread(export_xmp, Path(row['normalized_path'] or row['source_path']), classification=row['classification'] or 'UNKNOWN', stage_id=row['stage_id'], must_haves=must_haves)
    stars = {'KEEP': 5, 'RESCUE': 3, 'RESHOOT': 2}.get(row['classification'], 0)
    colors = ('Red', 'Yellow', 'Green', 'Blue', 'Purple')
    label = colors[hashlib.sha1(row['stage_id'].encode('utf-8')).digest()[0] % len(colors)] if row['stage_id'] else 'None'
    _event('photo.xmp_exported', photo_id=photo_id, payload={'xmp_path': str(sidecar)})
    return {'photo_id': photo_id, 'xmp_path': str(sidecar), 'stars': stars, 'label': label, 'keywords': must_haves}

@app.get('/api/costs')
async def costs(
    photo_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
):
    with database() as connection:
        clauses, values = [], []
        if photo_id:
            clauses.append('photo_id=?')
            values.append(photo_id)
        if date_from:
            clauses.append('created_at>=?')
            values.append(date_from)
        if date_to:
            clauses.append('created_at<=?')
            values.append(date_to)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        rows = connection.execute(f'SELECT cost_records.*,r.balance_delta_micro_cny,r.matches_receipt FROM cost_records LEFT JOIN cost_reconciliation r USING(request_id){where}', values).fetchall()
    priced = [
        row for row in rows
        if row['amount'] is not None and row['currency']
    ]
    currencies = {row['currency'] for row in priced}
    total = None
    if priced and len(currencies) == 1:
        total = str(sum((Decimal(row['amount']) for row in priced), Decimal(0)))
    per_photo_map = {}
    for row in rows:
        if row['photo_id']:
            per_photo_map.setdefault(row['photo_id'], []).append(row)
    return {
        'calls': len(rows),
        'reconciliation': [dict(request_id=r['request_id'],balance_delta_micro_cny=r['balance_delta_micro_cny'],matches_receipt=r['matches_receipt']) for r in rows if r['balance_delta_micro_cny'] is not None],
        'priced_calls': len(priced),
        'input_tokens': sum(row['input_tokens'] or 0 for row in rows) if rows else None,
        'output_tokens': sum(row['output_tokens'] or 0 for row in rows) if rows else None,
        'total_cost': total,
        'currency': next(iter(currencies)) if len(currencies) == 1 else None,
        'pricing_status': ('priced' if len(priced)==len(rows) else 'partial') if total is not None else 'unpriced',
        'per_photo': [
            {
                'photo_id': photo_id,
                'calls': len(items),
                'priced_calls': sum(
                    item['amount'] is not None and item['currency'] is not None
                    for item in items
                ),
                'cost': (
                    str(sum(
                        (
                            Decimal(item['amount'])
                            for item in items
                            if item['amount'] is not None
                            and item['currency'] is not None
                        ),
                        Decimal(0),
                    ))
                    if items and all(
                        item['amount'] is not None
                        and item['currency'] == items[0]['currency']
                        for item in items
                    )
                    else None
                ),
                'currency': (
                    items[0]['currency']
                    if items and all(
                        item['currency'] == items[0]['currency'] for item in items
                    )
                    else None
                ),
            }
            for photo_id, items in per_photo_map.items()
        ],
    }

def _audit_plan(agenda):
    stages = agenda.get('stages', [])
    cards = []
    for stage in stages:
        text = json.dumps(stage, ensure_ascii=False).casefold()
        if (
            any(term in text for term in ('禁闪', '禁止闪光', 'no flash'))
            and any(term in text for term in ('暗场', '低照度', 'low light'))
        ):
            cards.append({'code': 'flash_low_light_conflict', 'severity': 'blocker', 'stage_id': stage.get('id'), 'message': '禁闪条件与暗场低照度同时出现，需确认补光方案。'})
        if any((term in text for term in ('led', '大屏', '彩光', '死光'))):
            cards.append({'code': 'lighting_risk', 'severity': 'warning', 'stage_id': stage.get('id'), 'message': 'LED 大屏或彩色舞台光可能造成频闪、偏色或肤色异常。'})
        if any((term in text for term in ('逆光', '背光', '背景屏光', 'backlight'))):
            cards.append({'code': 'backlight', 'severity': 'warning', 'stage_id': stage.get('id'), 'message': '存在人物逆光或背景屏光风险；请现场复核测光、人物曝光与补光方案。'})
        if any((term in text for term in ('大合影', '全体合影', 'group photo'))) and not stage.get('buffer_minutes'):
            cards.append({'code': 'group_photo_zero_buffer', 'severity': 'warning', 'stage_id': stage.get('id'), 'message': '大合影没有明确缓冲时间。'})
    timed = []
    for stage in stages:
        try:
            start = datetime.strptime(stage['start'], '%H:%M')
            end = datetime.strptime(stage['end'], '%H:%M')
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        timed.append((stage, start, end))
    for index, (left, left_start, left_end) in enumerate(timed):
        for right, right_start, right_end in timed[index + 1:]:
            if left_start >= right_end or right_start >= left_end:
                continue
            left_venue = left.get('venue')
            right_venue = right.get('venue')
            if left_venue and right_venue and str(left_venue).casefold() == str(right_venue).casefold():
                continue
            single_photographer = (
                left.get('photographer_count', 1) == 1
                or right.get('photographer_count', 1) == 1
            )
            cards.append({
                'code': 'single_photographer_overlap' if single_photographer else 'parallel_venue_overlap',
                'severity': 'blocker' if single_photographer else 'warning',
                'stage_ids': [left.get('id'), right.get('id')],
                'venues': [left_venue, right_venue],
                'overlap': {
                    'start': max(left_start, right_start).strftime('%H:%M'),
                    'end': min(left_end, right_end).strftime('%H:%M'),
                },
                'message': (
                    '时段重叠且摄影师人数为一人或未填写会场，需人工确认是否可执行。'
                    if single_photographer
                    else '不同或未确认会场的时段发生重叠，请确认摄影师配置。'
                ),
            })
    resolved = agenda.get('operator_resolved_conflicts', [])
    resolved_ids = set(resolved) if isinstance(resolved, list) else set()
    for card in cards:
        card['resolution_id'] = _conflict_resolution_id(card)
        card['resolved'] = card['resolution_id'] in resolved_ids
    return cards

def _conflict_resolution_id(card):
    stage_ids = card.get('stage_ids')
    if not stage_ids:
        stage_ids = [card.get('stage_id')]
    stage_key = ','.join(sorted(str(value) for value in stage_ids if value is not None))
    return f"{card.get('code', 'conflict')}:{stage_key}"

@app.post('/api/plan/audit')
async def audit_plan(body: dict[str, Any]):
    return await apply_audit(body)

async def apply_audit(body,answer=None):
    agenda = body.get('agenda', body)
    if not (isinstance(agenda, dict) and isinstance(agenda.get('stages', []), list)):
        raise HTTPException(status_code=422, detail={'code': 'invalid_agenda'})
    cards = _audit_plan(agenda)
    model_audit = 'not_configured'
    try:
        client = LLMClient.from_env()
        result = answer or await client.chat([{'role': 'system', 'content': 'Audit the supplied event photo plan for concrete conflicts and lighting risks. Return JSON only as {"conflicts":[{"code":string,"severity":"blocker"|"warning","message":string,"stage_id":string|null}]} . Do not invent facts.'}, {'role': 'user', 'content': json.dumps(agenda, ensure_ascii=False)}], temperature=0, response_format={'type': 'json_object'})
        audited = ConflictAudit.model_validate_json(result.content)
        known = {(card.get('code'), card.get('stage_id'), card.get('message')) for card in cards}
        for card in audited.conflicts:
            if card.get('severity') not in {'blocker', 'warning'}:
                continue
            normalized = {'code': str(card.get('code') or 'model_review'), 'severity': card['severity'], 'stage_id': card.get('stage_id'), 'message': str(card.get('message') or 'Model identified a potential conflict.'), 'source': 'model_cross_audit'}
            key = normalized['code'], normalized['stage_id'], normalized['message']
            if key not in known:
                cards.append(normalized)
                known.add(key)
        model_audit = 'complete'
    except LLMConfigurationError:
        model_audit = 'not_configured'
    except LLMRequestError as exc:
        if exc.recovery_action:
            return recovery_response(exc,context={'kind':'audit','body':body})
        model_audit = f'failed:{exc.status_code}'
    except Exception as exc:
        model_audit = f'failed:{type(exc).__name__}'
    resolved = agenda.get('operator_resolved_conflicts', [])
    resolved_ids = set(resolved) if isinstance(resolved, list) else set()
    for card in cards:
        card['resolution_id'] = _conflict_resolution_id(card)
        card['resolved'] = card['resolution_id'] in resolved_ids
    return {
        'valid': not any(
            card['severity'] == 'blocker' and not card.get('resolved')
            for card in cards
        ),
        'conflicts': cards,
        'model_audit': model_audit,
    }

@app.post('/api/plan/patch')
async def patch_plan(body: PlanPatchRequest):
    return await apply_patch_plan(body)

async def apply_patch_plan(body,answer=None):
    from .replan import plan
    with database() as connection:
        row = connection.execute('SELECT agenda_json,current_stage_id FROM app_session WHERE id=1').fetchone()
    if row is None or not row['agenda_json']:
        raise HTTPException(
            status_code=409,
            detail={'code': 'session_not_initialized', 'message': '请先初始化活动议程。'},
        )
    before = json.loads(row["agenda_json"]) if row else {}
    if body.base_agenda is not None and body.base_agenda!=before:
        raise HTTPException(409,detail={"code":"stale_agenda","message":"议程已更新，请刷新后重试。"})
    try:
        after,delta,source=await plan(before,body.change,row["current_stage_id"],answer)
    except LLMRequestError as exc:
        if exc.recovery_action:
            return recovery_response(exc,context={"kind":"patch","base_agenda":before,"change":body.change})
        raise HTTPException(502,"模型调用失败，未变更议程。") from exc
    except ValueError as exc:
        raise HTTPException(422,"变更格式无效，未变更议程。") from exc
    diff = {"change":body.change,"before":before,"after":after,"edits":delta,"source":source}
    now = datetime.now(timezone.utc).isoformat()
    with database() as connection:
        connection.execute('BEGIN IMMEDIATE')
        if not connection.execute("UPDATE app_session SET agenda_json=?,updated_at=? WHERE id=1 AND agenda_json=? AND current_stage_id IS ?",(json.dumps(after,ensure_ascii=False),now,row["agenda_json"],row["current_stage_id"])).rowcount:
            raise HTTPException(409,"议程已变更，请重试。")
        cursor = connection.execute("INSERT INTO events(event_type,actor,reason,payload_json,created_at) VALUES('plan.patched','operator',?,?,?)", (body.change, json.dumps(diff, ensure_ascii=False), now))
        connection.commit()
    return {'diff': diff, 'event_id': cursor.lastrowid, 'conflicts': _audit_plan(after)}

@app.post('/api/event/wrap-up')
async def wrap_up(body: WrapUpRequest):
    with database() as connection:
        events = connection.execute('SELECT event_type,reason,payload_json,created_at FROM events ORDER BY id').fetchall()
        session = connection.execute('SELECT event_name,memory_markdown_path FROM app_session WHERE id=1').fetchone()
        photos = connection.execute('SELECT classification,state,COUNT(*) AS count FROM photos GROUP BY classification,state').fetchall()
        for memo in body.remember:
            rule_id = str(uuid.uuid4())
            connection.execute('INSERT INTO memory_rules(id,rule_json,markdown_text,active,revision,created_at,updated_at) VALUES(?,?,?,1,1,?,?)', (rule_id, json.dumps({'lesson': memo}, ensure_ascii=False), memo, datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()))
        rules = connection.execute('SELECT id,revision,markdown_text AS markdown FROM memory_rules WHERE active=1 ORDER BY created_at').fetchall()
    counts = [dict(item) for item in photos]
    activity = [dict(item) for item in events]
    note = '\n'.join([
        f'# {session["event_name"] if session else "本场"}摄影复盘笔记',
        '',
        f'生成时间：{datetime.now(timezone.utc).isoformat()}',
        '',
        '## 照片结果',
        *[
            f'- {item["classification"] or "未分类"} / {item["state"]}: {item["count"]} 张'
            for item in counts
        ],
        '',
        '## 事件记录',
        *[
            f'- {item["created_at"]} `{item["event_type"]}`: {item["reason"] or item["payload_json"]}'
            for item in activity
        ],
        '',
        '## 写入长期记忆',
        *[f'- {item}' for item in body.remember],
    ])
    if body.remember and session:
        _write_memory_mirror(session['memory_markdown_path'], [dict(item) for item in rules])
    return {'markdown': note, 'memory_written': len(body.remember), 'event_count': len(activity)}

@app.post('/api/photos/upload', status_code=202)
async def upload_photo(file: UploadFile = File(...)):
    suffix = Path(file.filename or '').suffix.lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise HTTPException(status_code=400, detail={'code': 'unsupported_format'})
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    upload_dir = INCOMING_DIR / "uploads"
    upload_dir.mkdir(exist_ok=True)
    destination = upload_dir / f'{uuid.uuid4().hex}{suffix}'
    digest = hashlib.sha1()
    size = 0
    try:
        with destination.open('wb') as output:
            while (chunk := await file.read(1048576)):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail={'code': 'file_too_large'})
                digest.update(chunk)
                output.write(chunk)
    except HTTPException:
        destination.unlink(missing_ok=True)
        raise
    except OSError as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail={'code': 'upload_storage_failed'}) from exc
    try:
        try:
            await asyncio.to_thread(validate_image, destination)
        except Exception as exc:
            _event('photo.ingest_rejected', reason=str(exc), payload={'filename': Path(file.filename or 'upload').name})
            code = 'unsupported_format' if str(exc).startswith('unsupported_format:') else 'decode_failed'
            raise HTTPException(status_code=400, detail={'code': code, 'message': str(exc)}) from exc
        try:
            photo_id, created = await asyncio.to_thread(record_received,digest.hexdigest(), str(destination), metadata={'ingest': 'upload_api', 'bytes': size})
        except OSError as exc:
            raise HTTPException(status_code=500, detail={'code': 'upload_storage_failed'}) from exc
        if not created:
            destination.unlink(missing_ok=True)
            return {'photo_id': photo_id, 'state': 'existing', 'duplicate': True}
        _schedule_upload(destination, photo_id)
        return {'photo_id': photo_id, 'state': 'RECEIVED', 'duplicate': False}
    except HTTPException:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

@app.post('/api/skills/{skill_name}/run')
async def run_skill_endpoint(skill_name: str, payload: dict[str, Any]):
    try:
        result = await asyncio.to_thread(run_skill, skill_name, payload)
    except SkillRunError as exc:
        return JSONResponse(status_code=exc.status_code, content={'ok': False, 'skill': skill_name, 'error': {'code': exc.code, 'message': exc.message}, 'stdout': exc.stdout, 'stderr': exc.stderr, 'exit_code': exc.exit_code})
    response = {'ok': result.exit_code == 0, 'skill': skill_name, 'stdout': result.stdout, 'stderr': result.stderr, 'exit_code': result.exit_code}
    if result.exit_code != 0:
        response['error'] = {'code': 'skill_failed', 'message': f'Skill \'{skill_name}\' exited with code {result.exit_code}.'}
    return JSONResponse(status_code=200 if result.exit_code == 0 else 502, content=response)

_waiting = {}

async def wait_for_recovery(error,photo_id):
    key=secrets.token_urlsafe(18)
    _store_retry_request(key,error,{"kind":"vlm","photo_id":photo_id})
    future=asyncio.get_running_loop().create_future()
    _waiting[key]=(future,error.recovery_action)
    try:
        return await asyncio.wait_for(future,timeout=1800)
    except asyncio.TimeoutError:
        update_retry_request(key,"EXPIRED")
        raise error
    finally:
        _waiting.pop(key,None)

@app.get("/api/llm/pending")
async def pending_inference():
    return [{"request_id":key,"recovery_action":action} for key,(future,action) in _waiting.items() if not future.done()]

def recovery_response(exc, request_id=None,context=None):
    if not request_id:
        request_id=secrets.token_urlsafe(18)
        _store_retry_request(request_id,exc,context)
    status,code={"top_up_balance":(402,"insufficient_balance"),
                 "reauthorize_api_key":(401,"reauthorization_required"),
                 "api_key_quota":(429,"api_key_quota")}[exc.recovery_action]
    return JSONResponse(status_code=status,content={"error":{"code":code,"message":str(exc),
        "request_id":request_id,"retry_url":f"/api/llm/retry/{request_id}","recovery_action":exc.recovery_action}})

@app.post('/api/llm/chat')
async def llm_chat(body: ChatRequest):
    try:
        client = LLMClient.from_env()
        result = await client.chat(body.messages, model=body.model, temperature=body.temperature, response_format=body.response_format)
    except LLMRequestError as exc:
        if exc.recovery_action:
            return recovery_response(exc)
        return JSONResponse(status_code=exc.status_code or 502, content={'error': {'code': 'model_request_failed', 'message': str(exc), 'recovery_action': exc.recovery_action}})
    except (ValueError, RuntimeError) as exc:
        return JSONResponse(status_code=503, content={'error': {'code': 'model_not_configured', 'message': str(exc)}})
    return JSONResponse(content={'content': result.content, 'model': result.model, 'dev_fallback': result.is_fallback})

@app.post('/api/llm/retry/{request_id}')
async def retry_llm_chat(request_id: str):
    entry = claim_retry_request(request_id)
    if entry is None:
        existing = load_retry_request(request_id)
        if existing and existing['status'] == 'RETRYING':
            return JSONResponse(status_code=409, content={'error': {'code': 'retry_in_progress', 'message': 'This saved model request is already being retried.', 'request_id': request_id}})
        return JSONResponse(status_code=404, content={'error': {'code': 'retry_expired', 'message': 'The saved request is missing or expired. Submit it again.'}})
    record = entry["request_payload"]
    if record.get("provider")!=os.getenv("LLM_PROVIDER","tokendance") or record.get("app_url")!=os.getenv("TOKENDANCE_APP_URL"):
        update_retry_request(request_id,"FAILED")
        raise HTTPException(409,"模型通道或归因已变更，请重新发起请求。")
    request_payload=record["payload"]
    context=record["context"]
    previous_error = LLMRequestError(str(entry.get('last_error') or 'Retrying saved request after TokenPay recovery.'), status_code=402, recovery_action='top_up_balance', request_payload=request_payload)
    try:
        client = LLMClient.from_env()
        if context.get("kind")=="vlm":
            if request_id not in _waiting:
                update_retry_request(request_id,"EXPIRED")
                raise HTTPException(409,"审片任务已结束，无法继续。")
            client.photo_id=context["photo_id"]
        result = await client.retry(previous_error)
    except LLMRequestError as exc:
        update_retry_request(request_id, 'PENDING_PAYMENT' if exc.recovery_action else 'FAILED', last_error=str(exc))
        if exc.recovery_action:
            if request_id in _waiting:
                _waiting[request_id]=(_waiting[request_id][0],exc.recovery_action)
            return recovery_response(exc,request_id)
        if request_id in _waiting and not _waiting[request_id][0].done():
            _waiting[request_id][0].set_exception(exc)
        error_code = (
            'insufficient_balance'
            if exc.needs_top_up
            else 'reauthorization_required'
            if exc.needs_reauthorization
            else 'model_request_failed'
        )
        status_code = 402 if exc.needs_top_up else 401 if exc.needs_reauthorization else exc.status_code or 502
        return JSONResponse(status_code=status_code, content={'error': {'code': error_code, 'message': str(exc), 'recovery_action': exc.recovery_action, 'request_id': request_id}})
    except (ValueError, RuntimeError) as exc:
        update_retry_request(request_id, 'PENDING_PAYMENT', last_error=str(exc))
        return JSONResponse(status_code=503, content={'error': {'code': 'model_not_configured', 'message': str(exc)}})
    update_retry_request(request_id, 'COMPLETE')
    if request_id in _waiting and not _waiting[request_id][0].done():
        _waiting[request_id][0].set_result(result)
        return {"resumed":True}
    if context.get("kind")=="patch":
        return await apply_patch_plan(PlanPatchRequest(**context),result)
    if context.get("kind")=="audit":
        return await apply_audit(context["body"],result)
    return JSONResponse(content={'content': result.content, 'model': result.model, 'dev_fallback': result.is_fallback})

def _store_retry_request(request_id, error, context=None):
    if error.request_payload is None:
        raise ValueError('Cannot persist a retry request without its request payload.')
    model = str(error.request_payload.get('model', ''))
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    create_retry_request(request_id, {"payload":error.request_payload,"context":context or {},"app_url":os.getenv("TOKENDANCE_APP_URL"),"provider":os.getenv("LLM_PROVIDER","tokendance")}, model, expires_at, str(error))

def _urlize_event_value(value):
    """Recursively replace local file paths in event payloads with /media/* URLs."""
    if isinstance(value, dict):
        return {key: _urlize_event_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_urlize_event_value(item) for item in value]
    if isinstance(value, str):
        return _media_url(value) or value
    return value


def _public_events(after):
    with database() as db:
        return db.execute("SELECT id,photo_id FROM events WHERE to_state='PUBLISHED' AND id>? ORDER BY id LIMIT 200",(after,)).fetchall()

async def _shared_public_events(cursor):
    loop=asyncio.get_running_loop()
    cache=app.state.public_frames
    previous=cache.get(cursor)
    if previous and previous[0]>loop.time():
        return await asyncio.shield(previous[1])
    task=asyncio.create_task(asyncio.to_thread(_public_events,cursor))
    if len(cache)>=128:
        cache.pop(next(iter(cache)))
    cache[cursor]=(loop.time()+0.4,task)
    return await asyncio.shield(task)

async def _event_stream(request, after_id):
    private = request.query_params.get("director")=="1"
    cursor = after_id
    keepalive_at = asyncio.get_running_loop().time() + 15
    while not await request.is_disconnected():
        events = await asyncio.to_thread(list_events, after_id=cursor, limit=200) if private else await _shared_public_events(cursor)
        for event in events:
            cursor = int(event['id'])
            if not private:
                public = dict(event_id=cursor,photo_id=event["photo_id"],to_state="PUBLISHED")
                yield f'id: {cursor}\nevent: photo.state_changed\ndata: {json.dumps(public)}\n\n'
                continue
            try:
                payload = json.loads(str(event['payload_json']))
            except (TypeError, json.JSONDecodeError):
                payload = {}
            payload = _urlize_event_value(sanitize_event_payload(payload))
            data = {**(payload if isinstance(payload, dict) else {'details': payload}), 'event_id': cursor, 'photo_id': event['photo_id'], 'from_state': event['from_state'], 'to_state': event['to_state'], 'reason': event['reason']}
            yield f'id: {cursor}\nevent: {event["event_type"]}\ndata: {json.dumps(data, ensure_ascii=False, separators=(",", ":"))}\n\n'
        now = asyncio.get_running_loop().time()
        if not events and now >= keepalive_at:
            yield ': keep-alive\n\n'
            keepalive_at = now + 15
        if not events:
            await asyncio.sleep(0.5)

@app.get('/api/events/stream')
async def events_stream(request: Request, after_id: int = Query(default=0, ge=0)):
    header_cursor = request.headers.get('last-event-id')
    if header_cursor:
        try:
            after_id = int(header_cursor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail='Last-Event-ID must be an integer.') from exc
        if after_id < 0:
            raise HTTPException(status_code=400, detail='Last-Event-ID must be nonnegative.')
    return StreamingResponse(_event_stream(request, after_id), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

# WARNING: Decompyle incomplete
