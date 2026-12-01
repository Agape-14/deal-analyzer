"""Round-trip checks of the actual PDF and workbook generated from reviewed records."""

from importlib import reload
from io import BytesIO

import fitz
from openpyxl import load_workbook
import pytest

@pytest.mark.asyncio
async def test_reviewed_records_round_trip_and_readback_rejects_dropped_fields(client, monkeypatch):
    from app.database import async_session
    from app.models import Deal
    from app.services.analysis import REGISTRY, flatten
    from scripts import verify_review_surfaces

    # The client fixture reloads the app against its isolated database.
    verifier = reload(verify_review_surfaces)
    new_path = "management.operating_reserve"
    monkeypatch.setitem(REGISTRY, new_path, ("currency", "Operating reserve"))

    async def create_reviewed_deal(metrics, withheld=()):
        created = await client.post("/api/deals", json={"project_name": "Synthetic shared name"})
        assert created.status_code == 200, created.text
        deal_id = created.json()["id"]
        payload = {**metrics, "_provenance": {path: {"status": "manual"} for path in flatten(metrics) if path not in withheld}}
        saved = await client.put(f"/api/deals/{deal_id}", json={"metrics": payload})
        assert saved.status_code == 200, saved.text
        response = await client.get(f"/api/deals/{deal_id}")
        assert response.status_code == 200, response.text
        return response.json()

    long_mix = "\n".join([
        "=Allocation & <mix>",
        "Reviewed Details",
        "Status: source table below",
        *(f"Group {number:02d} — one-bedroom apartments" for number in range(60)),
    ])
    first = await create_reviewed_deal({
        "_analysis_context": {"investor_class": "Class B"},
        "_fact_context": {
            "construction_costs.total_project_cost": {"currency": "USD"},
            "target_returns.hold_scenario.cash_on_cash_return": {"investor_class": "Class B", "basis": "net", "period": "Annual"},
            "target_returns.net_irr": {"investor_class": "Class A"},
        },
        "deal_structure": {"gp_equity_coinvest_pct": 7.25},
        "project_details": {
            "unit_count": 20, "unit_mix": long_mix, "construction_start": "July 2027",
            "entitlement_status": "PENDING_REVIEW_RAW_MARKER",
        },
        "construction_costs": {
            "total_project_cost": 1_212_345, "land_and_design_carry_costs": 0, "interim_noi_adjustment": -42_000,
        },
        "target_returns": {
            "primary_strategy": "hold", "net_irr": 42, "total_project_profit": 310_000,
            "hold_scenario": {"cash_on_cash_return": 8.75},
            "sale_scenario": {"sale_irr": 16.25},
        },
        "market_location": {"market_rent_growth": -1.25},
        "sponsor_evaluation": {"sponsor_full_cycle_deals": 6},
        "management": {"operating_reserve": 9_450},
    }, withheld={"project_details.entitlement_status"})
    second = await create_reviewed_deal({"project_details": {"unit_count": 12}})
    summaries = [second, first]
    ids = [summary["id"] for summary in summaries]
    async with async_session() as db:
        deals = [await db.get(Deal, deal_id) for deal_id in ids]
        audit = await verifier.verify_review_surfaces(db, deals, audit_scores=True)
    assert audit["summary_deals"] == audit["pdf_reports"] == 2
    assert audit["reviewed_fields"] > 12

    unit_path = "project_details.unit_count"
    cost_path = "construction_costs.total_project_cost_per_unit"
    first_id = first["id"]
    second_id = second["id"]
    response = await client.post("/api/deals/compare/export", json={"deal_ids": ids})
    assert response.status_code == 200, response.text
    with BytesIO(response.content) as source:
        workbook = load_workbook(source, data_only=False)
    try:
        assert verifier._read_xlsx_reviewed_details(workbook, summaries) == audit["reviewed_fields"]
        sheet = workbook["Reviewed Details"]
        observed = {(row[-1].value, row[1].value): row for row in sheet.iter_rows(min_row=2)}
        assert observed[first_id, unit_path][4].value == 20
        assert observed[second_id, unit_path][4].value == 12
        assert observed[first_id, cost_path][4].value == 60_617.25
        assert observed[first_id, cost_path][6].value == "Calculated"
        assert "Total project cost ÷ reviewed unit count" == observed[first_id, cost_path][8].value
        assert observed[first_id, "construction_costs.land_and_design_carry_costs"][4].value == 0
        assert observed[first_id, "construction_costs.interim_noi_adjustment"][4].value == -42_000
        assert observed[first_id, new_path][2].value == "Management"
        assert observed[first_id, new_path][4].value == 9_450
        text_cell = observed[first_id, "project_details.unit_mix"][4]
        assert text_cell.value == long_mix and text_cell.data_type == "s"
        rate = observed[first_id, "target_returns.hold_scenario.cash_on_cash_return"][4]
        assert rate.value == 8.75 and rate.number_format == '0.00"%"'
        assert (first_id, "target_returns.sale_scenario.sale_irr") in observed
        for path in ("target_returns.net_irr", "project_details.entitlement_status"):
            assert (first_id, path) not in observed

        for cell in observed[first_id, unit_path]:
            cell.value = None
        with BytesIO() as incomplete:
            workbook.save(incomplete)
            incomplete.seek(0)
            reread = load_workbook(incomplete, read_only=True, data_only=True)
            try:
                with pytest.raises(verifier.SurfaceMismatch, match=r"project_details\.unit_count"):
                    verifier._read_xlsx_reviewed_details(reread, summaries)
            finally:
                reread.close()
    finally:
        workbook.close()

    report = await client.get(f"/api/reports/deal/{first_id}/pdf")
    assert report.status_code == 200, report.text
    expected = verifier._expected_reviewed_details(first["analysis"])
    with fitz.open(stream=report.content, filetype="pdf") as document:
        verifier._read_pdf_reviewed_details(document, expected, first_id)
        assert "PENDING_REVIEW_RAW_MARKER" not in " ".join(page.get_text() for page in document)
        found = False
        for page in document:
            for location in page.search_for(unit_path):
                page.add_redact_annot(location)
                found = True
            page.apply_redactions()
        assert found
        with pytest.raises(verifier.SurfaceMismatch, match=r"project_details\.unit_count"):
            verifier._read_pdf_reviewed_details(document, expected, first_id)
    costs = next(check for check in second["analysis"]["readiness"]["checks"] if check["key"] == "unit_cost")
    assert costs["status"] == "incomplete"
    assert costs["detail"] == "Verify the total project cost."
