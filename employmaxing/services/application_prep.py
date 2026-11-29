"""
employmaxing/services/application_prep.py - Evidence-Backed Application Workspace Builder.
- Creates a job-specific workspace (`DATA_DIR/jobs/{job_id}/`) and separate `applications` record.
- Uses ONLY approved `profile_facts` (for the corresponding scope: `resume`, `cover_letter`, `recruiter_email`)
  and approved `portfolio_items`.
- Never invents titles, dates, metrics, or recipient relationships.
Licensed under GNU GPL v3.0.
"""

import json
from pathlib import Path
import sys

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SHARED_SCRIPTS = BASE_DIR / "shared" / "scripts"
if str(SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS))

from employmaxing.services.matching import MatchingService
from employmaxing.services.portfolio import match_portfolio_for_job
from employmaxing.store import EmploymaxingStore
from optimizer import audit_resume


class ApplicationPreparationService:
    def __init__(self, store: EmploymaxingStore):
        self.store = store
        self.matcher = MatchingService(store)

    def prepare_application_workspace(self, job_id: str) -> dict:
        job = self.store.get_job(job_id)
        if not job:
            raise ValueError(f"Job '{job_id}' not found.")

        app = self.store.ensure_application(job_id, initial_status="Preparing")
        if app["status"] in {"Discovered", "Needs Review", "Shortlisted"}:
            app = self.store.update_application(job_id, status="Preparing", event_summary="Started application preparation workspace")

        assessment = self.store.get_latest_match_assessment(job_id) or self.matcher.assess_job(job_id)
        prof_ver = self.store.get_latest_profile_version()

        resume_facts = self.store.list_facts(consent_status="approved", usage_scope="resume")
        cover_facts = self.store.list_facts(consent_status="approved", usage_scope="cover_letter") or resume_facts
        portfolio_recs = match_portfolio_for_job(self.store, job, top_k=3)

        jdir = Path(job.get("folder_path") or (self.store.data_dir / "jobs" / job_id))
        jdir.mkdir(parents=True, exist_ok=True)

        # 1. Seed or preserve job-specific resume.md strictly from master resume / approved facts
        rpath = jdir / "resume.md"
        master_r = self.store.data_dir / "resume" / "resume.md"
        used_resume_fids = [f["id"] for f in resume_facts]

        if not rpath.exists():
            if master_r.exists():
                rpath.write_text(master_r.read_text(encoding="utf-8"), encoding="utf-8")
            else:
                rpath.write_text(self._synthesize_approved_resume_md(resume_facts, portfolio_recs), encoding="utf-8")

        res_diag = audit_resume(
            rpath,
            (jdir / "posting.md") if (jdir / "posting.md").exists() else None,
            autofix=True,
            approved_facts=resume_facts,
        )
        self.store.upsert_job({"id": job_id, "resume_score": res_diag["total_score"]})
        self.store.record_application_artifact(
            app["id"],
            "resume_md",
            str(rpath),
            facts_used=used_resume_fids,
            profile_version_id=prof_ver["id"],
            metadata={"categories": res_diag["categories"]},
        )

        # 2. Evidence-backed Cover Letter draft (never claims unverified facts)
        cl_path = jdir / "cover-letter.md"
        used_cl_fids = []
        if not cl_path.exists():
            cl_text, used_cl_fids = self._draft_evidence_cover_letter(job, cover_facts, portfolio_recs)
            cl_path.write_text(cl_text, encoding="utf-8")
            self.store.record_application_artifact(
                app["id"], "cover_letter_md", str(cl_path), facts_used=used_cl_fids, profile_version_id=prof_ver["id"]
            )

        # 3. Record tailored changelog / provenance summary
        prov_path = jdir / "provenance.json"
        prov_data = {
            "job_id": job_id,
            "application_id": app["id"],
            "profile_version_id": prof_ver["id"],
            "assessment_id": assessment["id"],
            "resume_facts_used": used_resume_fids,
            "cover_letter_facts_used": used_cl_fids,
            "recommended_portfolio": portfolio_recs,
        }
        prov_path.write_text(json.dumps(prov_data, indent=2), encoding="utf-8")

        self.store.log_event(
            "application_prepared",
            f"Prepared application workspace for {job['company']} — {job['role']} (profile {prof_ver['id']})",
            {"job_id": job_id, "application_id": app["id"]},
        )
        return {
            "application": self.store.get_application(app["id"]),
            "assessment": assessment,
            "resume_diagnostics": res_diag,
            "recommended_portfolio": portfolio_recs,
            "provenance": prov_data,
        }

    @staticmethod
    def _synthesize_approved_resume_md(facts: list[dict], portfolio_recs: list[dict]) -> str:
        by_cat: dict[str, list[dict]] = {}
        for f in facts:
            by_cat.setdefault(f["category"], []).append(f)
        name = next((f["fact_value"] for f in by_cat.get("identity", []) if f["fact_key"] == "name"), "Candidate")
        contacts = [f["fact_value"] for f in (by_cat.get("contact", []) + by_cat.get("social_link", [])) if f["fact_key"] in {"email", "phone", "linkedin", "github", "portfolio"}]
        lines = [f"# {name}"]
        if contacts:
            lines.append(" | ".join(contacts))
        lines.append("")

        if by_cat.get("work_history"):
            lines.append("## Experience")
            for r in by_cat["work_history"]:
                try:
                    wh = json.loads(r["fact_value"])
                    lines.append(f"### {wh.get('title', 'Role')} | {wh.get('company', 'Company')} ({wh.get('dates', '')})")
                except Exception:
                    lines.append(f"### {r['fact_value']}")
            for ach in by_cat.get("achievement", []):
                lines.append(f"- {ach['fact_value']}")
            lines.append("")

        if by_cat.get("skill"):
            lines.append("## Skills")
            lines.append(", ".join(f["fact_value"] for f in by_cat["skill"]))
            lines.append("")

        if portfolio_recs:
            lines.append("## Selected Portfolio")
            for p in portfolio_recs:
                lines.append(f"- **{p['title']}** ({p.get('url_or_path', '')}) - {p['reason']}")
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _draft_evidence_cover_letter(job: dict, facts: list[dict], portfolio_recs: list[dict]) -> tuple[str, list[int]]:
        used_ids = []
        name = ""
        proof_points = []
        for f in facts:
            if f["category"] == "identity" and f["fact_key"] == "name":
                name = f["fact_value"]
                used_ids.append(f["id"])
            elif f["category"] == "achievement" and len(proof_points) < 2:
                proof_points.append(f["fact_value"])
                used_ids.append(f["id"])

        company = job.get("company") or "your team"
        role = job.get("role") or "this role"
        lines = [
            f"Dear {company} Hiring Team,",
            "",
            f"I am applying for the {role} role at {company}.",
            "",
        ]
        if proof_points:
            lines.append("Relevant highlights from my background include:")
            for pt in proof_points:
                lines.append(f"- {pt}")
            lines.append("")
        if portfolio_recs:
            sample = portfolio_recs[0]
            lines.append(f"Relevant work sample: {sample['title']} ({sample.get('url_or_path', '')}) - {sample['reason']}")
            lines.append("")
        lines.append(f"Thank you for reviewing my application. I would welcome the opportunity to discuss how my background aligns with {company}'s needs.")
        if name:
            lines.extend(["", "Best regards,", name])
        return "\n".join(lines) + "\n", used_ids
