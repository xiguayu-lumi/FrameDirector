#!/usr/bin/env python3
"""Run local Milestone 1 CLI, API, and TokenDance recovery smoke checks."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import main as api  # noqa: E402
from backend import tokenpay_oauth  # noqa: E402
from backend.llm_client import LLMClient, LLMSettings  # noqa: E402
from backend.skill_runner import run_skill  # noqa: E402
from backend.storage.db import database  # noqa: E402
from backend.storage.state_machine import (  # noqa: E402
    InvalidTransition,
    PhotoState,
    list_events,
    record_received,
    transition_photo,
)


def run_cli(skill: str, payload: dict[str, Any]) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, str(ROOT / "skills" / skill / "run.py"), "--json-stdin"],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        check=False,
    )
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"{skill} did not emit one JSON response: {completed.stdout!r}; "
            f"stderr={completed.stderr!r}"
        ) from exc
    assert isinstance(response, dict), f"{skill} response must be a JSON object"
    assert (completed.returncode == 0) == response.get("ok"), (
        f"{skill} exit code and JSON status disagree: {completed.returncode}, {response}"
    )
    return response


def run_cli_args(skill: str, *arguments: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, str(ROOT / "skills" / skill / "run.py"), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        check=False,
    )
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"{skill} did not emit one JSON response: {completed.stdout!r}; "
            f"stderr={completed.stderr!r}"
        ) from exc
    assert isinstance(response, dict), f"{skill} response must be a JSON object"
    assert (completed.returncode == 0) == response.get("ok"), (
        f"{skill} exit code and JSON status disagree: {completed.returncode}, {response}"
    )
    return response


async def tokenpay_recovery_check() -> None:
    app_url = "https://framedirector.example/app"
    requests: list[tuple[dict[str, Any], str | None, str | None]] = []

    async def gateway(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(
            (
                payload,
                request.headers.get("X-App-URL"),
                request.headers.get("Authorization"),
            )
        )
        if len(requests) == 1:
            return httpx.Response(
                402,
                json={"error": {"message": "insufficient balance"}},
                headers={"TokenDance-Recovery-Action": "top_up_balance"},
            )
        return httpx.Response(
            200,
            json={
                "id": "tokenpay-retry-request",
                "model": payload["model"],
                "choices": [{"message": {"content": "recovered"}}],
                "usage": {"prompt_tokens": 17, "completion_tokens": 6},
                "billing": {"amount": "0.0042", "currency": "USD"},
            },
        )

    client = LLMClient(
        LLMSettings(
            provider="tokendance",
            base_url="https://gateway.invalid/v1",
            model="tokenpay-channel-model",
            api_key="smoke-test-key",
            app_url=app_url,
            timeout_seconds=5,
            dev_fallback=False,
        ),
        transport=httpx.MockTransport(gateway),
    )

    exchanges=[]
    async def exchange_stub(code: str, verifier: str) -> str:
        exchanges.append(verifier)
        if len(exchanges)==1:
            from backend.llm_client import LLMRequestError
            raise LLMRequestError("transport interrupted")
        assert code == "smoke-code"
        assert verifier
        return "smoke-test-key"

    original_exchange = tokenpay_oauth.exchange_tokenpay_code
    original_from_env = LLMClient.__dict__["from_env"]
    previous_app_url = os.environ.get("TOKENDANCE_APP_URL")
    os.environ["TOKENDANCE_APP_URL"] = app_url
    previous_model_config = {
        key: os.environ.get(key)
        for key in ("LLM_PROVIDER", "ASTUDIO_MODEL", "TOKENDANCE_MODEL")
    }
    os.environ["LLM_PROVIDER"] = "tokendance"
    os.environ["ASTUDIO_MODEL"] = "spark-x2.6"
    os.environ["TOKENDANCE_MODEL"] = "tokenpay-channel-model"
    configured = LLMSettings.from_env(api_key_override="smoke-test-key")
    assert configured.model == "tokenpay-channel-model"
    tokenpay_oauth.exchange_tokenpay_code = exchange_stub
    LLMClient.from_env = classmethod(lambda _cls, **_kwargs: client)
    try:
        request_body = {
            "messages": [{"role": "user", "content": "preserve this context"}],
            "model": "spark-x2.6",
            "temperature": 0.2,
        }
        with TestClient(api.app) as web:
            start = web.post("/api/tokenpay/oauth/start", json={})
            assert start.status_code == 200, start.text
            auth_query = parse_qs(urlsplit(start.json()["authorization_url"]).query)
            assert auth_query["app_url"] == [app_url]
            assert auth_query["code_challenge_method"] == ["S256"]
        callback = urlsplit(auth_query["callback_url"][0])
        state = parse_qs(callback.query)["state"][0]

        with TestClient(api.app) as web:
            assert web.get(f"{callback.path}?code=smoke-code&state={state}").status_code==502
            finish = web.get(f"{callback.path}?code=smoke-code&state={state}")
            assert exchanges[0]==exchanges[1]
            assert web.get(f"{callback.path}?code=smoke-code&state={state}").status_code==400
            assert finish.status_code == 200
            assert web.get("/api/tokenpay/status").json()["connected"]
            first = web.post("/api/llm/chat", json=request_body)
            assert first.status_code == 402, first.text
            recovery = first.json()["error"]
            assert recovery["code"] == "insufficient_balance"

        with TestClient(api.app) as web:
            assert web.get("/api/tokenpay/status").json()["connected"]
            retried = web.post(recovery["retry_url"])
            assert retried.status_code == 200, retried.text
            assert retried.json()["content"] == "recovered"

        assert len(requests) == 2, requests
        assert requests[0][0] == requests[1][0], "retry payload changed"
        assert requests[0][0]["model"] == "tokenpay-channel-model"
        assert all(request[1] == app_url for request in requests), requests
        assert all(request[2] == "Bearer smoke-test-key" for request in requests), requests
        with database() as connection:
            cost = connection.execute(
                "SELECT request_id,model,input_tokens,output_tokens,amount,currency,pricing_source "
                "FROM cost_records WHERE request_id='tokenpay-retry-request'"
            ).fetchone()
        assert cost is not None, "successful retry was not recorded"
        assert tuple(cost) == (
            "tokenpay-retry-request",
            "tokenpay-channel-model",
            17,
            6,
            "0.0042",
            "USD",
            "provider_receipt",
        ), tuple(cost) if cost else None

        async def reauthorize_gateway(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                402,
                json={"error": {"message": "API key must be reauthorized"}},
                headers={"TokenDance-Recovery-Action": "reauthorize_api_key"},
            )

        reauthorize_client = LLMClient(
            LLMSettings(
                provider="tokendance",
                base_url="https://gateway.invalid/v1",
                model="tokenpay-channel-model",
                api_key="smoke-test-key",
                app_url=app_url,
                timeout_seconds=5,
                dev_fallback=False,
            ),
            transport=httpx.MockTransport(reauthorize_gateway),
        )
        LLMClient.from_env = classmethod(
            lambda _cls, **_kwargs: reauthorize_client
        )
        with TestClient(api.app) as web:
            reauthorization = web.post("/api/llm/chat", json=request_body)
        assert reauthorization.status_code == 401, reauthorization.text
        assert (
            reauthorization.json()["error"]["code"]
            == "reauthorization_required"
        ), reauthorization.text
    finally:
        tokenpay_oauth.exchange_tokenpay_code = original_exchange
        LLMClient.from_env = original_from_env
        if previous_app_url is None:
            os.environ.pop("TOKENDANCE_APP_URL", None)
        else:
            os.environ["TOKENDANCE_APP_URL"] = previous_app_url
        for key, value in previous_model_config.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def storage_state_machine_check() -> None:
    sha1 = "a" * 40
    photo_id, created = record_received(sha1, "incoming/one.jpg")
    assert created
    photo = transition_photo(
        photo_id,
        PhotoState.STABLE,
        expected_state=PhotoState.RECEIVED,
        idempotency_key="smoke-stable-once",
        payload={
            "api_key": "must-not-be-logged",
            "nested": {"code_verifier": "must-not-be-logged", "kept": True},
        },
    )
    assert photo["state"] == PhotoState.STABLE.value
    duplicate_id, duplicate_created = record_received(
        sha1,
        "incoming/duplicate.jpg",
    )
    assert duplicate_id == photo_id and not duplicate_created
    try:
        transition_photo(
            photo_id,
            PhotoState.NORMALIZED,
            expected_state=PhotoState.RECEIVED,
        )
    except InvalidTransition:
        pass
    else:
        raise AssertionError("stale expected state should be rejected")
    events = list_events()
    assert [event["event_type"] for event in events] == [
        "photo.received",
        "photo.state_changed",
        "photo.duplicate_ignored",
    ]
    assert json.loads(events[1]["payload_json"]) == {"nested": {"kept": True}}
    with database() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        try:
            connection.execute(
                "UPDATE events SET reason = 'edited' WHERE id = ?",
                (events[0]["id"],),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("events log must be append-only")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="framedirector-m1-") as temporary:
        temp = Path(temporary)
        for name in ("DIRECTOR_ACCESS_KEY","PUBLIC_BASE_URL","TOKENDANCE_API_KEY","TOKENDANCE_MODEL","TOKENDANCE_APP_URL","TOKENDANCE_CALLBACK_URL","FRAMEDIRECTOR_MEMORY_PATH"):
            os.environ[name]=""
        os.environ["LLM_PROVIDER"]="tokendance"
        previous_db_path = os.environ.get("FRAMEDIRECTOR_DB")
        os.environ["FRAMEDIRECTOR_DB"] = str(temp / "smoke.sqlite3")
        storage_state_machine_check()
        photo_dir = temp / "photos"
        generated = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "generate_test_photos.py"),
                "--output-dir",
                str(photo_dir),
                "--count",
                "5",
                "--omit-stage",
                "reception",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=ROOT,
            check=False,
        )
        assert generated.returncode == 0, generated.stderr
        photo = photo_dir / "photo_0001_clear.jpg"
        assert photo.is_file()

        agenda = run_cli(
            "event-planner",
            {
                "agenda_text": "# Smoke Event\n09:00-09:30 Opening\nPanel discussion",
                "event_name": "Smoke Event",
                "output_dir": str(temp / "operation"),
            },
        )
        assert agenda["ok"], agenda
        assert len(agenda["result"]["shot_plan"]["shots"]) == 2

        agenda_file = temp / "agenda.md"
        agenda_file.write_text(
            "# Direct CLI Smoke\n09:00-09:30 Opening\nPanel discussion\n",
            encoding="utf-8",
        )
        direct_agenda = run_cli_args(
            "event-planner",
            "--agenda-file",
            str(agenda_file),
            "--output-dir",
            str(temp / "operation-direct"),
        )
        assert direct_agenda["ok"], direct_agenda

        triage = run_cli("photo-triager", {"image": str(photo)})
        assert triage["ok"], triage
        assert triage["result"]["cv_status"] == "complete"
        assert triage["result"]["metrics"]["laplacian_variance"] >= 0
        direct_triage = run_cli_args("photo-triager", "--image", str(photo))
        assert direct_triage["ok"], direct_triage

        original_bytes = photo.read_bytes()
        rescue = run_cli(
            "photo-rescuer",
            {
                "image": str(photo),
                "stage": "arrival",
                "output_path": str(temp / "rescued" / "photo.jpg"),
            },
        )
        assert rescue["ok"], rescue
        rescue_result = rescue["result"]
        assert rescue_result["stage"] == "arrival"
        assert rescue_result["source_modified"] is False
        assert photo.read_bytes() == original_bytes
        if rescue_result["rescued"]:
            assert Path(rescue_result["output"]).is_file()
            assert Path(rescue_result["log_path"]).is_file()
        else:
            assert not Path(temp / "rescued" / "photo.jpg").exists()
        direct_rescue = run_cli_args(
            "photo-rescuer",
            "--image",
            str(photo),
            "--stage",
            "ceremony",
            "--output-path",
            str(temp / "rescued-direct" / "photo.jpg"),
        )
        assert direct_rescue["ok"], direct_rescue
        assert direct_rescue["result"]["stage"] == "ceremony"

        approval = run_cli(
            "gallery-publisher",
            {
                "images": [rescue_result.get("output", str(photo))],
                "status_file": str(temp / "gallery-status.json"),
                "decision": "approve",
                "actor": "smoke-operator",
                "memory_file":str(temp/"rules.json"),"memory_mirror":str(temp/"mirror.md"),
            },
        )
        assert approval["ok"], approval
        assert approval["result"]["publication_performed"] is False
        assert approval["result"]["decisions"][0]["decision"] == "approve"
        direct_approval = run_cli_args(
            "gallery-publisher",
            "--image",
            str(photo),
            "--status-file",
            str(temp / "gallery-status-direct.json"),
            "--memory-file",str(temp/"rules.json"),"--memory-mirror",str(temp/"mirror.md"),
            "--decision",
            "reject",
        )
        assert direct_approval["ok"], direct_approval
        assert direct_approval["result"]["decisions"][0]["decision"] == "reject"

        failure = run_cli("photo-triager", {"image": str(temp / "missing.jpg")})
        assert not failure["ok"] and failure["error"]["code"] == "IMAGE_NOT_FOUND"

        api_result = run_skill("photo-triager", {"image": str(photo)})
        assert api_result.exit_code == 0, api_result
        assert json.loads(api_result.stdout)["ok"] is True

        with TestClient(api.app) as web:
            health = web.get("/api/health").json()
            assert health["status"]=="ok" and health["storage"]=="sqlite-wal" and "mediapipe" in health
            triage_response = web.post(
                "/api/skills/photo-triager/run",
                json={"image": str(photo)},
            )
            assert triage_response.status_code == 200, triage_response.text
            assert triage_response.json()["ok"] is True
            unknown = web.post("/api/skills/not-a-skill/run", json={})
            assert unknown.status_code == 404
            with web.stream("GET", "/api/events/stream?director=1&after_id=0") as stream:
                assert stream.status_code == 200
                assert stream.headers["content-type"].startswith("text/event-stream")
                assert next(stream.iter_lines()).startswith("id:")

            conflict = web.post(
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
            assert conflict.status_code == 200
            conflict_body = conflict.json()
            assert conflict_body["valid"] is False
            assert {
                item["code"] for item in conflict_body["conflicts"]
            } >= {"flash_low_light_conflict", "single_photographer_overlap"}

            original_agenda = {
                "stages": [
                    {
                        "id": "opening",
                        "start": "09:00",
                        "end": "10:00",
                        "venue": "hall-a",
                        "must_haves": ["speaker"],
                    }
                ]
            }
            initialized = web.post(
                "/api/session/initialize",
                json={"event_name": "Smoke event", "agenda": original_agenda},
            )
            assert initialized.status_code == 200, initialized.text
            patch = web.post(
                "/api/plan/patch",
                json={"change": "拖堂 20 分钟", "base_agenda": original_agenda},
            )
            assert patch.status_code == 200, patch.text
            patch_body = patch.json()
            assert patch_body["diff"]["before"] == original_agenda
            assert patch_body["diff"]["after"]["stages"][0]["venue"] == "hall-a"
            assert patch_body["diff"]["after"]["stages"][0]["must_haves"] == ["speaker"]
            assert patch_body["diff"]["after"]["stages"][0]["start"] == "09:20"

            memory_path = temp / "smoke-memory.md"
            with database() as connection:
                connection.execute(
                    "UPDATE app_session SET memory_markdown_path=? WHERE id=1",
                    (str(memory_path),),
                )
            wrap_up = web.post(
                "/api/event/wrap-up",
                json={"remember": ["合影先确认缓冲时间"]},
            )
            assert wrap_up.status_code == 200, wrap_up.text
            wrap_body = wrap_up.json()
            assert wrap_body["memory_written"] == 1
            assert wrap_body["event_count"] >= 1
            assert "合影先确认缓冲时间" in wrap_body["markdown"]
            assert memory_path.is_file()
            mirror = memory_path.read_text(encoding="utf-8")
            assert "framedirector-memory:start" in mirror
            assert "合影先确认缓冲时间" in mirror

        asyncio.run(tokenpay_recovery_check())

        if previous_db_path is None:
            os.environ.pop("FRAMEDIRECTOR_DB", None)
        else:
            os.environ["FRAMEDIRECTOR_DB"] = previous_db_path

    print(
        "Milestone 1 smoke checks passed: four CLIs via JSON stdin and direct args, real image IO, "
        "SQLite WAL state/events, FastAPI dispatch/allowlist, plan conflict interception, patch preservation, "
        "wrap-up memory persistence, OAuth PKCE, attribution header, and same-payload TokenDance balance retry."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
