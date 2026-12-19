#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-time local exhibition seeding for the default demo library.

This script only writes the gitignored ``data/`` and ``incoming_photos/``
locations and never modifies business source code. It stops any process on the
demo port, clears the default SQLite database and working directory (keeping
``data/hackflows_live/raw/`` untouched), restarts the FastAPI service, then
seeds the 69 HackFlows S1 real photos into a clean 5-stage event.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
RAW_DIR = ROOT / "data" / "hackflows_live" / "raw"
DB_PATH = ROOT / "data" / "framedirector.sqlite3"
WORK_DIR = ROOT / "data" / "photos"
INCOMING_DIR = ROOT / "incoming_photos"
DROP_DIR = ROOT / "data" / "drop_for_recording"
HOST = "0.0.0.0"
PORT = 8000
BASE = f"http://127.0.0.1:{PORT}"

GROUP_A = {59, 53, 52, 65}
GROUP_B = {15, 24, 34, 49, 50, 51, 54, 57, 58, 61}
GROUP_B_RESCUE = {49, 50, 51, 61}

AGENDA = {
    "event_date": "2026-12-18",
    "operator_resolved_conflicts": ["flash_low_light_conflict:opening"],
    "stages": [
        {
            "id": "checkin", "name": "签到与展区",
            "start": "09:00", "end": "10:30", "venue": "Zone B",
            "must_haves": ["签到墙", "参赛证"],
        },
        {
            "id": "opening", "name": "开幕盛典与嘉宾演讲",
            "start": "10:30", "end": "11:40", "venue": "Zone A 千人厅",
            "notes": "暗场、禁闪、LED舞台彩光",
            "must_haves": ["主舞台全景", "AStudio 合作屏", "嘉宾演讲"],
        },
        {
            "id": "group_photo", "name": "全体大合影",
            "start": "11:40", "end": "12:00", "venue": "Zone A 千人厅",
            "must_haves": ["全体合影"],
        },
        {
            "id": "hacking", "name": "48H 极客共创与交流",
            "start": "13:00", "end": "17:30", "venue": "Zone B",
            "must_haves": ["团队开发", "破冰互动"],
        },
        {
            "id": "swag", "name": "周边与现场花絮",
            "start": "17:30", "end": "18:30", "venue": "Zone D",
            "must_haves": ["大会周边", "现场氛围"],
        },
    ],
}


def stage_for(num: int) -> str:
    if 1 <= num <= 16:
        return "checkin"
    if 17 <= num <= 33:
        return "hacking"
    if 34 <= num <= 56:
        return "opening"
    if 57 <= num <= 61:
        return "group_photo"
    return "swag"


def _find_listener_pid(port: int) -> int | None:
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, check=False, timeout=20
        ).stdout
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local = parts[1]
        state = parts[3] if len(parts) > 3 else ""
        pid = parts[-1]
        if local.endswith(f":{port}") and state.upper() == "LISTENING" and pid.isdigit():
            return int(pid)
    return None


def kill_listener(port: int) -> None:
    pid = _find_listener_pid(port)
    if pid is None:
        print(f"[seed] no listener on port {port}")
        return
    print(f"[seed] stopping pid {pid} on port {port}")
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/F"],
        capture_output=True, text=True, check=False, timeout=20,
    )
    time.sleep(1)


def clean_default_state() -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(DB_PATH) + suffix)
        if p.exists():
            p.unlink()
    for sub in ("normalized", "previews", "alerts"):
        d = WORK_DIR / sub
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    if INCOMING_DIR.exists():
        for p in INCOMING_DIR.iterdir():
            if p.name == ".gitkeep":
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
    print("[seed] default database and work directory cleared (raw kept)")


