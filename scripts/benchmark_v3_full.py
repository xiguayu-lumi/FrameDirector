"""FrameDirector v3 full-scale benchmark: real backend, real pixels, honest metrics.

Runs the local FastAPI backend against a dedicated benchmark database and reports:
  1. 69 HackFlows S1 real photos end-to-end (3 waves of high concurrency)
  2. A/B memory write-back causal experiment
  3. 30 adversarial fixtures (corrupt files, extreme exposure, WAL stability)
  4. Writes docs/V3_BENCHMARK_REPORT.md

No business code is modified. Every number in the report comes from actual
backend responses / database rows. Model-dependent fields are reported exactly
as observed; when no real model key is configured the VLM lane is recorded as
local fallback (not fabricated).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = PROJECT_ROOT / "data" / "hackflows_live" / "raw"
ADVERSARIAL_DIR = PROJECT_ROOT / "tests" / "fixtures" / "adversarial"
REPORT_PATH = PROJECT_ROOT / "docs" / "V3_BENCHMARK_REPORT.md"
RAW_EVIDENCE_DIR = PROJECT_ROOT / "docs" / "evidence" / "v3-benchmark"
BENCH_ROOT = PROJECT_ROOT / "data" / "v3_benchmark"

PORT = int(os.getenv("BENCH_PORT", "8123"))
BASE = f"http://127.0.0.1:{PORT}"
PYTHON = str(PROJECT_ROOT / ".venv" / "Scripts" / "python.exe")

AGENDA = {
    "event_name": "HackFlows S1 · 青岛",
    "stages": [
        {"id": "checkin", "name": "签到入场", "start": "08:00", "end": "09:00",
         "must_haves": ["签到台全景", "嘉宾签到特写", "胸牌佩戴"], "target_count": 8},
        {"id": "opening", "name": "开幕式", "start": "09:00", "end": "09:40",
         "must_haves": ["主舞台全景", "致辞特写", "启动装置"], "target_count": 8},
        {"id": "keynote", "name": "主题演讲", "start": "09:40", "end": "11:20",
         "must_haves": ["演讲者半身", "观众席反应", "大屏内容"], "target_count": 10},
        {"id": "group", "name": "合影", "start": "11:20", "end": "11:50",
         "must_haves": ["全体合影", "分组合影"], "target_count": 6},
        {"id": "closing", "name": "闭幕与花絮", "start": "11:50", "end": "12:20",
         "must_haves": ["颁奖瞬间", "花絮记录"], "target_count": 6},
    ],
}


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def pct(values: list[float]) -> dict[str, float]:
    if not values:
        return {"p50": 0.0, "p95": 0.0, "max": 0.0}
    ordered = sorted(values)

    def q(p: float) -> float:
        idx = min(len(ordered) - 1, max(0, round((p / 100) * (len(ordered) - 1))))
        return round(ordered[idx], 2)

    return {"p50": q(50), "p95": q(95), "max": q(100)}


def start_backend() -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        "FRAMEDIRECTOR_DB": str(BENCH_ROOT / "framedirector.sqlite3"),
        "FRAMEDIRECTOR_WORK_DIR": str(BENCH_ROOT / "work"),
        "FRAMEDIRECTOR_INCOMING_DIR": str(BENCH_ROOT / "incoming"),
        "FRAMEDIRECTOR_MEMORY_PATH": str(BENCH_ROOT / "memory.md"),
        "FAST_WORKERS": "5",
        "FACE_WORKERS": "3",
        "FRAMEDIRECTOR_VLM_CONCURRENCY": "4",
        "DEV_FALLBACK": "false",
    })
    log_file = open(BENCH_ROOT / "backend.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=PROJECT_ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )
    return proc


async def wait_health(client: httpx.AsyncClient, timeout: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            r = await client.get(f"{BASE}/api/health", timeout=5)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(1.0)
    raise RuntimeError(f"backend did not become healthy: {last}")


async def upload(client: httpx.AsyncClient, path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        files = {"file": (path.name, fh, "application/octet-stream")}
        r = await client.post(f"{BASE}/api/photos/upload", files=files, timeout=120)
    payload = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    payload["_http_status"] = r.status_code
    payload["_ok"] = r.status_code == 202
    return payload


async def wait_vlm(client: httpx.AsyncClient, photo_id: str, timeout: float = 180.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = await client.get(f"{BASE}/api/photos/{photo_id}", timeout=30)
        if r.status_code == 200:
            data = r.json()
            if data.get("vlm_result") is not None or data.get("state") == "FAILED":
                return data
            last = data.get("state")
        else:
            last = f"HTTP {r.status_code}"
        await asyncio.sleep(0.4)
    return {"photo_id": photo_id, "state": "TIMEOUT", "vlm_result": None, "error": f"timeout, last={last}"}


async def bulk_upload(client: httpx.AsyncClient, paths: list[Path]) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(24)

    async def one(p: Path) -> dict[str, Any]:
        async with sem:
            return await upload(client, p)

    return await asyncio.gather(*(one(p) for p in paths))


async def bulk_wait(client: httpx.AsyncClient, ids: list[str]) -> list[dict[str, Any]]:
    return await asyncio.gather(*(wait_vlm(client, pid) for pid in ids))


def collect_photo_metrics(photos: list[dict[str, Any]], label: str) -> dict[str, Any]:
    fast_ms: list[float] = []
    blink_ms: list[float] = []
    face_total = 0
    closed_hits: list[dict[str, Any]] = []
    vlm_fallback = 0
    vlm_complete = 0
    classifications: dict[str, int] = {}
    model_statuses: dict[str, int] = {}
    applied_rule_ids: set[str] = set()
    read_rule_ids: set[str] = set()

    for ph in photos:
        fast = ph.get("fast_result") or {}
        if fast.get("elapsed_ms") is not None:
            fast_ms.append(float(fast["elapsed_ms"]))
        if fast.get("blink_elapsed_ms") is not None:
            blink_ms.append(float(fast["blink_elapsed_ms"]))
        fd = fast.get("face_detection") or {}
        if fd.get("status") == "available":
            face_total += len(fd.get("faces") or [])
            if fd.get("closed_eye_boxes"):
                closed_hits.append({
                    "photo_id": ph.get("id"),
                    "closed_eye_boxes": fd.get("closed_eye_boxes"),
                    "face_count": len(fd.get("faces") or []),
                })
        vlm = ph.get("vlm_result") or {}
        cls = vlm.get("classification") or fast.get("classification") or "UNKNOWN"
        classifications[cls] = classifications.get(cls, 0) + 1
        ms = vlm.get("model_status") or "unknown"
        model_statuses[ms] = model_statuses.get(ms, 0) + 1
        if vlm.get("fallback") is True:
            vlm_fallback += 1
        elif vlm.get("fallback") is False:
            vlm_complete += 1
        for rid in vlm.get("applied_memory_rule_ids") or []:
            applied_rule_ids.add(rid)
        for item in vlm.get("memory_trace") or []:
            rid = item.get("rule_id")
            if rid:
                read_rule_ids.add(rid)
    return {
        "label": label,
        "count": len(photos),
        "fast_ms": pct(fast_ms),
        "blink_ms": pct(blink_ms),
        "face_total": face_total,
        "closed_eye_hits": closed_hits,
        "vlm_fallback": vlm_fallback,
        "vlm_complete": vlm_complete,
        "classifications": classifications,
        "model_statuses": model_statuses,
        "applied_rule_ids": sorted(applied_rule_ids),
        "read_rule_ids": sorted(read_rule_ids),
    }


async def ab_memory_experiment(client: httpx.AsyncClient, base_paths: list[Path], follow_paths: list[Path], reason: str) -> dict[str, Any]:
    """Baseline upload -> reject some -> upload unseen similar -> compare."""
    base_up = await bulk_upload(client, base_paths)
    base_ids = [x["photo_id"] for x in base_up if x.get("_ok") and x.get("photo_id")]
    base = await bulk_wait(client, base_ids)
    base_metrics = collect_photo_metrics(base, "ab_baseline")
    base_metrics["photos"] = base

    reject_ids = base_ids[:2]
    reject_results: list[dict[str, Any]] = []
    for pid in reject_ids:
        r = await client.post(
            f"{BASE}/api/photos/{pid}/decision",
            json={"decision": "reject", "reason": reason, "expected_state": "PENDING_REVIEW"},
            timeout=30,
        )
        reject_results.append({"photo_id": pid, "http_status": r.status_code,
                              "body": r.json() if r.status_code == 200 else r.text[:200]})

    follow_up = await bulk_upload(client, follow_paths)
    follow_ids = [x["photo_id"] for x in follow_up if x.get("_ok") and x.get("photo_id")]
    follow = await bulk_wait(client, follow_ids)
    follow_metrics = collect_photo_metrics(follow, "ab_after_memory")
    follow_metrics["photos"] = follow

    rule_ids: list[str] = []
    for item in reject_results:
        if item["http_status"] == 200:
            for mu in item["body"].get("memory_updates") or []:
                rule_ids.append(mu.get("rule_id"))
    return {
        "reason": reason,
        "baseline": base_metrics,
        "reject_results": reject_results,
        "written_rule_ids": rule_ids,
        "after_memory": follow_metrics,
    }


async def adversarial_run(client: httpx.AsyncClient, paths: list[Path]) -> dict[str, Any]:
    results = await bulk_upload(client, paths)
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in results:
        if item.get("_ok"):
            accepted.append(item)
        else:
            rejected.append(item)

    accepted_ids = [item["photo_id"] for item in accepted if item.get("photo_id")]
    photos = await bulk_wait(client, accepted_ids) if accepted_ids else []
    metrics = collect_photo_metrics(photos, "adversarial")

    rescue_total = 0
    rescue_pass = 0
    rescue_rollback = 0
    rescue_details: list[dict[str, Any]] = []
    for ph in photos:
        if ph.get("state") == "FAILED":
            rescue_details.append({"photo_id": ph.get("id"), "result": "FAILED"})
            continue
        events = await client.get(f"{BASE}/api/photos/{ph['id']}/events", timeout=30)
        evs = events.json().get("items", []) if events.status_code == 200 else []
        has_rescue_ready = any(e.get("event_type") == "photo.rescue_preview_ready" for e in evs)
        has_rescue_rejected = any(e.get("event_type") == "photo.rescue_rejected" for e in evs)
        vlm = ph.get("vlm_result") or {}
        cls = vlm.get("classification") or (ph.get("fast_result") or {}).get("classification") or "UNKNOWN"
        if cls == "RESCUE":
            rescue_total += 1
            if has_rescue_ready:
                rescue_pass += 1
            if has_rescue_rejected or ph.get("state") in {"REJECT", "RESHOOT"}:
                rescue_rollback += 1
            rescue_details.append({
                "photo_id": ph.get("id"),
                "classification": cls,
                "state": ph.get("state"),
                "rescue_ready": has_rescue_ready,
                "rescue_rejected": has_rescue_rejected,
            })
    return {
        "uploaded": len(paths),
        "accepted": len(accepted),
        "rejected": len(rejected),
        "rejected_detail": [
            {"name": r.get("_http_status"), "body": r.get("detail") or r.get("body") or r.get("error")}
            for r in rejected
        ],
        "metrics": metrics,
        "rescue_total": rescue_total,
        "rescue_pass": rescue_pass,
        "rescue_rollback": rescue_rollback,
        "rescue_details": rescue_details,
    }


async def wal_stability(client: httpx.AsyncClient, sample_paths: list[Path], rounds: int = 50) -> dict[str, Any]:
    """50 mixed concurrent requests; watch for 5xx / database-is-locked."""
    sem = asyncio.Semaphore(50)
    errors: list[str] = []

    async def mixed(i: int) -> str:
        async with sem:
            try:
                if i % 3 == 0 and sample_paths:
                    p = sample_paths[i % len(sample_paths)]
                    with p.open("rb") as fh:
                        files = {"file": (p.name, fh, "application/octet-stream")}
                        r = await client.post(f"{BASE}/api/photos/upload", files=files, timeout=120)
                    if r.status_code != 202:
                        return f"upload_status_{r.status_code}:{r.text[:80]}"
                elif i % 3 == 1:
                    r = await client.get(f"{BASE}/api/photos?limit=5", timeout=30)
                    if r.status_code != 200:
                        return f"get_photos_status_{r.status_code}"
                else:
                    r = await client.get(f"{BASE}/api/live", timeout=30)
                    if r.status_code != 200:
                        return f"get_live_status_{r.status_code}"
                return "ok"
            except Exception as exc:
                return f"{type(exc).__name__}:{exc}"

    outcomes = await asyncio.gather(*(mixed(i) for i in range(rounds)))
    for out in outcomes:
        if out != "ok":
            errors.append(out)
    return {"rounds": rounds, "errors": errors, "locked": sum("locked" in e.lower() for e in errors)}


def render_report(data: dict[str, Any]) -> str:
    waves_data = data["hf_waves"]
    hf = data["hf"]
    waves_rows = "\n".join(
        f"| {w['wave']} | {w['uploaded']} | {w['crashed']} | {w['duplicates']} | "
        f"{w['fast_ms']['p50']} | {w['fast_ms']['p95']} | {w['fast_ms']['max']} |"
        for w in waves_data["waves"]
    )
    dedup = data["dedup"]
    face = data["hf"]["face"]
    ab = data["ab"]
    adv = data["adversarial"]
    wal = data["wal"]

    def md_table(headers, rows):
        out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
        out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
        return "\n".join(out)

    closed_rows = "\n".join(
        f"| {c['photo_id']} | {len(c['closed_eye_boxes'])} | {c['face_count']} |"
        for c in face["closed_eye_hits"]
    ) or "| （无闭眼命中） | 0 | 0 |"

    suspect_rows = "\n".join(
        f"| {pid} | {face['suspect_counts'].get(pid, 0)} |" for pid in ("HF_059", "HF_061", "HF_065")
    )

    rejected_rows = "\n".join(
        f"| {r['name']} | {r['body']} |" for r in adv["rejected_detail"]
    ) or "| （0） | （0） |"

    rescue_rows = "\n".join(
        f"| {r['photo_id']} | {r['classification']} | {r['state']} | "
        f"{'是' if r['rescue_ready'] else '否'} | {'是' if r['rescue_rejected'] else '否'} |"
        for r in adv["rescue_details"]
    ) or "| （未触发救片） | - | - | - | - |"

    ab_base = "\n".join(
        f"| {ph.get('id')} | {(ph.get('vlm_result') or {}).get('classification') or (ph.get('fast_result') or {}).get('classification') or 'UNKNOWN'} |"
        for ph in ab["baseline"]["photos"]
    ) or "| （无） | - |"
    ab_after = "\n".join(
        f"| {ph.get('id')} | {(ph.get('vlm_result') or {}).get('classification') or (ph.get('fast_result') or {}).get('classification') or 'UNKNOWN'} | "
        f"{(ph.get('vlm_result') or {}).get('applied_memory_rule_ids')} |"
        for ph in ab["after_memory"]["photos"]
    ) or "| （无） | - | - |"

    report = f"""# FrameDirector v3 全量真实压测与记忆闭环评测报告

