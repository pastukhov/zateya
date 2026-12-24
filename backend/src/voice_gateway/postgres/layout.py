"""Legacy path, destination schema and import order."""
STORES = {
    "/data/archive/llm-sessions.sqlite3": ("sessions", ('generations', 'results')),
    "/data/archive/diagnostics.sqlite": ("diagnostics", ('device_diagnostics',)),
    "/data/archive/usage.sqlite3": ("telemetry", ('metadata', 'calls', 'turns', 'stage_events', 'metric_totals')),
    "/data/archive/voice-jobs.sqlite": ("queue", ('voice_jobs',)),
    "/data/archive/alice.sqlite3": ("alice", ('events', 'drafts', 'draft_confirmations', 'jobs', 'reply_cursors', 'webhook_replies')),
    "/data/archive/knowledge-state/knowledge.sqlite3": ("knowledge", ('commits', 'evidence', 'reviews', 'evidence_payload')),
    "/data/archive/knowledge-state/dialogue.sqlite3": ("dialogue", ('questions', 'query_history')),
    "/data/review/exchange.sqlite": ("exchange", ('questions',)),
    "/data/index/semantic.sqlite": ("audit", ('charges', 'audit_imports', 'audit_cache', 'audit_claims', 'audit_decisions', 'question_review', 'question_review_history', 'live_seen', 'live_revisions', 'live_attempts', 'live_questions', 'live_claims', 'charge_activity')),
    "/data/index/index.sqlite": ("catalogue", ('binding', 'documents', 'fragments', 'words', 'jobs', 'pairs', 'worker_coverage')),
    "/data/index/model-usage.sqlite": ("meter", ('usage',)),
}

OWNERS = {
    "backend": ("sessions", "diagnostics", "telemetry", "queue", "alice", "knowledge", "dialogue", "exchange"),
    "worker": ("catalogue",),
    "semantic": ("audit", "meter", "search"),
}
