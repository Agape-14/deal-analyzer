import hashlib
from types import SimpleNamespace

import fitz
import pytest

from app.services.pdf_timeline_evidence import (
    COMPLETION_PATH,
    COMPLETION_QUOTE,
    estimated_completion_from_pdf,
    recover_pdf_completion_dates,
)


def _timeline_pdf(*, month="MAY", month_y=307, month_hidden=False, next_year="2038", second_month=None,
                  title="TIMELINE (EST.)", rotation=0, repeated_label=None):
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((57, 70), title, fontsize=16)
        page.insert_text((66, 150), "2032", fontsize=15)
        page.insert_text((66, 244), "2034", fontsize=15)
        page.insert_text((66, 487), next_year, fontsize=15)
        page.insert_text((117, 197), "NOV", fontsize=14)
        page.insert_text((205, 197), "Begin construction", fontsize=15)
        page.insert_text((117, month_y), month, fontsize=14, render_mode=3 if month_hidden else 0)
        if second_month:
            page.insert_text((159, month_y), second_month, fontsize=14)
        page.insert_text((205, 307), COMPLETION_QUOTE, fontsize=15)
        if repeated_label:
            for index in range(17):
                page.insert_text((57 + index % 8 * 56, 535 + index // 8 * 17), repeated_label, fontsize=9)
        page.set_rotation(rotation)
        overview = pdf.new_page()
        overview.insert_text((57, 70), "Construction is scheduled to begin in October 2032.", fontsize=12)
        return pdf.tobytes()


def _source(tmp_path, raw, *, pinned=None):
    path = tmp_path / "offering.pdf"
    path.write_bytes(raw)
    with fitz.open(stream=raw, filetype="pdf") as pdf:
        extracted = "\n".join(f"--- Page {index} ---\n{page.get_text()}" for index, page in enumerate(pdf, 1))
    return SimpleNamespace(
        filename=path.name,
        id=29,
        file_path=str(path),
        file_sha256=hashlib.sha256(raw).hexdigest() if pinned is None else pinned,
        extracted_text=extracted,
        extraction_quality={},
    )


def test_timeline_recovery_reads_the_labeled_year_band_and_keeps_estimate_context(tmp_path):
    source = _source(tmp_path, _timeline_pdf())
    assert estimated_completion_from_pdf(source, 1) == "May 2034 (estimated)"
    assert recover_pdf_completion_dates([source], set()) == [{
        "path": COMPLETION_PATH, "value": "May 2034 (estimated)", "source_doc_id": 29,
        "source_page": 1, "source_excerpt": COMPLETION_QUOTE,
    }]
    assert not recover_pdf_completion_dates([source], {COMPLETION_PATH})
    assert estimated_completion_from_pdf(source, 2) is None


@pytest.mark.parametrize("changes", [
    {"month_y": 284},
    {"month_hidden": True},
    {"second_month": "JUN"},
    {"next_year": "2030"},
    {"next_year": "After"},
    {"title": "Other construction milestones"},
    {"rotation": 90},
    {"repeated_label": "Timeline"},
    {"repeated_label": "Complete"},
])
def test_timeline_recovery_rejects_ambiguous_or_unverified_layouts(tmp_path, changes):
    source = _source(tmp_path, _timeline_pdf(**changes))
    assert estimated_completion_from_pdf(source, 1) is None
    assert not recover_pdf_completion_dates([source], set())


def test_cached_timeline_text_cannot_bypass_a_changed_original_or_its_layout(tmp_path):
    source = _source(tmp_path, _timeline_pdf(), pinned="0" * 64)
    assert not recover_pdf_completion_dates([source], set())
    copied_extraction = source.extracted_text
    source = _source(tmp_path, _timeline_pdf(month_y=284))
    source.extracted_text = copied_extraction
    assert not recover_pdf_completion_dates([source], set())


@pytest.mark.asyncio
async def test_import_rechecks_timeline_geometry_and_approves_only_completion(client):
    created = await client.post("/api/deals", json={"project_name": "Synthetic timeline review"})
    assert created.status_code == 200, created.text
    deal_id = created.json()["id"]
    base = f"/api/deals/{deal_id}"
    uploaded = await client.post(f"{base}/documents/upload", files={"file": ("Offering.pdf", _timeline_pdf())})
    assert uploaded.status_code == 200, uploaded.text
    packet_response = await client.get(f"{base}/review/packet")
    assert packet_response.status_code == 200, packet_response.text
    packet = packet_response.json()["packet"]

    wrong = await client.post(f"{base}/review/draft", json={
        "package_id": packet["package_id"],
        "facts": [{
            "path": COMPLETION_PATH, "value": "May 2032 (estimated)", "source_doc_id": packet["sources"][0]["id"],
            "source_page": 1, "source_excerpt": COMPLETION_QUOTE,
        }],
    })
    assert wrong.status_code == 200, wrong.text
    [rejected] = wrong.json()["draft"]["rows"]
    assert rejected["issue"] and not rejected["recovered"]

    imported = await client.post(f"{base}/review/draft", json={"package_id": packet["package_id"], "facts": []})
    assert imported.status_code == 200, imported.text
    response = imported.json()
    draft = response["draft"]
    [row] = draft["rows"]
    assert row["path"] == COMPLETION_PATH and row["value"] == "May 2034 (estimated)"
    assert row["recovered"] and not row["issue"]
    assert row["evidence"]["source_excerpt"] == COMPLETION_QUOTE
    assert row["evidence"]["source_pdf_status"] == "verified"
    before = (await client.get(base)).json()
    assert COMPLETION_PATH not in before["analysis"]["facts"]

    approved = await client.post(f"{base}/review/approve", json={
        "draft_id": draft["id"], "expected_revision": response["revision"], "paths": [COMPLETION_PATH],
    })
    assert approved.status_code == 200, approved.text
    facts = (await client.get(base)).json()["analysis"]["facts"]
    assert facts[COMPLETION_PATH]["state"] == "checked"
    assert facts[COMPLETION_PATH]["value"] == "May 2034 (estimated)"
    assert "project_details.construction_start" not in facts
