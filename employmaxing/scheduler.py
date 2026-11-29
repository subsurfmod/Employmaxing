#!/usr/bin/env python3
"""
scheduler.py - Background Inbox Auto-Poller & Context-Specific Job-Seeking Follow-Up Drafter (Employmaxing V2).
- Uses EXACT normalized email addresses and Message-ID/thread identifiers (never substring matching!).
- Suppresses follow-ups on any thread reply, out-of-office auto-reply, closed requisition, opt-out,
  or application stage transition (Rejected, Withdrawn, Closed, Offer, Interviewing, Phone Screen, Technical).
- Generates respectful, job-specific follow-up drafts (NEVER generic B2B sales language) strictly into
  `pending_approval` (draft-only by default).
Licensed under GNU GPL v3.0.
"""

import json
import re
import threading
from datetime import datetime

from employmaxing.mail_oauth import load_active_mail_config
from employmaxing.mailbox import normalize_email_address, queue_outbound_email, scan_inbox
from employmaxing.store import EmploymaxingStore

SUPPRESSED_STAGES = {
    "Phone Screen", "Technical", "Onsite / Final", "Interviewing", "Assessment",
    "Offer", "Accepted", "Rejected", "Withdrawn", "Closed",
}


def _parse_ts(ts_str: str) -> datetime | None:
    if not ts_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(ts_str[:19], fmt)
        except Exception:
            continue
    return None


def build_contextual_followup_body(
    first_name: str,
    touch: str,
    classification: str,
    job: dict | None = None,
    candidate_name: str = "",
) -> str:
    """
    Build a concise, genuine job-seeking follow-up grounded in the actual role/company.
    Contains zero sales/vendor jargon.
    """
    role = (job or {}).get("role", "").strip()
    company = (job or {}).get("company", "").strip()
    signoff = f"\n\nBest regards,\n{candidate_name}" if candidate_name else ""

    if "referral" in (classification or ""):
        if touch == "day7":
            role_phrase = f" the {role} opening at {company}" if (role and company) else " the opening"
            return (
                f"Hi {first_name},\n\n"
                f"Following up briefly on my earlier note regarding{role_phrase}. "
                f"No worries at all if your schedule is packed right now — I appreciate your time either way.{signoff}"
            )
        role_phrase = f" the {role} role at {company}" if (role and company) else " the role"
        return (
            f"Hi {first_name},\n\n"
            f"Wanted to check in briefly on my note below about{role_phrase}. "
            f"If it is convenient to share any advice or a referral link, I would really appreciate it — no pressure at all if now isn't a good time.{signoff}"
        )

    if role and company:
        if touch == "day7":
            return (
                f"Hi {first_name},\n\n"
                f"Following up one last time regarding my interest in the {role} position at {company}. "
                f"Please let me know if any additional portfolio samples or background details would be helpful for the hiring team.{signoff}"
            )
        return (
            f"Hi {first_name},\n\n"
            f"Following up briefly on my earlier note regarding the {role} role at {company}. "
            f"I remain very interested in the position and would be glad to share any additional details if helpful.{signoff}"
        )

    # Neutral fallback when no job record is linked
    if touch == "day7":
        return (
            f"Hi {first_name},\n\n"
            f"Following up one final time on my earlier message below regarding open roles on your team. "
            f"Thank you for your time and consideration.{signoff}"
        )
    return (
        f"Hi {first_name},\n\n"
        f"Checking in briefly on my note below regarding opportunities with your team. "
        f"Happy to share my resume or work samples if useful.{signoff}"
    )


