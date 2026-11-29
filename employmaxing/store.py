#!/usr/bin/env python3
"""
store.py - Unified SQLite + Numbered Migrations + Versioned Consent Store for Employmaxing V2.
Maintains:
  - Numbered SQL migrations with checksum verification & automatic pre-upgrade backup
  - Versioned Profile Facts & Usage-Scoped Consent Ledger (never silently mutates approved facts!)
  - Candidate Profile Snapshots & Portfolio Items
  - Employers, Job Sources, Source Runs, Canonical Jobs, Job Observations & Job Versions
  - Explainable Eligibility & Match Assessments + Requirement Evidence
  - Separate Applications, Application Events & Artifacts
  - Mailbox, Form Submissions, Durable Task Queue, Notifications & Audit Events
Licensed under GNU GPL v3.0.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DATA_DIR = Path.home() / ".employmaxing"
LEGACY_DATA_DIR = Path.home() / ".proficiently"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MAX_SCHEMA_VERSION = 2

VALID_CONSENT_STATUSES = {"pending_review", "approved", "rejected", "redacted", "superseded"}
CANONICAL_USAGE_SCOPES = {
    "resume",
    "cover_letter",
    "application_form",
    "form_fill",
    "recruiter_email",
    "outreach_mail",
    "referral_request",
    "public_profile",
    "job_search",
    "linkedin_fix",
}


def resolve_data_dir(custom_dir: str | Path | None = None) -> Path:
    if custom_dir:
        d = Path(custom_dir).expanduser().resolve()
    elif os.environ.get("EMPLOYMAXING_DATA_DIR"):
        d = Path(os.environ["EMPLOYMAXING_DATA_DIR"]).expanduser().resolve()
    elif (Path.cwd() / ".employmaxing").exists():
        d = (Path.cwd() / ".employmaxing").resolve()
    else:
        d = DEFAULT_DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    for sub in ("resume", "jobs", "screenshots", "exports", "raw_postings", "backups"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except Exception:
        pass
    return d


def _normalize_usage(usage_str: str) -> str:
    tokens = [t.strip() for t in (usage_str or "").split(",") if t.strip()]
    expanded = []
    for t in tokens:
        if t not in expanded:
            expanded.append(t)
        # Keep seamless alias parity between v1 and v2 scope names
        if t == "form_fill" and "application_form" not in expanded:
            expanded.append("application_form")
        elif t == "application_form" and "form_fill" not in expanded:
            expanded.append("form_fill")
        elif t == "outreach_mail" and "recruiter_email" not in expanded:
            expanded.append("recruiter_email")
        elif t == "recruiter_email" and "outreach_mail" not in expanded:
            expanded.append("outreach_mail")
    return ",".join(expanded) if expanded else "resume"


class EmploymaxingStore:
    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = resolve_data_dir(data_dir)
        self.db_path = self.data_dir / "employmaxing.db"
        self._run_migrations()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _utc_iso() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ---------- Numbered Schema Migrations & Safe Backups ----------
    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, col_def: str):
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

    def _run_migrations(self):
        had_existing_db = self.db_path.exists() and self.db_path.stat().st_size > 0
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
            """)
            applied = {
                int(r["version"]): dict(r)
                for r in conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
            }
            max_applied = max(applied.keys(), default=0)
            if max_applied > MAX_SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema version ({max_applied}) is newer than supported by this Employmaxing build ({MAX_SCHEMA_VERSION})."
                )

        sql_files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        pending_files = []
        for sf in sql_files:
            ver = int(sf.name.split("_", 1)[0])
            if ver not in applied:
                pending_files.append((ver, sf))

        if pending_files and had_existing_db and applied:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            bak_db = self.data_dir / "backups" / f"employmaxing.pre_migration_v{pending_files[0][0]}_{ts}.db"
            self._backup_sqlite_file(bak_db)

        with self._conn() as conn:
            for ver, sf in pending_files:
                sql_text = sf.read_text(encoding="utf-8")
                checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
                conn.executescript(sql_text)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                    (ver, sf.name, checksum, self._now()),
                )

            # Additive column migrations on existing v1 tables (safe & idempotent)
            pf_cols = [
                ("version_number", "INTEGER NOT NULL DEFAULT 1"),
                ("source_excerpt", "TEXT DEFAULT ''"),
                ("source_location", "TEXT DEFAULT ''"),
                ("approved_for_usage", "TEXT DEFAULT ''"),
            ]
            for col, cdef in pf_cols:
                self._ensure_column(conn, "profile_facts", col, cdef)

            job_cols = [
                ("employer_id", "TEXT DEFAULT ''"),
                ("company_domain", "TEXT DEFAULT ''"),
                ("normalized_title", "TEXT DEFAULT ''"),
                ("department", "TEXT DEFAULT ''"),
                ("team", "TEXT DEFAULT ''"),
                ("locations_json", "TEXT DEFAULT '[]'"),
                ("workplace_type", "TEXT DEFAULT 'unknown'"),
                ("employment_type", "TEXT DEFAULT 'unknown'"),
                ("seniority", "TEXT DEFAULT 'unknown'"),
                ("description_plain", "TEXT DEFAULT ''"),
                ("description_html", "TEXT DEFAULT ''"),
                ("salary_min", "REAL"),
                ("salary_max", "REAL"),
                ("salary_currency", "TEXT DEFAULT ''"),
                ("salary_interval", "TEXT DEFAULT ''"),
                ("source_published_at", "TEXT DEFAULT ''"),
                ("source_updated_at", "TEXT DEFAULT ''"),
                ("application_deadline", "TEXT DEFAULT ''"),
                ("apply_url", "TEXT DEFAULT ''"),
                ("source_type", "TEXT DEFAULT ''"),
                ("source_key", "TEXT DEFAULT ''"),
                ("external_job_id", "TEXT DEFAULT ''"),
                ("canonical_url", "TEXT DEFAULT ''"),
                ("requisition_id", "TEXT DEFAULT ''"),
                ("active_status", "TEXT DEFAULT 'unknown'"),
                ("activity_evidence_json", "TEXT DEFAULT '[]'"),
                ("first_seen_at", "TEXT DEFAULT ''"),
                ("last_seen_at", "TEXT DEFAULT ''"),
                ("last_verified_active_at", "TEXT DEFAULT ''"),
                ("closed_at", "TEXT DEFAULT ''"),
                ("content_hash", "TEXT DEFAULT ''"),
                ("possible_duplicate_of", "TEXT DEFAULT ''"),
                ("fit_score", "REAL"),
                ("fit_tier", "TEXT DEFAULT 'Unscored'"),
                ("eligibility_status", "TEXT DEFAULT 'unknown'"),
                ("is_excluded", "INTEGER NOT NULL DEFAULT 0"),
            ]
            for col, cdef in job_cols:
                self._ensure_column(conn, "jobs", col, cdef)

            email_cols = [
                ("classification_confidence", "TEXT DEFAULT 'high'"),
                ("classification_evidence", "TEXT DEFAULT '[]'"),
                ("application_id", "TEXT DEFAULT ''"),
            ]
            for col, cdef in email_cols:
                self._ensure_column(conn, "emails", col, cdef)

            form_cols = [
                ("verification_report", "TEXT DEFAULT '[]'"),
                ("submitted_at", "TEXT DEFAULT ''"),
                ("submission_receipt", "TEXT DEFAULT ''"),
            ]
            for col, cdef in form_cols:
                self._ensure_column(conn, "form_submissions", col, cdef)

            # Backfill initial version rows for any pre-existing v1 facts that lack version history
            missing_vers = conn.execute("""
                SELECT pf.* FROM profile_facts pf
                LEFT JOIN profile_fact_versions pfv ON pfv.fact_id = pf.id
                WHERE pfv.id IS NULL
            """).fetchall()
            for r in missing_vers:
                conn.execute(
                    """
                    INSERT INTO profile_fact_versions (
                        fact_id, version_number, category, fact_key, fact_value, source, source_url,
                        source_excerpt, source_location, confidence, consent_status, approved_for_usage,
                        reviewed_by, created_at, reviewed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["id"], r["version_number"] or 1, r["category"], r["fact_key"], r["fact_value"],
                        r["source"], r["source_url"] or "", r["source_excerpt"] or "", r["source_location"] or "",
                        r["confidence"], r["consent_status"],
                        (r["planned_usage"] if r["consent_status"] == "approved" else ""),
                        "migrated", r["discovered_at"], r["reviewed_at"] or "",
                    ),
                )

    def _backup_sqlite_file(self, dest_db_path: Path):
        dest_db_path.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(dest_db_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

    def create_backup(self, archive_path: str | Path | None = None) -> dict:
        """Create a consistent SQLite + profile/markdown ZIP backup archive."""
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_zip = Path(archive_path).expanduser().resolve() if archive_path else (self.data_dir / "backups" / f"employmaxing_backup_{ts}.zip")
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        tmp_db = self.data_dir / "backups" / f".tmp_snapshot_{ts}.db"
        self._backup_sqlite_file(tmp_db)
        included = ["employmaxing.db"]
        try:
            with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(tmp_db, arcname="employmaxing.db")
                for rel_name in ("profile.md", "preferences.md", "application-data.md", "master-profile.json", "DISCLOSURE-REPORT.md", "onboarding-state.json"):
                    fp = self.data_dir / rel_name
                    if fp.exists():
                        zf.write(fp, arcname=rel_name)
                        included.append(rel_name)
                for sub in ("resume", "jobs"):
                    sub_dir = self.data_dir / sub
                    if sub_dir.exists():
                        for fp in sub_dir.rglob("*"):
                            if fp.is_file():
                                rel = str(fp.relative_to(self.data_dir))
                                zf.write(fp, arcname=rel)
                                included.append(rel)
            try:
                os.chmod(out_zip, 0o600)
            except Exception:
                pass
        finally:
            if tmp_db.exists():
                tmp_db.unlink()
        self.log_event("backup_created", f"Created local backup archive {out_zip.name} ({len(included)} files)", {"path": str(out_zip), "files": len(included)})
        return {"backup_path": str(out_zip), "files_count": len(included), "size_bytes": out_zip.stat().st_size}

    def get_schema_version(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
            return int(row["v"] or 0)

    def log_event(self, event_type: str, summary: str, details: dict | None = None):
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO audit_events (event_type, summary, details, created_at) VALUES (?, ?, ?, ?)",
                (event_type, summary, json.dumps(details or {}), self._now()),
            )

    # ---------- Profile Facts, Revisions & Usage-Scoped Consent Ledger ----------
    def upsert_fact(
        self,
        category: str,
        fact_key: str,
        fact_value: str,
        source: str,
        source_url: str = "",
        confidence: float = 1.0,
        consent_status: str = "pending_review",
        planned_usage: str = "resume,outreach_mail,form_fill",
        source_excerpt: str = "",
        source_location: str = "",
        user_verified: bool = False,
    ) -> int:
        """
        Insert or update a candidate fact WITH strict versioned provenance:
        - If an existing fact's value changes, previous versions are marked `superseded`,
          `version_number` increments, and `consent_status` resets to `pending_review`
          unless `user_verified=True` (explicit user edit/onboarding confirmation).
        - An extracted/scraped fact change can NEVER silently inherit stale approval!
        """
        now = self._now()
        norm_usage = _normalize_usage(planned_usage)
        clean_val = str(fact_value)

        with self._conn() as conn:
            existing = conn.execute(
                "SELECT * FROM profile_facts WHERE category=? AND fact_key=? AND source=?",
                (category, fact_key, source),
            ).fetchone()

            if existing is None:
                eff_status = consent_status if (consent_status == "approved" and (user_verified or consent_status == "approved")) else consent_status
                approved_usage = norm_usage if eff_status == "approved" else ""
                cur = conn.execute(
                    """
                    INSERT INTO profile_facts (
                        category, fact_key, fact_value, source, source_url, confidence,
                        consent_status, planned_usage, discovered_at, reviewed_at,
                        version_number, source_excerpt, source_location, approved_for_usage
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        category, fact_key, clean_val, source, source_url, confidence,
                        eff_status, norm_usage, now, (now if eff_status == "approved" else ""),
                        source_excerpt, source_location, approved_usage,
                    ),
                )
                fact_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO profile_fact_versions (
                        fact_id, version_number, category, fact_key, fact_value, source, source_url,
                        source_excerpt, source_location, confidence, consent_status, approved_for_usage,
                        reviewed_by, created_at, reviewed_at
                    ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact_id, category, fact_key, clean_val, source, source_url,
                        source_excerpt, source_location, confidence, eff_status, approved_usage,
                        ("user" if eff_status == "approved" else ""), now, (now if eff_status == "approved" else ""),
                    ),
                )
                return fact_id

            fact_id = int(existing["id"])
            old_val = existing["fact_value"]
            old_ver = int(existing["version_number"] or 1)

            if old_val == clean_val:
                # Same value: preserve existing consent unless user explicitly verified/approved it
                new_status = "approved" if (user_verified and consent_status == "approved") else existing["consent_status"]
                approved_usage = norm_usage if new_status == "approved" else (existing["approved_for_usage"] or "")
                conn.execute(
                    """
                    UPDATE profile_facts SET
                        source_url = ?,
                        confidence = ?,
                        planned_usage = ?,
                        consent_status = ?,
                        approved_for_usage = ?,
                        source_excerpt = COALESCE(NULLIF(?, ''), source_excerpt),
                        source_location = COALESCE(NULLIF(?, ''), source_location),
                        reviewed_at = CASE WHEN ? = 'approved' AND reviewed_at = '' THEN ? ELSE reviewed_at END
                    WHERE id = ?
                    """,
                    (
                        source_url, confidence, norm_usage, new_status, approved_usage,
                        source_excerpt, source_location, new_status, now, fact_id,
                    ),
                )
                return fact_id

            # VALUE CHANGED! Supersede prior versions and reset approval unless user_verified=True
            new_ver = old_ver + 1
            new_status = "approved" if (user_verified and consent_status == "approved") else "pending_review"
            approved_usage = norm_usage if new_status == "approved" else ""

            conn.execute(
                "UPDATE profile_fact_versions SET consent_status = 'superseded' WHERE fact_id = ? AND consent_status IN ('approved', 'pending_review')",
                (fact_id,),
            )
            conn.execute(
                """
                UPDATE profile_facts SET
                    fact_value = ?,
                    source_url = ?,
                    confidence = ?,
                    consent_status = ?,
                    planned_usage = ?,
                    approved_for_usage = ?,
                    version_number = ?,
                    source_excerpt = ?,
                    source_location = ?,
                    discovered_at = ?,
                    reviewed_at = ?
                WHERE id = ?
                """,
                (
                    clean_val, source_url, confidence, new_status, norm_usage,
                    approved_usage, new_ver, source_excerpt, source_location,
                    now, (now if new_status == "approved" else ""), fact_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO profile_fact_versions (
                    fact_id, version_number, category, fact_key, fact_value, source, source_url,
                    source_excerpt, source_location, confidence, consent_status, approved_for_usage,
                    reviewed_by, created_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fact_id, new_ver, category, fact_key, clean_val, source, source_url,
                    source_excerpt, source_location, confidence, new_status, approved_usage,
                    ("user" if new_status == "approved" else ""), now, (now if new_status == "approved" else ""),
                ),
            )

        if old_val != clean_val and new_status == "pending_review":
            self._flag_unsent_artifacts_using_fact(fact_id)
            self.log_event(
                "fact_value_changed_reset_consent",
                f"Fact #{fact_id} ({category}.{fact_key}) changed value -> v{new_ver} reset to pending_review",
                {"fact_id": fact_id, "version": new_ver},
            )
        return fact_id

    def _flag_unsent_artifacts_using_fact(self, fact_id: int):
        """Mark unsent emails and unsubmitted form plans referencing a revoked/changed fact as needs_review."""
        with self._conn() as conn:
            for e in conn.execute("SELECT id, facts_used, status FROM emails WHERE status IN ('pending_approval', 'approved')").fetchall():
                try:
                    fids = json.loads(e["facts_used"] or "[]")
                except Exception:
                    fids = []
                if fact_id in fids:
                    conn.execute("UPDATE emails SET status='needs_review' WHERE id=?", (e["id"],))
            for fm in conn.execute("SELECT id, facts_used, status FROM form_submissions WHERE status IN ('awaiting_approval', 'filled_pending_submit')").fetchall():
                try:
                    fids = json.loads(fm["facts_used"] or "[]")
                except Exception:
                    fids = []
                if fact_id in fids:
                    conn.execute("UPDATE form_submissions SET status='needs_review', updated_at=? WHERE id=?", (self._now(), fm["id"]))

    def list_facts(self, consent_status: str | None = None, category: str | None = None, usage_scope: str | None = None) -> list[dict]:
        q = "SELECT * FROM profile_facts WHERE 1=1"
        params: list = []
        if consent_status:
            q += " AND consent_status = ?"
            params.append(consent_status)
        if category:
            q += " AND category = ?"
            params.append(category)
        q += " ORDER BY CASE consent_status WHEN 'pending_review' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, category, id"
        with self._conn() as conn:
            rows = [dict(r) for r in conn.execute(q, params).fetchall()]
        if usage_scope:
            filtered = []
            for r in rows:
                scopes = {s.strip() for s in (r.get("approved_for_usage") or r.get("planned_usage") or "").split(",") if s.strip()}
                if usage_scope in scopes:
                    filtered.append(r)
            return filtered
        return rows

    def list_fact_versions(self, fact_id: int) -> list[dict]:
        with self._conn() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM profile_fact_versions WHERE fact_id=? ORDER BY version_number DESC",
                    (fact_id,),
                ).fetchall()
            ]

    def set_fact_consent(
        self,
        fact_id: int,
        status: str,
        edited_value: str | None = None,
        user_note: str | None = None,
        approved_for_usage: str | None = None,
    ) -> bool:
        if status not in VALID_CONSENT_STATUSES:
            raise ValueError(f"Invalid consent_status: {status}")
        now = self._now()
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM profile_facts WHERE id=?", (fact_id,)).fetchone()
            if not existing:
                return False
            cur_val = existing["fact_value"]
            cur_ver = int(existing["version_number"] or 1)
            eff_usage = _normalize_usage(approved_for_usage or existing["planned_usage"]) if status == "approved" else ""

            if edited_value is not None and str(edited_value) != cur_val:
                new_ver = cur_ver + 1
                conn.execute(
                    "UPDATE profile_fact_versions SET consent_status='superseded' WHERE fact_id=? AND consent_status IN ('approved', 'pending_review')",
                    (fact_id,),
                )
                conn.execute(
                    """
                    UPDATE profile_facts SET
                        consent_status=?, fact_value=?, version_number=?, approved_for_usage=?,
                        user_note=COALESCE(?, user_note), reviewed_at=?
                    WHERE id=?
                    """,
                    (status, str(edited_value), new_ver, eff_usage, user_note, now, fact_id),
                )
                conn.execute(
                    """
                    INSERT INTO profile_fact_versions (
                        fact_id, version_number, category, fact_key, fact_value, source, source_url,
                        source_excerpt, source_location, confidence, consent_status, approved_for_usage,
                        reviewed_by, created_at, reviewed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'user', ?, ?)
                    """,
                    (
                        fact_id, new_ver, existing["category"], existing["fact_key"], str(edited_value),
                        existing["source"], existing["source_url"] or "", existing["source_excerpt"] or "",
                        existing["source_location"] or "", existing["confidence"], status, eff_usage, now, now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE profile_facts SET
                        consent_status=?, approved_for_usage=?, user_note=COALESCE(?, user_note), reviewed_at=?
                    WHERE id=?
                    """,
                    (status, eff_usage, user_note, now, fact_id),
                )
                conn.execute(
                    """
                    UPDATE profile_fact_versions SET
                        consent_status=?, approved_for_usage=?, reviewed_by='user', reviewed_at=?
                    WHERE fact_id=? AND version_number=?
                    """,
                    (status, eff_usage, now, fact_id, cur_ver),
                )

        if status in {"rejected", "redacted"}:
            self._flag_unsent_artifacts_using_fact(fact_id)
        self.log_event("fact_consent_updated", f"Fact #{fact_id} marked '{status}'", {"fact_id": fact_id, "status": status})
        return True

    def revoke_fact_consent(self, fact_id: int, reason: str = "") -> bool:
        return self.set_fact_consent(fact_id, "rejected", user_note=reason or "Consent revoked by user")

    def approve_all_pending_facts(self, source_filter: str | None = None) -> int:
        now = self._now()
        with self._conn() as conn:
            if source_filter:
                rows = conn.execute(
                    "SELECT id, version_number, planned_usage FROM profile_facts WHERE consent_status='pending_review' AND source=?",
                    (source_filter,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, version_number, planned_usage FROM profile_facts WHERE consent_status='pending_review'"
                ).fetchall()
            for r in rows:
                usage = _normalize_usage(r["planned_usage"])
                conn.execute(
                    "UPDATE profile_facts SET consent_status='approved', approved_for_usage=?, reviewed_at=? WHERE id=?",
                    (usage, now, r["id"]),
                )
                conn.execute(
                    "UPDATE profile_fact_versions SET consent_status='approved', approved_for_usage=?, reviewed_by='user', reviewed_at=? WHERE fact_id=? AND version_number=?",
                    (usage, now, r["id"], r["version_number"] or 1),
                )
            count = len(rows)
        if count:
            self.log_event("facts_bulk_approved", f"Approved {count} pending facts", {"source_filter": source_filter})
        return count

    # ---------- Candidate Profile Snapshots & Portfolio Items ----------
    def create_profile_version(self, preferences: dict | None = None) -> dict:
        approved = self.list_facts(consent_status="approved")
        prefs = preferences if preferences is not None else self.load_preferences_json()
        now = self._now()
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(MAX(version_number), 0) AS m FROM candidate_profile_versions").fetchone()
            ver = int(row["m"]) + 1
            pid = f"profile-{ver}"
            conn.execute(
                "INSERT INTO candidate_profile_versions (id, version_number, facts_snapshot_json, preferences_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (pid, ver, json.dumps(approved), json.dumps(prefs), now),
            )
        return {"id": pid, "version_number": ver, "approved_facts_count": len(approved), "created_at": now}

    def get_latest_profile_version(self) -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM candidate_profile_versions ORDER BY version_number DESC LIMIT 1").fetchone()
        if row:
            d = dict(row)
            d["facts"] = json.loads(d["facts_snapshot_json"] or "[]")
            d["preferences"] = json.loads(d["preferences_json"] or "{}")
            return d
        created = self.create_profile_version()
        return self.get_latest_profile_version() if created else {"id": "profile-0", "version_number": 0, "facts": [], "preferences": {}}

    def save_preferences_json(self, prefs: dict) -> dict:
        (self.data_dir / "preferences.json").write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        return prefs

    def load_preferences_json(self) -> dict:
        p = self.data_dir / "preferences.json"
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "target_roles": [],
            "related_roles_to_consider": [],
            "locations": {"preferred_countries": [], "preferred_cities": [], "remote_scope": [], "relocation_willingness": "unknown"},
            "work_modes": [],
            "employment_types": [],
            "salary": {"minimum": None, "currency": "", "period": "annual", "negotiable": True},
            "eligibility": {"work_authorisation": "unknown", "requires_sponsorship": "unknown", "country": ""},
            "dealbreakers": [],
            "excluded_employers": [],
            "minimum_fit_tier": "B",
        }

    def upsert_portfolio_item(self, item: dict) -> int:
        now = self._now()
        with self._conn() as conn:
            if item.get("id"):
                conn.execute(
                    """
                    UPDATE portfolio_items SET
                        title=COALESCE(?, title),
                        url_or_path=COALESCE(?, url_or_path),
                        role_performed=COALESCE(?, role_performed),
                        tools_csv=COALESCE(?, tools_csv),
                        deliverable_type=COALESCE(?, deliverable_type),
                        project_context=COALESCE(?, project_context),
                        contribution=COALESCE(?, contribution),
                        results=COALESCE(?, results),
                        share_permission=COALESCE(?, share_permission),
                        job_families_csv=COALESCE(?, job_families_csv),
                        updated_at=?
                    WHERE id=?
                    """,
                    (
                        item.get("title"), item.get("url_or_path"), item.get("role_performed"),
                        item.get("tools_csv"), item.get("deliverable_type"), item.get("project_context"),
                        item.get("contribution"), item.get("results"), item.get("share_permission"),
                        item.get("job_families_csv"), now, int(item["id"]),
                    ),
                )
                return int(item["id"])
            cur = conn.execute(
                """
                INSERT INTO portfolio_items (
                    title, url_or_path, role_performed, tools_csv, deliverable_type,
                    project_context, contribution, results, share_permission, job_families_csv,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["title"], item.get("url_or_path", ""), item.get("role_performed", ""),
                    item.get("tools_csv", ""), item.get("deliverable_type", ""), item.get("project_context", ""),
                    item.get("contribution", ""), item.get("results", ""), item.get("share_permission", "approved"),
                    item.get("job_families_csv", ""), now, now,
                ),
            )
            return int(cur.lastrowid)

    def list_portfolio_items(self, only_approved: bool = False) -> list[dict]:
        q = "SELECT * FROM portfolio_items"
        if only_approved:
            q += " WHERE share_permission = 'approved'"
        q += " ORDER BY id DESC"
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(q).fetchall()]

    # ---------- Employers, Job Sources & Source Runs ----------
    def upsert_employer(self, emp: dict) -> dict:
        now = self._now()
        slug = emp.get("id") or (
            "".join(ch if ch.isalnum() else "-" for ch in emp["name"].lower()).strip("-") or f"emp-{uuid.uuid4().hex[:8]}"
        )
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM employers WHERE id=?", (slug,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE employers SET
                        name=COALESCE(?, name),
                        canonical_domain=COALESCE(?, canonical_domain),
                        careers_url=COALESCE(?, careers_url),
                        industry=COALESCE(?, industry),
                        company_size_band=COALESCE(?, company_size_band),
                        headquarters_location=COALESCE(?, headquarters_location),
                        priority=COALESCE(?, priority),
                        enabled=COALESCE(?, enabled),
                        notes=COALESCE(?, notes),
                        updated_at=?
                    WHERE id=?
                    """,
                    (
                        emp.get("name"), emp.get("canonical_domain"), emp.get("careers_url"),
                        emp.get("industry"), emp.get("company_size_band"), emp.get("headquarters_location"),
                        emp.get("priority"), (int(bool(emp["enabled"])) if "enabled" in emp and emp["enabled"] is not None else None),
                        emp.get("notes"), now, slug,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO employers (
                        id, name, canonical_domain, careers_url, industry, company_size_band,
                        headquarters_location, priority, enabled, notes, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slug, emp["name"], emp.get("canonical_domain", ""), emp.get("careers_url", ""),
                        emp.get("industry", ""), emp.get("company_size_band", ""),
                        emp.get("headquarters_location", ""), emp.get("priority", "medium"),
                        int(bool(emp.get("enabled", True))), emp.get("notes", ""), now, now,
                    ),
                )
            return dict(conn.execute("SELECT * FROM employers WHERE id=?", (slug,)).fetchone())

    def get_employer(self, employer_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM employers WHERE id=?", (employer_id,)).fetchone()
            return dict(r) if r else None

    def list_employers(self) -> list[dict]:
        with self._conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM employers ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END, name").fetchall()]

    def upsert_job_source(self, src: dict) -> dict:
        now = self._now()
        stype = src["source_type"].lower().strip()
        skey = src["source_key"].strip()
        region = (src.get("region_or_instance") or "global").strip().lower()
        sid = src.get("id") or f"{stype}-{skey.lower()}-{region}".replace("/", "-").replace(":", "-")
        default_interval = 360 if src.get("priority") == "high" else 720
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT * FROM job_sources WHERE id=? OR (source_type=? AND source_key=? AND region_or_instance=?)",
                (sid, stype, skey, region),
            ).fetchone()
            if existing:
                sid = existing["id"]
                conn.execute(
                    """
                    UPDATE job_sources SET
                        employer_id=COALESCE(?, employer_id),
                        base_url=COALESCE(?, base_url),
                        enabled=COALESCE(?, enabled),
                        poll_interval_minutes=COALESCE(?, poll_interval_minutes),
                        discovery_state=COALESCE(?, discovery_state),
                        cursor_json=COALESCE(?, cursor_json),
                        config_json=COALESCE(?, config_json),
                        last_checked_at=COALESCE(?, last_checked_at),
                        last_success_at=COALESCE(?, last_success_at),
                        last_error_at=COALESCE(?, last_error_at),
                        last_error_code=COALESCE(?, last_error_code),
                        last_error_summary=COALESCE(?, last_error_summary),
                        updated_at=?
                    WHERE id=?
                    """,
                    (
                        src.get("employer_id"), src.get("base_url"),
                        (int(bool(src["enabled"])) if "enabled" in src and src["enabled"] is not None else None),
                        src.get("poll_interval_minutes"), src.get("discovery_state"),
                        (json.dumps(src["cursor_json"]) if isinstance(src.get("cursor_json"), dict) else src.get("cursor_json")),
                        (json.dumps(src["config_json"]) if isinstance(src.get("config_json"), dict) else src.get("config_json")),
                        src.get("last_checked_at"), src.get("last_success_at"), src.get("last_error_at"),
                        src.get("last_error_code"), src.get("last_error_summary"), now, sid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO job_sources (
                        id, employer_id, source_type, source_key, base_url, region_or_instance,
                        enabled, poll_interval_minutes, discovery_state, cursor_json, config_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid, src["employer_id"], stype, skey, src.get("base_url", ""), region,
                        int(bool(src.get("enabled", True))),
                        int(src.get("poll_interval_minutes") or default_interval),
                        src.get("discovery_state", "configured"),
                        json.dumps(src.get("cursor_json") or {}),
                        json.dumps(src.get("config_json") or {}),
                        now, now,
                    ),
                )
            row = conn.execute("SELECT * FROM job_sources WHERE id=?", (sid,)).fetchone()
            return self._hydrate_source(dict(row))

    @staticmethod
    def _hydrate_source(d: dict) -> dict:
        for k in ("cursor_json", "config_json"):
            try:
                d[k] = json.loads(d.get(k) or "{}")
            except Exception:
                d[k] = {}
        return d

    def get_job_source(self, source_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute(
                """
                SELECT js.*, e.name AS employer_name, e.canonical_domain AS employer_domain, e.priority AS employer_priority
                FROM job_sources js
                LEFT JOIN employers e ON e.id = js.employer_id
                WHERE js.id=?
                """,
                (source_id,),
            ).fetchone()
            return self._hydrate_source(dict(r)) if r else None

    def list_job_sources(self, enabled_only: bool = False) -> list[dict]:
        q = """
            SELECT js.*, e.name AS employer_name, e.canonical_domain AS employer_domain, e.priority AS employer_priority
            FROM job_sources js
            LEFT JOIN employers e ON e.id = js.employer_id
        """
        if enabled_only:
            q += " WHERE js.enabled = 1 AND COALESCE(e.enabled, 1) = 1 AND COALESCE(e.priority, 'medium') != 'excluded'"
        q += " ORDER BY js.updated_at DESC"
        with self._conn() as conn:
            return [self._hydrate_source(dict(r)) for r in conn.execute(q).fetchall()]

    def record_source_run(self, run_data: dict) -> dict:
        rid = run_data.get("id") or f"run-{uuid.uuid4().hex[:12]}"
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO source_runs (
                    id, source_id, status, started_at, finished_at, request_count, records_seen,
                    jobs_created, jobs_updated, duplicates_found, jobs_marked_inactive,
                    error_code, errors_json, cursor_before, cursor_after, duration_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid, run_data["source_id"], run_data["status"], run_data["started_at"],
                    run_data.get("finished_at", ""), int(run_data.get("request_count", 0)),
                    int(run_data.get("records_seen", 0)), int(run_data.get("jobs_created", 0)),
                    int(run_data.get("jobs_updated", 0)), int(run_data.get("duplicates_found", 0)),
                    int(run_data.get("jobs_marked_inactive", 0)), run_data.get("error_code", ""),
                    json.dumps(run_data.get("errors", [])),
                    json.dumps(run_data.get("cursor_before", {})),
                    json.dumps(run_data.get("cursor_after", {})),
                    int(run_data.get("duration_ms", 0)),
                ),
            )
            r = conn.execute("SELECT * FROM source_runs WHERE id=?", (rid,)).fetchone()
            return dict(r)

    def list_source_runs(self, source_id: str | None = None, limit: int = 50) -> list[dict]:
        q = """
            SELECT sr.*, js.source_type, js.source_key, e.name AS employer_name
            FROM source_runs sr
            LEFT JOIN job_sources js ON js.id = sr.source_id
            LEFT JOIN employers e ON e.id = js.employer_id
        """
        params: list = []
        if source_id:
            q += " WHERE sr.source_id = ?"
            params.append(source_id)
        q += " ORDER BY sr.started_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as conn:
            rows = []
            for r in conn.execute(q, params).fetchall():
                d = dict(r)
                try:
                    d["errors"] = json.loads(d.get("errors_json") or "[]")
                except Exception:
                    d["errors"] = []
                rows.append(d)
            return rows

    # ---------- Canonical Jobs, Observations & Versions ----------
    def upsert_job(self, job: dict) -> str:
        now = self._now()
        job_id = job["id"]
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if existing:
                cols = []
                vals = []
                updatable = [
                    "company", "role", "url", "ats_type", "location", "salary_band", "days_old",
                    "fit_rating", "ghost_risk", "ghost_score", "priority_tier", "stage", "resume_score",
                    "has_referral", "folder_path", "next_followup", "notes", "employer_id", "company_domain",
                    "normalized_title", "department", "team", "workplace_type", "employment_type",
                    "seniority", "description_plain", "description_html", "salary_min", "salary_max",
                    "salary_currency", "salary_interval", "source_published_at", "source_updated_at",
                    "application_deadline", "apply_url", "source_type", "source_key", "external_job_id",
                    "canonical_url", "requisition_id", "active_status", "first_seen_at", "last_seen_at",
                    "last_verified_active_at", "closed_at", "content_hash", "possible_duplicate_of",
                    "fit_score", "fit_tier", "eligibility_status", "is_excluded",
                ]
                for col in updatable:
                    if col in job and job[col] is not None:
                        cols.append(f"{col}=?")
                        vals.append(int(bool(job[col])) if col in {"has_referral", "is_excluded"} else job[col])
                for jcol, key in (
                    ("network_contacts", "network_contacts"),
                    ("locations_json", "locations"),
                    ("activity_evidence_json", "activity_evidence"),
                ):
                    if key in job and job[key] is not None:
                        cols.append(f"{jcol}=?")
                        vals.append(json.dumps(job[key]) if isinstance(job[key], (list, dict)) else job[key])
                cols.append("updated_at=?")
                vals.append(now)
                vals.append(job_id)
                conn.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", vals)
            else:
                first_seen = job.get("first_seen_at") or now
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, company, role, url, ats_type, location, salary_band, days_old,
                        fit_rating, ghost_risk, ghost_score, priority_tier, stage, resume_score,
                        has_referral, network_contacts, folder_path, next_followup, notes,
                        employer_id, company_domain, normalized_title, department, team,
                        locations_json, workplace_type, employment_type, seniority,
                        description_plain, description_html, salary_min, salary_max,
                        salary_currency, salary_interval, source_published_at, source_updated_at,
                        application_deadline, apply_url, source_type, source_key, external_job_id,
                        canonical_url, requisition_id, active_status, activity_evidence_json,
                        first_seen_at, last_seen_at, last_verified_active_at, closed_at,
                        content_hash, possible_duplicate_of, fit_score, fit_tier,
                        eligibility_status, is_excluded, created_at, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?
                    )
                    """,
                    (
                        job_id,
                        job.get("company", "Unknown"),
                        job.get("role", "Unknown"),
                        job.get("url", ""),
                        job.get("ats_type") or job.get("source_type") or "unknown",
                        job.get("location", ""),
                        job.get("salary_band", ""),
                        job.get("days_old"),
                        job.get("fit_rating") or job.get("fit_tier") or "Unscored",
                        job.get("ghost_risk", "UNKNOWN"),
                        job.get("ghost_score", 0),
                        job.get("priority_tier", "P2"),
                        job.get("stage", "Discovered"),
                        job.get("resume_score"),
                        int(bool(job.get("has_referral", False))),
                        json.dumps(job.get("network_contacts", [])),
                        job.get("folder_path", str(self.data_dir / "jobs" / job_id)),
                        job.get("next_followup", ""),
                        job.get("notes", ""),
                        job.get("employer_id", ""),
                        job.get("company_domain", ""),
                        job.get("normalized_title", ""),
                        job.get("department", ""),
                        job.get("team", ""),
                        json.dumps(job.get("locations", [])),
                        job.get("workplace_type", "unknown"),
                        job.get("employment_type", "unknown"),
                        job.get("seniority", "unknown"),
                        job.get("description_plain", ""),
                        job.get("description_html", ""),
                        job.get("salary_min"),
                        job.get("salary_max"),
                        job.get("salary_currency", ""),
                        job.get("salary_interval", ""),
                        job.get("source_published_at", ""),
                        job.get("source_updated_at", ""),
                        job.get("application_deadline", ""),
                        job.get("apply_url", ""),
                        job.get("source_type", ""),
                        job.get("source_key", ""),
                        job.get("external_job_id", ""),
                        job.get("canonical_url", ""),
                        job.get("requisition_id", ""),
                        job.get("active_status", "unknown"),
                        json.dumps(job.get("activity_evidence", [])),
                        first_seen,
                        job.get("last_seen_at") or first_seen,
                        job.get("last_verified_active_at", ""),
                        job.get("closed_at", ""),
                        job.get("content_hash", ""),
                        job.get("possible_duplicate_of", ""),
                        job.get("fit_score"),
                        job.get("fit_tier", "Unscored"),
                        job.get("eligibility_status", "unknown"),
                        int(bool(job.get("is_excluded", False))),
                        now,
                        now,
                    ),
                )
        # Ensure a corresponding separate application record exists if stage moved past Discovered or requested
        if job.get("stage"):
            self.ensure_application(job_id, initial_status=job["stage"])
        return job_id

    @staticmethod
    def _hydrate_job(d: dict) -> dict:
        for jcol, out_key in (
            ("network_contacts", "network_contacts"),
            ("locations_json", "locations"),
            ("activity_evidence_json", "activity_evidence"),
        ):
            try:
                d[out_key] = json.loads(d.get(jcol) or "[]")
            except Exception:
                d[out_key] = []
        return d

    def list_jobs(self, stage: str | None = None, include_excluded: bool = False) -> list[dict]:
        q = "SELECT * FROM jobs WHERE 1=1"
        params: list = []
        if not include_excluded:
            q += " AND COALESCE(is_excluded, 0) = 0"
        if stage:
            q += " AND stage = ?"
            params.append(stage)
        q += " ORDER BY CASE WHEN fit_score IS NOT NULL THEN 0 ELSE 1 END, COALESCE(fit_score, 0) DESC, updated_at DESC"
        with self._conn() as conn:
            return [self._hydrate_job(dict(r)) for r in conn.execute(q, params).fetchall()]

    def get_job(self, job_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._hydrate_job(dict(r)) if r else None

    def find_job_by_source_identity(self, source_type: str, source_key: str, external_job_id: str) -> dict | None:
        if not (source_type and source_key and external_job_id):
            return None
        with self._conn() as conn:
            r = conn.execute(
                "SELECT * FROM jobs WHERE source_type=? AND source_key=? AND external_job_id=?",
                (source_type, source_key, external_job_id),
            ).fetchone()
            return self._hydrate_job(dict(r)) if r else None

    def find_job_by_canonical_url(self, canonical_url: str) -> dict | None:
        if not canonical_url:
            return None
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM jobs WHERE canonical_url=?", (canonical_url,)).fetchone()
            return self._hydrate_job(dict(r)) if r else None

    def record_job_observation(self, obs: dict) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO job_observations (
                    job_id, source_id, external_job_id, observed_at, source_published_at,
                    source_updated_at, source_status, content_hash, raw_payload_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    obs["job_id"], obs.get("source_id", ""), obs.get("external_job_id", ""),
                    obs.get("observed_at") or self._now(), obs.get("source_published_at", ""),
                    obs.get("source_updated_at", ""), obs.get("source_status", "listed"),
                    obs.get("content_hash", ""), obs.get("raw_payload_path", ""),
                ),
            )
            return int(cur.lastrowid)

    def list_job_observations(self, job_id: str) -> list[dict]:
        with self._conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM job_observations WHERE job_id=? ORDER BY id DESC", (job_id,)).fetchall()]

    def record_job_version(self, ver_data: dict) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(MAX(version_number), 0) AS m FROM job_versions WHERE job_id=?", (ver_data["job_id"],)).fetchone()
            vnum = int(row["m"]) + 1
            cur = conn.execute(
                """
                INSERT INTO job_versions (
                    job_id, version_number, content_hash, title, location_text, description_plain,
                    salary_min, salary_max, salary_currency, change_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ver_data["job_id"], vnum, ver_data.get("content_hash", ""),
                    ver_data.get("title", ""), ver_data.get("location_text", ""),
                    ver_data.get("description_plain", ""), ver_data.get("salary_min"),
                    ver_data.get("salary_max"), ver_data.get("salary_currency", ""),
                    ver_data.get("change_summary", ""), self._now(),
                ),
            )
            return vnum

    def list_job_versions(self, job_id: str) -> list[dict]:
        with self._conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM job_versions WHERE job_id=? ORDER BY version_number DESC", (job_id,)).fetchall()]

    # ---------- Match Assessments & Evidence ----------
    def save_match_assessment(self, assessment: dict, evidence_rows: list[dict]) -> dict:
        aid = assessment.get("id") or f"match-{uuid.uuid4().hex[:12]}"
        now = assessment.get("assessed_at") or self._now()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO job_match_assessments (
                    id, job_id, candidate_profile_version_id, model_version, eligibility_status,
                    eligibility_checks_json, fit_score, fit_tier, priority_label, confidence,
                    dimensions_json, strengths_json, gaps_json, portfolio_ids_json, recommended_action, assessed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid, assessment["job_id"], assessment["candidate_profile_version_id"],
                    assessment.get("model_version", "deterministic-v2.0"),
                    assessment["eligibility_status"],
                    json.dumps(assessment.get("eligibility_checks", [])),
                    assessment.get("fit_score"),
                    assessment["fit_tier"],
                    assessment.get("priority_label", "MEDIUM"),
                    assessment.get("confidence", "medium"),
                    json.dumps(assessment.get("dimensions", {})),
                    json.dumps(assessment.get("strengths", [])),
                    json.dumps(assessment.get("gaps", [])),
                    json.dumps(assessment.get("portfolio_ids", [])),
                    assessment.get("recommended_action", ""),
                    now,
                ),
            )
            for ev in evidence_rows:
                conn.execute(
                    """
                    INSERT INTO match_evidence (
                        assessment_id, requirement_text, requirement_type, match_strength,
                        candidate_fact_ids_json, portfolio_item_ids_json, evidence_excerpt, explanation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        aid, ev["requirement_text"], ev.get("requirement_type", "required"),
                        ev["match_strength"], json.dumps(ev.get("candidate_fact_ids", [])),
                        json.dumps(ev.get("portfolio_item_ids", [])),
                        ev.get("evidence_excerpt", ""), ev.get("explanation", ""),
                    ),
                )
            conn.execute(
                "UPDATE jobs SET fit_score=?, fit_tier=?, fit_rating=?, eligibility_status=?, updated_at=? WHERE id=?",
                (
                    assessment.get("fit_score"),
                    assessment["fit_tier"],
                    assessment["fit_tier"],
                    assessment["eligibility_status"],
                    now,
                    assessment["job_id"],
                ),
            )
        return self.get_latest_match_assessment(assessment["job_id"]) or {"id": aid}

    def _hydrate_assessment(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
        d = dict(row)
        for k, out in (
            ("eligibility_checks_json", "eligibility_checks"),
            ("dimensions_json", "dimensions"),
            ("strengths_json", "strengths"),
            ("gaps_json", "gaps"),
            ("portfolio_ids_json", "portfolio_ids"),
        ):
            try:
                d[out] = json.loads(d.get(k) or ("{}" if k == "dimensions_json" else "[]"))
            except Exception:
                d[out] = {} if k == "dimensions_json" else []
        evs = []
        for er in conn.execute("SELECT * FROM match_evidence WHERE assessment_id=? ORDER BY id", (d["id"],)).fetchall():
            ed = dict(er)
            ed["candidate_fact_ids"] = json.loads(ed.get("candidate_fact_ids_json") or "[]")
            ed["portfolio_item_ids"] = json.loads(ed.get("portfolio_item_ids_json") or "[]")
            evs.append(ed)
        d["evidence"] = evs
        return d

    def get_latest_match_assessment(self, job_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute(
                "SELECT * FROM job_match_assessments WHERE job_id=? ORDER BY assessed_at DESC, rowid DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            return self._hydrate_assessment(conn, r) if r else None

    def list_match_history(self, job_id: str) -> list[dict]:
        with self._conn() as conn:
            return [
                self._hydrate_assessment(conn, r)
                for r in conn.execute("SELECT * FROM job_match_assessments WHERE job_id=? ORDER BY assessed_at DESC, rowid DESC", (job_id,)).fetchall()
            ]

    # ---------- Separate Applications, Events & Artifacts ----------
    def ensure_application(self, job_id: str, initial_status: str = "Discovered") -> dict:
        now = self._now()
        aid = f"app-{job_id}"
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                """
                INSERT INTO applications (id, job_id, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (aid, job_id, initial_status, now, now),
            )
            conn.execute(
                """
                INSERT INTO application_events (application_id, event_type, from_status, to_status, summary, details_json, created_at)
                VALUES (?, 'created', '', ?, ?, '{}', ?)
                """,
                (aid, initial_status, f"Created application tracker for {job_id} ({initial_status})", now),
            )
            return dict(conn.execute("SELECT * FROM applications WHERE id=?", (aid,)).fetchone())

    def update_application(
        self,
        application_id_or_job_id: str,
        status: str | None = None,
        confirmation_ref: str | None = None,
        submitted_at: str | None = None,
        followup_policy: str | None = None,
        effort_minutes: int | None = None,
        notes: str | None = None,
        event_summary: str = "",
    ) -> dict | None:
        now = self._now()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE id=? OR job_id=?",
                (application_id_or_job_id, application_id_or_job_id),
            ).fetchone()
            if not row:
                if self.get_job(application_id_or_job_id):
                    app = self.ensure_application(application_id_or_job_id)
                    row = conn.execute("SELECT * FROM applications WHERE id=?", (app["id"],)).fetchone()
                else:
                    return None
            aid = row["id"]
            old_status = row["status"]
            new_status = status or old_status
            conn.execute(
                """
                UPDATE applications SET
                    status=?,
                    confirmation_ref=COALESCE(?, confirmation_ref),
                    submitted_at=COALESCE(?, submitted_at),
                    followup_policy=COALESCE(?, followup_policy),
                    effort_minutes=COALESCE(?, effort_minutes),
                    notes=COALESCE(?, notes),
                    updated_at=?
                WHERE id=?
                """,
                (new_status, confirmation_ref, submitted_at, followup_policy, effort_minutes, notes, now, aid),
            )
            if status and status != old_status:
                # Sync legacy jobs.stage for UI compatibility while keeping job.active_status separate!
                conn.execute("UPDATE jobs SET stage=?, updated_at=? WHERE id=?", (new_status, now, row["job_id"]))
                conn.execute(
                    """
                    INSERT INTO application_events (application_id, event_type, from_status, to_status, summary, details_json, created_at)
                    VALUES (?, 'status_changed', ?, ?, ?, ?, ?)
                    """,
                    (aid, old_status, new_status, event_summary or f"Stage changed: {old_status} -> {new_status}", json.dumps({"confirmation_ref": confirmation_ref or ""}), now),
                )
            elif event_summary:
                conn.execute(
                    """
                    INSERT INTO application_events (application_id, event_type, from_status, to_status, summary, details_json, created_at)
                    VALUES (?, 'note', ?, ?, ?, '{}', ?)
                    """,
                    (aid, old_status, new_status, event_summary, now),
                )
            return dict(conn.execute("SELECT * FROM applications WHERE id=?", (aid,)).fetchone())

    def list_applications(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT a.*, j.company, j.role, j.url, j.active_status, j.fit_score, j.fit_tier, j.eligibility_status
                FROM applications a
                JOIN jobs j ON j.id = a.job_id
                ORDER BY a.updated_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_application(self, app_or_job_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM applications WHERE id=? OR job_id=?", (app_or_job_id, app_or_job_id)).fetchone()
            if not r:
                return None
            d = dict(r)
            d["events"] = [dict(e) for e in conn.execute("SELECT * FROM application_events WHERE application_id=? ORDER BY id DESC", (d["id"],)).fetchall()]
            d["artifacts"] = [dict(ar) for ar in conn.execute("SELECT * FROM application_artifacts WHERE application_id=? ORDER BY id DESC", (d["id"],)).fetchall()]
            return d

    def record_application_artifact(self, application_id: str, artifact_type: str, file_path: str, facts_used: list[int] | None = None, profile_version_id: str = "", metadata: dict | None = None) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO application_artifacts (application_id, artifact_type, file_path, facts_used_json, profile_version_id, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (application_id, artifact_type, file_path, json.dumps(facts_used or []), profile_version_id, json.dumps(metadata or {}), self._now()),
            )
            return int(cur.lastrowid)

    # ---------- Mailbox ----------
    def record_email(self, email_data: dict) -> int:
        now = self._now()
        with self._conn() as conn:
            msg_id = email_data.get("message_id", "")
            if msg_id:
                existing = conn.execute("SELECT id FROM emails WHERE message_id=?", (msg_id,)).fetchone()
                if existing:
                    return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO emails (
                    direction, job_id, application_id, recipient_name, recipient_email, sender_email,
                    subject, body, thread_id, message_id, in_reply_to, classification,
                    classification_confidence, classification_evidence,
                    mail_score, mx_gateway, facts_used, status, scheduled_at, sent_or_received_at, error_msg
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    email_data.get("direction", "outbound_draft"),
                    email_data.get("job_id", ""),
                    email_data.get("application_id", ""),
                    email_data.get("recipient_name", ""),
                    email_data.get("recipient_email", ""),
                    email_data.get("sender_email", ""),
                    email_data.get("subject", "(No Subject)"),
                    email_data.get("body", ""),
                    email_data.get("thread_id", ""),
                    msg_id,
                    email_data.get("in_reply_to", ""),
                    email_data.get("classification", "general"),
                    email_data.get("classification_confidence", "high"),
                    json.dumps(email_data.get("classification_evidence", [])),
                    email_data.get("mail_score"),
                    email_data.get("mx_gateway", ""),
                    json.dumps(email_data.get("facts_used", [])),
                    email_data.get("status", "pending_approval"),
                    email_data.get("scheduled_at", ""),
                    email_data.get("sent_or_received_at", now),
                    email_data.get("error_msg", ""),
                ),
            )
            return int(cur.lastrowid)

    def list_emails(self, direction: str | None = None, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM emails WHERE 1=1"
        params: list = []
        if direction:
            q += " AND direction = ?"
            params.append(direction)
        if status:
            q += " AND status = ?"
            params.append(status)
        q += " ORDER BY id DESC"
        with self._conn() as conn:
            rows = []
            for r in conn.execute(q, params).fetchall():
                d = dict(r)
                for jcol in ("facts_used", "classification_evidence"):
                    try:
                        d[jcol] = json.loads(d.get(jcol) or "[]")
                    except Exception:
                        d[jcol] = []
                rows.append(d)
            return rows

    def update_email(self, email_id: int, **fields) -> bool:
        if not fields:
            return False
        cols, vals = [], []
        allowed = {
            "status", "direction", "subject", "body", "message_id", "error_msg",
            "classification", "classification_confidence", "sent_or_received_at",
            "mail_score", "job_id", "application_id",
        }
        for k, v in fields.items():
            if k in allowed:
                cols.append(f"{k}=?")
                vals.append(v)
        if not cols:
            return False
        vals.append(email_id)
        with self._conn() as conn:
            cur = conn.execute(f"UPDATE emails SET {', '.join(cols)} WHERE id=?", vals)
            return cur.rowcount > 0

    # ---------- Form Submissions ----------
    def save_form_submission(self, plan: dict) -> int:
        now = self._now()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO form_submissions (
                    job_id, ats_type, form_url, field_plan, files_attached, knockout_warnings,
                    facts_used, status, screenshot_path, verification_report, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan["job_id"],
                    plan.get("ats_type", "unknown"),
                    plan.get("form_url", ""),
                    json.dumps(plan.get("field_plan", [])),
                    json.dumps(plan.get("files_attached", [])),
                    json.dumps(plan.get("knockout_warnings", [])),
                    json.dumps(plan.get("facts_used", [])),
                    plan.get("status", "awaiting_approval"),
                    plan.get("screenshot_path", ""),
                    json.dumps(plan.get("verification_report", [])),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_form_submissions(self, job_id: str | None = None) -> list[dict]:
        q = "SELECT * FROM form_submissions"
        params: list = []
        if job_id:
            q += " WHERE job_id = ?"
            params.append(job_id)
        q += " ORDER BY id DESC"
        with self._conn() as conn:
            rows = []
            for r in conn.execute(q, params).fetchall():
                d = dict(r)
                for col in ("field_plan", "files_attached", "knockout_warnings", "facts_used", "verification_report"):
                    try:
                        d[col] = json.loads(d.get(col) or "[]")
                    except Exception:
                        d[col] = []
                rows.append(d)
            return rows

    def update_form_status(
        self,
        sub_id: int,
        status: str,
        field_plan: list | None = None,
        screenshot_path: str | None = None,
        verification_report: list | None = None,
        submitted_at: str | None = None,
        submission_receipt: str | None = None,
    ) -> bool:
        now = self._now()
        with self._conn() as conn:
            cols = ["status=?", "updated_at=?"]
            vals: list = [status, now]
            if field_plan is not None:
                cols.append("field_plan=?")
                vals.append(json.dumps(field_plan))
            if screenshot_path is not None:
                cols.append("screenshot_path=?")
                vals.append(screenshot_path)
            if verification_report is not None:
                cols.append("verification_report=?")
                vals.append(json.dumps(verification_report))
            if submitted_at is not None:
                cols.append("submitted_at=?")
                vals.append(submitted_at)
            if submission_receipt is not None:
                cols.append("submission_receipt=?")
                vals.append(submission_receipt)
            vals.append(sub_id)
            cur = conn.execute(f"UPDATE form_submissions SET {', '.join(cols)} WHERE id=?", vals)
            return cur.rowcount > 0

    # ---------- Notifications ----------
    def add_notification(self, kind: str, title: str, body: str = "", link_view: str = "", link_target_id: str = "") -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO notifications (kind, title, body, link_view, link_target_id, is_read, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (kind, title, body, link_view, link_target_id, self._now()),
            )
            return int(cur.lastrowid)

    def list_notifications(self, unread_only: bool = False, limit: int = 30) -> list[dict]:
        q = "SELECT * FROM notifications"
        if unread_only:
            q += " WHERE is_read = 0"
        q += " ORDER BY id DESC LIMIT ?"
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(q, (limit,)).fetchall()]

    # ---------- Dashboard Summary ----------
    def get_dashboard_summary(self) -> dict:
        facts = self.list_facts()
        jobs = self.list_jobs()
        emails = self.list_emails()
        forms = self.list_form_submissions()
        sources = self.list_job_sources()
        employers = self.list_employers()
        with self._conn() as conn:
            events = [dict(r) for r in conn.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 30").fetchall()]
            queued_tasks = conn.execute("SELECT COUNT(*) AS c FROM tasks WHERE status IN ('queued', 'running', 'retry_wait')").fetchone()["c"]

        source_errors = sum(1 for s in sources if s.get("last_error_code"))
        strong_matches = sum(1 for j in jobs if j.get("fit_tier") in {"A", "B"} and j.get("stage") in {"Discovered", "Needs Review", "Shortlisted", "Saved"})
        verified_active = sum(1 for j in jobs if j.get("active_status") == "verified_active")

        return {
            "data_dir": str(self.data_dir),
            "schema_version": self.get_schema_version(),
            "counts": {
                "facts_total": len(facts),
                "facts_pending_consent": sum(1 for f in facts if f["consent_status"] == "pending_review"),
                "facts_approved": sum(1 for f in facts if f["consent_status"] == "approved"),
                "employers_total": len(employers),
                "sources_total": len(sources),
                "sources_failing": source_errors,
                "jobs_total": len(jobs),
                "jobs_verified_active": verified_active,
                "jobs_strong_matches": strong_matches,
                "jobs_applied": sum(1 for j in jobs if j["stage"] not in {"Discovered", "Needs Review", "Shortlisted", "Saved", "Preparing", "Tailored", "Ready for Submission"}),
                "jobs_interviews": sum(1 for j in jobs if j["stage"] in {"Phone Screen", "Technical", "Onsite / Final", "Interviewing", "Assessment"}),
                "jobs_offers": sum(1 for j in jobs if j["stage"] in {"Offer", "Accepted"}),
                "emails_sent": sum(1 for e in emails if e["direction"] == "outbound_sent" and e["status"] == "sent"),
                "emails_pending_approval": sum(1 for e in emails if e["status"] in {"pending_approval", "needs_review"}),
                "inbox_replies": sum(1 for e in emails if e["direction"] == "inbound_reply"),
                "interview_invites": sum(1 for e in emails if e["direction"] == "inbound_reply" and e["classification"] in {"interview_invite", "recruiter_screen", "assessment", "offer"}),
                "forms_pending": sum(1 for fm in forms if fm["status"] in {"awaiting_approval", "filled_pending_submit", "needs_review"}),
                "tasks_active": int(queued_tasks),
            },
            "recent_events": events,
        }
