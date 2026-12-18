#!/usr/bin/env python3
"""Run the local v2 acceptance checks against the implemented API and storage."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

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
        print("COVER heic_decode: 0 (not exercised: no real HEIC fixture/encoder)")
    except Exception as exc:
        record("fixture_manifest", "FAIL", str(exc))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    old_db = os.environ.get("FRAMEDIRECTOR_DB")
    old_work_dir = os.environ.get("FRAMEDIRECTOR_WORK_DIR")
    failures = 0
    with tempfile.TemporaryDirectory(prefix="framedirector-v2-e2e-") as temp_dir:
        temp = Path(temp_dir)
        os.environ["FRAMEDIRECTOR_DB"] = str(temp / "e2e.sqlite3")
        os.environ["FRAMEDIRECTOR_WORK_DIR"] = str(temp / "work")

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
                   "40 distinct JPEG variants ingested concurrently; 40 unique hashes and rows")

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
                with upload_source.open("rb") as image_file:
                    upload = client.post(
                        "/api/photos/upload",
                        files={"file": ("upload.jpg", image_file, "image/jpeg")},
                    )
                assert upload.status_code == 202, upload.text
                uploaded = upload.json()
                assert uploaded.get("photo_id") and uploaded.get("duplicate") is False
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
                    "/api/photos/upload", "/api/photos", "/api/photos/{photo_id}",
                    "/api/photos/{photo_id}/events",
                    "/api/photos/{photo_id}/decision", "/api/photos/{photo_id}/publish",
                    "/api/photos/{photo_id}/export-xmp", "/api/costs",
                    "/api/session", "/api/events/stream", "/live",
                    "/api/plan/audit", "/api/plan/patch", "/api/event/wrap-up",
                )
                absent = [route for route in required_routes if route not in paths]
                if absent:
                    record("v2_api_routes", "FAIL",
                           "required contract routes are missing: " + ", ".join(absent))
                    failures += 1
                else:
                    record("v2_api_routes", "PASS", "all v2 contract routes are registered")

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

                conflict = client.post(
                    "/api/plan/audit",
                    json={
                        "agenda": {
                            "stages": [
                                {
                                    "id": "dark",
                                    "start": "11:00",
                                    "end": "11:30",
                                    "venue": "hall-a",
                                    "notes": "暗场，禁闪",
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
                    },
                )
                assert conflict.status_code == 200, conflict.text
                conflict_body = conflict.json()
                assert conflict_body["valid"] is False
                conflict_codes = {item["code"] for item in conflict_body["conflicts"]}
                assert "flash_low_light_conflict" in conflict_codes
                assert "single_photographer_overlap" in conflict_codes
                record(
                    "plan_conflict_intercept",
                    "PASS",
                    "audit blocks incompatible lighting and single-photographer overlaps",
                )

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
                record(
                    "plan_patch_preserves_shot_data",
                    "PASS",
                    "patch shifted timing while retaining stage, venue, and must-have data",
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
                if "/api/events/stream" in paths:
                    with client.stream("GET", "/api/events/stream?after_id=0") as response:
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

    output = {"summary": {"checks": len(report), "failures": failures,
                          "skips": sum(row["status"] == "SKIP" for row in report)},
              "checks": report}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