def generate_due_followups(
    store: EmploymaxingStore,
    day_touch_2: int = 3,
    day_touch_3: int = 7,
    max_followups: int = 2,
) -> dict:
    """
    Scan sent outreach threads and draft context-specific job-seeking follow-ups into `pending_approval`
    ONLY when no reply, OOO, stage suppression, or no-follow-up instruction applies.
    """
    all_emails = store.list_emails()
    inbound = [e for e in all_emails if e["direction"] == "inbound_reply"]
    sent_primary = [
        e for e in all_emails
        if e["direction"] == "outbound_sent"
        and e["status"] == "sent"
        and e.get("classification", "") in {"outreach_touch_1", "general", "referral"}
    ]

    # EXACT normalized sender addresses & thread Message-IDs (never substring matching!)
    replied_exact_addrs = set()
    ooo_exact_addrs = set()
    replied_in_reply_ids = set()
    replied_thread_ids = set()

    for e in inbound:
        addr = normalize_email_address(e.get("sender_email", ""))
        if addr:
            if e.get("classification") == "out_of_office":
                ooo_exact_addrs.add(addr)
            elif e.get("classification") != "auto_reply":
                replied_exact_addrs.add(addr)
        if e.get("in_reply_to") and e.get("classification") != "auto_reply":
            replied_in_reply_ids.add(e["in_reply_to"].strip())
        if e.get("thread_id") and e.get("classification") != "auto_reply":
            replied_thread_ids.add(e["thread_id"].strip())

    # Count existing follow-up touches per (exact_recipient, orig_msg_id_or_job)
    existing_followups = set()
    followup_counts: dict[str, int] = {}
    for e in all_emails:
        cls = e.get("classification") or ""
        if "followup" in cls:
            rcpt_norm = normalize_email_address(e.get("recipient_email", ""))
            existing_followups.add((rcpt_norm, cls))
            followup_counts[rcpt_norm] = followup_counts.get(rcpt_norm, 0) + 1

    approved_name_facts = [f for f in store.list_facts(consent_status="approved", category="identity") if f["fact_key"] == "name"]
    candidate_name = approved_name_facts[0]["fact_value"] if approved_name_facts else ""

    now = datetime.now()
    queued = []
    suppressed = []

    for orig in sent_primary:
        rcpt = normalize_email_address(orig.get("recipient_email", ""))
        if not rcpt:
            continue

        orig_msgid = (orig.get("message_id") or "").strip()
        orig_thread = (orig.get("thread_id") or "").strip()

        # 1. Exact reply or thread reply check
        if rcpt in replied_exact_addrs or (orig_msgid and orig_msgid in replied_in_reply_ids) or (orig_thread and orig_thread in replied_thread_ids):
            suppressed.append({"to": rcpt, "reason": "recipient_replied"})
            continue

        # 2. Out-of-office suppression
        if rcpt in ooo_exact_addrs:
            suppressed.append({"to": rcpt, "reason": "out_of_office_active"})
            continue

        # 3. Max follow-up cap
        if followup_counts.get(rcpt, 0) >= max_followups:
            suppressed.append({"to": rcpt, "reason": "max_followups_reached"})
            continue

        # 4. Linked job / application suppression (closed job, no-follow-up instruction, or advanced/rejected stage)
        job = store.get_job(orig["job_id"]) if orig.get("job_id") else None
        app = store.get_application(orig["job_id"]) if orig.get("job_id") else None
        if job:
            if job.get("active_status") == "closed_or_removed" or job.get("stage") in SUPPRESSED_STAGES:
                suppressed.append({"to": rcpt, "reason": f"job_stage_{job.get('stage')}"})
                continue
            desc_l = (job.get("description_plain") or "").lower()
            if re.search(r'(please do not follow up|no phone calls or emails|do not contact recruiters directly)', desc_l):
                suppressed.append({"to": rcpt, "reason": "employer_no_followup_instruction"})
                continue
        if app:
            if app.get("followup_policy") == "none" or app.get("status") in SUPPRESSED_STAGES:
                suppressed.append({"to": rcpt, "reason": "application_policy_or_status"})
                continue

        sent_dt = _parse_ts(orig.get("sent_or_received_at", ""))
        if not sent_dt:
            continue
        age_days = (now - sent_dt).total_seconds() / 86400.0
        first_name = (orig.get("recipient_name") or "").split()[0] if orig.get("recipient_name") else "there"
        subj = orig.get("subject", "")
        re_subj = subj if subj.lower().startswith("re:") else f"Re: {subj}"

        if age_days >= day_touch_3 and (rcpt, "outreach_followup_day7") not in existing_followups:
            body = build_contextual_followup_body(first_name, "day7", orig.get("classification", ""), job=job, candidate_name=candidate_name)
            res = queue_outbound_email(
                store,
                recipient_email=rcpt,
                recipient_name=orig.get("recipient_name", ""),
                subject=re_subj,
                body=body,
                job_id=orig.get("job_id", ""),
                classification="outreach_followup_day7",
                facts_used=orig.get("facts_used", []),
                in_reply_to=orig_msgid,
                auto_approve=False,
            )
            queued.append({"email_id": res["email_id"], "to": rcpt, "touch": "day7", "score": res["mail_score"]})
            existing_followups.add((rcpt, "outreach_followup_day7"))
            followup_counts[rcpt] = followup_counts.get(rcpt, 0) + 1

        elif age_days >= day_touch_2 and (rcpt, "outreach_followup_day3") not in existing_followups:
            body = build_contextual_followup_body(first_name, "day3", orig.get("classification", ""), job=job, candidate_name=candidate_name)
            res = queue_outbound_email(
                store,
                recipient_email=rcpt,
                recipient_name=orig.get("recipient_name", ""),
                subject=re_subj,
                body=body,
                job_id=orig.get("job_id", ""),
                classification="outreach_followup_day3",
                facts_used=orig.get("facts_used", []),
                in_reply_to=orig_msgid,
                auto_approve=False,
            )
            queued.append({"email_id": res["email_id"], "to": rcpt, "touch": "day3", "score": res["mail_score"]})
            existing_followups.add((rcpt, "outreach_followup_day3"))
            followup_counts[rcpt] = followup_counts.get(rcpt, 0) + 1

    if queued:
        store.log_event("followups_queued", f"Drafted {len(queued)} job-seeking follow-up(s) into Outbox Pending (approval required)")
    return {"checked": len(sent_primary), "queued_followups": queued, "suppressed": suppressed}


