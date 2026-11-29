#!/usr/bin/env python3
"""
test_v2_plan.py - Comprehensive V2 Verification Suite covering:
  - All 13 observed-weakness regressions (Section 23.4)
  - All 7 end-to-end Acceptance Scenarios A through G (Section 26)
  - SSRF protection & Loopback Host/Origin hardening (Section 22)
  - Connectors (Greenhouse, Lever Global & EU, Ashby Hybrid/isListed, JSON-LD @graph)
  - Separate Job Activity vs. Application Status + Funnel & Source Analytics
Run via: python3 -m unittest discover -s tests -v
"""

import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
for p in (str(REPO_ROOT), str(REPO_ROOT / "shared" / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from employmaxing.ats import map_files_to_upload_controls, match_plan_to_descriptors
from employmaxing.connectors import (
    AshbyConnector,
    ConnectorError,
    GreenhouseConnector,
    JsonLdJobPostingConnector,
    LeverConnector,
)
from employmaxing.form_filler import build_transparent_form_plan, record_submission_receipt
from employmaxing.mailbox import ingest_bridge_inbox_messages
from employmaxing.scheduler import generate_due_followups
from employmaxing.security import SSRFBlockedError, validate_safe_external_url
from employmaxing.server import make_handler
from employmaxing.services.analytics import build_career_analytics
from employmaxing.services.application_prep import ApplicationPreparationService
from employmaxing.services.matching import MatchingService
from employmaxing.services.source_registry import SourceRegistryService
from employmaxing.services.verification import verify_job_against_source
from employmaxing.store import EmploymaxingStore
from employmaxing.workers.task_queue import claim_next_task, enqueue_task, get_task, reclaim_expired_leases
from employmaxing.workers.runner import DiscoveryWorker
from optimizer import audit_job_posting, compute_years_experience


class TestEmploymaxingV2Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = EmploymaxingStore(self.root / "data")

    def tearDown(self):
        self.tmp.cleanup()

    # ------------------------------------------------------------------
    # Section 11.7 & 23.4 #1: Fact Versioning & Consent Revocation
    # ------------------------------------------------------------------
    def test_fact_versioning_resets_consent_on_changed_value_and_revocation_flags_drafts(self):
        # 1. Insert fact `work_history / current_title / Designer` from source A
        fid = self.store.upsert_fact("work_history", "current_title", "Designer", source="resume:cv.pdf")
        self.assertEqual(self.store.list_facts()[0]["consent_status"], "pending_review")

        # 2. Approve it
        self.store.set_fact_consent(fid, "approved")
        self.assertEqual(self.store.list_facts()[0]["consent_status"], "approved")

        # Queue a draft email using fact `fid`
        eid = self.store.record_email({
            "direction": "outbound_draft",
            "recipient_email": "hiring@studio.example",
            "subject": "designer role",
            "body": "Hello",
            "facts_used": [fid],
            "status": "pending_approval",
        })

        # 3. Re-import source A with a CHANGED value `Senior Designer`
        fid2 = self.store.upsert_fact("work_history", "current_title", "Senior Designer", source="resume:cv.pdf")
        self.assertEqual(fid, fid2)

        # 4. Confirm the new value is `pending_review` (NEVER inherits old approval!)
        current = self.store.list_facts()[0]
        self.assertEqual(current["fact_value"], "Senior Designer")
        self.assertEqual(current["consent_status"], "pending_review")
        self.assertEqual(current["version_number"], 2)

        # 5. Confirm previous approved version remains auditable as `superseded` AND draft using it is flagged `needs_review`
        versions = self.store.list_fact_versions(fid)
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0]["version_number"], 2)
        self.assertEqual(versions[0]["consent_status"], "pending_review")
        self.assertEqual(versions[1]["version_number"], 1)
        self.assertEqual(versions[1]["fact_value"], "Designer")
        self.assertEqual(versions[1]["consent_status"], "superseded")

        mail_after = self.store.list_emails()[0]
        self.assertEqual(mail_after["id"], eid)
        self.assertEqual(mail_after["status"], "needs_review")

    # ------------------------------------------------------------------
    # Scenario A & Section 23.4 #2, #3, #4, #5: Safe Unknown Defaults
    # ------------------------------------------------------------------
    def test_scenario_a_onboarding_unknown_defaults_and_no_invented_experience(self):
        # Missing dates return `None` (NEVER 5!)
        self.assertIsNone(compute_years_experience("Designer at StudioWorks | Portfolio Lead"))
        self.assertIsNone(compute_years_experience(""))

        # Unverified employer source is NEVER reported as verified
        jp = self.root / "unverified_job.md"
        jp.write_text("# Motion Designer\nCreate storyboards and Figma prototypes in After Effects.\n", encoding="utf-8")
        audit = audit_job_posting(jp)  # default `on_company_ats="unknown"`
        self.assertEqual(audit["status"], "unverified")
        self.assertNotEqual(audit["status"], "verified_active")

        # Live server Scenario A onboarding test
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            onb0 = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/onboarding/status").read().decode())
            self.assertEqual(onb0["defaults"]["country"], "")
            self.assertEqual(onb0["defaults"]["work_auth"], "unknown")
            self.assertEqual(onb0["defaults"]["sponsorship"], "unknown")

            resume_md = "# Kavya Rao\nkavya@example.org | +91 98400 12345\n\n## Skills\nFigma, Blender, After Effects, Storyboarding\n"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/onboarding/upload-and-extract",
                data=json.dumps({"resume_filename": "kavya.md", "resume_b64": base64.b64encode(resume_md.encode()).decode()}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            ext = json.loads(urllib.request.urlopen(req).read().decode())
            self.assertTrue(all(f["consent_status"] == "pending_review" for f in ext["facts"]))

            # Complete onboarding leaving country, work_auth, sponsorship unanswered (`unknown`)
            comp_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/onboarding/complete",
                data=json.dumps({
                    "full_name": "Kavya Rao",
                    "email": "kavya@example.org",
                    "work_auth": "unknown",
                    "sponsorship": "unknown",
                    "country": "",
                    "approve_all_extracted": True,
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            comp = json.loads(urllib.request.urlopen(comp_req).read().decode())
            self.assertTrue(comp["profile_version_id"].startswith("profile-"))

            # Verify no fake `work_authorization` or `requires_sponsorship` or `country` fact was invented!
            fact_keys = {f["fact_key"] for f in self.store.list_facts()}
            self.assertNotIn("work_authorization", fact_keys)
            self.assertNotIn("requires_sponsorship", fact_keys)
            self.assertNotIn("country", fact_keys)
            prefs = self.store.load_preferences_json()
            self.assertEqual(prefs["eligibility"]["work_authorisation"], "unknown")
            self.assertEqual(prefs["eligibility"]["requires_sponsorship"], "unknown")
        finally:
            srv.shutdown()
            srv.server_close()

    # ------------------------------------------------------------------
    # Scenario B & C + Section 23.4 #6, #7, #8: Connectors, Idempotent Scan,
    # Changed Description Version, Empty vs Broken Source, Timeout Safety
    # ------------------------------------------------------------------
    def test_scenarios_b_and_c_connectors_dedup_versioning_and_timeout_safety(self):
        gh_json = (FIXTURES / "greenhouse_board.json").read_text(encoding="utf-8")
        lev_json = (FIXTURES / "lever_postings.json").read_text(encoding="utf-8")
        ash_json = (FIXTURES / "ashby_board.json").read_text(encoding="utf-8")
        jld_html = (FIXTURES / "jsonld_graph.html").read_text(encoding="utf-8")

        state = {"gh_body": gh_json, "fail_timeout": False}

        def fixture_transport(url, headers=None, params=None):
            if state["fail_timeout"]:
                raise ConnectorError("timeout", "Simulated upstream timeout")
            if "boards-api.greenhouse.io/v1/boards/emptyboard/jobs" in url:
                return 200, {}, json.dumps({"jobs": []})
            if "boards-api.greenhouse.io/v1/boards/examplestudio/jobs" in url:
                return 200, {}, state["gh_body"]
            if "api.eu.lever.co/v0/postings/studioworks" in url:
                return 200, {}, lev_json
            if "api.ashbyhq.com/posting-api/job-board/ExampleStudio" in url:
                return 200, {}, ash_json
            if "graphcorp.example/careers" in url:
                return 200, {}, jld_html
            return 404, {}, "Not found"

        # Unit check Ashby `workplaceType` = Hybrid (even when `isRemote: true`) & `isListed: false` filtering
        ash_res = AshbyConnector(fixture_transport).fetch_jobs({"source_key": "ExampleStudio"})
        self.assertEqual(len(ash_res["items"]), 1)  # unlisted job skipped!
        self.assertEqual(ash_res["items"][0]["workplace_type"], "hybrid")
        self.assertEqual(ash_res["items"][0]["salary_currency"], "INR")

        # Unit check Lever EU instance & missing salary stays `None` (NOT 0!)
        lev_res = LeverConnector(fixture_transport).fetch_jobs({"source_key": "studioworks", "region_or_instance": "eu"})
        self.assertEqual(len(lev_res["items"]), 1)
        self.assertIsNone(lev_res["items"][0]["salary_min"])
        self.assertEqual(lev_res["items"][0]["region_or_instance"], "eu")

        # Unit check JSON-LD `@graph` + list `@type` + TELECOMMUTE + relative URL
        jld_res = JsonLdJobPostingConnector(fixture_transport).fetch_jobs({"base_url": "https://graphcorp.example/careers"})
        self.assertEqual(len(jld_res["items"]), 1)
        self.assertEqual(jld_res["items"][0]["workplace_type"], "remote")
        self.assertEqual(jld_res["items"][0]["job_url"], "https://graphcorp.example/careers/visual-systems-designer")

        # Scenario B: Source Registry — distinguish `test_succeeded` vs `test_empty` vs `timeout`
        reg = SourceRegistryService(self.store, transport=fixture_transport)
        emp = reg.add_employer({"name": "Example Studio", "canonical_domain": "examplestudio.com", "priority": "high"})
        src_gh = reg.add_source({"employer_id": emp["id"], "source_type": "greenhouse", "source_key": "examplestudio"})
        src_empty = reg.add_source({"employer_id": emp["id"], "source_type": "greenhouse", "source_key": "emptyboard"})

        t_ok = reg.test_source(src_gh["id"])
        self.assertTrue(t_ok["ok"])
        self.assertEqual(t_ok["discovery_state"], "test_succeeded")
        self.assertEqual(t_ok["records_returned"], 2)

        t_emp = reg.test_source(src_empty["id"])
        self.assertTrue(t_emp["ok"])
        self.assertEqual(t_emp["discovery_state"], "test_empty")
        self.assertEqual(t_emp["records_returned"], 0)

        # Scenario C: Repeated scan is 100% idempotent (zero duplicate canonical jobs!)
        scan1 = reg.scan_source(src_gh["id"])
        self.assertEqual(scan1["run"]["jobs_created"], 2)
        self.assertEqual(len(self.store.list_jobs()), 2)

        scan2 = reg.scan_source(src_gh["id"])
        self.assertEqual(scan2["run"]["jobs_created"], 0)
        self.assertEqual(scan2["run"]["jobs_updated"], 0)
        self.assertEqual(len(self.store.list_jobs()), 2)

        # Mutate description of job 9001 -> creates Version 2 without duplicating the job!
        modified = json.loads(gh_json)
        modified["jobs"][0]["content"] += "<p>Updated requirement: Unreal Engine Sequencer.</p>"
        state["gh_body"] = json.dumps(modified)
        scan3 = reg.scan_source(src_gh["id"])
        self.assertEqual(scan3["run"]["jobs_created"], 0)
        self.assertEqual(scan3["run"]["jobs_updated"], 1)
        self.assertEqual(len(self.store.list_jobs()), 2)
        j9001 = self.store.find_job_by_source_identity("greenhouse", "examplestudio", "9001")
        self.assertEqual(len(self.store.list_job_versions(j9001["id"])), 2)
        self.assertEqual(j9001["active_status"], "verified_active")

        # Regression #6: Connector timeout NEVER marks active jobs closed!
        state["fail_timeout"] = True
        scan_fail = reg.scan_source(src_gh["id"])
        self.assertFalse(scan_fail["ok"])
        self.assertEqual(scan_fail["error_code"], "timeout")
        j9001_after = self.store.get_job(j9001["id"])
        self.assertEqual(j9001_after["active_status"], "verified_active")

        # Also verify single-job verification keeps status unchanged on timeout
        ver_timeout = verify_job_against_source(self.store, j9001["id"], transport=fixture_transport)
        self.assertFalse(ver_timeout["verified_now"])
        self.assertEqual(self.store.get_job(j9001["id"])["active_status"], "verified_active")

    # ------------------------------------------------------------------
    # Scenario D: Eligibility vs Fit Separation + Evidence & Portfolio
    # ------------------------------------------------------------------
    def test_scenario_d_eligibility_and_evidence_matching(self):
        # Candidate in India, skills in Figma/Blender/Storyboarding, `work_authorisation` = `unknown`
        self.store.upsert_fact("skill", "design_tools", "Figma, Blender, After Effects, Storyboarding, Design Systems", source="user", consent_status="approved", user_verified=True)
        self.store.upsert_fact("achievement", "win_1", "Delivered 2D/3D product workflows and storyboards across 12 releases", source="user", consent_status="approved", user_verified=True)
        self.store.upsert_portfolio_item({
            "title": "Interactive Storyboard & Design System Kit",
            "url_or_path": "https://portfolio.example/kit",
            "role_performed": "Lead Product Designer",
            "tools_csv": "Figma, Blender, Storyboarding",
            "job_families_csv": "Product Design, Motion",
            "share_permission": "approved",
        })
        self.store.save_preferences_json({
            "target_roles": ["Senior Product Designer"],
            "locations": {"preferred_countries": ["India"], "preferred_cities": ["Bengaluru"], "remote_scope": ["India"], "relocation_willingness": "no"},
            "work_modes": ["remote", "hybrid"],
            "employment_types": ["full_time"],
            "salary": {"minimum": 2000000, "currency": "INR", "period": "annual"},
            "eligibility": {"work_authorisation": "unknown", "requires_sponsorship": "unknown", "country": "India"},
            "dealbreakers": [],
            "excluded_employers": [],
        })
        self.store.create_profile_version()

        # Job 1: Strong capability fit in India, salary not published, work_auth unknown -> `needs_review` + high fit (`B` or `A`)
        self.store.upsert_job({
            "id": "job-clear-fit",
            "company": "Example Studio",
            "role": "Senior Product Designer",
            "location": "Remote - India",
            "workplace_type": "remote",
            "description_plain": "## Responsibilities\n- Design 2D/3D product workflows and storyboards in Figma and Blender\n## Requirements\n- Strong Figma and design systems portfolio",
            "active_status": "verified_active",
        })
        # Job 2: Hard location/work-mode failure (Onsite in New York, US) -> `ineligible` + `Exclude`
        self.store.upsert_job({
            "id": "job-ineligible",
            "company": "US Corp",
            "role": "Senior Product Designer",
            "location": "New York, United States",
            "workplace_type": "onsite",
            "description_plain": "Onsite 5 days in New York. Must be US resident.",
            "active_status": "verified_active",
        })
        # Job 3: Ambiguous / low overlap role -> low fit, unknown work_auth held for review
        self.store.upsert_job({
            "id": "job-ambiguous",
            "company": "Kernel Co",
            "role": "Embedded Firmware Engineer",
            "location": "",
            "workplace_type": "unknown",
            "description_plain": "## Requirements\n- 8 years bare-metal Rust and VHDL FPGA synthesis",
            "active_status": "unverified",
        })

        matcher = MatchingService(self.store)
        m1 = matcher.assess_job("job-clear-fit")
        m2 = matcher.assess_job("job-ineligible")
        m3 = matcher.assess_job("job-ambiguous")

        self.assertGreaterEqual(m1["fit_score"], 75)
        self.assertEqual(m1["eligibility_status"], "needs_review")  # work_auth is unknown, NOT invented!
        self.assertIn(m1["fit_tier"], {"A", "B"})
        self.assertTrue(len(m1["portfolio_ids"]) >= 1)
        self.assertTrue(any(ev["match_strength"] == "strong" and ev["candidate_fact_ids"] for ev in m1["evidence"]))

        self.assertEqual(m2["eligibility_status"], "ineligible")
        self.assertEqual(m2["fit_tier"], "Exclude")

        self.assertLess(m3["fit_score"], m1["fit_score"])
        self.assertEqual(m3["eligibility_status"], "needs_review")

        # Test ApplicationPreparationService + Backup Archive
        prep = ApplicationPreparationService(self.store).prepare_application_workspace("job-clear-fit")
        self.assertEqual(prep["application"]["status"], "Preparing")
        self.assertIn("ats_readability", prep["resume_diagnostics"]["categories"])
        bak = self.store.create_backup()
        self.assertTrue(Path(bak["backup_path"]).exists())

    # ------------------------------------------------------------------
    # Scenario E & Section 23.4 #11, #12, #13: ATS Confidence Ranking,
    # Ambiguity Rejection, Label-Mapped Uploads & Manual Submission Only
    # ------------------------------------------------------------------
    def test_scenario_e_ats_field_confidence_ambiguity_and_file_label_mapping(self):
        self.store.upsert_fact("identity", "name", "Kavya Rao", source="user", consent_status="approved", planned_usage="form_fill", user_verified=True)
        self.store.upsert_fact("contact", "email", "kavya@example.org", source="user", consent_status="approved", planned_usage="form_fill", user_verified=True)
        self.store.upsert_fact("contact", "phone", "+91 98400 12345", source="user", consent_status="approved", planned_usage="form_fill", user_verified=True)
        self.store.upsert_job({"id": "job-form-1", "company": "Studio", "role": "Designer", "url": "https://jobs.ashbyhq.com/studio/1"})

        plan = build_transparent_form_plan(self.store, "job-form-1")
        # Unknown work_auth & sponsorship are in `unanswered_questions`, NEVER auto-filled!
        planned_names = {f["field"] for f in plan["field_plan"]}
        self.assertNotIn("Authorized to Work", planned_names)
        self.assertNotIn("Years of Experience", planned_names)
        self.assertGreaterEqual(len(plan["unanswered_questions"]), 2)

        # Simulated DOM descriptors:
        # - Clear Email input
        # - TWO ambiguous duplicate "Phone Number" inputs (must NOT guess!)
        # - Low-confidence placeholder-only input + "Emergency Contact Phone" trap
        descriptors = [
            {"tag": "INPUT", "type": "email", "name": "email", "id": "email", "label_text": "Email Address"},
            {"tag": "INPUT", "type": "tel", "name": "phone_a", "id": "p1", "label_text": "Phone"},
            {"tag": "INPUT", "type": "tel", "name": "phone_b", "id": "p2", "label_text": "Phone"},
            {"tag": "INPUT", "type": "text", "name": "custom_q", "id": "q1", "placeholder": "linkedin", "label_text": "Tell us a fun fact"},
        ]
        plan_with_li = plan["field_plan"] + [{"field": "LinkedIn URL", "selectors": ["linkedin"], "value": "https://linkedin.com/in/kavya"}]
        matched = match_plan_to_descriptors(plan_with_li, descriptors)

        filled_map = {a["field"]: a for a in matched["assignments"]}
        review_map = {r["field"]: r["reason"] for r in matched["needs_review"]}

        self.assertIn("Email", filled_map)
        self.assertNotIn("Phone", filled_map)
        self.assertEqual(review_map.get("Phone"), "ambiguous_multiple_fields")
        self.assertNotIn("LinkedIn URL", filled_map)
        self.assertEqual(review_map.get("LinkedIn URL"), "low_confidence")

        # File upload controls in REVERSE order (Cover Letter is index 0, Resume is index 1!)
        file_controls = [
            {"node_id": 101, "name": "cover_letter_file", "label_text": "Upload Cover Letter (PDF)"},
            {"node_id": 202, "name": "resume_file", "label_text": "Resume / CV *"},
        ]
        files = [
            {"label": "Resume / CV", "path": "/tmp/resume.pdf"},
            {"label": "Cover Letter", "path": "/tmp/cover-letter.pdf"},
        ]
        fmap = map_files_to_upload_controls(files, file_controls)
        by_lbl = {m["label"]: m["node_id"] for m in fmap["mapped"]}
        self.assertEqual(by_lbl["Resume / CV"], 202)
        self.assertEqual(by_lbl["Cover Letter"], 101)

        # Confirm application is NOT marked Submitted until explicit user receipt!
        app_before = self.store.get_application("job-form-1")
        self.assertNotEqual(app_before["status"], "Submitted")
        record_submission_receipt(self.store, "job-form-1", confirmation_ref="CONF-8821", submission_id=plan["id"], effort_minutes=20)
        app_after = self.store.get_application("job-form-1")
        self.assertEqual(app_after["status"], "Submitted")
        self.assertEqual(app_after["confirmation_ref"], "CONF-8821")

        # Verify career analytics funnel & effort metric
        an = build_career_analytics(self.store)
        self.assertEqual(an["funnel"]["submitted"], 1)
        self.assertAlmostEqual(an["effort"]["total_hours_logged"], 0.33, places=2)

    # ------------------------------------------------------------------
    # Scenario F & Section 23.4 #9, #10: Exact Email Reply Matching,
    # Follow-Up Suppression & Zero Sales Jargon
    # ------------------------------------------------------------------
    def test_scenario_f_exact_email_matching_and_job_seeking_followups(self):
        self.store.upsert_job({"id": "job-mail-1", "company": "Linear", "role": "Product Designer", "stage": "Submitted"})
        old_ts = (datetime.now() - timedelta(days=4)).strftime("%Y-%m-%d %H:%M:%S")

        # Outbound message 1 to `alex@linear.app`
        self.store.record_email({
            "direction": "outbound_sent",
            "status": "sent",
            "job_id": "job-mail-1",
            "recipient_name": "Alex Rivera",
            "recipient_email": "alex@linear.app",
            "subject": "Product Designer application",
            "body": "Hi Alex, sharing my portfolio for the Product Designer role.",
            "message_id": "<msg-1@local>",
            "classification": "outreach_touch_1",
            "sent_or_received_at": old_ts,
        })
        # Outbound message 2 to `sam@other.io` — meanwhile `not_sam@other.io` replied (substring trap!)
        self.store.record_email({
            "direction": "outbound_sent",
            "status": "sent",
            "recipient_name": "Sam Lee",
            "recipient_email": "sam@other.io",
            "subject": "Design role inquiry",
            "body": "Hi Sam, interested in your design opening.",
            "message_id": "<msg-2@local>",
            "classification": "outreach_touch_1",
            "sent_or_received_at": old_ts,
        })
        # `not_sam@other.io` contains substring `sam@other.io`! Old code falsely suppressed `sam@other.io`!
        self.store.record_email({
            "direction": "inbound_reply",
            "sender_email": "not_sam@other.io",
            "recipient_email": "me@example.org",
            "subject": "Unrelated",
            "body": "Hello",
            "message_id": "<in-unrelated@other.io>",
            "classification": "unknown",
        })

        # Import genuine reply from `alex@linear.app`
        ingested = ingest_bridge_inbox_messages(self.store, [{
            "from": "Alex Rivera <alex@linear.app>",
            "subject": "Re: Product Designer application - Interview Invitation",
            "body": "Let's schedule an interview on calendly.com/linear/30min!",
            "message_id": "<reply-alex@linear.app>",
            "in_reply_to": "<msg-1@local>",
        }])
        self.assertEqual(len(ingested), 1)
        self.assertEqual(ingested[0]["classification"], "interview_invite")

        # Generate follow-ups: `alex@linear.app` MUST be suppressed; `sam@other.io` MUST get a job-seeking draft!
        fup = generate_due_followups(self.store)
        queued_rcpts = [q["to"] for q in fup["queued_followups"]]
        self.assertNotIn("alex@linear.app", queued_rcpts)
        self.assertIn("sam@other.io", queued_rcpts)

        # Verify zero B2B sales jargon in follow-up draft & status is `pending_approval`
        draft = next(e for e in self.store.list_emails() if e["id"] == fup["queued_followups"][0]["email_id"])
        self.assertEqual(draft["status"], "pending_approval")
        self.assertNotIn("scaling reliability or delivery speed", draft["body"].lower())
        self.assertNotIn("3-bullet breakdown", draft["body"].lower())

    # ------------------------------------------------------------------
    # Scenario G: Durable Task Queue Lease Expiry & Crash Recovery
    # ------------------------------------------------------------------
    def test_scenario_g_worker_crash_lease_recovery(self):
        reg = SourceRegistryService(
            self.store,
            transport=lambda url, h=None, p=None: (200, {}, json.dumps({"jobs": []})),
        )
        emp = reg.add_employer({"name": "RecoverCo"})
        src = reg.add_source({"employer_id": emp["id"], "source_type": "greenhouse", "source_key": "recoverco"})

        task = enqueue_task(self.store, "scan_source", {"source_id": src["id"]})
        # Deduplication check: enqueueing same task while queued returns identical task ID
        task_dup = enqueue_task(self.store, "scan_source", {"source_id": src["id"]})
        self.assertEqual(task["id"], task_dup["id"])

        # Worker 1 claims task with a short lease, then "crashes" without completing
        claimed = claim_next_task(self.store, "worker-crashed", lease_seconds=5)
        self.assertEqual(claimed["status"], "running")

        # Backdate `lease_expires_at` to simulate lease expiration
        past = (datetime.now() - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
        with self.store._conn() as conn:
            conn.execute("UPDATE tasks SET lease_expires_at=? WHERE id=?", (past, task["id"]))

        reclaimed_count = reclaim_expired_leases(self.store)
        self.assertEqual(reclaimed_count, 1)
        self.assertEqual(get_task(self.store, task["id"])["status"], "retry_wait")

        # Worker 2 starts up and cleanly completes the reclaimed task!
        w2 = DiscoveryWorker(
            self.store,
            transport=lambda url, h=None, p=None: (200, {}, json.dumps({"jobs": []})),
        )
        out = w2.process_one_task()
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(get_task(self.store, task["id"])["status"], "succeeded")

    # ------------------------------------------------------------------
    # Section 22: SSRF Protection & Untrusted Host/Origin Rejection
    # ------------------------------------------------------------------
    def test_ssrf_and_local_api_host_origin_hardening(self):
        for bad_url in (
            "http://127.0.0.1:8787/api/health",
            "https://127.0.0.1/secret",
            "https://localhost/admin",
            "https://169.254.169.254/latest/meta-data/",
            "https://10.0.0.5/internal",
            "https://192.168.1.1/router",
            "file:///etc/passwd",
            "https://user:pass@example.com/jobs",
        ):
            with self.assertRaises(SSRFBlockedError, msg=f"Should block {bad_url}"):
                validate_safe_external_url(bad_url)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            # Reject DNS-rebinding Host header
            req_host = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/health",
                headers={"Host": "evil-rebind.example.com"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_h:
                urllib.request.urlopen(req_host)
            self.assertEqual(ctx_h.exception.code, 403)
            ctx_h.exception.close()

            # Reject cross-site POST from untrusted Origin
            req_orig = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/backup",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_o:
                urllib.request.urlopen(req_orig)
            self.assertEqual(ctx_o.exception.code, 403)
            ctx_o.exception.close()

            # Also verify v1.5 -> v2.0 SQLite migration preserves pre-existing rows & backfills fact versions
            v1_dir = self.root / "legacy_v1_upgrade"
            v1_dir.mkdir(parents=True)
            import sqlite3
            conn = sqlite3.connect(str(v1_dir / "employmaxing.db"))
            conn.executescript((REPO_ROOT / "employmaxing" / "migrations" / "0001_initial_schema.sql").read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO profile_facts (category, fact_key, fact_value, source, consent_status, planned_usage, discovered_at) VALUES ('identity', 'name', 'Legacy User', 'resume:old.pdf', 'approved', 'resume,form_fill', '2026-11-01 10:00:00')"
            )
            conn.commit()
            conn.close()
            upgraded_store = EmploymaxingStore(v1_dir)
            self.assertEqual(upgraded_store.get_schema_version(), 2)
            facts = upgraded_store.list_facts()
            self.assertEqual(len(facts), 1)
            self.assertEqual(facts[0]["fact_value"], "Legacy User")
            self.assertEqual(len(upgraded_store.list_fact_versions(facts[0]["id"])), 1)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
