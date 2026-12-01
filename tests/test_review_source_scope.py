from types import SimpleNamespace

import pytest

from app.services.analysis import identity
from app.services.review_drafts import ReviewFact, ReviewResult, validate_rows
from app.services.source_evidence import fact_scope_error


RETURN = "target_returns.hold_scenario.target_cash_on_cash"
RETURN_CONTEXT = {"period": "Year 2", "investor_class": "Class A LP", "basis": "net"}


@pytest.mark.parametrize(("quote", "reason"), [
    ("Class A LP net IRR in Year 2 is 12.5%.", "different return metric"),
    ("Class B LP net cash-on-cash in Year 2 is 12.5%.", "different investor class"),
    ("Class A GP net cash-on-cash in Year 2 is 12.5%.", "different investor class"),
    ("Class A LP gross cash-on-cash in Year 2 is 12.5%.", "different net or gross"),
    ("Class A LP net cash-on-cash in Year 1 is 12.5%.", "different return period"),
])
def test_critical_return_scope_defers_a_different_source_label(quote, reason):
    assert reason in fact_scope_error(RETURN, identity(RETURN, "percent", RETURN_CONTEXT), {"source_excerpt": quote})


def test_source_scope_accepts_agreement_and_does_not_guess_from_an_unlabeled_quote():
    dimensions = identity(RETURN, "percent", RETURN_CONTEXT)
    assert not fact_scope_error(RETURN, dimensions, {"source_excerpt": "Class A LP net cash-on-cash in Year 2 is 12.5%."})
    assert not fact_scope_error(RETURN, dimensions, {"source_excerpt": "The projected rate is 12.5%."})
    assert "different return period" in fact_scope_error(RETURN, dimensions, {
        "source_excerpt": "Class A LP net cash-on-cash: 12.5%", "source_column_label": "Year 1",
    })


def test_construction_debt_scope_rejects_a_payoff_cited_as_commitment():
    path = "deal_structure.construction_loan_amount"
    dimensions = identity(path, "currency", {"basis": "Construction loan commitment"})
    assert "different debt amount" in fact_scope_error(path, dimensions, {
        "source_excerpt": "Construction loan payoff: $21,000,000.",
    })
    assert "different financing phase" in fact_scope_error(path, dimensions, {
        "source_excerpt": "Permanent loan commitment: $21,000,000.",
    })


def test_review_validates_same_row_workbook_label_with_the_cited_number():
    wrong = "A12=Class A LP net IRR Year 2 | B12=0.125"
    right = "A13=Class A LP net cash-on-cash Year 2 | B13=0.125"
    source = SimpleNamespace(id=1, filename="Returns.xlsx", file_path="", page_count=1,
                             file_sha256="fixture-hash", source_role="active", superseded_by_id=None,
                             extracted_text=f"--- Sheet: Annual ---\n{wrong}\n{right}", extraction_quality={})

    def result(row, excerpt):
        fact = ReviewFact(path=RETURN, value=12.5, source_doc_id=1, source_sheet="Annual",
                          source_cell=f"B{row}", source_excerpt=excerpt, **RETURN_CONTEXT)
        return ReviewResult(package_id="a" * 64, facts=[fact])

    deal = SimpleNamespace(metrics={})
    assert "different return metric" in validate_rows(deal, [source], result(12, f"{wrong}\n{right}"))[0]["issue"]
    assert not validate_rows(deal, [source], result(13, right))[0]["issue"]
