"""
employmaxing/connectors/base.py - Canonical JobSourceConnector Contract & Error Classification.
Licensed under GNU GPL v3.0.
"""

from datetime import datetime, timezone
from typing import Callable

import requests
from bs4 import BeautifulSoup

from employmaxing.security import SSRFBlockedError, safe_http_get

# Transport signature: (url, headers, params) -> (status_code, response_headers_dict, text_body)
TransportFn = Callable[[str, dict | None, dict | None], tuple[int, dict, str]]


class ConnectorError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int | None = None, retry_after_seconds: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def clean_html_to_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
    return "\n".join(lines)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_safe_transport(url: str, headers: dict | None = None, params: dict | None = None) -> tuple[int, dict, str]:
    try:
        resp = safe_http_get(url, headers=headers, params=params)
        return resp.status_code, dict(resp.headers), resp.text
    except SSRFBlockedError as se:
        raise ConnectorError("ssrf_blocked", str(se)) from se
    except requests.exceptions.Timeout as te:
        raise ConnectorError("timeout", f"Timed out fetching {url}: {te}") from te
    except requests.exceptions.RequestException as re_err:
        raise ConnectorError("network_error", f"Network error fetching {url}: {re_err}") from re_err


class JobSourceConnector:
    source_type: str = "generic"

    def __init__(self, transport: TransportFn | None = None):
        self.transport: TransportFn = transport or default_safe_transport

    def validate_config(self, config: dict) -> list[str]:
        return []

    def _check_http_status(self, status_code: int, resp_headers: dict, url: str):
        if status_code == 200:
            return
        if status_code == 429:
            ra = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
            ra_sec = int(ra) if (ra and str(ra).isdigit()) else 300
            raise ConnectorError("rate_limit", f"HTTP 429 rate limited by {url}", status_code=429, retry_after_seconds=ra_sec)
        if status_code in (401, 403):
            raise ConnectorError("forbidden", f"HTTP {status_code} access denied by {url}", status_code=status_code)
        if status_code == 404:
            raise ConnectorError("not_found", f"HTTP 404 board/resource not found at {url}", status_code=404)
        if status_code >= 500:
            raise ConnectorError("server_error", f"HTTP {status_code} upstream error from {url}", status_code=status_code)
        raise ConnectorError("http_error", f"Unexpected HTTP {status_code} from {url}", status_code=status_code)

    def fetch_jobs(self, config: dict, cursor: dict | None = None) -> dict:
        """
        Return {"items": [canonical_envelope, ...], "next_cursor": {...}, "request_count": int}.
        """
        raise NotImplementedError

    def fetch_job(self, config: dict, external_job_id: str) -> dict | None:
        return None

    @staticmethod
    def classify_error(error: Exception) -> str:
        if isinstance(error, ConnectorError):
            return error.code
        if isinstance(error, SSRFBlockedError):
            return "ssrf_blocked"
        if isinstance(error, TimeoutError):
            return "timeout"
        return "unknown_error"
