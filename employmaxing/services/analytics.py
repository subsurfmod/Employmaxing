"""
employmaxing/services/analytics.py - Career Funnel, Per-Source Quality & Effort Analytics (Employmaxing V2).
Clearly defines denominators, avoids causal over-claiming on small sample sizes, and computes
`qualified_interviews_per_hour` when optional candidate effort minutes are recorded.
Licensed under GNU GPL v3.0.
"""

from employmaxing.store import EmploymaxingStore

SHORTLIST_PLUS = {
    "Shortlisted", "Saved", "Preparing", "Tailored", "Ready for Submission",
    "Submitted", "Applied", "Recruiter Contact", "Phone Screen", "Technical",
    "Assessment", "Onsite / Final", "Interviewing", "Offer", "Accepted", "Rejected", "Withdrawn",
}
PREPARED_PLUS = {
    "Preparing", "Tailored", "Ready for Submission", "Submitted", "Applied",
    "Recruiter Contact", "Phone Screen", "Technical", "Assessment", "Onsite / Final",
    "Interviewing", "Offer", "Accepted", "Rejected", "Withdrawn",
}
SUBMITTED_PLUS = {
    "Submitted", "Applied", "Recruiter Contact", "Phone Screen", "Technical",
    "Assessment", "Onsite / Final", "Interviewing", "Offer", "Accepted", "Rejected", "Withdrawn",
}
INTERVIEW_PLUS = {
    "Phone Screen", "Technical", "Assessment", "Onsite / Final", "Interviewing", "Offer", "Accepted",
}
OFFER_PLUS = {"Offer", "Accepted"}


def build_career_analytics(store: EmploymaxingStore) -> dict:
    jobs = store.list_jobs(include_excluded=True)
    apps = {a["job_id"]: a for a in store.list_applications()}
    emails = store.list_emails(direction="inbound_reply")
    sources = store.list_job_sources()
    runs = store.list_source_runs(limit=200)

    replied_job_ids = {e["job_id"] for e in emails if e.get("job_id") and e.get("classification") not in {"auto_reply", "out_of_office"}}

    def eff_stage(j: dict) -> str:
        a = apps.get(j["id"])
        return (a["status"] if a else j.get("stage")) or "Discovered"

    funnel = {
        "discovered": len(jobs),
        "verified_active": sum(1 for j in jobs if j.get("active_status") == "verified_active"),
        "eligible": sum(1 for j in jobs if j.get("eligibility_status") == "eligible"),
        "shortlisted": sum(1 for j in jobs if eff_stage(j) in SHORTLIST_PLUS),
        "prepared": sum(1 for j in jobs if eff_stage(j) in PREPARED_PLUS),
        "submitted": sum(1 for j in jobs if eff_stage(j) in SUBMITTED_PLUS),
        "recruiter_response": sum(1 for j in jobs if j["id"] in replied_job_ids or eff_stage(j) in INTERVIEW_PLUS | {"Recruiter Contact"}),
        "interview": sum(1 for j in jobs if eff_stage(j) in INTERVIEW_PLUS),
        "offer": sum(1 for j in jobs if eff_stage(j) in OFFER_PLUS),
    }

    # Per-source performance
    runs_by_source: dict[str, list[dict]] = {}
    for r in runs:
        runs_by_source.setdefault(r["source_id"], []).append(r)

    source_metrics = []
    for s in sources:
        s_jobs = [j for j in jobs if j.get("source_type") == s["source_type"] and j.get("source_key") == s["source_key"]]
        s_runs = runs_by_source.get(s["id"], [])
        err_runs = sum(1 for r in s_runs if r["status"] != "succeeded")
        total_j = len(s_jobs)
        source_metrics.append({
            "source_id": s["id"],
            "employer_name": s.get("employer_name") or s["source_key"],
            "source_type": s["source_type"],
            "jobs_discovered": total_j,
            "verified_active_count": sum(1 for j in s_jobs if j.get("active_status") == "verified_active"),
            "eligible_count": sum(1 for j in s_jobs if j.get("eligibility_status") == "eligible"),
            "strong_match_count": sum(1 for j in s_jobs if j.get("fit_tier") in {"A", "B"}),
            "submitted_count": sum(1 for j in s_jobs if eff_stage(j) in SUBMITTED_PLUS),
            "interview_count": sum(1 for j in s_jobs if eff_stage(j) in INTERVIEW_PLUS),
            "runs_total": len(s_runs),
            "error_rate": round(err_runs / len(s_runs), 2) if s_runs else 0.0,
            "last_success_at": s.get("last_success_at", ""),
        })

    # Effort efficiency
    total_effort_minutes = sum(int(a.get("effort_minutes") or 0) for a in apps.values())
    total_hours = round(total_effort_minutes / 60.0, 2) if total_effort_minutes > 0 else 0.0
    interviews_per_hour = round(funnel["interview"] / total_hours, 2) if total_hours > 0 else None

    return {
        "funnel": funnel,
        "denominators_note": "Funnel counts reflect unique canonical jobs stored in this local workspace.",
        "sample_size_warning": (
            "Small sample size (<20 submitted applications) — treat conversion ratios as directional observations, not statistical guarantees."
            if funnel["submitted"] < 20
            else ""
        ),
        "effort": {
            "total_minutes_logged": total_effort_minutes,
            "total_hours_logged": total_hours,
            "qualified_interviews": funnel["interview"],
            "qualified_interviews_per_hour": interviews_per_hour,
        },
        "source_performance": source_metrics,
    }
