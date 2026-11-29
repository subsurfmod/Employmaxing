# EMPLOYMAXING v2.0

[![CI](https://github.com/subsurfmod/Employmaxing/actions/workflows/ci.yml/badge.svg)](https://github.com/subsurfmod/Employmaxing/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](./LICENSE)
[![Release](https://img.shields.io/badge/Release-v2.0.0-C8FF2E?labelColor=111111)](https://github.com/subsurfmod/Employmaxing/releases/tag/v2.0.0)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-Antigravity_%7C_Claude_Code-FFE135?labelColor=111111)](./SKILL.md)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-4D8BFF?labelColor=111111)](https://www.python.org/)
[![Local First](https://img.shields.io/badge/Storage-Local_SQLite_%2B_Explicit_Consent-111111)](./employmaxing/store.py)

> **Local-First Job Discovery, Evidence-Backed Matching, Verified Application Preparation & Career Decision Centre** (`GPL-3.0-or-later`).
>
> Configure your verified profile once, register target employers (Greenhouse, Lever Global & EU, Ashby, and Schema.org `JobPosting` JSON-LD career pages), run scheduled or on-demand discovery scans, inspect explainable eligibility and fit evidence, prepare fact-traceable resumes/portfolios/forms, and learn from your real application outcomes.

---

## Visual Preview (Neo-Brutalist Local Decision Centre)

![Employmaxing First-Time Get Started Wizard](docs/images/00-get-started.png)
![Employmaxing Command Overview](docs/images/01-overview.png)
![Employmaxing Information and Consent Ledger](docs/images/02-info-consent.png)
![Employmaxing Potential Jobs and Applied Jobs](docs/images/04-jobs-apps.png)
![Employmaxing Complex ATS Form Fills](docs/images/06-complex-forms.png)

---

## What's New in V2.0

1. **Automated Employer & Job-Board Discovery Engine (`employmaxing/connectors/`, `employmaxing/services/source_registry.py`)**
   - Persistent `employers`, `job_sources`, `source_runs`, `raw_job_postings`, `job_observations`, and `job_versions` tables managed via numbered SQLite migrations (`employmaxing/migrations/`).
   - Documented public connectors for **Greenhouse**, **Lever (Global & EU)**, **Ashby** (correctly distinguishing `workplaceType` `Remote` / `Hybrid` / `OnSite` and `isListed`), and **Schema.org `JobPosting` JSON-LD** (`@graph`, arrays, `TELECOMMUTE`, `baseSalary`).
   - Safe 1-page employer board auto-detection (`discover_employer_source`) with SSRF protection (`employmaxing/security.py`).
   - Staged 4-level deduplication (`exact_source_id` → `canonical_url` → `requisition_identity` → `possible_duplicate` fingerprint linking without over-merging separate locations/departments).
   - Durable, crash-recoverable SQLite task queue & worker (`./bin/employmaxing worker`) with expiring task leases and exponential backoff.

2. **Versioned Fact Provenance & Usage-Scoped Consent (`employmaxing/store.py`)**
   - Immutable `profile_fact_versions` history and `candidate_profile_versions` snapshots.
   - Changed extracted values automatically create a new revision and reset `consent_status` to `pending_review` — an updated value never inherits stale approval.
   - Revoking a fact automatically marks unsent email drafts and unsubmitted form plans referencing that fact as `needs_review`.
   - `unknown` is preserved as a first-class state for country, work authorisation, sponsorship, salary, and missing employment dates.

3. **Separate Eligibility, Explainable 6-Dimension Fit, & Activity Verification (`employmaxing/services/`)**
   - Hard constraints (`eligible` / `ineligible` / `needs_review`) are evaluated separately from 6-dimension Fit (`Responsibilities`, `Skills`, `Projects`, `Seniority`, `Domain`, `Preferences`), which is kept separate from Freshness/Priority and Job Activity (`verified_active`, `unverified`, `possibly_evergreen`, `closed_or_removed`).
   - Every requirement match records `match_evidence` linking to exact approved `profile_facts` and `portfolio_items` IDs.
   - `applications` status (`Shortlisted`, `Preparing`, `Ready for Submission`, `Submitted`, `Interviewing`, `Offer`) is stored separately from `jobs.active_status`.

4. **Confidence-Scored ATS Form Preparation & Read-Back Verification (`employmaxing/ats/`, `employmaxing/form_filler.py`)**
   - Platform adapters (`Greenhouse`, `Lever`, `Ashby`, `Workday`, `BambooHR`, `SmartRecruiters`, `Generic`) with explicit limitation disclosures.
   - Scores DOM field descriptors by confidence (`>=65`), leaves ambiguous/tied fields blank for human review, maps Resume vs. Cover Letter uploads by control label (never blind index), replaces fixed sleeps with condition-based readiness polling, verifies filled values by reading back from the DOM, and requires explicit manual submission confirmation (`mark-submitted`).

5. **Exact-Thread Communications & Real Funnel Analytics (`employmaxing/mailbox.py`, `employmaxing/scheduler.py`, `employmaxing/services/analytics.py`)**
   - Exact normalized email address and `Message-ID`/`In-Reply-To` thread linking, explainable reply confidence, out-of-office/stage follow-up suppression, and genuine job-seeking follow-up drafts (`pending_approval` by default).
   - Conversion funnel (`Discovered -> Verified Active -> Eligible -> Shortlisted -> Prepared -> Submitted -> Recruiter Response -> Interview -> Offer`), per-source metrics, and optional effort tracking (`interviews / hour`).

---

## Privacy & Network Disclosure

Employmaxing stores its SQLite database, resumes, snapshots, and backups locally in `~/.employmaxing` (`chmod 700`) and binds its web UI exclusively to loopback (`127.0.0.1`). When you enable external integrations, network requests occur strictly as follows:
- **Job Discovery Connectors**: HTTP `GET` requests to the public employer job boards you configure (zero personal candidate data is sent).
- **Mail Integration**: Connects to your single chosen mail provider (Mozilla Thunderbird local profile/bridge, OAuth2 Gmail/Microsoft/Yahoo, Proton Bridge, or Custom REST API) to read recruiter replies and send **only** messages you explicitly approve.
- **ATS Browser Autofill**: Fills **only** `approved` `form_fill` facts into the application tab open in your local browser; final submission is always manual.

---

## Installation & Usage

```bash
git clone https://github.com/subsurfmod/Employmaxing.git
cd Employmaxing
./install.sh

# Launch Local Decision Centre (http://127.0.0.1:8787)
./bin/employmaxing serve

# Optional: Run recurring background discovery worker
./bin/employmaxing worker

# Run full offline unit, fixture, scenario & regression test suite
python3 -m unittest discover -s tests -v
```

## License

Licensed under the **GNU General Public License v3.0 or later** ([LICENSE](./LICENSE)). Upstream attribution is preserved in [NOTICE](./NOTICE).
