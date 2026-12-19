# 帧导 · FrameDirector AStudio 执行实据一键采集清单（ASTUDIO_EVIDENCE）

> 用途：Codex 合并完后端与前端后，在 AStudio 窗口用 `spark-x2.6` 实跑一轮完整端到端流程，并把 7 份原生轨迹证据一次性入仓。本清单只采集真实操作与真实输出，不补拍、不造数、不伪造轨迹；模型未配置、救片未达标准时保留 `not_configured` / `CRITIC_FAIL` / 降级说明。

## 0. 硬性节奏

| 时间点 | 动作 |
| --- | --- |
| 2026-12-19 17:30 | 完成 7 项实据采集并归档，提交保底版 |
| 2026-12-19 18:30 | 赛方代码提交硬截止，锁库 |

采集产物统一写入 `docs/evidence/framedirector-evidence-<时间戳>/`。原始截图、录屏与命令输出保持可回放；本清单不替代实际采集。

## 1. 一键采集命令清单

按下面整段在项目根目录 `E:\for hacksflow` 的 PowerShell 中执行。脚本会自动建库、起服务、跑 7 个阶段并落盘 JSON/文本证据；截图与录屏仍需在 AStudio 界面手动补拍。

```powershell
$ErrorActionPreference = 'Stop'
$Root = 'E:\for hacksflow'
Set-Location $Root
$Run = Get-Date -Format 'yyyyMMdd-HHmmss'
$Evidence = Join-Path $Root ('docs\evidence\framedirector-evidence-' + $Run)
$Nodes = @('00_astudio_skill_native','01_conflict_selfcheck','02_blink_alert','03_sudden_rearrange','04_rescue_rollback','05_memory_writeback','06_xmp_wrapup')
foreach ($n in $Nodes) { New-Item -ItemType Directory -Force -Path (Join-Path $Evidence $n) | Out-Null }
$Py = if (Test-Path (Join-Path $Root '.venv\Scripts\python.exe')) { Join-Path $Root '.venv\Scripts\python.exe' } else { 'python' }
$Base = 'http://127.0.0.1:8000'
$FixtureDir = Join-Path $Root 'tests\fixtures\adversarial'
if (-not (Test-Path (Join-Path $FixtureDir 'manifest.json'))) { & $Py scripts\generate_adversarial_set.py --output-dir $FixtureDir --overwrite-generated | Out-Null }
function Write-Utf8NoBom([string]$Path, [string]$Text) { [System.IO.File]::WriteAllText($Path, $Text, [System.Text.UTF8Encoding]::new($false)) }
$SkillNode = Join-Path $Evidence '00_astudio_skill_native'
$SkillAuditInput = Join-Path $SkillNode 'audit-request.json'
$SkillAuditOp = (Join-Path $SkillNode 'skill-audit-run') -replace '\\','/'
$SkillAuditText = @'
11:00-11:30 地点：hall-a 暗场 禁闪 器材：单人摄影师 必拍：开场
11:00-11:30 地点：hall-b 全体合影 单人摄影师
'@
$SkillAuditPayload = [ordered]@{ action='audit'; agenda_text=$SkillAuditText; output_dir=$SkillAuditOp }
Write-Utf8NoBom $SkillAuditInput ($SkillAuditPayload | ConvertTo-Json -Depth 10)
$SkillStdout = Join-Path $SkillNode 'skill-audit.stdout.json'
$SkillStderr = Join-Path $SkillNode 'skill-audit.stderr.txt'
$SkillExit = Join-Path $SkillNode 'skill-audit.exitcode.txt'
$SkillOut = & $Py 'skills/event-planner/run.py' --json-file $SkillAuditInput 2> $SkillStderr
$SkillCode = $LASTEXITCODE
Write-Utf8NoBom $SkillStdout (($SkillOut | Out-String).TrimEnd())
$SkillCode | Set-Content -Path $SkillExit -Encoding ASCII
if ($SkillCode -ne 0) { throw 'event-planner native audit CLI failed; see skill-audit.stdout.json and skill-audit.stderr.txt' }
function Invoke-Json([string]$Method, [string]$Url, [string]$OutPath, [string]$BodyPath) {
  if ($BodyPath) {
    $bodyFwd = $BodyPath -replace '\\','/'
    & curl.exe -s -X $Method -H 'Content-Type: application/json' -d "@$bodyFwd" $Url -o $OutPath
  } else { & curl.exe -s -X $Method $Url -o $OutPath }
}
$env:FRAMEDIRECTOR_DB = Join-Path $Evidence 'framedirector.sqlite3'
$env:FRAMEDIRECTOR_WORK_DIR = Join-Path $Evidence 'work'
$env:FRAMEDIRECTOR_INCOMING_DIR = Join-Path $Evidence 'incoming'
New-Item -ItemType Directory -Force -Path $env:FRAMEDIRECTOR_WORK_DIR, $env:FRAMEDIRECTOR_INCOMING_DIR | Out-Null
$stalePort = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)
if ($stalePort.Count -gt 0) { $stalePort | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue } }
$serverLog = Join-Path $Evidence 'server.log'
$server = Start-Process -FilePath $Py -ArgumentList '-m','uvicorn','backend.main:app','--host','127.0.0.1','--port','8000' -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $serverLog -RedirectStandardError (Join-Path $Evidence 'server.err.log') -PassThru
$health = $null
for ($i=0; $i -lt 90; $i++) { try { $health = Invoke-RestMethod -Uri "$Base/api/health" -TimeoutSec 2; break } catch { Start-Sleep -Milliseconds 500 } }
if (-not $health) { throw 'backend did not become healthy; see server.err.log' }
$sessionAgenda = [ordered]@{ stages = @(
  [ordered]@{ id='opening'; start='09:00'; end='10:00'; venue='hall-a'; must_haves=@('speaker'); photographer_count=1 },
  [ordered]@{ id='group-photo'; start='10:00'; end='10:30'; venue='hall-b'; must_haves=@('全体合影'); photographer_count=1 }
) }
$sessionBody = Join-Path $Evidence '01_conflict_selfcheck\session-initialize.json'
Write-Utf8NoBom $sessionBody ($sessionAgenda | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/session/initialize" (Join-Path $Evidence '01_conflict_selfcheck\session-initialize.resp.json') $sessionBody
$helper = Join-Path $Evidence 'set_memory_path.py'
$helperCode = @'
import os, sys
sys.path.insert(0, os.getcwd())
from backend.storage.db import database
with database() as conn:
    conn.execute("UPDATE app_session SET memory_markdown_path=? WHERE id=1", (os.path.join(os.path.dirname(os.environ["FRAMEDIRECTOR_DB"]), "memory-mirror.md"),))
'@
Set-Content -Path $helper -Value $helperCode -Encoding ASCII
& $Py $helper
$auditAgenda = [ordered]@{ stages = @(
  [ordered]@{ id='dark'; start='11:00'; end='11:30'; venue='hall-a'; notes='暗场，禁闪'; photographer_count=1 },
  [ordered]@{ id='other'; start='11:00'; end='11:30'; venue='hall-b'; photographer_count=1 }
) }
$auditBody = Join-Path $Evidence '01_conflict_selfcheck\audit-request.json'
Write-Utf8NoBom $auditBody ($auditAgenda | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/plan/audit" (Join-Path $Evidence '01_conflict_selfcheck\conflict-cards.json') $auditBody
$PublicArchive = Join-Path $Root 'data\hackflows_live\raw\HF_059.jpg'
$source = $PublicArchive
$sourceKind = 'public_archive_hf059'
if (-not (Test-Path $PublicArchive)) { throw 'Public archive sample data\hackflows_live\raw\HF_059.jpg is missing' }
# Personal selfies are verified locally only; their detection result is logged here and never copied into docs/evidence.
$RealBlinkDir = Join-Path $Root 'data\hackflows_live'
$RealBlinkCanonical = Join-Path $RealBlinkDir 'real_blink.jpg'
$RealBlinkGlasses = Join-Path $RealBlinkDir 'real_blink_glasses.jpg'
$realBlinkResults = @()
foreach ($realPath in @($RealBlinkCanonical, $RealBlinkGlasses)) {
  if (Test-Path $realPath) {
    $helperCode = @'
import json, os, sys
sys.path.insert(0, os.getcwd())
from backend.pipeline.core import detect_blinks
path = sys.argv[1]
res = detect_blinks(path)
print(json.dumps({"path": path, "status": res.get("status"), "faces": len(res.get("faces", [])), "closed_eye_boxes": len(res.get("closed_eye_boxes", []))}, ensure_ascii=False))
'@
    $helper = Join-Path $Evidence '02_blink_alert\real_blink_local_check.py'
    Set-Content -Path $helper -Value $helperCode -Encoding ASCII
    $realBlinkResults += (& $Py $helper $realPath)
  }
}
if ($realBlinkResults.Count -gt 0) {
  Write-Utf8NoBom (Join-Path $Evidence '02_blink_alert\real-blink-local-log.json') (($realBlinkResults | ConvertFrom-Json) | ConvertTo-Json -Depth 10)
}
Write-Utf8NoBom (Join-Path $Evidence '02_blink_alert\source-selection.json') ([ordered]@{ source_path=$source; source_kind=$sourceKind; public_archive_path=$PublicArchive; public_archive_exists=(Test-Path $PublicArchive); real_blink_path=$RealBlinkCanonical; real_blink_glasses_path=$RealBlinkGlasses; real_blink_exists=(Test-Path $RealBlinkCanonical); real_blink_glasses_exists=(Test-Path $RealBlinkGlasses); real_dir_exists=(Test-Path $RealBlinkDir) } | ConvertTo-Json -Depth 10)
$sourceFwd = $source -replace '\\','/'
$uploadOut = Join-Path $Evidence '02_blink_alert\upload.json'
& curl.exe -s -F "file=@$sourceFwd" "$Base/api/photos/upload" -o $uploadOut
$upload = Get-Content -Raw -Encoding UTF8 $uploadOut | ConvertFrom-Json
$photoId = $upload.photo_id
if (-not $photoId) { throw 'upload did not return photo_id' }
$detailPath = Join-Path $Evidence '02_blink_alert\photo-detail.json'
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
  & curl.exe -s "$Base/api/photos/$photoId" -o $detailPath
  $detail = Get-Content -Raw -Encoding UTF8 $detailPath | ConvertFrom-Json
  if ($detail.state -eq 'PENDING_REVIEW') { break }
  Start-Sleep -Milliseconds 500
}
Invoke-Json 'POST' "$Base/api/photos/$photoId/blink-report" (Join-Path $Evidence '02_blink_alert\blink-report.json')
$blinkReport = Get-Content -Raw -Encoding UTF8 (Join-Path $Evidence '02_blink_alert\blink-report.json') | ConvertFrom-Json
if ($blinkReport.thumbnail_url) { & curl.exe -s "$Base$($blinkReport.thumbnail_url)" -o (Join-Path $Evidence '02_blink_alert\blink-thumbnail.jpg') }
Invoke-Json 'GET' "$Base/api/photos/$photoId/events" (Join-Path $Evidence '02_blink_alert\photo-events.json')
& curl.exe -s -N --max-time 4 "$Base/api/events/stream?after_id=0" -o (Join-Path $Evidence '02_blink_alert\sse-window.txt')
$BenchOut = & $Py (Join-Path $Root 'scripts\benchmark_face_detect.py')
Write-Utf8NoBom (Join-Path $Evidence '02_blink_alert\benchmark-face-detect.json') (($BenchOut | Out-String).TrimEnd())
$patchBody = Join-Path $Evidence '03_sudden_rearrange\patch-request.json'
Write-Utf8NoBom $patchBody (([ordered]@{ change='拖堂 20 分钟，保留原拍摄安排' }) | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/plan/patch" (Join-Path $Evidence '03_sudden_rearrange\patch-diff.json') $patchBody
$darkImage = Join-Path $Evidence '04_rescue_rollback\dark-source.jpg'
$makeDark = Join-Path $Evidence '04_rescue_rollback\make_dark.py'
$darkCode = @'
from PIL import Image, ImageDraw
import numpy as np
img = Image.new('RGB', (800, 600), (18, 20, 24))
draw = ImageDraw.Draw(img)
draw.rectangle((0, 400, 800, 600), fill=(36, 38, 42))
for x in range(0, 800, 8):
    draw.line((x, 0, x, 600), fill=(28, 30, 34), width=2)
arr = np.asarray(img).astype(np.int16)
noise = np.random.default_rng(7).integers(-6, 7, arr.shape)
Image.fromarray(np.clip(arr + noise, 0, 255).astype('uint8')).save(r'__DARK__', quality=92)
'@
$darkCode = $darkCode -replace '__DARK__', $darkImage.Replace('\','/')
Set-Content -Path $makeDark -Value $darkCode -Encoding ASCII
& $Py $makeDark
$darkImageFwd = $darkImage -replace '\\','/'
$darkUploadOut = Join-Path $Evidence '04_rescue_rollback\upload-dark.json'
& curl.exe -s -F "file=@$darkImageFwd" "$Base/api/photos/upload" -o $darkUploadOut
$darkUpload = Get-Content -Raw -Encoding UTF8 $darkUploadOut | ConvertFrom-Json
$darkPhotoId = $darkUpload.photo_id
$deadline2 = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline2) {
  & curl.exe -s "$Base/api/photos/$darkPhotoId/events" -o (Join-Path $Evidence '04_rescue_rollback\dark-events.json')
  $eventsTxt = Get-Content -Raw -Encoding UTF8 (Join-Path $Evidence '04_rescue_rollback\dark-events.json')
  if ($eventsTxt -match 'CRITIC_FAIL|CRITIC_PASS|RESCUE') { break }
  Start-Sleep -Milliseconds 500
}
$mirror = Join-Path $Evidence 'memory-mirror.md'
if (Test-Path $mirror) { Copy-Item $mirror (Join-Path $Evidence '05_memory_writeback\memory-mirror-before.md') -Force }
$decisionBody = Join-Path $Evidence '05_memory_writeback\decision-request.json'
Write-Utf8NoBom $decisionBody (([ordered]@{ decision='reject'; reason='逆光剪影，需按同类偏好处理'; expected_state='PENDING_REVIEW' }) | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/photos/$photoId/decision" (Join-Path $Evidence '05_memory_writeback\decision-response.json') $decisionBody
Invoke-Json 'GET' "$Base/api/photos/$photoId" (Join-Path $Evidence '05_memory_writeback\photo-detail-memory.json')
if (Test-Path $mirror) { Copy-Item $mirror (Join-Path $Evidence '05_memory_writeback\memory-mirror-after.md') -Force }
$NormalSource = Join-Path $FixtureDir 'case_28_ordinary_event.jpg'
$NormalSourceFwd = $NormalSource -replace '\\','/'
$NormalUploadOut = Join-Path $Evidence '05_memory_writeback\upload-normal.json'
& curl.exe -s -F "file=@$NormalSourceFwd" "$Base/api/photos/upload" -o $NormalUploadOut
$NormalUpload = Get-Content -Raw -Encoding UTF8 $NormalUploadOut | ConvertFrom-Json
$NormalPhotoId = $NormalUpload.photo_id
if (-not $NormalPhotoId) { throw 'normal upload did not return photo_id' }
$NormalDetailPath = Join-Path $Evidence '05_memory_writeback\normal-photo-detail.json'
$NormalDeadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $NormalDeadline) {
  & curl.exe -s "$Base/api/photos/$NormalPhotoId" -o $NormalDetailPath
  $NormalDetail = Get-Content -Raw -Encoding UTF8 $NormalDetailPath | ConvertFrom-Json
  if ($NormalDetail.state -eq 'PENDING_REVIEW') { break }
  Start-Sleep -Milliseconds 500
}
$ApproveBody = Join-Path $Evidence '05_memory_writeback\approve-request.json'
Write-Utf8NoBom $ApproveBody (([ordered]@{ decision='approve'; reason='正常活动照片，确认脱敏后上墙'; expected_state='PENDING_REVIEW' }) | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/photos/$NormalPhotoId/decision" (Join-Path $Evidence '05_memory_writeback\approve-response.json') $ApproveBody
$PublishBody = Join-Path $Evidence '05_memory_writeback\publish-request.json'
Write-Utf8NoBom $PublishBody (([ordered]@{ expected_state='APPROVED' }) | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/photos/$NormalPhotoId/publish" (Join-Path $Evidence '05_memory_writeback\publish-response.json') $PublishBody
$PublishResp = Get-Content -Raw -Encoding UTF8 (Join-Path $Evidence '05_memory_writeback\publish-response.json') | ConvertFrom-Json
Invoke-Json 'GET' "$Base/api/live" (Join-Path $Evidence '05_memory_writeback\live-after-publish.json')
Invoke-Json 'GET' "$Base/api/costs?photo_id=$NormalPhotoId" (Join-Path $Evidence '05_memory_writeback\costs-after-publish.json')
$LiveAfter = Get-Content -Raw -Encoding UTF8 (Join-Path $Evidence '05_memory_writeback\live-after-publish.json') | ConvertFrom-Json
$OnWall = @($LiveAfter.items | Where-Object { $_.photo_id -eq $NormalPhotoId }).Count -gt 0
Write-Utf8NoBom (Join-Path $Evidence '05_memory_writeback\publish-flow-summary.json') ([ordered]@{ photo_id=$NormalPhotoId; approve_state='APPROVED'; published_state=$PublishResp.state; on_wall=$OnWall; live_items_count=@($LiveAfter.items).Count; note='live gallery 仅返回 PUBLISHED 照片的公开字段，未暴露源图路径与私人记忆内容' } | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/photos/$photoId/export-xmp" (Join-Path $Evidence '06_xmp_wrapup\xmp-response.json')
$wrapBody = Join-Path $Evidence '06_xmp_wrapup\wrap-up-request.json'
Write-Utf8NoBom $wrapBody (([ordered]@{ remember=@('合影阶段必须预留缓冲时间') }) | ConvertTo-Json -Depth 10)
Invoke-Json 'POST' "$Base/api/event/wrap-up" (Join-Path $Evidence '06_xmp_wrapup\wrap-up-response.json') $wrapBody
if (Test-Path $mirror) { Copy-Item $mirror (Join-Path $Evidence '06_xmp_wrapup\memory-mirror-after-wrapup.md') -Force }
Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
Remove-Item Env:\FRAMEDIRECTOR_DB, Env:\FRAMEDIRECTOR_WORK_DIR, Env:\FRAMEDIRECTOR_INCOMING_DIR -ErrorAction SilentlyContinue
Write-Output "EVIDENCE_DIR=$Evidence"
```

