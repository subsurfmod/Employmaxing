"""
employmaxing/services/deduplication.py - Staged URL Canonicalisation & 4-Level Job Deduplication.
Levels:
  1. Exact `(source_type, source_key, external_job_id)`
  2. Canonical `job_url` (tracking params stripped, requisition params preserved)
  3. Requisition identity `(company_domain, requisition_id, normalized_title, location_text)`
  4. Content fingerprint -> flags `possible_duplicate_of` rather than destructively merging!
Licensed under GNU GPL v3.0.
"""

import hashlib
import re
import urllib.parse

from employmaxing.store import EmploymaxingStore

TRACKING_QUERY_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "lever-source",
    "lever-origin", "gh_src", "ref", "src", "_hsenc", "_hsmi",
}


def canonicalize_job_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if not re.match(r'^https?://', raw, flags=re.I):
        raw = "https://" + raw
    p = urllib.parse.urlparse(raw)
    scheme = p.scheme.lower()
    netloc = p.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = re.sub(r'/+', '/', p.path or "/").rstrip("/") or "/"
    kept_q = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    kept_q.sort()
    query = urllib.parse.urlencode(kept_q)
    return urllib.parse.urlunparse((scheme, netloc, path, "", query, ""))


def normalize_title(title: str) -> str:
    cleaned = re.sub(r'[^a-z0-9\+#\s/\-]', ' ', (title or "").lower())
    return " ".join(cleaned.split())


def detect_seniority(title: str, description: str = "") -> str:
    t = (title or "").lower()
    if re.search(r'\b(intern|internship)\b', t):
        return "intern"
    if re.search(r'\b(junior|jr\.?|entry[\s-]level|associate|grad)\b', t):
        return "junior"
    if re.search(r'\b(vp|vice president|chief|head of|director)\b', t):
        return "executive"
    if re.search(r'\b(principal|distinguished|fellow|staff)\b', t):
        return "staff_plus"
    if re.search(r'\b(lead|manager)\b', t):
        return "lead"
    if re.search(r'\b(senior|sr\.?)\b', t):
        return "senior"
    return "mid_or_unspecified"


def compute_content_hash(company: str, title: str, location_text: str, description_plain: str) -> str:
    norm_desc = " ".join((description_plain or "").lower().split())
    payload = "|".join([
        (company or "").strip().lower(),
        normalize_title(title),
        (location_text or "").strip().lower(),
        norm_desc,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_job_identity(store: EmploymaxingStore, candidate: dict) -> tuple[dict | None, str, str]:
    """
    Return `(matched_canonical_job, match_reason, possible_duplicate_job_id)`.
    - Exact Level 1 / 2 / 3 matches return `(existing_job, reason, "")`.
    - Level 4 content-hash collision with different external ID returns `(None, "possible_duplicate", existing_id)`
      so separate requisitions (or reposts) are linked rather than silently overwritten!
    """
    stype = (candidate.get("source_type") or "").strip()
    skey = (candidate.get("source_key") or "").strip()
    ext_id = (candidate.get("external_job_id") or "").strip()
    can_url = candidate.get("canonical_url") or canonicalize_job_url(candidate.get("job_url") or candidate.get("url") or "")

    # Level 1: Exact `(source_type, source_key, external_job_id)`
    if stype and skey and ext_id:
        m1 = store.find_job_by_source_identity(stype, skey, ext_id)
        if m1:
            return m1, "exact_source_id", ""

    # Level 2: Canonical URL (only merge if external_job_id doesn't contradict an existing external_job_id on same source)
    if can_url:
        m2 = store.find_job_by_canonical_url(can_url)
        if m2:
            same_source_diff_id = (
                stype and m2.get("source_type") == stype
                and skey and m2.get("source_key") == skey
                and ext_id and m2.get("external_job_id")
                and m2.get("external_job_id") != ext_id
            )
            if not same_source_diff_id:
                return m2, "canonical_url", ""

    # Level 3 & Level 4 scan over company jobs
    all_jobs = store.list_jobs(include_excluded=True)
    comp_domain = (candidate.get("company_domain") or "").strip().lower()
    comp_name = (candidate.get("company") or "").strip().lower()
    req_id = (candidate.get("requisition_id") or "").strip()
    norm_t = candidate.get("normalized_title") or normalize_title(candidate.get("role") or candidate.get("title") or "")
    loc_txt = (candidate.get("location") or candidate.get("location_text") or "").strip().lower()
    dept = (candidate.get("department") or "").strip().lower()
    wp = (candidate.get("workplace_type") or "unknown").strip().lower()
    chash = candidate.get("content_hash") or ""

    for j in all_jobs:
        j_dom = (j.get("company_domain") or "").strip().lower()
        j_comp = (j.get("company") or "").strip().lower()
        same_employer = (comp_domain and j_dom == comp_domain) or (comp_name and j_comp == comp_name)
        if not same_employer:
            continue

        # Level 3: Exact requisition identity + title + location
        if req_id and j.get("requisition_id") == req_id and (j.get("normalized_title") or normalize_title(j.get("role", ""))) == norm_t and (j.get("location") or "").strip().lower() == loc_txt:
            # If external_job_id is different on same source, treat as repost relationship rather than overwriting
            if stype and j.get("source_type") == stype and ext_id and j.get("external_job_id") and j.get("external_job_id") != ext_id:
                return None, "possible_repost", j["id"]
            return j, "requisition_identity", ""

        # Level 4: Content fingerprint — never merge across different locations, departments, or workplace modes!
        if (
            chash
            and j.get("content_hash") == chash
            and (j.get("location") or "").strip().lower() == loc_txt
            and (j.get("department") or "").strip().lower() == dept
            and (j.get("workplace_type") or "unknown").strip().lower() == wp
        ):
            return None, "possible_duplicate", j["id"]

    return None, "new", ""
