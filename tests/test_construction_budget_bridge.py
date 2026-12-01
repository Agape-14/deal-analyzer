"""A construction draw funds a cited subtotal before financing costs."""
import copy

import pytest

from app.services.math_checker import run_math_checks
from app.services.review_coverage import build_review_coverage
from app.services.review_readiness import review_readiness


TOTAL = "deal_structure.total_project_cost"
EQUITY = "deal_structure.total_equity_required"
DEBT = "deal_structure.debt_amount"
DRAW = "deal_structure.construction_loan_amount"
FINANCING = "construction_costs.financing_costs"
DEVELOPMENT = "construction_costs.development_cost_before_financing"
CARRY = "construction_costs.land_and_design_carry_costs"
INTERIM_NOI = "construction_costs.interim_noi_adjustment"


def source_quote(excerpt):
    return {"document_id": 1, "content_hash": "current", "page": 1, "excerpt": excerpt}


def reviewed_budget():
    amounts = {
        TOTAL: 1_090_001, EQUITY: 390_000, DEBT: 700_001, DRAW: 600_000,
        "construction_costs.land_cost_total": 200_000,
        "construction_costs.hard_costs_total": 600_000,
        "construction_costs.soft_costs_total": 180_000,
        FINANCING: 100_000, DEVELOPMENT: 990_000, CARRY: 20_000, INTERIM_NOI: -10_000,
    }
    facts = {
        path: {"path": path, "state": "checked", "value": value,
               "identity": {"currency": "USD", "debt_phase": "construction", "period": "Development"}}
        for path, value in amounts.items()
    }
    draw_evidence = [source_quote("Construction loan draw $600,000.")]
    payoff_evidence = [source_quote("Construction balance at payoff $700,001.")]
    facts[DRAW]["evidence"] = draw_evidence
    facts[DEBT]["evidence"] = payoff_evidence
    return {
        "facts": facts,
        "financing": {"debt_amount_kind": "modeled_payoff", "measures": [
            {"kind": "draw", "amount": 600_000, "state": "checked", "evidence": draw_evidence},
            {"kind": "modeled_payoff", "amount": 700_001, "state": "checked", "evidence": payoff_evidence},
        ]},
        "review_coverage": {"sources": {"status": "read"},
                            "groups": [{"key": "primary_return", "status": "not_stated"}]},
    }


def checks(analysis):
    return {item["key"]: item for item in review_readiness(analysis)["checks"]}


def test_signed_budget_adjustments_and_explicit_subtotal_complete_the_funding_bridge():
    analysis = reviewed_budget()
    result = checks(analysis)
    assert result["budget"]["status"] == result["funding"]["status"] == "checked"
    assert CARRY in result["budget"]["paths"] and INTERIM_NOI in result["budget"]["paths"]
    assert DEVELOPMENT not in result["budget"]["paths"]
    assert DRAW in result["funding"]["paths"] and DEBT not in result["funding"]["paths"]
    assert DEVELOPMENT in result["funding"]["paths"] and FINANCING in result["funding"]["paths"]
    assert "before financing" in result["funding"]["detail"]


@pytest.mark.parametrize("missing", [CARRY, INTERIM_NOI, FINANCING, DEVELOPMENT])
def test_missing_bridge_inputs_cannot_be_assumed_zero(missing):
    analysis = reviewed_budget()
    del analysis["facts"][missing]
    assert checks(analysis)["funding"]["status"] != "checked"


@pytest.mark.parametrize("path", [CARRY, INTERIM_NOI, FINANCING, DEVELOPMENT])
def test_reported_adjustments_or_subtotal_need_acceptance(path):
    analysis = reviewed_budget()
    analysis["facts"][path]["state"] = "reported"
    result = checks(analysis)
    assert result["funding"]["status"] == "incomplete"
    if path in (CARRY, INTERIM_NOI):
        assert result["budget"]["status"] == "incomplete"
        assert path in result["budget"]["paths"]


@pytest.mark.parametrize("path,value", [
    (INTERIM_NOI, 10_000), (CARRY, 30_000), (DEVELOPMENT, 1_000_000),
    (DRAW, 610_000), (EQUITY, 400_000),
])
def test_real_cost_or_funding_gaps_remain_visible(path, value):
    analysis = reviewed_budget()
    analysis["facts"][path]["value"] = value
    assert checks(analysis)["funding"]["status"] != "checked"
    if path in (INTERIM_NOI, CARRY):
        assert checks(analysis)["budget"]["status"] == "attention"


@pytest.mark.parametrize("dimension,value", [("currency", "CAD"), ("period", "Year 5"), ("debt_phase", "permanent")])
def test_adjustment_context_must_match_the_budget(dimension, value):
    analysis = reviewed_budget()
    analysis["facts"][INTERIM_NOI]["identity"][dimension] = value
    result = checks(analysis)
    assert result["budget"]["status"] == result["funding"]["status"] == "attention"


