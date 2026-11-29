"""
employmaxing/services/eligibility.py - Hard Eligibility & Constraint Evaluator (Employmaxing V2).
Each check returns strictly one of: `'pass'`, `'fail'`, `'unknown'`, `'not_applicable'`.
- `unknown` is NEVER silently converted into `'pass'` or `'fail'`.
- A missing salary range NEVER makes a job ineligible.
Licensed under GNU GPL v3.0.
"""

import re


def _norm_state(val) -> str:
    if val is None:
        return "unknown"
    s = str(val).strip().lower()
    if s in {"", "unknown", "ask_first", "unset", "null", "none"}:
        return "unknown"
    if s in {"yes", "true", "authorized", "authorised"}:
        return "yes"
    if s in {"no", "false"}:
        return "no"
    return s


def evaluate_eligibility(job: dict, approved_facts: list[dict], preferences: dict | None = None, employer: dict | None = None) -> dict:
    prefs = preferences or {}
    fact_map = {f["fact_key"].lower(): str(f["fact_value"]).strip() for f in (approved_facts or [])}
    checks = []

    desc = (job.get("description_plain") or "").lower()
    loc_text = (job.get("location") or "").lower()
    wp_type = (job.get("workplace_type") or "unknown").lower()
    emp_type = (job.get("employment_type") or "unknown").lower()

    # 1. Excluded employer / dealbreaker check
    excluded_list = [str(x).strip().lower() for x in (prefs.get("excluded_employers") or []) if str(x).strip()]
    comp_low = (job.get("company") or "").strip().lower()
    dom_low = (job.get("company_domain") or "").strip().lower()
    if (
        job.get("is_excluded")
        or (employer and employer.get("priority") == "excluded")
        or (comp_low and comp_low in excluded_list)
        or (dom_low and dom_low in excluded_list)
    ):
        checks.append({"name": "excluded_employer", "status": "fail", "reason": f"Employer '{job.get('company')}' is marked excluded."})
    else:
        checks.append({"name": "excluded_employer", "status": "pass", "reason": "Employer is not excluded."})

    # Dealbreaker phrases in job description
    dealbreakers = [str(d).strip().lower() for d in (prefs.get("dealbreakers") or []) if str(d).strip() and str(d).strip().lower() != "none specified"]
    if not dealbreakers and fact_map.get("dealbreakers"):
        dealbreakers = [d.strip().lower() for d in fact_map["dealbreakers"].split(",") if d.strip() and d.strip().lower() != "none specified"]
    hit_db = [d for d in dealbreakers if len(d) >= 3 and d in desc]
    if hit_db:
        checks.append({"name": "dealbreakers", "status": "fail", "reason": f"Matched candidate dealbreaker(s): {', '.join(hit_db)}."})

    # 2. Location & Work Mode check
    loc_prefs = prefs.get("locations") or {}
    pref_countries = [c.strip().lower() for c in (loc_prefs.get("preferred_countries") or []) if c.strip()]
    if not pref_countries and fact_map.get("country") and fact_map["country"].lower() != "unknown":
        pref_countries = [fact_map["country"].lower()]

    pref_cities = [c.strip().lower() for c in (loc_prefs.get("preferred_cities") or []) if c.strip()]
    if not pref_cities and fact_map.get("city"):
        pref_cities = [fact_map["city"].split(",")[0].strip().lower()]

    pref_modes = [m.strip().lower() for m in (prefs.get("work_modes") or []) if m.strip()]
    if not pref_modes and fact_map.get("location_pref"):
        lp = fact_map["location_pref"].lower()
        if "remote" in lp:
            pref_modes.append("remote")
        if "hybrid" in lp:
            pref_modes.append("hybrid")
        if "onsite" in lp:
            pref_modes.append("onsite")

    if pref_modes and wp_type in {"remote", "hybrid", "onsite"} and wp_type not in pref_modes:
        checks.append({
            "name": "work_mode",
            "status": "fail",
            "reason": f"Role workplace type is '{wp_type}', outside preferred modes ({', '.join(pref_modes)}).",
        })
    elif pref_modes and wp_type == "unknown":
        checks.append({"name": "work_mode", "status": "unknown", "reason": "Posting does not specify remote/hybrid/onsite workplace mode."})
    elif pref_modes:
        checks.append({"name": "work_mode", "status": "pass", "reason": f"Workplace mode '{wp_type}' aligns with preferences."})

    if not loc_text:
        checks.append({"name": "location", "status": "unknown", "reason": "Job location is not specified in the posting."})
    elif pref_countries or pref_cities:
        all_loc_blob = " ".join([loc_text] + [str(x.get("raw") or x.get("country") or "") for x in (job.get("locations") or []) if isinstance(x, dict)]).lower()
        country_match = any(c in all_loc_blob for c in pref_countries) if pref_countries else False
        city_match = any(c in all_loc_blob for c in pref_cities) if pref_cities else False
        worldwide = any(w in all_loc_blob for w in ("worldwide", "global", "anywhere"))

        # Check explicit country mismatch (e.g., candidate in India, job says "Remote - US only" or "New York, United States")
        known_other_regions = [
            ("united states", ["united states", "us only", "usa", ", ca", ", ny", ", tx", ", wa", "san francisco", "new york", "seattle"]),
            ("india", ["india", "bengaluru", "bangalore", "chennai", "mumbai", "hyderabad", "pune"]),
            ("united kingdom", ["united kingdom", "uk only", "london"]),
            ("europe", ["eu only", "europe", "germany", "berlin", "amsterdam", "france", "paris"]),
            ("canada", ["canada", "toronto", "vancouver"]),
        ]
        if country_match or city_match or worldwide:
            checks.append({"name": "location", "status": "pass", "reason": f"Location '{job.get('location')}' aligns with candidate location preferences."})
        elif pref_countries:
            explicitly_other = False
            for reg_name, tokens in known_other_regions:
                if reg_name not in pref_countries and any(tok in all_loc_blob for tok in tokens):
                    explicitly_other = True
                    break
            if explicitly_other and loc_prefs.get("relocation_willingness") in {"no", "false"}:
                checks.append({"name": "location", "status": "fail", "reason": f"Job location '{job.get('location')}' is outside preferred countries ({', '.join(pref_countries)})."})
            elif explicitly_other and wp_type == "remote":
                checks.append({"name": "location", "status": "fail", "reason": f"Remote scope '{job.get('location')}' restricts location outside {', '.join(pref_countries)}."})
            else:
                checks.append({"name": "location", "status": "unknown", "reason": f"Confirm whether location '{job.get('location')}' is compatible."})
        else:
            checks.append({"name": "location", "status": "unknown", "reason": f"Confirm compatibility with '{job.get('location')}'."})
    else:
        checks.append({"name": "location", "status": "unknown", "reason": "Candidate preferred location/country is not configured yet."})

    # 3. Work authorisation & visa sponsorship
    elig_prefs = prefs.get("eligibility") or {}
    work_auth = _norm_state(fact_map.get("work_authorization") or elig_prefs.get("work_authorisation"))
    req_spons = _norm_state(fact_map.get("requires_sponsorship") or elig_prefs.get("requires_sponsorship"))
    no_sponsorship_in_jd = bool(re.search(r'(unable to sponsor|no visa sponsorship|without sponsorship|cannot provide sponsorship)', desc))

    if work_auth == "unknown":
        checks.append({"name": "work_authorisation", "status": "unknown", "reason": "Candidate has not confirmed work-authorisation status."})
    elif work_auth == "no" and no_sponsorship_in_jd:
        checks.append({"name": "work_authorisation", "status": "fail", "reason": "Candidate lacks work authorisation and the posting states sponsorship is unavailable."})
    else:
        checks.append({"name": "work_authorisation", "status": "pass", "reason": f"Work authorisation recorded ({work_auth})."})

    if no_sponsorship_in_jd:
        if req_spons == "yes":
            checks.append({"name": "sponsorship", "status": "fail", "reason": "Posting states visa sponsorship is unavailable, and candidate requires sponsorship."})
        elif req_spons == "unknown":
            checks.append({"name": "sponsorship", "status": "unknown", "reason": "Posting restricts sponsorship, and candidate sponsorship requirement is unknown."})
        else:
            checks.append({"name": "sponsorship", "status": "pass", "reason": "Candidate does not require sponsorship."})
    else:
        checks.append({"name": "sponsorship", "status": "not_applicable" if req_spons == "no" else "unknown" if req_spons == "unknown" else "pass", "reason": "No explicit sponsorship restriction detected in description."})

    # 4. Salary floor (missing salary range is ALWAYS `unknown` / `not_applicable`, NEVER `fail`!)
    sal_pref = prefs.get("salary") or {}
    cand_min = sal_pref.get("minimum")
    if cand_min is None and fact_map.get("min_salary"):
        nums = re.findall(r'\d[\d,]*', fact_map["min_salary"])
        if nums:
            cand_min = float(nums[0].replace(",", ""))
            if cand_min < 1000 and "k" in fact_map["min_salary"].lower():
                cand_min *= 1000

    job_smax = job.get("salary_max") or job.get("salary_min")
    if cand_min is None:
        checks.append({"name": "salary_floor", "status": "not_applicable", "reason": "No minimum salary floor configured by candidate."})
    elif job_smax is None:
        checks.append({"name": "salary_floor", "status": "unknown", "reason": "No salary range is published on this posting."})
    else:
        cand_cur = (sal_pref.get("currency") or "").upper()
        job_cur = (job.get("salary_currency") or "").upper()
        if cand_cur and job_cur and cand_cur != job_cur:
            checks.append({"name": "salary_floor", "status": "unknown", "reason": f"Posting currency ({job_cur}) differs from candidate floor currency ({cand_cur})."})
        elif float(job_smax) < float(cand_min):
            checks.append({"name": "salary_floor", "status": "fail", "reason": f"Published max ({int(job_smax):,}) is below candidate minimum floor ({int(cand_min):,})."})
        else:
            checks.append({"name": "salary_floor", "status": "pass", "reason": f"Published range up to {int(job_smax):,} meets candidate floor ({int(cand_min):,})."})

    # 5. Employment type check
    pref_emp_types = [t.strip().lower() for t in (prefs.get("employment_types") or []) if t.strip()]
    if pref_emp_types and emp_type not in {"unknown", ""}:
        if emp_type not in pref_emp_types:
            checks.append({"name": "employment_type", "status": "fail", "reason": f"Employment type '{emp_type}' is excluded by preferences."})
        else:
            checks.append({"name": "employment_type", "status": "pass", "reason": f"Employment type '{emp_type}' matches preferences."})

    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        overall = "ineligible"
    elif "unknown" in statuses:
        overall = "needs_review"
    else:
        overall = "eligible"

    return {"status": overall, "checks": checks}
