-- 0001_initial_schema.sql: Baseline Employmaxing local schema (v1.x compatible)
CREATE TABLE IF NOT EXISTS profile_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    confidence REAL DEFAULT 1.0,
    consent_status TEXT NOT NULL DEFAULT 'pending_review',
    planned_usage TEXT NOT NULL DEFAULT 'resume,outreach_mail,form_fill',
    user_note TEXT DEFAULT '',
    discovered_at TEXT NOT NULL,
    reviewed_at TEXT DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_facts_unique
    ON profile_facts(category, fact_key, source);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    url TEXT DEFAULT '',
    ats_type TEXT DEFAULT 'unknown',
    location TEXT DEFAULT '',
    salary_band TEXT DEFAULT '',
    days_old INTEGER,
    fit_rating TEXT DEFAULT 'Unscored',
    ghost_risk TEXT DEFAULT 'UNKNOWN',
    ghost_score INTEGER DEFAULT 0,
    priority_tier TEXT DEFAULT 'P2',
    stage TEXT NOT NULL DEFAULT 'Discovered',
    resume_score INTEGER,
    has_referral INTEGER DEFAULT 0,
    network_contacts TEXT DEFAULT '[]',
    folder_path TEXT DEFAULT '',
    next_followup TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT NOT NULL,
    job_id TEXT DEFAULT '',
    recipient_name TEXT DEFAULT '',
    recipient_email TEXT DEFAULT '',
    sender_email TEXT DEFAULT '',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    thread_id TEXT DEFAULT '',
    message_id TEXT DEFAULT '',
    in_reply_to TEXT DEFAULT '',
    classification TEXT DEFAULT 'general',
    mail_score INTEGER,
    mx_gateway TEXT DEFAULT '',
    facts_used TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending_approval',
    scheduled_at TEXT DEFAULT '',
    sent_or_received_at TEXT NOT NULL,
    error_msg TEXT DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_emails_msgid
    ON emails(message_id) WHERE message_id != '';

CREATE TABLE IF NOT EXISTS form_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    ats_type TEXT NOT NULL,
    form_url TEXT NOT NULL,
    field_plan TEXT NOT NULL DEFAULT '[]',
    files_attached TEXT NOT NULL DEFAULT '[]',
    knockout_warnings TEXT NOT NULL DEFAULT '[]',
    facts_used TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'awaiting_approval',
    screenshot_path TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    details TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
