#!/usr/bin/env python3
"""
parse_resume.py - Extract structured text, page boundaries, quality diagnostics, and metadata
from PDF, DOCX, Markdown, and TXT resumes.
Part of Employmaxing v2.0 (GPL-3.0).
"""

import argparse
import json
import re
import sys
from pathlib import Path

HEADER_NOISE = {
    "resume", "curriculum vitae", "cv", "work experience", "professional summary",
    "summary", "contact", "profile", "page 1",
}


def extract_pdf_pages(pdf_path: Path) -> tuple[list[str], dict]:
    """Extract text page-by-page from PDF along with document metadata."""
    try:
        import pypdf
        reader = pypdf.PdfReader(str(pdf_path))
        pages = []
        for page in reader.pages:
            pages.append((page.extract_text() or "").strip())
        raw_meta = reader.metadata or {}
        meta = {
            "page_count": len(reader.pages),
            "pdf_title": str(raw_meta.get("/Title") or "").strip(),
            "pdf_author": str(raw_meta.get("/Author") or "").strip(),
        }
        return pages, meta
    except Exception as e:
        sys.stderr.write(f"Error reading PDF with pypdf: {e}\n")
        return [], {"page_count": 0, "error": str(e)}


def extract_text_from_pdf(pdf_path: Path) -> str:
    pages, _ = extract_pdf_pages(pdf_path)
    return "\n\n".join(p for p in pages if p).strip()


def extract_text_from_docx(docx_path: Path) -> str:
    """Extract text from DOCX preserving headings, bullet lists, and table rows."""
    try:
        import docx
        doc = docx.Document(str(docx_path))
        text_parts = []
        for para in doc.paragraphs:
            raw = para.text.strip()
            if not raw:
                continue
            style_name = ((para.style and para.style.name) or "").lower()
            if "heading 1" in style_name or style_name == "title":
                text_parts.append(f"# {raw}")
            elif "heading 2" in style_name:
                text_parts.append(f"## {raw}")
            elif "heading 3" in style_name:
                text_parts.append(f"### {raw}")
            elif "list" in style_name and not raw.startswith(("-", "*", "•")):
                text_parts.append(f"- {raw}")
            else:
                text_parts.append(raw)
        for table in doc.tables:
            for row in table.rows:
                seen_cells = []
                for cell in row.cells:
                    ct = " ".join(cell.text.split())
                    if ct and ct not in seen_cells:
                        seen_cells.append(ct)
                if seen_cells:
                    text_parts.append(" | ".join(seen_cells))
        return "\n".join(text_parts).strip()
    except Exception as e:
        sys.stderr.write(f"Error reading DOCX: {e}\n")
        return ""


def extract_document_structure(file_path: Path) -> dict:
    """
    Extract text AND report page structure + extraction quality (e.g. scanned image PDFs needing OCR).
    """
    ext = file_path.suffix.lower()
    warnings = []
    pages = []
    doc_meta = {}

    if ext == ".pdf":
        pages, doc_meta = extract_pdf_pages(file_path)
        text = "\n\n".join(p for p in pages if p).strip()
        ocr_needed = bool(doc_meta.get("page_count", 0) > 0 and len(text) < 40)
        if ocr_needed:
            warnings.append("PDF contains pages but almost no extractable text — scanned image PDF detected; OCR or original DOCX/Markdown recommended.")
    elif ext in {".docx", ".doc"}:
        text = extract_text_from_docx(file_path)
        pages = [text] if text else []
        ocr_needed = False
        if not text:
            warnings.append("Could not extract text from DOCX file.")
    else:
        text = file_path.read_text(encoding="utf-8", errors="replace").strip()
        pages = [text] if text else []
        ocr_needed = False

    # Multi-column PDF heuristic: high proportion of lines with wide interior spacing
    if ext == ".pdf" and text:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        wide_gap_lines = sum(1 for ln in lines if re.search(r'\S\s{5,}\S', ln))
        if lines and (wide_gap_lines / len(lines)) > 0.25:
            warnings.append("Possible multi-column PDF layout detected — verify extracted reading order in Info & Consent.")

    quality = "empty_or_scanned" if ocr_needed or not text else ("review_layout" if warnings else "high")
    return {
        "text": text,
        "pages": pages,
        "page_count": len(pages),
        "ocr_may_be_required": ocr_needed,
        "quality": quality,
        "warnings": warnings,
        "document_metadata": doc_meta,
    }


def extract_text(file_path: Path) -> str:
    """Extract text based on file extension."""
    return extract_document_structure(file_path)["text"]