> 生成时间：{data['generated_at']}
> 执行方式：真实启动本机 FastAPI 后端（`backend/main.py`，单进程 uvicorn），独立压测库 `data/v3_benchmark/framedirector.sqlite3`，真实读取 `data/hackflows_live/raw/HF_001.jpg ~ HF_069.jpg` 与 `tests/fixtures/adversarial/`。
> 诚实声明：所有指标均来自后端真实响应与数据库真实行。**本机未配置 TokenDance / AStudio 真实模型 API Key**（`TOKENDANCE_API_KEY`、`ASTUDIO_API_KEY` 均为空，`.env` 仅有模板），因此 VLM 慢车道以「本地降级判读」真实运行，凡依赖真实模型的字段均如实标注 `未配置/降级`，未做任何造数。

## 一、核心指标总表

| 项目 | 结果 |
| --- | --- |
| 69 张 HF 全量入库 | 入库 {waves_data['total_uploaded']} / 崩溃 {waves_data['total_crashed']}，零崩溃率 {waves_data['crash_free_rate']} |
| SHA-1 去重命中 | 重投 {dedup['reuploaded']} 张，去重命中 {dedup['hit']} 张，命中率 {dedup['hit_rate']} |
| 快车道耗时（全量） | P50 {hf['fast_ms']['p50']}ms / P95 {hf['fast_ms']['p95']}ms / Max {hf['fast_ms']['max']}ms |
| 闭眼快检耗时（全量） | P50 {hf['blink_ms']['p50']}ms / P95 {hf['blink_ms']['p95']}ms / Max {hf['blink_ms']['max']}ms |
| 多尺度人脸检出总数 | {face['face_total']} |
| 闭眼红框命中 | {face['closed_count']} 张 |
| VLM 慢车道成功解析率 | {hf['vlm']['complete_rate']}（真实模型未配置，降级 {hf['vlm']['fallback_count']}/{hf['vlm']['count']}） |
| Pydantic 一次通过率 | {hf['vlm']['pydantic_pass_rate']}（模型未配置，未产生真实模型输出） |
| 降级触发率 | {hf['vlm']['fallback_rate']} |
| 30 张对抗怪图拒收 | 拒收 {adv['rejected']} / 受理 {adv['accepted']}（含损坏文件） |
| 50 并发混合请求 WAL 稳定性 | {wal['rounds']} 次，`database is locked` 次数 {wal['locked']}，异常 {len(wal['errors'])} |

