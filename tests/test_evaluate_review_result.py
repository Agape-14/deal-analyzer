from contextlib import closing
import sqlite3

import pytest

from app.services.review_drafts import ReviewResult, package_identity
from scripts.evaluate_review_result import EvaluationInputError, evaluate, load_case
from scripts.staging_snapshot import sha256


MINIMUM = "deal_structure.minimum_investment"
DEBT = "deal_structure.construction_loan_amount"
DSCR = "underwriting_checks.dscr"


def _private_case(tmp_path):
    directory = tmp_path / "uploads"
    directory.mkdir()
    source = directory / "terms.csv"
    source.write_text("Term,Amount\nMinimum Amount,5000\nLoan Amount,100000\n", encoding="utf-8")
    source_hash = sha256(source)
    database = tmp_path / "case.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            CREATE TABLE deals (id INTEGER PRIMARY KEY, property_type TEXT, metrics TEXT);
            INSERT INTO deals VALUES (1, 'multifamily', '{}');
            CREATE TABLE deal_documents (
                id INTEGER PRIMARY KEY, deal_id INTEGER, filename TEXT, file_path TEXT,
                file_sha256 TEXT, doc_type TEXT, page_count INTEGER, extracted_text TEXT, extraction_quality TEXT
            );
        """)
        connection.execute("INSERT INTO deal_documents VALUES (1, 1, ?, ?, ?, 'offering_memo', 1, ?, '{}')", (
            source.name, str(source), source_hash,
            "\n".join(("--- Sheet: terms ---", "A2=Minimum Amount | B2=5000", "A3=Loan Amount | B3=100000")),
        ))
    return database, directory, source_hash


def test_fresh_review_evaluation_binds_sources_and_checks_labels_without_writes(tmp_path):
    database, uploads, source_hash = _private_case(tmp_path)
    original_db_hash = sha256(database)
    deal, documents, hashes = load_case(1, database=database, uploads=uploads)
    labels = {
        "label_review": {"status": "approved", "reviewer": "Fixture", "reviewed_at": "2026-01-01",
                         "real_document": True, "source_sha256": {"1": source_hash}},
        "expected_facts": {
            MINIMUM: {
                "status": "approved", "value": 5000, "identity": {"unit": "currency", "currency": "USD"},
                "evidence": [{"source_doc_id": 1, "source_sheet": "terms", "source_cell": "B2"}],
            },
            DEBT: {"status": "blocked"},
            DSCR: {"status": "missing"},
        },
    }
    result = ReviewResult.model_validate({
        "package_id": package_identity(deal, documents),
        "facts": [
            {"path": MINIMUM, "value": 5000, "source_doc_id": 1, "source_sheet": "terms",
             "source_cell": "B2", "source_excerpt": "A2=Minimum Amount | B2=5000", "currency": "USD"},
            {"path": DEBT, "value": 6000, "source_doc_id": 1, "source_sheet": "terms",
             "source_cell": "B3", "source_excerpt": "A3=Loan Amount | B3=100000"},
        ],
    })
    report = evaluate(deal, documents, hashes, labels, result)
    assert report["failed"] == report["database_writes"] == report["provider_calls"] == 0
    assert [check["actual"] for check in report["checks"]] == ["approved", "blocked", "missing"]
    assert sha256(database) == original_db_hash
    assert "source_excerpt" not in str(report)
    saved = evaluate(deal, documents, hashes, labels, result, provider="openai", recovered_paths=(MINIMUM,))
    assert saved["provider"] == "openai" and saved["checks"][0]["recovered_locally"]

    minimum = labels["expected_facts"][MINIMUM]
    minimum.update(value=6000, identity={"unit": "currency", "currency": "EUR"},
                   evidence=[{"source_doc_id": 1, "source_sheet": "terms", "source_cell": "B3"}])
    report = evaluate(deal, documents, hashes, labels, result)
    assert report["failed"] == report["false_approvals"] == 1
    assert report["wrong_values"] == report["wrong_scope"] == report["wrong_source"] == 1

    with pytest.raises(EvaluationInputError, match="different source packet"):
        evaluate(deal, documents, hashes, labels, result.model_copy(update={"package_id": "f" * 64}))
    labels["label_review"]["source_sha256"]["1"] = "f" * 64
    with pytest.raises(EvaluationInputError, match="same active source fingerprints"):
        evaluate(deal, documents, hashes, labels, result)


def test_fresh_review_evaluation_rejects_changed_private_original(tmp_path):
    database, uploads, _ = _private_case(tmp_path)
    (uploads / "terms.csv").write_text("changed", encoding="utf-8")
    with pytest.raises(EvaluationInputError, match="recorded fingerprint"):
        load_case(1, database=database, uploads=uploads)
