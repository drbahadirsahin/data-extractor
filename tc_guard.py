"""Keeps T.C. identity numbers out of the values the AI returns.

T.C. numbers never go to REDCap: they are matched to records only through the TC Identity
Guard module. A model may still copy one into a field (a "patient identifier" field, a free
text note), whatever its instructions say. Every answer is checked here, in the one place all
extraction goes through (``run_extraction.get_response``): a value, code or candidate holding a
valid T.C. number is dropped, and the field is marked with the reason ``tc_removed``. Evidence
text keeps the sentence with the number masked.

Only the identity field itself (``tc_kimlik_no``, used to match new patients) keeps its value.
"""

from __future__ import annotations

import re
from typing import Any

from identity_crypto import is_valid_tc

TC_FIELD = "tc_kimlik_no"
TC_REMOVED = "tc_removed"
# Eleven digits, also written in groups ("123 456 789 01", "123-456-789-01").
CANDIDATE = re.compile(r"(?<!\d)\d(?:[ .\-]?\d){10}(?!\d)")


def contains_tc(value: Any) -> bool:
    """Whether a value (text, number or list) holds a valid T.C. identity number."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (list, tuple, set)):
        return any(contains_tc(item) for item in value)
    if isinstance(value, dict):
        return any(contains_tc(item) for item in value.values())
    return any(is_valid_tc(match.group(0)) for match in CANDIDATE.finditer(str(value)))


def mask_tc_text(value: Any) -> Any:
    """Text with each valid T.C. number masked to its last two digits; other values as they are."""
    if not isinstance(value, str):
        return value

    def mask(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "•" * 9 + digits[-2:] if is_valid_tc(digits) else match.group(0)

    return CANDIDATE.sub(mask, value)


def strip_tc_numbers(response: Any, keep: frozenset[str] = frozenset({TC_FIELD})) -> list[str]:
    """Drop T.C. numbers from an extraction response in place; returns the fields that had one."""
    removed: list[str] = []
    for result in getattr(response, "results", None) or []:
        if result.field_name in keep:
            continue
        hit = False
        candidates = []
        for candidate in result.candidates or []:
            if not isinstance(candidate, dict):
                continue
            if any(contains_tc(candidate.get(key)) for key in ("value_raw", "value_normalized", "value_code")):
                hit = True
                continue
            if contains_tc(candidate.get("evidence")):
                candidate = {**candidate, "evidence": mask_tc_text(candidate.get("evidence"))}
            candidates.append(candidate)
        if result.candidates is not None:
            result.candidates = candidates
        if contains_tc(result.final_value) or contains_tc(result.final_value_code):
            hit = True
            result.final_value = None
            result.final_value_code = None
            result.confidence = None
            result.status = "not_found"
        if contains_tc(result.selection_reason):
            result.selection_reason = mask_tc_text(result.selection_reason)
        if hit:
            reasons = list(result.review_reasons or [])
            if TC_REMOVED not in reasons:
                reasons.append(TC_REMOVED)
            result.review_reasons = reasons
            result.needs_review = True
            removed.append(result.field_name)
    return removed
