"""Check the published analysis with the same evidence used by each deal view."""

import math
import re

from app.services.financial_presentation import RETURN_LABELS, accepted_return_fact
from app.services.review_coverage import ACCEPTED_STATES
from app.services.source_evidence import normalized_text


TOTAL = "deal_structure.total_project_cost"
BUDGET_TOTAL = "construction_costs.total_project_cost"
EQUITY = "deal_structure.total_equity_required"
DEBT = "deal_structure.debt_amount"
CONSTRUCTION_LOAN = "deal_structure.construction_loan_amount"
FINANCING_COSTS = "construction_costs.financing_costs"
DEVELOPMENT_COST = "construction_costs.development_cost_before_financing"
BUDGET_ADJUSTMENTS = (
    "construction_costs.land_and_design_carry_costs", "construction_costs.interim_noi_adjustment",
)
COSTS = (
    "construction_costs.land_cost_total", "construction_costs.hard_costs_total",
    "construction_costs.soft_costs_total", "construction_costs.financing_costs",
)
DETAILED_COSTS = (
    "construction_costs.land_cost_total", "construction_costs.preconstruction_soft_costs",
    "construction_costs.city_agency_fees", "construction_costs.offsite_development_costs",
    "construction_costs.onsite_construction_costs", "construction_costs.construction_leaseup_soft_costs",
    "construction_costs.financing_costs",
)
RETURN_CONTEXT = (
    ("scenario", "scenario"), ("investor_class", "investor class"),
    ("basis", "calculation basis"), ("period", "return period"),
)
NON_FUNDING_KINDS = {"peak_balance", "modeled_payoff"}
NON_FUNDING_PHASES = {"permanent", "bridge", "refi", "refinance", "refinancing", "payoff"}
NON_FUNDING_BASIS = re.compile(
    r"\b(?:pay\s*off|peak|refi(?:nanc(?:e[ds]?|ing))?|"
    r"(?:loan|debt|principal|outstanding|remaining|ending|closing)\s+balance|"
    r"(?:principal|debt|balance)\s+outstanding|permanent financing|bridge loan)\b"
)


def _result(key, label, status, detail, paths=()):
    return {"key": key, "label": label, "status": status, "detail": detail, "paths": list(paths)}


def _accepted_number(facts, path):
    fact = facts.get(path) or {}
    value = fact.get("value")
    if fact.get("state") in ACCEPTED_STATES and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def _different_context(facts, paths):
    for dimension in ("currency", "debt_phase", "period"):
        scopes = {(facts[path].get("identity") or {}).get(dimension, "").casefold().strip() for path in paths}
        if len(scopes - {"", "unspecified"}) > 1:
            return True
    return False


def _reconcile(facts, key, label, component_paths, total_path, difference_message):
    paths = (*component_paths, total_path)
    values = [_accepted_number(facts, path) for path in paths]
    if any(value is None for value in values):
        return _result(key, label, "incomplete", "Some amounts still need source evidence.",
                       [path for path, value in zip(paths, values) if value is None])
    if _different_context(facts, paths):
        return _result(key, label, "attention", "The amounts use different phases, periods, or currencies.", paths)
    difference = math.fsum(values[:-1]) - values[-1]
    if abs(difference) > 1:
        return _result(key, label, "attention", difference_message.format(difference=abs(difference)), paths)
    return _result(key, label, "checked", "The accepted amounts reconcile within one currency unit.", paths)


def _financing_citation(evidence):
    doc_id, content_hash = evidence.get("document_id"), evidence.get("content_hash")
    if not doc_id or not content_hash:
        return None
    if evidence.get("sheet") and evidence.get("cell"):
        return doc_id, content_hash, normalized_text(evidence["sheet"]), normalized_text(evidence["cell"])
    if evidence.get("page"):
        if all(evidence.get(key) for key in ("table_index", "table_row", "table_column")):
            return doc_id, content_hash, evidence["page"], evidence["table_index"], evidence["table_row"], evidence["table_column"]
        if quote := normalized_text(evidence.get("excerpt")):
            return doc_id, content_hash, evidence["page"], quote
    return None


