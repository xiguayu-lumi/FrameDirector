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
| `POST /api/stages/{stage_id}/patrol` | optional `{"now":...}` | compares must-have coverage and quota; emits gap alert and rescue results |
| `POST /api/plan/audit` | `{"agenda":object}` | deterministic conflict cards; blockers prevent locking |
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
| `GET /api/costs` | optional `photo_id` and date range | `{"calls":integer,"priced_calls":integer,"input_tokens":integer|null,"output_tokens":integer|null,"total_cost":string|null,"currency":string|null,"per_photo":[...]}` |
| `POST /api/tokenpay/oauth/start` | existing TokenPay OAuth start body | authorization URL; pending state/verifier stored in SQLite |
| `GET /api/tokenpay/status` | none | connected state and non-secret storage status |
| `GET /api/tokenpay/balance` | none | provider balance response; API Key remains server side |
| `POST /api/llm/retry/{request_id}` | none | retries the exact persisted request body after recovery |
| `GET /api/events/stream?after_id={event_id}` | SSE | committed event stream; `Last-Event-ID` header takes precedence |
| `GET /live` | none | public read-only gallery of PUBLISHED photos only |
| `POST /api/photos/{photo_id}/blink-report` | none | local blink boxes, annotated thumbnail path, and agenda-derived next reshoot time |

Upload failures use HTTP 400 with `unsupported_format` or `decode_failed` (and HTTP 413 above 50 MiB); malformed input is never silently accepted. Processing failures retain the source and create a FAILED event. Cost fields remain null or zero-priced only when the provider gives no verifiable amount; the API must not estimate actual spend from token counts.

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
