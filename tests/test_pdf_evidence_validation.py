"""Original page pixels and physical labels, using synthetic PDFs only."""
import hashlib
from types import SimpleNamespace

import fitz
import pytest

from app.services import pdf_evidence_validation as verification


@pytest.fixture(autouse=True)
def bounded_ocr(monkeypatch):
    verification.clear_pdf_verification_cache()
    # Deterministic geometry/visibility tests do not depend on a system OCR
    # binary. The image-only test explicitly supplies rendered OCR positions.
    monkeypatch.setattr(verification, "_ocr_words", lambda page: ((), ""))
    yield
    verification.clear_pdf_verification_cache()


def original(tmp_path, draw):
    filename = tmp_path / "synthetic.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=600, height=800)
        draw(page)
        pdf.save(filename)
    return SimpleNamespace(filename=filename.name, file_path=str(filename),
                           file_sha256=hashlib.sha256(filename.read_bytes()).hexdigest(), extraction_quality={})


def check(document, value, quote, path="deal_structure.total_project_cost", unit="currency", **options):
    return verification.verify_pdf_number(document, {"source_page": 1, "source_excerpt": quote}, value,
                                          field_path=path, unit=unit, **options)


@pytest.mark.parametrize("stacked", [False, True])
def test_ordinary_visible_label_and_number_are_verified_without_ocr(tmp_path, monkeypatch, stacked):
    def draw(page):
        page.insert_text((40, 100), "Total Project Cost")
        page.insert_text((40 if stacked else 320, 120 if stacked else 100), "$600,000")
    doc = original(tmp_path, draw)
    monkeypatch.setattr(verification, "_ocr_words", lambda page: (_ for _ in ()).throw(AssertionError("unnecessary OCR")))
    result = check(doc, 600_000, "Total Project Cost\n$600,000")
    assert result["status"] == "verified"
    assert result["method"] == "native_geometry_and_render"
    assert result["page"] == 1 and len(result["bbox"]) == 4


@pytest.mark.parametrize("path,unit,value,quote", [
    ("deal_structure.minimum_investment", "currency", 125_000, "Minimum LP commitment: $125,000."),
    ("deal_structure.total_equity_required", "currency", 12_200_000, "Project equity requirement: $12,200,000."),
    ("deal_structure.total_project_cost", "currency", 32_000_000, "Total project cost: $32,000,000."),
    ("construction_costs.total_project_cost", "currency", 32_000_000, "Total project cost: $32,000,000."),
    ("target_returns.hold_scenario.target_cash_on_cash", "percent", 8.9,
     "Annual net LP hold cash-on-cash target, Year 2 after stabilization: 8.9%."),
    ("target_returns.sale_scenario.net_irr", "percent", 17.4,
     "Illustrative sale after 5 years: 17.4% projected net LP IRR."),
    ("financial_projections.stabilized_noi", "currency", 2_040_000, "Base case FY2030 stabilized annual NOI: $2,040,000."),
    ("deal_structure.ltv", "percent", 65.8, "Permanent loan-to-value at stabilization: 65.8%."),
    ("deal_structure.construction_loan_amount", "currency", 19_800_000, "Construction loan commitment: $19,800,000."),
    ("construction_costs.total_project_cost", "currency", 9_000_000,
     "TOTAL LAND, CONSTRUCTION, FINANCING, AND SOFT COSTS $9,000,000"),
    ("construction_costs.total_project_cost", "currency", 9_000_000, "Total Uses Of Capital $9,000,000"),
    ("construction_costs.financing_costs", "currency", 123_456, "Financing Expenses $123,456"),
    ("financial_projections.amortizing_debt_service", "currency", 345_678, "Payment (Amm) $345,678"),
    ("financial_projections.interest_only_debt_service", "currency", 234_567, "Payment (I/O) $234,567"),
])
def test_established_visible_labels_and_pilot_sentences_do_not_require_ocr(tmp_path, monkeypatch, path, unit, value, quote):
    doc = original(tmp_path, lambda page: page.insert_text((40, 100), quote, fontsize=9))
    monkeypatch.setattr(verification, "_ocr_words", lambda page: (_ for _ in ()).throw(AssertionError("unnecessary OCR")))
    result = check(doc, value, quote, path, unit)
    assert result["status"] == "verified", result
    assert result["method"] == "native_geometry_and_render"


@pytest.mark.parametrize("mode", ["invisible", "zero opacity", "white", "covered"])
def test_invisible_or_occluded_extracted_numbers_cannot_be_approved(tmp_path, mode):
    def draw(page):
        page.insert_text((40, 100), "Total Project Cost")
        options = {"render_mode": 3} if mode == "invisible" else {"fill_opacity": 0} if mode == "zero opacity" else {"color": (1, 1, 1)} if mode == "white" else {}
        page.insert_text((320, 100), "$600,000", **options)
        if mode == "covered":
            page.draw_rect(fitz.Rect(315, 80, 420, 110), color=None, fill=(1, 1, 1), overlay=True)
    doc = original(tmp_path, draw)
    with fitz.open(doc.file_path) as pdf:
        assert "600,000" in pdf[0].get_text()
    assert check(doc, 600_000, "Total Project Cost $600,000")["status"] == "needs_review"


