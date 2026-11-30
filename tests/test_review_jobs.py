"""Exercise leases, coalescing, retry bounds and restart recovery without AI."""
from datetime import timedelta

import pytest
from sqlalchemy import select, update

pytestmark = pytest.mark.asyncio


async def setup_job(client, *, mode="read"):
    from app.database import async_session
    from app.models import ReviewJob
    from app.services.review_jobs import enqueue_review, utcnow
    deal_id = (await client.post("/api/deals", json={"project_name": "Queue fixture"})).json()["id"]
    async with async_session() as db:
        await enqueue_review(db, deal_id, mode=mode)
        await db.execute(update(ReviewJob).where(ReviewJob.deal_id == deal_id).values(next_attempt_at=utcnow() - timedelta(seconds=1)))
        await db.commit()
    return deal_id


async def make_due(deal_id):
    from app.database import async_session
    from app.models import ReviewJob
    from app.services.review_jobs import utcnow
    async with async_session() as db:
        await db.execute(update(ReviewJob).where(ReviewJob.deal_id == deal_id).values(next_attempt_at=utcnow() - timedelta(seconds=1)))
        await db.commit()


async def test_upload_burst_coalesces_and_only_one_worker_claims(client):
    from app.database import async_session
    from app.models import ReviewJob
    from app.services.review_jobs import enqueue_review, claim_job
    deal_id = await setup_job(client)
    async with async_session() as db:
        await enqueue_review(db, deal_id, mode="read")
        await enqueue_review(db, deal_id, mode="read")
        await db.commit()
        assert len((await db.execute(select(ReviewJob))).scalars().all()) == 1
    await make_due(deal_id)
    first = await claim_job()
    assert first["seq"] == 3
    assert await claim_job() is None


async def test_expired_worker_cannot_write_and_new_worker_recovers(client):
    from app.database import async_session
    from app.models import Deal, ReviewJob
    from app.services.review_jobs import active_lease, claim_job, utcnow
    from sqlalchemy.orm.exc import StaleDataError
    deal_id = await setup_job(client)
    old = await claim_job()
    async with async_session() as db:
        await db.execute(update(ReviewJob).where(ReviewJob.deal_id == deal_id).values(lease_until=utcnow() - timedelta(seconds=1)))
        await db.commit()
    new = await claim_job()
    assert new["token"] != old["token"]
    token = active_lease.set((deal_id, old["token"]))
    try:
        async with async_session() as db:
            deal = await db.get(Deal, deal_id)
            deal.metrics = {"target_returns": {"target_irr": 99}}
            with pytest.raises(StaleDataError):
                await db.commit()
            await db.rollback()
    finally:
        active_lease.reset(token)
    actual = (await client.get(f"/api/deals/{deal_id}")).json()
    assert actual["metrics"].get("target_returns", {}).get("target_irr") is None


async def test_new_request_during_run_is_not_lost_at_completion(client):
    from app.database import async_session
    from app.models import ReviewJob
    from app.services.review_jobs import claim_job, enqueue_review, finish_job
    deal_id = await setup_job(client)
    job = await claim_job()
    async with async_session() as db:
        await enqueue_review(db, deal_id, mode="read")
        await db.commit()
    await finish_job(job, "complete")
    async with async_session() as db:
        row = await db.get(ReviewJob, deal_id)
        assert row.status == "queued"
        assert row.request_seq == 2


async def test_provider_failures_stop_after_three_attempts_and_notify_once(client, monkeypatch):
    from app.database import async_session
    from app.models import ReviewJob, Notification
    import app.services.review_jobs as jobs
    from unittest.mock import AsyncMock
    deal_id = await setup_job(client)
    execute = AsyncMock(side_effect=RuntimeError("Synthetic provider failure"))
    monkeypatch.setattr(jobs, "execute_job", execute)
    for _ in range(3):
        await make_due(deal_id)
        assert await jobs.process_one_job()
    assert execute.await_count == 3
    assert await jobs.process_one_job() is False
    async with async_session() as db:
        assert (await db.get(ReviewJob, deal_id)).status == "failed"
        notices = (await db.execute(select(Notification))).scalars().all()
        assert len(notices) == 1
        assert notices[0].kind == "error"


async def test_credit_failure_pauses_once_until_explicit_retry(client, monkeypatch):
    from app.database import async_session
    from app.models import ReviewJob, Notification
    from app.services.openai_review import OpenAIReviewBlocked
    from unittest.mock import AsyncMock
    import app.services.review_jobs as jobs
    monkeypatch.setenv("DEAL_REVIEW_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-credit-key")
    deal_id = await setup_job(client, mode="openai")
    blocked = "OpenAI credits or rate limits blocked the review. Check the linked API project before retrying."
    execute = AsyncMock(side_effect=OpenAIReviewBlocked(blocked))
    monkeypatch.setattr(jobs, "execute_job", execute)
    assert await jobs.process_one_job()
    await make_due(deal_id)
    assert not await jobs.process_one_job()
    execute.assert_awaited_once()
    async with async_session() as db:
        row = await db.get(ReviewJob, deal_id)
        assert row.status == "paused" and row.error == blocked
        assert len((await db.execute(select(Notification))).scalars().all()) == 1
        await jobs.enqueue_review(db, deal_id, mode="openai")
        await db.commit()
        await db.refresh(row)
        assert row.status == "queued" and row.error is None


