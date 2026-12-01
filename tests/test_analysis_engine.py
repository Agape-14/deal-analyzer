"""Deterministic trust boundaries and transactional snapshot journeys."""
import copy

import pytest

from app.services.analysis import build_analysis, flatten


def manual_metrics():
    metrics = {
        "target_returns": {"primary_strategy": "hold", "hold_scenario": {"cash_on_cash_return": 8}},
        "deal_structure": {"total_project_cost": 1000000, "total_equity_required": 400000, "debt_amount": 600000, "minimum_investment": 25000},
        "project_details": {"unit_count": 10},
    }
    metrics["_provenance"] = {path: {"status": "manual"} for path in flatten(metrics)}
    return metrics


def test_unknown_fields_never_enter_accepted_inputs_and_optional_fields_are_not_chores():
    metrics = manual_metrics()
    metrics["market_location"] = {"walk_score": None, "invented_magic_score": 99}
    result = build_analysis(metrics)
    assert result["questions"] == []
    assert result["returns"]["cash_on_cash"] == 8
    assert "market_location" not in result["accepted_metrics"]
    assert "market_location.invented_magic_score" in result["unclassified_paths"]
    assert result["coverage"]["manual"] > 0


def test_hold_questions_exclude_optional_irr_and_duplicate_yield_aliases():
    metrics = manual_metrics()
    metrics["target_returns"].update(gross_irr=24, net_irr=None, target_equity_multiple=None, distribution_yield=None)
    metrics["_provenance"]["target_returns.gross_irr"] = {"status": "wrong"}
    analysis = build_analysis(metrics)
    assert analysis["questions"] == []
    assert analysis["facts"]["target_returns.gross_irr"]["state"] == "disputed"
    metrics["_provenance"]["target_returns.hold_scenario.cash_on_cash_return"] = {"status": "wrong"}
    issues = [i for q in build_analysis(metrics)["questions"] for i in q["issues"]]
    assert [i["path"] for i in issues] == ["target_returns.hold_scenario.cash_on_cash_return"]


def test_hold_multiple_requires_hold_context_even_when_legacy_value_is_manual():
    metrics = manual_metrics()
    path = "target_returns.target_equity_multiple"
    metrics["target_returns"].update(target_equity_multiple=3.4,
        sale_scenario={"sale_equity_multiple": 3.4, "is_hypothetical": True})
    metrics["_provenance"][path] = {"status": "manual", "source": "manual"}
    metrics["_locks"] = {path: True}
    analysis = build_analysis(metrics)
    assert analysis["returns"]["target_equity_multiple"] is None
    assert analysis["facts"][path]["value"] == 3.4
    assert analysis["facts"][path]["locked"] is True
    assert analysis["questions"] == []
    metrics["_fact_context"] = {path: {"scenario": "hold"}}
    assert build_analysis(metrics)["returns"]["target_equity_multiple"] == 3.4
    metrics["_fact_context"][path]["scenario"] = "sale"
    assert build_analysis(metrics)["returns"]["target_equity_multiple"] is None
    nested = "target_returns.hold_scenario.net_equity_multiple"
    metrics["target_returns"]["hold_scenario"]["net_equity_multiple"] = 1.6
    metrics["_provenance"][nested] = {"status": "manual"}
    assert build_analysis(metrics)["returns"]["target_equity_multiple"] == 1.6


def test_confirmed_without_a_real_locator_is_still_reported():
    metrics = manual_metrics()
    path = "target_returns.hold_scenario.cash_on_cash_return"
    metrics["_provenance"][path] = {"status": "confirmed", "confidence": 100, "source_doc_name": "Memo.pdf"}
    docs = [{"id": 1, "filename": "Memo.pdf", "content_hash": "a", "page_count": 5}]
    result = build_analysis(metrics, docs)
    assert result["facts"][path]["state"] == "reported"
    assert result["returns"]["cash_on_cash"] is None
    metrics["_provenance"][path].update(source_page=3, source_document_hash="a", source_check_version=1)
    result = build_analysis(metrics, docs)
    assert result["facts"][path]["state"] == "checked"
    assert result["returns"]["cash_on_cash"] == 8
    docs[0]["content_hash"] = "b"
    assert build_analysis(metrics, docs)["returns"]["cash_on_cash"] is None
    assert build_analysis(metrics, [])["returns"]["cash_on_cash"] is None


def test_dotted_and_nested_disagreement_is_not_silently_collapsed():
    metrics = manual_metrics()
    metrics["target_returns"]["hold_scenario.cash_on_cash_return"] = 11
    result = build_analysis(metrics)
    assert result["facts"]["target_returns.hold_scenario.cash_on_cash_return"]["state"] == "disputed"
    assert result["returns"]["cash_on_cash"] is None


