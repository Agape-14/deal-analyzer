import json
import logging
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import (
    CODEX_REVIEW_MESSAGE,
    LEGACY_REVIEW_RETIRED_MESSAGE,
    openai_review_configured,
    openai_review_selected,
)
from app.database import get_db
from app.models import Deal
from app.permissions import require_analyst
from app.rate_limit import limit
from app.services.canonical_metrics import annotate_canonical_metrics
from app.services import notifications as notif_svc
from app.services.data_integrity import now_iso, quality_summary, staleness_flags
from app.services.analysis import score_accepted_deal, effective_scores
from app.services.document_versions import review_documents
from app.services.review_jobs import enqueue_review, public_pipeline

router = APIRouter()
log = logging.getLogger("kenyon.deal_pipeline")


def _positive_env_int(name: str, default: int) -> int:
    try:
        return max(60, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


ACTIVE_PIPELINE_TTL_SECONDS = _positive_env_int("DEAL_REVIEW_ACTIVE_TTL_SECONDS", 45 * 60)


def _pipeline_status(
    status: str,
    step: str,
    message: str,
    *,
    started_at: str | None = None,
    error: str | None = None,
    error_kind: str | None = None,
    progress_pct: int | None = None,
    estimated_total_seconds: int | None = None,
) -> dict:
    now = now_iso()
    return {
        "status": status,
        "step": step,
        "message": message,
        "started_at": started_at or now,
        "updated_at": now,
        "error": error,
        "error_kind": error_kind,
        "progress_pct": _pipeline_progress(status, step, progress_pct),
        "estimated_total_seconds": estimated_total_seconds,
    }


def _pipeline_progress(status: str, step: str, explicit: int | None = None) -> int:
    if explicit is not None:
        return max(0, min(100, int(explicit)))
    status_name = str(status or "").lower()
    step_name = str(step or "").lower()
    if status_name == "complete":
        return 100
    if status_name == "extract_complete":
        return 45
    if status_name == "verify_complete":
        return 82
    if status_name == "failed":
        return 0
    if step_name == "extract":
        return 12
    if step_name == "verify":
        return 55
    if step_name == "score":
        return 92
    return 5


def _estimate_review_seconds(deal: Deal) -> int:
    """Return a conservative ETA for reading, verifying, and scoring docs.

    AI provider queueing and rate limits can dominate runtime, so this is only a
    planning estimate for the UI. It scales mainly by document type/count.
    """
    docs = review_documents(deal.documents)
    if not docs:
        return 60
    pdf_count = len(_pdf_docs(deal))
    sheet_count = sum(
        1
        for doc in docs
        if str(doc.file_path or doc.filename or "").lower().endswith((".xlsx", ".xls", ".csv"))
    )
    text_only_count = max(0, len(docs) - pdf_count - sheet_count)
    seconds = 90 + (pdf_count * 120) + (sheet_count * 45) + (text_only_count * 25)
    return max(120, min(45 * 60, seconds))


def _ensure_metrics_dict(value, context: str) -> dict:
    """Return a metrics dict, accepting double-encoded JSON strings.

    Older upload paths can occasionally hand us a JSON object
    encoded as a string. Without this guard, later merge code crashes with
    messages like "'str' object has no attribute 'keys'". Parse one or two
    layers, then fail with a user-readable error if it still is not an object.
    """
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        parsed = raw
        for _ in range(2):
            if not isinstance(parsed, str):
                break
            try:
                parsed = json.loads(parsed)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{context} returned text instead of a JSON object. "
                    f"First 120 characters: {raw[:120]!r}. Parse error: {exc}"
                ) from exc
        if isinstance(parsed, dict):
            return parsed
        raise ValueError(f"{context} returned {type(parsed).__name__}, expected a JSON object.")
    raise ValueError(f"{context} returned {type(value).__name__}, expected a JSON object.")


def _set_pipeline_status(metrics: dict | None, status: dict) -> dict:
    next_metrics = _ensure_metrics_dict(metrics, "Stored deal metrics")
    existing = next_metrics.get("_pipeline") if isinstance(next_metrics.get("_pipeline"), dict) else {}
    if existing and not status.get("started_at"):
        status["started_at"] = existing.get("started_at")
    if existing and status.get("estimated_total_seconds") is None:
        status["estimated_total_seconds"] = existing.get("estimated_total_seconds")
    if existing and status.get("status") == "failed" and status.get("progress_pct") == 0:
        status["progress_pct"] = existing.get("progress_pct")
    next_metrics["_pipeline"] = status
    return next_metrics