def start_uvicorn() -> None:
    log_path = ROOT / "data" / "_seed_uvicorn.log"
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    with open(log_path, "a", encoding="utf-8") as logf:
        subprocess.Popen(
            [
                str(VENV_PYTHON), "-m", "uvicorn", "backend.main:app",
                "--host", HOST, "--port", str(PORT),
            ],
            cwd=str(ROOT),
            stdout=logf,
            stderr=logf,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
    print(f"[seed] uvicorn launched on {HOST}:{PORT}")


def wait_health(timeout: float = 90.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{BASE}/api/health", timeout=3)
            if resp.status_code == 200 and resp.json().get("status") == "ok":
                print("[seed] /api/health 200")
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def init_session() -> bool:
    resp = httpx.post(
        f"{BASE}/api/session/initialize",
        json={"event_name": "HackFlows S1 · 青岛", "agenda": AGENDA},
        timeout=30,
    )
    if resp.status_code != 200:
        print(f"[seed] session init failed: {resp.status_code} {resp.text}")
        return False
    print("[seed] session initialized: HackFlows S1 · 青岛 (5 stages)")
    return True


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def image_dims(path: Path) -> list[int]:
    with Image.open(path) as image:
        return [image.width, image.height]


def copy_drop_files() -> list[str]:
    DROP_DIR.mkdir(parents=True, exist_ok=True)
    paths = []
    for num in sorted(GROUP_A):
        src = RAW_DIR / f"HF_{num:03d}.jpg"
        dst = DROP_DIR / src.name
        shutil.copy2(src, dst)
        paths.append(str(dst))
        print(f"[seed] drop-for-recording: {dst.name}")
    return paths


def seed_photos() -> None:
    from backend.storage.db import database
    from backend.pipeline.core import rescue_preview

    normalized_root = WORK_DIR / "normalized"
    preview_root = WORK_DIR / "previews"
    normalized_root.mkdir(parents=True, exist_ok=True)
    preview_root.mkdir(parents=True, exist_ok=True)

    ordered: list[int] = []
    for num in range(1, 70):
        if num in GROUP_A:
            continue
        if num in GROUP_B:
            ordered.append(num)
    c_nums = [n for n in range(1, 70) if n not in GROUP_A and n not in GROUP_B]
    c_nums = [n for n in c_nums if n != 20] + [20]
    ordered.extend(c_nums)

    clock = datetime.now(timezone.utc)
    with database() as conn:
        conn.execute("BEGIN")
        try:
            for num in ordered:
                src = RAW_DIR / f"HF_{num:03d}.jpg"
                if not src.is_file():
                    print(f"[seed] MISSING {src.name}, skipping")
                    continue
                photo_id = f"hf-{num:03d}"
                stage = stage_for(num)
                digest = sha1_file(src)
                dims = image_dims(src)
                normalized = normalized_root / f"{photo_id}.jpg"
                shutil.copy2(src, normalized)

                is_rescue = num in GROUP_B_RESCUE
                if num in GROUP_B:
                    state = "PENDING_REVIEW"
                    classification = "RESCUE" if is_rescue else "KEEP"
                else:
                    state = "PUBLISHED"
                    classification = "KEEP"

                preview_path = None
                if is_rescue:
                    preview = preview_root / f"{photo_id}.jpg"
                    try:
                        rescued = rescue_preview(normalized, preview)
                        if rescued.get("rescued") and preview.is_file():
                            preview_path = str(preview)
                    except Exception as exc:
                        print(f"[seed] rescue failed {src.name}: {type(exc).__name__}: {exc}")

                caption = "千帆竞发｜致敬敢于向前的勇气" if num == 20 else None
                metadata = {
                    "original_dimensions": dims,
                    "normalized_dimensions": dims,
                    "ingest": "seed_hackflows_demo",
                }
                vlm = {
                    "classification": classification,
                    "reasons": ["seeded_demo"],
                    "stage_id": stage,
                    "stage_confidence": 0.9,
                    "caption": caption,
                    "memory_trace": [],
                    "model_status": "seeded",
                    "fallback": False,
                }
                fast = {
                    "classification": classification,
                    "reasons": [],
                    "metrics": {},
                    "face_detection": {"status": "pending", "faces": [], "closed_eye_boxes": []},
                    "duplicate_hint": None,
                }

                clock = clock + timedelta(seconds=1)
                ts = clock.isoformat()
                conn.execute(
                    """
                    INSERT INTO photos(
                        id, sha1, source_path, normalized_path, preview_path, state,
                        classification, stage_id, stage_confidence, capture_time,
                        metadata_json, fast_result_json, vlm_result_json,
                        memory_rule_ids_json, version, created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        photo_id, digest, str(src), str(normalized), preview_path, state,
                        classification, stage, 0.9, None,
                        json.dumps(metadata, ensure_ascii=False),
                        json.dumps(fast, ensure_ascii=False),
                        json.dumps(vlm, ensure_ascii=False),
                        "[]", 0, ts, ts,
                    ),
                )
                conn.execute(
                    "INSERT INTO events(photo_id,event_type,from_state,to_state,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (photo_id, "photo.received", None, "RECEIVED", "seed", "seed_hackflows_demo",
                     json.dumps({"sha1": digest}, ensure_ascii=False), ts),
                )
                if num not in GROUP_B:
                    conn.execute(
                        "INSERT INTO events(photo_id,event_type,from_state,to_state,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (photo_id, "photo.state_changed", "RECEIVED", "PENDING_REVIEW", "seed", "seeded",
                         json.dumps({"classification": classification, "stage_id": stage}, ensure_ascii=False), ts),
                    )
                    conn.execute(
                        "INSERT INTO events(photo_id,event_type,from_state,to_state,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (photo_id, "photo.state_changed", "PENDING_REVIEW", "APPROVED", "operator", "seeded_approve",
                         json.dumps({"classification": classification}, ensure_ascii=False), ts),
                    )
                    conn.execute(
                        "INSERT INTO events(photo_id,event_type,from_state,to_state,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (photo_id, "photo.state_changed", "APPROVED", "PUBLISHED", "gallery", "seeded_publish",
                         json.dumps({"classification": classification}, ensure_ascii=False), ts),
                    )
                else:
                    conn.execute(
                        "INSERT INTO events(photo_id,event_type,from_state,to_state,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (photo_id, "photo.state_changed", "RECEIVED", "PENDING_REVIEW", "seed", "seeded_pending_review",
                         json.dumps({"classification": classification, "stage_id": stage}, ensure_ascii=False), ts),
                    )
                print(f"[seed] {photo_id} -> {stage} [{classification}/{state}]")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def verify() -> dict:
    live = httpx.get(f"{BASE}/api/live", timeout=30).json()
    published = len(live.get("items", []))
    by_stage = {g.get("stage_id"): len(g.get("items", [])) for g in live.get("by_stage", [])}
    pending_resp = httpx.get(f"{BASE}/api/photos?state=PENDING_REVIEW", timeout=30).json()
    pending = len(pending_resp.get("items", []))
    return {"published": published, "by_stage": by_stage, "pending": pending}


def lan_address() -> str | None:
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    return None


def main() -> int:
    os.environ["FRAMEDIRECTOR_DB"] = str(DB_PATH)
    os.environ["FRAMEDIRECTOR_WORK_DIR"] = str(WORK_DIR)
    os.environ["FRAMEDIRECTOR_INCOMING_DIR"] = str(INCOMING_DIR)

    kill_listener(PORT)
    clean_default_state()
    start_uvicorn()
    if not wait_health():
        print("[seed] FATAL: /api/health did not become ready")
        return 1
    if not init_session():
        return 1
    drop_paths = copy_drop_files()
    seed_photos()

    result = verify()
    lan = lan_address()
    print("\n===== SEED RESULT =====")
    print(json.dumps({
        "published": result["published"],
        "pending_review": result["pending"],
        "by_stage": result["by_stage"],
        "drop_for_recording": drop_paths,
        "local_url": f"http://127.0.0.1:{PORT}/",
        "live_url": f"http://127.0.0.1:{PORT}/live",
        "lan_url": f"http://{lan}:{PORT}/" if lan else None,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
