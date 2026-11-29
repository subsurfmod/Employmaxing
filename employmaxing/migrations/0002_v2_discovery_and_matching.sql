-- 0002_v2_discovery_and_matching.sql: Employmaxing V2 Discovery, Versioning, Matching, Applications & Task Queue

CREATE TABLE IF NOT EXISTS employers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    canonical_domain TEXT DEFAULT '',
    careers_url TEXT DEFAULT '',
    industry TEXT DEFAULT '',
    company_size_band TEXT DEFAULT '',
    headquarters_location TEXT DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'medium',
    enabled INTEGER NOT NULL DEFAULT 1,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_sources (
    id TEXT PRIMARY KEY,
    employer_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_key TEXT NOT NULL,
    base_url TEXT DEFAULT '',
    region_or_instance TEXT DEFAULT 'global',
    enabled INTEGER NOT NULL DEFAULT 1,
    poll_interval_minutes INTEGER NOT NULL DEFAULT 720,
    discovery_state TEXT NOT NULL DEFAULT 'configured',
    cursor_json TEXT DEFAULT '{}',
    config_json TEXT DEFAULT '{}',
    last_checked_at TEXT DEFAULT '',
    last_success_at TEXT DEFAULT '',
    last_error_at TEXT DEFAULT '',
    last_error_code TEXT DEFAULT '',
    last_error_summary TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (employer_id) REFERENCES employers(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_job_sources_identity
    ON job_sources(source_type, source_key, region_or_instance);

CREATE TABLE IF NOT EXISTS source_runs (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT '',
    request_count INTEGER NOT NULL DEFAULT 0,
    records_seen INTEGER NOT NULL DEFAULT 0,
    jobs_created INTEGER NOT NULL DEFAULT 0,
    jobs_updated INTEGER NOT NULL DEFAULT 0,
    duplicates_found INTEGER NOT NULL DEFAULT 0,
    jobs_marked_inactive INTEGER NOT NULL DEFAULT 0,
    error_code TEXT DEFAULT '',
    errors_json TEXT DEFAULT '[]',
    cursor_before TEXT DEFAULT '',
    cursor_after TEXT DEFAULT '',
    duration_ms INTEGER DEFAULT 0,
    FOREIGN KEY (source_id) REFERENCES job_sources(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS raw_job_postings (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    external_job_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    raw_payload_path TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    FOREIGN KEY (source_id) REFERENCES job_sources(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    source_id TEXT DEFAULT '',
    external_job_id TEXT DEFAULT '',
    observed_at TEXT NOT NULL,
    source_published_at TEXT DEFAULT '',
    source_updated_at TEXT DEFAULT '',
    source_status TEXT DEFAULT 'listed',
    content_hash TEXT DEFAULT '',
    raw_payload_path TEXT DEFAULT '',
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_job_observations_job_time
    ON job_observations(job_id, observed_at);

CREATE TABLE IF NOT EXISTS job_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    title TEXT NOT NULL,
    location_text TEXT DEFAULT '',
    description_plain TEXT DEFAULT '',
    salary_min REAL,
    salary_max REAL,
    salary_currency TEXT DEFAULT '',
    change_summary TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS profile_fact_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fact_id INTEGER NOT NULL,
    version_number INTEGER NOT NULL,
    category TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    source_excerpt TEXT DEFAULT '',
    source_location TEXT DEFAULT '',
    confidence REAL DEFAULT 1.0,
    consent_status TEXT NOT NULL DEFAULT 'pending_review',
    approved_for_usage TEXT DEFAULT '',
    reviewed_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    reviewed_at TEXT DEFAULT '',
    FOREIGN KEY (fact_id) REFERENCES profile_facts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_fact_versions_fact
    ON profile_fact_versions(fact_id, version_number);

CREATE TABLE IF NOT EXISTS candidate_profile_versions (
    id TEXT PRIMARY KEY,
    version_number INTEGER NOT NULL,
    facts_snapshot_json TEXT NOT NULL,
    preferences_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portfolio_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    url_or_path TEXT DEFAULT '',
    role_performed TEXT DEFAULT '',
    tools_csv TEXT DEFAULT '',
    deliverable_type TEXT DEFAULT '',
    project_context TEXT DEFAULT '',
    contribution TEXT DEFAULT '',
    results TEXT DEFAULT '',
    share_permission TEXT NOT NULL DEFAULT 'approved',
    job_families_csv TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_match_assessments (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    candidate_profile_version_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    eligibility_status TEXT NOT NULL,
    eligibility_checks_json TEXT NOT NULL DEFAULT '[]',
    fit_score REAL,
    fit_tier TEXT NOT NULL,
    priority_label TEXT DEFAULT 'MEDIUM',
    confidence TEXT NOT NULL,
    dimensions_json TEXT NOT NULL,
    strengths_json TEXT DEFAULT '[]',
    gaps_json TEXT DEFAULT '[]',
    portfolio_ids_json TEXT DEFAULT '[]',
    recommended_action TEXT DEFAULT '',
    assessed_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_match_job_time
    ON job_match_assessments(job_id, assessed_at DESC);

CREATE TABLE IF NOT EXISTS match_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assessment_id TEXT NOT NULL,
    requirement_text TEXT NOT NULL,
    requirement_type TEXT NOT NULL DEFAULT 'required',
    match_strength TEXT NOT NULL,
    candidate_fact_ids_json TEXT DEFAULT '[]',
    portfolio_item_ids_json TEXT DEFAULT '[]',
    evidence_excerpt TEXT DEFAULT '',
    explanation TEXT DEFAULT '',
    FOREIGN KEY (assessment_id) REFERENCES job_match_assessments(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'Discovered',
    resume_version_note TEXT DEFAULT '',
    submitted_at TEXT DEFAULT '',
    confirmation_ref TEXT DEFAULT '',
    followup_policy TEXT NOT NULL DEFAULT 'contextual',
    effort_minutes INTEGER DEFAULT 0,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS application_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    from_status TEXT DEFAULT '',
    to_status TEXT DEFAULT '',
    summary TEXT NOT NULL,
    details_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS application_artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    facts_used_json TEXT DEFAULT '[]',
    profile_version_id TEXT DEFAULT '',
    metadata_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 100,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    run_after TEXT NOT NULL,
    locked_at TEXT DEFAULT '',
    locked_by TEXT DEFAULT '',
    lease_expires_at TEXT DEFAULT '',
    last_error TEXT DEFAULT '',
    result_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_ready
    ON tasks(status, run_after, priority);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT DEFAULT '',
    link_view TEXT DEFAULT '',
    link_target_id TEXT DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