def _active_pipeline_status(metrics: dict | None, *, now: datetime | None = None) -> dict | None:
    """Return a fresh running job so repeated clicks do not duplicate AI work."""
    stored = _ensure_metrics_dict(metrics, "Stored deal metrics")
    pipeline = stored.get("_pipeline")
    if not isinstance(pipeline, dict) or str(pipeline.get("status") or "").lower() != "running":
        return None

    raw_updated_at = pipeline.get("updated_at") or pipeline.get("started_at")
    if not raw_updated_at:
        return None
    try:
        updated_at = datetime.fromisoformat(str(raw_updated_at).replace("Z", "+00:00"))
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None

    current = now or datetime.now(timezone.utc)
    age_seconds = max(0.0, (current - updated_at.astimezone(timezone.utc)).total_seconds())
    return pipeline if age_seconds <= ACTIVE_PIPELINE_TTL_SECONDS else None


def _already_running_response(deal_id: int, pipeline: dict) -> dict:
    return {
        "message": "Document review is already running. This request did not start another AI job.",
        "status": "already_running",
        "deal_id": deal_id,
        "pipeline": pipeline,
    }


def _active_review_status(deal: Deal) -> dict | None:
    job = deal.__dict__.get("review_job")
    if job and job.mode in {"read", "openai"} and job.status in {"queued", "running"}:
        return public_pipeline(deal)
    pipeline = _active_pipeline_status(deal.metrics)
    return pipeline if pipeline and pipeline.get("step") == "score" else None


def _pipeline_error_kind(error: Exception) -> str:
    text = str(error) or error.__class__.__name__
    lower = text.lower()
    if any(token in lower for token in ("credit", "credits", "quota", "balance", "billing", "payment", "insufficient_quota", "insufficient quota")):
        return "ai_quota"
    if ("rate" in lower and "limit" in lower) or "429" in lower or "too many requests" in lower:
        return "ai_rate_limit"
    if "overloaded" in lower or "529" in lower:
        return "ai_temporarily_unavailable"
    if "anthropic" in lower:
        return "ai_provider"
    return "unknown"


def _pipeline_error_message(error: Exception) -> str:
    text = str(error) or error.__class__.__name__
    kind = _pipeline_error_kind(error)
    if kind == "ai_quota":
        return "Document review incomplete: the AI provider quota or credit balance was exhausted. The deal was not fully re-read, verified, or rescored. Add API credits or update billing, then review documents again."
    if kind == "ai_rate_limit":
        return "Document review incomplete: the AI provider rate limit was reached. The deal was not fully re-read, verified, or rescored. Wait for the limit window to reset, then review documents again."
    if kind == "ai_temporarily_unavailable":
        return "Document review incomplete: the AI provider was temporarily unavailable or overloaded. The deal was not fully re-read, verified, or rescored. Wait a few minutes, then review documents again."
    if kind == "ai_provider":
        return LEGACY_REVIEW_RETIRED_MESSAGE
    return text[:500]


def _pdf_docs(deal: Deal):
    return [
        d
        for d in review_documents(deal.documents)
        if d.file_path and str(d.file_path).lower().endswith(".pdf")
    ]


@router.get("/{deal_id}/quality", dependencies=[Depends(require_analyst)])
async def deal_quality(deal_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Deal).options(selectinload(Deal.documents)).where(Deal.id == deal_id))
    deal = result.scalar_one_or_none()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal not found")
    metrics = _ensure_metrics_dict(deal.metrics, "Stored deal metrics")
    return {
        "summary": quality_summary(metrics),
        "stale_flags": staleness_flags(metrics, deal.documents or []),
        "pipeline": public_pipeline(deal),
    }


@router.post("/{deal_id}/extract", dependencies=[Depends(limit("ai"))])
async def extract_deal_metrics(deal_id: int):
    raise HTTPException(503, LEGACY_REVIEW_RETIRED_MESSAGE)