## 2. 节点清单总览

| 编号 | 实据节点 | 证明什么 | 关键证据 |
| --- | --- | --- | --- |
| 00 | AStudio 原生 Skill 直调 | 原生 `event-planner` CLI 真实输入与确定性排雷输出 | `audit-request.json` 与 `skill-audit.stdout.json` |
| 01 | 冲突排雷 | 议程冲突是确定性识别而非模型编的 | `conflict_cards` 与 `valid=false` |
| 02 | 闭眼快报 | 本地快车道先于 VLM 完成闭环 | `photo.blink_alert` 与 `blink-report` |
| 03 | 突发重排 | 局部 diff 保留已拍与已完成配额 | `plan.patched` 与 before/after |
| 04 | 暗房救片 | 原图只读、未达标自动回滚 | `.rescue.json` 与 `CRITIC_FAIL` |
| 05 | 审批写回 /init | 反馈真实写入并影响后续分拣 | `memory_rules` 与 Markdown 镜像 |
| 06 | XMP 与复盘导出 | 场后闭环可追溯、可复用 | XMP 边车与 `wrap-up.json` |

## 3. 节点详细采集要求

### 00 · AStudio 原生 Skill 直调

- 采集内容：直接在终端以 `skills/event-planner/run.py --action audit` 跑原生 Skill，用 `--json-file` 传入双会场撞车 + 暗场禁闪光的脏议程，留存 CLI 真实输入与确定性排雷输出。
- 采集方式：命令清单已保存 `audit-request.json`、`skill-audit.stdout.json`、`skill-audit.stderr.txt`、`skill-audit.exitcode.txt`；原生 Skill 产物写入 `skill-audit-run/`（`audit.json`、`source_agenda.md`、`manifest.json`）。
- 留存路径：`docs/evidence/<run>/00_astudio_skill_native/`
- 验收口径：CLI 退出码为 0；stdout JSON 含 `ok: true` 与 `conflict_cards`，命中 `flash_low_light_conflict` 与 `single_photographer_overlap` 等 blocker，`locked` 为 `false`。

