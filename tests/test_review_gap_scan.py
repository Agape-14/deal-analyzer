from io import BytesIO
from types import SimpleNamespace

import pytest

from app.services.review_gap_scan import recover_labeled_facts


UNIT_COUNT = "project_details.unit_count"
PROJECT_COST = "construction_costs.total_project_cost"
MINIMUM = "deal_structure.minimum_investment"


def _document(id, name, text):
    return SimpleNamespace(id=id, filename=name, extracted_text=text, extraction_quality={})


def test_recovery_keeps_distinct_cited_values_and_ignores_implicit_terms():
    docs = [
        _document(1, "Budget.pdf", "--- Page 1 ---\nTotal Units: 72\nTotal project cost: $25000000"),
        _document(2, "Amendment.pdf", "--- Page 2 ---\nUnit count: 74\nShare Price: 160000 USD"),
        _document(3, "Offer.pdf", "--- Page 3 ---\nTotal units 74\nMinimum investment: 150000 USD"),
    ]
    rows = recover_labeled_facts(docs, set(), "multifamily")
    assert [(r["path"], r["value"], r["source_doc_id"], r["source_page"]) for r in rows] == [
        (UNIT_COUNT, 72, 1, 1), (UNIT_COUNT, 74, 2, 2), (MINIMUM, 150000, 3, 3),
    ]
    assert rows[-1]["currency"] == "USD"
    assert not recover_labeled_facts(docs, {MINIMUM}, "industrial")


def test_recovery_keeps_exact_workbook_cell_and_declines_ambiguous_rows():
    model = _document(1, "Estimate.xlsx", "\n".join((
        "--- Sheet: Budget ---",
        "A1=Total project cost (USD) | B1=25000000",
        "A2=Minimum Investment | B2=150000 USD | C2=160000 USD",
    )))
    result = recover_labeled_facts([model], set(), "multifamily")
    assert len(result) == 1
    assert (result[0]["path"], result[0]["value"], result[0]["source_sheet"], result[0]["source_cell"]) == (
        PROJECT_COST, 25000000, "Budget", "B1",
    )
    assert not recover_labeled_facts([model], {"deal_structure.total_project_cost"}, "multifamily")


def test_recovery_uses_adjacent_stacked_pdf_labels_and_stays_within_the_same_page():
    document = _document(1, "Offering.pdf", "\n".join((
        "--- Page 1 ---", "Total Units", "74",
        "--- Page 2 ---", "Total Units", "Available next quarter", "87",
        "--- Page 3 ---", "Number of units", "--- Page 4 ---", "90",
    )))
    [row] = recover_labeled_facts([document], set(), "multifamily")
    assert row["value"] == 74 and row["source_page"] == 1
    assert row["source_excerpt"] == "Total Units\n74"
    assert not recover_labeled_facts([document], {UNIT_COUNT}, "multifamily")


@pytest.mark.parametrize(("property_type", "headline", "expected"), [
    ("multifamily", "82 Units Total", 82),
    ("multifamily", "1,082 Units Total", 1082),
    ("other", "84 Units, 177 Bedrooms", 84),
    ("other", "82 Units Total", None),
    ("industrial", "84 Units, 177 Bedrooms", None),
    ("multifamily", "82 Units Market Rate", None),
    ("multifamily", "82 Units Total at a different property", None),
])
def test_pdf_unit_headlines_distinguish_totals_from_subsets(property_type, headline, expected):
    document = _document(1, "Offering.pdf", "--- Page 1 ---\n57 Units Market Rate\n" + headline)
    rows = recover_labeled_facts([document], set(), property_type)
    if expected is None:
        assert not rows
        return
    [row] = rows
    assert (row["path"], row["value"], row["source_page"], row["source_excerpt"]) == (
        UNIT_COUNT, expected, 1, headline,
    )
    assert not recover_labeled_facts([document], {UNIT_COUNT}, property_type)


@pytest.mark.asyncio
@pytest.mark.parametrize(("property_type", "unit_lines", "units"), [
    ("multifamily", ("Total Units", "74"), 74),
    ("multifamily", ("82 Units Total",), 82),
    ("other", ("84 Units, 177 Bedrooms",), 84),
])
async def test_import_recovers_source_labeled_values_and_keeps_one_approval(client, property_type, unit_lines, units):
    import fitz
    from openpyxl import Workbook

    created = await client.post("/api/deals", json={
        "project_name": "Synthetic completeness review", "property_type": property_type,
    })
    deal_id = created.json()["id"]
    with fitz.open() as pdf:
        page = pdf.new_page()
        for index, line in enumerate(unit_lines):
            page.insert_text((72, 72 + index * 20), line)
        page.insert_text((72, 125), "This one-page synthetic offering records the planned apartment unit count.")
        pdf_bytes = pdf.tobytes()
    with BytesIO() as buffer:
        workbook = Workbook()
        workbook.active.append(["Total project cost (USD)", 25000000])
        workbook.save(buffer)
        workbook.close()
        workbook_bytes = buffer.getvalue()
    for name, data in (("Offering.pdf", pdf_bytes), ("Budget.xlsx", workbook_bytes)):
        uploaded = await client.post(f"/api/deals/{deal_id}/documents/upload", files={"file": (name, data)})
        assert uploaded.status_code == 200, uploaded.text

    base = f"/api/deals/{deal_id}/review"
    packet_response = await client.get(base + "/packet")
    assert packet_response.status_code == 200, packet_response.text
    packet = packet_response.json()["packet"]
    imported = await client.post(base + "/draft", json={"package_id": packet["package_id"], "facts": []})
    assert imported.status_code == 200, imported.text
    response = imported.json()
    draft = response["draft"]
    rows = {row["path"]: row for row in draft["rows"]}
    assert {UNIT_COUNT, PROJECT_COST} == set(rows)
    assert all(row["recovered"] and not row["issue"] for row in rows.values()), rows
    assert rows[UNIT_COUNT]["evidence"]["source_pdf_status"] == "verified"
    assert rows[PROJECT_COST]["evidence"]["source_cell_status"] == "literal"
    before = (await client.get(f"/api/deals/{deal_id}")).json()
    assert before["analysis"]["accepted_metrics"].get("project_details", {}).get("unit_count") is None

    approved = await client.post(base + "/approve", json={
        "draft_id": draft["id"], "expected_revision": response["revision"], "paths": [UNIT_COUNT],
    })
    assert approved.status_code == 200, approved.text
    remaining = approved.json()["draft"]["rows"]
    assert [row["path"] for row in remaining if row["recovered"] and not row["issue"]] == [PROJECT_COST]
    after = (await client.get(f"/api/deals/{deal_id}")).json()
    assert after["analysis"]["facts"][UNIT_COUNT]["value"] == units
    assert after["analysis"]["facts"][UNIT_COUNT]["state"] == "checked"
