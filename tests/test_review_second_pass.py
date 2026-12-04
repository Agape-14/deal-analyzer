from contextlib import closing
from io import BytesIO

import fitz
import pytest
from openpyxl import Workbook


pytestmark = pytest.mark.asyncio
UNIT_COUNT = "project_details.unit_count"
PROJECT_COST = "construction_costs.total_project_cost"


async def _case(client, values=(74,), *, budget=False):
    created = await client.post("/api/deals", json={"project_name": "Synthetic source check"})
    assert created.status_code == 200, created.text
    deal_id = created.json()["id"]
    url = f"/api/deals/{deal_id}"
    with fitz.open() as pdf:
        for units in values:
            page = pdf.new_page()
            page.insert_text((72, 72), f"Total Units: {units}")
            page.insert_text((72, 110), "This example lists the planned count for a synthetic apartment property.")
        page = pdf.new_page()
        page.insert_text((72, 72), "This page describes the fictional project without its apartment count.")
        data = pdf.tobytes()
    files = [("Offering.pdf", data)]
    if budget:
        with closing(Workbook()) as workbook, BytesIO() as buffer:
            workbook.active.append(["Total project cost (USD)", 25000000])
            workbook.save(buffer)
            files.append(("Budget.xlsx", buffer.getvalue()))
    for name, data in files:
        response = await client.post(url + "/documents/upload", files={"file": (name, data)})
        assert response.status_code == 200, response.text
    return url, len(values) + 1


def _units(doc_id, value, page):
    return {"path": UNIT_COUNT, "value": value, "source_doc_id": doc_id, "source_page": page,
            "source_excerpt": f"Total Units: {value}"}


async def _import(client, url, *proposals):
    response = await client.get(url + "/review/packet")
    assert response.status_code == 200, response.text
    packet = response.json()["packet"]
    pdf_id = next(source["id"] for source in packet["sources"] if source["filename"] == "Offering.pdf")
    outcome = await client.post(url + "/review/draft", json={
        "package_id": packet["package_id"], "facts": [_units(pdf_id, *proposal) for proposal in proposals],
    })
    assert outcome.status_code == 200, outcome.text
    return outcome.json()


def _approval(view, **selection):
    return {"draft_id": view["draft"]["id"], "expected_revision": view["revision"], **selection}


@pytest.mark.parametrize("imported_value", [74, 99])
async def test_second_pass_rechecks_a_failed_citation_and_keeps_its_diagnostic(client, imported_value):
    url, wrong_page = await _case(client, budget=True)
    view = await _import(client, url, (imported_value, wrong_page))

    # Approving an unrelated recovery keeps the later choice and its diagnostic.
    budget = await client.post(url + "/review/approve", json=_approval(view, paths=[PROJECT_COST]))
    assert budget.status_code == 200, budget.text
    view = (await client.get(url + "/review/draft")).json()
    failed, recovered = view["draft"]["rows"]
    assert failed["path"] == recovered["path"] == UNIT_COUNT
    assert not failed["recovered"] and failed["issue"]
    assert recovered["recovered"] and recovered["value"] == 74
    assert recovered["evidence"]["source_page"] == 1
    assert recovered["evidence"]["source_pdf_status"] == "verified"
    if imported_value == 74:
        assert not recovered["issue"] and "candidate_id" not in recovered
        selection = {"paths": [UNIT_COUNT]}
    else:
        assert failed["candidate_issue"]
        assert recovered["issue"] and not recovered["candidate_issue"]
        rejected = await client.post(url + "/review/approve", json=_approval(view, paths=[UNIT_COUNT]))
        assert rejected.status_code == 422, rejected.text
        selection = {"candidate_ids": [recovered["candidate_id"]]}

    preview = await client.post(url + "/review/preview", json=_approval(view, **selection))
    assert preview.status_code == 200, preview.text
    saved = await client.post(url + "/review/approve", json=_approval(view, **selection))
    assert saved.status_code == 200, saved.text
    accepted = (await client.get(url)).json()["analysis"]["facts"][UNIT_COUNT]
    assert accepted["state"] == "checked" and accepted["value"] == 74


async def test_second_pass_retains_distinct_checked_choices(client):
    url, wrong_page = await _case(client, values=(74, 82))
    view = await _import(client, url, (99, wrong_page))
    rejected, *checked = view["draft"]["rows"]
    assert rejected["candidate_issue"] and not rejected["recovered"]
    assert [row["value"] for row in checked] == [74, 82]
    assert all(row["recovered"] and row["candidate_id"] and not row["candidate_issue"] for row in checked)
    both = await client.post(url + "/review/approve", json=_approval(
        view, candidate_ids=[row["candidate_id"] for row in checked],
    ))
    assert both.status_code == 422, both.text


async def test_verified_import_blocks_second_pass_even_with_failed_duplicate(client):
    url, wrong_page = await _case(client)
    view = await _import(client, url, (74, 1), (99, wrong_page))
    valid, failed = view["draft"]["rows"]
    assert valid["evidence"]["source_pdf_status"] == "verified"
    assert not valid["recovered"] and not failed["recovered"]
    assert failed["candidate_issue"]


@pytest.mark.parametrize("existing", ["saved", "locked"])
async def test_second_pass_does_not_replace_saved_or_locked_path(client, existing):
    url, wrong_page = await _case(client)
    if existing == "saved":
        saved = await client.post(url + "/fields/edit", json={
            "path": UNIT_COUNT, "value": 80, "lock": False,
        })
    else:
        saved = await client.post(url + "/fields/lock", json={"path": UNIT_COUNT, "locked": True})
    assert saved.status_code == 200, saved.text
    view = await _import(client, url, (99, wrong_page))
    [row] = view["draft"]["rows"]
    assert row["issue"] and not row["recovered"]