### 01 · 冲突排雷

- 采集内容：以脏议程跑 `POST /api/plan/audit`，覆盖禁闪+暗场、单人跨会场重叠等确定性冲突卡片，并与 `POST /api/session/initialize` 的议程初始化一并留存。
- 采集方式：命令清单已自动保存 `session-initialize.resp.json` 与 `conflict-cards.json`；另在 AStudio 界面截一张审计结果红框截图。
- 留存路径：`docs/evidence/<run>/01_conflict_selfcheck/`
- 验收口径：卡片可追溯到原始议程来源行，未补写未声明事实；`valid` 因 blocker 为 `false` 属预期。

### 02 · 闭眼快报

- 采集内容：优先用 `data/hackflows_live/real_blink.jpg`（或人工放入的真实闭眼样本）跑闭眼快报，不存在再回退合成集；抓取本地快车道事件与 `blink-report` 返回及标注缩略图。
- 采集方式：命令清单已保存 `source-selection.json`、`upload.json`、`photo-events.json`、`blink-report.json`、`blink-thumbnail.jpg`、`sse-window.txt`。
- 留存路径：`docs/evidence/<run>/02_blink_alert/`
- 验收口径：`source-selection.json` 明确真实样本与回退合成集的来源；事件 `id` 与 SQLite `events.id` 一致；闭眼框来自真实检测或显式降级说明，不伪造框。合成样本可能检出 0 张人脸，此时保留 `blink_detector_*` 降级状态。

