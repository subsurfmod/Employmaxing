"""
employmaxing/connectors/jsonld.py - Schema.org `JobPosting` JSON-LD Extractor & Career Page Connector.
Handles:
  - Single JSON object, JSON array, and `@graph` containers
  - `@type` as string or list (`["JobPosting", ...]`)
  - Multiple `JobPosting` objects on one page
  - `hiringOrganization`, `jobLocation` (single or list), `jobLocationType`, `applicantLocationRequirements`
  - Structured `baseSalary` (`MonetaryAmount` / `QuantitativeValue`)
  - `datePosted`, `validThrough`, and relative URL resolution
Licensed under GNU GPL v3.0.
"""

import hashlib
import json
import urllib.parse
from bs4 import BeautifulSoup

from employmaxing.connectors.base import (
    ConnectorError,
    JobSourceConnector,
    clean_html_to_text,
    utc_now_iso,
)


def _is_job_posting_type(type_val) -> bool:
    if isinstance(type_val, str):
        return type_val.split("/")[-1].lower() == "jobposting"
    if isinstance(type_val, list):
        return any(isinstance(t, str) and t.split("/")[-1].lower() == "jobposting" for t in type_val)
    return False


def _collect_job_posting_nodes(node) -> list[dict]:
    found = []
    if isinstance(node, list):
        for item in node:
            found.extend(_collect_job_posting_nodes(item))
    elif isinstance(node, dict):
        if _is_job_posting_type(node.get("@type")):
            found.append(node)
        if "@graph" in node:
            found.extend(_collect_job_posting_nodes(node["@graph"]))
    return found


def _parse_locations(obj: dict) -> tuple[str, list[dict], str]:
    jl = obj.get("jobLocation")
    jl_list = jl if isinstance(jl, list) else ([jl] if jl else [])
    locations = []
    labels = []

    for item in jl_list:
        if not isinstance(item, dict):
            continue
        addr = item.get("address")
        if isinstance(addr, str) and addr.strip():
            locations.append({"raw": addr.strip()})
            labels.append(addr.strip())
        elif isinstance(addr, dict):
            city = (addr.get("addressLocality") or "").strip()
            region = (addr.get("addressRegion") or "").strip()
            country = addr.get("addressCountry")
            if isinstance(country, dict):
                country = country.get("name") or ""
            country = str(country or "").strip()
            parts = [x for x in (city, region, country) if x]
            label = ", ".join(parts)
            locations.append({"city": city or None, "region": region or None, "country": country or None, "raw": label})
            if label:
                labels.append(label)

    # Check TELECOMMUTE / applicantLocationRequirements
    jlt = str(obj.get("jobLocationType") or "").upper()
    alr = obj.get("applicantLocationRequirements")
    alr_list = alr if isinstance(alr, list) else ([alr] if alr else [])
    remote_scopes = []
    for req in alr_list:
        if isinstance(req, dict) and req.get("name"):
            remote_scopes.append(str(req["name"]).strip())
        elif isinstance(req, str) and req.strip():
            remote_scopes.append(req.strip())

    workplace = "remote" if "TELECOMMUTE" in jlt else "unknown"
    if workplace == "remote" and remote_scopes:
        for sc in remote_scopes:
            locations.append({"country": sc, "remote_scope": sc, "raw": f"Remote - {sc}"})
        if not labels:
            labels.append(f"Remote ({', '.join(remote_scopes)})")
    elif workplace == "remote" and not labels:
        labels.append("Remote")

    return "; ".join(labels), locations, workplace


def _parse_base_salary(obj: dict) -> tuple[float | None, float | None, str, str]:
    bs = obj.get("baseSalary")
    if not isinstance(bs, dict):
        return None, None, "", ""
    currency = str(bs.get("currency") or "").strip()
    val = bs.get("value")
    s_min, s_max, interval = None, None, ""
    if isinstance(val, (int, float)):
        s_min = s_max = float(val)
    elif isinstance(val, dict):
        if isinstance(val.get("minValue"), (int, float)):
            s_min = float(val["minValue"])
        if isinstance(val.get("maxValue"), (int, float)):
            s_max = float(val["maxValue"])
        if s_min is None and isinstance(val.get("value"), (int, float)):
            s_min = s_max = float(val["value"])
        interval = str(val.get("unitText") or "").strip().lower()
    return s_min, s_max, currency, interval


