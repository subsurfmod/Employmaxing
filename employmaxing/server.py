#!/usr/bin/env python3
"""
server.py - Local Loopback (127.0.0.1) REST API & Neo-Brutalist Decision Centre Server for Employmaxing V2.
Thin HTTP routing layer delegating to V2 Services:
  - SourceRegistryService, MatchingService, ApplicationPreparationService, DiscoveryWorker/Queue, Analytics
  - Versioned Fact Provenance & Usage-Scoped Consent (`unknown` preserved as first-class state!)
  - Loopback `Host` / `Origin` validation & SSRF-hardened external fetching
Licensed under GNU GPL v3.0.
"""

import argparse
import base64
import json
import mimetypes
import re
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"
SHARED_SCRIPTS = BASE_DIR / "shared" / "scripts"
for p in (str(BASE_DIR), str(SHARED_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from employmaxing.build_xpi import OUT_XPI, build_xpi
from employmaxing.connectors.base import TransportFn
from employmaxing.enricher import (
    compile_master_profile,
    enrich_from_github,
    enrich_from_website,
    ingest_linkedin,
    ingest_resume,
)
from employmaxing.form_filler import (
    build_transparent_form_plan,
    ensure_cdp_browser,
    execute_cdp_fill,
    find_interactive_browser,
    generate_universal_autofill_js,
    normalize_url,
    record_submission_receipt,
)
from employmaxing.job_fetcher import fetch_job_from_url
from employmaxing.mail_oauth import (
    complete_oauth_callback,
    disconnect_mail_provider,
    get_public_mail_status,
    save_single_provider_config,
    start_oauth_flow,
)
from employmaxing.mailbox import (
    ingest_bridge_inbox_messages,
    queue_outbound_email,
    scan_inbox,
    send_approved_emails,
)
from employmaxing.scheduler import BackgroundAutomation
from employmaxing.security import is_trusted_local_host, is_trusted_origin
from employmaxing.services.analytics import build_career_analytics
from employmaxing.services.application_prep import ApplicationPreparationService
from employmaxing.services.deduplication import canonicalize_job_url, compute_content_hash, detect_seniority, normalize_title
from employmaxing.services.matching import MatchingService
from employmaxing.services.portfolio import match_portfolio_for_job
from employmaxing.services.source_registry import SourceRegistryService
from employmaxing.services.verification import verify_job_against_source
from employmaxing.store import EmploymaxingStore
from employmaxing.thunderbird import (
    discover_thunderbird,
    install_addon_into_profile,
    record_bridge_heartbeat,
)
from employmaxing.workers.task_queue import cancel_task, enqueue_task, get_task, list_tasks
from employmaxing.workers.runner import (
    DiscoveryWorker,
    get_discovery_control,
    get_worker_status,
    set_discovery_paused,
)
from export_document import export_docx, markdown_to_html, render_pdf_with_chrome
from linkedin_audit import audit_linkedin_vs_resume, load_linkedin_data, render_markdown_report
from optimizer import audit_job_posting, audit_resume, find_emails, generate_ats_dorks


def _safe_filename(name: str, default: str) -> str:
    base = Path(name or default).name
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', base).strip("._")
    return cleaned or default


def _build_onboarding_status(store: EmploymaxingStore) -> dict:
    """
    Build onboarding status WITHOUT inventing country, work authorisation, or sponsorship defaults!
    Unanswered values remain `""` or `"unknown"` until explicitly provided by the candidate.
    """
    state_file = store.data_dir / "onboarding-state.json"
    saved = {}
    if state_file.exists():
        try:
            saved = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            saved = {}

    facts = store.list_facts()
    approved = [f for f in facts if f["consent_status"] == "approved"]
    fact_map = {f["fact_key"].lower(): f["fact_value"] for f in facts}
    mail_status = get_public_mail_status(store)

    defaults = {
        "full_name": saved.get("full_name") or fact_map.get("name", ""),
        "email": saved.get("email") or fact_map.get("email", ""),
        "phone": saved.get("phone") or fact_map.get("phone", ""),
        "city": saved.get("city") or fact_map.get("city") or fact_map.get("github_location", ""),
        "country": saved.get("country") or fact_map.get("country", ""),
        "linkedin": saved.get("linkedin") or fact_map.get("linkedin") or fact_map.get("linkedin_url", ""),
        "github": saved.get("github") or fact_map.get("github", ""),
        "website": saved.get("website") or fact_map.get("github_website") or next((v for k, v in fact_map.items() if k.startswith("website:")), ""),
        "target_roles": saved.get("target_roles") or fact_map.get("target_roles", ""),
        "location_pref": saved.get("location_pref") or fact_map.get("location_pref", ""),
        "min_salary": saved.get("min_salary") or fact_map.get("min_salary", ""),
        "salary_currency": saved.get("salary_currency", ""),
        "dealbreakers": saved.get("dealbreakers") or fact_map.get("dealbreakers", ""),
        "work_auth": saved.get("work_auth") or fact_map.get("work_authorization") or "unknown",
        "sponsorship": saved.get("sponsorship") or fact_map.get("requires_sponsorship") or "unknown",
        "notice_period": saved.get("notice_period") or fact_map.get("notice_period", ""),
        "eeo_default": saved.get("eeo_default") or fact_map.get("eeo_default") or "Decline to self-identify",
    }

    has_resume = (store.data_dir / "resume" / "resume.md").exists()
    completed = bool(saved.get("completed")) or (len(approved) >= 3 and (store.data_dir / "preferences.json").exists())
    return {
        "completed": completed,
        "has_resume": has_resume,
        "facts_total": len(facts),
        "facts_approved": len(approved),
        "mail_connected": mail_status["configured"],
        "mail_provider": mail_status.get("provider", ""),
        "defaults": defaults,
    }


def make_handler(
    store: EmploymaxingStore,
    automation: BackgroundAutomation | None = None,
    transport: TransportFn | None = None,
):
    auto = automation or BackgroundAutomation(store)
    registry = SourceRegistryService(store, transport=transport)
    matcher = MatchingService(store)
    app_prep = ApplicationPreparationService(store)

    class EmploymaxingHandler(BaseHTTPRequestHandler):
        server_version = "EmploymaxingLocal/2.0"

        def _cors_origin(self) -> str:
            origin = (self.headers.get("Origin") or "").strip()
            if origin.startswith(("moz-extension://", "chrome-extension://", "http://127.0.0.1", "http://localhost")):
                return origin
            return ""

        def _write_cors_headers(self):
            origin = self._cors_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Employmaxing-Bridge")
                self.send_header("Vary", "Origin")

        def _check_request_security(self, state_changing: bool = False) -> bool:
            if not is_trusted_local_host(self.headers.get("Host", "")):
                self._send_json({"error": "Untrusted Host header"}, 403)
                return False
            if state_changing and not is_trusted_origin(self.headers.get("Origin", "")):
                self._send_json({"error": "Untrusted Origin header"}, 403)
                return False
            return True

        def do_OPTIONS(self):
            self.send_response(204)
            self._write_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _base_url(self) -> str:
            _, port = self.server.server_address[:2]
            return f"http://127.0.0.1:{port}"

        def _send_json(self, payload: dict | list, status: int = 200):
            raw = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self._write_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str, status: int = 200):
            raw = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _send_file(self, path: Path):
            if not path.exists() or not path.is_file():
                self._send_json({"error": "File not found"}, 404)
                return
            mime, _ = mimetypes.guess_type(str(path))
            raw = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if path.suffix.lower() == ".html":
                self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            if length > 25 * 1024 * 1024:
                raise ValueError("Payload exceeds 25 MB upload limit.")
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            return json.loads(body) if body.strip() else {}

        def log_message(self, format, *args):
            sys.stderr.write(f"[employmaxing-web] {self.address_string()} - {format % args}\n")

        def do_GET(self):
            if not self._check_request_security(state_changing=False):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            # ---- OAuth2 Callback Route ----
            m_cb = re.match(r'^/api/oauth/(google|microsoft|yahoo)/callback$', path)
            if m_cb:
                provider = m_cb.group(1)
                err = qs.get("error", [""])[0]
                if err:
                    desc = qs.get("error_description", [err])[0]
                    return self._send_html(
                        f"<!doctype html><html><body style='font-family:monospace;background:#F4EFE6;padding:40px;'>"
                        f"<div style='border:4px solid #111;background:#FF4D4D;color:#fff;padding:24px;box-shadow:6px 6px 0 #111;'>"
                        f"<h1>OAUTH SIGN-IN FAILED ({provider.upper()})</h1><p>{desc}</p>"
                        f"<a href='/' style='display:inline-block;margin-top:16px;padding:10px 16px;background:#111;color:#C8FF2E;text-decoration:none;font-weight:900;'>RETURN TO EMPLOYMAXING</a>"
                        f"</div></body></html>",
                        status=400,
                    )
                code = qs.get("code", [""])[0]
                state = qs.get("state", [""])[0]
                try:
                    res = complete_oauth_callback(store, provider, code, state)
                    return self._send_html(
                        f"<!doctype html><html><body style='font-family:monospace;background:#F4EFE6;padding:40px;'>"
                        f"<div style='border:4px solid #111;background:#C8FF2E;color:#111;padding:24px;box-shadow:6px 6px 0 #111;'>"
                        f"<h1>CONNECTED: {provider.upper()} ({res['email']})</h1>"
                        f"<p>OAuth2 tokens stored locally in ~/.employmaxing/mail-config.json (chmod 600).</p>"
                        f"<script>if(window.opener){{window.opener.postMessage({{type:'employmaxing_oauth_ok',provider:'{provider}',email:'{res['email']}'}},'*');setTimeout(()=>window.close(),900);}}else{{setTimeout(()=>location.href='/?oauth=ok&provider={provider}',1100);}}</script>"
                        f"<a href='/?oauth=ok&provider={provider}' style='display:inline-block;margin-top:12px;padding:10px 16px;background:#111;color:#C8FF2E;text-decoration:none;font-weight:900;'>BACK TO DASHBOARD</a>"
                        f"</div></body></html>"
                    )
                except Exception as ex:
                    return self._send_html(
                        f"<!doctype html><html><body style='font-family:monospace;background:#F4EFE6;padding:40px;'>"
                        f"<div style='border:4px solid #111;background:#FF4D4D;color:#fff;padding:24px;box-shadow:6px 6px 0 #111;'>"
                        f"<h1>TOKEN EXCHANGE ERROR</h1><p>{ex}</p>"
                        f"<a href='/' style='display:inline-block;margin-top:16px;padding:10px 16px;background:#111;color:#C8FF2E;text-decoration:none;font-weight:900;'>RETURN TO DASHBOARD</a>"
                        f"</div></body></html>",
                        status=500,
                    )

            # ---- Health, Worker & Integrations Transparency ----
            if path == "/api/health":
                return self._send_json({
                    "status": "ok",
                    "version": "2.0.0",
                    "schema_version": store.get_schema_version(),
                    "ui_installed": (WEB_DIR / "index.html").exists(),
                    "data_dir": str(store.data_dir),
                    "worker": get_worker_status(store),
                })

            if path == "/api/worker/status":
                return self._send_json(get_worker_status(store))

            if path == "/api/tasks":
                st = qs.get("status", [None])[0]
                return self._send_json({"tasks": list_tasks(store, status=st)})

            m_tid = re.match(r'^/api/tasks/([^/]+)$', path)
            if m_tid:
                t = get_task(store, urllib.parse.unquote(m_tid.group(1)))
                return self._send_json(t, 200) if t else self._send_json({"error": "Task not found"}, 404)

            if path == "/api/integrations":
                mail_st = get_public_mail_status(store)
                sources = store.list_job_sources(enabled_only=True)
                return self._send_json({
                    "local_storage": str(store.data_dir),
                    "network_disclosures": [
                        {"integration": "Job Discovery Connectors", "active": len(sources) > 0, "data_sent": "HTTP GET requests to configured public Greenhouse/Lever/Ashby/Employer job boards (zero personal candidate data sent)."},
                        {"integration": f"Mail Provider ({mail_st.get('provider') or 'none'})", "active": bool(mail_st.get("configured")), "data_sent": "Reads recruiter replies from your inbox; sends ONLY outbound messages you explicitly approve."},
                        {"integration": "ATS Browser Form Fill", "active": True, "data_sent": "Enters ONLY approved `form_fill` facts into the employer's application page in your local browser; never clicks Submit."},
                    ],
                })

            # ---- Employers, Sources & Discovery ----
            if path == "/api/employers":
                return self._send_json({"employers": store.list_employers()})

            m_emp = re.match(r'^/api/employers/([^/]+)$', path)
            if m_emp:
                emp = store.get_employer(urllib.parse.unquote(m_emp.group(1)))
                return self._send_json(emp, 200) if emp else self._send_json({"error": "Employer not found"}, 404)

            if path == "/api/sources":
                return self._send_json({"sources": store.list_job_sources()})

            m_src = re.match(r'^/api/sources/([^/]+)$', path)
            if m_src:
                src = store.get_job_source(urllib.parse.unquote(m_src.group(1)))
                return self._send_json(src, 200) if src else self._send_json({"error": "Source not found"}, 404)

            m_sruns = re.match(r'^/api/sources/([^/]+)/runs$', path)
            if m_sruns:
                sid = urllib.parse.unquote(m_sruns.group(1))
                return self._send_json({"runs": store.list_source_runs(source_id=sid)})

            if path == "/api/discovery/runs":
                return self._send_json({"runs": store.list_source_runs()})

            if path == "/api/discovery/status":
                return self._send_json({
                    "worker": get_worker_status(store),
                    "control": get_discovery_control(store),
                    "sources": store.list_job_sources(),
                    "recent_runs": store.list_source_runs(limit=15),
                })

            # ---- Onboarding, Dashboard, Analytics, Facts & Portfolio ----
            if path == "/api/onboarding/status":
                return self._send_json(_build_onboarding_status(store))

            if path == "/api/dashboard":
                dash = store.get_dashboard_summary()
                dash["worker"] = get_worker_status(store)
                return self._send_json(dash)

            if path == "/api/analytics":
                return self._send_json(build_career_analytics(store))

            if path == "/api/facts":
                status = qs.get("status", [None])[0]
                cat = qs.get("category", [None])[0]
                scope = qs.get("scope", [None])[0]
                return self._send_json({"facts": store.list_facts(consent_status=status, category=cat, usage_scope=scope)})

            m_fver = re.match(r'^/api/facts/(\d+)/versions$', path)
            if m_fver:
                return self._send_json({"versions": store.list_fact_versions(int(m_fver.group(1)))})

            if path == "/api/portfolio":
                return self._send_json({"items": store.list_portfolio_items()})

            if path == "/api/profile":
                mp = store.data_dir / "master-profile.json"
                if not mp.exists():
                    compile_master_profile(store)
                master = json.loads(mp.read_text(encoding="utf-8"))
                li_fix = store.data_dir / "linkedin-fixes.md"
                master["linkedin_audit_md"] = li_fix.read_text(encoding="utf-8") if li_fix.exists() else ""
                master["preferences"] = store.load_preferences_json()
                master["portfolio"] = store.list_portfolio_items()
                return self._send_json(master)

            # ---- Jobs, Matching & Applications ----
            if path == "/api/jobs":
                stage = qs.get("stage", [None])[0]
                tier = qs.get("tier", [None])[0]
                elig = qs.get("eligibility", [None])[0]
                active_st = qs.get("active_status", [None])[0]
                wp = qs.get("workplace_type", [None])[0]
                src_t = qs.get("source_type", [None])[0]
                jobs = store.list_jobs(stage=stage)
                if tier:
                    jobs = [j for j in jobs if j.get("fit_tier") == tier]
                if elig:
                    jobs = [j for j in jobs if j.get("eligibility_status") == elig]
                if active_st:
                    jobs = [j for j in jobs if j.get("active_status") == active_st]
                if wp:
                    jobs = [j for j in jobs if j.get("workplace_type") == wp]
                if src_t:
                    jobs = [j for j in jobs if j.get("source_type") == src_t]
                return self._send_json({"jobs": jobs})

            m_jhist = re.match(r'^/api/jobs/([^/]+)/match-history$', path)
            if m_jhist:
                jid = urllib.parse.unquote(m_jhist.group(1))
                return self._send_json({"history": store.list_match_history(jid)})

            m_art = re.match(r'^/api/jobs/([^/]+)/artifacts$', path)
            if m_art:
                job_id = urllib.parse.unquote(m_art.group(1))
                job = store.get_job(job_id)
                if not job:
                    return self._send_json({"error": "Job not found"}, 404)
                jdir = Path(job.get("folder_path") or (store.data_dir / "jobs" / job_id))
                artifacts = {}
                for fn in ("posting.md", "resume.md", "cover-letter.md", "outreach.md", "interview-prep.md", "form-plan.md", "applied.md", "negotiation.md", "provenance.json"):
                    fp = jdir / fn
                    if fp.exists():
                        artifacts[fn] = fp.read_text(encoding="utf-8", errors="replace")
                downloads = []
                for fn in ("resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"):
                    fp = jdir / fn
                    if fp.exists():
                        downloads.append({"name": fn, "url": f"/api/files/jobs/{job_id}/{fn}"})
                res_audit = None
                if (jdir / "resume.md").exists():
                    res_audit = audit_resume(
                        jdir / "resume.md",
                        (jdir / "posting.md") if (jdir / "posting.md").exists() else None,
                        approved_facts=store.list_facts(consent_status="approved", usage_scope="resume"),
                    )
                return self._send_json({
                    "job": job,
                    "assessment": store.get_latest_match_assessment(job_id),
                    "application": store.get_application(job_id),
                    "portfolio_matches": match_portfolio_for_job(store, job),
                    "observations": store.list_job_observations(job_id)[:10],
                    "versions": store.list_job_versions(job_id),
                    "artifacts": artifacts,
                    "downloads": downloads,
                    "resume_audit": res_audit,
                })

            m_jdetail = re.match(r'^/api/jobs/([^/]+)$', path)
            if m_jdetail:
                jid = urllib.parse.unquote(m_jdetail.group(1))
                job = store.get_job(jid)
                if not job:
                    return self._send_json({"error": "Job not found"}, 404)
                return self._send_json({
                    "job": job,
                    "assessment": store.get_latest_match_assessment(jid),
                    "application": store.get_application(jid),
                    "portfolio_matches": match_portfolio_for_job(store, job),
                    "observations": store.list_job_observations(jid)[:15],
                    "versions": store.list_job_versions(jid),
                })

            if path == "/api/applications":
                return self._send_json({"applications": store.list_applications()})

            m_app = re.match(r'^/api/applications/([^/]+)$', path)
            if m_app:
                app = store.get_application(urllib.parse.unquote(m_app.group(1)))
                return self._send_json(app, 200) if app else self._send_json({"error": "Application not found"}, 404)

            # ---- Mail, Thunderbird, Forms & Static ----
            if path == "/api/emails":
                direction = qs.get("direction", [None])[0]
                status = qs.get("status", [None])[0]
                return self._send_json({"emails": store.list_emails(direction=direction, status=status)})

            if path == "/api/thunderbird/discover":
                custom_p = qs.get("profile_dir", [None])[0]
                return self._send_json(discover_thunderbird(custom_p))

            if path == "/api/thunderbird/addon.xpi":
                if not OUT_XPI.exists():
                    build_xpi()
                raw = OUT_XPI.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-xpinstall")
                self.send_header("Content-Disposition", 'attachment; filename="employmaxing-bridge.xpi"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/mail-config":
                info = get_public_mail_status(store)
                info["thunderbird"] = discover_thunderbird(info.get("profile_dir") or None)
                info["redirect_uris"] = {
                    "google": f"{self._base_url()}/api/oauth/google/callback",
                    "microsoft": f"{self._base_url()}/api/oauth/microsoft/callback",
                    "yahoo": f"{self._base_url()}/api/oauth/yahoo/callback",
                }
                return self._send_json(info)

            if path == "/api/automation":
                return self._send_json(auto.get_config())

            if path == "/api/forms":
                job_id = qs.get("job_id", [None])[0]
                forms = store.list_form_submissions(job_id=job_id)
                for fm in forms:
                    auto_js = generate_universal_autofill_js(fm.get("field_plan") or [])
                    fm["autofill_bookmarklet"] = auto_js["bookmarklet"]
                    fm["autofill_script"] = auto_js["script"]
                cdp_cmd = find_interactive_browser()
                return self._send_json({
                    "forms": forms,
                    "browser_cdp_available": bool(cdp_cmd),
                    "detected_browser": " ".join(cdp_cmd) if cdp_cmd else "",
                })

            if path == "/api/dorks":
                roles = qs.get("roles", ["Software Engineer"])[0]
                loc = qs.get("location", ["Remote"])[0]
                hours = int(qs.get("hours", ["48"])[0])
                return self._send_json(generate_ats_dorks(roles, loc, hours))

            if path.startswith("/api/files/"):
                rel = urllib.parse.unquote(path[len("/api/files/"):])
                target = (store.data_dir / rel).resolve()
                if not str(target).startswith(str(store.data_dir.resolve())):
                    return self._send_json({"error": "Forbidden path"}, 403)
                return self._send_file(target)

            if path == "/" or path == "/index.html":
                return self._send_file(WEB_DIR / "index.html")
            asset = (WEB_DIR / path.lstrip("/")).resolve()
            if str(asset).startswith(str(WEB_DIR.resolve())) and asset.exists() and asset.is_file():
                return self._send_file(asset)
            return self._send_json({"error": "Not found"}, 404)

        def do_POST(self):
            if not self._check_request_security(state_changing=True):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                data = self._read_json()
            except Exception as ex:
                return self._send_json({"error": f"Invalid JSON: {ex}"}, 400)

            try:
                # ---- Backups ----
                if path == "/api/backup":
                    return self._send_json(store.create_backup(), 201)

                # ---- Employers, Sources & Discovery ----
                if path == "/api/employers":
                    emp = registry.add_employer(data)
                    return self._send_json(emp, 201)

                m_edisc = re.match(r'^/api/employers/([^/]+)/discover-source$', path)
                if m_edisc:
                    eid = urllib.parse.unquote(m_edisc.group(1))
                    return self._send_json(registry.discover_and_propose_source(eid, data.get("careers_url", "")))

                if path == "/api/sources":
                    src = registry.add_source(data)
                    return self._send_json(src, 201)

                m_stest = re.match(r'^/api/sources/([^/]+)/test$', path)
                if m_stest:
                    sid = urllib.parse.unquote(m_stest.group(1))
                    return self._send_json(registry.test_source(sid))

                m_srun = re.match(r'^/api/sources/([^/]+)/run$', path)
                if m_srun:
                    sid = urllib.parse.unquote(m_srun.group(1))
                    if data.get("async", False):
                        task = enqueue_task(store, "scan_source", {"source_id": sid}, priority=20)
                        return self._send_json({"queued": True, "task": task}, 202)
                    return self._send_json(registry.scan_source(sid, match_callback=matcher.assess_job))

                if path == "/api/discovery/run":
                    # Enqueue durable task; if background worker is not running and `run_inline_if_stopped` is true (default for manual UI click),
                    # execute queued tasks in a background thread so HTTP returns immediately with task_id!
                    task = enqueue_task(store, "discovery_run_all", {}, priority=25)
                    w_status = get_worker_status(store)
                    if not w_status["online"] and data.get("background_drain", True):
                        def _bg_drain():
                            DiscoveryWorker(store, transport=transport).drain_once(max_tasks=10)
                        threading.Thread(target=_bg_drain, daemon=True).start()
                    return self._send_json({"queued": True, "task_id": task["id"], "task": task, "worker_online": w_status["online"]}, 202)

                if path == "/api/discovery/pause":
                    return self._send_json(set_discovery_paused(store, True))

                if path == "/api/discovery/resume":
                    return self._send_json(set_discovery_paused(store, False))

                m_tcancel = re.match(r'^/api/tasks/([^/]+)/cancel$', path)
                if m_tcancel:
                    tid = urllib.parse.unquote(m_tcancel.group(1))
                    return self._send_json({"cancelled": cancel_task(store, tid), "id": tid})

                # ---- Zero-CLI Onboarding Upload & Safe Completion ----
                if path == "/api/onboarding/upload-and-extract":
                    summary = {}
                    if data.get("resume_b64"):
                        fname = _safe_filename(data.get("resume_filename", "resume.pdf"), "resume.pdf")
                        dest = store.data_dir / "resume" / fname
                        dest.write_bytes(base64.b64decode(data["resume_b64"]))
                        summary["resume"] = ingest_resume(store, dest, auto_approve_direct=False)
                    elif data.get("resume_path"):
                        summary["resume"] = ingest_resume(store, Path(data["resume_path"]).expanduser().resolve(), auto_approve_direct=False)
                    elif data.get("resume_text"):
                        dest = store.data_dir / "resume" / "pasted_resume.md"
                        dest.write_text(data["resume_text"], encoding="utf-8")
                        summary["resume"] = ingest_resume(store, dest, auto_approve_direct=False)

                    if data.get("linkedin_b64"):
                        lname = _safe_filename(data.get("linkedin_filename", "Profile.pdf"), "Profile.pdf")
                        ldest = store.data_dir / lname
                        ldest.write_bytes(base64.b64decode(data["linkedin_b64"]))
                        summary["linkedin"] = ingest_linkedin(store, ldest)
                    elif data.get("linkedin_path"):
                        summary["linkedin"] = ingest_linkedin(store, Path(data["linkedin_path"]).expanduser().resolve())
                    elif data.get("linkedin_text"):
                        ldest = store.data_dir / "linkedin-profile-snapshot.md"
                        ldest.write_text(data["linkedin_text"], encoding="utf-8")
                        summary["linkedin"] = ingest_linkedin(store, ldest)

                    if data.get("linkedin_url"):
                        store.upsert_fact("social_link", "linkedin", data["linkedin_url"].strip(), source="onboarding_form", source_url=data["linkedin_url"].strip(), confidence=1.0, consent_status="pending_review", planned_usage="resume,form_fill")

                    gh_target = (data.get("github") or "").strip()
                    if not gh_target and summary.get("resume", {}).get("metadata", {}).get("github"):
                        gh_target = summary["resume"]["metadata"]["github"]
                    if gh_target:
                        try:
                            summary["github"] = enrich_from_github(store, gh_target)
                        except Exception as ex:
                            summary["github"] = {"warning": str(ex)}

                    web_target = (data.get("website") or "").strip()
                    if web_target:
                        try:
                            summary["website"] = enrich_from_website(store, web_target)
                        except Exception as ex:
                            summary["website"] = {"warning": str(ex)}

                    compile_master_profile(store)
                    status = _build_onboarding_status(store)
                    return self._send_json({"extracted": summary, "onboarding": status, "facts": store.list_facts()})

                if path == "/api/onboarding/complete":
                    # Save ONLY explicitly non-empty / non-unknown values as approved facts!
                    # `unknown` work_auth / sponsorship or empty `country` NEVER become fabricated facts!
                    work_auth = str(data.get("work_auth") or "unknown").strip()
                    sponsorship = str(data.get("sponsorship") or "unknown").strip()
                    country = str(data.get("country") or "").strip()

                    field_map = [
                        ("identity", "name", data.get("full_name", ""), "resume,outreach_mail,form_fill"),
                        ("contact", "email", data.get("email", ""), "resume,outreach_mail,form_fill"),
                        ("contact", "phone", data.get("phone", ""), "resume,form_fill"),
                        ("contact", "city", data.get("city", ""), "resume,form_fill"),
                        ("contact", "country", country if country.lower() != "unknown" else "", "form_fill"),
                        ("social_link", "linkedin", data.get("linkedin", ""), "resume,form_fill"),
                        ("social_link", "github", data.get("github", ""), "resume,form_fill"),
                        ("social_link", "portfolio", data.get("website", ""), "resume,form_fill"),
                        ("preference", "target_roles", data.get("target_roles", ""), "job_search,linkedin_fix"),
                        ("preference", "location_pref", data.get("location_pref", ""), "job_search,form_fill"),
                        ("preference", "min_salary", data.get("min_salary", ""), "job_search,form_fill"),
                        ("preference", "dealbreakers", data.get("dealbreakers", ""), "job_search"),
                        ("form_default", "work_authorization", work_auth if work_auth.lower() != "unknown" else "", "form_fill"),
                        ("form_default", "requires_sponsorship", sponsorship if sponsorship.lower() != "unknown" else "", "form_fill"),
                        ("form_default", "notice_period", data.get("notice_period", ""), "form_fill"),
                        ("form_default", "eeo_default", data.get("eeo_default", ""), "form_fill"),
                    ]
                    for cat, key, val, usage in field_map:
                        if str(val).strip():
                            store.upsert_fact(
                                cat, key, str(val).strip(), source="onboarding_verified",
                                confidence=1.0, consent_status="approved", planned_usage=usage, user_verified=True,
                            )

                    if data.get("approve_all_extracted"):
                        store.approve_all_pending_facts()

                    # Save structured V2 preferences.json preserving `unknown` explicitly
                    roles_list = [r.strip() for r in str(data.get("target_roles", "")).split(",") if r.strip()]
                    deals_list = [d.strip() for d in str(data.get("dealbreakers", "")).split(",") if d.strip()]
                    loc_pref_str = str(data.get("location_pref", "")).strip()
                    modes = []
                    if "remote" in loc_pref_str.lower():
                        modes.append("remote")
                    if "hybrid" in loc_pref_str.lower():
                        modes.append("hybrid")
                    if "onsite" in loc_pref_str.lower():
                        modes.append("onsite")

                    min_sal_num = None
                    if data.get("min_salary"):
                        nums = re.findall(r'\d[\d,]*', str(data["min_salary"]))
                        if nums:
                            min_sal_num = float(nums[0].replace(",", ""))
                            if min_sal_num < 1000 and "k" in str(data["min_salary"]).lower():
                                min_sal_num *= 1000

                    prefs_obj = {
                        "target_roles": roles_list,
                        "related_roles_to_consider": [],
                        "locations": {
                            "preferred_countries": [country] if (country and country.lower() != "unknown") else [],
                            "preferred_cities": [str(data.get("city")).strip()] if data.get("city") else [],
                            "remote_scope": [country] if (country and "remote" in loc_pref_str.lower()) else [],
                            "relocation_willingness": "unknown",
                        },
                        "work_modes": modes,
                        "employment_types": [],
                        "salary": {
                            "minimum": min_sal_num,
                            "currency": str(data.get("salary_currency") or "").strip().upper(),
                            "period": "annual",
                            "negotiable": True,
                        },
                        "eligibility": {
                            "work_authorisation": work_auth if work_auth.lower() != "unknown" else "unknown",
                            "requires_sponsorship": sponsorship if sponsorship.lower() != "unknown" else "unknown",
                            "country": country if country.lower() != "unknown" else "",
                        },
                        "dealbreakers": deals_list,
                        "excluded_employers": [],
                        "minimum_fit_tier": "B",
                    }
                    store.save_preferences_json(prefs_obj)

                    roles_lines = "\n".join(f"- {r}" for r in roles_list) or "- Unspecified"
                    deals_lines = "\n".join(f"- {d}" for d in deals_list) or "- None specified"
                    (store.data_dir / "preferences.md").write_text(
                        f"# Job Preferences\n\n## Target Roles\n{roles_lines}\n\n"
                        f"## Location\n{loc_pref_str or 'Unknown'}\n\n"
                        f"## Compensation\nMinimum target: {data.get('min_salary') or 'Unknown'}\n\n"
                        f"## Dealbreakers\n{deals_lines}\n",
                        encoding="utf-8",
                    )

                    full_n = str(data.get("full_name", "")).strip()
                    fn = full_n.split()[0] if full_n.split() else ""
                    ln = " ".join(full_n.split()[1:]) if len(full_n.split()) > 1 else ""
                    (store.data_dir / "application-data.md").write_text(
                        f"# Application Data\n\n## Personal Information\n"
                        f"- First Name: {fn}\n- Last Name: {ln}\n- Email: {data.get('email', '')}\n"
                        f"- Phone: {data.get('phone', '')}\n- City: {data.get('city', '')}\n- Country: {country or 'unknown'}\n\n"
                        f"## Online Profiles\n- LinkedIn: {data.get('linkedin', '')}\n- GitHub: {data.get('github', '')}\n- Portfolio: {data.get('website', '')}\n\n"
                        f"## Eligibility & Disclosures\n- Work Authorisation: {work_auth}\n"
                        f"- Requires Visa Sponsorship: {sponsorship}\n- Notice Period: {data.get('notice_period', '') or 'unknown'}\n",
                        encoding="utf-8",
                    )

                    saved_state = {
                        **data,
                        "country": country,
                        "work_auth": work_auth,
                        "sponsorship": sponsorship,
                        "completed": True,
                        "completed_at": store._now(),
                    }
                    (store.data_dir / "onboarding-state.json").write_text(json.dumps(saved_state, indent=2), encoding="utf-8")
                    master = compile_master_profile(store)
                    store.log_event("onboarding_completed", f"Completed Setup for {full_n or 'candidate'} (profile version {master['profile_version_id']})")
                    return self._send_json({"status": "completed", "profile_version_id": master["profile_version_id"], "onboarding": _build_onboarding_status(store)})

                # ---- OAuth2 & Mail ----
                m_o_start = re.match(r'^/api/oauth/(google|microsoft|yahoo)/start$', path)
                if m_o_start:
                    provider = m_o_start.group(1)
                    redirect_uri = f"{self._base_url()}/api/oauth/{provider}/callback"
                    res = start_oauth_flow(
                        store,
                        provider=provider,
                        redirect_uri=redirect_uri,
                        client_id=data.get("client_id", ""),
                        client_secret=data.get("client_secret", ""),
                        display_name=data.get("display_name", ""),
                    )
                    return self._send_json(res)

                if path == "/api/thunderbird/install-addon":
                    return self._send_json(install_addon_into_profile((data.get("profile_dir") or "").strip() or None))

                if path == "/api/thunderbird/bridge/poll":
                    if self.headers.get("X-Employmaxing-Bridge") != "employmaxing-tb-v1":
                        return self._send_json({"error": "Missing Employmaxing Bridge header"}, 403)
                    record_bridge_heartbeat(version=data.get("version", ""), accounts=data.get("accounts"))
                    ingested = ingest_bridge_inbox_messages(store, data.get("recent_inbox") or [])
                    cfg = get_public_mail_status(store)
                    from_email = cfg.get("email", "")
                    queued = store.list_emails(status="queued_for_bridge")
                    out_jobs = []
                    for e in queued[:5]:
                        store.update_email(e["id"], status="sending_via_bridge")
                        out_jobs.append({
                            "id": e["id"],
                            "from_email": from_email,
                            "recipient_email": e["recipient_email"],
                            "subject": e["subject"],
                            "body": e["body"],
                        })
                    return self._send_json({"ok": True, "queue": out_jobs, "ingested_replies": len(ingested)})

                if path == "/api/thunderbird/bridge/ack":
                    if self.headers.get("X-Employmaxing-Bridge") != "employmaxing-tb-v1":
                        return self._send_json({"error": "Missing Employmaxing Bridge header"}, 403)
                    eid = int(data["id"])
                    if data.get("sent"):
                        store.update_email(
                            eid,
                            direction="outbound_sent",
                            status="sent",
                            message_id=data.get("message_id", ""),
                            sent_or_received_at=store._now(),
                            error_msg="",
                        )
                        store.log_event("email_sent_thunderbird_auto", f"Thunderbird Auto-Send Bridge sent email #{eid}")
                    else:
                        store.update_email(eid, status="failed", error_msg=str(data.get("error", "Unknown Thunderbird send error")))
                    return self._send_json({"ok": True, "id": eid})

                if path == "/api/thunderbird/connect":
                    custom_p = (data.get("profile_dir") or "").strip() or None
                    disc = discover_thunderbird(custom_p)
                    selected_email = (data.get("email") or "").strip()
                    chosen_acc = next((a for a in disc["accounts"] if a["email"].lower() == selected_email.lower()), None) if selected_email else (disc["accounts"][0] if disc["accounts"] else None)
                    email_addr = selected_email or (chosen_acc["email"] if chosen_acc else "")
                    saved = save_single_provider_config(
                        store,
                        "thunderbird",
                        {
                            "auth_mode": "thunderbird_local",
                            "email": email_addr,
                            "display_name": (chosen_acc["display_name"] if chosen_acc else data.get("display_name", "")),
                            "profile_dir": (chosen_acc["profile_dir"] if chosen_acc else (disc["profiles"][0] if disc["profiles"] else (custom_p or ""))),
                            "mail_dir": chosen_acc["mail_dir"] if chosen_acc else "",
                            "inbox_files": disc["inbox_files"],
                            "sent_files": disc["sent_files"],
                            "command": disc["command"],
                            "connected": True,
                        },
                    )
                    return self._send_json({"status": "connected", "provider": "thunderbird", "email": saved["email"], "thunderbird": disc})

                if path == "/api/mail-config":
                    provider = (data.get("provider") or "").lower().strip()
                    saved = save_single_provider_config(store, provider, {**data, "connected": True})
                    return self._send_json({"status": "saved", "provider": saved["provider"], "mail": get_public_mail_status(store)})

                if path == "/api/mail-config/disconnect":
                    disconnect_mail_provider(store)
                    return self._send_json({"status": "disconnected", "mail": get_public_mail_status(store)})

                # ---- Facts, Portfolio & Enrichment ----
                if path == "/api/facts":
                    fid = store.upsert_fact(
                        category=data["category"],
                        fact_key=data["fact_key"],
                        fact_value=data["fact_value"],
                        source=data.get("source", "user_input"),
                        source_url=data.get("source_url", ""),
                        confidence=float(data.get("confidence", 1.0)),
                        consent_status=data.get("consent_status", "approved"),
                        planned_usage=data.get("planned_usage", "resume,outreach_mail,form_fill"),
                        user_verified=(data.get("consent_status", "approved") == "approved"),
                    )
                    compile_master_profile(store)
                    return self._send_json({"id": fid, "status": "saved"}, 201)

                m_frev = re.match(r'^/api/facts/(\d+)/revoke$', path)
                if m_frev:
                    fid = int(m_frev.group(1))
                    ok = store.revoke_fact_consent(fid, reason=data.get("reason", ""))
                    compile_master_profile(store)
                    return self._send_json({"revoked": ok, "id": fid})

                if path == "/api/facts/approve-all":
                    n = store.approve_all_pending_facts(source_filter=data.get("source"))
                    compile_master_profile(store)
                    return self._send_json({"approved_count": n})

                if path == "/api/portfolio":
                    pid = store.upsert_portfolio_item(data)
                    return self._send_json({"id": pid, "items": store.list_portfolio_items()}, 201)

                if path == "/api/enrich":
                    res = {}
                    if data.get("resume_b64"):
                        fname = _safe_filename(data.get("resume_filename", "resume.pdf"), "resume.pdf")
                        dest = store.data_dir / "resume" / fname
                        dest.write_bytes(base64.b64decode(data["resume_b64"]))
                        res["resume"] = ingest_resume(store, dest, auto_approve_direct=bool(data.get("auto_approve_resume", False)))
                    elif data.get("resume_path"):
                        res["resume"] = ingest_resume(store, Path(data["resume_path"]).expanduser().resolve(), auto_approve_direct=bool(data.get("auto_approve_resume", False)))
                    elif data.get("resume_text"):
                        p = store.data_dir / "resume" / "uploaded_resume.md"
                        p.write_text(data["resume_text"], encoding="utf-8")
                        res["resume"] = ingest_resume(store, p, auto_approve_direct=bool(data.get("auto_approve_resume", False)))

                    if data.get("linkedin_b64"):
                        lname = _safe_filename(data.get("linkedin_filename", "Profile.pdf"), "Profile.pdf")
                        ldest = store.data_dir / lname
                        ldest.write_bytes(base64.b64decode(data["linkedin_b64"]))
                        res["linkedin"] = ingest_linkedin(store, ldest)
                    elif data.get("linkedin_path"):
                        res["linkedin"] = ingest_linkedin(store, Path(data["linkedin_path"]).expanduser().resolve())
                    elif data.get("linkedin_text"):
                        lp = store.data_dir / "linkedin-profile-snapshot.md"
                        lp.write_text(data["linkedin_text"], encoding="utf-8")
                        res["linkedin"] = ingest_linkedin(store, lp)

                    if data.get("github"):
                        res["github"] = enrich_from_github(store, data["github"])
                    if data.get("website"):
                        res["website"] = enrich_from_website(store, data["website"])
                    master = compile_master_profile(store)
                    res["pending_review_count"] = master["pending_review_count"]
                    res["approved_count"] = master["approved_count"]
                    return self._send_json(res)

                if path == "/api/linkedin-audit":
                    li_path = store.data_dir / "linkedin-profile-snapshot.md"
                    if data.get("linkedin_b64"):
                        lname = _safe_filename(data.get("linkedin_filename", "Profile.pdf"), "Profile.pdf")
                        li_path = store.data_dir / lname
                        li_path.write_bytes(base64.b64decode(data["linkedin_b64"]))
                    elif data.get("linkedin_path"):
                        li_path = Path(data["linkedin_path"]).expanduser().resolve()
                    elif data.get("linkedin_text"):
                        li_path.write_text(data["linkedin_text"], encoding="utf-8")
                    res_path = Path(data["resume_path"]).expanduser().resolve() if data.get("resume_path") else (store.data_dir / "resume" / "resume.md")
                    if not li_path.exists() or not res_path.exists():
                        return self._send_json({"error": "Upload your Resume in 00 // Get Started and drop your LinkedIn Profile.pdf or pasted text first."}, 400)
                    audit = audit_linkedin_vs_resume(
                        load_linkedin_data(li_path),
                        res_path,
                        (store.data_dir / "profile.md") if (store.data_dir / "profile.md").exists() else None,
                        (store.data_dir / "preferences.md") if (store.data_dir / "preferences.md").exists() else None,
                    )
                    md = render_markdown_report(audit)
                    (store.data_dir / "linkedin-fixes.md").write_text(md, encoding="utf-8")
                    store.log_event("linkedin_audited", f"LinkedIn Audit: {audit['discrepancy_count']} discrepancies, {audit['turn_off_count']} turn-offs")
                    return self._send_json({"audit": audit, "markdown": md})

                # ---- Jobs, Verification, Matching & Applications ----
                if path == "/api/jobs/fetch-url":
                    fetched = fetch_job_from_url(data["url"])
                    return self._send_json(fetched)

                if path == "/api/jobs":
                    slug = data.get("id") or re.sub(r'[^a-z0-9]+', '-', f"{data.get('company', 'company')}-{data.get('role', 'role')}".lower()).strip("-")
                    data["id"] = slug
                    if data.get("url"):
                        data["url"] = normalize_url(data["url"])
                        data["canonical_url"] = canonicalize_job_url(data["url"])
                    jdir = store.data_dir / "jobs" / slug
                    jdir.mkdir(parents=True, exist_ok=True)
                    data["folder_path"] = str(jdir)
                    data["normalized_title"] = normalize_title(data.get("role", ""))
                    if data.get("posting_text"):
                        pp = jdir / "posting.md"
                        pp.write_text(data["posting_text"], encoding="utf-8")
                        data["description_plain"] = data["posting_text"]
                        data["seniority"] = detect_seniority(data.get("role", ""), data["posting_text"])
                        data["content_hash"] = compute_content_hash(data.get("company", ""), data.get("role", ""), data.get("location", ""), data["posting_text"])
                        # V2 tri-state: manual import defaults to `on_company_ats="unknown"`, NEVER `"verified"`!
                        ja = audit_job_posting(pp, days_old=data.get("days_old"), has_referral=bool(data.get("has_referral")), on_company_ats=data.get("on_company_ats", "unknown"))
                        data.setdefault("active_status", ja["status"])
                        data.setdefault("activity_evidence", ja["evidence"])
                        data.setdefault("ghost_risk", ja["ghost_risk"])
                        data.setdefault("ghost_score", ja["ghost_score_100"])
                        data.setdefault("priority_tier", ja["priority_tier"])
                    jid = store.upsert_job(data)
                    assessment = matcher.assess_job(jid)
                    return self._send_json({"id": jid, "job": store.get_job(jid), "assessment": assessment}, 201)

                m_jver = re.match(r'^/api/jobs/([^/]+)/verify$', path)
                if m_jver:
                    jid = urllib.parse.unquote(m_jver.group(1))
                    return self._send_json(verify_job_against_source(store, jid, transport=transport))

                m_jmatch = re.match(r'^/api/jobs/([^/]+)/match$', path)
                if m_jmatch:
                    jid = urllib.parse.unquote(m_jmatch.group(1))
                    return self._send_json(matcher.assess_job(jid))

                m_jshort = re.match(r'^/api/jobs/([^/]+)/shortlist$', path)
                if m_jshort:
                    jid = urllib.parse.unquote(m_jshort.group(1))
                    app = store.update_application(jid, status="Shortlisted", event_summary=data.get("note", "Shortlisted by candidate"))
                    return self._send_json({"application": app, "job": store.get_job(jid)})

                m_jexcl = re.match(r'^/api/jobs/([^/]+)/exclude$', path)
                if m_jexcl:
                    jid = urllib.parse.unquote(m_jexcl.group(1))
                    reason = data.get("reason", "Marked not relevant by candidate")
                    store.upsert_job({"id": jid, "is_excluded": True, "notes": reason})
                    store.update_application(jid, status="Withdrawn", event_summary=f"Excluded: {reason}")
                    return self._send_json({"excluded": True, "id": jid})

                m_jprep = re.match(r'^/api/jobs/([^/]+)/prepare-application$', path)
                if m_jprep:
                    jid = urllib.parse.unquote(m_jprep.group(1))
                    return self._send_json(app_prep.prepare_application_workspace(jid))

                m_jres = re.match(r'^/api/jobs/([^/]+)/resume$', path)
                if m_jres:
                    job_id = urllib.parse.unquote(m_jres.group(1))
                    job = store.get_job(job_id)
                    if not job:
                        return self._send_json({"error": "Job not found"}, 404)
                    jdir = Path(job.get("folder_path") or (store.data_dir / "jobs" / job_id))
                    jdir.mkdir(parents=True, exist_ok=True)
                    rpath = jdir / "resume.md"
                    if data.get("content") is not None:
                        rpath.write_text(data["content"], encoding="utf-8")
                    if not rpath.exists():
                        master_r = store.data_dir / "resume" / "resume.md"
                        if master_r.exists():
                            rpath.write_text(master_r.read_text(encoding="utf-8"), encoding="utf-8")
                        else:
                            return self._send_json({"error": "No resume content available yet."}, 400)
                    audit = audit_resume(
                        rpath,
                        (jdir / "posting.md") if (jdir / "posting.md").exists() else None,
                        autofix=bool(data.get("autofix", True)),
                        approved_facts=store.list_facts(consent_status="approved", usage_scope="resume"),
                    )
                    store.upsert_job({"id": job_id, "resume_score": audit["total_score"]})
                    return self._send_json({"content": rpath.read_text(encoding="utf-8"), "audit": audit})

                m_jexp = re.match(r'^/api/jobs/([^/]+)/export$', path)
                if m_jexp:
                    job_id = urllib.parse.unquote(m_jexp.group(1))
                    job = store.get_job(job_id)
                    if not job:
                        return self._send_json({"error": "Job not found"}, 404)
                    jdir = Path(job.get("folder_path") or (store.data_dir / "jobs" / job_id))
                    exported = []
                    for fname, dtype in (("resume.md", "resume"), ("cover-letter.md", "cover-letter")):
                        fp = jdir / fname
                        if not fp.exists():
                            continue
                        md_text = fp.read_text(encoding="utf-8")
                        pdf_p = fp.with_suffix(".pdf")
                        docx_p = fp.with_suffix(".docx")
                        if render_pdf_with_chrome(markdown_to_html(md_text, doc_type=dtype), pdf_p):
                            exported.append({"name": pdf_p.name, "url": f"/api/files/jobs/{job_id}/{pdf_p.name}"})
                        export_docx(md_text, docx_p, doc_type=dtype)
                        exported.append({"name": docx_p.name, "url": f"/api/files/jobs/{job_id}/{docx_p.name}"})
                    store.log_event("artifacts_exported", f"Compiled {len(exported)} ATS PDF/DOCX file(s) for {job['company']}")
                    return self._send_json({"exported": exported})

                # ---- Applications API ----
                if path == "/api/applications":
                    app = store.ensure_application(data["job_id"], initial_status=data.get("status", "Shortlisted"))
                    return self._send_json(app, 201)

                m_aevent = re.match(r'^/api/applications/([^/]+)/event$', path)
                if m_aevent:
                    aid = urllib.parse.unquote(m_aevent.group(1))
                    updated = store.update_application(aid, status=data.get("status"), notes=data.get("notes"), effort_minutes=data.get("effort_minutes"), event_summary=data.get("summary", "Updated application"))
                    return self._send_json(updated)

                m_aprep = re.match(r'^/api/applications/([^/]+)/prepare-materials$', path)
                if m_aprep:
                    aid = urllib.parse.unquote(m_aprep.group(1))
                    app = store.get_application(aid)
                    jid = app["job_id"] if app else aid
                    return self._send_json(app_prep.prepare_application_workspace(jid))

                m_afp = re.match(r'^/api/applications/([^/]+)/build-form-plan$', path)
                if m_afp:
                    aid = urllib.parse.unquote(m_afp.group(1))
                    app = store.get_application(aid)
                    jid = app["job_id"] if app else aid
                    plan = build_transparent_form_plan(store, jid, data.get("form_url", ""))
                    auto_js = generate_universal_autofill_js(plan.get("field_plan") or [])
                    plan["autofill_bookmarklet"] = auto_js["bookmarklet"]
                    plan["autofill_script"] = auto_js["script"]
                    return self._send_json(plan, 201)

                m_asub = re.match(r'^/api/applications/([^/]+)/mark-submitted$', path)
                if m_asub:
                    aid = urllib.parse.unquote(m_asub.group(1))
                    app = store.get_application(aid)
                    jid = app["job_id"] if app else aid
                    return self._send_json(record_submission_receipt(
                        store,
                        jid,
                        confirmation_ref=data.get("confirmation_ref", ""),
                        submission_id=data.get("submission_id"),
                        effort_minutes=data.get("effort_minutes"),
                        notes=data.get("notes", ""),
                    ))

                # ---- Automation, Emails & Forms ----
                if path == "/api/automation":
                    return self._send_json(auto.save_config(data))

                if path == "/api/automation/run-now":
                    return self._send_json(auto.run_once())

                if path == "/api/forms/launch-browser":
                    return self._send_json(ensure_cdp_browser(store, cdp_port=int(data.get("cdp_port", 9222)), start_url=data.get("url", "about:blank")))

                if path == "/api/emails/queue":
                    out = queue_outbound_email(
                        store,
                        recipient_email=data["recipient_email"],
                        subject=data["subject"],
                        body=data["body"],
                        recipient_name=data.get("recipient_name", ""),
                        job_id=data.get("job_id", ""),
                        classification=data.get("classification", "outreach_touch_1"),
                        facts_used=data.get("facts_used", []),
                        in_reply_to=data.get("in_reply_to", ""),
                        auto_approve=bool(data.get("auto_approve", False)),
                    )
                    return self._send_json(out, 201)

                m_eapp = re.match(r'^/api/emails/(\d+)/approve$', path)
                if m_eapp:
                    eid = int(m_eapp.group(1))
                    ok = store.update_email(eid, status="approved", direction="outbound_approved")
                    return self._send_json({"updated": ok, "id": eid})

                m_esent = re.match(r'^/api/emails/(\d+)/mark-sent$', path)
                if m_esent:
                    eid = int(m_esent.group(1))
                    ok = store.update_email(eid, status="sent", direction="outbound_sent", sent_or_received_at=store._now())
                    if ok:
                        store.log_event("email_marked_sent", f"User confirmed email #{eid} sent via Thunderbird")
                    return self._send_json({"updated": ok, "id": eid})

                if path == "/api/emails/send":
                    return self._send_json(send_approved_emails(store, email_id=data.get("id"), dry_run=bool(data.get("dry_run", False))))

                if path == "/api/emails/scan-inbox":
                    return self._send_json(scan_inbox(store, days=int(data.get("days", 14)), limit=int(data.get("limit", 50))))

                if path == "/api/email-find":
                    return self._send_json(find_emails(data["first"], data["last"], data["domain"]))

                if path == "/api/forms/plan":
                    plan = build_transparent_form_plan(store, data["job_id"], data.get("form_url", ""))
                    auto_js = generate_universal_autofill_js(plan.get("field_plan") or [])
                    plan["autofill_bookmarklet"] = auto_js["bookmarklet"]
                    plan["autofill_script"] = auto_js["script"]
                    return self._send_json(plan, 201)

                m_fexec = re.match(r'^/api/forms/(\d+)/execute$', path)
                if m_fexec:
                    fid = int(m_fexec.group(1))
                    return self._send_json(execute_cdp_fill(store, fid, cdp_port=int(data.get("cdp_port", 9222))))

                return self._send_json({"error": "Endpoint not found"}, 404)
            except KeyError as ke:
                return self._send_json({"error": f"Missing required field: {ke}"}, 400)
            except ValueError as ve:
                return self._send_json({"error": str(ve)}, 400)
            except Exception as ex:
                return self._send_json({"error": str(ex)}, 500)

        def do_PATCH(self):
            if not self._check_request_security(state_changing=True):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                data = self._read_json()
            except Exception as ex:
                return self._send_json({"error": f"Invalid JSON: {ex}"}, 400)

            m_emp = re.match(r'^/api/employers/([^/]+)$', path)
            if m_emp:
                eid = urllib.parse.unquote(m_emp.group(1))
                existing = store.get_employer(eid)
                if not existing:
                    return self._send_json({"error": "Employer not found"}, 404)
                return self._send_json(store.upsert_employer({**existing, **data, "id": eid}))

            m_src = re.match(r'^/api/sources/([^/]+)$', path)
            if m_src:
                sid = urllib.parse.unquote(m_src.group(1))
                existing = store.get_job_source(sid)
                if not existing:
                    return self._send_json({"error": "Source not found"}, 404)
                return self._send_json(store.upsert_job_source({**existing, **data, "id": sid}))

            m_fact = re.match(r'^/api/facts/(\d+)$', path)
            if m_fact:
                fid = int(m_fact.group(1))
                ok = store.set_fact_consent(
                    fid,
                    status=data.get("consent_status", "approved"),
                    edited_value=data.get("fact_value"),
                    user_note=data.get("user_note"),
                    approved_for_usage=data.get("approved_for_usage"),
                )
                compile_master_profile(store)
                return self._send_json({"updated": ok, "id": fid})

            m_job = re.match(r'^/api/jobs/([^/]+)$', path)
            if m_job:
                jid = urllib.parse.unquote(m_job.group(1))
                data["id"] = jid
                store.upsert_job(data)
                if data.get("stage"):
                    store.update_application(jid, status=data["stage"], event_summary=f"Stage updated to {data['stage']}")
                return self._send_json({"updated": True, "job": store.get_job(jid)})

            m_app = re.match(r'^/api/applications/([^/]+)$', path)
            if m_app:
                aid = urllib.parse.unquote(m_app.group(1))
                updated = store.update_application(
                    aid,
                    status=data.get("status"),
                    confirmation_ref=data.get("confirmation_ref"),
                    followup_policy=data.get("followup_policy"),
                    effort_minutes=data.get("effort_minutes"),
                    notes=data.get("notes"),
                    event_summary=data.get("summary", ""),
                )
                return self._send_json(updated) if updated else self._send_json({"error": "Application not found"}, 404)

            m_form = re.match(r'^/api/forms/(\d+)$', path)
            if m_form:
                sub_id = int(m_form.group(1))
                ok = store.update_form_status(sub_id, status=data.get("status", "approved"), field_plan=data.get("field_plan"))
                return self._send_json({"updated": ok, "id": sub_id})

            return self._send_json({"error": "Endpoint not found"}, 404)

    return EmploymaxingHandler


def run_server(host: str = "127.0.0.1", port: int = 8787, data_dir: str | None = None, open_browser: bool = True):
    store = EmploymaxingStore(data_dir)
    auto = BackgroundAutomation(store)
    auto.start()
    srv = ThreadingHTTPServer((host, port), make_handler(store, automation=auto))
    url = f"http://{host}:{port}"
    print(f"Employmaxing v2.0 Local Decision Centre running at {url} (data: {store.data_dir})", flush=True)
    if open_browser:
        def _open():
            time.sleep(0.5)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Employmaxing server.")
        auto.stop()
        srv.server_close()


def main():
    parser = argparse.ArgumentParser(description="Employmaxing v2.0 Local Web Decision Centre")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    args = parser.parse_args()
    run_server(args.host, args.port, args.data_dir, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
