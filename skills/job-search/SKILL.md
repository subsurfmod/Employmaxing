---
name: job-search
description: Discover, deduplicate, verify, and rank matching jobs from configured employer boards
argument-hint: "optional role or employer filter"
---

# Job Discovery & Matching Skill (`employmaxing`)

Orchestrates Employmaxing v2.0's persistent local discovery engine (`SourceRegistryService`, `GreenhouseConnector`, `LeverConnector`, `AshbyConnector`, `JsonLdJobPostingConnector`, and `MatchingService`) rather than relying on ad-hoc browser scraping.

## Data Directory

Default local workspace: `~/.employmaxing` (override via `EMPLOYMAXING_DATA_DIR`).

---

## Workflow

### Step 1: Check Profile & Consent Readiness
1. Inspect `~/.employmaxing/master-profile.json` or call `GET http://127.0.0.1:8787/api/onboarding/status`.
2. Verify that the candidate has uploaded a resume and approved core facts. If facts are still in `pending_review`, ask the candidate to review and approve them first (never treat unapproved facts as usable claims).
3. Note any `unknown` eligibility fields (`work_authorisation`, `requires_sponsorship`, `country`, `salary.minimum`) so they can be surfaced clearly.

### Step 2: Check Employer Sources & Worker Status
1. Inspect configured sources (`./bin/employmaxing sources list` or `GET /api/discovery/status`) and worker health (`./bin/employmaxing worker status`).
2. If no employer sources are configured yet:
   - Help the candidate add target employers (`./bin/employmaxing employers add "<Name>" --careers-url <URL>`), which safely probes once for Greenhouse, Lever (Global/EU), Ashby, or Schema.org `JobPosting` JSON-LD feeds.
   - Test each source (`./bin/employmaxing sources test --id <SOURCE_ID>`) and distinguish `test_succeeded` (>0 jobs) from `test_empty` (0 jobs) from errors.
   - Do **not** run automated Google result scrapers or violate third-party site terms.

### Step 3: Trigger or Inspect Discovery Scan
1. Trigger a scan via `./bin/employmaxing discover --once` (or `POST /api/discovery/run`, which enqueues a durable SQLite task and returns a `task_id` immediately).
2. Wait only within a bounded synchronous window; if scanning many boards asynchronously, report the `task_id` and `source_runs` status.

### Step 4: Present Evidence-Backed Ranked Opportunities
Read ranked jobs and match assessments from `~/.employmaxing/employmaxing.db` (`GET /api/jobs` and `GET /api/jobs/<id>`):

For each top match (`Tier A` or `Tier B`), present:
- **Title & Employer** (with direct employer `url`)
- **Published vs. First Seen**: `source_published_at` (or `unknown` if not supplied by source) and `first_seen_at`
- **Activity Status**: `verified_active` / `likely_active` / `unverified` + last verification timestamp
- **Eligibility Status**: `eligible` / `needs_review` / `ineligible` (listing any `unknown` checks explicitly)
- **Fit Tier & Dimensions**: `fit_tier` (`fit_score`/100 as a ranking aid, **never** presented as an interview probability)
- **Why It Matches**: specific job requirements paired with approved `profile_facts` and `portfolio_items` IDs
- **Review Before Applying**: partial gaps, missing requirements, or unanswered eligibility questions

### Step 5: Offer Next Actions (With User Approval)
- **Prepare Application Workspace**: `POST /api/jobs/<id>/prepare-application` (creates job-specific `resume.md`, `cover-letter.md`, matched portfolio list, and `provenance.json` strictly from approved facts).
- **Build Verified ATS Form Plan**: `./bin/employmaxing form plan --job-id <id>`.
- **Update Preferences**: Only modify `~/.employmaxing/preferences.json` / `preferences.md` after explicit user confirmation.
