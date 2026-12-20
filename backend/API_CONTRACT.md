# FrameDirector v3 接口变更

本节优先于下方 v2 历史记录。新版本仍为单活动、单工作进程。

- 配置 DIRECTOR_ACCESS_KEY 时，GET /api/access 返回 protected、authorized。POST /api/access 接受 {"key":"…"}，签发 12 小时 HttpOnly、SameSite=Lax 的会话，公网 HTTPS 使用 Secure。服务端调用也可传 X-Director-Key。未解锁的私域调用返回 401。
- /live、/live/kiosk、GET /api/live、GET /api/live/qr、GET /media/public/{文件摘要.扩展名} 无需登录。/api/live 的照片对象增加 thumbnail_url 和高清 image_url。私有媒体只供导播查看。GET /api/health 提供 storage、mediapipe、vlm、tokenpay_connected、processed、avg_fast_ms、avg_blink_ms。没有计时样本时平均值为 null。均值从后台开始处理时起算。
- photo.fast_scored 推送像素、连拍分组与待复核的人脸状态。photo.blink_checked 表示人脸精检与副本生成结束，闭眼快报可先于此事件送达。随后视觉模型读取完整检测结果，模型不可用时保留本地判读。
- GET /api/events/stream 只发 photo.state_changed 发布通知，数据限定 event_id、photo_id、to_state。导播流显式加 ?director=1。两者都支持 after_id 和 Last-Event-ID。
- POST /api/session/initialize 省略 event_name 时可传 agenda.source_text，无明确标题时沿用现有活动。POST /api/plan/patch 的 base_agenda 为可选快照，过期返回 409。diff 增加 edits、source。仅允许 start、end、venue、flash_allowed 局部变更。
- 照片 vlm_result 新增 reason_tags、applied_memory_rule_ids。memory_trace 表示读取，memory_rules[].trace 区分 read、applied、write。UNKNOWN 仅保留给本地未判定状态。
- 模型恢复头对应 402、401、429 三种前端分流。GET /api/llm/pending 查找等待恢复的视觉任务。POST /api/llm/retry/{request_id} 认领一次并复用原始模型请求。费用接口 pricing_status 还可取 partial，total_cost 仅合计币种相同的已核实记录。reconciliation 保存可用的余额变动及核对结果。详见 [TokenDance 契约](../docs/TOKENDANCE_INTEGRATION.md)。

# FrameDirector v2 API Contract

This contract is for one local event per process. JSON requests and responses use UTF-8. Errors have the shape `{"error":{"code":"...","message":"..."}}`. Photo state is the processing lifecycle; classification is the display tier and must not be interpreted as a numeric score.

## Lifecycle and classifications

Lifecycle states:

`RECEIVED -> STABLE -> NORMALIZED -> FAST_SCORED -> GROUPED -> VLM_SCORED -> KEEP | RESCUE | REJECT | UNKNOWN`

`KEEP -> PENDING_REVIEW -> APPROVED -> PUBLISHED`; `PENDING_REVIEW -> REJECT`; `RESCUE -> RESCUED -> CRITIC_PASS -> PENDING_REVIEW`; `CRITIC_FAIL -> REJECT`. Any state may enter `FAILED` on a runtime error, with a reason. Explicit retry may return `FAILED -> RECEIVED`. The accepted transition graph is implemented in `backend/storage/state_machine.py`.

Classification values are `KEEP`, `RESCUE`, `RESHOOT`, `REJECT`, `AGENDA_OUT`, `OFF_TOPIC`, and `UNKNOWN`, displayed as `精选`, `待救`, `补拍`, `淘汰`, `议程外`, `OFF_TOPIC`, and `待判`. AGENDA_OUT and OFF_TOPIC are excluded from stage quotas; OFF_TOPIC never enters rescue.

Every lifecycle change commits a photo update and an `events` row in the same SQLite transaction. Mutating requests include `expected_state`; mismatches return HTTP 409 with `state_conflict`. Optional `Idempotency-Key` headers make retries safe. Repeated SHA-1 uploads return the existing photo and append `photo.duplicate_ignored`.

## Routes

