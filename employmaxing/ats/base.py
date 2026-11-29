"""
employmaxing/ats/base.py - ATS Adapter Base Contract, Field Descriptor Ranking & File-Input Label Mapper.
Implements deterministic confidence scoring + ambiguity rejection in Python (mirrored in CDP/Bookmarklet JS)
so form field matching and file-control mapping can be unit-tested thoroughly without live external sites.
Licensed under GNU GPL v3.0.
"""

import re

MIN_FIELD_CONFIDENCE = 65
AMBIGUITY_MARGIN = 10


def _norm(s: str) -> str:
    return " ".join(re.sub(r'[^a-z0-9]+', ' ', (s or "").lower()).split())


def score_field_match(plan_item: dict, descriptor: dict) -> int:
    """
    Score how confidently `descriptor` (a DOM control) matches `plan_item`.
    Returns 0..100.
    - Exact `name` / `id`: 100
    - Exact `autocomplete`: 95
    - Exact `<label>` / `aria-label` / `legend`: 92
    - Token-boundary match in `<label>` / `name` / `id`: 74 (penalized if extra conflicting qualifier words exist)
    - Placeholder-only match: 45 (below MIN_FIELD_CONFIDENCE=65 so placeholder-only never blindly auto-fills!)
    """
    if descriptor.get("disabled") or descriptor.get("readonly") or descriptor.get("type") in {"hidden", "file", "submit", "button"}:
        return 0

    selectors = [s.lower().strip() for s in (plan_item.get("selectors") or []) if s]
    field_norm = _norm(plan_item.get("field", ""))
    expected_ac = [s.lower().strip() for s in (plan_item.get("autocomplete") or []) if s]

    el_name = (descriptor.get("name") or "").strip().lower()
    el_id = (descriptor.get("id") or "").strip().lower()
    el_ac = (descriptor.get("autocomplete") or "").strip().lower()
    label_norm = _norm(
        " ".join(
            x for x in (
                descriptor.get("label_text", ""),
                descriptor.get("aria_label", ""),
                descriptor.get("aria_labelledby_text", ""),
                descriptor.get("legend_text", ""),
            ) if x
        )
    )
    placeholder_norm = _norm(descriptor.get("placeholder", ""))

    # 1. Exact name or id match
    for sel in selectors:
        if sel and (el_name == sel or el_id == sel):
            return 100
        if _norm(sel) and (_norm(el_name) == _norm(sel) or _norm(el_id) == _norm(sel)):
            return 96

    # 2. Exact standard HTML autocomplete match
    if el_ac and expected_ac and el_ac in expected_ac:
        return 95

    # 3. Exact normalized label match
    target_norms = {_norm(s) for s in selectors if _norm(s)} | ({field_norm} if field_norm else set())
    if label_norm and label_norm in target_norms:
        return 92

    # 4. Whole-word boundary match in label, name, or id
    label_words = set(label_norm.split())
    attr_words = set(_norm(f"{el_name} {el_id}").split())
    combined_words = label_words | attr_words

    # Guard against qualifier traps: e.g., "Emergency Contact Phone" vs "Phone", or "Current Salary" vs "Expected Salary"
    conflicting_qualifiers = {"emergency", "reference", "supervisor", "manager", "current", "previous", "former"}
    extra_conflicts = (combined_words & conflicting_qualifiers) - set(field_norm.split())
    if extra_conflicts:
        return 25

    for tn in target_norms:
        tn_words = set(tn.split())
        if tn_words and tn_words.issubset(label_words):
            # Closer length match gets slightly higher confidence
            extra_len = max(0, len(label_words) - len(tn_words))
            return max(66, 84 - extra_len * 4)
        if tn_words and tn_words.issubset(attr_words):
            return 76

    # 5. Placeholder-only match is deliberately below MIN_FIELD_CONFIDENCE (45 < 65)
    for tn in target_norms:
        if tn and tn in placeholder_norm:
            return 45

    return 0


