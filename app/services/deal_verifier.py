"""Source-backed corrections for legacy verification records."""

from __future__ import annotations

import json
from typing import Any

from app.config import LegacyReviewRetired


def _coerce_json_object(parsed: Any, raw: str, context: str) -> dict:
    value = parsed
    for _ in range(2):
        if not isinstance(value, str):
            break
        candidate = value.strip()
        if not candidate:
            return {}
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{context} returned a JSON string, not a JSON object "
                f"(error: {exc}; first 200 chars: {raw[:200]!r})"
            ) from exc

    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    raise ValueError(
        f"{context} returned {type(value).__name__}, expected a JSON object "
        f"(first 200 chars: {raw[:200]!r})"
    )


def _json_preview(value: Any) -> str:
    if value is None:
        return ""
    try:
        return json.dumps(value)[:200]
    except TypeError:
        return str(value)[:200]


async def verify_deal_metrics(deal, db, *, sections: set[str] | None = None) -> dict:
    raise LegacyReviewRetired()


def apply_corrections(metrics: dict, verification: dict) -> tuple[dict, list[str]]:
    """Apply source-backed proposals without overwriting user locks or zeros.

    Corrections are provisional until the automatic follow-up source check.
    """
    from app.services.canonical_metrics import get_path
    from app.services.data_integrity import METRIC_SECTIONS, _invalidate_review_resolutions, is_path_locked

    metrics = _coerce_json_object(metrics, _json_preview(metrics), "Metrics corrections input")
    verification = _coerce_json_object(verification, _json_preview(verification), "Verification corrections input")
    changes = []
    changed_paths = []
    prov = dict(metrics.get("_provenance") or {})
    locks = metrics.get("_locks") or {}

    def apply(row, value, missing_only=False):
        if not isinstance(row, dict) or value is None:
            return
        section, field = row.get("section"), row.get("field")
        if section not in METRIC_SECTIONS or not isinstance(field, str):
            return
        parts = field.split(".")
        if any(not part or part.startswith("_") for part in parts):
            return
        path = f"{section}.{field}"
        p = dict(prov.get(path) or {})
        if is_path_locked(metrics, path) or not str(row.get("source") or "").strip():
            return
        previous = get_path(metrics, path)
        section_values = metrics.get(section)
        has_alias = len(parts) > 1 and isinstance(section_values, dict) and field in section_values
        if (previous == value and not has_alias) or (missing_only and previous not in (None, "")):
            return
        block = metrics.setdefault(section, {})
        # Early records stored both dotted and nested versions of scenario
        # values. Updating only the nested copy leaves a permanent conflict.
        if len(parts) > 1 and isinstance(block, dict):
            block.pop(field, None)
        for part in parts[:-1]:
            if not isinstance(block, dict):
                return
            child = block.get(part)
            block[part] = dict(child) if isinstance(child, dict) else ({"description": child} if isinstance(child, str) else {})
            block = block[part]
        if not isinstance(block, dict):
            return
        block[parts[-1]] = value
        p.update({
            "previous_value": previous,
            "corrected_value": value,
            "correction_source": row["source"],
            "correction_note": row.get("note") or "",
            "status": "extracted",
        })
        p.pop("verified_at", None)
        prov[path] = p
        changed_paths.append(path)
        changes.append(f"CORRECTED {path}: {previous} -> {value} (Source: {row['source']})")

    for row in verification.get("audit_results", []) or []:
        if isinstance(row, dict) and row.get("status") in {"wrong", "calculated", "missing"}:
            apply(row, row.get("correct_value", row.get("found_value")), row.get("status") == "missing")
    for row in verification.get("missing_data", []) or []:
        if isinstance(row, dict):
            apply(row, row.get("found_value"), missing_only=True)

    metrics["_provenance"] = prov
    if changed_paths:
        _invalidate_review_resolutions(metrics, changed_paths)
    return metrics, changes


async def verify_with_corrections(deal, db, auto_correct=True):
    """Check proposals once more against sources; never loop on disagreements."""
    from app.services.data_integrity import METRIC_SECTIONS

    verification = await verify_deal_metrics(deal, db)
    metrics = deal.metrics
    before = {s: json.dumps(metrics.get(s), sort_keys=True, default=str) for s in METRIC_SECTIONS}
    changes = []
    if auto_correct:
        metrics, changes = apply_corrections(metrics, verification)
    changed_sections = {
        s for s in METRIC_SECTIONS
        if before[s] != json.dumps(metrics.get(s), sort_keys=True, default=str)
    }
    if changed_sections:
        deal.metrics = metrics
        # A failed follow-up must fail the pipeline rather than bless proposals.
        followup = await verify_deal_metrics(deal, db, sections=changed_sections)
        metrics = deal.metrics
        verification = {
            "audit_results": [
                r for r in verification.get("audit_results", [])
                if r.get("section") not in changed_sections
            ] + followup.get("audit_results", []),
            "missing_data": [
                r for r in verification.get("missing_data", [])
                if r.get("section") not in changed_sections
            ] + followup.get("missing_data", []),
            "summary": {
                **verification.get("summary", {}),
                "cache_hit": False,
                "corrections_rechecked": True,
            },
        }
        # The old full-document cache describes pre-correction values.
        metrics.pop("_verification_cache", None)
    return metrics, verification, changes