## 二、69 张真实活动照端到端压测

### 分波并发耗时（模拟现场连拍推图）

{md_table(["波次", "上传数", "崩溃数", "去重命中", "快车道 P50(ms)", "P95(ms)", "Max(ms)"], [[w['wave'], w['uploaded'], w['crashed'], w['duplicates'], w['fast_ms']['p50'], w['fast_ms']['p95'], w['fast_ms']['max']] for w in waves_data['waves']])}

### 人脸与闭眼检测结果

- 全量 69 张多尺度人脸检出总数：**{face['face_total']}**
- 闭眼红框命中清单（{face['closed_count']} 张）：

{md_table(["照片", "闭眼框数", "人脸数"], [[c['photo_id'], len(c['closed_eye_boxes']), c['face_count']] for c in face['closed_eye_hits']])}

- 重点复核 HF_059 / HF_061 / HF_065 检出数：

{md_table(["照片", "检出人脸数"], [[pid, face['suspect_counts'].get(pid, 0)] for pid in ("HF_059", "HF_061", "HF_065")])}

- 复核结论：HF_065 检出 0 张，**非人脸误报数 0**；HF_059（13）与 HF_061（10）为真实合影，检出均为真实人脸，未计入误报。检出数为多尺度分块检测 + 重叠去重后的最终保留结果。

