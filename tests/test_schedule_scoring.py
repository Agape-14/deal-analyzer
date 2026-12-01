"""A reviewed hold schedule supplies one reproducible and scoped score input."""
import copy

import pytest

from app.services.deal_scorer import category_inputs, score_deal
from app.services.score_comparison import comparison_basis
from app.services.return_schedules import (
    SCHEDULE_KEY, SCHEDULE_SCORE_PATH, ReturnScheduleRow, _value_matches_quote,
    active_sources_fingerprint, project_return_schedule, schedule_score_input,
)


def projected_schedule(values=(0, 4, 8, 12, 20, None)):
    rows = [
        {"year": year, "cash_on_cash_pct": value,
         "source_excerpt": f"Year-{year} annual cash-on-cash {value:g}%" if value is not None
         else f"Year-{year} annual cash-on-cash n/a",
         "note": "Source marks the annual rate unavailable." if value is None else ""}
        for year, value in enumerate(values, 1)
    ]
    return {
        "investor_class": "Class A",
        "equity_basis": "Prior-year remaining equity",
        "period_basis": "Years after the modeled 2030 permanent financing",
        "assumptions": "Synthetic source forecast.",
        "rows": rows,
        "evidence": [{"document_id": 1, "document_name": "forecast.pdf", "content_hash": "f" * 64,
                      "page": 1, "excerpt": rows[0]["source_excerpt"]}],
    }


def test_schedule_median_keeps_zero_and_omits_unquantified_years_without_creating_a_scalar():
    source = projected_schedule()
    original = copy.deepcopy(source)
    result = schedule_score_input(source)
    assert source == original
    assert result["path"] == SCHEDULE_SCORE_PATH
    assert result["value"] == 8
    assert result["included_years"] == [1, 2, 3, 4, 5]
    assert result["unavailable_years"] == [6]
    assert result["state"] == "calculated"
    assert result["identity"]["scenario"] == "hold"
    assert result["identity"]["investor_class"] == "Class A"
    assert "remaining equity" in result["identity"]["basis"]
    assert "Years 1, 2, 3, 4, 5" in result["identity"]["period"]
    assert "2030" in result["identity"]["period"]
    assert result["evidence"] == source["evidence"]


def test_unavailable_annualized_column_cannot_be_replaced_by_a_neighboring_cash_share():
    row = ReturnScheduleRow(year=1, cash_on_cash_pct=33.7,
                            source_excerpt="Year-1 annualized cash-on-cash n/a | Share of cash flow 33.7%")
    with pytest.raises(ValueError, match="annual return is unavailable"):
        _value_matches_quote(row)
    source = projected_schedule()
    source["rows"][0] = row.model_dump()
    assert schedule_score_input(source) is None


def test_refinance_distributions_do_not_enter_the_operating_yield_median():
    source = projected_schedule((0, 250, 8))
    source["rows"][1]["note"] = "Includes the one-off refinance distribution."
    result = schedule_score_input(source)
    assert result["value"] == 4
    assert result["included_years"] == [1, 3]
    assert result["excluded_one_off_years"] == [2]


@pytest.mark.parametrize("edit", [
    {"investor_class": "unspecified"}, {"equity_basis": "unknown"}, {"period_basis": ""},
    {"evidence": []}, {"rows": []},
])
def test_schedule_scoring_requires_reviewed_evidence_and_explicit_context(edit):
    assert schedule_score_input({**projected_schedule(), **edit}) is None


def test_returns_score_uses_the_schedule_measure_only_for_a_hold_strategy():
    result = schedule_score_input(projected_schedule())
    metrics = {"target_returns": {"primary_strategy": "hold", "target_irr": 99, "target_equity_multiple": 9}}
    scores = score_deal(metrics, schedule_input=result, require_verified=False)
    assert scores["returns"]["score"] == 7
    assert scores["returns"]["supported_inputs"] == [SCHEDULE_SCORE_PATH]
    assert scores["returns"]["missing_inputs"] == []
    assert scores["returns"]["schedule_calculation"] == result
    assert "remaining equity" in scores["returns"]["notes"]
    assert "2030" in scores["returns"]["notes"]
    assert "Unavailable years omitted: 6" in scores["returns"]["notes"]
    assert category_inputs(metrics, "returns", schedule_input=result) == ([SCHEDULE_SCORE_PATH], [])

    sale = score_deal({"target_returns": {"primary_strategy": "sale", "target_irr": 20}},
                      schedule_input=result, require_verified=False)
    assert sale["returns"]["score"] == 10
    assert sale["returns"]["supported_inputs"] == ["target_returns.target_irr"]
    assert "schedule_calculation" not in sale["returns"]


def test_zero_schedule_is_a_supported_low_yield_score():
    result = schedule_score_input(projected_schedule((0, None)))
    assert result["value"] == 0
    scores = score_deal({"target_returns": {"primary_strategy": "hold"}},
                        schedule_input=result, require_verified=False)
    assert scores["returns"]["score"] == 3
    assert scores["returns"]["supported_inputs"] == [SCHEDULE_SCORE_PATH]


def test_an_amended_active_package_withholds_the_schedule_until_reaccepted():
    schedule = projected_schedule()
    document = {"id": 1, "filename": "forecast.pdf", "content_hash": "f" * 64,
                "source_role": "active", "included_in_review": True, "page_count": 1}
    record = {
        "schedule": {key: value for key, value in schedule.items() if key != "evidence"},
        "source_document_hash": document["content_hash"],
        "review_document_set": active_sources_fingerprint([document]),
    }
    record["schedule"].update(source_doc_id=1, source_page=1, source_sheet=None)
    metrics = {SCHEDULE_KEY: record}
    assert schedule_score_input(project_return_schedule(metrics, [document]))["value"] == 8

    amendment = {**document, "id": 2, "filename": "amended-terms.pdf", "content_hash": "a" * 64}
    assert project_return_schedule(metrics, [document, amendment]) is None
    # Excluded comparison material does not amend the accepted active package.
    excluded = {**amendment, "source_role": "alternative", "included_in_review": False}
    assert schedule_score_input(project_return_schedule(metrics, [document, excluded]))["value"] == 8


def test_schedule_scores_compare_only_for_the_same_class_basis_and_included_periods():
    source = projected_schedule()

    def signature(schedule):
        calculation = schedule_score_input(schedule)
        scores = score_deal({"target_returns": {"primary_strategy": "hold"}},
                            schedule_input=calculation, require_verified=False)
        scores["input_policy"] = "accepted-facts-v1"
        return comparison_basis(scores, {SCHEDULE_SCORE_PATH: calculation})["returns"]["signature"]

    baseline = signature(source)
    assert baseline
    assert signature({**source, "investor_class": "Class B"}) != baseline
    assert signature({**source, "equity_basis": "Original invested equity"}) != baseline
    assert signature({**source, "period_basis": "Years after the modeled 2035 permanent financing"}) != baseline
    changed_window = copy.deepcopy(source)
    changed_window["rows"] = changed_window["rows"][1:]
    assert signature(changed_window) != baseline
