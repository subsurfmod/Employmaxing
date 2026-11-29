"""
employmaxing/services/verification.py - Evidence-Based Job Activity & Authenticity Verification.
Statuses:
  - `verified_active`
  - `likely_active`
  - `unverified`
  - `stale_syndicated_copy`
  - `possibly_evergreen`
  - `closed_or_removed`
  - `suspicious`
  - `unknown`
Never marks a job `closed_or_removed` due to a transient timeout, 429, 403, or network error!
Licensed under GNU GPL v3.0.
"""

import re
from datetime import datetime, timezone

from employmaxing.connectors import ConnectorError, get_connector
from employmaxing.connectors.base import TransportFn
from employmaxing.store import EmploymaxingStore


def compute_days_since_published(published_at: str) -> int | None:
    if not published_at:
        return None
    clean = published_at.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(clean[:26], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
            return max(0, int(delta.total_seconds() // 86400))
        except Exception:
            continue
    # Fallback ISO prefix YYYY-MM-DD
    if len(clean) >= 10 and re.match(r'^\d{4}-\d{2}-\d{2}', clean):
        try:
            dt = datetime.strptime(clean[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 86400))
        except Exception:
            pass
    return None


def evaluate_job_activity(
    description_plain: str,
    source_verified: str = "unknown",
    days_old: int | None = None,
    application_deadline: str = "",
) -> dict:
    """
    Pure, deterministic activity/authenticity evaluator returning `{status, risk_score, confidence, evidence}`.
    """
    text = description_plain or ""
    evidence = []
    risk_score = 0

    # Check passed deadline
    if application_deadline:
        dl_days = compute_days_since_published(application_deadline)
        # If deadline is in the past (compute_days_since_published > 0 when past):
        try:
            dl_dt = datetime.strptime(application_deadline[:10], "%Y-%m-%d").date()
            if dl_dt < datetime.now(timezone.utc).date():
                return {
                    "status": "closed_or_removed",
                    "risk_score": 95,
                    "confidence": "high",
                    "evidence": [{"signal": "deadline_passed", "impact": "high", "details": f"Application deadline ({application_deadline[:10]}) has passed."}],
                }
        except Exception:
            pass

    if re.search(r'(no longer accepting applications|position has been filled|job is closed|no longer available)', text, re.I):
        return {
            "status": "closed_or_removed",
            "risk_score": 100,
            "confidence": "high",
            "evidence": [{"signal": "closed_notice", "impact": "high", "details": "Description explicitly states applications are closed."}],
        }

    is_evergreen = bool(re.search(r'(future openings|talent pool|evergreen|general application|pipeline role)', text, re.I))
    if is_evergreen:
        risk_score += 45
        evidence.append({"signal": "evergreen_or_talent_pool", "impact": "high", "details": "Description indicates a talent pool or future-openings listing."})

    if source_verified == "verified":
        evidence.append({"signal": "employer_board_listed", "impact": "positive", "details": "Listed on the employer's live public job board."})
    elif source_verified == "removed_once":
        risk_score += 35
        evidence.append({"signal": "absent_on_latest_board_scan", "impact": "medium", "details": "Absent from the most recent employer board scan — awaiting second confirmation before closing."})
    elif source_verified == "removed_confirmed":
        return {
            "status": "closed_or_removed",
            "risk_score": 95,
            "confidence": "high",
            "evidence": [{"signal": "removed_from_employer_board", "impact": "high", "details": "Confirmed absent from the employer's live job board."}],
        }
    else:
        risk_score += 10
        evidence.append({"signal": "employer_board_not_checked", "impact": "unknown", "details": "Imported outside a monitored employer board; live board presence not yet verified."})

    if days_old is not None:
        if days_old > 45:
            risk_score += 25
            evidence.append({"signal": "posting_age", "impact": "medium", "details": f"Published {days_old} days ago."})
        elif days_old <= 3:
            evidence.append({"signal": "recent_publication", "impact": "positive", "details": f"Published {days_old} day(s) ago."})

    if is_evergreen:
        status = "possibly_evergreen"
    elif source_verified == "removed_once":
        status = "unverified"
    elif source_verified == "verified":
        status = "verified_active" if risk_score < 45 else "likely_active"
    else:
        status = "suspicious" if risk_score >= 60 else "unverified"

    return {
        "status": status,
        "risk_score": min(100, risk_score),
        "confidence": "high" if source_verified in {"verified", "removed_confirmed"} else "medium",
        "evidence": evidence,
    }


def verify_job_against_source(store: EmploymaxingStore, job_id: str, transport: TransportFn | None = None) -> dict:
    """
    Verify a single stored job against its configured employer ATS connector when available.
    Transient network/rate-limit/timeout errors NEVER mark a job closed!
    """
    job = store.get_job(job_id)
    if not job:
        raise ValueError(f"Job '{job_id}' not found.")

    stype = (job.get("source_type") or "").strip().lower()
    skey = (job.get("source_key") or "").strip()
    ext_id = (job.get("external_job_id") or "").strip()

    if stype in {"greenhouse", "lever"} and skey and ext_id:
        conn = get_connector(stype, transport=transport)
        try:
            live = conn.fetch_job({"source_key": skey, "region_or_instance": "global"}, ext_id)
        except ConnectorError as ce:
            # Ambiguous / transient error: preserve current active_status!
            return {
                "job_id": job_id,
                "active_status": job.get("active_status", "unknown"),
                "verified_now": False,
                "transient_error": ce.code,
                "message": f"Could not complete live check ({ce.code}): status unchanged.",
            }
        now = store._now()
        if live is None:
            ev = [{"signal": "http_404_on_employer_api", "impact": "high", "details": f"{stype.upper()} API returned 404 for job {ext_id}."}]
            store.upsert_job({
                "id": job_id,
                "active_status": "closed_or_removed",
                "closed_at": job.get("closed_at") or now,
                "activity_evidence": ev,
            })
            store.record_job_observation({"job_id": job_id, "external_job_id": ext_id, "observed_at": now, "source_status": "removed"})
            return {"job_id": job_id, "active_status": "closed_or_removed", "verified_now": True, "evidence": ev}

        days_old = compute_days_since_published(live.get("source_published_at") or job.get("source_published_at") or "")
        act = evaluate_job_activity(live.get("description_plain") or job.get("description_plain") or "", source_verified="verified", days_old=days_old)
        store.upsert_job({
            "id": job_id,
            "active_status": act["status"],
            "last_verified_active_at": now,
            "last_seen_at": now,
            "activity_evidence": act["evidence"],
        })
        store.record_job_observation({"job_id": job_id, "external_job_id": ext_id, "observed_at": now, "source_status": "listed"})
        return {"job_id": job_id, "active_status": act["status"], "verified_now": True, "evidence": act["evidence"]}

    # If Ashby or JSON-LD source is configured, check full board
    sources = [s for s in store.list_job_sources() if s["source_type"] == stype and s["source_key"] == skey]
    if sources and stype in {"ashby", "jsonld"}:
        conn = get_connector(stype, transport=transport)
        try:
            board_res = conn.fetch_jobs({**sources[0], **sources[0].get("config_json", {})})
        except ConnectorError as ce:
            return {
                "job_id": job_id,
                "active_status": job.get("active_status", "unknown"),
                "verified_now": False,
                "transient_error": ce.code,
                "message": f"Could not complete board check ({ce.code}): status unchanged.",
            }
        now = store._now()
        matched = next((it for it in board_res["items"] if it.get("external_job_id") == ext_id or it.get("job_url") == job.get("url")), None)
        if matched:
            act = evaluate_job_activity(matched.get("description_plain") or "", source_verified="verified")
            store.upsert_job({"id": job_id, "active_status": act["status"], "last_verified_active_at": now, "last_seen_at": now, "activity_evidence": act["evidence"]})
            return {"job_id": job_id, "active_status": act["status"], "verified_now": True, "evidence": act["evidence"]}
        ev = [{"signal": "absent_from_employer_board", "impact": "high", "details": f"Not present in current {stype.upper()} board listing ({len(board_res['items'])} active jobs checked)."}]
        store.upsert_job({"id": job_id, "active_status": "closed_or_removed", "closed_at": job.get("closed_at") or now, "activity_evidence": ev})
        return {"job_id": job_id, "active_status": "closed_or_removed", "verified_now": True, "evidence": ev}

    days_old = compute_days_since_published(job.get("source_published_at") or "")
    act = evaluate_job_activity(job.get("description_plain") or "", source_verified="unknown", days_old=days_old, application_deadline=job.get("application_deadline") or "")
    store.upsert_job({"id": job_id, "active_status": act["status"], "activity_evidence": act["evidence"]})
    return {"job_id": job_id, "active_status": act["status"], "verified_now": False, "evidence": act["evidence"]}