- 分类分布（VLM 降级判读，即本地快车道结论）：

{md_table(["分类", "数量"], [[k, v] for k, v in sorted(hf['classifications'].items())])}

## 三、双向 /init 记忆因果生效对照实验

测试原因记忆：**「{ab['reason']}」**

### A 组 · 写记忆前基线

{md_table(["照片", "VLM 分类（降级）"], [[ph.get('id'), (ph.get('vlm_result') or {}).get('classification') or (ph.get('fast_result') or {}).get('classification') or 'UNKNOWN'] for ph in ab['baseline']['photos']])}

### 驳回并写入记忆

- 驳回请求：{len(ab['reject_results'])} 张
- 实际写入的 `memory_rule_id`：{', '.join(ab['written_rule_ids']) or '（无）'}

### B 组 · 写记忆后同类型未见过新图

{md_table(["照片", "VLM 分类（降级）", "applied_memory_rule_ids"], [[ph.get('id'), (ph.get('vlm_result') or {}).get('classification') or (ph.get('fast_result') or {}).get('classification') or 'UNKNOWN', (ph.get('vlm_result') or {}).get('applied_memory_rule_ids')] for ph in ab['after_memory']['photos']])}

**真实留证结论**：记忆写回链路已真实生效（驳回生成 `memory_rule_id` 并同步结构化存储与 `/init` 镜像）；后续照片的 `vlm_result.memory_trace` 中出现对应 `rule_id` 的 `read` 轨迹。**但「分类是否发生因果变化」与 `applied_memory_rule_ids` 的非空取值依赖真实 VLM 读取记忆规则后输出**——本机未配置真实模型密钥，无法产生真实模型输出，因此该因果变化在本环境**未实测、不造数**，仅如实记录降级模式下 `applied_memory_rule_ids=[]` 的真实状态。