@router.post("/{deal_id}/review", dependencies=[Depends(limit("ai"))])
async def review_deal_documents(deal_id: int, db: AsyncSession = Depends(get_db)):
    if not openai_review_selected():
        raise HTTPException(503, CODEX_REVIEW_MESSAGE)
    if not openai_review_configured():
        raise HTTPException(503, "Set the OpenAI API project key or use Review with Codex from Documents.")
    result = await db.execute(
        select(Deal).options(selectinload(Deal.documents)).where(Deal.id == deal_id)
    )
    deal = result.scalar_one_or_none()
    if not deal or deal.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Deal not found")
    if not deal.documents:
        raise HTTPException(status_code=400, detail="No documents uploaded yet")

    # The durable worker reads pending or failed files before preparing a draft.
    # A spreadsheet with a failed first read must be retryable from Documents.

    active_pipeline = _active_review_status(deal)
    if active_pipeline:
        return _already_running_response(deal_id, active_pipeline)

    deal.metrics = _set_pipeline_status(
        deal.metrics,
        _pipeline_status(
            "running",
            "extract",
            "API credit review started. Reading the source documents and preparing a draft.",
            progress_pct=10,
            estimated_total_seconds=_estimate_review_seconds(deal),
        ),
    )
    await enqueue_review(db, deal_id, mode="openai")
    await db.commit()
    return {"message": "API credit review started", "status": "started", "deal_id": deal_id}


@router.post("/{deal_id}/verify", dependencies=[Depends(limit("ai"))])
async def verify_deal_endpoint(deal_id: int, auto_correct: bool = True):
    raise HTTPException(503, LEGACY_REVIEW_RETIRED_MESSAGE)


@router.post("/{deal_id}/score", dependencies=[Depends(limit("write"))])
async def score_deal_endpoint(deal_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Deal).where(Deal.id == deal_id))
    deal = result.scalar_one_or_none()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal not found")
    if not deal.metrics:
        raise HTTPException(status_code=400, detail="Approve supported facts in Documents before calculating a score.")

    if _active_review_status(deal):
        raise HTTPException(
            status_code=409,
            detail="Document review is still running. Wait for it to finish before recalculating the score.",
        )

    deal.metrics = _set_pipeline_status(
        deal.metrics,
        _pipeline_status("running", "score", "Updating score. Rechecking validation, math checks, and score."),
    )
    await db.commit()
    try:
        metrics = _ensure_metrics_dict(deal.metrics, "Stored deal metrics")
        metrics = annotate_canonical_metrics(metrics)
        scores = score_accepted_deal(deal, metrics)
    except Exception as e:
        await _persist_pipeline_failure(db, deal_id, "score", "Score update failed.", e)
        raise HTTPException(status_code=503, detail=_pipeline_error_message(e))

    deal.scores = scores
    deal.metrics = _set_pipeline_status(
        metrics,
        _pipeline_status("complete", "score", "Score updated from the accepted deal values."),
    )
    await db.commit()
    return {"message": "Deal scored", "scores": effective_scores(deal)}


async def _persist_pipeline_failure(db: AsyncSession, deal_id: int, step: str, message: str, error: Exception) -> None:
    from sqlalchemy.orm.exc import StaleDataError
    if isinstance(error, StaleDataError):
        await db.rollback()
        log.info("Discarded stale %s result for deal %s; newer inputs are preserved", step, deal_id)
        return
    try:
        await db.rollback()
        result = await db.execute(select(Deal).where(Deal.id == deal_id))
        deal = result.scalar_one_or_none()
        if not deal:
            return
        error_message = _pipeline_error_message(error)
        error_kind = _pipeline_error_kind(error)
        deal.metrics = _set_pipeline_status(
            deal.metrics,
            _pipeline_status("failed", step, message, error=error_message, error_kind=error_kind),
        )
        await notif_svc.emit(
            db,
            kind="error",
            title=f"Document review stopped - {deal.project_name}",
            body=error_message,
            href=f"/deals/{deal.id}?tab=overview",
            payload={"deal_id": deal.id, "step": step, "error": error_message, "error_kind": error_kind},
        )
        await db.commit()
    except Exception:
        log.exception("failed to persist pipeline failure for deal %s", deal_id)
