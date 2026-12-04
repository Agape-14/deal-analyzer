"""Evaluate a fresh, local review JSON against independently approved private labels.

Use a matching current packet exported by the app. The labels JSON contains
label_review (status=approved, reviewer, reviewed_at, real_document=true,
source_sha256 mapping each active document ID to its SHA-256) and expected_facts
(field path mapped to status: approved, blocked, missing, or conflict).
Approved expectations must include value, identity, and evidence. Evidence is a
list of acceptable exact locators, each with source_doc_id and source_page or
source_sheet and source_cell. Include all three PDF table coordinates if needed.
With no --result, evaluate the app's saved draft from a snapshot captured
immediately after generating the draft and before approving it.
This script neither contacts a provider nor publishes a draft.
"""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys
from types import SimpleNamespace

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.analysis import FactIdentity, RETURN_CONTEXT_FIELDS, identity, valid_number
from app.services.document_versions import review_documents
from app.services.review_drafts import (
    DRAFT_KEY, FIELDS, MAX_RESULT_BYTES, ReviewResult, package_identity, review_draft_record, validate_rows,
)
from app.services.source_evidence import normalized_text
from scripts.replay_staging import json_value
from scripts.staging_snapshot import sha256


_SHA256 = re.compile(r"[0-9a-f]{64}")
_LOCATOR = ("source_doc_id", "source_page", "source_sheet", "source_cell",
            "source_table_index", "source_table_row", "source_table_column")


class EvaluationInputError(ValueError):
    """A safe diagnostic for private inputs."""


def _private_path(path):
    path = Path(path).resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise EvaluationInputError("Keep private inputs outside Git repositories.")
    return path


def _original_path(row, uploads, copies):
    if copies is not None:
        copy = copies.get(row["id"], {})
        original = (uploads.parent / copy.get("file", "")).resolve()
        expected = copy.get("sha256", "")
    else:
        original = Path(row["file_path"]).resolve()
        if not original.is_relative_to(uploads):
            name = row["file_path"].replace("\\", "/").rsplit("/", 1)[-1]
            original = (uploads / name).resolve()
        expected = row.get("file_sha256") or row["extraction_quality"].get("file_sha256", "")
    if not original.is_relative_to(uploads) or not original.is_file():
        raise EvaluationInputError("An original is missing from the approved uploads directory.")
    actual = sha256(original)
    recorded = row.get("file_sha256") or row["extraction_quality"].get("file_sha256")
    if not _SHA256.fullmatch(expected or "") or actual != expected or (recorded and actual != recorded):
        raise EvaluationInputError("An original does not match its recorded fingerprint.")
    return original, actual


