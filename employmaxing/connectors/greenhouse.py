"""
employmaxing/connectors/greenhouse.py - Public Greenhouse Job Board API Connector.
Endpoint: GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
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


class GreenhouseConnector(JobSourceConnector):
    source_type = "greenhouse"

    def validate_config(self, config: dict) -> list[str]:
        errors = []
        token = (config.get("source_key") or config.get("board_token") or "").strip()
        if not token:
            errors.append("Greenhouse board_token (`source_key`) is required.")
        elif not re.match(r'^[A-Za-z0-9_\-]+$', token):
            errors.append(f"Invalid Greenhouse board_token format: '{token}'.")
        return errors

    def fetch_jobs(self, config: dict, cursor: dict | None = None) -> dict:
        errs = self.validate_config(config)
        if errs:
            raise ConnectorError("invalid_config", "; ".join(errs))

        token = (config.get("source_key") or config.get("board_token")).strip()
        url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
        status_code, hdrs, body = self.transport(url, {"Accept": "application/json"}, {"content": "true"})
        self._check_http_status(status_code, hdrs, url)

        try:
            payload = json.loads(body)
        except Exception as ex:
            raise ConnectorError("parse_error", f"Malformed JSON from Greenhouse board '{token}': {ex}") from ex

        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ConnectorError("parse_error", f"Greenhouse response for '{token}' missing 'jobs' array.")

        fetched_at = utc_now_iso()
        items = [self._normalize_item(token, j, fetched_at) for j in raw_jobs if isinstance(j, dict)]
        return {
            "items": items,
            "next_cursor": {"last_count": len(items), "checked_at": fetched_at},
            "request_count": 1,
        }

    def fetch_job(self, config: dict, external_job_id: str) -> dict | None:
        token = (config.get("source_key") or config.get("board_token") or "").strip()
        if not token or not external_job_id:
            return None
        url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{external_job_id}"
        status_code, hdrs, body = self.transport(url, {"Accept": "application/json"}, None)
        if status_code == 404:
            return None
        self._check_http_status(status_code, hdrs, url)
        try:
            j = json.loads(body)
        except Exception as ex:
            raise ConnectorError("parse_error", f"Malformed JSON for Greenhouse job {external_job_id}: {ex}") from ex
        return self._normalize_item(token, j, utc_now_iso())

    @staticmethod
    def _normalize_item(board_token: str, j: dict, fetched_at: str) -> dict:
        ext_id = str(j.get("id") or "").strip()
        loc_name = ((j.get("location") or {}).get("name") or "").strip()
        depts = [d.get("name", "") for d in (j.get("departments") or []) if isinstance(d, dict) and d.get("name")]
        offices = [o.get("name", "") for o in (j.get("offices") or []) if isinstance(o, dict) and o.get("name")]
        html_desc = j.get("content") or ""
        plain_desc = clean_html_to_text(html_desc)
        abs_url = (j.get("absolute_url") or "").strip()

        # Distinguish first_published from updated_at; never invent missing dates
        first_pub = (j.get("first_published") or "").strip()
        updated_at = (j.get("updated_at") or "").strip()

        loc_low = loc_name.lower()
        if "remote" in loc_low and "hybrid" not in loc_low:
            workplace = "remote"
        elif "hybrid" in loc_low:
            workplace = "hybrid"
        else:
            workplace = "unknown"

        locations = [{"raw": loc_name}] if loc_name else []
        for off in offices:
            if off and off != loc_name:
                locations.append({"raw": off})

        return {
            "source_type": "greenhouse",
            "source_key": board_token,
            "external_job_id": ext_id,
            "requisition_id": str(j.get("requisition_id") or j.get("internal_job_id") or ""),
            "title": (j.get("title") or "").strip(),
            "department": depts[0] if depts else "",
            "team": "",
            "location_text": loc_name,
            "locations": locations,
            "workplace_type": workplace,
            "employment_type": "unknown",
            "description_html": html_desc,
            "description_plain": plain_desc,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "",
            "salary_interval": "",
            "source_published_at": first_pub,
            "source_updated_at": updated_at,
            "application_deadline": "",
            "job_url": abs_url,
            "apply_url": abs_url,
            "raw_payload": j,
            "fetched_at": fetched_at,
        }
