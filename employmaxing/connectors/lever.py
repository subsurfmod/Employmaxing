"""
employmaxing/connectors/lever.py - Public Lever Postings API Connector (Global & EU Instances).
Endpoints:
  - Global: GET https://api.lever.co/v0/postings/{site}?mode=json
  - EU:     GET https://api.eu.lever.co/v0/postings/{site}?mode=json
Licensed under GNU GPL v3.0.
"""

import json
import re
from datetime import datetime, timezone

from employmaxing.connectors.base import (
    ConnectorError,
    JobSourceConnector,
    clean_html_to_text,
    utc_now_iso,
)


class LeverConnector(JobSourceConnector):
    source_type = "lever"

    def validate_config(self, config: dict) -> list[str]:
        errors = []
        site = (config.get("source_key") or config.get("site") or "").strip()
        if not site:
            errors.append("Lever company `site` (`source_key`) is required.")
        elif not re.match(r'^[A-Za-z0-9_\-\.]+$', site):
            errors.append(f"Invalid Lever site slug: '{site}'.")
        region = (config.get("region_or_instance") or "global").strip().lower()
        if region not in {"global", "eu"}:
            errors.append("Lever `region_or_instance` must be 'global' or 'eu'.")
        return errors

    @staticmethod
    def _api_host(config: dict) -> str:
        region = (config.get("region_or_instance") or "global").strip().lower()
        return "https://api.eu.lever.co" if region == "eu" else "https://api.lever.co"

    def fetch_jobs(self, config: dict, cursor: dict | None = None) -> dict:
        errs = self.validate_config(config)
        if errs:
            raise ConnectorError("invalid_config", "; ".join(errs))

        site = (config.get("source_key") or config.get("site")).strip()
        url = f"{self._api_host(config)}/v0/postings/{site}"
        status_code, hdrs, body = self.transport(url, {"Accept": "application/json"}, {"mode": "json"})
        self._check_http_status(status_code, hdrs, url)

        try:
            raw_list = json.loads(body)
        except Exception as ex:
            raise ConnectorError("parse_error", f"Malformed JSON from Lever '{site}': {ex}") from ex

        if not isinstance(raw_list, list):
            raise ConnectorError("parse_error", f"Lever response for '{site}' was not a JSON array.")

        fetched_at = utc_now_iso()
        region = (config.get("region_or_instance") or "global").strip().lower()
        items = [self._normalize_item(site, region, j, fetched_at) for j in raw_list if isinstance(j, dict)]
        return {
            "items": items,
            "next_cursor": {"last_count": len(items), "checked_at": fetched_at, "region": region},
            "request_count": 1,
        }

    def fetch_job(self, config: dict, external_job_id: str) -> dict | None:
        site = (config.get("source_key") or config.get("site") or "").strip()
        if not site or not external_job_id:
            return None
        url = f"{self._api_host(config)}/v0/postings/{site}/{external_job_id}"
        status_code, hdrs, body = self.transport(url, {"Accept": "application/json"}, None)
        if status_code == 404:
            return None
        self._check_http_status(status_code, hdrs, url)
        try:
            j = json.loads(body)
        except Exception as ex:
            raise ConnectorError("parse_error", f"Malformed JSON for Lever posting {external_job_id}: {ex}") from ex
        region = (config.get("region_or_instance") or "global").strip().lower()
        return self._normalize_item(site, region, j, utc_now_iso())

    @staticmethod
    def _normalize_item(site: str, region: str, j: dict, fetched_at: str) -> dict:
        cats = j.get("categories") or {}
        loc = (cats.get("location") or "").strip()
        all_locs = cats.get("allLocations") or ([loc] if loc else [])
        locations = [{"raw": str(x)} for x in all_locs if x]

        wp_raw = (j.get("workplaceType") or "").lower()
        if wp_raw in {"remote"}:
            workplace = "remote"
        elif wp_raw in {"hybrid"}:
            workplace = "hybrid"
        elif wp_raw in {"onsite", "on-site"}:
            workplace = "onsite"
        else:
            workplace = "remote" if "remote" in loc.lower() else "unknown"

        commitment = (cats.get("commitment") or "").lower()
        if "full" in commitment:
            emp_type = "full_time"
        elif "part" in commitment:
            emp_type = "part_time"
        elif "contract" in commitment or "freelance" in commitment:
            emp_type = "contract"
        elif "intern" in commitment:
            emp_type = "internship"
        else:
            emp_type = "unknown"

        created_ms = j.get("createdAt")
        pub_iso = ""
        if isinstance(created_ms, (int, float)) and created_ms > 0:
            pub_iso = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Treat missing compensation strictly as None, NEVER zero!
        sal = j.get("salaryRange") or {}
        s_min = float(sal["min"]) if isinstance(sal.get("min"), (int, float)) else None
        s_max = float(sal["max"]) if isinstance(sal.get("max"), (int, float)) else None
        s_cur = (sal.get("currency") or "").strip() if (s_min is not None or s_max is not None) else ""
        s_int = (sal.get("interval") or "").strip() if (s_min is not None or s_max is not None) else ""

        html_parts = [j.get("description") or ""]
        plain_parts = [j.get("descriptionPlain") or clean_html_to_text(j.get("description") or "")]
        for lst in (j.get("lists") or []):
            if isinstance(lst, dict):
                heading = (lst.get("text") or "").strip()
                content_html = lst.get("content") or ""
                html_parts.append(f"<h3>{heading}</h3><ul>{content_html}</ul>")
                plain_parts.append(f"\n## {heading}\n{clean_html_to_text(content_html)}")
        if j.get("additionalPlain"):
            plain_parts.append("\n" + str(j["additionalPlain"]))

        hosted_url = (j.get("hostedUrl") or "").strip()
        apply_url = (j.get("applyUrl") or hosted_url).strip()

        return {
            "source_type": "lever",
            "source_key": site,
            "region_or_instance": region,
            "external_job_id": str(j.get("id") or "").strip(),
            "requisition_id": "",
            "title": (j.get("text") or "").strip(),
            "department": (cats.get("department") or "").strip(),
            "team": (cats.get("team") or "").strip(),
            "location_text": loc,
            "locations": locations,
            "workplace_type": workplace,
            "employment_type": emp_type,
            "description_html": "\n".join(p for p in html_parts if p),
            "description_plain": "\n".join(p for p in plain_parts if p).strip(),
            "salary_min": s_min,
            "salary_max": s_max,
            "salary_currency": s_cur,
            "salary_interval": s_int,
            "source_published_at": pub_iso,
            "source_updated_at": "",
            "application_deadline": "",
            "job_url": hosted_url,
            "apply_url": apply_url,
            "raw_payload": j,
            "fetched_at": fetched_at,
        }
