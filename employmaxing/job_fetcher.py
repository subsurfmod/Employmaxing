#!/usr/bin/env python3
"""
job_fetcher.py - Individual Job Posting URL Importer (Employmaxing V2).
- Hardened with SSRF-safe `safe_http_get` (blocks loopback, private, link-local, and metadata IPs).
- Uses Greenhouse/Lever individual public APIs when applicable, then enhanced Schema.org `JobPosting`
  JSON-LD extraction (`extract_jsonld_job_postings`), with clean HTML fallback.
Licensed under GNU GPL v3.0.
"""

import re
import urllib.parse
from bs4 import BeautifulSoup

from employmaxing.connectors.base import clean_html_to_text
from employmaxing.connectors.jsonld import extract_jsonld_job_postings
from employmaxing.form_filler import detect_ats
from employmaxing.security import safe_http_get

UA = "Employmaxing-JobFetcher/2.0 (+https://github.com/subsurfmod/Employmaxing)"


def _extract_salary(text: str) -> str:
    m = re.search(r'\$\s?\d{2,3}(?:,\d{3}|[kK])\s*(?:-|–|—|to)\s*\$\s?\d{2,3}(?:,\d{3}|[kK])', text)
    return m.group(0) if m else ""


def _try_greenhouse_api(url: str) -> dict | None:
    m = re.search(r'(?:boards|job-boards)\.greenhouse\.io/([^/\?]+)/jobs/(\d+)', url, re.I)
    if not m:
        return None
    board, job_id = m.group(1), m.group(2)
    r = safe_http_get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}", headers={"User-Agent": UA})
    if r.status_code != 200:
        return None
    data = r.json()
    desc = clean_html_to_text(data.get("content", ""))
    title = (data.get("title") or "").strip()
    loc = ((data.get("location") or {}).get("name") or "").strip()
    company = board.replace("-", " ").title()
    return {
        "company": company,
        "role": title,
        "location": loc,
        "ats_type": "greenhouse",
        "source_published_at": data.get("first_published") or "",
        "external_job_id": str(data.get("id") or job_id),
        "salary_band": _extract_salary(desc),
        "posting_text": f"# {title} - {company}\nLocation: {loc}\nURL: {url}\n\n{desc}",
    }


def _try_lever_api(url: str) -> dict | None:
    m = re.search(r'jobs\.(eu\.)?lever\.co/([^/\?]+)/([a-f0-9\-]{8,})', url, re.I)
    if not m:
        return None
    is_eu, company_slug, job_id = bool(m.group(1)), m.group(2), m.group(3)
    host = "https://api.eu.lever.co" if is_eu else "https://api.lever.co"
    r = safe_http_get(f"{host}/v0/postings/{company_slug}/{job_id}", headers={"User-Agent": UA})
    if r.status_code != 200:
        return None
    data = r.json()
    title = (data.get("text") or "").strip()
    cats = data.get("categories") or {}
    loc = cats.get("location", "")
    parts = [data.get("descriptionPlain") or clean_html_to_text(data.get("description", ""))]
    for lst in data.get("lists", []):
        parts.append(f"\n## {lst.get('text', '')}\n" + clean_html_to_text(lst.get("content", "")))
    if data.get("additionalPlain"):
        parts.append("\n" + data["additionalPlain"])
    body = "\n".join(p for p in parts if p).strip()
    company = company_slug.replace("-", " ").title()
    return {
        "company": company,
        "role": title,
        "location": loc,
        "ats_type": "lever",
        "external_job_id": str(data.get("id") or job_id),
        "salary_band": _extract_salary(body),
        "posting_text": f"# {title} - {company}\nLocation: {loc}\nURL: {url}\n\n{body}",
    }


def fetch_job_from_url(url: str) -> dict:
    """SSRF-safe metadata + description extractor for an individual job posting URL."""
    url = (url or "").strip()
    if not url.startswith("http"):
        raise ValueError("Please provide a valid https:// job posting URL.")

    ats = detect_ats(url)

    try:
        if ats == "greenhouse":
            gh = _try_greenhouse_api(url)
            if gh:
                return gh
        elif ats == "lever":
            lv = _try_lever_api(url)
            if lv:
                return lv
    except Exception:
        pass

    resp = safe_http_get(url, headers={"User-Agent": UA})
    resp.raise_for_status()

    # Use V2 full JSON-LD extractor (`@graph`, arrays, list `@type`, `baseSalary`, `TELECOMMUTE`, etc.)
    jld_items = extract_jsonld_job_postings(resp.text, base_url=url)
    if jld_items:
        item = jld_items[0]
        company = item.get("company_name") or ""
        role = item.get("title") or ""
        location = item.get("location_text") or ""
        body_text = item.get("description_plain") or ""
        sal_band = _extract_salary(body_text)
        if not sal_band and (item.get("salary_min") or item.get("salary_max")):
            cur = item.get("salary_currency") or ""
            sal_band = f"{cur} {item.get('salary_min') or ''} - {item.get('salary_max') or ''}".strip(" -")
        if role and body_text:
            return {
                "company": company or "Company",
                "role": role,
                "location": location,
                "ats_type": ats,
                "source_published_at": item.get("source_published_at") or "",
                "external_job_id": item.get("external_job_id") or "",
                "salary_band": sal_band,
                "posting_text": f"# {role} - {company or 'Company'}\nLocation: {location}\nURL: {url}\n\n{body_text}",
            }

    soup = BeautifulSoup(resp.text, "html.parser")
    company, role, location = "", "", ""
    page_title = (soup.title.string or "").strip() if soup.title else ""
    if " at " in page_title:
        r_p, c_p = page_title.split(" at ", 1)
        role = r_p.strip()
        company = c_p.split("|")[0].split("-")[0].strip()
    elif " - " in page_title:
        parts = [p.strip() for p in page_title.split(" - ")]
        role = parts[0]
        if len(parts) > 1:
            company = parts[-1]
    elif " @ " in page_title:
        r_p, c_p = page_title.split(" @ ", 1)
        role = r_p.strip()
        company = c_p.strip()

    if not company:
        parsed = urllib.parse.urlparse(url)
        path_parts = [p for p in parsed.path.split("/") if p]
        if ats in {"ashby", "greenhouse", "lever"} and path_parts:
            company = path_parts[0].replace("-", " ").title()
        else:
            host = parsed.netloc.replace("www.", "").split(".")[0]
            company = host.title()

    main_el = soup.find("main") or soup.find("article") or soup.body
    body_text = clean_html_to_text(str(main_el))[:12000] if main_el else ""

    return {
        "company": company or "Company",
        "role": role or "Open Role",
        "location": location,
        "ats_type": ats,
        "salary_band": _extract_salary(body_text),
        "posting_text": f"# {role or 'Open Role'} - {company or 'Company'}\nLocation: {location}\nURL: {url}\n\n{body_text}",
    }