class BackgroundAutomation:
    """Dedicated mailbox-only daemon thread for periodic inbox polling & follow-up drafting."""

    def __init__(self, store: EmploymaxingStore):
        self.store = store
        self.cfg_path = store.data_dir / "automation-config.json"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_run_at = ""
        self.last_result: dict = {}

    def get_config(self) -> dict:
        cfg = {
            "enabled": True,
            "interval_minutes": 15,
            "auto_followup_drafts": True,
            "followup_policy": "contextual",
            "max_followups": 2,
        }
        if self.cfg_path.exists():
            try:
                cfg.update(json.loads(self.cfg_path.read_text(encoding="utf-8")))
            except Exception:
                pass
        cfg["last_run_at"] = self.last_run_at
        cfg["last_result"] = self.last_result
        return cfg

    def save_config(self, updates: dict) -> dict:
        cfg = self.get_config()
        for k in ("enabled", "interval_minutes", "auto_followup_drafts", "followup_policy", "max_followups"):
            if k in updates:
                cfg[k] = updates[k]
        clean = {
            "enabled": bool(cfg["enabled"]),
            "interval_minutes": max(2, int(cfg["interval_minutes"])),
            "auto_followup_drafts": bool(cfg["auto_followup_drafts"]),
            "followup_policy": str(cfg.get("followup_policy", "contextual")),
            "max_followups": max(0, int(cfg.get("max_followups", 2))),
        }
        self.cfg_path.write_text(json.dumps(clean, indent=2), encoding="utf-8")
        return self.get_config()

    def run_once(self) -> dict:
        res = {"inbox": None, "followups": None}
        cfg = self.get_config()
        try:
            if load_active_mail_config(self.store).get("provider"):
                res["inbox"] = scan_inbox(self.store, days=7, limit=30)
        except Exception as ex:
            res["inbox"] = {"error": str(ex)}
        if cfg.get("auto_followup_drafts", True) and cfg.get("followup_policy") != "none":
            try:
                res["followups"] = generate_due_followups(self.store, max_followups=int(cfg.get("max_followups", 2)))
            except Exception as ex:
                res["followups"] = {"error": str(ex)}
        self.last_run_at = self.store._now()
        self.last_result = res
        return res

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        self._stop.wait(10.0)
        while not self._stop.is_set():
            cfg = self.get_config()
            if cfg.get("enabled"):
                self.run_once()
            self._stop.wait(max(120.0, float(cfg.get("interval_minutes", 15)) * 60.0))

    def stop(self):
        self._stop.set()