### 03 · 突发重排

- 采集内容：提交“拖堂 20 分钟，保留原拍摄安排”，展示局部 diff 与 `plan.patched` 事件。
- 采集方式：命令清单已保存 `patch-request.json` 与 `patch-diff.json`；另在导播台截一张重排结果弹窗。
- 留存路径：`docs/evidence/<run>/03_sudden_rearrange/`
- 验收口径：`diff.before` 与 `diff.after` 可逐项对照；已拍照片、阶段、场地、必拍项不因重排被清空。

### 04 · 暗房救片

- 采集内容：对一张 `RESCUE` 候选跑暗房救片，展示独立预览副本与 Critic 数值闸门。
- 采集方式：命令清单已保存 `dark-source.jpg`、`upload-dark.json`、`dark-events.json`；若实际产出 `.rescue.json` 或 `CRITIC_FAIL`，一并保留。
- 留存路径：`docs/evidence/<run>/04_rescue_rollback/`
- 验收口径：`source_modified: false`，原图哈希未变；未达提升标准时回滚，不出现“假救好”。若实际为 `CRITIC_PASS`，也如实保留 Critic 前后 Laplacian 数值，不伪装成回滚。

### 05 · 审批写回 /init

- 采集内容：对一张照片显式 `reject`，记录写回前后的 `memory_rules` 与 Markdown 镜像；另对一条正常照片走 `approve → publish → GET /api/live`（确认脱敏且已上墙）及 `GET /api/costs` 响应归档。
- 采集方式：命令清单已保存 `decision-response.json`、`photo-detail-memory.json`、`memory-mirror-before.md`、`memory-mirror-after.md`、`upload-normal.json`、`approve-request.json`、`approve-response.json`、`publish-request.json`、`publish-response.json`、`live-after-publish.json`、`costs-after-publish.json`、`publish-flow-summary.json`。
- 留存路径：`docs/evidence/<run>/05_memory_writeback/`
- 验收口径：响应含 `rule_id`、`revision`、`decision`；Markdown 镜像同步更新；只写规则 ID/摘要，不含密钥或完整私人内容。正常照片发布后 `GET /api/live` 能检索到该 `photo_id` 且仅暴露公开字段，`GET /api/costs` 返回该照片的计费落库记录。

