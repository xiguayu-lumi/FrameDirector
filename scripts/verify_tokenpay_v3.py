"""Offline protocol tests only. All upstream responses are isolated HTTP fixtures."""
import asyncio
import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))

def verify(folder):
    app_url="https://example.org/attribution/"
    api_key=secrets.token_urlsafe()
    os.environ.update(PYTHON_DOTENV_DISABLED="1",FRAMEDIRECTOR_DB=folder+"/db.sqlite3",
        FRAMEDIRECTOR_INCOMING_DIR=folder+"/incoming",FRAMEDIRECTOR_WORK_DIR=folder+"/work",
        FRAMEDIRECTOR_MEMORY_PATH=folder+"/memory.md",PUBLIC_BASE_URL="https://example.org",
        TOKENDANCE_APP_URL=app_url,TOKENDANCE_MODEL="qwen3-vl-plus",LLM_PROVIDER="tokendance",
        DIRECTOR_ACCESS_KEY=secrets.token_urlsafe(),TOKENDANCE_API_KEY="",TOKENDANCE_BALANCE_CHECK="true")
    from backend import main, llm_client as llm
    from backend.storage.db import database
    from backend.replan import deterministic
    from backend.pipeline.service import VLMDecision
    from pydantic import ValidationError
    calls=[]
    field="key"
    action="api_key_quota"
    answer={}
    balance=1000000
    def upstream(req):
        nonlocal balance
        if req.url.path.endswith("/auth/keys"):
            assert set(json.loads(req.content))=={"code","code_verifier","code_challenge_method"}
            return httpx.Response(200,json={field:api_key})
        assert req.headers.get_list("x-app-url")==[app_url]
        assert req.headers["authorization"]=="Bearer "+api_key
        if req.url.path.endswith("/user/balance"):
            return httpx.Response(200,json={"balance":{"balance":balance}})
        if req.url.path.endswith("/usage"):
            return httpx.Response(200,json={"items":[{"trace_id":"other","cost":500},{"trace_id":"match","cost":17}]})
        assert req.url.path.endswith("/chat/completions")
        calls.append(req.content)
        if action:
            return httpx.Response(402,json={"error":{"message":"recovery"}},headers={"TokenDance-Recovery-Action":action})
        balance-=17
        return httpx.Response(200,json={"trace_id":"match","id":str(len(calls)),"choices":[{"message":{"content":json.dumps(answer)}}]})

    original=httpx.AsyncClient
    def isolated(**kw):
        kw["transport"]=httpx.MockTransport(upstream)
        return original(**kw)
    with patch.object(httpx,"AsyncClient",isolated), TestClient(main.app,base_url="https://example.org") as client:
        assert client.post("/api/access",json={"key":os.environ["DIRECTOR_ACCESS_KEY"]}).status_code==200
        for field in ("key","api_key","access_token"):
            auth=client.post("/api/tokenpay/oauth/start",json={}).json()
            query=parse_qs(urlsplit(auth["authorization_url"]).query)
            callback=query["callback_url"][0]
            assert callback.startswith("https://example.org/api/tokenpay/callback?state=")
            assert query["app_url"]==[app_url]
            done=client.get(callback+"&code=fixture")
            assert done.is_success and api_key not in done.text
        with database() as db:
            assert db.execute("select api_key from tokenpay_credentials").fetchone()[0]!=api_key
        print("PASS S256 callback / three response fields / encrypted storage")
        stages=[dict(id="past",name="已完成",status="completed",start="08:00",end="08:30"),
                dict(id="s",name="主讲人",start="09:00",end="09:45",must_haves=["主讲"]),
                dict(id="p",name="下午圆桌",start="13:00",end="14:00"),
                dict(id="a",name="颁奖",start="15:00",end="16:00")]
        command="主讲人拖堂 25 分钟、下午圆桌改到 B 厅、颁奖取消闪光灯"
        edits=deterministic(command,stages[1:]).model_dump(exclude_none=True)
        assert edits["edits"][0]["end"]=="10:10" and edits["edits"][1]["venue"]=="B 厅" and edits["edits"][2]["flash_allowed"] is False
        client.post("/api/session/initialize",json={"event_name":"验收","agenda":{"stages":stages}}).raise_for_status()
        request=client.post("/api/plan/patch",json={"change":command})
        assert request.status_code==429 and request.json()["error"]["recovery_action"]==action
        action=None
        answer=edits
        retry=request.json()["error"]["retry_url"]
        result=client.post(retry)
        assert result.is_success and calls[-1]==calls[-2],result.text
        assert result.json()["diff"]["after"]["stages"][0]==stages[0]
        assert client.post(retry).status_code==404
        answer={"edits":[{"stage_id":"past","venue":"X"}]}
        assert client.post("/api/plan/patch",json={"change":"变更已完成阶段"}).status_code==422
        print("PASS quota / exact replay / forbidden edits / deterministic and structured patch")
        with database() as db:
            db.execute("INSERT INTO memory_rules(id,rule_json,markdown_text,active,revision,created_at,updated_at) VALUES('rule1','{}','优先主讲特写',1,1,'t','t')")
        action="top_up_balance"
        photo=root/"tests/fixtures/adversarial/case_28_ordinary_event.jpg"
        upload=client.post("/api/photos/upload",files={"file":("scene.jpg",photo.read_bytes(),"image/jpeg")}).json()
        for _ in range(120):
            pending=client.get("/api/llm/pending").json()
            if pending:break
            time.sleep(.1)
        assert pending and pending[0]["recovery_action"]==action
        action=None
        answer=dict(stage_id="s",classification="KEEP",reason_tags=["主讲特写"],must_have_hits=["主讲"],explanation="规则 rule1 要求主讲特写",stage_confidence=.9,applied_memory_rule_ids=["rule1"])
        try: VLMDecision.model_validate({**answer,"classification":"UNKNOWN"})
        except ValidationError: pass
        else: raise AssertionError("invalid classification accepted")
        resumed=client.post("/api/llm/retry/"+pending[0]["request_id"])
        assert resumed.json()["resumed"] and calls[-1]==calls[-2]
        for _ in range(100):
            detail=client.get("/api/photos/"+upload["photo_id"]).json()
            if detail.get("vlm_result"):break
            time.sleep(.1)
        assert detail["memory_rule_ids"]==["rule1"] and detail["stage_id"]=="s",detail
        costs=client.get("/api/costs?photo_id="+upload["photo_id"]).json()
        assert costs["total_cost"]=="0.000017" and costs["reconciliation"][0]["matches_receipt"]==1,costs
        print("PASS VLM resume / rule attribution / trace-matched micro-CNY reconciliation")
        os.environ["LLM_PROVIDER"]="openai_compatible"
        os.environ["ASTUDIO_MODEL"]="direct"
        os.environ["ASTUDIO_BASE_URL"]="https://direct.invalid/v1"
        os.environ["ASTUDIO_API_KEY"]=""
        os.environ["LLM_API_KEY"]=""
        assert not llm.LLMSettings.from_env().api_key
        print("PASS provider isolation")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        verify(folder)