def _non_funding_balance(fact, financing, *, selected_kind=None):
    identity = fact.get("identity") or {}
    if selected_kind in NON_FUNDING_KINDS or normalized_text(identity.get("debt_phase")) in NON_FUNDING_PHASES:
        return True
    for dimension in ("basis", "period"):
        context = normalized_text(identity.get(dimension)).replace("_", " ").replace("-", " ")
        if NON_FUNDING_BASIS.search(context):
            return True

    citations = {_financing_citation(item) for item in fact.get("evidence", [])} - {None}
    if not citations:
        return False
    return any(
        measure.get("kind") in NON_FUNDING_KINDS and measure.get("state") == "checked"
        and measure.get("amount") == fact.get("value")
        and any(_financing_citation(item) in citations for item in measure.get("evidence", []))
        for measure in financing.get("measures", [])
    )


def _funding_check(facts, financing):
    label = "Funding"
    candidates = [path for path in (DEBT, CONSTRUCTION_LOAN) if _accepted_number(facts, path) is not None]
    excluded = [
        path for path in candidates
        if _non_funding_balance(facts[path], financing,
                                selected_kind=financing.get("debt_amount_kind") if path == DEBT else None)
    ]
    debt_path = next((path for path in candidates if path not in excluded), None)
    if debt_path is None and excluded:
        draw_checked = any(measure.get("kind") == "draw" and measure.get("state") == "checked"
                           for measure in financing.get("measures", []))
        detail = ("Use the reviewed construction draw with costs on the same basis."
                  if draw_checked else "The saved debt measures a different phase or balance. Find funding and costs on the same basis.")
        return _result("funding", label, "incomplete",
                       detail, excluded)
    cost = TOTAL if _accepted_number(facts, TOTAL) is not None else BUDGET_TOTAL
    result = _reconcile(facts, "funding", label, (debt_path or DEBT, EQUITY), cost,
                        "Debt plus equity differs from project cost by {difference:,.0f}. Check for another funding source or use.")
    if result["status"] == "attention" and debt_path and (facts.get(DEVELOPMENT_COST) or {}).get("value") is not None:
        return _pre_financing_funding_check(facts, financing, debt_path, cost)
    return result


def _pre_financing_funding_check(facts, financing, debt_path, total_path):
    """A draw may fund an explicit development subtotal before finance costs."""
    paths = (debt_path, EQUITY, DEVELOPMENT_COST, FINANCING_COSTS, total_path)
    values = [_accepted_number(facts, path) for path in paths]
    if any(value is None for value in values):
        return _result("funding", "Funding", "incomplete", "The funding bridge needs reviewed development and financing costs.",
                       [path for path, value in zip(paths, values) if value is None])
    if _different_context(facts, paths):
        return _result("funding", "Funding", "attention", "The funding and cost amounts use different phases, periods, or currencies.", paths)
    draw, equity, development_cost, financing_cost, total = values
    citations = {_financing_citation(item) for item in facts[debt_path].get("evidence", [])} - {None}
    current_draw = any(
        measure.get("kind") == "draw" and measure.get("state") == "checked" and measure.get("amount") == draw
        and any(_financing_citation(item) in citations for item in measure.get("evidence", []))
        for measure in financing.get("measures", [])
    )
    if not current_draw:
        return _result("funding", "Funding", "incomplete", "Match the construction funding amount to a reviewed draw source.", (debt_path,))
    budget = _budget_check(facts)
    if budget["status"] != "checked":
        return _result("funding", "Funding", budget["status"], "Reconcile the reviewed construction budget before completing the funding bridge.", budget["paths"])
    if abs(total - financing_cost - development_cost) > 1:
        return _result("funding", "Funding", "attention", "The reviewed development subtotal plus financing costs differs from total project cost.", paths)
    if abs(draw + equity - development_cost) > 1:
        return _result("funding", "Funding", "attention", "The construction draw plus equity differs from the reviewed development subtotal.", paths)
    return _result("funding", "Funding", "checked",
                   "The reviewed construction draw plus equity reconciles to development cost before financing. Adding financing costs reconciles to total project cost within one currency unit.",
                   paths)