def test_legacy_confirmed_locator_does_not_certify_unchecked_quote():
    metrics = manual_metrics()
    path = "target_returns.hold_scenario.cash_on_cash_return"
    metrics["_provenance"][path] = {"status": "confirmed", "source_doc_name": "Memo.pdf",
        "source_page": 1, "source_document_hash": "a", "source_excerpt": "Plausible but never checked"}
    docs = [{"id": 1, "filename": "Memo.pdf", "content_hash": "a", "page_count": 2}]
    result = build_analysis(metrics, docs)
    assert result["facts"][path]["state"] == "reported"
    assert "fresh check" in result["facts"][path]["reason"]
    assert result["returns"]["cash_on_cash"] is None


def test_derived_facts_recompute_and_withhold_when_dependency_is_challenged():
    metrics = manual_metrics()
    result = build_analysis(metrics)
    assert result["facts"]["deal_structure.loan_to_cost"]["value"] == 60
    metrics["deal_structure"]["total_project_cost"] = 2000000
    assert build_analysis(metrics)["facts"]["deal_structure.loan_to_cost"]["value"] == 30
    metrics["_provenance"]["deal_structure.total_project_cost"] = {"status": "wrong"}
    assert "loan_to_cost" not in build_analysis(metrics)["accepted_metrics"]["deal_structure"]


def test_explicit_different_investor_classes_do_not_mix():
    metrics = manual_metrics()
    metrics["target_returns"]["hold_scenario"]["target_irr"] = 14
    path = "target_returns.hold_scenario.target_irr"
    metrics["_provenance"][path] = {"status": "manual"}
    metrics["_fact_context"] = {path: {"investor_class": "Class B"}, "target_returns.hold_scenario.cash_on_cash_return": {"investor_class": "Class A"}}
    result = build_analysis(metrics)
    assert result["returns"]["target_irr"] is None
    assert result["returns"]["cash_on_cash"] is None
    metrics["_analysis_context"] = {"investor_class": "Class A"}
    result = build_analysis(metrics)
    assert result["returns"]["cash_on_cash"] == 8
    assert result["returns"]["target_irr"] is None


def test_unaccepted_and_optional_exit_classes_do_not_hide_accepted_hold_return():
    metrics = manual_metrics()
    hold = "target_returns.hold_scenario.cash_on_cash_return"
    forecast = "target_returns.hold_scenario.target_irr"
    exit_path = "target_returns.sale_scenario.sale_irr"
    metrics["target_returns"]["hold_scenario"]["target_irr"] = 14
    metrics["target_returns"]["sale_scenario"] = {"sale_irr": 17}
    metrics["_provenance"][exit_path] = {"status": "manual"}
    metrics["_fact_context"] = {hold: {"investor_class": "Class A"}, forecast: {"investor_class": "Class B"},
                                exit_path: {"investor_class": "Class C"}}
    analysis = build_analysis(metrics)
    assert analysis["facts"][forecast]["state"] == "reported"
    assert analysis["facts"][exit_path]["state"] == "manual"
    assert analysis["returns"]["cash_on_cash"] == 8
    assert analysis["returns"]["target_irr"] is None


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "8-12%"])
def test_non_numeric_point_values_cannot_become_headlines(value):
    metrics = manual_metrics()
    metrics["target_returns"]["hold_scenario"]["cash_on_cash_return"] = value
    assert build_analysis(metrics)["returns"]["cash_on_cash"] is None


