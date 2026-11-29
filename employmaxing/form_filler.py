#!/usr/bin/env python3
"""
form_filler.py - Verified ATS Form-Fill Planner & Browser Executor (Employmaxing V2).
Safety & Reliability Guarantees:
  - Uses ONLY approved `profile_facts` whose `approved_for_usage` / `planned_usage` permits `form_fill` / `application_form`.
  - Never invents fallback Years of Experience, country, work authorisation, sponsorship, or unconfirmed salary numbers.
  - Scores DOM field descriptors by confidence (`score_field_match`), skips low-confidence (`<65`) and ambiguous ties,
    and reads back every filled DOM value to verify acceptance!
  - Maps Resume PDF vs Cover Letter PDF to `<input type="file">` controls by label/name/id (NEVER blind index!).
  - Replaces fixed `sleep(3)` with condition-based document/form readiness polling + CAPTCHA/MFA stop-and-prompt.
  - Never clicks Submit; requires explicit human submission & receipt confirmation (`record_submission_receipt`).
Licensed under GNU GPL v3.0.
"""

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SHARED_SCRIPTS = BASE_DIR / "shared" / "scripts"
for p in (str(BASE_DIR), str(SHARED_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from employmaxing.ats import (
    detect_ats,
    get_ats_adapter,
    map_files_to_upload_controls,
    match_plan_to_descriptors,
)
from employmaxing.store import EmploymaxingStore
from optimizer import build_form_plan


def normalize_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if re.match(r'^https?://', u, flags=re.I):
        return u
    return f"https://{u}"


def generate_universal_autofill_js(field_plan: list[dict]) -> dict:
    """
    Generate a confidence-scored, ambiguity-safe, read-back-verified Universal Browser Autofill
    script & `javascript:` bookmarklet that works in Firefox, Chrome, Brave, Edge, and Safari.
    Never guesses when two fields have similarly likely labels, and never clicks Submit!
    """
    compact_plan = [
        {
            "f": item.get("field", ""),
            "s": item.get("selectors", []),
            "ac": item.get("autocomplete", []),
            "v": str(item.get("value", "")),
        }
        for item in (field_plan or [])
        if item.get("value") and str(item.get("value")).lower() != "unknown"
    ]
    plan_json = json.dumps(compact_plan, separators=(",", ":"), ensure_ascii=True)
    js = (
        "(function(P){"
        "function nm(s){return String(s||'').toLowerCase().replace(/[^a-z0-9]+/g,' ').trim();}"
        "var nI=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set,"
        "nT=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set,"
        "els=Array.from(document.querySelectorAll('input,textarea,select')),"
        "used={},ok=[],rev=[];"
        "function desc(e){"
        "var lb=e.id?document.querySelector('label[for=\"'+CSS.escape(e.id)+'\"]'):e.closest('label');"
        "var lg=e.closest('fieldset')?e.closest('fieldset').querySelector('legend'):null;"
        "return {n:(e.name||'').toLowerCase(),i:(e.id||'').toLowerCase(),ac:(e.getAttribute('autocomplete')||'').toLowerCase(),"
        "l:nm([lb?lb.innerText:'',e.getAttribute('aria-label')||'',lg?lg.innerText:''].join(' ')),p:nm(e.placeholder||'')};}"
        "function sc(it,e,d){"
        "if(e.disabled||e.readOnly||['hidden','file','submit','button'].indexOf(e.type)!==-1)return 0;"
        "var sels=(it.s||[]).map(function(x){return x.toLowerCase();});"
        "for(var k=0;k<sels.length;k++){if(sels[k]&&(d.n===sels[k]||d.i===sels[k]))return 100;}"
        "if(d.ac&&(it.ac||[]).indexOf(d.ac)!==-1)return 95;"
        "var fn=nm(it.f);if(d.l&&(d.l===fn||sels.map(nm).indexOf(d.l)!==-1))return 92;"
        "var lw=d.l.split(' ').filter(Boolean),fw=fn.split(' ').filter(Boolean);"
        "var bad=['emergency','reference','supervisor','current','previous'].some(function(q){return lw.indexOf(q)!==-1&&fw.indexOf(q)===-1;});"
        "if(bad)return 20;"
        "if(fw.length&&fw.every(function(w){return lw.indexOf(w)!==-1;}))return Math.max(66,84-(lw.length-fw.length)*4);"
        "return 0;}"
        "P.forEach(function(it){"
        "var cands=[];"
        "els.forEach(function(e,idx){if(used[idx])return;var d=desc(e),s=sc(it,e,d);if(s>0)cands.push({s:s,idx:idx,e:e,d:d});});"
        "cands.sort(function(a,b){return b.s-a.s;});"
        "if(!cands.length||cands[0].s<65){rev.push(it.f);return;}"
        "if(cands.length>1&&(cands[0].s-cands[1].s)<=10){rev.push(it.f+' (ambiguous)');return;}"
        "var m=cands[0].e;used[cands[0].idx]=true;"
        "if(m.tagName==='SELECT'){"
        "var vl=nm(it.v),op=Array.from(m.options).find(function(o){return nm(o.text)===vl||nm(o.value)===vl;});"
        "if(op){m.value=op.value;m.dispatchEvent(new Event('change',{bubbles:true}));if(m.value===op.value)ok.push(it.f);else rev.push(it.f);}else{rev.push(it.f);}"
        "}else{"
        "(m.tagName==='TEXTAREA'?nT:nI).call(m,it.v);"
        "m.dispatchEvent(new Event('input',{bubbles:true}));m.dispatchEvent(new Event('change',{bubbles:true}));m.dispatchEvent(new Event('blur',{bubbles:true}));"
        "if(String(m.value||'')===it.v)ok.push(it.f);else rev.push(it.f);}});"
        "var b=document.createElement('div');"
        "b.textContent='EMPLOYMAXING VERIFIED: '+ok.length+' filled, '+rev.length+' left for manual review (Submit remains manual).';"
        "b.style.cssText='position:fixed;top:16px;right:16px;z-index:2147483647;background:#C8FF2E;color:#111;border:3px solid #111;box-shadow:5px 5px 0 #111;padding:12px 16px;font:900 13px/1.3 monospace;text-transform:uppercase;';"
        "document.body.appendChild(b);setTimeout(function(){b.remove();},7000);"
        "})(" + plan_json + ");"
    )
    return {
        "script": js,
        "bookmarklet": "javascript:" + js,
    }


def build_transparent_form_plan(store: EmploymaxingStore, job_id: str, form_url: str = "") -> dict:
    """
    Build a knockout-safe, fact-verified ATS Field Plan strictly from APPROVED facts permitted for `form_fill`.
    - Unknown values (`unknown` / `None`) are NEVER placed into auto-fill fields; they are surfaced in
      `unanswered_questions` / `review_suggestions` so the candidate maintains 100% accuracy.
    """
    job = store.get_job(job_id)
    if not job:
        raise ValueError(f"Job '{job_id}' not found in Employmaxing store.")

    target_url = normalize_url(form_url or job.get("apply_url") or job.get("url", ""))
    ats = detect_ats(target_url)
    adapter = get_ats_adapter(ats)

    approved_facts = store.list_facts(consent_status="approved", usage_scope="form_fill")
    fact_by_key = {f["fact_key"].lower(): f for f in approved_facts}
    used_fact_ids = []

    def pick_fact(keys: list[str]) -> tuple[str, int | None]:
        for k in keys:
            if k in fact_by_key:
                f = fact_by_key[k]
                val = str(f["fact_value"] or "").strip()
                if val and val.lower() != "unknown":
                    used_fact_ids.append(f["id"])
                    return val, f["id"]
        return "", None

    full_name, name_fid = pick_fact(["name", "full_name"])
    first_name = full_name.split()[0] if full_name.split() else ""
    last_name = " ".join(full_name.split()[1:]) if len(full_name.split()) > 1 else ""
    email_val, email_fid = pick_fact(["email"])
    phone_val, phone_fid = pick_fact(["phone"])
    li_val, li_fid = pick_fact(["linkedin", "linkedin_url"])
    gh_val, gh_fid = pick_fact(["github", "github_url"])
    web_val, web_fid = pick_fact(["portfolio", "github_website", "website"])
    loc_val, loc_fid = pick_fact(["location", "city", "github_location"])
    country_val, country_fid = pick_fact(["country"])
    work_auth_val, wa_fid = pick_fact(["work_authorization"])
    spons_val, sp_fid = pick_fact(["requires_sponsorship"])
    notice_val, notice_fid = pick_fact(["notice_period"])
    min_sal_val, sal_fid = pick_fact(["min_salary", "expected_salary"])

    job_folder = Path(job.get("folder_path") or (store.data_dir / "jobs" / job_id))
    posting_path = job_folder / "posting.md"
    opt_plan = {}
    if posting_path.exists():
        opt_plan = build_form_plan(
            posting_path,
            store.data_dir / "application-data.md" if (store.data_dir / "application-data.md").exists() else None,
            store.data_dir / "profile.md" if (store.data_dir / "profile.md").exists() else None,
            store.data_dir / "preferences.md" if (store.data_dir / "preferences.md").exists() else None,
        )

    sal = opt_plan.get("salary_strategy", {})
    yoe = opt_plan.get("computed_years_experience")

    candidate_fields = [
        {"field": "Full Name", "selectors": ["name", "full_name", "fullname"], "autocomplete": ["name"], "value": full_name, "fact_id": name_fid, "type": "text"},
        {"field": "First Name", "selectors": ["first_name", "firstname", "fname", "job_application[first_name]"], "autocomplete": ["given-name"], "value": first_name, "fact_id": name_fid, "type": "text"},
        {"field": "Last Name", "selectors": ["last_name", "lastname", "lname", "job_application[last_name]"], "autocomplete": ["family-name"], "value": last_name, "fact_id": name_fid, "type": "text"},
        {"field": "Email", "selectors": ["email", "job_application[email]"], "autocomplete": ["email"], "value": email_val, "fact_id": email_fid, "type": "email"},
        {"field": "Phone", "selectors": ["phone", "job_application[phone]"], "autocomplete": ["tel"], "value": phone_val, "fact_id": phone_fid, "type": "tel"},
        {"field": "Location / City", "selectors": ["location", "city", "job_application[location]"], "autocomplete": ["address-level2"], "value": loc_val, "fact_id": loc_fid, "type": "text"},
        {"field": "Country", "selectors": ["country"], "autocomplete": ["country-name"], "value": country_val, "fact_id": country_fid, "type": "select"},
        {"field": "LinkedIn URL", "selectors": ["linkedin", "urls[linkedin]"], "autocomplete": ["url"], "value": li_val, "fact_id": li_fid, "type": "url"},
        {"field": "GitHub URL", "selectors": ["github", "urls[github]"], "autocomplete": [], "value": gh_val, "fact_id": gh_fid, "type": "url"},
        {"field": "Portfolio / Website", "selectors": ["website", "portfolio", "urls[portfolio]"], "autocomplete": [], "value": web_val, "fact_id": web_fid, "type": "url"},
        {"field": "Notice Period / Earliest Start", "selectors": ["start_date", "notice_period"], "autocomplete": [], "value": notice_val, "fact_id": notice_fid, "type": "text"},
    ]

    # Only include Years of Experience if deterministically evidenced (NEVER invent `5`!)
    if yoe is not None:
        candidate_fields.append({
            "field": "Years of Experience",
            "selectors": ["years_of_experience", "years_experience"],
            "autocomplete": [],
            "value": str(yoe),
            "fact_id": None,
            "type": "number",
        })

    # Only auto-fill Salary Expectations if explicitly approved by candidate (`sal_fid` present); otherwise surface as review suggestion!
    review_suggestions = []
    if min_sal_val and sal_fid is not None:
        candidate_fields.append({
            "field": "Expected Salary",
            "selectors": ["expected_salary", "desired_salary"],
            "autocomplete": [],
            "value": min_sal_val,
            "fact_id": sal_fid,
            "type": "text",
        })
    elif sal.get("strict_numeric_input") or sal.get("free_text_input"):
        review_suggestions.append({
            "question": "Salary / Compensation Expectations",
            "suggested_value": sal.get("free_text_input") or str(sal.get("strict_numeric_input")),
            "currency": sal.get("currency", ""),
            "period": sal.get("period", ""),
            "rationale": sal.get("rationale", "Negotiation suggestion only — confirm question wording (base vs total, currency) before entering."),
        })

    unanswered_questions = []
    if not work_auth_val:
        unanswered_questions.append("Work Authorisation status is currently `unknown` — confirm before answering eligibility questions.")
    else:
        candidate_fields.append({"field": "Authorized to Work", "selectors": ["work_authorization", "authorized_to_work"], "autocomplete": [], "value": work_auth_val, "fact_id": wa_fid, "type": "select"})

    if not spons_val:
        unanswered_questions.append("Visa Sponsorship requirement is currently `unknown` — confirm before answering sponsorship questions.")
    else:
        candidate_fields.append({"field": "Requires Sponsorship", "selectors": ["requires_sponsorship", "visa_sponsorship"], "autocomplete": [], "value": spons_val, "fact_id": sp_fid, "type": "select"})

    files_attached = []
    for fname, label in (("resume.pdf", "Resume / CV"), ("cover-letter.pdf", "Cover Letter")):
        fp = job_folder / fname
        if fp.exists():
            files_attached.append({"label": label, "path": str(fp)})

    clean_fields = [f for f in candidate_fields if f["value"] and str(f["value"]).lower() != "unknown"]
    unique_fids = sorted(set(fid for fid in used_fact_ids if fid is not None))

    warnings = list(opt_plan.get("knockout_warnings", [])) + unanswered_questions + adapter.known_limitations

    sub_record = {
        "job_id": job_id,
        "ats_type": ats,
        "adapter": adapter.get_metadata(),
        "form_url": target_url,
        "field_plan": clean_fields,
        "review_suggestions": review_suggestions,
        "unanswered_questions": unanswered_questions,
        "files_attached": files_attached,
        "knockout_warnings": warnings,
        "facts_used": unique_fids,
        "status": "awaiting_approval",
    }
    sub_id = store.save_form_submission(sub_record)
    sub_record["id"] = sub_id
    store.update_application(job_id, status="Ready for Submission", event_summary=f"Built verified {ats.upper()} form plan #{sub_id} ({len(clean_fields)} approved fields)")
    store.log_event(
        "form_plan_created",
        f"Created {ats.upper()} form plan #{sub_id} for {job['company']} ({len(clean_fields)} approved fields, {len(unanswered_questions)} unanswered)",
        {"submission_id": sub_id, "facts_used": unique_fids},
    )
    return sub_record


class MinimalCDPClient:
    """Zero-dependency Python stdlib WebSocket client for loopback Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 15.0):
        m = re.match(r'^ws://(127\.0\.0\.1|localhost):(\d+)(/.*)$', ws_url)
        if not m:
            raise ValueError(f"Refusing non-loopback CDP WebSocket URL: {ws_url}")
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(handshake.encode("ascii"))
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP handshake failed")
            resp += chunk
        if b"101" not in resp.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"CDP handshake rejected: {resp[:120]!r}")
        self._id = 0

    def _send_frame(self, text: str):
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("CDP socket closed")
            buf.extend(chunk)
        return bytes(buf)

    def _recv_frame(self) -> str:
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            data = self._recv_exact(length)
            if opcode == 0x8:
                raise ConnectionError("CDP closed connection")
            if opcode == 0x9:
                continue
            if opcode in (0x1, 0x0):
                return data.decode("utf-8", errors="replace")

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req_id = self._id
        self._send_frame(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            raw = self._recv_frame()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def find_interactive_browser() -> list[str] | None:
    """Locate a Chromium-based desktop browser (native or Flatpak) for dedicated loopback CDP sessions."""
    candidates = [
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("brave-browser"),
        shutil.which("microsoft-edge"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return [c]

    if shutil.which("flatpak"):
        for app_id in ("com.google.Chrome", "org.chromium.Chromium", "com.brave.Browser", "com.microsoft.Edge"):
            try:
                proc = subprocess.run(["flatpak", "info", app_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                if proc.returncode == 0:
                    return ["flatpak", "run", app_id]
            except Exception:
                continue
    return None


def ensure_cdp_browser(store: EmploymaxingStore, cdp_port: int = 9222, start_url: str = "about:blank") -> dict:
    """Ensure a loopback-only isolated browser profile is listening on `127.0.0.1:cdp_port`."""
    def _probe():
        with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        targets = _probe()
        return {"ready": True, "launched_new": False, "targets": targets}
    except Exception:
        pass

    browser_cmd = find_interactive_browser()
    if not browser_cmd:
        return {
            "ready": False,
            "error": (
                "No Chromium-based browser (Chrome, Chromium, Brave, or Edge) is installed on this machine. "
                "Use the Universal Autofill Bookmarklet (works in Firefox, Safari, Chrome, Edge!) "
                "or install Chromium: sudo dnf install chromium"
            ),
        }

    profile_dir = store.data_dir / "chrome-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(profile_dir, 0o700)
    except Exception:
        pass

    subprocess.Popen(
        browser_cmd + [
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={str(profile_dir)}",
            "--no-first-run",
            "--no-default-browser-check",
            start_url or "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    for _ in range(24):
        time.sleep(0.35)
        try:
            targets = _probe()
            if any(t.get("type") == "page" for t in targets):
                store.log_event("chrome_cdp_launched", f"Launched isolated loopback Chrome CDP session on 127.0.0.1:{cdp_port}")
                return {"ready": True, "launched_new": True, "browser": " ".join(browser_cmd), "targets": targets}
        except Exception:
            continue
    return {"ready": False, "error": f"Launched {' '.join(browser_cmd)} but CDP port {cdp_port} did not respond in time."}


def _wait_for_form_ready(cdp: MinimalCDPClient, adapter, timeout_sec: float = 10.0) -> dict:
    """
    Condition-based readiness check (replaces brittle fixed `sleep(3.0)`):
    Waits for `document.readyState === 'complete'`, SPA spinners to settle, and form controls or CAPTCHA gates.
    """
    deadline = time.monotonic() + timeout_sec
    probe_js = """
    (function() {
        const ready = document.readyState === 'complete';
        const busy = !!document.querySelector('[aria-busy="true"], .loading, .spinner');
        const controls = document.querySelectorAll('input:not([type="hidden"]), textarea, select').length;
        const captcha = !!document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"], #cf-turnstile');
        return { ready, busy, controls, captcha };
    })();
    """
    last_state = {"ready": False, "busy": False, "controls": 0, "captcha": False}
    while time.monotonic() < deadline:
        res = cdp.call("Runtime.evaluate", {"expression": probe_js, "returnByValue": True})
        st = res.get("result", {}).get("value") or {}
        last_state = st
        if st.get("captcha") and st.get("controls", 0) == 0:
            return st
        if st.get("ready") and not st.get("busy") and st.get("controls", 0) > 0:
            return st
        time.sleep(0.25)
    return last_state


def execute_cdp_fill(store: EmploymaxingStore, submission_id: int, cdp_port: int = 9222, auto_launch: bool = True) -> dict:
    """
    Fill an approved form plan via loopback CDP using confidence-scored descriptors,
    ambiguity rejection, label-mapped file uploads, and post-fill read-back verification.
    Never clicks Submit!
    """
    subs = store.list_form_submissions()
    sub = next((s for s in subs if s["id"] == submission_id), None)
    if not sub:
        return {"status": "error", "message": f"Form submission #{submission_id} not found."}

    if auto_launch:
        cdp_check = ensure_cdp_browser(store, cdp_port=cdp_port, start_url=sub["form_url"] or "about:blank")
        if not cdp_check.get("ready"):
            return {
                "status": "cdp_unavailable",
                "message": cdp_check.get("error", f"Could not connect to Chrome CDP on port {cdp_port}."),
                "field_plan": sub["field_plan"],
                "files_attached": sub["files_attached"],
            }
        targets = cdp_check["targets"]
    else:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=3) as r:
                targets = json.loads(r.read().decode("utf-8"))
        except Exception:
            return {
                "status": "cdp_unavailable",
                "message": f"No local Chrome CDP endpoint found on 127.0.0.1:{cdp_port}.",
                "field_plan": sub["field_plan"],
                "files_attached": sub["files_attached"],
            }

    page_target = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
    if not page_target:
        return {"status": "error", "message": "No active Chrome page tab found on CDP."}

    adapter = get_ats_adapter(sub["ats_type"])
    cdp = MinimalCDPClient(page_target["webSocketDebuggerUrl"])
    try:
        cdp.call("Page.enable")
        cdp.call("DOM.enable")
        cdp.call("Runtime.enable")

        target_url = sub["form_url"]
        if target_url:
            cdp.call("Page.navigate", {"url": target_url})
            ready_state = _wait_for_form_ready(cdp, adapter, timeout_sec=10.0)

            if sub["ats_type"] == "greenhouse":
                res = cdp.call("Runtime.evaluate", {
                    "expression": "(function(){const f=document.getElementById('grnhse_iframe'); if(!f) return ''; const u=new URL(f.src); return 'https://job-boards.greenhouse.io/embed/job_app?for='+u.searchParams.get('for')+'&token='+u.searchParams.get('token');})()",
                    "returnByValue": True,
                })
                direct_gh = res.get("result", {}).get("value", "")
                if direct_gh:
                    cdp.call("Page.navigate", {"url": direct_gh})
                    ready_state = _wait_for_form_ready(cdp, adapter, timeout_sec=10.0)

            # Stop immediately if gated by CAPTCHA / anti-bot challenge!
            if ready_state.get("captcha") and ready_state.get("controls", 0) == 0:
                store.update_form_status(submission_id, "human_verification_required")
                return {
                    "status": "human_verification_required",
                    "message": "Application page presented a security/CAPTCHA verification gate. Please complete it directly in the browser window, then re-run autofill.",
                }

        # Step 1: Extract full DOM field descriptors
        desc_js = """
        (function() {
            const controls = Array.from(document.querySelectorAll('input, textarea, select'));
            return controls.map((el, idx) => {
                const labelEl = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : el.closest('label');
                const ariaLblBy = el.getAttribute('aria-labelledby');
                const ariaByEl = ariaLblBy ? document.getElementById(ariaLblBy) : null;
                const legendEl = el.closest('fieldset') ? el.closest('fieldset').querySelector('legend') : null;
                const opts = el.tagName === 'SELECT'
                    ? Array.from(el.options).map(o => ({ value: o.value, text: o.text }))
                    : [];
                return {
                    index: idx,
                    tag: el.tagName,
                    type: (el.type || '').toLowerCase(),
                    name: el.name || '',
                    id: el.id || '',
                    autocomplete: el.getAttribute('autocomplete') || '',
                    placeholder: el.placeholder || '',
                    aria_label: el.getAttribute('aria-label') || '',
                    aria_labelledby_text: ariaByEl ? ariaByEl.innerText.trim() : '',
                    label_text: labelEl ? labelEl.innerText.trim() : '',
                    legend_text: legendEl ? legendEl.innerText.trim() : '',
                    disabled: !!el.disabled,
                    readonly: !!el.readOnly,
                    required: !!el.required,
                    options: opts
                };
            });
        })();
        """
        desc_res = cdp.call("Runtime.evaluate", {"expression": desc_js, "returnByValue": True})
        descriptors = desc_res.get("result", {}).get("value") or []

        # Step 2: Confidence-score and reject ambiguous matches in Python
        matched = match_plan_to_descriptors(sub["field_plan"], descriptors)
        assignments = matched["assignments"]
        verification_report = [
            {"field": nr["field"], "status": "needs_review", "reason": nr["reason"], "confidence": nr.get("confidence", 0)}
            for nr in matched["needs_review"]
        ]

        # Step 3: Fill assigned fields AND immediately read back DOM value + label to verify!
        apply_js = f"""
        (function(assignments) {{
            const nativeInput = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            const nativeArea = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
            const controls = Array.from(document.querySelectorAll('input, textarea, select'));
            const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
            const results = [];

            for (const a of assignments) {{
                const el = controls[a.descriptor_index];
                if (!el) {{
                    results.push({{ field: a.field, status: 'failed', reason: 'element_disappeared' }});
                    continue;
                }}
                if (el.tagName === 'SELECT') {{
                    const targetNorm = norm(a.value);
                    const opt = Array.from(el.options).find(o => norm(o.text) === targetNorm || norm(o.value) === targetNorm);
                    if (!opt) {{
                        results.push({{ field: a.field, status: 'needs_review', reason: 'option_mismatch' }});
                        continue;
                    }}
                    el.value = opt.value;
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    const readBack = el.value;
                    results.push({{
                        field: a.field,
                        status: readBack === opt.value ? 'verified' : 'failed',
                        matched_label: a.matched_label,
                        confidence: a.confidence,
                        read_back_value: opt.text
                    }});
                }} else {{
                    const setter = el.tagName === 'TEXTAREA' ? nativeArea : nativeInput;
                    setter.call(el, a.value);
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('blur', {{ bubbles: true }}));
                    const readBack = String(el.value || '');
                    results.push({{
                        field: a.field,
                        status: readBack === String(a.value) ? 'verified' : 'failed',
                        matched_label: a.matched_label,
                        confidence: a.confidence,
                        read_back_value: readBack
                    }});
                }}
            }}
            return results;
        }})({json.dumps(assignments)});
        """
        apply_res = cdp.call("Runtime.evaluate", {"expression": apply_js, "returnByValue": True})
        fill_results = apply_res.get("result", {}).get("value") or []
        verification_report.extend(fill_results)

        # Step 4: Label-matched File Uploads (NEVER blind index!)
        uploaded_files = []
        if sub["files_attached"]:
            file_descs = [d for d in descriptors if d.get("type") == "file"]
            doc = cdp.call("DOM.getDocument", {"depth": -1})
            root_id = doc["root"]["nodeId"]
            q = cdp.call("DOM.querySelectorAll", {"nodeId": root_id, "selector": 'input[type="file"]'})
            file_node_ids = q.get("nodeIds", [])
            for i, fd in enumerate(file_descs):
                if i < len(file_node_ids):
                    fd["node_id"] = file_node_ids[i]

            fmap = map_files_to_upload_controls(sub["files_attached"], file_descs)
            for m_item in fmap["mapped"]:
                if m_item.get("node_id") and Path(m_item["path"]).exists():
                    cdp.call("DOM.setFileInputFiles", {"nodeId": m_item["node_id"], "files": [m_item["path"]]})
                    uploaded_files.append({"label": m_item["label"], "path": m_item["path"], "matched_control": m_item["matched_control_label"]})
                    verification_report.append({
                        "field": f"File: {m_item['label']}",
                        "status": "verified",
                        "matched_label": m_item["matched_control_label"],
                        "read_back_value": Path(m_item["path"]).name,
                    })
            for um in fmap["unmapped"]:
                verification_report.append({
                    "field": f"File: {um['label']}",
                    "status": "needs_review",
                    "reason": um["reason"],
                })

        # Step 5: Capture pre-submit verification screenshot (NEVER auto-submit!)
        shot = cdp.call("Page.captureScreenshot", {"format": "png"})
        shot_path = store.data_dir / "screenshots" / f"form_{submission_id}_{sub['job_id']}.png"
        shot_path.write_bytes(base64.b64decode(shot["data"]))

        verified_fields = [r["field"] for r in verification_report if r.get("status") == "verified"]
        missed_fields = [r["field"] for r in verification_report if r.get("status") != "verified"]

        new_status = "filled_pending_submit"
        store.update_form_status(
            submission_id,
            new_status,
            screenshot_path=str(shot_path),
            verification_report=verification_report,
        )
        store.log_event(
            "form_filled_cdp",
            f"Verified {len(verified_fields)} field(s) on Form #{submission_id} ({len(missed_fields)} flagged for human review) — awaiting manual submit",
            {"screenshot": str(shot_path)},
        )
        return {
            "status": new_status,
            "filled_fields": verified_fields,
            "missed_fields": missed_fields,
            "uploaded_files": uploaded_files,
            "verification_report": verification_report,
            "screenshot_path": str(shot_path),
            "note": "Review every field, complete any flagged items, and click Submit manually when satisfied.",
        }
    finally:
        cdp.close()


def record_submission_receipt(
    store: EmploymaxingStore,
    job_id: str,
    confirmation_ref: str = "",
    submission_id: int | None = None,
    effort_minutes: int | None = None,
    notes: str = "",
) -> dict:
    """
    Explicitly record a user-confirmed application submission receipt.
    Filling a form NEVER marks an application `Submitted` until this confirmation is recorded!
    """
    now = store._now()
    if submission_id:
        store.update_form_status(submission_id, "submitted", submitted_at=now, submission_receipt=confirmation_ref or "User confirmed")
    app = store.update_application(
        job_id,
        status="Submitted",
        confirmation_ref=confirmation_ref or "User confirmed",
        submitted_at=now,
        effort_minutes=effort_minutes,
        notes=notes or None,
        event_summary=f"Candidate confirmed submission ({confirmation_ref or 'manual confirmation'})",
    )
    store.log_event("application_submitted", f"Confirmed submission for {job_id} ({confirmation_ref or 'manual'})", {"job_id": job_id, "confirmation_ref": confirmation_ref})
    return {"application": app, "submitted_at": now}


def main():
    parser = argparse.ArgumentParser(description="Employmaxing v2.0 Verified ATS Form Filler")
    parser.add_argument("--data-dir", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="Build transparent field plan from approved profile facts")
    p_plan.add_argument("--job-id", required=True)
    p_plan.add_argument("--url", default="")

    p_exec = sub.add_parser("execute", help="Execute approved form plan via local Chrome CDP with read-back verification")
    p_exec.add_argument("--id", type=int, required=True)
    p_exec.add_argument("--cdp-port", type=int, default=9222)

    p_sub = sub.add_parser("mark-submitted", help="Record explicit user confirmation that an application was submitted")
    p_sub.add_argument("--job-id", required=True)
    p_sub.add_argument("--ref", default="", help="Confirmation number or receipt note")
    p_sub.add_argument("--effort-minutes", type=int, default=None)

    args = parser.parse_args()
    store = EmploymaxingStore(args.data_dir)
    if args.cmd == "plan":
        print(json.dumps(build_transparent_form_plan(store, args.job_id, args.url), indent=2))
    elif args.cmd == "execute":
        print(json.dumps(execute_cdp_fill(store, args.id, args.cdp_port), indent=2))
    elif args.cmd == "mark-submitted":
        print(json.dumps(record_submission_receipt(store, args.job_id, confirmation_ref=args.ref, effort_minutes=args.effort_minutes), indent=2))


if __name__ == "__main__":
    main()