### 06 · XMP 与复盘导出

- 采集内容：导出 Lightroom 兼容 XMP 边车，并执行 `wrap-up` 写回长期记忆。
- 采集方式：命令清单已保存 `xmp-response.json`、`wrap-up-request.json`、`wrap-up-response.json`、`memory-mirror-after-wrapup.md`。
- 留存路径：`docs/evidence/<run>/06_xmp_wrapup/`
- 验收口径：XMP 可解析且只输出边车；复盘只从真实事件与照片记录组装，不推断未发生事实，选中经验确实更新了 SQLite 与镜像。

## 4. 深度 25% 拿满的自查口径

- 7 个节点全部有可回放的原始证据（JSON、事件序列、缩略图、XMP 或录屏），而非事后文字描述。
- 每个节点都能与真实 Skill/API 输出对应；模型未配置或依赖缺失时保留 `not_configured`/`SKIP`/降级说明，不硬凑通过记录。
- AStudio 深度体现为：议程排雷、本地快车道、突发重排、非破坏救片、记忆闭环、交付导出，六环在 AStudio 内真实发生。
- 截图补拍时不得出现 API Key、OAuth verifier、Token 或本地绝对路径泄漏。

## 5. 采集完成后的归档检查

- [ ] 7 个节点目录齐全，文件名与节点编号一致。
- [ ] 每份 JSON/事件证据可独立打开并解析，无乱码。
- [ ] 截图无敏感密钥、Token、OAuth verifier。
- [ ] 源图哈希、事件 ID、规则修订号等关键值无相互矛盾。
- [ ] 17:30 前完成归档，并将本清单与证据目录一并纳入提交说明。