def match_plan_to_descriptors(field_plan: list[dict], descriptors: list[dict]) -> dict:
    """
    Match planned fields to DOM descriptors with strict confidence + ambiguity guards.
    If two DOM fields score within `AMBIGUITY_MARGIN` of each other, NEITHER is filled (`needs_review`).
    """
    used_indices: set[int] = set()
    assignments = []
    needs_review = []

    for item in field_plan:
        scored = []
        for idx, desc in enumerate(descriptors):
            if idx in used_indices:
                continue
            sc = score_field_match(item, desc)
            if sc > 0:
                scored.append((sc, idx, desc))
        scored.sort(key=lambda x: -x[0])

        if not scored:
            needs_review.append({"field": item["field"], "reason": "no_matching_element", "confidence": 0})
            continue

        top_sc, top_idx, top_desc = scored[0]
        if top_sc < MIN_FIELD_CONFIDENCE:
            needs_review.append({
                "field": item["field"],
                "reason": "low_confidence",
                "confidence": top_sc,
                "candidate_label": top_desc.get("label_text") or top_desc.get("placeholder") or top_desc.get("name", ""),
            })
            continue

        if len(scored) >= 2 and (top_sc - scored[1][0]) <= AMBIGUITY_MARGIN:
            needs_review.append({
                "field": item["field"],
                "reason": "ambiguous_multiple_fields",
                "confidence": top_sc,
                "candidates": [
                    scored[0][2].get("label_text") or scored[0][2].get("name") or f"idx:{scored[0][1]}",
                    scored[1][2].get("label_text") or scored[1][2].get("name") or f"idx:{scored[1][1]}",
                ],
            })
            continue

        # For <select> or radio controls, verify an exact or unambiguous option exists
        if top_desc.get("tag", "").upper() == "SELECT":
            opts = top_desc.get("options") or []
            target_v = _norm(str(item.get("value", "")))
            exact_opts = [o for o in opts if _norm(o.get("text", "")) == target_v or _norm(o.get("value", "")) == target_v]
            if not exact_opts:
                needs_review.append({
                    "field": item["field"],
                    "reason": "select_option_not_exact",
                    "confidence": top_sc,
                    "planned_value": item.get("value"),
                })
                continue

        used_indices.add(top_idx)
        assignments.append({
            "field": item["field"],
            "value": item["value"],
            "fact_id": item.get("fact_id"),
            "descriptor_index": top_idx,
            "matched_label": top_desc.get("label_text") or top_desc.get("aria_label") or top_desc.get("name") or top_desc.get("id", ""),
            "confidence": top_sc,
        })

    return {"assignments": assignments, "needs_review": needs_review}


def map_files_to_upload_controls(files_attached: list[dict], file_descriptors: list[dict]) -> dict:
    """
    Map attached files (e.g., Resume PDF, Cover Letter PDF) to `<input type="file">` controls
    by explicit label/name/id rather than blind array index!
    """
    mapped = []
    unmapped = []
    used_ctrl_indices: set[int] = set()

    for f_item in files_attached:
        label_kind = (f_item.get("label") or "").lower()
        is_cover = "cover" in label_kind
        is_resume = any(k in label_kind for k in ("resume", "cv"))

        candidates = []
        for idx, fd in enumerate(file_descriptors):
            if idx in used_ctrl_indices:
                continue
            hay = _norm(" ".join([
                fd.get("label_text", ""),
                fd.get("aria_label", ""),
                fd.get("legend_text", ""),
                fd.get("name", ""),
                fd.get("id", ""),
            ]))
            sc = 0
            if is_resume:
                if any(w in hay.split() for w in ("resume", "cv")) and "cover" not in hay.split():
                    sc = 95
                elif len(file_descriptors) == 1 and not hay:
                    sc = 70
            elif is_cover:
                if "cover" in hay.split():
                    sc = 95
            if sc > 0:
                candidates.append((sc, idx, fd))

        candidates.sort(key=lambda x: -x[0])
        if not candidates:
            unmapped.append({"label": f_item.get("label"), "path": f_item.get("path"), "reason": "no_labelled_file_control"})
            continue
        if len(candidates) >= 2 and (candidates[0][0] - candidates[1][0]) <= 5:
            unmapped.append({"label": f_item.get("label"), "path": f_item.get("path"), "reason": "ambiguous_file_controls"})
            continue

        _, chosen_idx, chosen_fd = candidates[0]
        used_ctrl_indices.add(chosen_idx)
        mapped.append({
            "label": f_item.get("label"),
            "path": f_item.get("path"),
            "control_index": chosen_idx,
            "node_id": chosen_fd.get("node_id"),
            "matched_control_label": chosen_fd.get("label_text") or chosen_fd.get("name") or chosen_fd.get("id", ""),
        })

    return {"mapped": mapped, "unmapped": unmapped}


class ATSAdapter:
    ats_type: str = "generic"
    form_root_selectors: list[str] = ["form", "main", "body"]
    known_limitations: list[str] = []

    def get_metadata(self) -> dict:
        return {
            "ats_type": self.ats_type,
            "form_root_selectors": self.form_root_selectors,
            "known_limitations": self.known_limitations,
        }