async def test_success_records_one_outcome_and_no_more_work(client, monkeypatch):
    from app.database import async_session
    from app.models import ReviewJob, Notification
    import app.services.review_jobs as jobs
    from app.services.notifications import emit
    deal_id = await setup_job(client)
    async def run(job):
        async with async_session() as db:
            await emit(db, "success", "Intermediate stage")
            await db.commit()
        return "questions"
    monkeypatch.setattr(jobs, "execute_job", run)
    assert await jobs.process_one_job()
    assert await jobs.process_one_job() is False
    async with async_session() as db:
        assert (await db.get(ReviewJob, deal_id)).status == "questions"
        assert len((await db.execute(select(Notification))).scalars().all()) == 1


async def test_upload_and_queue_are_saved_together_without_browser_handoff(client, monkeypatch):
    from app.database import async_session
    from app.models import Deal, DealDocument, ReviewJob
    monkeypatch.setenv("DEAL_REVIEW_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-credit-key")
    monkeypatch.setenv("DEAL_REVIEW_AUTO_AFTER_UPLOAD", "1")
    deal_id = (await client.post("/api/deals", json={"project_name": "Durable upload"})).json()["id"]
    response = await client.post(f"/api/deals/{deal_id}/documents/upload", files={"file": ("synthetic.csv", b"label,value\ncost,100\n", "text/csv")})
    assert response.status_code == 200, response.text
    async with async_session() as db:
        doc = await db.get(DealDocument, response.json()["id"])
        job = await db.get(ReviewJob, deal_id)
        assert doc.extraction_quality["status"] == "queued"
        assert job.mode == "openai" and job.status == "queued"
        assert job.request_seq == 1
        doc.extracted_text = "Error extracting text: temporary reader failure"
        doc.extraction_quality = {"status": "error"}
        job.status = "failed"
        from app.services.data_integrity import now_iso
        deal = await db.get(Deal, deal_id)
        deal.metrics = {"_pipeline": {"status": "running", "step": "verify", "updated_at": now_iso()}}
        await db.commit()
    retry = await client.post(f"/api/deals/{deal_id}/review")
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "started"
    async with async_session() as db:
        assert (await db.get(ReviewJob, deal_id)).status == "queued"


async def test_read_queue_feeds_real_cited_review_and_scores(client):
    from app.database import async_session
    from app.models import DealDocument, ReviewJob, Notification
    from app.services import review_jobs

    deal_id = await setup_job(client)
    terms = [
        ("Investment strategy", "hold", "target_returns.primary_strategy"),
        ("Net LP cash-on-cash year 2", 8, "target_returns.hold_scenario.target_cash_on_cash"),
        ("Total project cost", 1_000_000, "deal_structure.total_project_cost"),
        ("Total equity", 400_000, "deal_structure.total_equity_required"),
        ("Debt amount", 600_000, "deal_structure.debt_amount"),
        ("Minimum investment", 25_000, "deal_structure.minimum_investment"),
        ("Unit count", 10, "project_details.unit_count"),
    ]
    csv = "Term,Value\n" + "\n".join(f"{label},{value}" for label, value, _ in terms)
    base = f"/api/deals/{deal_id}"
    upload = await client.post(base + "/documents/upload",
                               files={"file": ("synthetic-terms.csv", csv.encode(), "text/csv")})
    assert upload.status_code == 200, upload.text
    doc_id = upload.json()["id"]
    async with async_session() as db:
        document = await db.get(DealDocument, doc_id)
        document.extracted_text = ""
        document.page_count = 0
        document.extraction_quality = {"status": "queued"}
        await db.commit()

    assert (await client.get(base + "/review/packet")).status_code == 409
    assert await review_jobs.process_one_job()
    packet_response = await client.get(base + "/review/packet")
    assert packet_response.status_code == 200, packet_response.text
    packet = packet_response.json()["packet"]
    assert len(packet["sources"]) == 1
    source = packet["sources"][0]
    assert source["id"] == doc_id
    lines = source["text"].splitlines()
    sheet = next(line for line in lines if line.startswith("--- Sheet: ")).removeprefix("--- Sheet: ").removesuffix(" ---")
    facts = []
    for row, (_, value, path) in enumerate(terms, start=2):
        fact = {"path": path, "value": value, "source_doc_id": doc_id, "source_sheet": sheet,
                "source_cell": f"B{row}", "source_excerpt": next(line for line in lines if f"B{row}=" in line)}
        if path.startswith("deal_structure."):
            fact["currency"] = "USD"
        if path.endswith("target_cash_on_cash"):
            fact.update(scenario="hold", investor_class="lp", basis="net", period="Year 2")
        facts.append(fact)

    imported = await client.post(base + "/review/draft", json={"package_id": packet["package_id"], "facts": facts})
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert all(not row["issue"] for row in result["draft"]["rows"])
    assert (await client.get(base)).json()["analysis"]["returns"]["cash_on_cash"] is None
    saved = await client.post(base + "/review/approve", json={
        "draft_id": result["draft"]["id"], "expected_revision": result["revision"],
        "paths": [fact["path"] for fact in facts],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["applied"] == len(facts)
    actual = (await client.get(base)).json()
    assert actual["analysis"]["returns"]["cash_on_cash"] == 8
    assert actual["analysis"]["facts"]["deal_structure.loan_to_cost"]["value"] == 60
    assert actual["scores"]["analysis_input_hash"] == actual["analysis"]["input_hash"]
    async with async_session() as db:
        assert (await db.get(ReviewJob, deal_id)).status == "complete"
        notices = (await db.execute(select(Notification))).scalars().all()
        uploaded = [notice for notice in notices if notice.kind == "info" and notice.payload.get("doc_id") == doc_id]
        completed = [notice for notice in notices if notice.payload.get("deal_id") == deal_id
                     and notice.payload.get("job_status") == "complete"]
        assert len(notices) == 2 and len(uploaded) == 1 and len(completed) == 1
        assert completed[0].title.startswith("Document reading finished")
        assert completed[0].kind in {"success", "warning"}