def extract_jsonld_job_postings(html: str, base_url: str = "", source_key: str = "") -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    nodes = []
    for script in soup.find_all("script", attrs={"type": lambda v: v and "ld+json" in v.lower()}):
        raw_txt = (script.string or script.get_text() or "").strip()
        if not raw_txt:
            continue
        try:
            parsed = json.loads(raw_txt)
        except Exception:
            continue
        nodes.extend(_collect_job_posting_nodes(parsed))

    fetched_at = utc_now_iso()
    envelopes = []
    for obj in nodes:
        title = str(obj.get("title") or obj.get("name") or "").strip()
        org = obj.get("hiringOrganization")
        company = ""
        if isinstance(org, dict):
            company = str(org.get("name") or "").strip()
        elif isinstance(org, str):
            company = org.strip()

        raw_url = str(obj.get("url") or obj.get("directApplyUrl") or "").strip()
        job_url = urllib.parse.urljoin(base_url, raw_url) if (base_url and raw_url) else (raw_url or base_url)

        ident = obj.get("identifier")
        req_id = ""
        if isinstance(ident, dict):
            req_id = str(ident.get("value") or "").strip()
        elif isinstance(ident, (str, int)):
            req_id = str(ident).strip()

        ext_id = req_id or (
            hashlib.sha256(f"{job_url}|{title}".encode("utf-8")).hexdigest()[:16]
        )

        loc_text, locations, workplace = _parse_locations(obj)
        s_min, s_max, s_cur, s_int = _parse_base_salary(obj)

        emp_raw = obj.get("employmentType")
        if isinstance(emp_raw, list):
            emp_raw = ",".join(str(x) for x in emp_raw)
        emp_low = str(emp_raw or "").lower()
        if "full" in emp_low:
            emp_type = "full_time"
        elif "part" in emp_low:
            emp_type = "part_time"
        elif "contract" in emp_low or "temp" in emp_low:
            emp_type = "contract"
        elif "intern" in emp_low:
            emp_type = "internship"
        else:
            emp_type = "unknown"

        desc_html = str(obj.get("description") or "")
        desc_plain = clean_html_to_text(desc_html)

        envelopes.append({
            "source_type": "jsonld",
            "source_key": source_key or urllib.parse.urlparse(base_url).netloc.lower(),
            "external_job_id": ext_id,
            "requisition_id": req_id,
            "company_name": company,
            "title": title,
            "department": str(obj.get("industry") or "").strip() if isinstance(obj.get("industry"), str) else "",
            "team": "",
            "location_text": loc_text,
            "locations": locations,
            "workplace_type": workplace,
            "employment_type": emp_type,
            "description_html": desc_html,
            "description_plain": desc_plain,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "salary_interval": s_int,
            "source_published_at": str(obj.get("datePosted") or "").strip(),
            "source_updated_at": "",
            "application_deadline": str(obj.get("validThrough") or "").strip(),
            "job_url": job_url,
            "apply_url": job_url,
            "raw_payload": obj,
            "fetched_at": fetched_at,
        })
    return envelopes


class JsonLdJobPostingConnector(JobSourceConnector):
    source_type = "jsonld"

    def validate_config(self, config: dict) -> list[str]:
        url = (config.get("base_url") or config.get("careers_url") or "").strip()
        if not url.startswith("http"):
            return ["A valid `base_url` (employer careers page URL) is required for JSON-LD discovery."]
        return []

    def fetch_jobs(self, config: dict, cursor: dict | None = None) -> dict:
        errs = self.validate_config(config)
        if errs:
            raise ConnectorError("invalid_config", "; ".join(errs))

        url = (config.get("base_url") or config.get("careers_url")).strip()
        skey = (config.get("source_key") or urllib.parse.urlparse(url).netloc.lower()).strip()
        status_code, hdrs, html = self.transport(url, {"Accept": "text/html,application/xhtml+xml"}, None)
        self._check_http_status(status_code, hdrs, url)

        items = extract_jsonld_job_postings(html, base_url=url, source_key=skey)
        fetched_at = utc_now_iso()
        return {
            "items": items,
            "next_cursor": {"last_count": len(items), "checked_at": fetched_at},
            "request_count": 1,
        }
