"""
employmaxing/services/matching.py - Two-Stage Explainable Candidate-to-Job Matching Service.
- Stage A: Hard Eligibility evaluation (`eligible` / `ineligible` / `needs_review`).
- Stage B: 6-Dimension Weighted Fit Assessment (Responsibilities 25, Skills 25, Projects/Achievements 20,
  Seniority 10, Domain 10, Preferences 10 = 100), backed by explicit `match_evidence` records pointing
  to approved `profile_facts` and `portfolio_items`.
- Freshness / Priority is calculated SEPARATELY from Fit Score.
Licensed under GNU GPL v3.0.
"""

import json
import re
from pathlib import Path
import sys

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SHARED_SCRIPTS = BASE_DIR / "shared" / "scripts"
if str(SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS))

from employmaxing.services.eligibility import evaluate_eligibility
from employmaxing.services.portfolio import match_portfolio_for_job
from employmaxing.store import EmploymaxingStore
from optimizer import ACRONYM_PAIRS, extract_jd_keywords

MODEL_VERSION = "deterministic-evidence-v2.0"

DEFAULT_WEIGHTS = {
    "responsibilities": 25,
    "skills": 25,
    "projects": 20,
    "seniority": 10,
    "domain": 10,
    "preferences": 10,
}

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you", "our", "will",
    "are", "have", "has", "able", "work", "working", "team", "role", "about", "what", "who",
    "plus", "strong", "experience", "years", "year", "including", "across", "within", "using",
}


def _tokens(text: str) -> set[str]:
    raw = {t for t in re.findall(r'[a-z0-9\+#\.]{2,}', (text or "").lower()) if t not in STOPWORDS}
    expanded = set(raw)
    for t in list(raw):
        if t in ACRONYM_PAIRS:
            full_t, acr_t = ACRONYM_PAIRS[t]
            expanded.add(full_t.lower())
            expanded.add(acr_t.lower())
    return expanded


def extract_job_requirements(job: dict) -> list[dict]:
    """
    Deterministically extract structured requirement & responsibility lines from `description_plain`,
    preserving the exact job text supporting each item.
    """
    desc = job.get("description_plain") or ""
    lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
    section_type = "responsibility"
    extracted = []

    for ln in lines:
        low = ln.lower().rstrip(":")
        if len(ln) <= 70 and not ln.startswith(("-", "*", "•")):
            if any(h in low for h in ("nice to have", "preferred", "bonus", "pluses")):
                section_type = "preferred"
                continue
            if any(h in low for h in ("requirement", "qualification", "what you bring", "who you are", "must have", "skills")):
                section_type = "required"
                continue
            if any(h in low for h in ("responsibilit", "what you'll do", "what you will do", "in this role", "the role")):
                section_type = "responsibility"
                continue

        if re.match(r'^[-*•]\s+|^\d+[\.\)]\s+', ln):
            clean = re.sub(r'^(?:[-*•]|\d+[\.\)])\s+', '', ln).strip()
            if 12 <= len(clean) <= 320:
                extracted.append({"text": clean, "type": section_type})

    # If description has prose paragraphs instead of bullets, synthesize concrete skill/sentence requirements
    if not extracted:
        kws = extract_jd_keywords(desc)
        for kw in kws[:10]:
            extracted.append({"text": f"Experience with {kw}", "type": "required"})
        for sent in re.split(r'(?<=[.!?])\s+', desc):
            s = sent.strip()
            if 25 <= len(s) <= 240 and any(w in s.lower() for w in ("build", "design", "develop", "lead", "architect", "manage", "deliver", "scale", "create")):
                extracted.append({"text": s, "type": "responsibility"})
                if len(extracted) >= 14:
                    break

    return extracted[:20]