def _detect_candidate_name(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for raw_line in lines[:8]:
        cleaned = re.sub(r'^[#*_\s>|]+', '', raw_line).strip()
        # Strip trailing contact pipe segments if on the same line: "Alex Mercer | San Francisco"
        if "|" in cleaned:
            cleaned = cleaned.split("|", 1)[0].strip()
        low = cleaned.lower()
        if not cleaned or low in HEADER_NOISE:
            continue
        if "@" in cleaned or "http://" in low or "https://" in low or "linkedin.com" in low or "github.com" in low:
            continue
        if re.search(r'\d{3,}', cleaned):
            continue
        tokens = cleaned.split()
        if 1 <= len(tokens) <= 5 and all(re.match(r"^[A-Za-zÀ-ÖØ-öø-ÿ'\-\.]+$", t) for t in tokens):
            return cleaned
    return ""


def extract_metadata(text: str) -> dict:
    """Extract emails, international phone numbers, social links, and likely candidate name without inventing fallbacks."""
    emails = []
    for m in re.finditer(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', text):
        em = m.group(0).rstrip(".,;)")
        if em.lower() not in {x.lower() for x in emails}:
            emails.append(em)

    # Supports US/CA `(415) 555-0192` as well as international E.164/grouped formats `+91 98400 12345`, `+44 20 7946 0958`
    phone_pattern = re.compile(
        r'(?:(?:\+\d{1,3}[\s.\-]?)?(?:\(\d{2,5}\)[\s.\-]|\d{2,5}[\s.\-])\d{3,5}[\s.\-]\d{3,5})'
    )
    phones = []
    for m in phone_pattern.finditer(text):
        ph = m.group(0).strip()
        digits = re.sub(r'\D', '', ph)
        # Avoid matching year ranges like 2019 - 2023
        if 8 <= len(digits) <= 15 and not re.match(r'^(19|20)\d{2}\s*[-–]\s*(19|20)\d{2}$', ph):
            if ph not in phones:
                phones.append(ph)

    linkedin_match = re.search(r'(?:https?://)?(?:www\.)?linkedin\.com/in/[a-zA-Z0-9_-]+/?', text, re.I)
    linkedin = linkedin_match.group(0) if linkedin_match else None

    github_match = re.search(r'(?:https?://)?(?:www\.)?github\.com/[a-zA-Z0-9_-]+/?', text, re.I)
    github = github_match.group(0) if github_match else None

    name = _detect_candidate_name(text)

    return {
        "name": name,
        "email": emails[0] if emails else None,
        "all_emails": emails,
        "phone": phones[0] if phones else None,
        "all_phones": phones,
        "linkedin": linkedin,
        "github": github,
        "raw_text_length": len(text),
    }


def main():
    parser = argparse.ArgumentParser(description="Employmaxing v2.0 Resume Parser (PDF, DOCX, MD, TXT)")
    parser.add_argument("input_file", help="Path to resume file or directory containing resume")
    parser.add_argument("--output", "-o", help="Optional output markdown file path")
    parser.add_argument("--json", action="store_true", help="Output metadata, quality diagnostics, and text as JSON")

    args = parser.parse_args()
    input_path = Path(args.input_file).expanduser().resolve()

    if input_path.is_dir():
        candidates = list(input_path.glob("*.pdf")) + list(input_path.glob("*.docx")) + list(input_path.glob("*.md")) + list(input_path.glob("*.txt"))
        if not candidates:
            sys.stderr.write(f"No resume files found in directory: {input_path}\n")
            sys.exit(1)
        input_path = candidates[0]

    if not input_path.exists():
        sys.stderr.write(f"File not found: {input_path}\n")
        sys.exit(1)

    doc = extract_document_structure(input_path)
    text = doc["text"]
    if not text:
        msg = "; ".join(doc["warnings"]) or f"Could not extract text from {input_path}"
        sys.stderr.write(f"{msg}\n")
        sys.exit(1)

    meta = extract_metadata(text)

    if args.json:
        result = {
            "source_file": str(input_path),
            "metadata": meta,
            "quality": doc["quality"],
            "ocr_may_be_required": doc["ocr_may_be_required"],
            "warnings": doc["warnings"],
            "page_count": doc["page_count"],
            "text": text,
        }
        print(json.dumps(result, indent=2))
        return

    heading = meta["name"] or "Resume"
    md_content = f"# {heading}\n\n"
    contacts = [c for c in (meta["email"], meta["phone"], meta["linkedin"], meta["github"]) if c]
    if contacts:
        md_content += f"{' | '.join(contacts)}\n\n---\n\n"
    md_content += text

    if args.output:
        out_path = Path(args.output).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md_content, encoding="utf-8")
        print(f"Resume text written to {out_path}")
    else:
        print(md_content)


if __name__ == "__main__":
    main()
