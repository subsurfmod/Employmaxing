"""
employmaxing/services/source_registry.py - Employer Registry, Source Connection Testing & Full Board Scan Lifecycle.
- Distinguishes `test_succeeded` (>0 postings) from `test_empty` (0 postings, valid board) from connector errors.
- Records complete `source_runs` metrics and never wipes/closes existing postings when a scan fails!
Licensed under GNU GPL v3.0.
"""

import time
import urllib.parse

from employmaxing.connectors import ConnectorError, discover_employer_source, get_connector
from employmaxing.connectors.base import TransportFn
from employmaxing.services.ingestion import ingest_envelope
from employmaxing.services.verification import evaluate_job_activity
from employmaxing.store import EmploymaxingStore


class SourceRegistryService:
    def __init__(self, store: EmploymaxingStore, transport: TransportFn | None = None):
        self.store = store
        self.transport = transport

    def add_employer(self, data: dict) -> dict:
        domain = (data.get("canonical_domain") or "").strip().lower()
        careers_url = (data.get("careers_url") or "").strip()
        if not domain and careers_url:
            netloc = urllib.parse.urlparse(careers_url if "://" in careers_url else f"https://{careers_url}").netloc.lower()
            if netloc and not any(ats_host in netloc for ats_host in ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com")):
                domain = netloc.replace("www.", "").replace("careers.", "").replace("jobs.", "")
        emp = self.store.upsert_employer({
            "id": data.get("id"),
            "name": data["name"].strip(),
            "canonical_domain": domain,
            "careers_url": careers_url,
            "industry": data.get("industry", ""),
            "company_size_band": data.get("company_size_band", ""),
            "headquarters_location": data.get("headquarters_location", ""),
            "priority": data.get("priority", "medium"),
            "enabled": data.get("enabled", True),
            "notes": data.get("notes", ""),
        })
        self.store.log_event("employer_saved", f"Saved target employer '{emp['name']}' ({emp['priority']} priority)", {"employer_id": emp["id"]})
        return emp

    def discover_and_propose_source(self, employer_id: str, careers_url_override: str = "") -> dict:
        emp = self.store.get_employer(employer_id)
        if not emp:
            raise ValueError(f"Employer '{employer_id}' not found.")
        url = (careers_url_override or emp.get("careers_url") or "").strip()
        res = discover_employer_source(url, transport=self.transport)
        res["employer_id"] = employer_id
        return res

    def add_source(self, data: dict) -> dict:
        emp_id = data["employer_id"]
        emp = self.store.get_employer(emp_id)
        if not emp:
            raise ValueError(f"Employer '{emp_id}' not found.")
        stype = data["source_type"].strip().lower()
        conn = get_connector(stype, transport=self.transport)
        errs = conn.validate_config(data)
        if errs:
            raise ValueError("; ".join(errs))

        default_poll = 360 if emp.get("priority") == "high" else (720 if emp.get("priority") == "medium" else 1440)
        src = self.store.upsert_job_source({
            "id": data.get("id"),
            "employer_id": emp_id,
            "source_type": stype,
            "source_key": data["source_key"].strip(),
            "base_url": data.get("base_url") or emp.get("careers_url") or "",
            "region_or_instance": data.get("region_or_instance") or "global",
            "enabled": data.get("enabled", True),
            "poll_interval_minutes": int(data.get("poll_interval_minutes") or default_poll),
            "discovery_state": data.get("discovery_state") or "configured",
            "config_json": data.get("config_json") or {},
        })
        self.store.log_event("source_saved", f"Configured {stype.upper()} source '{src['source_key']}' for {emp['name']}", {"source_id": src["id"]})
        return src

    def test_source(self, source_id: str) -> dict:
        src = self.store.get_job_source(source_id)
        if not src:
            raise ValueError(f"Source '{source_id}' not found.")
        conn = get_connector(src["source_type"], transport=self.transport)
        now = self.store._now()
        try:
            res = conn.fetch_jobs({**src, **(src.get("config_json") or {})})
            count = len(res["items"])
            state = "test_succeeded" if count > 0 else "test_empty"
            updated_src = self.store.upsert_job_source({
                "id": source_id,
                "employer_id": src["employer_id"],
                "source_type": src["source_type"],
                "source_key": src["source_key"],
                "region_or_instance": src["region_or_instance"],
                "discovery_state": state,
                "last_checked_at": now,
                "last_success_at": now,
                "last_error_code": "",
                "last_error_summary": "",
            })
            return {
                "ok": True,
                "source": updated_src,
                "discovery_state": state,
                "records_returned": count,
                "sample_jobs": [
                    {"title": it["title"], "location": it.get("location_text", ""), "published_at": it.get("source_published_at", ""), "url": it.get("job_url", "")}
                    for it in res["items"][:5]
                ],
            }
        except Exception as ex:
            code = conn.classify_error(ex)
            state = "blocked_or_forbidden" if code == "forbidden" else "configured"
            self.store.upsert_job_source({
                "id": source_id,
                "employer_id": src["employer_id"],
                "source_type": src["source_type"],
                "source_key": src["source_key"],
                "region_or_instance": src["region_or_instance"],
                "discovery_state": state,
                "last_checked_at": now,
                "last_error_at": now,
                "last_error_code": code,
                "last_error_summary": str(ex)[:300],
            })
            return {"ok": False, "error_code": code, "error": str(ex), "discovery_state": state}

    def scan_source(self, source_id: str, match_callback=None) -> dict:
        """
        Execute a full discovery scan for one configured source, persisting `source_runs`,
        deduplicating/ingesting jobs, and updating activity states safely.
        """
        src = self.store.get_job_source(source_id)
        if not src:
            raise ValueError(f"Source '{source_id}' not found.")
        emp = self.store.get_employer(src["employer_id"]) if src.get("employer_id") else None
        conn = get_connector(src["source_type"], transport=self.transport)

        started_at = self.store._now()
        t0 = time.monotonic()
        cursor_before = src.get("cursor_json") or {}

        try:
            fetch_res = conn.fetch_jobs({**src, **(src.get("config_json") or {})}, cursor=cursor_before)
        except Exception as ex:
            duration_ms = int((time.monotonic() - t0) * 1000)
            code = conn.classify_error(ex)
            finished_at = self.store._now()
            run = self.store.record_source_run({
                "source_id": source_id,
                "status": "parse_error" if code == "parse_error" else "failed",
                "started_at": started_at,
                "finished_at": finished_at,
                "request_count": 1,
                "records_seen": 0,
                "error_code": code,
                "errors": [str(ex)],
                "cursor_before": cursor_before,
                "cursor_after": cursor_before,
                "duration_ms": duration_ms,
            })
            self.store.upsert_job_source({
                "id": source_id,
                "employer_id": src["employer_id"],
                "source_type": src["source_type"],
                "source_key": src["source_key"],
                "region_or_instance": src["region_or_instance"],
                "last_checked_at": finished_at,
                "last_error_at": finished_at,
                "last_error_code": code,
                "last_error_summary": str(ex)[:300],
            })
            return {"ok": False, "run": run, "error_code": code, "error": str(ex)}

        items = fetch_res["items"]
        created_cnt, updated_cnt, dup_cnt = 0, 0, 0
        seen_job_ids = set()
        jobs_to_match = []

        for env in items:
            ing = ingest_envelope(self.store, env, employer=emp, source=src, verified_on_board=True)
            seen_job_ids.add(ing["job_id"])
            if ing["duplicate_of"]:
                dup_cnt += 1
            if ing["outcome"] == "created":
                created_cnt += 1
                jobs_to_match.append(ing["job_id"])
            elif ing["outcome"] == "updated":
                updated_cnt += 1
                jobs_to_match.append(ing["job_id"])

        # Handle previously listed jobs for this exact source that did NOT appear in this complete successful scan
        inactive_cnt = 0
        existing_source_jobs = [
            j for j in self.store.list_jobs(include_excluded=True)
            if j.get("source_type") == src["source_type"] and j.get("source_key") == src["source_key"]
        ]
        for j in existing_source_jobs:
            if j["id"] in seen_job_ids or j.get("active_status") == "closed_or_removed":
                continue
            # Two-strike safety: first absence marks `unverified` (`removed_once`); second consecutive absence marks `closed_or_removed`
            obs = self.store.list_job_observations(j["id"])
            prev_absent = bool(obs and obs[0].get("source_status") == "absent")
            self.store.record_job_observation({
                "job_id": j["id"],
                "source_id": source_id,
                "external_job_id": j.get("external_job_id", ""),
                "observed_at": self.store._now(),
                "source_status": "absent",
            })
            act = evaluate_job_activity(j.get("description_plain") or "", source_verified="removed_confirmed" if prev_absent else "removed_once")
            self.store.upsert_job({
                "id": j["id"],
                "active_status": act["status"],
                "closed_at": self.store._now() if act["status"] == "closed_or_removed" else (j.get("closed_at") or ""),
                "activity_evidence": act["evidence"],
            })
            if act["status"] == "closed_or_removed":
                inactive_cnt += 1

        if match_callback:
            for jid in jobs_to_match:
                try:
                    match_callback(jid)
                except Exception:
                    pass

        finished_at = self.store._now()
        duration_ms = int((time.monotonic() - t0) * 1000)
        next_cursor = fetch_res.get("next_cursor") or {}
        run = self.store.record_source_run({
            "source_id": source_id,
            "status": "succeeded",
            "started_at": started_at,
            "finished_at": finished_at,
            "request_count": fetch_res.get("request_count", 1),
            "records_seen": len(items),
            "jobs_created": created_cnt,
            "jobs_updated": updated_cnt,
            "duplicates_found": dup_cnt,
            "jobs_marked_inactive": inactive_cnt,
            "cursor_before": cursor_before,
            "cursor_after": next_cursor,
            "duration_ms": duration_ms,
        })
        self.store.upsert_job_source({
            "id": source_id,
            "employer_id": src["employer_id"],
            "source_type": src["source_type"],
            "source_key": src["source_key"],
            "region_or_instance": src["region_or_instance"],
            "discovery_state": "test_succeeded" if len(items) > 0 else "test_empty",
            "cursor_json": next_cursor,
            "last_checked_at": finished_at,
            "last_success_at": finished_at,
            "last_error_code": "",
            "last_error_summary": "",
        })
        self.store.log_event(
            "source_scanned",
            f"Scanned {src.get('employer_name') or src['source_key']} ({src['source_type']}): {len(items)} seen, {created_cnt} new, {updated_cnt} updated",
            {"source_id": source_id, "run_id": run["id"]},
        )
        return {"ok": True, "run": run, "created_or_updated_job_ids": jobs_to_match}