def load_case(deal_id, *, snapshot=None, database=None, uploads=None):
    """Load one private deal and its original documents through a read-only connection."""
    copies = None
    if snapshot is not None:
        root = _private_path(snapshot)
        database = root / "original.db"
        uploads = (root / "uploads").resolve()
        manifest = json.loads((root / "snapshot-manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format") != 1 or not manifest.get("complete") or not uploads.is_relative_to(root):
            raise EvaluationInputError("Use a complete private snapshot with its original uploads.")
        if not database.resolve().is_relative_to(root) or sha256(database) != manifest.get("database_sha256"):
            raise EvaluationInputError("The copied database does not match the snapshot fingerprint.")
        copies = {item["id"]: item for item in manifest["documents"]}
    else:
        database, uploads = _private_path(database), _private_path(uploads)

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        row = connection.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        if row is None or dict(row).get("deleted_at"):
            raise EvaluationInputError("The selected deal is missing or deleted.")
        stored = connection.execute(
            "SELECT * FROM deal_documents WHERE deal_id = ? ORDER BY id", (deal_id,),
        ).fetchall()

    deal = SimpleNamespace(id=row["id"], metrics=json_value(row["metrics"]), property_type=row["property_type"])
    documents, hashes = [], {}
    for row in map(dict, stored):
        row["extraction_quality"] = json_value(row.get("extraction_quality"))
        for field, default in {"file_sha256": "", "content_fingerprint": "", "source_role": "active"}.items():
            row.setdefault(field, default)
        original, hashes[str(row["id"])] = _original_path(row, uploads, copies)
        row["file_path"] = str(original)
        row["upload_date"] = datetime.fromisoformat(row["upload_date"]) if row.get("upload_date") else None
        documents.append(SimpleNamespace(**row))
    active_hashes = {str(doc.id): hashes[str(doc.id)] for doc in review_documents(documents)}
    return deal, documents, active_hashes


def _location(evidence):
    return tuple(evidence.get(key) for key in _LOCATOR)


def _positive_int(number):
    return type(number) is int and number > 0


def _verify_labels(labels, active_hashes):
    review, expected = labels.get("label_review", {}), labels.get("expected_facts", {})
    if not active_hashes or not (
        review.get("status") == "approved" and review.get("reviewer") and review.get("reviewed_at")
        and review.get("real_document") is True and review.get("source_sha256") == active_hashes
    ):
        raise EvaluationInputError("Independent approved labels must name the same active source fingerprints.")
    if not expected:
        raise EvaluationInputError("Label at least one expected field before evaluating a review.")
    for path, label in expected.items():
        if path not in FIELDS or label.get("status") not in {"approved", "blocked", "missing", "conflict"}:
            raise EvaluationInputError("Every label needs a supported field path and status.")
        if label["status"] != "approved":
            continue
        scope, locators = label.get("identity"), label.get("evidence")
        unit = FIELDS[path][0]
        value = label.get("value")
        if unit == "text":
            value_ok = isinstance(value, str) and bool(value.strip())
        else:
            value_ok = type(value) in {int, float} and valid_number(path, value, unit) is not None
        is_return = path.startswith("target_returns.") and unit in {"percent", "multiple"}
        if (not value_ok or not scope or scope.get("unit") != unit
                or set(scope) - FactIdentity.model_fields.keys()
                or any(not isinstance(value, str) or not value.strip() for value in scope.values())
                or is_return and not set(RETURN_CONTEXT_FIELDS).issubset(scope)):
            raise EvaluationInputError(f"Approved labels need a typed value and independent scope for {path}.")
        if not locators:
            raise EvaluationInputError(f"Approved labels need at least one exact source locator for {path}.")
        for locator in locators:
            doc_id, page, sheet, cell, table, table_row, table_col = _location(locator)
            pdf = _positive_int(page) and sheet is None and cell is None
            workbook = (page is None and isinstance(sheet, str) and bool(sheet.strip())
                        and isinstance(cell, str) and re.fullmatch(r"[A-Z]{1,3}[1-9]\d*", cell))
            table_locator = (table, table_row, table_col)
            if (not _positive_int(doc_id) or str(doc_id) not in active_hashes
                    or set(locator) - set(_LOCATOR) or not (pdf or workbook)
                    or any(part is not None for part in table_locator)
                    and not (pdf and all(map(_positive_int, table_locator)))):
                raise EvaluationInputError(f"An approved label has an invalid source locator for {path}.")
    return expected


def evaluate(deal, documents, active_hashes, labels, result, *, provider="codex", recovered_paths=None,
             second_pass_ids=()):
    """Return only public field identifiers and benchmark counts."""
    expected = _verify_labels(labels, active_hashes)
    if result.package_id != package_identity(deal, documents):
        raise EvaluationInputError("The submitted review targets a different source packet or different deal inputs.")
    if recovered_paths is None:
        draft = review_draft_record(deal, documents, result, provider)
        result = ReviewResult.model_validate(draft["result"])
        recovered_paths = draft.get("recovered_paths", ())
        second_pass_ids = draft.get("second_pass_ids", ())
    rows = validate_rows(deal, documents, result, recovered_paths=recovered_paths, second_pass_ids=second_pass_ids)
    by_path = defaultdict(list)
    for row in rows:
        by_path[row["path"]].append(row)

    report = {"provider": provider, "provider_calls": 0, "database_writes": 0,
              "labeled_fields": len(expected), "failed": 0, "false_approvals": 0,
              "false_selectable_conflicts": 0,
              "missed_expected_approvals": 0, "wrong_values": 0, "wrong_scope": 0,
              "wrong_source": 0, "unlabeled_approval_ready_paths": 0, "checks": []}
    for path, label in expected.items():
        proposed = by_path[path]
        ready = next((row for row in proposed if not row["issue"]), None)
        selectable = any(row.get("candidate_id") and not row["candidate_issue"] for row in proposed)
        actual = "approved" if ready else "conflict" if selectable else "blocked" if proposed else "missing"
        expected_status = label["status"]
        statuses_agree = actual == expected_status
        correct_value = correct_scope = correct_source = None
        if actual == expected_status == "approved":
            found_scope = identity(path, ready["unit"], ready["context"]).model_dump()
            correct_value = ready["value"] == label["value"]
            correct_scope = all(normalized_text(found_scope[key]) == normalized_text(value)
                                for key, value in label["identity"].items())
            correct_source = any(_location(ready["evidence"]) == _location(locator) for locator in label["evidence"])
            report["wrong_values"] += not correct_value
            report["wrong_scope"] += not correct_scope
            report["wrong_source"] += not correct_source
        passed = statuses_agree and all(value is not False for value in (correct_value, correct_scope, correct_source))
        report["failed"] += not passed
        report["false_approvals"] += actual == "approved" and not passed
        report["false_selectable_conflicts"] += actual == "conflict" and expected_status in {"blocked", "missing"}
        report["missed_expected_approvals"] += expected_status == "approved" and actual != "approved"
        report["checks"].append({
            "path": path, "expected": expected_status, "actual": actual, "passed": passed,
            "value_matches": correct_value, "scope_matches": correct_scope, "source_matches": correct_source,
            "recovered_locally": any(row["recovered"] for row in proposed),
        })
    report["unlabeled_approval_ready_paths"] = sum(
        path not in expected and any(not row["issue"] for row in proposed)
        for path, proposed in by_path.items()
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    storage = parser.add_mutually_exclusive_group(required=True)
    storage.add_argument("--snapshot", type=Path)
    storage.add_argument("--database", type=Path)
    parser.add_argument("--uploads", type=Path, help="Approved originals directory for --database.")
    parser.add_argument("--deal-id", type=int, required=True)
    parser.add_argument("--expected", type=Path, required=True)
    parser.add_argument("--result", type=Path, help="Fresh provider JSON. Omit to use the saved draft in the private database.")
    parser.add_argument("--provider", choices=("codex", "openai"))
    args = parser.parse_args()
    if bool(args.database) != bool(args.uploads):
        parser.error("Use --database with --uploads, or --snapshot by itself.")
    try:
        labels = json.loads(_private_path(args.expected).read_text(encoding="utf-8"))
        case = load_case(args.deal_id, snapshot=args.snapshot, database=args.database, uploads=args.uploads)
        if args.result:
            with _private_path(args.result).open("rb") as stream:
                payload = stream.read(MAX_RESULT_BYTES + 1)
            if len(payload) > MAX_RESULT_BYTES:
                raise EvaluationInputError("The review JSON is larger than the app's review input limit.")
            result = ReviewResult.model_validate_json(payload)
            report = evaluate(*case, labels, result, provider=args.provider or "codex")
        else:
            draft = case[0].metrics.get(DRAFT_KEY) or {}
            provider = draft.get("provider")
            if provider not in {"codex", "openai"} or (args.provider and args.provider != provider):
                raise EvaluationInputError("The private copy has no saved draft for the requested provider.")
            result = ReviewResult.model_validate(draft.get("result"))
            report = evaluate(*case, labels, result, provider=provider, recovered_paths=draft.get("recovered_paths", ()),
                              second_pass_ids=draft.get("second_pass_ids", ()))
    except EvaluationInputError as error:
        parser.exit(2, f"{error}\n")
    except (ValidationError, ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError, sqlite3.Error):
        parser.exit(2, "The private case, labels or review JSON could not be read. Check their format and source copies.\n")
    print(json.dumps(report, indent=2))
    return int(bool(report["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
