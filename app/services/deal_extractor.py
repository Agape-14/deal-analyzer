"""Legacy metric normalization and extraction compatibility."""

from app.config import LegacyReviewRetired


async def extract_metrics_from_docs(doc_texts: list[dict], doc_paths: list[str] | None = None) -> dict:
    raise LegacyReviewRetired()


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _safe_num(val):
    """Safely convert to float, returns None if not possible."""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _post_process_metrics(metrics: dict):
    """Fill only unambiguous missing derived values; never rewrite source facts.

    Cash yield is not IRR, cost is not market value, and construction debt is
    not permanent debt. Those distinctions must survive extraction/correction.
    A calculated value remains provisional until its inputs are verified.
    """
    from app.services.canonical_metrics import get_path, bad_source
    from app.services.data_integrity import is_path_locked

    prov = dict(metrics.get("_provenance") or {})
    locks = metrics.get("_locks") or {}

    def derive(path, inputs, calculate):
        section, field = path.split(".", 1)
        block = metrics.setdefault(section, {})
        if not isinstance(block, dict):
            return
        existing = prov.get(path) or {}
        if is_path_locked(metrics, path) or block.get(field) is not None:
            return
        values = [_safe_num(get_path(metrics, key)) for key in inputs]
        if any(value is None for value in values):
            return
        if any(bad_source(prov.get(key)) for key in inputs):
            return
        try:
            value = calculate(*values)
        except (ZeroDivisionError, ValueError, OverflowError):
            return
        if value is None:
            return
        block[field] = value
        checked = all(
            (prov.get(key) or {}).get("status") in {"confirmed", "manual", "calculated"}
            for key in inputs
        )
        prov[path] = {
            "source": "calculated",
            "status": "calculated" if checked else "extracted",
            "dependencies": list(inputs),
            "extracted_at": _now_iso(),
            "verification_note": "Derived from " + ", ".join(inputs),
        }

    def ratio(a, b, scale=1, digits=2):
        return round(a / b * scale, digits) if a >= 0 and b > 0 else None

    # Explicitly label debt / cost as LTC. Do not manufacture an LTV.
    derive("deal_structure.loan_to_cost",
           ["deal_structure.debt_amount", "deal_structure.total_project_cost"],
           lambda debt, cost: ratio(debt, cost, 100, 1))
    derive("underwriting_checks.yield_on_cost",
           ["financial_projections.stabilized_noi", "deal_structure.total_project_cost"],
           lambda noi, cost: ratio(noi, cost, 100))
    # DSCR requires actual annual debt service, including amortization.
    derive("underwriting_checks.dscr",
           ["financial_projections.stabilized_noi", "financial_projections.annual_debt_service"],
           ratio)

    for target, source in (
        ("hard_costs_total", "financial_projections.hard_costs"),
        ("land_cost_total", "financial_projections.land_cost"),
        ("soft_costs_total", "financial_projections.soft_costs"),
        ("contingency_total", "financial_projections.contingency"),
        ("total_project_cost", "deal_structure.total_project_cost"),
    ):
        derive("construction_costs." + target, [source], lambda value: value)

    for total, per_unit in (
        ("total_project_cost", "total_project_cost_per_unit"),
        ("hard_costs_total", "hard_costs_per_unit"),
        ("land_cost_total", "land_cost_per_unit"),
        ("soft_costs_total", "soft_costs_per_unit"),
    ):
        derive("construction_costs." + per_unit,
               ["construction_costs." + total, "project_details.unit_count"],
               lambda cost, units: ratio(cost, units, digits=0))
    derive("construction_costs.hard_costs_per_sqft",
           ["construction_costs.hard_costs_total", "project_details.total_sqft"], ratio)
    derive("construction_costs.contingency_pct",
           ["construction_costs.contingency_total", "construction_costs.hard_costs_total"],
           lambda contingency, hard: ratio(contingency, hard, 100, 1))
    metrics["_provenance"] = prov
