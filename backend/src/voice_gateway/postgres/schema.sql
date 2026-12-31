CREATE SCHEMA sessions;
SET search_path = sessions;
CREATE TABLE generations ( device_id TEXT PRIMARY KEY,
    generation BIGINT NOT NULL CHECK(generation > 0) );
CREATE TABLE results ( device_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    generation BIGINT NOT NULL,
    result_json TEXT,
    history_committed BIGINT NOT NULL DEFAULT 0,
    transcript TEXT,
    final_reply TEXT,
    created_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')),
    PRIMARY KEY(device_id,
    request_id) );
CREATE INDEX results_history ON results(device_id, generation, history_committed, created_at);

CREATE SCHEMA diagnostics;
SET search_path = diagnostics;
CREATE TABLE device_diagnostics ( device_id TEXT NOT NULL,
    boot_id BIGINT NOT NULL,
    sequence BIGINT NOT NULL,
    created_at BIGINT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (device_id,
    boot_id,
    sequence) );
ALTER TABLE device_diagnostics ADD COLUMN rowid BIGSERIAL UNIQUE;

CREATE SCHEMA telemetry;
SET search_path = telemetry;
CREATE TABLE metadata ( key TEXT PRIMARY KEY,
    value TEXT NOT NULL );
CREATE TABLE calls ( call_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    stage TEXT NOT NULL,
    model TEXT NOT NULL,
    attempt TEXT NOT NULL,
    state TEXT NOT NULL,
    outcome TEXT,
    elapsed_seconds DOUBLE PRECISION,
    input_tokens BIGINT,
    output_tokens BIGINT,
    audio_seconds TEXT,
    text_characters BIGINT,
    reported_amount TEXT,
    reported_currency TEXT,
    cost_amount TEXT,
    cost_currency TEXT,
    cost_kind TEXT,
    started_at DOUBLE PRECISION NOT NULL,
    finished_at DOUBLE PRECISION );
CREATE INDEX calls_turn_id ON calls(turn_id);
CREATE TABLE turns ( turn_id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    outcome TEXT NOT NULL,
    operation TEXT NOT NULL,
    note_saved BIGINT NOT NULL,
    finished_at DOUBLE PRECISION NOT NULL );
CREATE TABLE stage_events ( event_id BIGSERIAL PRIMARY KEY,
    channel TEXT NOT NULL,
    stage TEXT NOT NULL,
    outcome TEXT NOT NULL,
    elapsed_seconds DOUBLE PRECISION NOT NULL );
CREATE TABLE metric_totals ( metric TEXT NOT NULL,
    labels TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY(metric,
    labels) );

CREATE SCHEMA queue;
SET search_path = queue;
CREATE TABLE voice_jobs ( turn_id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    status TEXT NOT NULL,
    upload_path TEXT NOT NULL,
    audio_path TEXT,
    audio_bytes BIGINT,
    audio_sha256 TEXT,
    result_json TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    answer_to TEXT,
    follow_up TEXT,
    answer_json TEXT,
    audio_stream_claimed BIGINT NOT NULL DEFAULT 0,
    audio_codec TEXT,
    cue_generation TEXT,
    UNIQUE(device_id,
    request_id) );
ALTER TABLE voice_jobs ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE INDEX voice_jobs_status_created ON voice_jobs(status, created_at);
CREATE INDEX voice_jobs_device_status ON voice_jobs(device_id, status);