@pytest.mark.asyncio
async def test_snapshot_history_resolution_and_stale_revision_are_atomic(client):
    deal_id = (await client.post("/api/deals", json={"project_name": "Snapshot test"})).json()["id"]
    await client.put(f"/api/deals/{deal_id}", json={"metrics": manual_metrics()})
    original = (await client.get(f"/api/deals/{deal_id}")).json()
    old_version = original["analysis"]["version"]
    assert original["analysis"]["facts"]["deal_structure.loan_to_cost"]["value"] == 60
    payload = {"expected_revision": original["revision"], "reason": "Updated signed budget", "fields": [{"path": "deal_structure.total_project_cost", "value": 2000000}]}
    saved = await client.post(f"/api/deals/{deal_id}/analysis/resolve", json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["analysis"]["facts"]["deal_structure.loan_to_cost"]["value"] == 30
    assert saved.json()["analysis"]["version"] > old_version
    assert (await client.post(f"/api/deals/{deal_id}/analysis/resolve", json=payload)).status_code == 409
    historic = (await client.get(f"/api/deals/{deal_id}/analysis/{old_version}")).json()
    assert historic == original["analysis"]
    current = (await client.get(f"/api/deals/{deal_id}")).json()
    assert current["metrics"]["_locks"]["deal_structure.total_project_cost"] is True
    before = current["analysis"]["version"]
    await client.put(f"/api/deals/{deal_id}", json={"notes": "An ordinary note"})
    assert (await client.get(f"/api/deals/{deal_id}")).json()["analysis"]["version"] == before


@pytest.mark.asyncio
async def test_concurrent_old_result_cannot_overwrite_manual_edit(client):
    from app.database import async_session
    from app.models import Deal
    from sqlalchemy.orm.exc import StaleDataError
    deal_id = (await client.post("/api/deals", json={"project_name": "Concurrent test"})).json()["id"]
    async with async_session() as slow, async_session() as fast:
        old = await slow.get(Deal, deal_id)
        fresh = await fast.get(Deal, deal_id)
        fresh.metrics = manual_metrics()
        await fast.commit()
        old.metrics = {"target_returns": {"target_irr": 99}}
        with pytest.raises(StaleDataError):
            await slow.commit()
        await slow.rollback()
    actual = (await client.get(f"/api/deals/{deal_id}")).json()
    assert actual["analysis"]["returns"]["cash_on_cash"] == 8
    assert "target_irr" not in actual["metrics"]["target_returns"]


@pytest.mark.asyncio
async def test_resolution_validation_rolls_back_all_fields(client):
    deal_id = (await client.post("/api/deals", json={"project_name": "Atomic validation"})).json()["id"]
    original = (await client.get(f"/api/deals/{deal_id}")).json()
    result = await client.post(f"/api/deals/{deal_id}/analysis/resolve", json={"expected_revision": original["revision"], "reason": "Reviewed source", "fields": [
        {"path": "deal_structure.debt_amount", "value": 1000}, {"path": "deal_structure.magic_score", "value": 100}]})
    assert result.status_code == 422
    actual = (await client.get(f"/api/deals/{deal_id}")).json()
    assert actual["analysis"] == original["analysis"]


@pytest.mark.asyncio
async def test_document_deletion_invalidates_source_supported_returns(client):
    from app.database import async_session
    from app.models import Deal, DealDocument
    deal_id = (await client.post("/api/deals", json={"project_name": "Source version"})).json()["id"]
    async with async_session() as db:
        doc = DealDocument(deal_id=deal_id, filename="Memo.pdf", file_path="", file_sha256="a", page_count=5)
        db.add(doc)
        await db.flush()
        deal = await db.get(Deal, deal_id)
        metrics = manual_metrics()
        metrics["_provenance"]["target_returns.hold_scenario.cash_on_cash_return"] = {"status": "confirmed", "source_doc_id": doc.id, "source_page": 2, "source_document_hash": "a", "source_check_version": 1}
        deal.metrics = metrics
        await db.commit()
        assert deal.analysis_snapshot["returns"]["cash_on_cash"] == 8
        await db.delete(doc)
        await db.commit()
        assert deal.analysis_snapshot["returns"]["cash_on_cash"] is None


def test_changed_document_package_rechecks_sources_without_erasing_manual_decisions():
    from app.services.analysis import digest
    metrics = manual_metrics()
    path = "target_returns.hold_scenario.cash_on_cash_return"
    docs = [{"id": 1, "filename": "Memo.pdf", "content_hash": "a", "page_count": 5}]
    metrics["_provenance"][path] = {"status": "confirmed", "source_doc_id": 1, "source_page": 2, "source_document_hash": "a", "source_check_version": 1}
    metrics["_verified_document_set"] = digest(docs)
    assert build_analysis(metrics, docs)["returns"]["cash_on_cash"] == 8
    docs.append({"id": 2, "filename": "Update.pdf", "content_hash": "b", "page_count": 3})
    analysis = build_analysis(metrics, docs)
    assert analysis["returns"]["cash_on_cash"] is None
    assert analysis["facts"]["deal_structure.debt_amount"]["state"] == "manual"


@pytest.mark.parametrize("path,value", [("project_details.unit_count", 1.5), ("deal_structure.debt_amount", -1), ("deal_structure.ltv", 120)])
def test_invalid_units_and_bounds_cannot_be_accepted(path, value):
    from app.services.analysis import set_path
    metrics = manual_metrics()
    set_path(metrics, path, value)
    metrics["_provenance"][path] = {"status": "manual"}
    assert build_analysis(metrics)["facts"][path]["state"] == "missing"


def test_checked_sources_do_not_bypass_funding_or_ratio_reconciliation():
    metrics = manual_metrics()
    metrics["deal_structure"]["debt_amount"] = 700000
    metrics["deal_structure"]["loan_to_cost"] = 90
    metrics["_provenance"]["deal_structure.loan_to_cost"] = {"status": "manual", "locked": True}
    analysis = build_analysis(metrics)
    assert analysis["status"] == "questions"
    debt = next(q for q in analysis["questions"] if q["area"] == "Debt")
    assert {i["path"] for i in debt["issues"]} >= {"deal_structure.debt_amount", "deal_structure.total_equity_required", "deal_structure.total_project_cost"}
    assert analysis["facts"]["deal_structure.loan_to_cost"]["state"] == "disputed"
    assert "loan_to_cost" not in analysis["accepted_metrics"]["deal_structure"]
    assert metrics["deal_structure"]["loan_to_cost"] == 90  # raw locked record preserved


def test_scores_exclude_unknown_and_unsupported_source_fields():
    from types import SimpleNamespace
    from app.services.analysis import score_accepted_deal
    metrics = manual_metrics()
    deal = SimpleNamespace(property_type="multifamily", documents=[])
    baseline = score_accepted_deal(deal, metrics)
    metrics["market_location"] = {"walk_score": 100, "market_rent_growth": 99}
    metrics["sponsor_evaluation"] = {"alignment_score": 10, "full_cycle_deals": 100}
    metrics["target_returns"]["sale_scenario"] = {"sale_irr": 99}
    changed = score_accepted_deal(deal, metrics)
    assert changed["provisional_overall"] == baseline["provisional_overall"]
    assert changed["market"] == baseline["market"]
    assert changed["sponsor"] == baseline["sponsor"]
    assert changed["input_policy"] == "accepted-facts-v1"


def test_partial_scores_use_observed_categories_without_neutral_fill():
    from types import SimpleNamespace
    from app.services.analysis import score_accepted_deal
    metrics = manual_metrics()
    metrics["deal_structure"]["ltv"] = 65
    metrics["_provenance"]["deal_structure.ltv"] = {"status": "manual"}
    # An unrelated missing capital term does not erase source-supported risk or returns.
    del metrics["deal_structure"]["minimum_investment"]
    scores = score_accepted_deal(SimpleNamespace(property_type="multifamily", documents=[]), metrics)
    assert scores["returns"]["score"] == 7
    assert scores["risk"]["score"] == 7
    assert scores["risk"]["supported_inputs"] == ["deal_structure.ltv"]
    assert scores["market"]["score"] is None
    assert scores["sponsor"]["status"] == "unavailable"
    assert scores["coverage"] == {"supported_categories": 2, "total_categories": 7,
                                  "supported_weight": 35, "total_weight": 100}
    assert scores["provisional_overall"] == 7
    assert scores["overall"] is None
    assert scores["data_quality"]["can_score"] is False


def test_new_source_supported_scorer_fields_require_accepted_provenance():
    from types import SimpleNamespace
    from app.services.analysis import score_accepted_deal
    metrics = manual_metrics()
    metrics.update(market_location={"walk_score": 80}, sponsor_evaluation={"sponsor_full_cycle_deals": 5})
    metrics["project_details"]["entitlement_status"] = "Fully approved Dec 2024"
    metrics["deal_structure"]["fees_asset_mgmt"] = 1
    for path in ("market_location.walk_score", "sponsor_evaluation.sponsor_full_cycle_deals",
                 "project_details.entitlement_status", "deal_structure.fees_asset_mgmt"):
        metrics["_provenance"][path] = {"status": "manual"}
    scores = score_accepted_deal(SimpleNamespace(property_type="multifamily", documents=[]), metrics)
    assert scores["market"]["score"] == 8
    assert scores["sponsor"]["score"] == 8
    assert scores["risk"]["score"] == 9
    assert scores["structure"]["score"] == 9
    assert scores["coverage"]["supported_categories"] == 5
    metrics["_provenance"]["market_location.walk_score"] = {"status": "unverifiable"}
    assert score_accepted_deal(SimpleNamespace(property_type="multifamily", documents=[]), metrics)["market"]["score"] is None


def test_sale_return_score_does_not_average_missing_metrics_as_five():
    from app.services.deal_scorer import score_deal
    scores = score_deal({"target_returns": {"primary_strategy": "sale", "target_irr": 20}}, require_verified=False)
    assert scores["returns"]["score"] == 10
    assert scores["returns"]["supported_inputs"] == ["target_returns.target_irr"]
    assert scores["provisional_overall"] is None
    assert scores["overall"] is None


def test_overall_uses_complete_observed_categories_without_global_verifier_flag():
    from types import SimpleNamespace
    from app.services.analysis import score_accepted_deal
    from app.services.math_checker import run_math_checks
    metrics = manual_metrics()
    metrics["deal_structure"].update(ltv=65, gp_equity_coinvest_pct=5, fees_asset_mgmt=1)
    metrics["market_location"] = {"walk_score": 80}
    metrics["sponsor_evaluation"] = {"sponsor_full_cycle_deals": 5}
    metrics["financial_projections"] = {"occupancy_assumption": 95, "stabilized_noi": 70000, "annual_debt_service": 50000}
    metrics["_provenance"] = {path: {"status": "manual"} for path in flatten(metrics)}
    completeness = next(check for check in run_math_checks(metrics) if check["check"] == "Critical Fields Completeness")
    assert completeness["status"] == "warn"
    scores = score_accepted_deal(SimpleNamespace(property_type="multifamily", documents=[]), metrics)
    assert scores["coverage"]["supported_categories"] == 7
    assert scores["coverage"]["supported_weight"] == 100
    assert scores["overall"] == 7.2
    assert scores["data_quality"]["can_score"] is True
    assert scores["data_quality"]["math_summary"]["fail"] == 0
    assert scores["data_quality"]["math_summary"]["warn"] > 0
    metrics["construction_costs"] = {"hard_costs_total": 500000, "hard_costs_per_unit": 1}
    for path in ("construction_costs.hard_costs_total", "construction_costs.hard_costs_per_unit"):
        metrics["_provenance"][path] = {"status": "manual"}
    contradicted = score_accepted_deal(SimpleNamespace(property_type="multifamily", documents=[]), metrics)
    assert contradicted["coverage"]["supported_categories"] == 7
    assert contradicted["overall"] is None
    assert any(check["check"] == "Hard Costs/Unit = Hard Costs Total / Units"
               for check in contradicted["data_quality"]["math_summary"]["blocking"])


def test_effective_scores_rebuild_old_policy_without_mutating_saved_scores():
    from types import SimpleNamespace
    from app.services.analysis import effective_scores, SCHEMA_VERSION
    from app.services.deal_scorer import SCORE_POLICY
    metrics = manual_metrics()
    metrics["deal_structure"]["ltv"] = 65
    metrics["_provenance"]["deal_structure.ltv"] = {"status": "manual"}
    snapshot = build_analysis(metrics)
    snapshot.update(schema_version=SCHEMA_VERSION - 1, version=7, created_at="2026-11-18T11:00:00Z")
    saved_scores = {"overall": 99, "risk": {"score": 99}}
    deal = SimpleNamespace(metrics=metrics, property_type="multifamily", analysis_snapshot=snapshot, scores=saved_scores)
    scores = effective_scores(deal)
    assert scores["risk"]["score"] == 7
    assert scores["market"]["score"] is None
    assert scores["data_quality"]["analysis_version"] == 7
    assert scores["score_policy"] == SCORE_POLICY
    assert deal.scores == saved_scores


@pytest.mark.parametrize(("units", "count_status", "budget", "budget_context", "prior_status", "expected"), [
    (40, "manual", None, {}, None, 25_000),
    (0, "manual", None, {}, None, None),
    (40, None, None, {}, None, None),
    (40, "manual", 950_000, {}, None, None),
    (40, "manual", 1_000_000, {"period": "Earlier budget"}, None, None),
    (40, "manual", 1_000_000, {}, "manual", 23_000),
    (40, "manual", 1_000_000, {}, "wrong", None),
])
def test_cost_per_unit_preserves_accepted_figures_and_requires_compatible_inputs(
    units, count_status, budget, budget_context, prior_status, expected,
):
    unit_path = "project_details.unit_count"
    structure_path = "deal_structure.total_project_cost"
    budget_path = "construction_costs.total_project_cost"
    ratio_path = "construction_costs.total_project_cost_per_unit"
    provenance = {structure_path: {"status": "manual"}}
    construction_costs = {}
    if count_status:
        provenance[unit_path] = {"status": count_status}
    if budget is not None:
        provenance[budget_path] = {"status": "manual"}
        construction_costs["total_project_cost"] = budget
    if prior_status:
        provenance[ratio_path] = {"status": prior_status}
        construction_costs["total_project_cost_per_unit"] = 23_000
    result = build_analysis({
        "project_details": {"unit_count": units},
        "deal_structure": {"total_project_cost": 1_000_000},
        "construction_costs": construction_costs,
        "_provenance": provenance,
        "_fact_context": {budget_path: budget_context, structure_path: {"period": "Current budget"}},
    })
    assert (result["accepted_metrics"].get("construction_costs") or {}).get("total_project_cost_per_unit") == expected


def test_codex_confirmed_categories_do_not_require_legacy_verifier_timestamp():
    from types import SimpleNamespace
    from app.services.analysis import score_accepted_deal
    metrics = manual_metrics()
    metrics["deal_structure"]["ltv"] = 65
    docs = [{"id": 1, "filename": "Memo.pdf", "content_hash": "a", "page_count": 5}]
    metrics["_provenance"]["deal_structure.ltv"] = {
        "status": "confirmed", "source_check_version": 1, "source_doc_id": 1,
        "source_page": 2, "source_document_hash": "a", "verified_at": "2026-11-18T11:00:00Z",
    }
    deal = SimpleNamespace(property_type="multifamily", analysis_snapshot={"documents": docs})
    scores = score_accepted_deal(deal, metrics)
    assert "_verification" not in metrics
    assert scores["risk"]["score"] == 7
    assert scores["risk"]["status"] == "supported"


def test_payment_and_vacancy_conversions_preserve_source_values_and_context():
    metrics = manual_metrics()
    metrics["financial_projections"] = {"monthly_debt_service": 374456.846388, "vacancy_assumption": 5}
    for path in ("financial_projections.monthly_debt_service", "financial_projections.vacancy_assumption"):
        metrics["_provenance"][path] = {"status": "manual"}
    metrics["_fact_context"] = {"financial_projections.monthly_debt_service": {"debt_phase": "permanent", "period": "Year one amortizing", "currency": "USD"}}
    analysis = build_analysis(metrics)
    annual = analysis["facts"]["financial_projections.annual_debt_service"]
    assert annual["value"] == 4493482.16
    assert annual["state"] == "calculated"
    assert annual["dependencies"] == ["financial_projections.monthly_debt_service"]
    assert annual["identity"]["period"] == "Year one amortizing"
    assert annual["identity"]["debt_phase"] == "permanent"
    assert analysis["facts"]["financial_projections.occupancy_assumption"]["value"] == 95
    metrics["financial_projections"].update(annual_debt_service=3627250, occupancy_assumption=93)
    for path in ("financial_projections.annual_debt_service", "financial_projections.occupancy_assumption"):
        metrics["_provenance"][path] = {"status": "manual"}
    analysis = build_analysis(metrics)
    assert analysis["facts"]["financial_projections.annual_debt_service"]["value"] == 3627250
    assert analysis["facts"]["financial_projections.occupancy_assumption"]["value"] == 93


def test_source_ratio_from_distinct_period_is_not_disputed_by_another_phase():
    metrics = manual_metrics()
    metrics["financial_projections"] = {"stabilized_noi": 70000}
    metrics["underwriting_checks"] = {"yield_on_cost": 6.24}
    for path in ("financial_projections.stabilized_noi", "underwriting_checks.yield_on_cost"):
        metrics["_provenance"][path] = {"status": "manual"}
    metrics["_fact_context"] = {
        "financial_projections.stabilized_noi": {"period": "Stabilized year"},
        "underwriting_checks.yield_on_cost": {"period": "Q2 2024 untrended proforma"},
    }
    analysis = build_analysis(metrics)
    assert analysis["facts"]["underwriting_checks.yield_on_cost"]["state"] == "manual"
    assert analysis["accepted_metrics"]["underwriting_checks"]["yield_on_cost"] == 6.24


@pytest.mark.asyncio
async def test_history_includes_removed_optional_facts(client):
    deal_id = (await client.post("/api/deals", json={"project_name": "Removed source fact"})).json()["id"]
    metrics = manual_metrics()
    metrics["project_details"]["construction_type"] = "Wood"
    await client.put(f"/api/deals/{deal_id}", json={"metrics": metrics})
    del metrics["project_details"]["construction_type"]
    await client.put(f"/api/deals/{deal_id}", json={"metrics": metrics})
    current = (await client.get(f"/api/deals/{deal_id}")).json()
    removed = next(c for c in current["analysis"]["changes"] if c["path"] == "project_details.construction_type")
    assert removed["state"] == "removed"
    assert removed["previous_value"] == "Wood"


@pytest.mark.asyncio
async def test_json_guard_forwards_scoped_verification_options(client, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.services import deal_verifier, json_parser_guard
    verifier = AsyncMock(return_value={"verified_fields": []})
    verifier._metrics_object_guard = False
    monkeypatch.setattr(deal_verifier, "verify_deal_metrics", verifier)
    json_parser_guard.install_deal_verifier_json_guard()
    deal = SimpleNamespace(metrics={})
    await deal_verifier.verify_deal_metrics(deal, None, sections=["target_returns"])
    verifier.assert_awaited_once_with(deal, None, sections=["target_returns"])


def test_manual_resolution_replaces_conflicting_dotted_aliases():
    from app.services.data_integrity import mark_manual_edit
    metrics = manual_metrics()
    metrics["target_returns"]["hold_scenario.cash_on_cash_return"] = 11
    metrics["target_returns.hold_scenario"] = {"cash_on_cash_return": 12}
    mark_manual_edit(metrics, "target_returns.hold_scenario.cash_on_cash_return", 9)
    assert build_analysis(metrics)["returns"]["cash_on_cash"] == 9


def test_verification_preserves_manual_reason_but_surfaces_a_source_challenge():
    from app.services.data_integrity import mark_manual_edit, stamp_verification
    path = "target_returns.hold_scenario.cash_on_cash_return"
    metrics = mark_manual_edit(manual_metrics(), path, 8)
    metrics["_provenance"][path]["verification_note"] = "Analyst checked signed terms"
    row = {"section": "target_returns", "field": "hold_scenario.cash_on_cash_return", "status": "confirmed", "source": "Memo.pdf page 1"}
    stamp_verification(metrics, {"audit_results": [row]})
    assert build_analysis(metrics)["facts"][path]["state"] == "manual"
    assert metrics["_provenance"][path]["verification_note"] == "Analyst checked signed terms"
    row.update(status="wrong", note="Memo says 6 percent")
    stamp_verification(metrics, {"audit_results": [row]})
    assert build_analysis(metrics)["facts"][path]["state"] == "disputed"
    assert metrics["target_returns"]["hold_scenario"]["cash_on_cash_return"] == 8
    assert metrics["_locks"][path] is True


@pytest.mark.asyncio
async def test_legacy_preview_is_read_only_and_adoption_checks_revision(client):
    from sqlalchemy import delete, update
    from app.database import async_session
    from app.models import Deal, AnalysisSnapshot
    deal_id = (await client.post("/api/deals", json={"project_name": "Legacy migration"})).json()["id"]
    async with async_session() as db:
        await db.execute(delete(AnalysisSnapshot).where(AnalysisSnapshot.deal_id == deal_id))
        await db.execute(update(Deal).where(Deal.id == deal_id).values(metrics=manual_metrics(), analysis_snapshot=None, analysis_version=0))
        await db.commit()
    preview = (await client.get(f"/api/deals/{deal_id}/analysis/preview")).json()
    assert preview["candidate"]["returns"]["cash_on_cash"] == 8
    assert (await client.get(f"/api/deals/{deal_id}/analysis/history")).json() == []
    payload = {"expected_revision": preview["expected_revision"], "input_hash": preview["candidate"]["input_hash"]}
    assert (await client.post(f"/api/deals/{deal_id}/analysis/adopt", json={**payload, "input_hash": "0" * 64})).status_code == 409
    saved = await client.post(f"/api/deals/{deal_id}/analysis/adopt", json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["analysis"]["version"] == 1
    async with async_session() as db:
        assert (await db.get(Deal, deal_id)).metrics == manual_metrics()


@pytest.mark.asyncio
async def test_restore_creates_new_revision_preserves_history_and_rechecks_current_sources(client):
    from app.database import async_session
    from app.models import Deal, DealDocument
    deal_id = (await client.post("/api/deals", json={"project_name": "Restorable source"})).json()["id"]
    async with async_session() as db:
        doc = DealDocument(deal_id=deal_id, filename="Memo.pdf", file_path="", file_sha256="a", page_count=5)
        db.add(doc)
        await db.flush()
        deal = await db.get(Deal, deal_id)
        metrics = manual_metrics()
        metrics["_provenance"]["target_returns.hold_scenario.cash_on_cash_return"] = {"status": "confirmed", "source_doc_id": doc.id, "source_page": 2, "source_document_hash": "a", "source_check_version": 1}
        deal.metrics = metrics
        await db.commit()
        previous = copy.deepcopy(deal.analysis_snapshot)
        version = deal.analysis_version
        metrics = copy.deepcopy(metrics)
        metrics["deal_structure"]["total_project_cost"] = 2000000
        metrics["deal_structure"]["total_equity_required"] = 1400000
        deal.metrics = metrics
        await db.delete(doc)
        await db.commit()
    current = (await client.get(f"/api/deals/{deal_id}")).json()
    request = {"expected_revision": current["revision"], "reason": "Restore original funding inputs"}
    restored = await client.post(f"/api/deals/{deal_id}/analysis/{version}/restore", json=request)
    assert restored.status_code == 200, restored.text
    analysis = restored.json()["analysis"]
    assert analysis["version"] > current["analysis"]["version"]
    assert analysis["facts"]["deal_structure.total_project_cost"]["value"] == 1000000
    assert analysis["returns"]["cash_on_cash"] is None  # deleted evidence stays unavailable
    assert (await client.get(f"/api/deals/{deal_id}/analysis/{version}")).json() == previous
    assert (await client.post(f"/api/deals/{deal_id}/analysis/{version}/restore", json=request)).status_code == 409


def test_empty_optional_scenario_does_not_change_strategy_and_unknown_labels_need_review():
    metrics = manual_metrics()
    metrics["target_returns"]["sale_scenario"] = {}
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == analysis["returns"]["primary_strategy"] == "hold"
    metrics["target_returns"]["primary_strategy"] = "unrecognized strategy"
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == "unknown"
    assert analysis["returns"]["cash_on_cash"] is None


def test_checked_investment_strategy_restores_hold_return_in_an_existing_deal():
    from types import SimpleNamespace

    from app.services.analysis import SCHEMA_VERSION, analysis_for_deal

    metrics = manual_metrics()
    metrics["target_returns"].pop("primary_strategy")
    metrics["target_returns"]["sale_scenario"] = {"net_irr": 17.4}
    metrics["deal_structure"]["investment_strategy"] = "  HOLD  "
    path = "deal_structure.investment_strategy"
    metrics["_provenance"]["target_returns.sale_scenario.net_irr"] = {"status": "manual"}
    metrics["_provenance"][path] = {
        "status": "confirmed", "source_check_version": 1, "source_doc_id": 1,
        "source_page": 1, "source_document_hash": "memo", "source_excerpt": "Investment strategy: hold.",
    }
    old_snapshot = {
        "schema_version": SCHEMA_VERSION - 1, "version": 4, "primary_strategy": "unknown",
        "documents": [{"id": 1, "filename": "Memo.pdf", "page_count": 1, "content_hash": "memo"}],
    }
    analysis = analysis_for_deal(SimpleNamespace(
        metrics=metrics, property_type="multifamily", analysis_snapshot=old_snapshot,
    ))

    assert analysis["facts"][path]["state"] == "checked"
    assert analysis["primary_strategy"] == analysis["returns"]["primary_strategy"] == "hold_with_sale_option"
    assert analysis["returns"]["cash_on_cash"] == 8
    assert analysis["returns"]["target_irr"] is None
    assert not analysis["questions"]
    assert analysis["version"] == 4
    assert old_snapshot["primary_strategy"] == "unknown"


@pytest.mark.parametrize("primary_label, fallback_evidence, expected", [
    ("unknown", {"status": "manual"}, "hold"),
    (None, {"status": "unverified"}, "unknown"),
    (None, {"status": "manual", "conflict": ["hold", "sale"]}, "unknown"),
    ("hold or sell depending on the market", {"status": "manual"}, "unknown"),
    ("sale", {"status": "manual"}, "sale"),
])
def test_only_accepted_strategy_labels_fill_an_empty_or_unknown_primary_label(primary_label, fallback_evidence, expected):
    metrics = manual_metrics()
    metrics["target_returns"]["primary_strategy"] = primary_label
    metrics["deal_structure"]["investment_strategy"] = "hold"
    metrics["_provenance"]["deal_structure.investment_strategy"] = fallback_evidence
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == expected
    assert analysis["returns"]["cash_on_cash"] == (8 if expected == "hold" else None)


def test_investment_strategy_does_not_mask_a_dedicated_strategy_conflict():
    metrics = manual_metrics()
    metrics["target_returns"]["primary_strategy"] = None
    metrics["deal_structure"]["investment_strategy"] = "hold"
    metrics["_provenance"].update({
        "deal_structure.investment_strategy": {"status": "manual"},
        "target_returns.primary_strategy": {"conflict": ["hold", "sale"]},
    })
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == "unknown"
    assert analysis["returns"]["cash_on_cash"] is None
    assert any(issue["path"] == "target_returns.primary_strategy"
               for question in analysis["questions"] for issue in question["issues"])


def test_accepted_sale_strategy_does_not_promote_a_hypothetical_sale():
    metrics = manual_metrics()
    metrics["deal_structure"]["investment_strategy"] = "sale"
    metrics["target_returns"] = {"sale_scenario": {"sale_irr": 17.4}}
    metrics["_provenance"].update({
        "deal_structure.investment_strategy": {"status": "manual"},
        "target_returns.sale_scenario.sale_irr": {"status": "manual"},
    })
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == "sale"
    assert analysis["returns"]["target_irr"] == 17.4

    metrics["target_returns"]["sale_scenario"]["is_hypothetical"] = True
    analysis = build_analysis(metrics)
    assert analysis["primary_strategy"] == "unknown"
    assert analysis["returns"]["target_irr"] is None


def test_explicit_source_supported_waterfall_terms_survive_the_accepted_projection():
    from app.services.waterfall_calculator import waterfall_from_deal
    metrics = manual_metrics()
    metrics["deal_structure"].update(gp_equity_coinvest_pct=10, preferred_return=8, hold_period_years=5,
        waterfall_hurdle_basis="simple_annual_return", preferred_return_allocation="pro_rata",
        promote_tiers=[{"threshold": 8, "lp_split": 80, "gp_split": 20}])
    metrics["target_returns"]["total_project_profit"] = 400000
    metrics["_provenance"] = {path: {"status": "manual"} for path in flatten(metrics)}
    analysis = build_analysis(metrics)
    result = waterfall_from_deal(analysis["accepted_metrics"])
    assert result["status"] == "illustrative"
    assert result["totals"]["lp_total"] + result["totals"]["gp_total"] == 800000
    metrics["deal_structure"]["promote_tiers"][0]["gp_split"] = 50
    assert waterfall_from_deal(build_analysis(metrics)["accepted_metrics"])["status"] == "unavailable"
