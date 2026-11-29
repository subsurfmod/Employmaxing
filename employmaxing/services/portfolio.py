"""
employmaxing/services/portfolio.py - Portfolio Registry & Requirement-to-Sample Matcher.
Supports engineering, product, design, illustration, motion, writing, and creative roles.
Only items with `share_permission == 'approved'` are recommended for employer applications.
Licensed under GNU GPL v3.0.
"""

import re
from employmaxing.store import EmploymaxingStore


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r'[a-z0-9\+#\.]{2,}', (text or "").lower())
        if tok not in {"the", "and", "for", "with", "from", "into", "that", "this", "using", "project", "work"}
    }


def match_portfolio_for_job(store: EmploymaxingStore, job: dict, top_k: int = 3) -> list[dict]:
    items = store.list_portfolio_items(only_approved=True)
    if not items:
        return []

    job_blob = f"{job.get('role', '')} {job.get('department', '')} {job.get('description_plain', '')}"
    job_tokens = _tokenize(job_blob)
    scored = []

    for it in items:
        item_blob = " ".join([
            it.get("title", ""),
            it.get("role_performed", ""),
            it.get("tools_csv", ""),
            it.get("deliverable_type", ""),
            it.get("project_context", ""),
            it.get("contribution", ""),
            it.get("results", ""),
            it.get("job_families_csv", ""),
        ])
        it_tokens = _tokenize(item_blob)
        overlap = sorted(job_tokens & it_tokens)
        if not overlap:
            continue
        # Weight explicit tools & job_families matches higher
        tools_toks = _tokenize(it.get("tools_csv", "") + " " + it.get("job_families_csv", ""))
        high_signal = sorted(job_tokens & tools_toks)
        score = len(overlap) + len(high_signal) * 2
        scored.append({
            "portfolio_id": it["id"],
            "title": it["title"],
            "url_or_path": it.get("url_or_path", ""),
            "role_performed": it.get("role_performed", ""),
            "score": score,
            "matched_terms": (high_signal + [t for t in overlap if t not in high_signal])[:8],
            "reason": f"Matches {', '.join((high_signal or overlap)[:5])}.",
        })

    scored.sort(key=lambda x: -x["score"])
    return scored[:top_k]
