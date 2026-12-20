#!/usr/bin/env python3
"""Run the local v2 acceptance checks against the implemented API and storage."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from PIL import Image, ImageEnhance

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _run_cli(skill: str, payload: dict[str, Any]) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, str(ROOT / "skills" / skill / "run.py"), "--json-stdin"],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    try:
        body = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"{skill} returned non-JSON stdout; exit={result.returncode}, "
            f"stderr={result.stderr[:500]!r}"
        ) from exc
    if not isinstance(body, dict) or bool(body.get("ok")) != (result.returncode == 0):
        raise AssertionError(f"{skill} exit/status mismatch: {result.returncode}, {body!r}")
    if not body.get("ok"):
        raise AssertionError(f"{skill} failed: {body.get('error')}")
    return body


def main() -> int:
    report: list[dict[str, str]] = []

    def record(name: str, status: str, detail: str) -> None:
        report.append({"check": name, "status": status, "detail": detail})
        print(f"{status:4} {name}: {detail}")

    fixture_dir = ROOT / "tests" / "fixtures" / "adversarial"
    manifest_path = fixture_dir / "manifest.json"
    if not manifest_path.is_file():
        record("fixture_manifest", "FAIL", "missing; run scripts/generate_adversarial_set.py")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        fixtures = manifest["fixtures"]
        assert manifest["fixture_count"] == 30 and len(fixtures) == 30
        required_labels = {
            "black_screen", "screenshot", "no_subject", "agenda_irrelevant",
            "ppt_rip", "far_scene_200", "side_face", "sunglasses", "closed_eye",
            "saturated_stage", "exif_rotated_portrait", "oversized",
            "ordinary_event", "corrupt_file",
        }
        coverage = manifest["coverage"]["fixture_label_counts"]
        missing = sorted(required_labels - set(coverage))
        assert not missing, f"fixture label coverage missing: {missing}"
        assert coverage["far_scene_200"] >= 1
        duplicate_scenario = manifest["scenarios"]["duplicate_upload_10_times"]
        concurrent_scenario = manifest["scenarios"]["concurrent_40"]
        assert duplicate_scenario["uploads"] == 10
        assert (fixture_dir / duplicate_scenario["source"]).is_file(), duplicate_scenario["source"]
        assert concurrent_scenario["image_count"] == 40
        assert concurrent_scenario["workers"] == 40
        assert (fixture_dir / concurrent_scenario["source"]).is_file(), concurrent_scenario["source"]
        for item in fixtures:
            fixture = fixture_dir / item["filename"]
            assert fixture.is_file(), f"missing fixture: {item['filename']}"
            assert item["label_source"] == "synthetic_generator"
            assert item["vlm_result"] is None and item["vlm_status"] == "not_run"
            assert hashlib.sha1(fixture.read_bytes()).hexdigest() == item["sha1"]
        record("fixture_manifest", "PASS",
               "30 files cover all required labels; duplicate/40-ingest recipes present; no VLM claims")
        for label, count in sorted(coverage.items()):
            print(f"COVER {label}: {count}")
        print("COVER heic_decode: runtime-generated HEIC decode check follows")
    except Exception as exc:
        record("fixture_manifest", "FAIL", str(exc))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    old_db = os.environ.get("FRAMEDIRECTOR_DB")
    old_work_dir = os.environ.get("FRAMEDIRECTOR_WORK_DIR")
    old_incoming_dir = os.environ.get("FRAMEDIRECTOR_INCOMING_DIR")
    llm_env_names = (
        "LLM_PROVIDER",
        "LLM_API_KEY",
        "TOKENDANCE_API_KEY",
        "TOKENDANCE_MODEL",
        "TOKENDANCE_APP_URL",
    )
    old_llm_env = {name: os.environ.get(name) for name in llm_env_names}
    failures = 0
    with tempfile.TemporaryDirectory(prefix="framedirector-v2-e2e-") as temp_dir:
        temp = Path(temp_dir)
        os.environ["DIRECTOR_ACCESS_KEY"]=""
        os.environ["PUBLIC_BASE_URL"]=""
        os.environ["FRAMEDIRECTOR_MEMORY_PATH"]=""
        os.environ["FRAMEDIRECTOR_DB"] = str(temp / "e2e.sqlite3")
        os.environ["FRAMEDIRECTOR_WORK_DIR"] = str(temp / "work")
        os.environ["FRAMEDIRECTOR_INCOMING_DIR"] = str(temp / "incoming")
        os.environ["LLM_PROVIDER"] = "tokendance"
        for name in llm_env_names[1:]:
            os.environ[name] = ""

        try:
            from backend.storage.db import database, initialize
            from backend.storage.state_machine import (
                PhotoState,
                list_events,
                record_received,
                transition_photo,
            )

            initialize()
            with database() as connection:
                mode = connection.execute("PRAGMA journal_mode").fetchone()[0].lower()
            if mode != "wal":
                raise AssertionError(f"journal_mode={mode}")
            record("sqlite_wal", "PASS", "storage initializes database in WAL mode")

            planner_audit = _run_cli(
                "event-planner",
                {
                    "action": "audit",
                    "event_name": "red-team-audit",
                    "agenda_text": (
                        "09:00-10:00 开场 地点：宴会厅 摄影师：单人\n"
                        "09:30-10:30 领导致辞 领导逆光，背景屏光明显"
                    ),
                    "output_dir": str(temp / "planner-audit"),
                },
            )["result"]
            planner_codes = {
                item["code"] for item in planner_audit["conflict_cards"]
            }
            assert "single_photographer_overlap" in planner_codes
            assert "backlight" in planner_codes
            record(
                "event_planner_audit",
                "PASS",
                "Skill audit reports overlap without both venues and flags backlight",
            )

            from backend.pipeline.core import (
                detect_blinks,
                fast_analyze,
                rescue_preview,
                validate_image,
            )
            import pillow_heif

            screenshot = fast_analyze(
                fixture_dir / "case_03_screenshot.jpg",
                include_faces=False,
            )
            ordinary = fast_analyze(
                fixture_dir / "case_28_ordinary_event.jpg",
                include_faces=False,
            )
            assert screenshot["classification"] == "OFF_TOPIC", screenshot
            assert "mobile_screenshot_pattern" in screenshot["reasons"], screenshot
            assert ordinary["classification"] != "OFF_TOPIC", ordinary
            record(
                "offline_screenshot_rule",
                "PASS",
                "pixel-only screenshot signature is OFF_TOPIC while the ordinary scene is retained",
            )

            led_dir = ROOT / "data" / "hackflows_live" / "raw"
            led_targets = ("HF_052.jpg", "HF_058.jpg", "HF_020.jpg", "HF_053.jpg")
            present_led = [name for name in led_targets if (led_dir / name).is_file()]
            if present_led:
                for name in present_led:
                    led_result = fast_analyze(led_dir / name, include_faces=False)
                    assert led_result["classification"] != "OFF_TOPIC", (name, led_result)
                record(
                    "led_stage_not_screenshot",
                    "PASS",
                    f"{len(present_led)} real LED/stage photos are not misclassified as mobile screenshots",
                )
            else:
                record(
                    "led_stage_not_screenshot",
                    "SKIP",
                    "no real LED/stage samples present in data/hackflows_live/raw",
                )

            noise = np.clip(
                np.random.default_rng(19).normal(70, 12, (256, 256)),
                0,
                255,
            ).astype(np.uint8)
            noisy_source = temp / "critic-noise.jpg"
            noisy_output = temp / "critic-noise-preview.jpg"
            Image.fromarray(np.repeat(noise[:, :, None], 3, axis=2)).save(
                noisy_source,
                quality=95,
            )
            critic = rescue_preview(noisy_source, noisy_output)
            assert not critic["rescued"] and not noisy_output.exists(), critic
            assert critic["critic"]["sharpness_passed"], critic
            assert not critic["critic"]["brightness_passed"], critic
            record(
                "critic_brightness_gate",
                "PASS",
                "high-noise image with increased Laplacian sharpness failed the brightness gate and produced no preview",
            )

            heic_path = temp / "runtime-sample.heic"
            pillow_heif.from_pillow(Image.new("RGB", (64, 48), (90, 130, 170))).save(heic_path)
            heic_result = validate_image(heic_path)
            assert heic_result["format"] == "HEIF"
            assert heic_result["heif_decoder"] == "available"
            record("heic_decode", "PASS", "generated a real HEIC file and decoded it through pillow-heif")

            real_face_dir = ROOT / "data" / "hackflows_live" / "raw"
            real_face_targets = ("HF_059.jpg", "HF_061.jpg", "HF_024.jpg", "HF_015.jpg")
            face_result = None
            face_sample_name = None
            for name in real_face_targets:
                candidate = real_face_dir / name
                if not candidate.is_file():
                    continue
                probe = detect_blinks(candidate)
                if probe["status"] == "available" and probe["faces"]:
                    face_result = probe
                    face_sample_name = name
                    break
            if face_result is None:
                record(
                    "face_landmarker_runtime",
                    "SKIP",
                    "no real face sample present; non-zero face detection cannot be proven locally",
                )
            else:
                assert len(face_result["faces"]) > 0, face_result
                closed_boxes = face_result.get("closed_eye_boxes") or []
                assert closed_boxes, (
                    f"real face sample {face_sample_name} must surface closed-eye boxes; "
                    f"got {len(face_result['faces'])} face(s) and 0 closed-eye box(es)"
                )
                record(
                    "face_landmarker_runtime",
                    "PASS",
                    f"MediaPipe detected {len(face_result['faces'])} face(s) and "
                    f"{len(closed_boxes)} closed-eye box(es) on {face_sample_name}",
                )

            fixture_names = [row["filename"] for row in fixtures]
            valid_fixtures = [
                fixture_dir / name for name in fixture_names
                if name != "case_30_corrupt_file.jpg"
            ]
            cli_ok = 0
            cli_errors: list[str] = []
            for path in valid_fixtures:
                try:
                    response = _run_cli("photo-triager", {"image": str(path)})
                    result = response.get("result", {})
                    if result.get("cv_status") not in ("complete", "partial"):
                        raise AssertionError(f"unexpected cv_status: {result.get('cv_status')}")
                    cli_ok += 1
                except Exception as exc:
                    cli_errors.append(f"{path.name}: {exc}")
            if cli_errors:
                record("triager_fixtures", "FAIL",
                       f"{cli_ok}/{len(valid_fixtures)} decoded; " + "; ".join(cli_errors[:3]))
                failures += 1
            else:
                record("triager_fixtures", "PASS",
                       f"photo-triager processed all {cli_ok} decodable fixtures")

            corrupt = fixture_dir / "case_30_corrupt_file.jpg"
            try:
                _run_cli("photo-triager", {"image": str(corrupt)})
            except AssertionError as exc:
                # The CLI's structured nonzero response is the expected rejection.
                if "failed:" in str(exc):
                    record("corrupt_rejection", "PASS", "CLI rejected invalid JPEG with structured error")
                else:
                    raise
            else:
                record("corrupt_rejection", "FAIL", "invalid JPEG was accepted")
                failures += 1

            source = fixture_dir / "case_26_ordinary_event.jpg"
            sha = hashlib.sha1(source.read_bytes()).hexdigest()
            photo_id, created = record_received(sha, str(source))
            if not created:
                raise AssertionError("first upload unexpectedly deduplicated")
            for index in range(9):
                duplicate_id, was_created = record_received(
                    sha, f"{source}#repeat-{index+2}"
                )
                assert duplicate_id == photo_id and not was_created
            dup_count = sum(e["event_type"] == "photo.duplicate_ignored" for e in list_events())
            if dup_count != 9:
                raise AssertionError(f"expected 9 duplicate events, got {dup_count}")
            record("duplicate_upload_10", "PASS", "one photo row, nine duplicate events")

            scenario = manifest["scenarios"]["concurrent_40"]
            concurrent_dir = temp / "concurrent-40"
            concurrent_dir.mkdir()
            source_path = fixture_dir / scenario["source"]
            with Image.open(source_path) as source_image:
                source_rgb = source_image.convert("RGB")
                for index in range(scenario["image_count"]):
                    factor = 0.60 + index * 0.02
                    variant = ImageEnhance.Brightness(source_rgb).enhance(factor)
                    variant.save(concurrent_dir / f"variant_{index+1:02d}.jpg",
                                 format="JPEG", quality=90)
            concurrent_inputs = sorted(concurrent_dir.glob("*.jpg"))
            if len(concurrent_inputs) != 40:
                raise AssertionError(f"expected 40 concurrent image variants, got {len(concurrent_inputs)}")

            def ingest(path: Path) -> tuple[str, bool]:
                digest = hashlib.sha1(path.read_bytes()).hexdigest()
                return record_received(digest, str(path))

            started40=time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=scenario["workers"]) as pool:
                futures = [
                    pool.submit(ingest, path)
                    for path in concurrent_inputs
                ]
                results = [future.result(timeout=30) for future in futures]
            ids = {item[0] for item in results}
            newly_created = sum(created for _, created in results)
            if len(ids) != 40 or newly_created != 40:
                raise AssertionError(
                    f"expected 40 unique concurrent image rows; ids={len(ids)}, "
                    f"newly_created={newly_created}"
                )
            record("concurrent_ingest_40", "PASS",
                   f"40 distinct JPEG variants ingested concurrently; 40 unique hashes and rows in {time.monotonic()-started40:.3f}s")

            lifecycle_id, _ = record_received(
                hashlib.sha1(b"state-machine-e2e").hexdigest(), "e2e://state-machine"
            )
            state = PhotoState.RECEIVED
            for target in (
                PhotoState.STABLE, PhotoState.NORMALIZED, PhotoState.FAST_SCORED,
                PhotoState.GROUPED, PhotoState.VLM_SCORED, PhotoState.KEEP,
                PhotoState.PENDING_REVIEW, PhotoState.APPROVED, PhotoState.PUBLISHED,
            ):
                transition_photo(
                    lifecycle_id, target, expected_state=state,
                    payload={"e2e": True},
                )
                state = target
            lifecycle_events = [
                event for event in list_events()
                if event["photo_id"] == lifecycle_id
            ]
            if len(lifecycle_events) != 10 or lifecycle_events[-1]["to_state"] != "PUBLISHED":
                raise AssertionError("state transitions and event rows did not commit together")
            record("storage_lifecycle", "PASS", "legal path to PUBLISHED recorded in events")

            from fastapi.testclient import TestClient
            from backend.main import app

            with TestClient(app) as client:
                health = client.get("/api/health")
                assert health.status_code == 200, health.text
                health_data = health.json()
                if health_data.get("storage") != "sqlite-wal":
                    record("api_health_contract", "FAIL",
                           f"expected storage=sqlite-wal, received {health_data!r}")
                    failures += 1
                else:
                    record("api_health_contract", "PASS", "health response matches contract")
                image_api = client.post(
                    "/api/skills/photo-triager/run", json={"image": str(source)}
                )
                assert image_api.status_code == 200 and image_api.json().get("ok") is True
                record("fastapi_skill_dispatch", "PASS", "photo-triager dispatched through FastAPI")

                upload_source = fixture_dir / "case_28_ordinary_event.jpg"
                upload_started = datetime.now(timezone.utc)
                with upload_source.open("rb") as image_file:
                    upload = client.post(
                        "/api/photos/upload",
                        files={"file": ("upload.jpg", image_file, "image/jpeg")},
                    )
                assert upload.status_code == 202, upload.text
                uploaded = upload.json()
                assert uploaded.get("photo_id") and uploaded.get("duplicate") is False
                upload_events = []
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    upload_events = [
                        item for item in list_events()
                        if item["photo_id"] == uploaded["photo_id"]
                    ]
                    if any(item["event_type"] == "photo.vlm_scored" for item in upload_events):
                        break
                    time.sleep(0.05)
                fast_event = next((item for item in upload_events if item["event_type"] == "photo.fast_scored"), None)
                vlm_event = next((item for item in upload_events if item["event_type"] == "photo.vlm_scored"), None)
                assert fast_event is not None and vlm_event is not None, upload_events
                assert int(fast_event["id"]) < int(vlm_event["id"]), upload_events
                fast_elapsed = (
                    datetime.fromisoformat(fast_event["created_at"])
                    - upload_started
                ).total_seconds()
                checked=next(x for x in upload_events if x["event_type"]=="photo.blink_checked")
                assert int(fast_event["id"])<int(checked["id"])<int(vlm_event["id"])
                blink_elapsed=(datetime.fromisoformat(checked["created_at"])-upload_started).total_seconds()
                assert blink_elapsed<10
                assert fast_elapsed < 1.5, f"FAST_SCORED took {fast_elapsed:.3f}s"
                record("fast_vlm_lanes", "PASS",
                       f"FAST_SCORED persisted and emitted before VLM_SCORED in {fast_elapsed:.3f}s, blink completion {blink_elapsed:.3f}s")

                uploaded_detail = client.get(f"/api/photos/{uploaded['photo_id']}")
                assert uploaded_detail.status_code == 200, uploaded_detail.text
                detail_image_url = uploaded_detail.json().get("image_url")
                assert detail_image_url and detail_image_url.startswith("/media/"), (
                    f"detail image_url is not a /media/* URL: {detail_image_url!r}"
                )
                assert "\\" not in detail_image_url, detail_image_url
                image_response = client.get(detail_image_url)
                assert image_response.status_code == 200, (detail_image_url, image_response.status_code)
                listed = client.get("/api/photos")
                assert listed.status_code == 200, listed.text
                listed_item = next(
                    (item for item in listed.json()["items"] if item["id"] == uploaded["photo_id"]),
                    None,
                )
                assert listed_item is not None and listed_item.get("image_url", "").startswith("/media/"), (
                    f"list item lacks a /media/* image_url: {listed_item}"
                )
                assert client.get(listed_item["image_url"]).status_code == 200
                record(
                    "media_url_projection",
                    "PASS",
                    f"photo list/detail expose a /media/* image_url serving HTTP 200 ({detail_image_url})",
                )

                with upload_source.open("rb") as image_file:
                    duplicate = client.post(
                        "/api/photos/upload",
                        files={"file": ("upload-again.jpg", image_file, "image/jpeg")},
                    )
                assert duplicate.status_code == 202 and duplicate.json().get("duplicate") is True
                corrupt_upload = client.post(
                    "/api/photos/upload",
                    files={"file": ("bad.jpg", b"not an image", "image/jpeg")},
                )
                assert corrupt_upload.status_code == 400, corrupt_upload.text
                record(
                    "fastapi_upload",
                    "PASS",
                    "valid upload returned a photo id, SHA-1 duplicate was ignored, corrupt JPEG rejected",
                )

                paths = app.openapi().get("paths", {})
                required_routes = (
                    "/api/session/initialize",
                    "/api/session/stage/revert",
                    "/api/photos/upload", "/api/photos", "/api/photos/{photo_id}",
                    "/api/photos/{photo_id}/events",
                    "/api/photos/{photo_id}/decision", "/api/photos/{photo_id}/publish",
                    "/api/photos/{photo_id}/export-xmp", "/api/costs",
                    "/api/session", "/api/events/stream", "/api/live",
                    "/api/plan/audit", "/api/plan/patch", "/api/event/wrap-up",
                    "/api/bursts", "/api/stages/{stage_id}/patrol",
                    "/api/photos/{photo_id}/blink-report",
                )
                absent = [route for route in required_routes if route not in paths]
                if absent:
                    record("v2_api_routes", "FAIL",
                           "required contract routes are missing: " + ", ".join(absent))
                    failures += 1
                else:
                    record("v2_api_routes", "PASS", "all v2 contract routes are registered")

                for route in ("/", "/live", "/live/kiosk"):
                    page = client.get(route)
                    assert page.status_code == 200, (route, page.status_code)
                    assert "text/html" in page.headers.get("content-type", "")
                for asset in ("app.css", "app.js", "live.css", "live.js", "tokens.css"):
                    for route in (f"/assets/{asset}", f"/{asset}"):
                        response = client.get(route)
                        assert response.status_code == 200, (route, response.status_code)
                assert client.get("/assets/index.html").status_code == 200

                agenda = {
                    "stages": [
                        {
                            "id": "opening",
                            "start": "09:00",
                            "end": "10:00",
                            "venue": "hall-a",
                            "must_haves": ["speaker"],
                            "photographer_count": 1,
                        },
                        {
                            "id": "group-photo",
                            "start": "10:00",
                            "end": "10:30",
                            "venue": "hall-b",
                            "must_haves": ["全体合影"],
                            "photographer_count": 1,
                        },
                    ]
                }
                initialized = client.post(
                    "/api/session/initialize",
                    json={"event_name": "E2E event", "agenda": agenda},
                )
                assert initialized.status_code == 200, initialized.text
                with database() as connection:
                    connection.execute(
                        "UPDATE app_session SET current_stage_id='group-photo' WHERE id=1"
                    )
                restored = client.post(
                    "/api/session/stage/revert",
                    json={
                        "restore_to_stage_id": "opening",
                        "expected_current_stage_id": "group-photo",
                    },
                )
                assert restored.status_code == 200, restored.text
                assert restored.json()["current_stage_id"] == "opening"
                stale_restore = client.post(
                    "/api/session/stage/revert",
                    json={
                        "restore_to_stage_id": "opening",
                        "expected_current_stage_id": "group-photo",
                    },
                )
                assert stale_restore.status_code == 409
                record(
                    "stage_correction_restore",
                    "PASS",
                    "stage pointer restore is compare-and-set and emits an event",
                )

                conflict_agenda = {
                    "stages": [
                        {
                            "id": "dark",
                            "start": "11:00",
                            "end": "11:30",
                            "notes": "暗场，禁闪，领导逆光且背景屏光明显",
                            "photographer_count": 1,
                        },
                        {
                            "id": "other",
                            "start": "11:00",
                            "end": "11:30",
                            "venue": "hall-b",
                            "photographer_count": 1,
                        },
                    ]
                }
                conflict = client.post(
                    "/api/plan/audit",
                    json={"agenda": conflict_agenda},
                )
                assert conflict.status_code == 200, conflict.text
                conflict_body = conflict.json()
                assert conflict_body["valid"] is False
                conflict_codes = {item["code"] for item in conflict_body["conflicts"]}
                assert "flash_low_light_conflict" in conflict_codes
                assert "single_photographer_overlap" in conflict_codes
                assert "backlight" in conflict_codes
                blockers = [
                    item for item in conflict_body["conflicts"]
                    if item["severity"] == "blocker"
                ]
                resolved_agenda = {
                    "stages": conflict_agenda["stages"],
                    "operator_resolved_conflicts": [
                        item["resolution_id"] for item in blockers
                    ],
                }
                resolved_audit = client.post(
                    "/api/plan/audit",
                    json={"agenda": resolved_agenda},
                )
                assert resolved_audit.status_code == 200, resolved_audit.text
                assert resolved_audit.json()["valid"] is True
                assert all(
                    item["resolved"]
                    for item in resolved_audit.json()["conflicts"]
                    if item["severity"] == "blocker"
                )
                blocked_lock = client.post(
                    "/api/session/initialize",
                    json={"event_name": "Unresolved", "agenda": {"stages": conflict_agenda["stages"]}},
                )
                assert blocked_lock.status_code == 409
                accepted_lock = client.post(
                    "/api/session/initialize",
                    json={"event_name": "Reviewed", "agenda": resolved_agenda},
                )
                assert accepted_lock.status_code == 200, accepted_lock.text
                record(
                    "plan_conflict_intercept",
                    "PASS",
                    "audit detects lighting, backlight, and overlaps when venue data is missing",
                )
                record(
                    "plan_conflict_review",
                    "PASS",
                    "per-card operator resolutions are explicit and unresolved blockers still prevent locking",
                )

                assert client.post("/api/plan/patch",json={"change":"拖堂 20 分钟","base_agenda":agenda}).status_code==409
                assert client.post("/api/session/initialize",json={"event_name":"Reviewed","agenda":agenda}).status_code==200
                patched = client.post(
                    "/api/plan/patch",
                    json={
                        "change": "拖堂 20 分钟，保留原拍摄安排",
                        "base_agenda": agenda,
                    },
                )
                assert patched.status_code == 200, patched.text
                patch_body = patched.json()
                assert patch_body["diff"]["before"] == agenda
                after = patch_body["diff"]["after"]
                assert after["stages"][0]["must_haves"] == ["speaker"]
                assert after["stages"][1]["venue"] == "hall-b"
                assert after["stages"][0]["start"] == "09:20"
                assert after["stages"][0]["end"] == "10:20"
                assert patch_body["event_id"]
                invalid_patch = client.post(
                    "/api/plan/patch",
                    json={"change": "把摄影师调去拍晚宴", "base_agenda": after},
                )
                assert invalid_patch.status_code == 422
                assert (
                    invalid_patch.json()["detail"]["code"]
                    == "change_not_understood"
                )
                record(
                    "plan_patch_preserves_shot_data",
                    "PASS",
                    "patch retained agenda fields and returned a structured prompt for unsupported instructions",
                )

                memory_path = temp / "wrap-up-memory.md"
                with database() as connection:
                    connection.execute(
                        "UPDATE app_session SET memory_markdown_path=? WHERE id=1",
                        (str(memory_path),),
                    )
                wrap_up = client.post(
                    "/api/event/wrap-up",
                    json={"remember": ["合影阶段必须预留缓冲时间"]},
                )
                assert wrap_up.status_code == 200, wrap_up.text
                wrap_body = wrap_up.json()
                assert wrap_body["memory_written"] == 1
                assert wrap_body["event_count"] >= 1
                assert "合影阶段必须预留缓冲时间" in wrap_body["markdown"]
                assert memory_path.is_file()
                assert "framedirector-memory:start" in memory_path.read_text(encoding="utf-8")
                assert "合影阶段必须预留缓冲时间" in memory_path.read_text(encoding="utf-8")
                record(
                    "wrap_up_memory_write",
                    "PASS",
                    "wrap-up returned event summary and wrote the remembered rule to the mirror",
                )

                # Re-seed the canonical event name/agenda before the public
                # gallery projection so /api/live reflects the expected event.
                reseeded = client.post(
                    "/api/session/initialize",
                    json={"event_name": "E2E event", "agenda": agenda},
                )
                assert reseeded.status_code == 200, reseeded.text

                media_path = temp / "work" / "normalized" / "api-live.jpg"
                media_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(
                    fixture_dir / "case_28_ordinary_event.jpg",
                    media_path,
                )
                route_photo_id, _ = record_received(
                    hashlib.sha1(b"api-route-photo").hexdigest(),
                    str(fixture_dir / "case_28_ordinary_event.jpg"),
                )
                route_state = PhotoState.RECEIVED
                for route_target in (
                    PhotoState.STABLE, PhotoState.NORMALIZED, PhotoState.FAST_SCORED,
                    PhotoState.GROUPED, PhotoState.VLM_SCORED, PhotoState.KEEP,
                    PhotoState.PENDING_REVIEW,
                ):
                    transition_photo(
                        route_photo_id, route_target, expected_state=route_state,
                        payload={"e2e": True},
                    )
                    route_state = route_target
                with database() as connection:
                    connection.execute(
                        """UPDATE photos SET normalized_path=?,stage_id='opening',
                        metadata_json=?,fast_result_json=?,vlm_result_json=? WHERE id=?""",
                        (
                            str(media_path),
                            json.dumps({"normalized_dimensions": [800, 600]}),
                            json.dumps({"duplicate_hint": "same-burst"}),
                            json.dumps({
                                "caption": "E2E public caption",
                                "reasons": ["e2e"],
                                "memory_trace": [],
                                "private_fixture": "must-not-appear",
                            }),
                            route_photo_id,
                        ),
                    )
                assert client.get("/api/photos?stage_id=opening").status_code == 200
                detail = client.get(f"/api/photos/{route_photo_id}")
                assert detail.status_code == 200 and "memory_rules" in detail.json()
                assert client.get(f"/api/photos/{route_photo_id}/events").status_code == 200
                decision = client.post(
                    f"/api/photos/{route_photo_id}/decision",
                    json={"decision": "approve", "reason": "E2E approval"},
                )
                assert decision.status_code == 200 and decision.json()["memory_updates"], decision.text
                published = client.post(
                    f"/api/photos/{route_photo_id}/publish",
                    json={"expected_state": "APPROVED"},
                )
                assert published.status_code == 200 and published.json()["state"] == "PUBLISHED", published.text
                public_gallery = client.get("/api/live")
                assert public_gallery.status_code == 200, public_gallery.text
                gallery_data = public_gallery.json()
                assert gallery_data["event_name"] == "E2E event"
                assert isinstance(gallery_data["event_date"], (str, type(None)))
                assert gallery_data["stages"] and gallery_data["by_stage"]
                public_fields = {
                    "photo_id", "stage_id", "stage_name", "image_url", "thumbnail_url", "width",
                    "height", "captured_at", "published_at", "caption",
                }
                photo_item = next(
                    item for item in gallery_data["items"]
                    if item["photo_id"] == route_photo_id
                )
                assert set(photo_item) == public_fields, photo_item
                assert photo_item["caption"] == "E2E public caption"
                public_json = json.dumps(gallery_data, ensure_ascii=False)
                for private_field in (
                    "source_path", "normalized_path", "vlm_result_json",
                    "memory_rule_ids_json", "private_fixture",
                ):
                    assert private_field not in public_json
                assert client.get(photo_item["image_url"]).status_code == 200
                assert any(
                    item == photo_item
                    for group in gallery_data["by_stage"]
                    for item in group["items"]
                )
                record(
                    "public_live_projection",
                    "PASS",
                    "HTML routes/assets and /api/live return grouped published data with only allowlisted photo fields and working media URLs",
                )

                for classification in ("OFF_TOPIC", "REJECT"):
                    gate_photo_id, _ = record_received(
                        hashlib.sha1(f"publish-gate-{classification}".encode()).hexdigest(),
                        str(fixture_dir / "case_28_ordinary_event.jpg"),
                    )
                    gate_state = PhotoState.RECEIVED
                    for gate_target in (
                        PhotoState.STABLE, PhotoState.NORMALIZED,
                        PhotoState.FAST_SCORED, PhotoState.GROUPED,
                        PhotoState.VLM_SCORED, PhotoState.UNKNOWN,
                        PhotoState.PENDING_REVIEW, PhotoState.APPROVED,
                    ):
                        transition_photo(
                            gate_photo_id,
                            gate_target,
                            expected_state=gate_state,
                            payload={"e2e": True},
                        )
                        gate_state = gate_target
                    with database() as connection:
                        connection.execute(
                            "UPDATE photos SET classification=? WHERE id=?",
                            (classification, gate_photo_id),
                        )
                    if classification == "REJECT":
                        reject_media = temp / "work" / "normalized" / "reject-xmp.jpg"
                        shutil.copyfile(
                            fixture_dir / "case_28_ordinary_event.jpg",
                            reject_media,
                        )
                        with database() as connection:
                            connection.execute(
                                "UPDATE photos SET normalized_path=? WHERE id=?",
                                (str(reject_media), gate_photo_id),
                            )
                    denied = client.post(
                        f"/api/photos/{gate_photo_id}/publish",
                        json={"expected_state": "APPROVED"},
                    )
                    assert denied.status_code == 409, denied.text
                    assert denied.json()["detail"]["code"] == "classification_not_publishable"
                    if classification == "REJECT":
                        rejected_xmp = client.post(
                            f"/api/photos/{gate_photo_id}/export-xmp"
                        )
                        assert rejected_xmp.status_code == 200, rejected_xmp.text
                        assert rejected_xmp.json()["stars"] == 0
                        reject_sidecar = Path(rejected_xmp.json()["xmp_path"])
                        assert 'xmp:Rating="0"' in reject_sidecar.read_text(encoding="utf-8")
                        reject_sidecar.unlink()

                xmp = client.post(f"/api/photos/{route_photo_id}/export-xmp")
                assert xmp.status_code == 200 and Path(xmp.json()["xmp_path"]).is_file(), xmp.text
                xmp_content = Path(xmp.json()["xmp_path"]).read_text(encoding="utf-8")
                assert 'rdf:about=""' in xmp_content and "xmp:Label=" in xmp_content
                assert 'xmp:Rating="5"' in xmp_content
                assert client.get("/api/costs").json()["pricing_status"] == "unpriced"

                from backend.llm_client import (
                    InsufficientBalanceError,
                    LLMClient,
                    LLMSettings,
                )

                settings = LLMSettings(
                    provider="tokendance",
                    base_url="https://gateway.invalid/v1",
                    model="tokenpay-channel-model",
                    api_key="e2e-test-key",
                    app_url="https://framedirector.example/e2e",
                    timeout_seconds=5,
                    dev_fallback=False,
                )
                sent_payloads = []

                async def priced_gateway(request):
                    payload = json.loads(request.content)
                    sent_payloads.append(payload)
                    return httpx.Response(200, json={
                        "id": "e2e-priced-request",
                        "model": "tokenpay-channel-model",
                        "choices": [{"message": {"content": "priced"}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                        "billing": {"amount": "0.0007", "currency": "USD"},
                    })

                priced_client = LLMClient(
                    settings,
                    transport=httpx.MockTransport(priced_gateway),
                )
                asyncio.run(priced_client.chat(
                    [{"role": "user", "content": "priced receipt"}],
                    model="spark-x2.6",
                ))

                async def unpriced_gateway(_request):
                    return httpx.Response(200, json={
                        "id": "e2e-unpriced-request",
                        "model": "tokenpay-channel-model",
                        "choices": [{"message": {"content": "unpriced"}}],
                        "usage": {"input_tokens": 5, "output_tokens": 2},
                    })

                unpriced_client = LLMClient(
                    settings,
                    transport=httpx.MockTransport(unpriced_gateway),
                )
                asyncio.run(unpriced_client.chat(
                    [{"role": "user", "content": "no receipt"}],
                    model="spark-x2.6",
                ))

                retry_responses = [
                    httpx.Response(
                        402,
                        json={"error": {"message": "insufficient balance"}},
                        headers={"TokenDance-Recovery-Action": "top_up_balance"},
                    ),
                    httpx.Response(200, json={
                        "id": "e2e-retry-request",
                        "model": "tokenpay-channel-model",
                        "choices": [{"message": {"content": "retried"}}],
                        "usage": {"prompt_tokens": 13, "completion_tokens": 3},
                        "billing": {"amount": "0.0003", "currency": "USD"},
                    }),
                ]

                async def retry_gateway(_request):
                    return retry_responses.pop(0)

                retry_client = LLMClient(
                    settings,
                    transport=httpx.MockTransport(retry_gateway),
                )

                async def run_retry():
                    try:
                        await retry_client.chat([
                            {"role": "user", "content": "retry accounting"}
                        ])
                    except InsufficientBalanceError as exc:
                        await retry_client.retry(exc)
                    else:
                        raise AssertionError("expected an explicit balance recovery")

                asyncio.run(run_retry())
                assert all(
                    payload["model"] == "tokenpay-channel-model"
                    for payload in sent_payloads
                )
                with database() as connection:
                    costs = {
                        row["request_id"]: dict(row)
                        for row in connection.execute(
                            "SELECT * FROM cost_records WHERE request_id LIKE 'e2e-%'"
                        ).fetchall()
                    }
                assert set(costs) == {
                    "e2e-priced-request", "e2e-unpriced-request", "e2e-retry-request"
                }, costs
                assert (
                    costs["e2e-priced-request"]["input_tokens"],
                    costs["e2e-priced-request"]["output_tokens"],
                    costs["e2e-priced-request"]["amount"],
                    costs["e2e-priced-request"]["currency"],
                    costs["e2e-priced-request"]["pricing_source"],
                ) == (11, 7, "0.0007", "USD", "provider_receipt")
                assert (
                    costs["e2e-unpriced-request"]["input_tokens"],
                    costs["e2e-unpriced-request"]["output_tokens"],
                    costs["e2e-unpriced-request"]["amount"],
                    costs["e2e-unpriced-request"]["currency"],
                    costs["e2e-unpriced-request"]["pricing_source"],
                ) == (5, 2, None, None, "unpriced")
                assert costs["e2e-retry-request"]["amount"] == "0.0003"
                cost_summary = client.get("/api/costs").json()
                assert cost_summary["calls"] == 3
                assert cost_summary["priced_calls"] == 2
                assert cost_summary["total_cost"] == "0.0010"
                burst = client.get("/api/bursts?stage_id=opening")
                assert burst.status_code == 200
                record(
                    "publication_xmp_cost_accounting",
                    "PASS",
                    "publish guard rejects OFF_TOPIC/REJECT; XMP exports Lightroom label; priced, unpriced, and retry usage persisted to cost_records",
                )
                import secrets
                key=secrets.token_urlsafe(24)
                os.environ["DIRECTOR_ACCESS_KEY"]=key
                try:
                    assert client.post("/api/photos/upload").status_code==401
                    for url in ["/api/session","/api/tokenpay/status","/api/events/stream?director=1",detail_image_url]:
                        assert client.get(url).status_code==401,url
                    assert client.get("/api/session",headers={"X-Director-Key":key}).status_code==200
                    for url in ["/live","/live/kiosk","/api/live"]:
                        assert client.get(url).status_code==200
                    with client.stream("GET","/api/events/stream") as stream:
                        frame=[]
                        for line in stream.iter_lines():
                            if not line: break
                            frame.append(line)
                        data=json.loads(frame[-1].removeprefix("data: "))
                        assert set(data)=={"event_id","photo_id","to_state"} and data["to_state"]=="PUBLISHED"
                    thumb=client.get(photo_item["thumbnail_url"])
                    assert thumb.status_code==200 and "immutable" in thumb.headers["cache-control"]
                    assert client.get(photo_item["thumbnail_url"],headers={"If-None-Match":thumb.headers["etag"]}).status_code==304
                    import io
                    from PIL import Image as PillowImage
                    with PillowImage.open(io.BytesIO(thumb.content)) as im:
                        assert im.format=="WEBP" and im.width<=480
                        record("public_cache","PASS",f"WebP {im.size}, {len(thumb.content)} bytes, immutable + ETag 304")
                    login=client.post("/api/access",json={"key":key})
                    assert "httponly" in login.headers["set-cookie"].lower()
                    assert client.get("/api/session").status_code==200
                    record("director_auth","PASS","401 private; header/cookie accepted; anonymous live + publication-only SSE")
                    title=client.get("/api/session").json()["event_name"]
                    res=client.post("/api/session/initialize",json={"agenda":{"source_text":"# 摄影师：两名\n器材：双机\n场地：大厅\n备注：禁闪","stages":agenda["stages"]}})
                    assert res.json()["session"]["event_name"]==title and title
                    record("title_preservation","PASS","notes did not replace locked event name")
                    start=time.monotonic()
                    def send_variant(index):
                        with PillowImage.open(upload_source) as image:
                            image=image.convert("RGB").resize((640,400))
                            image.paste((index*10,90,50),(0,0,50,50))
                            buf=io.BytesIO()
                            image.save(buf,"JPEG")
                        r=client.post("/api/photos/upload",files={"file":("burst.jpg",buf.getvalue(),"image/jpeg")})
                        assert r.status_code==202 and not r.json()["duplicate"],r.text
                        return r.json()["photo_id"]
                    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
                        batch=list(pool.map(send_variant,range(20)))
                    accepted=time.monotonic()-start
                    assert len(set(batch))==20
                    while time.monotonic()-start<90:
                        with database() as db:
                            states=db.execute("SELECT state,vlm_result_json FROM photos WHERE id IN ("+",".join("?"*20)+")",batch).fetchall()
                        assert all(x["state"]!="FAILED" for x in states)
                        if len(states)==20 and all(x["vlm_result_json"] for x in states):break
                        time.sleep(.1)
                    else: raise AssertionError("batch timeout")
                    record("parallel_upload_20","PASS",f"20 HTTP uploads accepted {accepted:.3f}s, processed {time.monotonic()-start:.3f}s, no SQLite errors")
                finally:
                    os.environ.pop("DIRECTOR_ACCESS_KEY",None)
                if "/api/events/stream" in paths:
                    with client.stream("GET", "/api/events/stream?director=1&after_id=0") as response:
                        lines: list[str] = []
                        for line in response.iter_lines():
                            lines.append(line)
                            if line == "":
                                break
                    if (response.status_code == 200
                            and any(line.startswith("id: ") for line in lines)
                            and any(line.startswith("event: photo.received") for line in lines)):
                        record("sse_event_replay", "PASS",
                               "stream replayed a committed photo.received event with SQLite event id")
                    else:
                        record("sse_event_replay", "FAIL",
                               f"no committed event frame received: {lines!r}")
                        failures += 1
                else:
                    record("sse_event_replay", "FAIL", "SSE endpoint is not registered")
                    failures += 1
        except Exception as exc:
            record("runtime_checks", "FAIL", f"{type(exc).__name__}: {exc}")
            failures += 1
        finally:
            if old_db is None:
                os.environ.pop("FRAMEDIRECTOR_DB", None)
            else:
                os.environ["FRAMEDIRECTOR_DB"] = old_db
            if old_work_dir is None:
                os.environ.pop("FRAMEDIRECTOR_WORK_DIR", None)
            else:
                os.environ["FRAMEDIRECTOR_WORK_DIR"] = old_work_dir
            if old_incoming_dir is None:
                os.environ.pop("FRAMEDIRECTOR_INCOMING_DIR", None)
            else:
                os.environ["FRAMEDIRECTOR_INCOMING_DIR"] = old_incoming_dir
            for name, value in old_llm_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    output = {"summary": {"checks": len(report), "failures": failures,
                          "skips": sum(row["status"] == "SKIP" for row in report)},
              "checks": report}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
