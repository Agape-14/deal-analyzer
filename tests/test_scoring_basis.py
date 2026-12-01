"""Contingency and funding checks use the scoped, accepted economic inputs."""

import copy
from types import SimpleNamespace

import pytest

from app.services.analysis import build_analysis, digest, effective_scores, flatten, score_accepted_deal
from app.services.analysis_store import document_manifest
from app.services.math_checker import MATH_CHECK_POLICY, run_math_checks


EQUITY = "deal_structure.total_equity_required"
CONTINGENCY = "construction_costs.contingency_pct"
BUDGET_TOTAL = "construction_costs.total_project_cost"
INCLUDES_PREFERRED = "Includes preferred equity and net income"
TOTAL_COST_BASIS = "Owner contingency divided by total project cost"


def funding(equity=400_000):
    return {
        "deal_structure": {
            "total_project_cost": 1_000_000,
            "debt_amount": 600_000,
            "total_equity_required": equity,
            "preferred_equity_amount": 100_000,
        },
    }


def budget(percent, *, total=1_000_000):
    return {
        "construction_costs": {
            "total_project_cost": total,
            "hard_costs_total": 500_000,
            "contingency_total": 50_000,
            "contingency_pct": percent,
        },
    }


def check(metrics, prefix, **options):
    [result] = [row for row in run_math_checks(metrics, **options) if row["check"].startswith(prefix)]
    return result


@pytest.mark.parametrize("basis,equity,includes_preferred,status", [
    (INCLUDES_PREFERRED, 400_000, True, "pass"),
    (INCLUDES_PREFERRED, 500_000, True, "fail"),
    ("Excludes preferred equity", 300_000, False, "pass"),
    ("Excludes preferred equity", 400_000, False, "fail"),
    (None, 300_000, False, "pass"),
])
def test_funding_uses_preferred_equity_basis_and_still_detects_real_gaps(basis, equity, includes_preferred, status):
    metrics = funding(equity)
    if basis:
        metrics["_fact_context"] = {EQUITY: {"basis": basis}}
    result = check(metrics, "Total Project Cost = Equity + Debt")

    title = "Total Project Cost = Equity + Debt"
    if not includes_preferred:
        title += " + Pref Equity"
    assert result["check"] == title
    assert result["status"] == status


def test_math_can_use_the_context_chosen_by_canonical_analysis():
    metrics = funding()
    metrics["_fact_context"] = {EQUITY: {"basis": "Excludes preferred equity"}}

    assert check(metrics, "Total Project Cost = Equity + Debt")["status"] == "fail"
    accepted_contexts = {EQUITY: {"basis": INCLUDES_PREFERRED}}
    result = check(metrics, "Total Project Cost = Equity + Debt", contexts=accepted_contexts)
    assert result["status"] == "pass"
    assert metrics["_fact_context"][EQUITY]["basis"] == "Excludes preferred equity"
    metrics["_fact_context"] = accepted_contexts
    assert check(metrics, "Total Project Cost = Equity + Debt", contexts={})["status"] == "fail"


@pytest.mark.parametrize("basis,percent,denominator,status", [
    (TOTAL_COST_BASIS, 5, "Total Project Cost", "pass"),
    (TOTAL_COST_BASIS, 10, "Total Project Cost", "fail"),
    ("Hard costs", 10, "Hard Costs", "pass"),
    (None, 10, "Hard Costs", "pass"),
])
def test_contingency_checks_published_denominator_without_matching_by_arithmetic(basis, percent, denominator, status):
    metrics = budget(percent)
    if basis:
        metrics["_fact_context"] = {CONTINGENCY: {"basis": basis}}
    result = check(metrics, "Contingency %")
    assert result["check"] == f"Contingency % = Contingency / {denominator}"
    assert result["status"] == status


@pytest.mark.parametrize("basis,total,other_period", [
    ("Percent of eligible site costs", 1_000_000, "Budget year 1"),
    (TOTAL_COST_BASIS, None, "Budget year 1"),
    (TOTAL_COST_BASIS, 1_000_000, "Budget year 2"),
])
def test_contingency_warns_on_unavailable_or_conflicting_denominator(basis, total, other_period):
    metrics = budget(10, total=total)
    metrics["_fact_context"] = {
        CONTINGENCY: {"basis": basis, "period": "Budget year 1", "currency": "USD"},
        BUDGET_TOTAL: {"period": other_period, "currency": "USD"},
    }
    assert check(metrics, "Contingency")["status"] == "warn"


def manual_metrics(metrics):
    return {**metrics, "_provenance": {path: {"status": "manual"} for path in flatten(metrics)}}


def test_score_with_matching_analysis_hash_recomputes_when_math_policy_is_old():
    metrics = manual_metrics(funding())
    metrics["_fact_context"] = {EQUITY: {"basis": INCLUDES_PREFERRED}}
    deal = SimpleNamespace(metrics=metrics, property_type="multifamily", documents=[], analysis_snapshot=build_analysis(metrics))
    prior = score_accepted_deal(deal, metrics)
    assert prior["math_policy"] == MATH_CHECK_POLICY
    assert prior["analysis_input_hash"] == deal.analysis_snapshot["input_hash"]
    prior.pop("math_policy")
    prior["data_quality"]["math_summary"]["fail"] = 17
    deal.scores = prior
    retained = copy.deepcopy(prior)

    current = effective_scores(deal)
    assert current["math_policy"] == MATH_CHECK_POLICY
    assert current["analysis_input_hash"] == deal.analysis_snapshot["input_hash"]
    assert current["data_quality"]["math_summary"]["fail"] == 0
    assert deal.scores == retained


def test_current_source_check_supplies_scope_for_a_locked_manual_funding_input():
    quote = "Required equity of $400,000 includes preferred equity and net income."
    doc = SimpleNamespace(
        id=1, filename="synthetic.pdf", file_sha256="a" * 64, page_count=1, source_role="active",
        extracted_text=f"--- Page 1 ---\n{quote}",
    )
    citation = {
        "source_doc_id": doc.id, "source_document_hash": doc.file_sha256, "source_doc_name": doc.filename,
        "source_page": 1, "source_excerpt": quote,
    }
    metrics = manual_metrics(funding())
    metrics["_locks"] = {EQUITY: True}
    metrics["_provenance"][EQUITY] = {
        "source": "manual", "status": "manual", "locked": True, **citation,
        "source_check_version": 1, "review_document_set": digest(document_manifest([doc])),
        "last_source_check": {
            "status": "confirmed", "at": "2026-01-01T00:00:00Z", "citation": citation,
            "context": {"basis": INCLUDES_PREFERRED},
        },
    }

    def score_for(source):
        deal = SimpleNamespace(property_type="multifamily", documents=[source])
        return score_accepted_deal(deal, metrics)["data_quality"]["math_summary"]

    reviewed = build_analysis(metrics, document_manifest([doc]))
    equity = reviewed["facts"][EQUITY]
    assert equity["state"] == "manual" and equity["locked"] is True and equity["value"] == 400_000
    assert score_for(doc)["fail"] == 0

    stale_hash = SimpleNamespace(**(vars(doc) | {"file_sha256": "b" * 64}))
    excluded = SimpleNamespace(**(vars(doc) | {"source_role": "superseded"}))
    for source in (stale_hash, excluded):
        failed_titles = [row["check"] for row in score_for(source)["blocking"]]
        assert "Total Project Cost = Equity + Debt + Pref Equity" in failed_titles