def _budget_check(facts):
    label = "Construction budget"
    structure_total, budget_total = (_accepted_number(facts, path) for path in (TOTAL, BUDGET_TOTAL))
    if structure_total is not None and budget_total is not None:
        if _different_context(facts, (TOTAL, BUDGET_TOTAL)):
            return _result("budget", label, "attention", "The two project cost totals use different scopes.", (TOTAL, BUDGET_TOTAL))
        if abs(structure_total - budget_total) > 1:
            return _result("budget", label, "attention", "The accepted project cost and budget total differ.", (TOTAL, BUDGET_TOTAL))
    total_path = BUDGET_TOTAL if budget_total is not None else TOTAL
    # Some source budgets use phases in place of aggregate hard and soft costs.
    # Keep each complete breakdown independent so a subtotal cannot be counted twice.
    components = DETAILED_COSTS if all(_accepted_number(facts, path) is not None for path in DETAILED_COSTS) else COSTS
    components += tuple(path for path in BUDGET_ADJUSTMENTS if (facts.get(path) or {}).get("value") is not None)
    return _reconcile(facts, "budget", label, components, total_path,
                      "The budget components differ from the total by {difference:,.0f}. Check for other costs or overlapping subtotals.")


def _return_check(analysis, coverage):
    label = "Return context"
    facts = [fact for key, _ in RETURN_LABELS if (fact := accepted_return_fact(analysis, key))]
    schedule = analysis.get("return_schedule")
    missing = {}
    for fact in facts:
        identity = fact.get("identity") or {}
        for key, name in RETURN_CONTEXT:
            if str(identity.get(key) or "").casefold().strip() in {"", "unspecified", "unknown"}:
                missing.setdefault(fact["path"], []).append(name)
    if missing:
        fields = ", ".join(dict.fromkeys(name for names in missing.values() for name in names))
        return _result("returns", label, "attention", f"Confirm the {fields} for the displayed return.", missing)
    if facts or (schedule and any(row.get("cash_on_cash_pct") is not None for row in schedule["rows"])):
        return _result("returns", label, "checked", "The published projection includes its investor class, basis, and period.")
    status = next((group["status"] for group in coverage["groups"] if group["key"] == "primary_return"), None)
    if status in {"not_stated", "not_applicable"}:
        return _result("returns", label, status, "The primary return was accounted for in the source review.")
    return _result("returns", label, "incomplete", "A source-supported projection is still needed for the primary strategy.")


def review_readiness(analysis):
    coverage = analysis["review_coverage"]
    source_status = coverage["sources"]["status"]
    source_detail = {
        "read": "Reading completed for the active sources.",
        "unread": "Open Documents to read or reprocess the active sources.",
        "partial": "Review reading warnings in Documents before concluding a value is absent.",
        "unknown": "Check whether all active source pages and sheets were read.",
        "no_documents": "Add the offering or model in Documents.",
    }
    checks = [
        _result("sources", "Document reading", "checked" if source_status == "read" else "incomplete", source_detail[source_status]),
        _funding_check(analysis["facts"], analysis.get("financing") or {}),
        _budget_check(analysis["facts"]),
        _return_check(analysis, coverage),
    ]
    if unit_cost := analysis.get("unit_cost_check"):
        checks.insert(3, _result("unit_cost", "Project cost per unit", **unit_cost))
    return {"checks": checks, "attention_count": sum(check["status"] in {"attention", "incomplete"} for check in checks)}
