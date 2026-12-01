"""The calculated median keeps its meaning when a reviewed deal is exported."""
import io

import fitz
import openpyxl
import pytest


@pytest.mark.asyncio
async def test_schedule_score_exports_include_method_scope_and_omitted_years(client):
    from app.database import async_session
    from app.models import DealDocument

    created = await client.post("/api/deals", json={"project_name": "Synthetic reviewed schedule"})
    assert created.status_code == 200, created.text
    url = f"/api/deals/{created.json()['id']}"
    initial = (await client.get(url)).json()
    terms = await client.post(f"{url}/analysis/resolve", json={
        "expected_revision": initial["revision"], "reason": "Synthetic hold strategy.",
        "fields": [{"path": "target_returns.primary_strategy", "value": "hold"}],
    })
    assert terms.status_code == 200, terms.text
    quotes = ["Year-1 annual cash-on-cash 0%", "Year-2 annual cash-on-cash 8%",
              "Year-3 annual cash-on-cash 20%", "Year-4 annual cash-on-cash n/a"]
    async with async_session() as db:
        document = DealDocument(
            deal_id=created.json()["id"], filename="synthetic-annual-forecast.pdf",
            file_path="synthetic-annual-forecast.pdf", file_sha256="f" * 64, page_count=1,
            extracted_text="--- Page 1 ---\n" + "\n".join(quotes),
        )
        db.add(document)
        await db.commit()
        document_id = document.id
    current = (await client.get(url)).json()
    accepted = await client.put(f"{url}/analysis/return-schedule", json={
        "expected_revision": current["revision"], "source_doc_id": document_id, "source_page": 1,
        "investor_class": "Class A", "equity_basis": "Prior-year remaining equity",
        "period_basis": "Years after the modeled 2030 permanent financing",
        "assumptions": "Synthetic annual operating forecast.",
        "rows": [{"year": year, "cash_on_cash_pct": value, "source_excerpt": quote,
                  "note": "Source marks the annual rate unavailable." if value is None else ""}
                 for year, (value, quote) in enumerate(zip((0, 8, 20, None), quotes), 1)],
    })
    assert accepted.status_code == 200, accepted.text
    calculation = (await client.get(url)).json()["scores"]["returns"]["schedule_calculation"]
    assert calculation["value"] == 8

    second = await client.post("/api/deals", json={"project_name": "Second synthetic deal"})
    comparison = await client.post("/api/deals/compare/export", json={
        "deal_ids": [created.json()["id"], second.json()["id"]],
    })
    assert comparison.status_code == 200, comparison.text
    workbook = openpyxl.load_workbook(io.BytesIO(comparison.content))
    sheet = workbook["Return Score Calculation"]
    headings = [cell.value for cell in sheet[1]]
    exported = dict(zip(headings, [cell.value for cell in sheet[2]]))
    assert exported["Schedule median (%)"] == 8
    assert sheet["B2"].number_format == '0.00"%"'
    assert exported["Included years"] == "1, 2, 3"
    assert exported["Unavailable years omitted"] == "4"
    assert exported["Investor class"] == "Class A"
    assert "remaining equity" in exported["Equity basis"]
    assert "2030" in exported["Periods"]
    assert "Median" in exported["Calculation"]
    assert "Quoted zero years" in exported["Method notes"]
    assert "synthetic-annual-forecast.pdf" in exported["Source"]

    report = await client.get(f"/api/reports/deal/{created.json()['id']}/pdf")
    assert report.status_code == 200, report.text
    with fitz.open(stream=report.content, filetype="pdf") as pdf:
        text = " ".join(" ".join(page.get_text() for page in pdf).split())
    assert "Calculated schedule median: 8.00%" in text
    assert "Class A" in text and "Prior-year remaining equity" in text
    assert "2030" in text and "Unavailable years omitted: 4" in text
    assert "Quoted zero years count" in text
