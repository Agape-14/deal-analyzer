"""Project the reviewed record into the detail sections of both exports."""

from app.services.analysis import REGISTRY
from app.services.canonical_metrics import get_path, present
from app.services.financial_presentation import RETURN_LABELS, accepted_return_fact, optional_sale_returns, source_reference

DETAIL_SECTIONS = {
    "deal_structure": "Deal structure",
    "project_details": "Project details",
    "construction_costs": "Construction costs",
    "financial_projections": "Financial projections",
    "underwriting_checks": "Underwriting",
    "market_location": "Market",
    "sponsor_evaluation": "Sponsor",
    "target_returns": "Returns",
}
DETAIL_STATUSES = {"checked": "Checked", "calculated": "Calculated", "manual": "Analyst resolved"}
CONTEXT_FIELDS = (
    ("scenario", "Scenario"), ("investor_class", "Investor class"), ("basis", "Basis"),
    ("period", "Period"), ("debt_phase", "Debt phase"), ("currency", "Currency"),
)


def published_return_paths(analysis):
    """Use the same primary and optional return selections as the main reports."""
    headline = [accepted_return_fact(analysis, key) for key, _ in RETURN_LABELS]
    return {fact["path"] for fact in [*headline, *optional_sale_returns(analysis)] if fact}


def is_scoped_return(path, unit):
    return path.startswith("target_returns.") and unit in {"percent", "multiple"} and path != "target_returns.total_fee_drag"


def detail_section(path):
    group = path.split(".")[0]
    return DETAIL_SECTIONS.get(group, group.replace("_", " ").capitalize())


def detail_display(value, unit, currency=None):
    if unit == "currency":
        amount = f"{value:,.2f}"
        return f"{currency} {amount}" if currency else amount
    if unit == "percent":
        return f"{value:,.2f}%"
    if unit == "multiple":
        return f"{value:,.2f}×"
    if unit == "count":
        return f"{value:,.0f}"
    if unit in {"years", "months"}:
        number = f"{value:,.6f}".rstrip("0").rstrip(".")
        return f"{number} {unit}"
    if unit == "waterfall_tiers" and not isinstance(value, str):
        return " | ".join(
            f"Threshold {tier['threshold']:g}, LP {tier['lp_split']:g}%, GP {tier['gp_split']:g}%"
            for tier in value
        )
    return value


def scoped_detail_context(identity):
    return " · ".join(
        f"{label}: {value}" for key, label in CONTEXT_FIELDS
        if (value := identity.get(key)) and value.casefold() not in {"unknown", "unspecified"}
    ) or None


def reviewed_detail_rows(analysis):
    """Withhold unreviewed facts and returns suppressed by the current selection."""
    metrics = analysis.get("accepted_metrics") or {}
    allowed_returns = published_return_paths(analysis)
    rows = []
    for path, fact in (analysis.get("facts") or {}).items():
        spec = REGISTRY.get(path)
        status = DETAIL_STATUSES.get(fact.get("state"))
        value = fact.get("value")
        if not spec or not status or not present(value):
            continue
        unit, label = spec
        if is_scoped_return(path, unit):
            if path not in allowed_returns:
                continue
        elif value != get_path(metrics, path):
            continue
        if path == "deal_structure.debt_amount":
            label = (analysis.get("financing") or {}).get("debt_amount_label") or label
        identity = fact["identity"]
        currency = identity.get("currency")
        if currency and currency.casefold() in {"unknown", "unspecified"}:
            currency = None
        display = detail_display(value, unit, currency)
        rows.append({
            "path": path, "section": detail_section(path), "label": label,
            "value": display if unit == "waterfall_tiers" else value,
            "display": display, "unit": unit, "status": status,
            "context": scoped_detail_context(identity),
            "formula": fact.get("formula") or None,
            "source": source_reference(fact.get("evidence")) or None,
        })
    sections = {name: index for index, name in enumerate(DETAIL_SECTIONS.values())}
    return sorted(rows, key=lambda row: (sections.get(row["section"], len(sections)), row["path"]))
