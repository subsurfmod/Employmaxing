#!/usr/bin/env python3
"""
security.py - SSRF-Safe External HTTP Fetching & Local Loopback API Hardening for Employmaxing V2.
- Blocks loopback, private, link-local (cloud metadata), multicast, and reserved IP ranges.
- Validates every redirect hop individually before following.
- Enforces strict connect/read timeouts and maximum response payload size.
Licensed under GNU GPL v3.0.
"""

import ipaddress
import socket
import urllib.parse
import requests

DEFAULT_UA = "Employmaxing/2.0 (+https://github.com/subsurfmod/Employmaxing)"


class SSRFBlockedError(ValueError):
    """Raised when an external URL resolves to a non-public IP or disallowed scheme."""


def _is_public_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return addr.is_global


def validate_safe_external_url(url: str, allow_http: bool = False) -> str:
    """
    Validate that `url` uses an allowed scheme, contains no embedded credentials,
    and resolves exclusively to globally routable IP addresses.
    """
    raw = (url or "").strip()
    if not raw:
        raise SSRFBlockedError("URL cannot be empty.")

    parsed = urllib.parse.urlparse(raw)
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if parsed.scheme.lower() not in allowed_schemes:
        raise SSRFBlockedError(f"Disallowed URL scheme '{parsed.scheme}'. Use https://.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("URLs containing embedded credentials are not permitted.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".local") or host.endswith(".internal"):
        raise SSRFBlockedError(f"Blocked internal/local hostname: '{host}'.")

    # Literal IP check first
    try:
        if not _is_public_ip(host):
            raise SSRFBlockedError(f"Blocked non-public IP address: {host}")
        return raw
    except ValueError as ve:
        if isinstance(ve, SSRFBlockedError):
            raise

    # Resolve DNS records and verify EVERY returned A/AAAA address is globally routable
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as ge:
        raise ValueError(f"Could not resolve hostname '{host}': {ge}") from ge

    if not infos:
        raise SSRFBlockedError(f"No IP addresses resolved for '{host}'.")

    for family, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if not _is_public_ip(ip_str):
            raise SSRFBlockedError(f"Hostname '{host}' resolved to blocked non-public IP {ip_str}.")

    return raw


def safe_http_get(
    url: str,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: tuple[float, float] = (6.0, 14.0),
    max_bytes: int = 5 * 1024 * 1024,
    max_redirects: int = 5,
    allow_http: bool = False,
) -> requests.Response:
    """
    Perform an SSRF-safe GET request that validates DNS on the initial URL and on every redirect,
    refuses to forward credentials across redirects, and caps response body size.
    """
    current_url = url
    if params:
        parsed = urllib.parse.urlparse(current_url)
        q = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        for k, v in params.items():
            if v is not None:
                q.append((str(k), str(v)))
        current_url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(q)))

    req_headers = {"User-Agent": DEFAULT_UA, **(headers or {})}
    # Strip any accidental cookie/authorization headers on arbitrary fetches unless caller explicitly set them for same-host
    for hop in range(max_redirects + 1):
        validate_safe_external_url(current_url, allow_http=allow_http)
        resp = requests.get(
            current_url,
            headers=req_headers,
            timeout=timeout,
            allow_redirects=False,
            stream=True,
        )
        if resp.status_code in {301, 302, 303, 307, 308}:
            loc = resp.headers.get("Location", "")
            resp.close()
            if not loc:
                raise SSRFBlockedError("Redirect response missing Location header.")
            if hop >= max_redirects:
                raise SSRFBlockedError(f"Exceeded maximum redirect limit ({max_redirects}).")
            current_url = urllib.parse.urljoin(current_url, loc)
            # Never carry Authorization or Cookie across redirects
            req_headers.pop("Authorization", None)
            req_headers.pop("Cookie", None)
            continue

        chunks = []
        total = 0
        try:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    resp.close()
                    raise ValueError(f"Response from {current_url} exceeded {max_bytes} byte safety limit.")
                chunks.append(chunk)
        finally:
            resp.close()

        resp._content = b"".join(chunks)
        return resp

    raise SSRFBlockedError("Redirect resolution terminated unexpectedly.")


def is_trusted_local_host(host_header: str) -> bool:
    """Ensure local server requests target loopback Host headers (blocks DNS rebinding)."""
    if not host_header:
        return True
    host_only = host_header.strip().lower()
    if host_only.startswith("["):
        host_only = host_only.split("]")[0] + "]"
    else:
        host_only = host_only.split(":")[0]
    return host_only in {"127.0.0.1", "localhost", "[::1]"}


def is_trusted_origin(origin_header: str) -> bool:
    """Allow empty Origin (same-origin / CLI) or local loopback / companion extension origins."""
    if not origin_header:
        return True
    orig = origin_header.strip().lower()
    return orig.startswith((
        "http://127.0.0.1",
        "http://localhost",
        "http://[::1]",
        "moz-extension://",
        "chrome-extension://",
    ))
