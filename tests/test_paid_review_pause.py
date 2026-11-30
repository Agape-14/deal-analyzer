"""Retiring the old provider must preserve free review and saved history."""
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

pytestmark = pytest.mark.asyncio


@pytest.fixture
def stale_anthropic_settings(monkeypatch):
    monkeypatch.setenv("DEAL_REVIEW_PROVIDER", "anthropic")
    monkeypatch.setenv("DEAL_REVIEW_AUTO_AFTER_UPLOAD", "1")
    monkeypatch.setenv("PAID_REVIEW_ENABLED", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-not-a-real-key")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-optional-key")
    requests = []

    def block_http(self, request):
        requests.append(request.method)
        raise AssertionError("A retired review path attempted an external HTTP request.")

    async def block_async_http(self, request):
        block_http(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block_http)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", block_async_http)
    return requests


async def test_stale_anthropic_configuration_cannot_queue_review_or_change_deal(client, stale_anthropic_settings):
    from app.database import async_session
    from app.models import ReviewJob

    deal_id = (await client.post("/api/deals", json={"project_name": "Retired provider"})).json()["id"]
    suffixes = ("cashflow", "waterfall", "analysis/history")
    baseline = {suffix: (await client.get(f"/api/deals/{deal_id}/{suffix}")).status_code for suffix in suffixes}
    health = (await client.get("/api/healthz")).json()["environment"]
    assert health["anthropic"]["configured"] is False and health["anthropic"]["paused"] is True
    assert "retired" in health["anthropic"]["message"]
    assert health["codex"]["configured"] is True
    before = (await client.get(f"/api/deals/{deal_id}")).json()
    for action, message in (("review", "Codex"), ("extract", "retired"), ("verify", "retired")):
        result = await client.post(f"/api/deals/{deal_id}/{action}")
        assert result.status_code == 503 and message in result.json()["detail"]
    after = (await client.get(f"/api/deals/{deal_id}")).json()
    assert before["metrics"] == after["metrics"] and before["revision"] == after["revision"]
    async with async_session() as db:
        assert await db.get(ReviewJob, deal_id) is None
    for suffix in suffixes:
        assert (await client.get(f"/api/deals/{deal_id}/{suffix}")).status_code == baseline[suffix]
    assert (await client.get(f"/api/reports/deal/{deal_id}/pdf")).status_code == 200
    assert (await client.post("/api/chat", json={"deal_id": deal_id, "message": "What evidence is available?"})).status_code == 200
    assert stale_anthropic_settings == []


async def test_stale_anthropic_upload_flags_only_read_the_document(client, stale_anthropic_settings):
    from app.database import async_session
    from app.models import ReviewJob

    deal_id = (await client.post("/api/deals", json={"project_name": "Readable"})).json()["id"]
    result = await client.post(f"/api/deals/{deal_id}/documents/upload",
        files={"file": ("terms.csv", b"Term,Value\nManagement fee,1%\n", "text/csv")})
    assert result.status_code == 200
    doc_id = result.json()["id"]
    docs = (await client.get(f"/api/deals/{deal_id}/documents")).json()
    assert docs and docs[0]["has_text"] and docs[0]["extraction_quality"]["status"] == "extracted"
    assert (await client.get(f"/api/deals/documents/{doc_id}/file")).content.startswith(b"Term,Value")
    assert (await client.get(f"/api/deals/documents/{doc_id}/excerpt")).status_code == 200
    assert (await client.get(f"/api/deals/{deal_id}/review/packet")).status_code == 200
    async with async_session() as db:
        assert await db.get(ReviewJob, deal_id) is None
    assert stale_anthropic_settings == []


@pytest.mark.parametrize("legacy_mode", ["review", "extract", "verify"])
async def test_saved_legacy_job_reads_pending_files_and_pauses_once(client, stale_anthropic_settings, legacy_mode):
    from app.database import async_session
    from app.models import AIUsageEvent, DealDocument, ReviewJob
    from app.services.review_jobs import enqueue_review, process_one_job, utcnow
    from app.services.pipeline_runner import process_pending_deals
    deal_id = (await client.post("/api/deals", json={"project_name": "Saved legacy job"})).json()["id"]
    path = "deal_structure.minimum_investment"
    edit = await client.post(f"/api/deals/{deal_id}/fields/edit", json={"path": path, "value": 125_000, "lock": True})
    assert edit.status_code == 200
    upload = await client.post(f"/api/deals/{deal_id}/documents/upload", files={
        "file": ("too-old-to-have-been-read.csv", b"Term,Value\nMinimum investment,125000\n", "text/csv"),
    })
    assert upload.status_code == 200
    doc_id = upload.json()["id"]
    async with async_session() as db:
        doc = await db.get(DealDocument, doc_id)
        doc.extracted_text = ""
        doc.page_count = 0
        doc.extraction_quality = {"status": "queued"}
        now = utcnow()
        db.add(ReviewJob(deal_id=deal_id, mode=legacy_mode, status="queued", next_attempt_at=now - timedelta(seconds=1),
                         updated_at=now))
        history = AIUsageEvent(deal_id=deal_id, operation=legacy_mode, model="claude-synthetic-history", estimated_cost_usd=4.25)
        db.add(history)
        await db.commit()
        usage_id = history.id
    assert await process_one_job()
    assert not await process_one_job()
    assert await process_pending_deals() == 0
    deal = (await client.get(f"/api/deals/{deal_id}")).json()
    assert deal["analysis"]["facts"][path]["value"] == 125_000
    assert deal["analysis"]["facts"][path]["locked"] is True
    async with async_session() as db:
        row = await db.get(ReviewJob, deal_id)
        assert row.mode == legacy_mode and row.status == "paused" and row.attempts == 1 and "retired" in row.error
        doc = await db.get(DealDocument, doc_id)
        assert doc.extraction_quality["status"] == "extracted" and "125000" in doc.extracted_text
        assert (await db.get(AIUsageEvent, usage_id)).estimated_cost_usd == 4.25
        with pytest.raises(ValueError, match="retired"):
            await enqueue_review(db, deal_id, mode=legacy_mode)
        await enqueue_review(db, deal_id, mode="read")
        row = await db.get(ReviewJob, deal_id, populate_existing=True)
        row.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()
    assert await process_one_job()
    async with async_session() as db:
        assert (await db.get(ReviewJob, deal_id)).status == "complete"
    assert stale_anthropic_settings == []


async def test_legacy_provider_entry_points_stop_before_client_or_file_access(stale_anthropic_settings):
    from app.services.deal_extractor import extract_metrics_from_docs
    from app.services.deal_extractor_cost_aware import extract_metrics_from_docs as cost_aware
    from app.services.deal_verifier import verify_deal_metrics
    for operation in (extract_metrics_from_docs([], ["/nonexistent.pdf"]),
                      cost_aware([], ["/nonexistent.pdf"]), verify_deal_metrics(SimpleNamespace(metrics={}, documents=[]), None)):
        with pytest.raises(ValueError, match="retired"):
            await operation
    assert stale_anthropic_settings == []
