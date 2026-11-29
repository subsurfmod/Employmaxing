---
name: employmaxing
description: >-
  Local-first job discovery, evidence-backed candidate matching, application preparation, and career learning
  Agent Skill (Employmaxing v2.0, GPLv3). Maintains a persistent employer & ATS source registry (Greenhouse,
  Lever Global/EU, Ashby, Schema.org JobPosting JSON-LD), durable SQLite task worker, versioned fact provenance
  & usage-scoped consent ledger, separate eligibility vs. 6-dimension fit scoring, portfolio matcher,
  confidence-scored ATS form preparation with read-back verification, exact-thread mailbox monitoring,
  and a local Neo-Brutalist Decision Centre (`http://127.0.0.1:8787`).
---

# Employmaxing v2.0 — Local-First Career Decision Centre

**Employmaxing** maximises the number of high-quality, eligible, genuinely active opportunities a candidate can act on while minimising wasted effort, inaccurate applications, duplicate work, and unauthorised disclosure of personal information.

## Core Principles (NON-NEGOTIABLE)

1. **Evidence before claims**: Every statement in a resume, cover letter, email, or form plan must point to a user-approved `profile_facts` revision (and permitted usage scope) or approved `portfolio_items` entry.
2. **Unknown is a first-class state**: Missing country, work authorisation, sponsorship, salary floor, or employment dates remain `unknown` / `None` — never silently invent `"United States"`, `"Yes"`, `"No"`, or `5` years of experience.
3. **Versioned consent**: Changing a fact's value creates a new revision in `profile_fact_versions` and resets `consent_status` to `pending_review` unless explicitly edited/confirmed by the user. Revoking a fact flags unsent drafts and unsubmitted form plans as `needs_review`.
4. **Separate dimensions**: Eligibility (`eligible` / `ineligible` / `needs_review`), Fit (`A`/`B`/`C`/`D`/`Hold`), Activity (`verified_active` / `unverified` / `closed_or_removed`), Priority, and Application Readiness are tracked separately — never compressed into one opaque number or called an interview probability.
5. **Human approval for consequential actions**: Outbound emails are draft-only until approved; ATS form filling stops for human review and requires explicit confirmation (`mark-submitted`) before recording an application as `Submitted`.

---

## Quick Start

```bash
# 1. Start the Local Decision Centre Web UI (http://127.0.0.1:8787)
./bin/employmaxing serve

# 2. (Optional) Start the durable background discovery worker in a separate terminal
./bin/employmaxing worker

# 3. Add target employers & test their public Greenhouse / Lever / Ashby / JSON-LD boards
./bin/employmaxing employers add "Example Studio" --careers-url https://jobs.ashbyhq.com/ExampleStudio --priority high
./bin/employmaxing sources list
./bin/employmaxing sources test --id ashby-examplestudio-global

# 4. Run a one-shot discovery & matching scan
./bin/employmaxing discover --once

# 5. Recompute matches, inspect funnel analytics, or create a consistent local ZIP backup
./bin/employmaxing jobs rematch
./bin/employmaxing analytics
./bin/employmaxing backup
```

## Grounded Agent Reporting Rules

- When recommending a role, cite the **matched job requirements** and **supporting approved `profile_facts` / `portfolio_items` IDs**, plus any `unknown` eligibility checks or partial gaps.
- When reporting job activity, cite the **source connector** and **`last_verified_active_at`** (distinguishing `source_published_at` from `first_seen_at`).
- When suggesting a follow-up, cite the **exact sent date**, recipient address, and thread state.
