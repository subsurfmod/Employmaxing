"""
employmaxing/services/ingestion.py - Canonical Job Normalisation, Raw Snapshot Persistence & Observation Tracking.
- Stores raw JSON payload on disk + `raw_job_postings` checksum entry.
- Maintains distinct `source_published_at`, `source_updated_at`, `first_seen_at`, `last_seen_at`,
  `last_verified_active_at`, and `closed_at` timestamps.
- Deduplicates idempotently via `resolve_job_identity` and creates `job_versions` when descriptions change.
Licensed under GNU GPL v3.0.
"""

import json
import re
import uuid

from employmaxing.services.deduplication import (
    canonicalize_job_url,
    compute_content_hash,
    detect_seniority,
    normalize_title,
    resolve_job_identity,
)
from employmaxing.services.verification import (
    compute_days_since_published,
    evaluate_job_activity,
)
from employmaxing.store import EmploymaxingStore


def _format_salary_band(s_min: float | None, s_max: float | None, currency: str, interval: str) -> str:
    if s_min is None and s_max is None:
        return ""
    cur = (currency or "").upper()
    prefix = "$" if cur == "USD" else (f"{cur} " if cur else "")
    if s_min is not None and s_max is not None and s_min != s_max:
        band = f"{prefix}{int(s_min):,} - {prefix}{int(s_max):,}"
    else:
        val = s_min if s_min is not None else s_max
        band = f"{prefix}{int(val):,}"
    return f"{band} ({interval})" if interval else band


def _make_job_slug(company: str, title: str, ext_id: str) -> str:
    base = re.sub(r'[^a-z0-9]+', '-', f"{company}-{title}".lower()).strip("-")[:56]
    suffix = re.sub(r'[^a-z0-9]+', '', (ext_id or uuid.uuid4().hex[:8]).lower())[:10]
    return f"{base}-{suffix}" if suffix else f"{base}-{uuid.uuid4().hex[:6]}"