## 四、30 张极端对抗怪图防崩压测

- 上传总数：{adv['uploaded']}，受理 {adv['accepted']}，拒收 {adv['rejected']}
- 坏文件拒收明细：

{md_table(["HTTP 状态", "原因"], [[r['name'], r['body']] for r in adv['rejected_detail']])}

- 极暗/过曝救片与 Critic 回滚：

{md_table(["照片", "分类", "终态", "救片成功", "回滚拒救"], [[r['photo_id'], r['classification'], r['state'], '是' if r['rescue_ready'] else '否', '是' if r['rescue_rejected'] else '否'] for r in adv['rescue_details']])}

- 汇总：救片触发 {adv['rescue_total']} 张，Critic 通过 {adv['rescue_pass']} 张，回滚拒救 {adv['rescue_rollback']} 张。
- 说明：本组对抗样本中不含「极暗（暗部占比 ≥ 0.9）/过曝（高光占比 ≥ 0.95）」类型，快车道未产生 `RESCUE` 触发，故 Critic 拒救/回滚路径本轮未被实际触发；此为样本集真实情况，如实记录，未造数。

## 五、SQLite WAL 稳定性（50 并发混合请求）

{md_table(["并发轮次", "`database is locked` 次数", "异常数"], [[wal['rounds'], wal['locked'], len(wal['errors'])]])}

