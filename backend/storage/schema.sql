CREATE TABLE IF NOT EXISTS app_session (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    event_name TEXT,
    agenda_json TEXT NOT NULL DEFAULT '{}',
    current_stage_id TEXT,
    memory_markdown_path TEXT NOT NULL DEFAULT 'memory/ASTUDIO_INIT.md',
    initialized_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    sha1 TEXT NOT NULL UNIQUE CHECK (length(sha1) = 40),
    source_path TEXT NOT NULL,
    normalized_path TEXT,
    preview_path TEXT,
    state TEXT NOT NULL CHECK (state IN (
        'RECEIVED', 'STABLE', 'NORMALIZED', 'FAST_SCORED', 'GROUPED',
        'VLM_SCORED', 'KEEP', 'RESCUE', 'REJECT', 'UNKNOWN', 'RESCUED',
        'CRITIC_PASS', 'CRITIC_FAIL', 'PENDING_REVIEW', 'APPROVED',
        'PUBLISHED', 'FAILED'
    )),
    classification TEXT CHECK (classification IS NULL OR classification IN (
        'KEEP', 'RESCUE', 'RESHOOT', 'REJECT', 'AGENDA_OUT', 'OFF_TOPIC', 'UNKNOWN'
    )),
    stage_id TEXT,
    stage_confidence REAL CHECK (
        stage_confidence IS NULL OR (stage_confidence >= 0 AND stage_confidence <= 1)
    ),
    capture_time TEXT,
    duplicate_of TEXT REFERENCES photos(id),
    failure_reason TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    fast_result_json TEXT,
    vlm_result_json TEXT,
    memory_rule_ids_json TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_photos_state_updated
    ON photos(state, updated_at);
CREATE INDEX IF NOT EXISTS idx_photos_stage_classification
    ON photos(stage_id, classification);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id TEXT REFERENCES photos(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT,
    actor TEXT NOT NULL DEFAULT 'system',
    reason TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_photo_id
    ON events(photo_id, id);
CREATE INDEX IF NOT EXISTS idx_events_created_at
    ON events(created_at, id);

CREATE TRIGGER IF NOT EXISTS events_immutable_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS events_immutable_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TABLE IF NOT EXISTS memory_rules (
    id TEXT PRIMARY KEY,
    rule_json TEXT NOT NULL,
    markdown_text TEXT NOT NULL,
    source_photo_id TEXT REFERENCES photos(id),
    feedback_decision TEXT CHECK (
        feedback_decision IS NULL OR feedback_decision IN ('approve', 'reject')
    ),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tokenpay_credentials (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    api_key TEXT NOT NULL,
    app_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_pending (
    state TEXT PRIMARY KEY,
    code_verifier TEXT NOT NULL,
    app_url TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_retry_requests (
    id TEXT PRIMARY KEY,
    request_payload_json TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('PENDING_PAYMENT', 'RETRYING', 'COMPLETE', 'FAILED', 'EXPIRED')
    ),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cost_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT UNIQUE,
    photo_id TEXT REFERENCES photos(id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
    amount TEXT,
    currency TEXT,
    pricing_source TEXT NOT NULL CHECK (
        pricing_source IN ('provider_receipt', 'balance_delta', 'unpriced')
    ),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cost_records_photo_id
    ON cost_records(photo_id);
CREATE INDEX IF NOT EXISTS idx_cost_records_created_at
    ON cost_records(created_at);

CREATE TABLE IF NOT EXISTS renditions (
    photo_id TEXT PRIMARY KEY REFERENCES photos(id),
    source TEXT NOT NULL, hd TEXT NOT NULL, thumb TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rendition_hd ON renditions(hd);
CREATE INDEX IF NOT EXISTS rendition_thumb ON renditions(thumb);
CREATE INDEX IF NOT EXISTS published_events ON events(to_state,id);

CREATE TABLE IF NOT EXISTS cost_reconciliation (
    request_id TEXT PRIMARY KEY REFERENCES cost_records(request_id),
    trace_id TEXT,
    balance_delta_micro_cny INTEGER,
    matches_receipt INTEGER
);
