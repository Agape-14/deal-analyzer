"""Document review provider and deployment capability settings."""

import os


OPENAI_REVIEW_MODEL = "gpt-6-astra"
CODEX_REVIEW_MESSAGE = (
    "Open Documents to review with Codex. API credit review is optional and requires an administrator to enable it."
)
LEGACY_REVIEW_RETIRED_MESSAGE = (
    "This legacy review action has been retired. "
    "Open Documents to review with Codex or use the optional API credit review if configured."
)


class LegacyReviewRetired(ValueError):
    def __init__(self):
        super().__init__(LEGACY_REVIEW_RETIRED_MESSAGE)


def document_review_provider() -> str:
    selected = os.getenv("DEAL_REVIEW_PROVIDER", "").strip().lower()
    return "openai" if selected == "openai" else "codex"


def openai_review_selected() -> bool:
    return document_review_provider() == "openai"


def openai_review_configured() -> bool:
    return openai_review_selected() and bool(os.getenv("OPENAI_API_KEY", "").strip())


def describe_models() -> dict[str, str]:
    return {"review": OPENAI_REVIEW_MODEL} if openai_review_configured() else {}


def environment_status() -> dict[str, dict]:
    """Report configured capabilities without contacting external services."""
    db_url = os.environ.get("DATABASE_URL") or ""
    is_sqlite = not db_url or db_url.startswith("sqlite")
    if openai_review_selected():
        openai_configured = openai_review_configured()
        review = {"openai": {
            "configured": openai_configured,
            "affects": ["review"],
            "message": None if openai_configured else (
                "Set the OpenAI API project key to enable credit-based review. "
                "Review with Codex is available in Documents."
            ),
        }}
    else:
        review = {"codex": {"configured": True, "affects": ["review"]}}
    return {
        **review,
        # Retain this disabled marker for existing health clients.
        "anthropic": {
            "configured": False,
            "paused": True,
            "affects": [],
            "message": LEGACY_REVIEW_RETIRED_MESSAGE,
        },
        "brave_search": {
            "configured": True,
            "affects": [],
            "message": (
                None if os.environ.get("BRAVE_API_KEY") else "Public context uses structured Census data."
            ),
        },
        "database": {
            "engine": "sqlite" if is_sqlite else "postgres",
            "persistent": bool(db_url) or bool(os.environ.get("DB_DIR")),
            "message": (
                None if (db_url or os.environ.get("DB_DIR"))
                else "DB_DIR is not set. SQLite lives in the repo root and will be lost on redeploys. Set DB_DIR=/data with a Railway Volume."
            ),
        },
    }
