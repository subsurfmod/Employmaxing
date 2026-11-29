"""
employmaxing/connectors/ashby.py - Public Ashby Job Postings API Connector.
Endpoint: GET https://api.ashbyhq.com/posting-api/job-board/{JOB_BOARD_NAME}?includeCompensation=true
Important: Uses `workplaceType` (`Remote`, `Hybrid`, `OnSite`) rather than assuming `isRemote: true` is fully remote,
and respects `isListed` by default.
Licensed under GNU GPL v3.0.
"""

import json
import re

from employmaxing.connectors.base import (
    ConnectorError,
    JobSourceConnector,
    clean_html_to_text,
    utc_now_iso,
)


class AshbyConnector(JobSourceConnector):
    source_type = "ashby"

    def validate_config(self, config: dict) -> list[str]:
        errors = []
        board = (config.get("source_key") or config.get("board_name") or "").strip()
        if not board:
            errors.append("Ashby `board_name` (`source_key`) is required.")
        elif not re.match(r'^[A-Za-z0-9_\-\.%]+$', board):
            errors.append(f"Invalid Ashby board_name: '{board}'.")
        return errors

    def fetch_jobs(self, config: dict, cursor: dict | None = None) -> dict:
        errs = self.validate_config(config)
        if errs:
            raise ConnectorError("invalid_config", "; ".join(errs))

        board = (config.get("source_key") or config.get("board_name")).strip()
        include_comp = bool(config.get("include_compensation", True))
        include_unlisted = bool(config.get("include_unlisted", False))
        url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
        params = {"includeCompensation": "true"} if include_comp else None

        status_code, hdrs, body = self.transport(url, {"Accept": "application/json"}, params)
        self._check_http_status(status_code, hdrs, url)

        try:
            payload = json.loads(body)
        except Exception as ex:
            raise ConnectorError("parse_error", f"Malformed JSON from Ashby board '{board}': {ex}") from ex

        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ConnectorError("parse_error", f"Ashby response for '{board}' missing 'jobs' array.")

        fetched_at = utc_now_iso()
        items = []
        for j in raw_jobs:
            if not isinstance(j, dict):
                continue
            # Respect `isListed` when present unless explicitly overridden
            if j.get("isListed") is False and not include_unlisted:
                continue
            items.append(self._normalize_item(board, j, fetched_at))

        return {
            "items": items,
            "next_cursor": {"last_count": len(items), "checked_at": fetched_at},
            "request_count": 1,
        }

    @staticmethod
    def _normalize_item(board: str, j: dict, fetched_at: str) -> dict:
        primary_loc = (j.get("location") or "").strip()
        locations = [{"raw": primary_loc, "primary": True}] if primary_loc else []
        for sec in (j.get("secondaryLocations") or []):
            if isinstance(sec, dict) and sec.get("location"):
                locations.append({"raw": str(sec["location"]).strip(), "primary": False})
            elif isinstance(sec, str) and sec.strip():
                locations.append({"raw": sec.strip(), "primary": False})

        # Ashby docs: `isRemote` can be true for Hybrid roles too — check `workplaceType` first!
        wp = (j.get("workplaceType") or "").strip().lower()
        if wp == "remote":
            workplace = "remote"
        elif wp == "hybrid":
            workplace = "hybrid"
        elif wp in {"onsite", "on-site"}:
            workplace = "onsite"
        elif j.get("isRemote") is True:
            workplace = "remote"
        else:
            workplace = "unknown"

        emp_raw = (j.get("employmentType") or "").lower()
        if "full" in emp_raw:
            emp_type = "full_time"
        elif "part" in emp_raw:
            emp_type = "part_time"
        elif "contract" in emp_raw:
            emp_type = "contract"
        elif "intern" in emp_raw:
            emp_type = "internship"
        else:
            emp_type = "unknown"

        comp = j.get("compensation") or {}
        s_min, s_max, s_cur, s_int = None, None, "", ""
        for comp_item in (comp.get("summaryComponents") or comp.get("compensationTierSummaryComponents") or []):
            if not isinstance(comp_item, dict):
                continue
            ctype = (comp_item.get("compensationType") or "").lower()
            if ctype in {"salary", "basesalary", ""}:
                if isinstance(comp_item.get("minValue"), (int, float)):
                    s_min = float(comp_item["minValue"])
                if isinstance(comp_item.get("maxValue"), (int, float)):
                    s_max = float(comp_item["maxValue"])
                s_cur = (comp_item.get("currencyCode") or "").strip()
                s_int = (comp_item.get("interval") or "").strip()
                if s_min is not None or s_max is not None:
                    break

        html_desc = j.get("descriptionHtml") or ""
        plain_desc = j.get("descriptionPlain") or clean_html_to_text(html_desc)
        job_url = (j.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{j.get('id', '')}").strip()
        apply_url = (j.get("applyUrl") or (job_url.rstrip("/") + "/application")).strip()

        return {
            "source_type": "ashby",
            "source_key": board,
            "external_job_id": str(j.get("id") or "").strip(),
            "requisition_id": str(j.get("jobRequisitionId") or ""),
            "title": (j.get("title") or "").strip(),
            "department": (j.get("department") or "").strip(),
            "team": (j.get("team") or "").strip(),
            "location_text": primary_loc,
            "locations": locations,
            "workplace_type": workplace,
            "employment_type": emp_type,
            "description_html": html_desc,
            "description_plain": plain_desc,
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "salary_interval": s_int,
            "source_published_at": (j.get("publishedAt") or "").strip(),
            "source_updated_at": (j.get("updatedAt") or "").strip(),
            "application_deadline": (j.get("applicationDeadline") or "").strip(),
            "job_url": job_url,
            "apply_url": apply_url,
            "raw_payload": j,
            "fetched_at": fetched_at,
        }