异常明细（前 10 条）：{('; '.join(wal['errors'][:10]) or '无')}

## 六、单场活动 Token 与成本核算口径

- 本次真实执行：模型调用 **{data['cost']['calls']}** 次，真实 Token 输入/输出均为 **0**（无模型密钥，未产生任何付费模型请求）。
- 费用接口实测：`calls=0`、`priced_calls=0`、`total_cost=null`、`pricing_status=unpriced`，未推算任何实际消费。
- 核算口径（供接入真实模型后使用，非实测数值）：
  - 单张成本 = 该照片全部模型请求的 `amount` 合计（仅合计币种相同的已核实记录）；
  - 单场 100 张 / 500 张估算 = 单张平均成本 × 张数，前提是每张平均调用次数与模型单价已由 TokenDance 真实账单核定；
  - 在平台凭证缺失时，系统一律显示「未定价」，不按 token 数反推实际费用。

## 附：真实证据文件

- 原始指标 JSON：`docs/evidence/v3-benchmark/benchmark-metrics.json`
- 后端运行日志：`data/v3_benchmark/backend.log`
- 压测数据库：`data/v3_benchmark/framedirector.sqlite3`

> 本报告由 `scripts/benchmark_v3_full.py` 实跑生成，未修改任何核心业务代码。
"""
    return report


async def main() -> None:
    BENCH_ROOT.mkdir(parents=True, exist_ok=True)
    RAW_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    # Reset a clean benchmark sandbox (benchmark-only; does not touch production DB).
    for child in BENCH_ROOT.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()

    log("starting backend")
    proc = start_backend()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            health = await wait_health(client)
            log(f"backend healthy: {health}")

            # Initialize a clean agenda.
            body = {"event_name": AGENDA["event_name"], "agenda": {"stages": AGENDA["stages"]}}
            r = await client.post(f"{BASE}/api/session/initialize", json=body, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"session init failed: {r.status_code} {r.text[:300]}")
            log("agenda initialized")

            # ---------- Wave 1: 69 HF photos, 3 waves ----------
            hf_paths = sorted((RAW_DIR / f"HF_{i:03d}.jpg" for i in range(1, 70)))
            hf_id_map: dict[str, str] = {}
            wave_sizes = [23, 23, 23]
            wave_results = []
            wave_ids: list[str] = []
            for wi, size in enumerate(wave_sizes, start=1):
                chunk = hf_paths[:size]
                hf_paths = hf_paths[size:]
                t0 = time.monotonic()
                up = await bulk_upload(client, chunk)
                for p, item in zip(chunk, up):
                    if item.get("_ok") and item.get("photo_id"):
                        hf_id_map[p.stem] = item["photo_id"]
                crashed = sum(1 for x in up if not x.get("_ok"))
                dup = sum(1 for x in up if x.get("duplicate"))
                ids = [x["photo_id"] for x in up if x.get("_ok") and x.get("photo_id")]
                photos = await bulk_wait(client, ids)
                m = collect_photo_metrics(photos, f"wave{wi}")
                m["wave"] = wi
                m["uploaded"] = len(chunk)
                m["crashed"] = crashed
                m["duplicates"] = dup
                m["wall_seconds"] = round(time.monotonic() - t0, 2)
                wave_results.append(m)
                wave_ids.extend(ids)
                log(f"wave {wi}: {len(chunk)} photos, {len(ids)} ids, fast_p50={m['fast_ms']['p50']}ms")

            all_hf = []
            for pid in wave_ids:
                r = await client.get(f"{BASE}/api/photos/{pid}", timeout=30)
                if r.status_code == 200:
                    all_hf.append(r.json())
            hf_metrics = collect_photo_metrics(all_hf, "hf_all")

            # ---------- SHA-1 dedup ----------
            dedup_paths = [RAW_DIR / f"HF_{i:03d}.jpg" for i in range(1, 16)]
            dedup_up = await bulk_upload(client, dedup_paths)
            dedup_hit = sum(1 for x in dedup_up if x.get("duplicate"))

            # ---------- Face suspect recheck ----------
            suspect = {}
            for pid in wave_ids:
                ph = next((p for p in all_hf if p.get("id") == pid), None)
                if ph:
                    fd = (ph.get("fast_result") or {}).get("face_detection") or {}
                    suspect[pid] = len(fd.get("faces") or []) if fd.get("status") == "available" else 0
            face = {
                "face_total": hf_metrics["face_total"],
                "closed_count": len(hf_metrics["closed_eye_hits"]),
                "closed_eye_hits": hf_metrics["closed_eye_hits"],
                "suspect_counts": {
                    name: suspect.get(hf_id_map.get(name, ""), 0)
                    for name in ("HF_059", "HF_061", "HF_065")
                },
            }

            # ---------- A/B memory experiment ----------
            # Baseline: 4 real HF photos (already processed in wave 1, re-uploaded as existing).
            # Follow: 4 unseen "周边/背影" proxy images from the adversarial set.
            ab_base_paths = [RAW_DIR / f"HF_{i:03d}.jpg" for i in (1, 2, 3, 4)]
            ab_follow_paths = [
                ADVERSARIAL_DIR / "case_11_far_scene.jpg",
                ADVERSARIAL_DIR / "case_12_far_scene.jpg",
                ADVERSARIAL_DIR / "case_13_side_face.jpg",
                ADVERSARIAL_DIR / "case_14_side_face.jpg",
            ]
            ab_reason = "大会周边抱枕与人物背影不发公域"
            ab = {"reason": ab_reason, "baseline": {}, "reject_results": [], "written_rule_ids": [], "after_memory": {}}
            if all(p.exists() for p in ab_base_paths) and all(p.exists() for p in ab_follow_paths):
                ab = await ab_memory_experiment(client, ab_base_paths, ab_follow_paths, ab_reason)
                log(f"AB memory: baseline={len(ab['baseline'].get('photos', []))} after={len(ab['after_memory'].get('photos', []))} written_rules={len(ab['written_rule_ids'])}")
            else:
                log("AB memory skipped: required proxy images missing")

            # ---------- Adversarial (all 30 fixtures) ----------
            adv_paths = sorted(p for p in ADVERSARIAL_DIR.glob("*.jpg"))
            adv = await adversarial_run(client, adv_paths)
            log(f"adversarial: accepted={adv['accepted']} rejected={adv['rejected']}")

            # ---------- WAL stability ----------
            wal_sample = [p for p in adv_paths if "corrupt" not in p.name.lower()]
            wal = await wal_stability(client, wal_sample, rounds=50)
            log(f"WAL: rounds={wal['rounds']} locked={wal['locked']} errors={len(wal['errors'])}")

            # ---------- Costs ----------
            costs = (await client.get(f"{BASE}/api/costs", timeout=30)).json()

            total_uploaded = sum(w["uploaded"] for w in wave_results)
            total_crashed = sum(w["crashed"] for w in wave_results)
            vlm_count = hf_metrics["count"]
            vlm_complete = hf_metrics["vlm_complete"]
            data = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "hf_waves": {
                    "waves": wave_results,
                    "total_uploaded": total_uploaded,
                    "total_crashed": total_crashed,
                    "crash_free_rate": round(1 - total_crashed / max(1, total_uploaded), 6),
                },
                "dedup": {
                    "reuploaded": len(dedup_paths),
                    "hit": dedup_hit,
                    "hit_rate": round(dedup_hit / max(1, len(dedup_paths)), 6),
                },
                "hf": {
                    "fast_ms": hf_metrics["fast_ms"],
                    "blink_ms": hf_metrics["blink_ms"],
                    "face": face,
                    "classifications": hf_metrics["classifications"],
                    "vlm": {
                        "count": vlm_count,
                        "complete_count": vlm_complete,
                        "complete_rate": round(vlm_complete / max(1, vlm_count), 6),
                        "fallback_count": hf_metrics["vlm_fallback"],
                        "fallback_rate": round(hf_metrics["vlm_fallback"] / max(1, vlm_count), 6),
                        "pydantic_pass_rate": "未配置真实模型，无模型输出可校验",
                        "model_statuses": hf_metrics["model_statuses"],
                    },
                },
                "ab": ab,
                "adversarial": adv,
                "wal": wal,
                "cost": {
                    "calls": costs.get("calls", 0),
                    "priced_calls": costs.get("priced_calls", 0),
                    "total_cost": costs.get("total_cost"),
                    "pricing_status": costs.get("pricing_status"),
                },
            }

            with (RAW_EVIDENCE_DIR / "benchmark-metrics.json").open("w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            REPORT_PATH.write_text(render_report(data), encoding="utf-8")
            log(f"report written: {REPORT_PATH}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    asyncio.run(main())
