"""
employmaxing/ats/__init__.py - ATS Adapter Layer Exports.
"""

from employmaxing.ats.adapters import ADAPTER_MAP, get_ats_adapter
from employmaxing.ats.base import (
    AMBIGUITY_MARGIN,
    MIN_FIELD_CONFIDENCE,
    ATSAdapter,
    map_files_to_upload_controls,
    match_plan_to_descriptors,
    score_field_match,
)
from employmaxing.ats.detection import detect_ats

__all__ = [
    "ADAPTER_MAP",
    "AMBIGUITY_MARGIN",
    "ATSAdapter",
    "MIN_FIELD_CONFIDENCE",
    "detect_ats",
    "get_ats_adapter",
    "map_files_to_upload_controls",
    "match_plan_to_descriptors",
    "score_field_match",
]
