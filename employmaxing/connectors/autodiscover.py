"""
employmaxing/connectors/autodiscover.py - Safe 1-Page Employer ATS Source Auto-Discovery.
Inspects a company's careers URL / HTML once (SSRF-safe) for Greenhouse, Lever (global/EU),
Ashby, or Schema.org `JobPosting` JSON-LD feeds without crawling arbitrary pages.
Licensed under GNU GPL v3.0.
"""

import re
import urllib.parse

from employmaxing.connectors.ashby import AshbyConnector
from employmaxing.connectors.base import ConnectorError, TransportFn, default_safe_transport
from employmaxing.connectors.greenhouse import GreenhouseConnector
from employmaxing.connectors.jsonld import extract_jsonld_job_postings
from employmaxing.connectors.lever import LeverConnector


def _detect_ats_from_string(blob: str) -> dict | None:
    # 1. Greenhouse board URL or embed `for=<board_token>`
    m_gh = re.search(r'(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_\-]+)', blob, re.I)
    if m_gh and m_gh.group(1).lower() not in {"embed", "v1"}:
        return {"source_type": "greenhouse", "source_key": m_gh.group(1), "region_or_instance": "global"}
    m_gh_for = re.search(r'greenhouse\.io/embed/job_board/js\?for=([A-Za-z0-9_\-]+)', blob, re.I)
    if m_gh_for:
        return {"source_type": "greenhouse", "source_key": m_gh_for.group(1), "region_or_instance": "global"}

    # 2. Lever EU or Global
    m_lev_eu = re.search(r'jobs\.eu\.lever\.co/([A-Za-z0-9_\-\.]+)', blob, re.I)
    if m_lev_eu:
        return {"source_type": "lever", "source_key": m_lev_eu.group(1), "region_or_instance": "eu"}
    m_lev = re.search(r'jobs\.lever\.co/([A-Za-z0-9_\-\.]+)', blob, re.I)
    if m_lev:
        return {"source_type": "lever", "source_key": m_lev.group(1), "region_or_instance": "global"}

    # 3. Ashby
    m_ash = re.search(r'jobs\.ashbyhq\.com/([A-Za-z0-9_\-\.]+)', blob, re.I)
    if m_ash and m_ash.group(1).lower() not in {"api", "posting-api"}:
        return {"source_type": "ashby", "source_key": m_ash.group(1), "region_or_instance": "global"}

    return None


def discover_employer_source(careers_url: str, transport: TransportFn | None = None) -> dict:
    """
    Probe an employer's careers URL once and return a proposed source configuration + V2 discovery state:
      - `test_succeeded`
      - `test_empty`
      - `unsupported`
      - `blocked_or_forbidden`
      - `needs_user_input`
    """
    tp = transport or default_safe_transport
    url = (careers_url or "").strip()
    if not url:
        return {"discovery_state": "needs_user_input", "message": "Provide a careers URL or select an ATS board type and identifier."}
    if not url.startswith("http"):
        url = "https://" + url

    # Direct ATS board URL check first
    direct = _detect_ats_from_string(url)
    html = ""
    if not direct:
        try:
            status_code, _, html = tp(url, {"Accept": "text/html,application/xhtml+xml"}, None)
        except ConnectorError as ce:
            if ce.code in {"forbidden", "auth"}:
                return {"discovery_state": "blocked_or_forbidden", "error_code": ce.code, "message": str(ce)}
            return {"discovery_state": "unsupported", "error_code": ce.code, "message": str(ce)}
        if status_code in (401, 403):
            return {"discovery_state": "blocked_or_forbidden", "message": f"Site returned HTTP {status_code}."}
        if status_code != 200:
            return {"discovery_state": "unsupported", "message": f"Careers URL returned HTTP {status_code}."}
        direct = _detect_ats_from_string(html)

    if direct:
        conn_map = {
            "greenhouse": GreenhouseConnector(tp),
            "lever": LeverConnector(tp),
            "ashby": AshbyConnector(tp),
        }
        conn = conn_map[direct["source_type"]]
        try:
            res = conn.fetch_jobs(direct)
            cnt = len(res["items"])
            return {
                "discovery_state": "test_succeeded" if cnt > 0 else "test_empty",
                "source_type": direct["source_type"],
                "source_key": direct["source_key"],
                "region_or_instance": direct["region_or_instance"],
                "base_url": url,
                "sample_count": cnt,
                "sample_titles": [it["title"] for it in res["items"][:5]],
                "message": f"Detected {direct['source_type'].upper()} board '{direct['source_key']}' ({cnt} published posting(s)).",
            }
        except ConnectorError as ce:
            state = "blocked_or_forbidden" if ce.code == "forbidden" else "needs_user_input"
            return {
                "discovery_state": state,
                "source_type": direct["source_type"],
                "source_key": direct["source_key"],
                "region_or_instance": direct["region_or_instance"],
                "error_code": ce.code,
                "message": str(ce),
            }

    # Check if landing page directly embeds JSON-LD JobPosting records
    if html:
        jld = extract_jsonld_job_postings(html, base_url=url)
        if jld:
            host = urllib.parse.urlparse(url).netloc.lower()
            return {
                "discovery_state": "test_succeeded",
                "source_type": "jsonld",
                "source_key": host,
                "region_or_instance": "global",
                "base_url": url,
                "sample_count": len(jld),
                "sample_titles": [it["title"] for it in jld[:5]],
                "message": f"Detected {len(jld)} structured Schema.org JobPosting record(s) on {host}.",
            }

    return {
        "discovery_state": "unsupported",
        "base_url": url,
        "message": "No supported public Greenhouse, Lever, Ashby, or JSON-LD job feed detected on this page. You can still enter a board slug manually or import individual job URLs.",
    }