class MatchingService:
    def __init__(self, store: EmploymaxingStore, weights: dict | None = None):
        self.store = store
        self.weights = weights or dict(DEFAULT_WEIGHTS)

    def assess_job(self, job_id: str) -> dict:
        job = self.store.get_job(job_id)
        if not job:
            raise ValueError(f"Job '{job_id}' not found.")

        prof_ver = self.store.get_latest_profile_version()
        approved_facts = self.store.list_facts(consent_status="approved")
        prefs = self.store.load_preferences_json()
        employer = self.store.get_employer(job["employer_id"]) if job.get("employer_id") else None

        # Stage A: Hard Eligibility
        elig = evaluate_eligibility(job, approved_facts, preferences=prefs, employer=employer)

        # Match portfolio items
        portfolio_matches = match_portfolio_for_job(self.store, job, top_k=4)
        portfolio_ids = [pm["portfolio_id"] for pm in portfolio_matches]

        # Prepare indexed approved facts
        fact_entries = []
        all_skill_tokens: set[str] = set()
        for f in approved_facts:
            val_str = str(f.get("fact_value") or "")
            if f["category"] == "work_history":
                try:
                    wh = json.loads(val_str)
                    val_str = f"{wh.get('title', '')} at {wh.get('company', '')} ({wh.get('dates', '')})"
                except Exception:
                    pass
            toks = _tokens(f"{f['fact_key']} {val_str}")
            if f["category"] in {"skill", "achievement", "work_history", "github_repo", "portfolio"}:
                all_skill_tokens |= toks
            fact_entries.append({"id": f["id"], "category": f["category"], "text": val_str, "tokens": toks})

        for pm in portfolio_matches:
            all_skill_tokens |= set(pm.get("matched_terms") or [])

        # Stage B: Requirement-by-requirement evidence matching
        reqs = extract_job_requirements(job)
        evidence_rows = []
        strengths = []
        gaps = []

        resp_scores = []
        req_skill_scores = []

        for req in reqs:
            rtoks = _tokens(req["text"])
            if not rtoks:
                continue
            matched_fids = []
            best_excerpt = ""
            union_matched_toks: set[str] = set()

            for fe in fact_entries:
                overlap = rtoks & fe["tokens"]
                if overlap:
                    matched_fids.append(fe["id"])
                    union_matched_toks |= overlap
                    if not best_excerpt:
                        best_excerpt = fe["text"][:160]

            matched_pids = []
            for pm in portfolio_matches:
                p_overlap = rtoks & set(pm.get("matched_terms") or [])
                if p_overlap:
                    matched_pids.append(pm["portfolio_id"])
                    union_matched_toks |= p_overlap

            ratio = len(union_matched_toks) / max(1, min(len(rtoks), 5))
            if ratio >= 0.55 or len(union_matched_toks) >= 2:
                strength = "strong"
                num_val = 1.0
                expl = f"Supported by approved fact(s) #{', #'.join(str(x) for x in matched_fids[:3])}" if matched_fids else "Supported by approved portfolio evidence."
                if len(strengths) < 6:
                    strengths.append(f"{req['text'][:110]} ({expl})")
            elif union_matched_toks:
                strength = "partial"
                num_val = 0.55
                expl = f"Partial overlap ({', '.join(sorted(union_matched_toks)[:4])}); confirm full scope with candidate."
                if len(gaps) < 6:
                    gaps.append({"requirement": req["text"][:120], "match": "partial", "action": "Confirm exact depth/scope if relevant."})
            else:
                strength = "missing" if approved_facts else "uncertain"
                num_val = 0.0
                expl = "No approved fact or portfolio evidence found yet — ask candidate rather than assuming."
                if req["type"] == "required" and len(gaps) < 6:
                    gaps.append({"requirement": req["text"][:120], "match": strength, "action": "Ask candidate whether they have unrecorded experience here."})

            evidence_rows.append({
                "requirement_text": req["text"],
                "requirement_type": req["type"],
                "match_strength": strength,
                "candidate_fact_ids": matched_fids[:5],
                "portfolio_item_ids": matched_pids[:3],
                "evidence_excerpt": best_excerpt,
                "explanation": expl,
            })

            if req["type"] == "responsibility":
                resp_scores.append(num_val)
            else:
                req_skill_scores.append(num_val)

        # Direct JD keyword parity against approved skills/achievements/portfolio
        jd_kws = extract_jd_keywords(f"{job.get('role', '')}\n{job.get('description_plain', '')}")
        kw_hits = [kw for kw in jd_kws if any(t in all_skill_tokens for t in _tokens(kw))]
        kw_ratio = (len(kw_hits) / len(jd_kws)) if jd_kws else (sum(req_skill_scores) / len(req_skill_scores) if req_skill_scores else 0.5)

        if not approved_facts and not portfolio_matches:
            fit_score = None
            dimensions = {k: 0 for k in self.weights}
            confidence = "low"
            fit_tier = "Exclude" if elig["status"] == "ineligible" else "Hold"
            rec_action = "Upload and approve your profile facts in 00 // Get Started or 02 // Info & Consent to score this role."
        else:
            resp_ratio = (sum(resp_scores) / len(resp_scores)) if resp_scores else kw_ratio
            skill_ratio = 0.6 * kw_ratio + 0.4 * ((sum(req_skill_scores) / len(req_skill_scores)) if req_skill_scores else kw_ratio)

            ach_facts = [fe for fe in fact_entries if fe["category"] in {"achievement", "github_repo", "portfolio"}]
            proj_ratio = min(1.0, (len(ach_facts) * 0.22) + (0.35 if portfolio_matches else 0.0) + (0.3 * kw_ratio))

            # Role title / seniority alignment
            target_roles_csv = ",".join(prefs.get("target_roles") or []) or next((fe["text"] for fe in fact_entries if "target_roles" in fe.get("text", "")), "")
            for f in approved_facts:
                if f["fact_key"] == "target_roles":
                    target_roles_csv += "," + str(f["fact_value"])
            role_toks = _tokens(job.get("role", ""))
            target_toks = _tokens(target_roles_csv)
            work_hist_toks = set()
            for fe in fact_entries:
                if fe["category"] == "work_history":
                    work_hist_toks |= fe["tokens"]

            sen_ratio = 0.85 if (role_toks & (target_toks | work_hist_toks)) else 0.5
            dom_ratio = min(1.0, 0.45 + 0.55 * kw_ratio)
            pref_pass_cnt = sum(1 for c in elig["checks"] if c["status"] == "pass")
            pref_total = max(1, sum(1 for c in elig["checks"] if c["status"] != "not_applicable"))
            pref_ratio = pref_pass_cnt / pref_total

            dimensions = {
                "responsibilities": round(self.weights["responsibilities"] * min(1.0, resp_ratio), 1),
                "skills": round(self.weights["skills"] * min(1.0, skill_ratio), 1),
                "projects": round(self.weights["projects"] * min(1.0, proj_ratio), 1),
                "seniority": round(self.weights["seniority"] * min(1.0, sen_ratio), 1),
                "domain": round(self.weights["domain"] * min(1.0, dom_ratio), 1),
                "preferences": round(self.weights["preferences"] * min(1.0, pref_ratio), 1),
            }
            fit_score = round(sum(dimensions.values()), 1)

            has_unknown_elig = elig["status"] == "needs_review"
            confidence = "high" if (len(approved_facts) >= 5 and not has_unknown_elig) else "medium"

            if elig["status"] == "ineligible":
                fit_tier = "Exclude"
                failed_reasons = "; ".join(c["reason"] for c in elig["checks"] if c["status"] == "fail")
                rec_action = f"Ineligible ({failed_reasons})"
            elif fit_score >= 78 and elig["status"] == "eligible":
                fit_tier = "A"
                rec_action = "Excellent match — prepare tailored application & review ATS form plan."
            elif fit_score >= 78 and has_unknown_elig:
                fit_tier = "B"
                rec_action = "Strong capability fit — confirm unknown eligibility item(s), then prepare application."
            elif fit_score >= 60:
                fit_tier = "B"
                rec_action = "Good possibility — review partial gaps and eligibility before preparing application."
            elif fit_score >= 42:
                fit_tier = "C"
                rec_action = "Moderate relevance — explore only if the employer or role direction strongly appeals to you."
            else:
                fit_tier = "D"
                rec_action = "Low alignment with current approved profile."

        # Calculate SEPARATE Priority (freshness, referral, active status, deadlines)
        days_old = job.get("days_old")
        if elig["status"] == "ineligible" or job.get("active_status") == "closed_or_removed":
            priority_label = "LOW"
        elif job.get("has_referral") or (days_old is not None and days_old <= 3) or job.get("application_deadline"):
            priority_label = "HIGH"
        elif job.get("active_status") == "verified_active":
            priority_label = "MEDIUM"
        else:
            priority_label = "LOW"

        saved = self.store.save_match_assessment(
            {
                "job_id": job_id,
                "candidate_profile_version_id": prof_ver["id"],
                "model_version": MODEL_VERSION,
                "eligibility_status": elig["status"],
                "eligibility_checks": elig["checks"],
                "fit_score": fit_score,
                "fit_tier": fit_tier,
                "priority_label": priority_label,
                "confidence": confidence,
                "dimensions": dimensions,
                "strengths": strengths,
                "gaps": gaps,
                "portfolio_ids": portfolio_ids,
                "recommended_action": rec_action,
            },
            evidence_rows,
        )
        return saved

    def rematch_jobs(self, only_unscored: bool = False) -> int:
        jobs = self.store.list_jobs(include_excluded=False)
        count = 0
        for j in jobs:
            if only_unscored and j.get("fit_score") is not None and j.get("fit_tier") not in {"Unscored", "", None}:
                continue
            self.assess_job(j["id"])
            count += 1
        return count