def test_current_draw_evidence_is_required_for_the_pre_financing_bridge():
    analysis = reviewed_budget()
    for change in ("stale", "different source", "no draw"):
        candidate = copy.deepcopy(analysis)
        if change == "stale":
            candidate["financing"]["measures"][0]["state"] = "stale"
        elif change == "different source":
            candidate["facts"][DRAW]["evidence"] = [{**source_quote("Construction loan draw $600,000."), "content_hash": "other"}]
        else:
            candidate["financing"]["measures"] = candidate["financing"]["measures"][1:]
        assert checks(candidate)["funding"]["status"] == "incomplete"


@pytest.mark.parametrize("basis", ["Construction loan balance at payoff", "Modeled peak construction balance"])
def test_a_payoff_or_peak_cannot_qualify_even_when_a_draw_measure_exists(basis):
    analysis = reviewed_budget()
    analysis["facts"][DRAW]["identity"]["basis"] = basis
    result = checks(analysis)["funding"]
    assert result["status"] == "incomplete"
    assert set(result["paths"]) == {DEBT, DRAW}


@pytest.mark.parametrize("null_optionals", [False, True])
def test_ordinary_complete_budget_keeps_existing_behavior_without_adjustments(null_optionals):
    analysis = reviewed_budget()
    facts = analysis["facts"]
    for path in (CARRY, INTERIM_NOI, DEVELOPMENT):
        facts.pop(path)
        if null_optionals:
            facts[path] = {"path": path, "state": "reported", "value": None}
    facts[TOTAL]["value"] = 1_080_000
    facts[DEBT]["value"] = 690_000
    analysis["financing"] = {}
    assert checks(analysis)["budget"]["status"] == checks(analysis)["funding"]["status"] == "checked"


def test_math_cost_sum_preserves_the_sign_and_canonical_financing_cost():
    metrics = {"construction_costs": {
        "total_project_cost": 1_090_000, "hard_costs_total": 600_000, "soft_costs_total": 180_000,
        "land_cost_total": 200_000, "financing_costs": 100_000,
        "land_and_design_carry_costs": 20_000, "interim_noi_adjustment": -10_000,
    }}
    result, = [item for item in run_math_checks(metrics) if item["check"] == "Cost Components ≈ Total Project Cost"]
    assert result["status"] == "pass"
    assert result["expected"] == result["actual"] == "$1,090,000"
    assert "Land and design carry $20,000" in result["formula"]
    assert "Interim NOI adjustment $-10,000" in result["formula"]


@pytest.mark.parametrize("dimension,value", [
    ("currency", "CAD"), ("period", "Year 5"), ("debt_phase", "permanent"), ("scenario", "downside"),
])
def test_math_adjustment_scope_mismatch_cannot_pass_despite_matching_arithmetic(dimension, value):
    facts = reviewed_budget()["facts"]
    metrics = {"construction_costs": {path.split(".")[1]: fact["value"] for path, fact in facts.items()
                                      if path.startswith("construction_costs.")}}
    metrics["construction_costs"]["total_project_cost"] = 1_090_000
    contexts = {path: {**fact["identity"], "scenario": "base"} for path, fact in facts.items()}
    contexts["construction_costs.total_project_cost"] = {**facts[TOTAL]["identity"], "scenario": "base"}
    contexts[INTERIM_NOI][dimension] = value
    result, = [item for item in run_math_checks(metrics, contexts=contexts)
               if item["check"] == "Cost Components ≈ Total Project Cost"]
    assert result["status"] == "warn"
    assert "different source scopes" in result["difference"]


def test_budget_coverage_surfaces_adjustments_without_requiring_the_funding_subtotal():
    facts = reviewed_budget()["facts"]
    for include_subtotal in (True, False):
        candidate = copy.deepcopy(facts)
        if not include_subtotal:
            candidate.pop(DEVELOPMENT)
        coverage = build_review_coverage({}, candidate, {}, {}, None, [])
        result, = [group for group in coverage["groups"] if group["key"] == "construction_budget"]
        assert result["status"] == "available"
        assert result["missing"] == []
        assert {CARRY, INTERIM_NOI}.issubset(result["accepted_paths"])
        assert (DEVELOPMENT in result["accepted_paths"]) is include_subtotal


def test_development_subtotal_cannot_replace_the_full_project_cost_in_coverage():
    facts = {DEVELOPMENT: reviewed_budget()["facts"][DEVELOPMENT]}
    coverage = build_review_coverage({}, facts, {}, {}, None, [])
    result, = [group for group in coverage["groups"] if group["key"] == "construction_budget"]
    assert "Project cost" in result["missing"]