| Method and route | Request | Success |
| --- | --- | --- |
| `GET /api/health` | none | `{"status":"ok","storage":"sqlite-wal"}` |
| `POST /api/session/initialize` | `{"event_name":string,"agenda":object}` | `{"session":object,"stages":[...]}`; replaces the single active session only after explicit operator action |
| `GET /api/session` | none | active event, agenda stages, current stage pointer and quota snapshot |
| `POST /api/session/stage/revert` | `{"restore_to_stage_id":string,"expected_current_stage_id":string}` | restores the stage pointer if it still matches the expected value; records `session.stage_corrected` and returns the event ID |
| `POST /api/stages/{stage_id}/patrol` | none | compares must-have coverage/quota, attempts non-destructive rescue previews, emits gap alert |
| `POST /api/plan/audit` | `{"agenda":object}` | deterministic conflict cards plus configured model cross-audit; cards include stable `resolution_id` and `resolved`; an explicit `agenda.operator_resolved_conflicts` list records per-card operator confirmation, and unresolved blockers prevent locking |
| `POST /api/plan/patch` | `{"change":string,"base_agenda"?:object}` | validated local agenda diff and `plan.patched` event; photo rows and completed counts are retained |
| `POST /api/event/wrap-up` | `{"remember":[string,...]}` | Markdown retrospective assembled from event and photo records; selected lessons update SQLite and `/init` |
| `POST /api/photos/upload` | multipart `file` | `202 {"photo_id":string,"state":"RECEIVED"|"existing","duplicate":boolean}`; new photos enter processing asynchronously |
| `GET /api/photos?stage_id=&classification=&state=&limit=&after_id=` | query | `{"items":[...],"next_after_id":integer|null}` |
| `GET /api/bursts?stage_id=` | query | perceptual duplicate/burst groups with their photo IDs |
| `GET /api/photos/{photo_id}` | none | photo metadata, normalized/preview paths, classification, reasons, state, and applied memory rule IDs with their read/write trace |
| `GET /api/photos/{photo_id}/events?after_id=` | none | ordered decision events for the photo |
| `POST /api/photos/{photo_id}/decision` | `{"decision":"approve"|"reject","reason":string,"expected_state":"PENDING_REVIEW"}` | `{"photo":...,"memory_updates":[{"rule_id":...,"revision":...}],"event_id":integer}`; feedback changes structured SQLite rules and the Markdown `/init` mirror |
| `POST /api/photos/{photo_id}/publish` | `{"expected_state":"APPROVED"}` | `{"photo_id":...,"state":"PUBLISHED","event_id":integer}` |
| `POST /api/photos/{photo_id}/export-xmp` | none | `{"photo_id":...,"xmp_path":string,"stars":integer,"label":string,"keywords":[...]}` |
| `GET /api/costs?photo_id=&date_from=&date_to=` | optional filters | `{"calls":integer,"priced_calls":integer,"input_tokens":integer|null,"output_tokens":integer|null,"total_cost":string|null,"currency":string|null,"pricing_status":"priced"|"unpriced","per_photo":[...]}` |
| `POST /api/tokenpay/oauth/start` | existing TokenPay OAuth start body | authorization URL; pending state/verifier stored in SQLite |
| `GET /api/tokenpay/status` | none | connected state and non-secret storage status |
| `GET /api/tokenpay/balance` | none | provider balance response; API Key remains server side |
| `POST /api/llm/retry/{request_id}` | none | retries the exact persisted request body after recovery |
| `GET /api/events/stream?after_id={event_id}` | SSE | committed event stream; `Last-Event-ID` header takes precedence |
| `GET /api/live` | none | public read-only gallery of PUBLISHED photos only; photo objects contain only `photo_id`, `stage_id`, `stage_name`, `image_url`, `width`, `height`, `captured_at`, `published_at`, and `caption`, plus event metadata and stage groups |
| `GET /` | none | director console HTML |
| `GET /live` | none | public gallery HTML |
| `GET /live/kiosk` | none | public gallery HTML for frontend kiosk mode |
| `GET /assets/*`, `/app.css`, `/app.js`, `/live.css`, `/live.js`, `/tokens.css`, `/media/*` | none | static frontend and local photo media |
| `POST /api/photos/{photo_id}/blink-report` | none | local blink boxes, annotated thumbnail path, and agenda-derived next reshoot time; detector status remains explicit |

Upload failures use HTTP 400 with `unsupported_format` or `decode_failed` (and HTTP 413 above 50 MiB); malformed input is never silently accepted. Processing failures retain the source and create a FAILED event. Cost fields remain null or zero-priced only when the provider gives no verifiable amount; the API must not estimate actual spend from token counts.

TokenDance model requests use the separately configured `TOKENDANCE_MODEL`; `ASTUDIO_MODEL` is not forwarded to that gateway. Only a `top_up_balance` recovery action starts the 402 balance retry flow. `reauthorize_api_key` is returned as a reauthorization-required response.

## SSE

Each frame uses the SQLite `events.id` as `id:` and a stable event name:

- `photo.state_changed`: `{photo_id,from_state,to_state,classification,event_id}`
- `photo.fast_scored`: `{photo_id,classification,reasons,metrics,event_id}`
- `photo.vlm_scored`: `{photo_id,classification,reasons,stage_id,stage_confidence,event_id}`
- `photo.blink_alert`: `{photo_id,thumbnail_url,closed_eye_boxes,next_reshoot_at,event_id}`
- `photo.memory_updated`: `{photo_id,rule_id,revision,decision,event_id}`
- `session.stage_corrected`: `{previous_stage_id,current_stage_id,reason,event_id}`
- `session.gap_alert`: `{stage_id,missing_must_haves,qualified_count,target_count,event_id}`
- `cost.updated`: `{calls,priced_calls,total_cost,currency,event_id}`
- `photo.failed`: `{photo_id,reason,event_id}`

The stream emits only committed rows, ordered by ID. Reconnect with the last received ID; clients deduplicate by ID. No API key, OAuth code/verifier, or raw provider response is included in an event.
