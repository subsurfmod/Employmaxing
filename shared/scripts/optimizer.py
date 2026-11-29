#!/usr/bin/env python3
"""
optimizer.py - Deterministic Evaluation & Quality Diagnostics for Resumes, Outreach Mail,
ATS Form Preparation, Corporate MX Checks, Direct ATS Queries, and Evidence-Based Job Activity Assessment.
Part of Employmaxing v2.0 (GPL-3.0).
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from parse_resume import extract_text
except Exception:
    def extract_text(p: Path) -> str:
        return p.read_text(encoding="utf-8", errors="replace")


ACRONYM_PAIRS = {
    "kubernetes": ("Kubernetes", "K8s"),
    "k8s": ("Kubernetes", "K8s"),
    "continuous integration": ("Continuous Integration", "CI/CD"),
    "ci/cd": ("Continuous Integration", "CI/CD"),
    "amazon web services": ("Amazon Web Services", "AWS"),
    "aws": ("Amazon Web Services", "AWS"),
    "google cloud": ("Google Cloud Platform", "GCP"),
    "gcp": ("Google Cloud Platform", "GCP"),
    "machine learning": ("Machine Learning", "ML"),
    "large language model": ("Large Language Models", "LLMs"),
    "llm": ("Large Language Models", "LLMs"),
    "search engine optimization": ("Search Engine Optimization", "SEO"),
    "go-to-market": ("Go-to-Market", "GTM"),
    "gtm": ("Go-to-Market", "GTM"),
    "profit and loss": ("Profit & Loss", "P&L"),
    "p&l": ("Profit & Loss", "P&L"),
    "key performance indicator": ("Key Performance Indicators", "KPIs"),
    "objectives and key results": ("Objectives and Key Results", "OKRs"),
    "postgresql": ("PostgreSQL", "Postgres"),
    "golang": ("Go", "Golang"),
}

AI_CLICHES_AND_FLUFF = [
    "leveraging", "utilizing", "spearheaded cross-functional", "synergy", "synergies",
    "delve", "tapestry", "testament to", "results-driven", "passionate about",
    "thought leader", "track record of success", "go-getter", "hardworking",
    "detail-oriented", "team player", "demonstrating ability", "showcasing expertise",
    "seamlessly", "fast-paced environment", "wear many hats", "bottom-line",
    "value-added", "best-of-breed", "paradigm shift", "needle-moving",
]

WEAK_STARTERS = [
    "responsible for", "worked on", "helped with", "helped to", "assisted in",
    "assisted with", "participated in", "tasked with", "duties included", "involved in",
    "was responsible", "supported the",
]

COMMON_TECH_AND_DOMAIN_TERMS = [
    "python", "go", "golang", "rust", "java", "typescript", "javascript", "c++", "c#", "sql",
    "ruby", "scala", "kotlin", "swift", "php", "r", "react", "next.js", "vue", "angular",
    "node.js", "fastapi", "django", "flask", "spring", "graphql", "grpc", "rest",
    "aws", "gcp", "azure", "kubernetes", "k8s", "docker", "terraform", "ansible", "helm",
    "jenkins", "github actions", "ci/cd", "linux", "kafka", "spark", "flink", "airflow",
    "snowflake", "databricks", "bigquery", "redshift", "postgresql", "postgres", "mysql",
    "mongodb", "redis", "dynamodb", "elasticsearch", "cassandra", "clickhouse",
    "pytorch", "tensorflow", "llm", "llms", "rag", "fine-tuning", "cuda", "mlops",
    "microservices", "distributed systems", "observability", "prometheus", "grafana", "datadog",
    "opentelemetry", "security", "soc2", "hipaa", "gdpr", "iam", "oauth", "zero-trust",
    "product strategy", "roadmap", "a/b testing", "experimentation", "amplitude",
    "mixpanel", "figma", "sketch", "after effects", "blender", "photoshop", "illustrator",
    "storyboarding", "character design", "motion graphics", "design systems", "prototyping",
    "jira", "agile", "scrum", "b2b", "b2c", "saas", "enterprise",
    "marketplace", "plg", "product-led growth", "gtm", "go-to-market", "p&l", "arr", "nrr",
    "churn", "ltv", "cac", "seo", "sem", "salesforce", "hubspot", "stakeholder management",
    "pricing", "monetization", "onboarding", "conversion", "retention", "compliance",
]

METRIC_REGEX = re.compile(
    r'(\$\s?\d[\d,\.]*\s?[kKmMbBtT]?|\d+(?:\.\d+)?\s?%|\d+(?:\.\d+)?x\b|'
    r'\b\d[\d,]*\+?\s*(?:ms|sec|seconds|mins|minutes|hrs|hours|days|weeks|months|TB|GB|PB|RPS|QPS|events/s|reqs/s|'
    r'users|customers|clients|engineers|developers|designers|reps|markets|regions|countries|clusters|services|microservices|pipelines|endpoints|accounts|deals|assets|projects)\b|'
    r'\b99\.9+\s?%)',
    re.IGNORECASE,
)


def count_syllables(word: str) -> int:
    word = re.sub(r'[^a-z]', '', word.lower())
    if not word:
        return 0
    if len(word) <= 3:
        return 1
    word = re.sub(r'(?:[^laeiouy]es|ed|[^laeiouy]e)$', '', word)
    word = re.sub(r'^y', '', word)
    vowels = re.findall(r'[aeiouy]{1,2}', word)
    return max(1, len(vowels))


def flesch_kincaid_grade(text: str) -> float:
    sentences = [s.strip() for s in re.split(r'[.!?]+', text) if s.strip()]
    words = re.findall(r"[A-Za-z']+", text)
    if not sentences or not words:
        return 0.0
    syllables = sum(count_syllables(w) for w in words)
    return round(0.39 * (len(words) / len(sentences)) + 11.8 * (syllables / len(words)) - 15.59, 1)


def extract_jd_keywords(jd_text: str) -> list[str]:
    jd_lower = jd_text.lower()
    found = []
    for term in COMMON_TECH_AND_DOMAIN_TERMS:
        pattern = r'(?<![a-z0-9])' + re.escape(term) + r'(?![a-z0-9])'
        if re.search(pattern, jd_lower) and term not in found:
            found.append(term)
    cap_tokens = re.findall(r'\b[A-Z][A-Za-z0-9\.\+#]{2,18}\b', jd_text)
    stop_caps = {
        "The", "This", "That", "With", "From", "Your", "You", "Our", "Are", "Who", "What",
        "When", "Where", "Why", "How", "About", "Role", "Company", "Team", "Work", "Job",
        "Experience", "Requirements", "Responsibilities", "Qualifications", "Preferred",
        "Benefits", "Location", "Remote", "Hybrid", "Salary", "Equal", "Opportunity",
        "Monday", "Friday", "United", "States", "America", "Years", "Bachelor", "Master",
        "Senior", "Staff", "Principal", "Lead", "Manager", "Director", "Engineer", "Product",
    }
    freq = {}
    for tok in cap_tokens:
        if tok not in stop_caps and not tok.isupper():
            freq[tok] = freq.get(tok, 0) + 1
        elif tok.isupper() and 2 <= len(tok) <= 6 and tok not in {"USA", "USD", "PTO", "EEO", "CEO", "CTO", "CFO", "COO"}:
            freq[tok] = freq.get(tok, 0) + 1
    for tok, cnt in sorted(freq.items(), key=lambda x: -x[1]):
        if cnt >= 2 and tok.lower() not in found:
            found.append(tok)
    return found[:30]


def autofix_markdown_prose(text: str) -> tuple[str, list[str]]:
    fixes = []
    lines = []
    emdash_count = 0
    for line in text.splitlines():
        if line.strip() in {"---", "***", "___"}:
            lines.append(line)
            continue
        if "—" in line:
            emdash_count += line.count("—")
            line = re.sub(r'\s*—\s*', ' - ', line)
        line = line.replace("\u200b", "").replace("\ufeff", "").rstrip()
        lines.append(line)
    if emdash_count:
        fixes.append(f"Normalized {emdash_count} prose em-dash(es) ('—') into ATS-safe hyphens (' - ').")
    new_text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    return new_text, fixes


def audit_resume(
    resume_path: Path,
    jd_path: Path | None = None,
    autofix: bool = False,
    approved_facts: list[dict] | None = None,
) -> dict:
    """
    Evaluate a resume across 5 distinct V2 diagnostic categories:
      1. ats_readability
      2. role_relevance
      3. achievement_quality
      4. authenticity_and_consistency
      5. human_readability
    Also preserves the v1 `total_score`, `ready_to_ship`, and `breakdown` keys for full backwards compatibility.
    Never instructs the user to fabricate metrics; encourages specificity only from verified facts.
    """
    raw_text = extract_text(resume_path)
    applied_fixes = []
    if autofix and resume_path.suffix.lower() == ".md":
        fixed_text, applied_fixes = autofix_markdown_prose(raw_text)
        if fixed_text != raw_text:
            resume_path.write_text(fixed_text, encoding="utf-8")
            raw_text = fixed_text

    lines = raw_text.splitlines()
    words = re.findall(r"[A-Za-z0-9'\-\+#\.]+", raw_text)
    word_count = len(words)

    is_senior_exec = bool(re.search(r'\b(staff|principal|director|vp|vice president|chief|head of|distinguished|fellow|lead)\b', raw_text, re.I))
    min_w, max_w = (320, 950) if is_senior_exec else (280, 750)

    if min_w <= word_count <= max_w:
        wc_score = 15
        wc_note = f"Balanced length ({word_count} words)."
    elif 180 <= word_count < min_w or max_w < word_count <= 1200:
        wc_score = 12
        wc_note = f"Acceptable length ({word_count} words) — verify concision and relevance for your field."
    else:
        wc_score = 7
        wc_note = f"Unusual length ({word_count} words) — review whether key achievements are buried or overly terse."

    bullets = []
    role_verb_map = {}
    current_role = "Header"
    for line in lines:
        s = line.strip()
        if s.startswith("### ") or (s.startswith("**") and ("|" in s or " at " in s or "20" in s)):
            current_role = s
            role_verb_map.setdefault(current_role, [])
        elif re.match(r'^[-*•]\s+', s):
            b_body = re.sub(r'^[-*•]\s+', '', s).strip()
            if not re.match(r'^\*\*[^*]{2,25}\*\*\s*:', b_body) and len(b_body.split()) >= 6:
                bullets.append((current_role, b_body))
                first_word = re.sub(r'[^a-zA-Z]', '', b_body.split()[0]).lower()
                if first_word:
                    role_verb_map.setdefault(current_role, []).append(first_word)

    quantified_bullets = [b for _, b in bullets if METRIC_REGEX.search(b)]
    specific_outcome_bullets = [
        b for _, b in bullets
        if METRIC_REGEX.search(b) or re.search(r'\b(by|resulting in|enabling|reducing|improving|increasing|delivering|shipping|launched|built|architected|designed)\b', b, re.I)
    ]
    total_bullets = len(bullets)
    quant_ratio = (len(quantified_bullets) / total_bullets) if total_bullets else 0.0
    spec_ratio = (len(specific_outcome_bullets) / total_bullets) if total_bullets else 0.0

    exp_roles = [r for r in role_verb_map.keys() if r != "Header"][:2]
    hot_zone_bullets = [b for r, b in bullets if r in exp_roles][:4]
    hot_zone_quant = sum(1 for b in hot_zone_bullets if METRIC_REGEX.search(b))

    if (quant_ratio >= 0.60 and len(quantified_bullets) >= 4) or spec_ratio >= 0.85:
        xyz_score = 25
    elif quant_ratio >= 0.40 or spec_ratio >= 0.65:
        xyz_score = 20
    elif total_bullets >= 3:
        xyz_score = 14
    else:
        xyz_score = 6

    matched_kw, missing_kw, acronym_tips = [], [], []
    jd_title_in_top_third = True
    if jd_path and jd_path.exists():
        jd_text = jd_path.read_text(encoding="utf-8", errors="replace")
        jd_kws = extract_jd_keywords(jd_text)
        res_lower = raw_text.lower()
        for kw in jd_kws:
            kw_l = kw.lower()
            pat = r'(?<![a-z0-9])' + re.escape(kw_l) + r'(?![a-z0-9])'
            if re.search(pat, res_lower):
                matched_kw.append(kw)
                if kw_l in ACRONYM_PAIRS:
                    full_t, acr_t = ACRONYM_PAIRS[kw_l]
                    if full_t.lower() not in res_lower or acr_t.lower() not in res_lower:
                        acronym_tips.append(f"Consider pairing `{full_t} ({acr_t})` once so both full and abbreviated searches match.")
            else:
                if kw_l in ACRONYM_PAIRS:
                    full_t, acr_t = ACRONYM_PAIRS[kw_l]
                    if full_t.lower() in res_lower or acr_t.lower() in res_lower:
                        matched_kw.append(kw)
                        acronym_tips.append(f"Posting uses `{kw}` — consider including `{full_t} ({acr_t})` if accurate.")
                        continue
                missing_kw.append(kw)

        cov = (len(matched_kw) / len(jd_kws)) if jd_kws else 1.0
        top_third = "\n".join(lines[: max(10, len(lines) // 3)]).lower()
        m_title = re.search(r'^#\s+(.+?)(?:\s+-\s+|\s+at\s+|$)', jd_text, re.M)
        if m_title:
            raw_role = m_title.group(1).strip().lower()
            core_tokens = [t for t in re.findall(r'[a-z]{4,}', raw_role) if t not in {"senior", "staff", "lead", "principal", "junior", "associate"}]
            if core_tokens and not any(t in top_third for t in core_tokens):
                jd_title_in_top_third = False

        if cov >= 0.75:
            kw_score = 25
        elif cov >= 0.55:
            kw_score = 19
        elif cov >= 0.35:
            kw_score = 13
        else:
            kw_score = 7
        if not jd_title_in_top_third:
            kw_score = max(0, kw_score - 2)
    else:
        kw_score = 21

    res_lower = raw_text.lower()
    fluff_hits = [phrase for phrase in AI_CLICHES_AND_FLUFF if phrase in res_lower]
    weak_starter_hits = []
    for _, b in bullets:
        bl = b.lower()
        for ws in WEAK_STARTERS:
            if bl.startswith(ws):
                weak_starter_hits.append(f"{ws} -> '{b[:55]}...'")

    pronoun_hits = re.findall(r'(?<![A-Za-z])\b(I|my|mine|we|our)\b(?![A-Za-z])', raw_text)
    emdash_hits = sum(line.count("—") for line in lines if line.strip() not in {"---", "***", "___"})

    repeated_verbs = []
    for role, verbs in role_verb_map.items():
        seen = {}
        for v in verbs:
            seen[v] = seen.get(v, 0) + 1
        for v, cnt in seen.items():
            if cnt >= 3 and v:
                repeated_verbs.append(f"'{v}' used {cnt}x under {role[:35]}")

    deductions = len(fluff_hits) * 2 + len(weak_starter_hits) * 3 + (2 if pronoun_hits else 0) + (2 if emdash_hits else 0) + len(repeated_verbs) * 2
    hygiene_score = max(0, 15 - deductions)

    long_bullets = [b for _, b in bullets if len(b.split()) > 34]
    stub_bullets = [b for _, b in bullets if len(b.split()) < 8]
    cadence_score = max(0, 10 - len(long_bullets) * 2 - len(stub_bullets) * 2)

    has_email = bool(re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', raw_text))
    has_phone = bool(re.search(r'(?:\+\d{1,3}[\s.\-]?)?(?:\(?\d{2,5}\)?[\s.\-])\d{3,5}[\s.\-]\d{3,5}', raw_text))
    li_match = re.search(r'linkedin\.com/in/([A-Za-z0-9_-]+)', raw_text, re.I)
    has_ugly_li_slug = bool(li_match and re.search(r'-[0-9a-f]{6,}$', li_match.group(1), re.I))
    contact_score = (2 if has_email else 0) + (1 if has_phone else 0) + (2 if (li_match and not has_ugly_li_slug) else (1 if li_match else 0))

    has_exp = bool(re.search(r'\b(experience|employment|work history|projects)\b', raw_text, re.I))
    has_skills = bool(re.search(r'\b(skills|technologies|competencies|technical|tools)\b', raw_text, re.I))
    has_edu = bool(re.search(r'\b(education|university|college|b\.s\.|m\.s\.|b\.a\.|bachelor|master|degree)\b', raw_text, re.I))
    has_tables = bool(re.search(r'^\|.+\|.+\|$', raw_text, re.M))
    ats_score = max(0, (2 if has_exp else 0) + (2 if has_skills else 0) + (1 if has_edu else 0) - (3 if has_tables else 0))

    total_score = wc_score + xyz_score + kw_score + hygiene_score + cadence_score + contact_score + ats_score

    # V2 5-Dimension Breakdown (0-100 each)
    ats_readability_100 = min(100, int(round((ats_score / 5.0) * 65 + (contact_score / 5.0) * 35)))
    role_relevance_100 = min(100, int(round((kw_score / 25.0) * 100)))
    achievement_quality_100 = min(100, int(round((xyz_score / 25.0) * 80 + (cadence_score / 10.0) * 20)))
    human_readability_100 = min(100, int(round((hygiene_score / 15.0) * 55 + (wc_score / 15.0) * 25 + (cadence_score / 10.0) * 20)))

    authenticity_notes = []
    authenticity_100 = 95 if not fluff_hits else max(60, 95 - len(fluff_hits) * 8)
    if approved_facts is not None:
        approved_blob = " ".join(str(f.get("fact_value", "")) for f in approved_facts).lower()
        unverified_metrics = []
        for m in METRIC_REGEX.finditer(raw_text):
            tok = m.group(0).strip()
            if approved_blob and tok.lower() not in approved_blob:
                unverified_metrics.append(tok)
        if unverified_metrics:
            authenticity_100 = max(40, authenticity_100 - min(45, len(unverified_metrics) * 15))
            authenticity_notes.append(f"Verify source fact for metric(s) not yet in Approved Ledger: {', '.join(unverified_metrics[:5])}")

    actions = []
    if missing_kw:
        actions.append(f"If supported by your real experience, surface relevant posting terms: {', '.join(missing_kw[:8])}.")
    if spec_ratio < 0.70:
        actions.append("Clarify action, context, and concrete outcome on bullets (add metrics only where you have real evidence — never invent numbers).")
    if not jd_title_in_top_third:
        actions.append("Foreground your relevant role family in the top summary so human reviewers see alignment quickly.")
    for tip in acronym_tips[:2]:
        actions.append(tip)
    if fluff_hits:
        actions.append(f"Remove generic AI clichés: {', '.join(fluff_hits)}.")
    if weak_starter_hits:
        actions.append(f"Replace passive bullet starters with clear ownership verbs: {'; '.join(weak_starter_hits[:3])}.")
    if has_tables:
        actions.append("Avoid multi-column Markdown/DOCX tables; single-column sections parse more reliably across ATS engines.")
    actions.extend(authenticity_notes)

    return {
        "total_score": total_score,
        "ready_to_ship": total_score >= 80 and authenticity_100 >= 75,
        "categories": {
            "ats_readability": {"score": ats_readability_100, "has_standard_sections": has_exp and has_skills, "has_tables": has_tables},
            "role_relevance": {"score": role_relevance_100, "matched_keywords": matched_kw, "missing_keywords": missing_kw[:12]},
            "achievement_quality": {"score": achievement_quality_100, "specific_bullets": len(specific_outcome_bullets), "quantified_bullets": len(quantified_bullets), "total_bullets": total_bullets},
            "authenticity_and_consistency": {"score": authenticity_100, "notes": authenticity_notes},
            "human_readability": {"score": human_readability_100, "word_count": word_count, "fluff_hits": fluff_hits},
        },
        "breakdown": {
            "word_count_15": {"score": wc_score, "word_count": word_count, "target": f"{min_w}-{max_w}", "note": wc_note},
            "xyz_metrics_25": {"score": xyz_score, "quantified_bullets": len(quantified_bullets), "total_bullets": total_bullets, "ratio": round(quant_ratio, 2)},
            "jd_keywords_25": {"score": kw_score, "matched": matched_kw, "missing": missing_kw[:12], "title_in_top_third": jd_title_in_top_third},
            "anti_ai_hygiene_15": {"score": hygiene_score, "fluff_words": fluff_hits, "weak_starters": len(weak_starter_hits), "pronouns": list(set(pronoun_hits)), "emdashes": emdash_hits, "repeated_verbs": repeated_verbs},
            "bullet_cadence_10": {"score": cadence_score, "overlong_bullets": len(long_bullets), "stub_bullets": len(stub_bullets)},
            "contact_linkedin_5": {"score": contact_score, "has_email": has_email, "has_phone": has_phone, "has_linkedin": bool(li_match), "ugly_linkedin_slug": has_ugly_li_slug},
            "ats_structure_5": {"score": ats_score, "has_tables": has_tables},
        },
        "autofixes_applied": applied_fixes,
        "priority_fixes": actions,
    }


def audit_mail(mail_path: Path, mode: str = "cold-email", autofix: bool = False) -> dict:
    text = mail_path.read_text(encoding="utf-8", errors="replace").strip()
    applied_fixes = []
    if autofix:
        text, applied_fixes = autofix_markdown_prose(text)
        mail_path.write_text(text.strip() + "\n", encoding="utf-8")

    subj_match = re.search(r'^Subject:\s*(.+)$', text, re.M | re.I)
    subject = subj_match.group(1).strip() if subj_match else ""
    body = re.sub(r'^Subject:\s*.+$', '', text, flags=re.M | re.I).strip()

    char_count = len(body)
    words = re.findall(r"[A-Za-z0-9'\-]+", body)
    word_count = len(words)
    grade = flesch_kincaid_grade(body)
    sentences = [s.strip() for s in re.split(r'[.!?]+', body) if s.strip()]
    i_starters = sum(1 for s in sentences if re.match(r'^(i\b|my\b|i\'m\b|i’ve\b)', s.strip(), re.I))
    ego_ratio = (i_starters / len(sentences)) if sentences else 0.0
    links = re.findall(r'https?://[^\s\)]+', body)
    has_question_cta = "?" in ("\n".join(body.splitlines()[-3:]))

    score = 100
    issues = []

    if mode == "linkedin-note":
        if char_count > 295:
            score -= 45
            issues.append(f"HARD BLOCK: {char_count} chars exceeds LinkedIn's 300-char limit (target <=295 chars). Trim {char_count - 295} chars.")
        elif char_count < 60:
            score -= 12
            issues.append("Very brief (<60 chars) — mention the specific role or team for context.")
    elif mode == "cold-email":
        if subject:
            s_words = len(subject.split())
            if not (2 <= s_words <= 9) or len(subject) > 64:
                score -= 12
                issues.append(f"Keep subject concise ({s_words}w / {len(subject)}c) so mobile clients display it cleanly.")
            if "!" in subject or subject.isupper():
                score -= 15
                issues.append("Remove exclamation marks / ALL-CAPS from Subject line.")
        else:
            score -= 10
            issues.append("Include a clear `Subject:` line.")

        if word_count > 140:
            score -= 20
            issues.append(f"Outreach email is {word_count} words — consider tightening to ~50–110 words for clarity.")
        if re.search(r'\b(attached|attaching|find my resume|see attached)\b', body, re.I):
            score -= 20
            issues.append("Avoid cold attachments on first outreach; plain text with at most 1 portfolio/profile link delivers more reliably.")
        if len(links) > 2:
            score -= 10
            issues.append(f"Contains {len(links)} URLs — keep links minimal (1-2 max).")
    elif mode == "cover-letter":
        if word_count > 420 or word_count < 100:
            score -= 15
            issues.append(f"Cover letter is {word_count}w — 160–340 words is typically easiest to scan.")
        if re.search(r'(to whom it may concern|dear sir)', body, re.I):
            score -= 12
            issues.append("Replace generic salutation with hiring team or company name.")
    elif mode == "referral":
        if word_count > 200:
            score -= 15
            issues.append(f"Referral request is {word_count}w — keep the ask concise and easy to forward.")
        if not re.search(r'(no worries|no pressure|totally understand|understand if)', body, re.I):
            score -= 8
            issues.append("Consider adding a polite no-pressure line.")

    return {
        "mode": mode,
        "score": max(0, score),
        "ready_to_send": max(0, score) >= 80,
        "stats": {
            "subject": subject,
            "word_count": word_count,
            "char_count": char_count,
            "reading_grade": grade,
            "ego_i_starter_ratio": round(ego_ratio, 2),
            "link_count": len(links),
            "has_question_cta": has_question_cta,
        },
        "autofixes_applied": applied_fixes,
        "issues": issues,
    }


def check_mx_records(domain: str) -> dict:
    domain = re.sub(r'^https?://', '', domain).split('/')[0].lower().strip()
    if domain.startswith("www."):
        domain = domain[4:]

    mx_hosts = []
    if shutil.which("dig"):
        try:
            res = subprocess.run(["dig", "+short", "MX", domain], capture_output=True, text=True, timeout=5)
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2:
                    mx_hosts.append(parts[-1].rstrip("."))
        except Exception:
            pass
    if not mx_hosts and shutil.which("resolvectl"):
        try:
            res = subprocess.run(["resolvectl", "query", "--type=MX", domain], capture_output=True, text=True, timeout=5)
            for line in res.stdout.splitlines():
                m = re.search(r'MX\s+\d+\s+([^\s]+)', line)
                if m:
                    mx_hosts.append(m.group(1).rstrip("."))
        except Exception:
            pass
    if not mx_hosts:
        try:
            url = f"https://dns.google/resolve?name={urllib.parse.quote(domain)}&type=MX"
            with urllib.request.urlopen(url, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                for ans in data.get("Answer", []):
                    if ans.get("type") == 15:
                        mx_hosts.append(ans.get("data", "").split()[-1].rstrip("."))
        except Exception:
            pass

    mx_joined = " ".join(mx_hosts).lower()
    if "pphosted.com" in mx_joined or "proofpoint" in mx_joined:
        gateway = "Proofpoint Enterprise Gateway (STRICT)"
        advice = "Plain-text only, zero cold attachments."
    elif "mimecast" in mx_joined:
        gateway = "Mimecast Enterprise Gateway (STRICT)"
        advice = "Plain-text only, minimal links, zero cold attachments."
    elif "google" in mx_joined or "aspmx" in mx_joined:
        gateway = "Google Workspace"
        advice = "Plain-text personal message with <=1 clean link."
    elif "outlook" in mx_joined or "protection.outlook.com" in mx_joined:
        gateway = "Microsoft 365 / Defender"
        advice = "Avoid cold PDF attachments on first touch."
    elif mx_hosts:
        gateway = "Custom / Other Mail Server"
        advice = "Keep outreach concise, plain-text, zero cold attachments."
    else:
        gateway = "NO MX RECORD FOUND"
        advice = "Domain has no MX record — verify corporate domain before sending."

    return {"domain": domain, "valid_mx": bool(mx_hosts), "mx_hosts": mx_hosts, "gateway": gateway, "deliverability_advice": advice}


def find_emails(first: str, last: str, domain: str) -> dict:
    """
    Generate UNVERIFIED corporate address hypotheses for user-directed investigation only.
    Never treat guessed patterns as verified contacts or bulk-send to permutations.
    """
    mx_info = check_mx_records(domain)
    d = mx_info["domain"]
    f = re.sub(r'[^a-z]', '', first.lower())
    l = re.sub(r'[^a-z]', '', last.lower())
    fi = f[0] if f else ""
    li = l[0] if l else ""

    candidates = [
        {"email": f"{f}.{l}@{d}", "confidence": "Unverified guess (first.last)", "verified": False, "pattern": "first.last"},
        {"email": f"{f}@{d}", "confidence": "Unverified guess (first)", "verified": False, "pattern": "first"},
        {"email": f"{fi}{l}@{d}", "confidence": "Unverified guess (flast)", "verified": False, "pattern": "flast"},
        {"email": f"{f}{li}@{d}", "confidence": "Unverified guess (firstl)", "verified": False, "pattern": "firstl"},
    ]
    return {
        "mx": mx_info,
        "warning": "Unverified pattern guesses only. Prefer official recruiting contacts or your own network; verify before sending.",
        "permutations": candidates,
    }


def _normalize_ats_verification(on_company_ats: str | bool | None) -> str:
    if on_company_ats is None:
        return "unknown"
    if isinstance(on_company_ats, bool):
        return "verified" if on_company_ats else "not_verified"
    val = str(on_company_ats).strip().lower()
    if val in {"verified", "true", "yes"}:
        return "verified"
    if val in {"not_verified", "false", "no", "missing", "removed"}:
        return "not_verified"
    return "unknown"


def audit_job_posting(
    posting_path: Path,
    days_old: int | None = None,
    has_referral: bool = False,
    on_company_ats: str | bool | None = "unknown",
) -> dict:
    """
    Evidence-based Job Activity & Authenticity Assessment.
    `on_company_ats` defaults to `'unknown'` (tri-state: `'verified'`, `'not_verified'`, `'unknown'`).
    Never reports a posting as employer-verified without actual verification evidence, and never penalises
    a legitimate job merely for lacking a published salary range.
    """
    text = posting_path.read_text(encoding="utf-8", errors="replace")
    ats_state = _normalize_ats_verification(on_company_ats)
    risk_score = 0
    evidence = []
    signals = []

    if re.search(r'(no longer accepting applications|position has been filled|job is closed|no longer available)', text, re.I):
        return {
            "status": "closed_or_removed",
            "risk_score": 100,
            "confidence": "high",
            "evidence": [{"signal": "closed_notice", "impact": "high", "details": "Posting text explicitly states the role is closed or filled."}],
            "next_check": "Do not apply; requisition is closed.",
            "ghost_risk": "HIGH",
            "ghost_score_100": 100,
            "priority_tier": "CLOSED",
            "detected_hard_keywords": extract_jd_keywords(text)[:15],
            "has_salary_band": bool(parse_salary_band(text)),
            "signals": ["Posting explicitly states it is closed or filled."],
        }

    is_evergreen = bool(re.search(r'(future openings|talent pool|evergreen|general interest|general application|pipeline role)', text, re.I))
    if is_evergreen:
        risk_score += 45
        msg = "Description states it is for a talent pool / future openings rather than an immediate requisition."
        evidence.append({"signal": "evergreen_or_talent_pool", "impact": "high", "details": msg})
        signals.append(msg)

    if ats_state == "verified":
        evidence.append({"signal": "employer_board_verified", "impact": "positive", "details": "Present on the employer's live job board / ATS."})
        signals.append("Verified present on employer's live ATS board.")
    elif ats_state == "not_verified":
        risk_score += 35
        msg = "Not found on the employer's live ATS board (possible stale syndicated copy)."
        evidence.append({"signal": "absent_from_employer_board", "impact": "high", "details": msg})
        signals.append(msg)
    else:
        risk_score += 10
        msg = "Employer board source has not been checked yet (status: unverified)."
        evidence.append({"signal": "employer_source_not_checked", "impact": "unknown", "details": msg})
        signals.append(msg)

    if days_old is not None:
        if days_old > 45:
            risk_score += 30
            msg = f"Published {days_old} days ago — verify on employer's careers page that applications are still active."
            evidence.append({"signal": "posting_age", "impact": "medium", "details": msg})
            signals.append(msg)
        elif days_old > 21:
            risk_score += 15
            msg = f"Published {days_old} days ago."
            evidence.append({"signal": "posting_age", "impact": "low", "details": msg})
            signals.append(msg)
        elif days_old <= 3:
            msg = f"Recently published ({days_old}d ago)."
            evidence.append({"signal": "fresh_publication", "impact": "positive", "details": msg})
            signals.append(msg)

    kws = extract_jd_keywords(text)
    if len(kws) < 2 and len(text.split()) < 80:
        risk_score += 20
        msg = "Very short/generic description with few concrete responsibilities or tools."
        evidence.append({"signal": "sparse_description", "impact": "medium", "details": msg})
        signals.append(msg)

    has_salary = bool(parse_salary_band(text))
    risk_score = min(100, risk_score)

    # Determine evidence-backed V2 status (never 'verified_active' when ats_state == 'unknown'!)
    if is_evergreen:
        status = "possibly_evergreen"
    elif ats_state == "not_verified":
        status = "stale_syndicated_copy" if risk_score >= 50 else "unverified"
    elif ats_state == "verified":
        status = "verified_active" if risk_score < 45 else "likely_active"
    else:
        status = "suspicious" if risk_score >= 60 else "unverified"

    confidence = "high" if ats_state in {"verified", "not_verified"} else "medium"

    if risk_score >= 50:
        ghost_risk = "HIGH"
        tier = "P2 REFERRAL-ONLY" if has_referral else "P3 VERIFY BEFORE APPLYING"
    elif risk_score >= 25:
        ghost_risk = "MEDIUM"
        tier = "P1 HIGH PRIORITY" if has_referral else "P2 STANDARD"
    else:
        ghost_risk = "LOW"
        tier = "P0 HIGH PRIORITY" if ((days_old is not None and days_old <= 3) or has_referral) else "P1 HIGH PRIORITY"

    next_check = (
        "Confirmed on employer board."
        if status == "verified_active"
        else "Verify the posting directly on the employer's live career page before investing heavy tailoring effort."
    )

    return {
        "status": status,
        "risk_score": risk_score,
        "confidence": confidence,
        "evidence": evidence,
        "next_check": next_check,
        "ghost_risk": ghost_risk,
        "ghost_score_100": risk_score,
        "priority_tier": tier,
        "detected_hard_keywords": kws[:15],
        "has_salary_band": has_salary,
        "signals": signals,
    }


def parse_salary_band(jd_text: str) -> tuple[int, int] | None:
    m = re.search(
        r'\$\s?(\d{2,3}(?:,\d{3})|\d{2,3}\s?[kK])\s*(?:-|–|—|to)\s*\$\s?(\d{2,3}(?:,\d{3})|\d{2,3}\s?[kK])',
        jd_text,
    )
    if not m:
        return None

    def to_int(val: str) -> int:
        val = val.lower().replace(",", "").strip()
        if val.endswith("k"):
            return int(float(val[:-1]) * 1000)
        return int(val)

    low, high = to_int(m.group(1)), to_int(m.group(2))
    if 30000 <= low <= high <= 1500000:
        return (low, high)
    return None


def compute_years_experience(text: str) -> int | None:
    """
    Compute approximate years of experience strictly from explicit work-history dates.
    Returns `None` (NEVER an invented fallback like `5`!) when evidence is missing or insufficient.
    """
    if not text or not text.strip():
        return None
    current_year = datetime.now().year
    exp_section = re.split(r'##\s+Education', text, flags=re.I)[0]
    exp_years = [int(y) for y in re.findall(r'\b(199\d|20[0-2]\d)\b', exp_section) if 1995 <= int(y) <= current_year]
    if not exp_years:
        return None
    earliest = min(exp_years)
    return max(0, current_year - earliest)


def build_form_plan(
    posting_path: Path,
    app_data_path: Path | None = None,
    profile_path: Path | None = None,
    prefs_path: Path | None = None,
) -> dict:
    jd_text = posting_path.read_text(encoding="utf-8", errors="replace")
    prof_text = profile_path.read_text(encoding="utf-8", errors="replace") if (profile_path and profile_path.exists()) else ""
    prefs_text = prefs_path.read_text(encoding="utf-8", errors="replace") if (prefs_path and prefs_path.exists()) else ""

    band = parse_salary_band(jd_text)
    pref_nums = [int(x.replace(",", "")) for x in re.findall(r'\$\s?(\d{2,3},\d{3})', prefs_text)]
    pref_k = [int(x) * 1000 for x in re.findall(r'\$\s?(\d{2,3})[kK]\b', prefs_text)]
    floor = max(pref_nums + pref_k) if (pref_nums or pref_k) else None

    if band:
        low, high = band
        p65 = int(round((low + 0.65 * (high - low)) / 1000.0) * 1000)
        p75 = int(round((low + 0.75 * (high - low)) / 1000.0) * 1000)
        p85 = int(round((low + 0.85 * (high - low)) / 1000.0) * 1000)
        numeric_salary = max(p75, floor) if (floor and floor <= high) else p75
        text_salary = f"Flexible based on total compensation; targeting ~${p65:,}–${p85:,} USD annual base aligned with role scope."
        salary_note = f"Negotiation suggestion from posted USD band (${low:,}–${high:,}); confirm currency, period, and candidate preference before submitting."
    elif floor:
        numeric_salary = floor
        text_salary = f"Targeting ~${floor:,}+ annual base (flexible on total compensation structure)."
        salary_note = "Derived from candidate's configured salary floor in preferences.md."
    else:
        numeric_salary = None
        text_salary = ""
        salary_note = "No salary range published and no candidate floor configured; leave blank or confirm manually."

    yoe = compute_years_experience(prof_text) if prof_text else None
    has_ref = bool(re.search(r'Network Contact:\s*\S+', jd_text))
    source_answer = "Employee Referral" if has_ref else "Company Website / Careers Page"

    knockout_warnings = []
    if re.search(r'(security clearance|ts/sci|secret clearance|dod clearance)', jd_text, re.I):
        knockout_warnings.append("CLEARANCE REQUIREMENT DETECTED: Posting mentions Security Clearance — verify eligibility before applying.")
    if re.search(r'(unable to sponsor|no visa sponsorship|without sponsorship|must be a u\.s\. citizen)', jd_text, re.I):
        knockout_warnings.append("SPONSORSHIP RESTRICTION DETECTED: Posting restricts visa sponsorship — confirm Work Authorisation & Sponsorship answers.")
    hybrid_m = re.search(r'(\d\s*days?\s*(?:a|per)\s*week\s*in[\s-]office|in[\s-]person\s*in\s*[A-Z][a-z]+|hybrid\s*in\s*[A-Z][a-z]+)', jd_text, re.I)
    if hybrid_m:
        knockout_warnings.append(f"HYBRID / ONSITE REQUIREMENT: Posting specifies '{hybrid_m.group(0)}' — review location/onsite requirements.")

    kws = extract_jd_keywords(jd_text)[:5]
    return {
        "salary_strategy": {
            "posted_band": band,
            "currency": "USD" if (band or floor) else "",
            "period": "annual" if (band or floor) else "",
            "candidate_confirmed": bool(floor is not None),
            "strict_numeric_input": numeric_salary,
            "free_text_input": text_salary,
            "rationale": salary_note,
        },
        "computed_years_experience": yoe,
        "recommended_source_field": source_answer,
        "recommended_start_date": "",
        "knockout_warnings": knockout_warnings,
        "supplemental_essay_blueprint": {
            "word_target": "65–120 words",
            "formula": "1) Specific Role/Team Interest -> 2) Relevant Approved Evidence -> 3) Concrete Contribution",
            "must_include_keywords": kws,
        },
    }


def generate_ats_dorks(roles_csv: str, location: str = "Remote", hours: int = 48) -> dict:
    roles = [r.strip() for r in roles_csv.split(",") if r.strip()]
    role_or = " OR ".join(f'"{r}"' for r in roles)
    loc_clause = f' "{location}"' if location else ""
    tbs = "qdr:d" if hours <= 24 else ("qdr:d2" if hours <= 48 else "qdr:w")

    boards = {
        "Ashby Boards": f'site:jobs.ashbyhq.com ({role_or}){loc_clause}',
        "Greenhouse Boards": f'(site:boards.greenhouse.io OR site:job-boards.greenhouse.io) ({role_or}){loc_clause}',
        "Lever Boards": f'site:jobs.lever.co ({role_or}){loc_clause}',
        "Workday Career Sites": f'site:myworkdayjobs.com ({role_or}){loc_clause}',
        "Rippling & BambooHR": f'(site:ats.rippling.com OR site:bamboohr.com/careers) ({role_or}){loc_clause}',
        "YC Work at a Startup": f'site:workatastartup.com/jobs ({role_or}){loc_clause}',
    }

    queries = []
    for label, q in boards.items():
        google_url = f"https://www.google.com/search?q={urllib.parse.quote(q)}&tbs={tbs}"
        queries.append({"board": label, "query": q, "fresh_google_url": google_url})
    return {"freshness_window_hours": hours, "queries": queries}


def main():
    parser = argparse.ArgumentParser(description="Employmaxing v2.0 Evaluation & Readiness Diagnostics")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_res = sub.add_parser("resume", help="Evaluate resume across 5 diagnostic categories")
    p_res.add_argument("resume_file", help="Path to resume (.md, .pdf, .docx)")
    p_res.add_argument("--jd", help="Optional path to job posting.md")
    p_res.add_argument("--autofix", action="store_true", help="Auto-fix prose em-dashes & whitespace on .md")
    p_res.add_argument("--json", action="store_true")

    p_mail = sub.add_parser("mail", help="Evaluate cold email, LinkedIn note, referral ask, or cover letter")
    p_mail.add_argument("mail_file", help="Path to markdown/text file")
    p_mail.add_argument("--mode", choices=["cold-email", "linkedin-note", "referral", "cover-letter"], default="cold-email")
    p_mail.add_argument("--autofix", action="store_true")
    p_mail.add_argument("--json", action="store_true")

    p_ef = sub.add_parser("email-find", help="Check domain MX gateway and show unverified address patterns")
    p_ef.add_argument("--first", required=True)
    p_ef.add_argument("--last", required=True)
    p_ef.add_argument("--domain", required=True, help="Company domain e.g. stripe.com")
    p_ef.add_argument("--json", action="store_true")

    p_ja = sub.add_parser("job-audit", help="Assess job activity status and risk evidence")
    p_ja.add_argument("posting_file")
    p_ja.add_argument("--days-old", type=int, default=None)
    p_ja.add_argument("--has-referral", action="store_true")
    p_ja.add_argument("--verification", choices=["unknown", "verified", "not_verified"], default="unknown")
    p_ja.add_argument("--aggregator-only", action="store_true")
    p_ja.add_argument("--json", action="store_true")

    p_fp = sub.add_parser("form-plan", help="Compute ATS form preparation diagnostics & knockout checks")
    p_fp.add_argument("posting_file")
    p_fp.add_argument("--app-data", default=None)
    p_fp.add_argument("--profile", default=None)
    p_fp.add_argument("--prefs", default=None)
    p_fp.add_argument("--json", action="store_true")

    p_dk = sub.add_parser("dorks", help="Generate manual browser search links for ATS domains")
    p_dk.add_argument("--roles", required=True, help="Comma-separated target roles")
    p_dk.add_argument("--location", default="Remote")
    p_dk.add_argument("--hours", type=int, default=48)
    p_dk.add_argument("--json", action="store_true")

    args = parser.parse_args()

    if args.cmd == "resume":
        res = audit_resume(Path(args.resume_file), Path(args.jd) if args.jd else None, autofix=args.autofix)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            cats = res["categories"]
            print(f"# Resume Diagnostic Summary (Overall: {res['total_score']}/100)\n")
            print(f"- **ATS Readability**: {cats['ats_readability']['score']}/100")
            print(f"- **Role Relevance**: {cats['role_relevance']['score']}/100")
            print(f"- **Achievement Quality**: {cats['achievement_quality']['score']}/100")
            print(f"- **Authenticity & Consistency**: {cats['authenticity_and_consistency']['score']}/100")
            print(f"- **Human Readability**: {cats['human_readability']['score']}/100\n")
            for idx, act in enumerate(res["priority_fixes"], 1):
                print(f"{idx}. {act}")
    elif args.cmd == "mail":
        res = audit_mail(Path(args.mail_file), mode=args.mode, autofix=args.autofix)
        print(json.dumps(res, indent=2) if args.json else f"# Mail Diagnostics ({res['mode']}): {res['score']}/100")
    elif args.cmd == "email-find":
        res = find_emails(args.first, args.last, args.domain)
        print(json.dumps(res, indent=2))
    elif args.cmd == "job-audit":
        ver = "not_verified" if args.aggregator_only else args.verification
        res = audit_job_posting(Path(args.posting_file), days_old=args.days_old, has_referral=args.has_referral, on_company_ats=ver)
        print(json.dumps(res, indent=2))
    elif args.cmd == "form-plan":
        res = build_form_plan(
            Path(args.posting_file),
            Path(args.app_data) if args.app_data else None,
            Path(args.profile) if args.profile else None,
            Path(args.prefs) if args.prefs else None,
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "dorks":
        res = generate_ats_dorks(args.roles, args.location, args.hours)
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