def test_background_painted_before_visible_text_is_not_an_occlusion(tmp_path):
    def draw(page):
        page.draw_rect(fitz.Rect(30, 80, 450, 110), color=None, fill=(.8, 1, .8))
        page.insert_text((40, 100), "Total Project Cost $600,000")
    assert check(original(tmp_path, draw), 600_000, "Total Project Cost $600,000")["status"] == "verified"


def test_equity_sizing_on_the_same_row_does_not_substantiate_preferred_return(tmp_path):
    def draw(page):
        page.insert_text((40, 100), "Preferred Return")
        page.insert_text((170, 100), "0.00%")
        page.insert_text((260, 100), "Upfront Equity Calculations")
        page.insert_text((460, 100), "10.0%")
    doc = original(tmp_path, draw)
    wrong = check(doc, 10, "Preferred Return\n10.0% of Costs", "deal_structure.preferred_return", "percent")
    assert wrong["status"] == "needs_review"
    right = check(doc, 0, "Preferred Return 0.00%", "deal_structure.preferred_return", "percent")
    assert right["status"] == "verified"


def test_number_from_an_adjacent_row_does_not_support_the_cited_metric(tmp_path):
    def draw(page):
        page.insert_text((40, 100), "Minimum Investment")
        page.insert_text((320, 100), "$25,000")
        page.insert_text((40, 130), "Placement Fees")
        page.insert_text((320, 130), "$50,000")
    doc = original(tmp_path, draw)
    assert check(doc, 50_000, "Minimum Investment $50,000", "deal_structure.minimum_investment")["status"] == "needs_review"
    assert check(doc, 25_000, "Minimum Investment $25,000", "deal_structure.minimum_investment")["status"] == "verified"


def test_a_hidden_label_cannot_borrow_a_visible_number(tmp_path):
    def draw(page):
        page.insert_text((40, 100), "Minimum Investment", render_mode=3)
        page.insert_text((320, 100), "$25,000")
    assert check(original(tmp_path, draw), 25_000, "Minimum Investment $25,000", "deal_structure.minimum_investment")["status"] == "needs_review"


def test_a_later_scenario_column_needs_a_matching_original_header(tmp_path):
    def draw(page):
        page.insert_text((260, 75), "Year 1")
        page.insert_text((430, 75), "Year 5")
        page.insert_text((40, 100), "Project IRR")
        page.insert_text((260, 100), "12.0%")
        page.insert_text((430, 100), "18.0%")
    doc = original(tmp_path, draw)
    citation = {"source_page": 1, "source_excerpt": "Project IRR 18.0%"}
    options = {"field_path": "target_returns.target_irr", "unit": "percent"}
    assert verification.verify_pdf_number(doc, citation, 18, **options)["status"] == "needs_review"
    assert verification.verify_pdf_number(doc, {**citation, "source_column_label": "Year 5"}, 18, **options)["status"] == "verified"
    assert verification.verify_pdf_number(doc, {**citation, "source_column_label": "Year 1"}, 18, **options)["status"] == "needs_review"


def test_pdf_table_locator_is_applied_to_original_cell_not_an_adjacent_value(tmp_path, monkeypatch):
    def draw(page):
        page.insert_text((40, 100), "Construction Loan")
        page.insert_text((260, 100), "$500,000")
        page.insert_text((430, 100), "$600,000")
    doc = original(tmp_path, draw)
    monkeypatch.setattr(verification, "_table_cells", lambda *args: (((None, (250, 80, 400, 115), (420, 80, 560, 115)),),))
    citation = {"source_page": 1, "source_excerpt": "Construction Loan $500,000 $600,000",
                "source_table_index": 1, "source_table_row": 1, "source_table_column": 2}
    valid = verification.verify_pdf_number(doc, citation, 500_000, field_path="deal_structure.construction_loan_amount", unit="currency")
    assert valid["status"] == "verified"
    invalid = verification.verify_pdf_number(doc, citation, 600_000, field_path="deal_structure.construction_loan_amount", unit="currency")
    assert invalid["status"] == "needs_review"
    invalid_cell = verification.verify_pdf_number(doc, {**citation, "source_cell_text": "$500,000"}, 600_000,
                                                   field_path="deal_structure.construction_loan_amount", unit="currency")
    assert invalid_cell["code"] == "wrong_pdf_cell"


def test_grouped_ocr_cost_is_an_explicit_opt_in_and_sign_is_separate(tmp_path):
    doc = original(tmp_path, lambda page: page.insert_text((40, 100), "Financing Costs $1,234.567"))
    assert check(doc, 1_234_567, "Financing Costs $1,234.567", "construction_costs.financing_costs")["status"] == "needs_review"
    assert check(doc, 1_234_567, "Financing Costs $1,234.567", "construction_costs.financing_costs",
                 allow_grouped_cost=True)["status"] == "verified"