def ingest_envelope(
    store: EmploymaxingStore,
    envelope: dict,
    employer: dict | None = None,
    source: dict | None = None,
    verified_on_board: bool = False,
) -> dict:
    """
    Ingest one connector envelope into canonical `jobs`, `raw_job_postings`, `job_observations`,
    and `job_versions`. Returns `{"job_id", "outcome": "created"|"updated"|"unchanged", "duplicate_of": str}`.
    """
    now = store._now()
    company_name = (
        (employer or {}).get("name")
        or envelope.get("company_name")
        or (envelope.get("source_key") or "Employer").replace("-", " ").title()
    ).strip()
    company_domain = ((employer or {}).get("canonical_domain") or "").strip().lower()
    employer_id = (employer or {}).get("id") or ""
    source_id = (source or {}).get("id") or ""

    title = (envelope.get("title") or "Untitled Role").strip()
    norm_title = normalize_title(title)
    loc_text = (envelope.get("location_text") or "").strip()
    desc_plain = (envelope.get("description_plain") or "").strip()
    desc_html = envelope.get("description_html") or ""
    job_url = (envelope.get("job_url") or "").strip()
    can_url = canonicalize_job_url(job_url)
    ext_id = str(envelope.get("external_job_id") or "").strip()
    stype = (envelope.get("source_type") or "").strip().lower()
    skey = (envelope.get("source_key") or "").strip()

    chash = compute_content_hash(company_name, title, loc_text, desc_plain)

    # Persist raw payload snapshot to local file + DB index when source_id is present
    raw_path_str = ""
    if envelope.get("raw_payload") is not None:
        safe_ext = re.sub(r'[^A-Za-z0-9_\-]', '_', ext_id or "item")[:40]
        raw_file = store.data_dir / "raw_postings" / f"{stype or 'manual'}_{safe_ext}_{chash[:10]}.json"
        if not raw_file.exists():
            raw_file.write_text(json.dumps(envelope["raw_payload"], indent=2, default=str), encoding="utf-8")
        raw_path_str = str(raw_file)
        if source_id and ext_id:
            with store._conn() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO raw_job_postings (id, source_id, external_job_id, content_hash, raw_payload_path, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"{source_id}:{ext_id}:{chash[:10]}", source_id, ext_id, chash, raw_path_str, now),
                )

    candidate_probe = {
        "company": company_name,
        "company_domain": company_domain,
        "role": title,
        "normalized_title": norm_title,
        "location": loc_text,
        "department": envelope.get("department") or "",
        "workplace_type": envelope.get("workplace_type") or "unknown",
        "source_type": stype,
        "source_key": skey,
        "external_job_id": ext_id,
        "requisition_id": envelope.get("requisition_id") or "",
        "canonical_url": can_url,
        "content_hash": chash,
    }
    existing, match_reason, dup_of = resolve_job_identity(store, candidate_probe)

    pub_at = (envelope.get("source_published_at") or "").strip()
    upd_at = (envelope.get("source_updated_at") or "").strip()
    deadline = (envelope.get("application_deadline") or "").strip()
    days_old = compute_days_since_published(pub_at)
    act = evaluate_job_activity(
        desc_plain,
        source_verified="verified" if verified_on_board else "unknown",
        days_old=days_old,
        application_deadline=deadline,
    )

    s_min = envelope.get("salary_min")
    s_max = envelope.get("salary_max")
    s_cur = envelope.get("salary_currency") or ""
    s_int = envelope.get("salary_interval") or ""
    sal_band = _format_salary_band(s_min, s_max, s_cur, s_int)

    ghost_risk = "HIGH" if act["risk_score"] >= 50 else ("MEDIUM" if act["risk_score"] >= 25 else "LOW")

    if existing is None:
        job_id = _make_job_slug(company_name, title, ext_id)
        jdir = store.data_dir / "jobs" / job_id
        jdir.mkdir(parents=True, exist_ok=True)
        (jdir / "posting.md").write_text(
            f"# {title} - {company_name}\nLocation: {loc_text}\nURL: {job_url}\nPublished: {pub_at or 'Unknown'}\n\n{desc_plain}\n",
            encoding="utf-8",
        )
        store.upsert_job({
            "id": job_id,
            "employer_id": employer_id,
            "company": company_name,
            "company_domain": company_domain,
            "role": title,
            "normalized_title": norm_title,
            "department": envelope.get("department") or "",
            "team": envelope.get("team") or "",
            "url": job_url,
            "apply_url": envelope.get("apply_url") or job_url,
            "canonical_url": can_url,
            "ats_type": stype or "unknown",
            "source_type": stype,
            "source_key": skey,
            "external_job_id": ext_id,
            "requisition_id": envelope.get("requisition_id") or "",
            "location": loc_text,
            "locations": envelope.get("locations") or [],
            "workplace_type": envelope.get("workplace_type") or "unknown",
            "employment_type": envelope.get("employment_type") or "unknown",
            "seniority": detect_seniority(title, desc_plain),
            "description_plain": desc_plain,
            "description_html": desc_html,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "salary_interval": s_int,
            "salary_band": sal_band,
            "days_old": days_old,
            "source_published_at": pub_at,
            "source_updated_at": upd_at,
            "application_deadline": deadline,
            "active_status": act["status"],
            "activity_evidence": act["evidence"],
            "ghost_risk": ghost_risk,
            "ghost_score": act["risk_score"],
            "first_seen_at": now,
            "last_seen_at": now,
            "last_verified_active_at": now if verified_on_board else "",
            "content_hash": chash,
            "possible_duplicate_of": dup_of,
            "folder_path": str(jdir),
            "stage": "Discovered",
        })
        store.record_job_version({
            "job_id": job_id,
            "content_hash": chash,
            "title": title,
            "location_text": loc_text,
            "description_plain": desc_plain,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "change_summary": "Initial ingestion",
        })
        store.record_job_observation({
            "job_id": job_id,
            "source_id": source_id,
            "external_job_id": ext_id,
            "observed_at": now,
            "source_published_at": pub_at,
            "source_updated_at": upd_at,
            "source_status": "listed",
            "content_hash": chash,
            "raw_payload_path": raw_path_str,
        })
        return {"job_id": job_id, "outcome": "created", "match_reason": match_reason, "duplicate_of": dup_of}

    # Existing canonical job matched!
    job_id = existing["id"]
    material_changed = (existing.get("content_hash") or "") != chash

    updates = {
        "id": job_id,
        "last_seen_at": now,
        "active_status": act["status"],
        "activity_evidence": act["evidence"],
        "ghost_risk": ghost_risk,
        "ghost_score": act["risk_score"],
        "days_old": days_old if days_old is not None else existing.get("days_old"),
        "source_updated_at": upd_at or existing.get("source_updated_at") or "",
    }
    if verified_on_board:
        updates["last_verified_active_at"] = now
        updates["closed_at"] = ""

    if material_changed:
        updates.update({
            "role": title,
            "normalized_title": norm_title,
            "location": loc_text,
            "locations": envelope.get("locations") or existing.get("locations") or [],
            "workplace_type": envelope.get("workplace_type") or existing.get("workplace_type") or "unknown",
            "employment_type": envelope.get("employment_type") or existing.get("employment_type") or "unknown",
            "description_plain": desc_plain,
            "description_html": desc_html,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "salary_interval": s_int,
            "salary_band": sal_band or existing.get("salary_band") or "",
            "content_hash": chash,
        })
        jdir = store.data_dir / "jobs" / job_id
        jdir.mkdir(parents=True, exist_ok=True)
        (jdir / "posting.md").write_text(
            f"# {title} - {company_name}\nLocation: {loc_text}\nURL: {job_url}\nPublished: {pub_at or existing.get('source_published_at') or 'Unknown'}\n\n{desc_plain}\n",
            encoding="utf-8",
        )
        store.record_job_version({
            "job_id": job_id,
            "content_hash": chash,
            "title": title,
            "location_text": loc_text,
            "description_plain": desc_plain,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "change_summary": "Description or material job fields updated on source",
        })

    store.upsert_job(updates)
    store.record_job_observation({
        "job_id": job_id,
        "source_id": source_id,
        "external_job_id": ext_id,
        "observed_at": now,
        "source_published_at": pub_at,
        "source_updated_at": upd_at,
        "source_status": "listed",
        "content_hash": chash,
        "raw_payload_path": raw_path_str,
    })
    return {
        "job_id": job_id,
        "outcome": "updated" if material_changed else "unchanged",
        "match_reason": match_reason,
        "duplicate_of": "",
    }