CREATE SCHEMA alice;
SET search_path = alice;
CREATE TABLE events ( key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    reply_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')) );
CREATE TABLE drafts ( owner TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    target_id TEXT,
    text TEXT NOT NULL DEFAULT '',
    fragments BIGINT NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')) );
CREATE TABLE draft_confirmations ( owner TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')) );
CREATE TABLE jobs ( job_id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    reply TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')),
    updated_at TEXT NOT NULL DEFAULT (to_char(clock_timestamp() AT TIME ZONE 'UTC',
    'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')) );
ALTER TABLE jobs ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE TABLE reply_cursors ( owner TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    page_index BIGINT NOT NULL DEFAULT 0 );
CREATE INDEX jobs_owner_status ON jobs(owner, status, created_at);
CREATE TABLE webhook_replies ( key TEXT PRIMARY KEY,
    reply_json TEXT NOT NULL );

CREATE SCHEMA knowledge;
SET search_path = knowledge;
CREATE TABLE commits (id TEXT PRIMARY KEY,
    device TEXT,
    idea TEXT,
    status TEXT,
    payload TEXT,
    receipt TEXT);
ALTER TABLE commits ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE TABLE evidence (id TEXT PRIMARY KEY,
    device TEXT,
    transcript TEXT);
ALTER TABLE evidence ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE TABLE reviews (id TEXT PRIMARY KEY);
CREATE TABLE evidence_payload (id TEXT PRIMARY KEY,
    payload TEXT NOT NULL);

CREATE SCHEMA dialogue;
SET search_path = dialogue;
CREATE TABLE questions (id TEXT PRIMARY KEY,
    context TEXT,
    source TEXT UNIQUE,
    payload TEXT,
    expires DOUBLE PRECISION,
    status TEXT);
ALTER TABLE questions ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE TABLE query_history (source TEXT PRIMARY KEY,
    context TEXT,
    question TEXT,
    payload TEXT,
    expires DOUBLE PRECISION,
    status TEXT);
ALTER TABLE query_history ADD COLUMN rowid BIGSERIAL UNIQUE;

CREATE SCHEMA exchange;
SET search_path = exchange;
CREATE TABLE questions ( id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    active BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    reason TEXT,
    turn_id TEXT UNIQUE,
    decided_at TEXT,
    delivered BIGINT NOT NULL DEFAULT 0);
ALTER TABLE questions ADD COLUMN rowid BIGSERIAL UNIQUE;

CREATE SCHEMA audit;
SET search_path = audit;
CREATE TABLE charges (id BIGSERIAL PRIMARY KEY,
    reserved BIGINT NOT NULL,
    actual BIGINT);
CREATE TABLE audit_imports (source TEXT PRIMARY KEY);
CREATE TABLE audit_cache (key TEXT PRIMARY KEY,
    result TEXT NOT NULL);
CREATE TABLE audit_claims (id BIGSERIAL PRIMARY KEY,
    record TEXT NOT NULL);
CREATE TABLE audit_decisions (id BIGSERIAL PRIMARY KEY,
    record TEXT NOT NULL);
CREATE TABLE question_review ( id TEXT PRIMARY KEY,
    assessment TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    author TEXT NOT NULL );
CREATE TABLE question_review_history ( revision BIGSERIAL PRIMARY KEY,
    id TEXT NOT NULL,
    assessment TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    author TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP );
CREATE TABLE live_seen( path TEXT PRIMARY KEY,
    sha TEXT NOT NULL,
    status TEXT NOT NULL);
CREATE TABLE live_questions(id TEXT PRIMARY KEY);
ALTER TABLE live_questions ADD COLUMN rowid BIGSERIAL UNIQUE;
CREATE TABLE live_claims(record TEXT NOT NULL);
CREATE TABLE charge_activity (id BIGSERIAL PRIMARY KEY,
    owner TEXT,
    started BIGINT NOT NULL,
    source TEXT NOT NULL);

CREATE SCHEMA catalogue;
SET search_path = catalogue;
CREATE TABLE binding(id BIGSERIAL PRIMARY KEY CHECK(id=1),
    vault TEXT NOT NULL,
    device TEXT NOT NULL,
    inode TEXT NOT NULL,
    scope TEXT NOT NULL);
CREATE TABLE documents(path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    sha256 TEXT NOT NULL);
CREATE TABLE fragments(id BIGSERIAL PRIMARY KEY,
    path TEXT NOT NULL REFERENCES documents(path) ON DELETE CASCADE,
    paragraph BIGINT NOT NULL,
    quote TEXT NOT NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    premise TEXT,
    verified_on TEXT,
    links TEXT NOT NULL);
CREATE INDEX fragments_path ON fragments(path);
CREATE TABLE words(word TEXT NOT NULL,
    fragment_id BIGINT NOT NULL REFERENCES fragments(id) ON DELETE CASCADE,
    weight BIGINT NOT NULL,
    PRIMARY KEY(word,
    fragment_id));
CREATE INDEX words_fragment ON words(fragment_id);
CREATE TABLE jobs(path TEXT PRIMARY KEY REFERENCES documents(path) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    version BIGINT NOT NULL,
    done BIGINT NOT NULL,
    visible BIGINT NOT NULL,
    words TEXT,
    links TEXT);
CREATE TABLE pairs(left_path TEXT REFERENCES jobs(path) ON DELETE CASCADE,
    right_path TEXT REFERENCES jobs(path) ON DELETE CASCADE,
    score BIGINT NOT NULL,
    PRIMARY KEY(left_path,right_path));
CREATE INDEX pairs_right ON pairs(right_path);
CREATE TABLE worker_coverage(truncated BIGINT NOT NULL);

CREATE SCHEMA meter;
SET search_path = meter;
CREATE TABLE usage(day TEXT,
    source TEXT,
    model TEXT,
    responses BIGINT,
    unknown BIGINT,
    input_tokens BIGINT,
    output_tokens BIGINT,
    cached_tokens BIGINT,
    input_audio_tokens BIGINT,
    output_audio_tokens BIGINT,
    seconds DOUBLE PRECISION,
    PRIMARY KEY(day,
    source,
    model));

SET search_path = public;
CREATE EXTENSION vector;
CREATE SCHEMA search;
CREATE TABLE search.embeddings (
    model text NOT NULL,
    digest text NOT NULL,
    embedding vector(256) NOT NULL,
    PRIMARY KEY (model, digest)
);
CREATE TABLE search.passages (
    path text NOT NULL,
    revision text NOT NULL,
    position integer NOT NULL,
    digest text NOT NULL,
    tokens tsvector NOT NULL,
    PRIMARY KEY (path, position)
);
CREATE INDEX passages_tokens ON search.passages USING gin(tokens);
CREATE INDEX passages_digest ON search.passages(digest);
CREATE TABLE public.migrations (
    name text PRIMARY KEY,
    report jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now()
);
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE TABLE public.version (number integer PRIMARY KEY);
CREATE TABLE audit.live_revisions(
    path TEXT, raw TEXT, body TEXT NOT NULL, PRIMARY KEY(path,raw));
CREATE TABLE audit.live_attempts(
    path TEXT, body TEXT, status TEXT NOT NULL, PRIMARY KEY(path,body));
CREATE TABLE queue.mobile_turns (
    seq BIGSERIAL PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
    context_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    payload TEXT NOT NULL, UNIQUE(owner, request_id));
CREATE INDEX mobile_context ON queue.mobile_turns(context_id, seq);
CREATE INDEX mobile_status ON queue.mobile_turns(status, seq);
INSERT INTO public.version VALUES(5);