@pytest.mark.parametrize("positive", [False, True])
def test_signed_interim_noi_is_not_silently_converted_to_a_cost_magnitude(tmp_path, positive):
    doc = original(tmp_path, lambda page: page.insert_text((40, 100), "Interim NOI -$12,345"))
    result = check(doc, 12_345 if positive else -12_345, "Interim NOI -$12,345", "construction_costs.interim_noi_adjustment")
    assert result["status"] == ("needs_review" if positive else "verified")


def test_vetted_accounting_cost_magnitude_requires_explicit_sign_opt_in(tmp_path):
    doc = original(tmp_path, lambda page: page.insert_text((40, 100), "Financing Costs ($1,234.567)"))
    options = dict(allow_grouped_cost=True)
    assert check(doc, 1_234_567, "Financing Costs ($1,234.567)", "construction_costs.financing_costs", **options)["status"] == "needs_review"
    assert check(doc, 1_234_567, "Financing Costs ($1,234.567)", "construction_costs.financing_costs",
                 **options, allow_cost_magnitude=True)["status"] == "verified"


def test_rendered_scanned_evidence_can_pass_without_native_text(tmp_path, monkeypatch):
    def draw(page):
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 100), False)
        pix.clear_with(255)
        page.insert_image(fitz.Rect(30, 50, 560, 200), pixmap=pix)
    doc = original(tmp_path, draw)
    monkeypatch.setattr(verification, "_ocr_words", lambda page: (((40, 88, 65, 103, "Total"),
        (70, 88, 110, 103, "Project"), (115, 88, 140, 103, "Cost"), (320, 88, 390, 103, "$600,000")), ""))
    result = check(doc, 600_000, "Total Project Cost $600,000")
    assert result["status"] == "verified" and result["method"] == "rendered_page_ocr"


def test_ocr_failure_is_explicitly_unchecked(tmp_path, monkeypatch):
    doc = original(tmp_path, lambda page: None)
    monkeypatch.setattr(verification, "_ocr_words", lambda page: ((), "ocr_unavailable"))
    result = check(doc, 600_000, "Total Project Cost $600,000")
    assert result["status"] != "verified" and result["code"] == "ocr_unavailable"


def test_shared_review_budget_bounds_ocr_pages_and_reuses_the_same_page(tmp_path, monkeypatch):
    filename = tmp_path / "three-pages.pdf"
    with fitz.open() as pdf:
        for _ in range(3):
            pdf.new_page(width=600, height=800)
        pdf.save(filename)
    doc = SimpleNamespace(filename=filename.name, file_path=str(filename),
                          file_sha256=hashlib.sha256(filename.read_bytes()).hexdigest(), extraction_quality={})
    calls = []
    monkeypatch.setattr(verification, "_ocr_words", lambda page: (calls.append(page.number) or (), ""))
    budget = {"max_ocr_pages": 2}
    results = []
    for page in (1, 1, 2, 3):
        results.append(verification.verify_pdf_number(doc, {"source_page": page, "source_excerpt": "Total Project Cost $600,000"},
                                                      600_000, field_path="deal_structure.total_project_cost", unit="currency", budget=budget))
    assert calls == [0, 1]
    assert results[-1]["code"] == "ocr_budget"
    assert all(result["status"] != "verified" for result in results)


def test_missing_original_legacy_hash_and_changed_bytes_are_distinct(tmp_path):
    doc = original(tmp_path, lambda page: page.insert_text((40, 100), "Total Project Cost $600,000"))
    doc.file_sha256 = "a" * 64
    assert check(doc, 600_000, "Total Project Cost $600,000")["code"] == "original_hash_mismatch"
    doc.file_sha256 = "legacy-text-fingerprint"
    assert check(doc, 600_000, "Total Project Cost $600,000")["code"] == "original_unpinned"
    doc.file_path = str(tmp_path / "absent.pdf")
    assert check(doc, 600_000, "Total Project Cost $600,000")["code"] == "original_missing"


def test_unreadable_original_and_invalid_page_do_not_crash_or_verify(tmp_path):
    doc = original(tmp_path, lambda page: None)
    result = verification.verify_pdf_number(doc, {"source_page": 2}, 1)
    assert result["status"] == "unavailable"
    filename = tmp_path / "broken.pdf"
    filename.write_bytes(b"not a PDF")
    doc.file_path, doc.file_sha256 = str(filename), hashlib.sha256(filename.read_bytes()).hexdigest()
    assert check(doc, 1, "Total Project Cost 1")["status"] == "unavailable"


def test_non_pdf_boolean_and_oversized_original_are_not_verified(tmp_path, monkeypatch):
    doc = original(tmp_path, lambda page: None)
    assert check(doc, True, "Total Project Cost 1")["status"] == "not_applicable"
    doc.filename = "budget.xlsx"
    assert check(doc, 1, "Total Project Cost 1")["status"] == "not_applicable"
    doc.filename = "synthetic.pdf"
    monkeypatch.setattr(verification, "MAX_ORIGINAL_BYTES", 1)
    assert check(doc, 1, "Total Project Cost 1")["code"] == "reading_limit"
