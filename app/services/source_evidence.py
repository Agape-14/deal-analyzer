"""Check that a verification citation points to text in a current source.

This validates the citation, not the investment judgment. A provider's confidence
or a page number alone is not evidence that the reported statement exists.
"""
from __future__ import annotations

import re
import math
import unicodedata

from app.services.document_context import split_text_pages


def normalized_text(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip().casefold()


_RETURN_LABELS = {
    "irr": r"\birr\b|\binternal rate of return\b",
    "cash_on_cash": r"\bcash[\s-]+on[\s-]+cash\b",
    "equity_multiple": r"\bequity multiple\b|\bmoic\b|\bmultiple on invested capital\b",
    "distribution_yield": r"\bdistribution yield\b",
}
_DEBT_PHASES = {phase: rf"\b{phase} (?:loan|debt|financing|lender)\b" for phase in ("construction", "permanent", "bridge")}
_DEBT_BASES = {
    "commitment": r"\b(?:loan|lender|debt) commitment\b",
    "draw": r"\b(?:loan|debt) draws?\b",
    "peak balance": r"\bpeak\b[^.()|]{0,30}\bbalance\b",
    "payoff": r"\bpay[\s-]*off\b",
    "refinance": r"\brefi(?:nanc(?:e[ds]?|ing))?\b",
}
_INVESTOR_ROLES = {"lp": r"\b(?:lp|limited partners?)\b", "gp": r"\b(?:gp|general partners?)\b"}
_NAMED_CLASS = r"\bclass\s+([a-z](?:\d+)?|\d+|[ivx]{2,5})\b"
_PERIODS = (r"\byear\s+(\d{1,2})\b", r"\bfy\s*(\d{4})\b", r"\bafter\s+(\d{1,2})\s+years?\b")


def _scope_text(citation):
    quote = citation.get("source_excerpt") or ""
    if cell := citation.get("source_cell"):
        row = re.search(r"\d+$", cell)
        if row:
            quote = " ".join(re.findall(
                rf"(?<!\w)[A-Z]{{1,3}}{row[0]}\s*=\s*([^|\r\n]+)", quote, re.I,
            ))
    return normalized_text(f"{quote} {citation.get('source_column_label') or ''}")


def _identified_labels(text, labels):
    return {label for label, pattern in labels.items() if re.search(pattern, text)}


def _explicit_mismatch(expected, observed):
    return len(expected) == len(observed) == 1 and expected != observed


def fact_scope_error(path, identity, citation):
    """Catch explicit source contradictions while allowing unstructured citations."""
    if path in {"deal_structure.debt_amount", "deal_structure.construction_loan_amount", "deal_structure.permanent_loan_amount"}:
        label = _scope_text(citation)
        phase = normalized_text(identity.debt_phase)
        if phase in _DEBT_PHASES and _explicit_mismatch({phase}, _identified_labels(label, _DEBT_PHASES)):
            return "The cited label describes a different financing phase. Check the loan or debt type."
        basis = normalized_text(identity.basis)
        expected = _identified_labels(basis, _DEBT_BASES)
        if basis in {"commitment", "draw", "peak balance"}:
            expected.add(basis)
        if _explicit_mismatch(expected, _identified_labels(label, _DEBT_BASES)):
            return "The cited label measures a different debt amount. Check the commitment, draw, balance or payoff basis."
        return ""

    if not path.startswith("target_returns.") or identity.metric not in _RETURN_LABELS:
        return ""
    label = _scope_text(citation)
    if _explicit_mismatch({identity.metric}, _identified_labels(label, _RETURN_LABELS)):
        return "The cited label describes a different return metric. Check the IRR, cash yield or multiple."
    investor = normalized_text(identity.investor_class)
    named = set(re.findall(_NAMED_CLASS, investor))
    named_source = set(re.findall(_NAMED_CLASS, label))
    if _explicit_mismatch(named, named_source) or _explicit_mismatch(
        _identified_labels(investor, _INVESTOR_ROLES), _identified_labels(label, _INVESTOR_ROLES),
    ):
        return "The cited label names a different investor class. Check whose return this is."
    basis = normalized_text(identity.basis)
    if _explicit_mismatch(set(re.findall(r"\b(net|gross)\b", basis)), set(re.findall(r"\b(net|gross)\b", label))):
        return "The cited label uses a different net or gross return basis."
    period = normalized_text(identity.period)
    if any(_explicit_mismatch(set(re.findall(pattern, period)), set(re.findall(pattern, label))) for pattern in _PERIODS):
        return "The cited label shows a different return period."
    return ""


def numeric_quote_error(value, citation, *, allow_workbook_ratio=True):
    """A source quote must at least contain the audited number, with rounding.

    This necessary check does not establish its investor class or meaning.
    Those still require the semantic review and explicit fact context.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return ""
    quote = str(citation.get("source_excerpt") or "")
    # Exclude cell addresses so e.g. row 13 cannot substantiate a 13% return.
    quote = re.sub(r"\b[A-Z]{1,3}\$?\d+\s*=", "=", quote, flags=re.I)
    quote = re.sub(r"[-−]\s*\$\s*(?=\d)", "-", quote)
    workbook = allow_workbook_ratio and bool(citation.get("source_sheet"))
    for match in re.finditer(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s*(%|million|billion|mm|[mk])?(?![a-z])", quote, re.I):
        raw, suffix = match.groups()
        raw = raw.replace(",", "")
        scale = {"million": 1e6, "mm": 1e6, "m": 1e6, "billion": 1e9, "k": 1e3}.get((suffix or "").lower(), 1)
        number = float(raw) * scale
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        # Half of the last printed decimal; unrounded integers must match.
        tolerance = 0.5 * 10 ** -decimals * scale if decimals else 1e-8
        if math.isclose(value, number, rel_tol=1e-8, abs_tol=tolerance):
            return ""
        if workbook and not suffix and abs(number) <= 1 and math.isclose(value, number * 100, rel_tol=1e-8, abs_tol=tolerance * 100):
            return ""
    return "The supporting quote does not contain the audited value. Recheck the number and its units."


def check_source_excerpt(provenance, documents):
    """Require a verbatim excerpt inside the cited PDF page or workbook sheet."""
    doc = next((doc for doc in documents if doc.id == provenance.get("source_doc_id")), None)
    if doc is None:
        return "The cited source could not be identified."
    text = getattr(doc, "extracted_text", "") or ""
    excerpt = normalized_text(provenance.get("source_excerpt"))
    if len(excerpt) < 8:
        return "The source check needs a supporting quote from the cited page or cell."
    is_workbook = str(getattr(doc, "filename", "")).lower().endswith((".xlsx", ".xlsm", ".xls", ".csv"))
    if is_workbook:
        sheet, cell = provenance.get("source_sheet"), provenance.get("source_cell") or provenance.get("source_range")
        if not isinstance(sheet, str) or not isinstance(cell, str) or not re.fullmatch(r"\$?[A-Z]{1,3}\$?[1-9]\d*(?::\$?[A-Z]{1,3}\$?[1-9]\d*)?", cell, re.I):
            return "The spreadsheet citation needs a sheet name and a valid cell or range."
        marker = re.search(r"^--- Sheet: " + re.escape(sheet) + r" ---\s*$", text, re.M)
        if not marker:
            return "The cited sheet was not found in the extracted workbook."
        end = re.search(r"^--- Sheet: .* ---\s*$", text[marker.end():], re.M)
        source = text[marker.end():marker.end() + end.start()] if end else text[marker.end():]
        # Cell addresses are retained in full sheet text by the extractor.
        start_cell = cell.split(":")[0].replace("$", "").upper()
        if not re.search(r"(?<![A-Z0-9])" + re.escape(start_cell) + r"\s*=", source, re.I):
            return "The cited cell was not found in the extracted workbook. Re-read the original file."
        if not re.search(r"(?<![a-z0-9])" + re.escape(start_cell.casefold()) + r"\s*=", excerpt):
            return "The supporting quote must include the cited cell address and value."
    else:
        page = provenance.get("source_page")
        source = next((body for n, body in split_text_pages(text) if n == page), "")
        if not source:
            return "The cited PDF page has no extracted text. Re-read or visually review the original page."
    if excerpt not in normalized_text(source):
        return "The supporting quote was not found in the cited source. Recheck the page or cell."
    return ""


def fresh_audit_evidence(row, documents, manifest):
    """Resolve this audit row without inheriting any earlier source locator."""
    from app.services.analysis import evidence_for
    citation = {}
    for key in ("source_doc_name", "source_sheet", "source_cell", "source_range", "source_excerpt"):
        if isinstance(row.get(key), str) and row[key].strip():
            citation[key] = row[key].strip()
    if isinstance(row.get("source"), str):
        citation["verification_source"] = row["source"].strip()
    for key in ("source_doc_id", "source_page"):
        if isinstance(row.get(key), int) and not isinstance(row[key], bool) and row[key] > 0:
            citation[key] = row[key]
    if "source_page" not in citation:
        match = re.search(r"\bpage\s+(\d+)\b", citation.get("verification_source", ""), re.I)
        if match:
            citation["source_page"] = int(match[1])
    if documents is None:
        return citation, ""
    evidence, error = evidence_for(citation, manifest)
    if len(evidence) == 1:
        item = evidence[0]
        if citation.get("source_doc_name") and normalized_text(citation["source_doc_name"]) != normalized_text(item["document_name"]):
            return citation, "The document ID and filename in the source check disagree."
        citation.update(source_doc_id=item["document_id"], source_doc_name=item["document_name"], source_document_hash=item["content_hash"])
    return citation, error or check_source_excerpt(citation, documents)
