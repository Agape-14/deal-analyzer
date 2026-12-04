"""Check a cited workbook cell against the stored original without calculating formulas."""

from __future__ import annotations

import math
import re
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook
from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.exceptions import InvalidFileException

from app.services.document_context import sha256_file
from app.services.document_read_limits import MAX_DOCUMENT_BYTES, check_input_size
from app.services.spreadsheet_extractor import (
    MAX_COLS_PER_SHEET,
    MAX_ROWS_PER_SHEET,
    MAX_SHEETS,
    MAX_WORKBOOK_CELL_SLOTS,
    _ReadingBudget,
    _check_workbook_archive,
    _stored_cell,
)


_CELL = r"[A-Z]{1,3}[1-9][0-9]{0,6}"
_RANGE = re.compile(rf"{_CELL}(?::{_CELL})?", re.I)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.I)
_EXTERNAL = re.compile(r"\[(?:\d+|[^\[\]]+\.(?:xlsx?|xlsm|xlsb|xlam|ods|csv))\]", re.I)
_INDIRECT_FUNCTIONS = {"INDIRECT", "OFFSET", "RTD", "WEBSERVICE", "STOCKHISTORY"}
_MAX_DEPENDENCY_DEPTH = 40
_MAX_DEPENDENCY_REFERENCES = 5_000
_MAX_CACHED_DEPENDENCY_CHECKS = 50_000
_MAX_FORMULA_CHARS = 8_192
_MAX_REVIEW_WORKBOOK_BYTES = 2 * MAX_DOCUMENT_BYTES
_MAX_REVIEW_CELL_SLOTS = 2 * MAX_WORKBOOK_CELL_SLOTS
_MAX_REVIEW_WORKBOOKS = 32

_BROKEN = "The formula references a broken cell or Excel error. Repair the workbook or cite another source."
_EXTERNAL_REFERENCE = "The formula uses an external source. Cite a verified input or supply an updated workbook."
_UNCACHED = "The cell or a formula it references has no saved result. Recalculate and save the workbook, or cite another source."
_UNKNOWN = "The formula's dependencies could not be checked within the supported workbook limits. Review the original or cite another source."
_CYCLE = "The formula has a circular cell reference. Review the original workbook or cite another source."
_UNAVAILABLE = "The original workbook could not be checked. Re-upload it or cite another source."
_CHANGED = "The original workbook differs from the reviewed copy. Re-upload it and refresh the review."
_REVIEW_LIMIT = "This review reached the workbook reading limit. Verify the workbook in a smaller review or cite another source."


@dataclass(frozen=True, slots=True)
class _Cell:
    value: object
    error: bool
    formula: object | None


class _Workbook:
    def __init__(self, sheets, slots):
        self.sheets = sheets
        self.slots = slots
        self.sheet_names = {name.casefold(): name for name in sheets}
        self.checked_formulas = {}

    def formula_issue(self, sheet, row, column):
        remaining = [_MAX_DEPENDENCY_REFERENCES]
        return self._check_formula((sheet, row, column), remaining, set())

    def _check_formula(self, key, remaining, active):
        remaining[0] -= 1
        if remaining[0] < 0 or len(active) >= _MAX_DEPENDENCY_DEPTH:
            return _UNKNOWN
        if key in active:
            return _CYCLE
        if key in self.checked_formulas:
            return self.checked_formulas[key]
        sheet, row, column = key
        cell = self.sheets[sheet].get((row, column))
        if cell is None:
            return ""
        if cell.error:
            return _BROKEN
        if cell.formula is None:
            return ""
        if cell.value is None:
            return _UNCACHED
        if not isinstance(cell.formula, str) or not 1 < len(cell.formula) <= _MAX_FORMULA_CHARS:
            return _UNKNOWN

        active.add(key)
        issue = self._follow_formula(cell.formula, sheet, remaining, active)
        active.remove(key)
        # A request that reaches its traversal budget does not establish a
        # permanent result for an individual formula.
        if issue != _UNKNOWN and len(self.checked_formulas) < _MAX_CACHED_DEPENDENCY_CHECKS:
            self.checked_formulas[key] = issue
        return issue

    def _follow_formula(self, formula, current_sheet, remaining, active):
        try:
            tokens = Tokenizer(formula).items
        except TokenizerError:
            return _UNKNOWN
        unknown = False
        for token in tokens:
            if token.type == "FUNC" and token.subtype == "OPEN":
                name = token.value[:-1].upper().split(".")[-1]
                if name in _INDIRECT_FUNCTIONS:
                    unknown = True
            if token.type != "OPERAND" or token.subtype not in {"RANGE", "ERROR"}:
                continue
            if token.subtype == "ERROR" or "#REF!" in token.value.upper():
                return _BROKEN
            if _EXTERNAL.search(token.value):
                return _EXTERNAL_REFERENCE
            reference = self._reference(token.value, current_sheet)
            if reference is None:
                unknown = True
                continue
            sheet, first_col, first_row, last_col, last_row = reference
            if (last_row - first_row + 1) * (last_col - first_col + 1) > remaining[0]:
                unknown = True
                continue
            for row in range(first_row, last_row + 1):
                for column in range(first_col, last_col + 1):
                    if remaining[0] <= 0:
                        return _UNKNOWN
                    issue = self._check_formula((sheet, row, column), remaining, active)
                    if issue and issue != _UNKNOWN:
                        return issue
                    unknown = unknown or bool(issue)
        return _UNKNOWN if unknown else ""

    def _reference(self, text, current_sheet):
        name, separator, address = text.rpartition("!")
        if separator:
            name = name.removeprefix("'").removesuffix("'").replace("''", "'")
            sheet = self.sheet_names.get(name.casefold())
        else:
            sheet = current_sheet
        address = address.replace("$", "").upper()
        if sheet is None or not _RANGE.fullmatch(address):
            return None
        first_col, first_row, last_col, last_row = range_boundaries(address)
        if not (first_col <= last_col <= MAX_COLS_PER_SHEET
                and first_row <= last_row <= MAX_ROWS_PER_SHEET):
            return None
        return sheet, first_col, first_row, last_col, last_row


def _index_workbook(path):
    _check_workbook_archive(path)
    cached = load_workbook(path, data_only=True, read_only=True, keep_links=False)
    formulas = None
    sheets = {}
    reading = _ReadingBudget()
    try:
        formulas = load_workbook(path, data_only=False, read_only=True, keep_links=False)
        for values in cached.worksheets[:MAX_SHEETS]:
            name = values.title
            source = formulas[name]
            max_row = min(source.max_row or MAX_ROWS_PER_SHEET, MAX_ROWS_PER_SHEET)
            max_col = min(source.max_column or MAX_COLS_PER_SHEET, MAX_COLS_PER_SHEET)
            value_rows = values.iter_rows(max_row=max_row, max_col=max_col)
            formula_rows = source.iter_rows(max_row=max_row, max_col=max_col)
            cells = {}
            for row_number, (value_row, formula_row) in enumerate(zip(value_rows, formula_rows), 1):
                reading.add_row(
                    [cell.value for cell in value_row],
                    [cell.value for cell in formula_row if cell.data_type == "f"],
                )
                for column, (value, formula) in enumerate(zip(value_row, formula_row), 1):
                    if value.value is not None or formula.data_type == "f":
                        cells[row_number, column] = _Cell(
                            value.value, value.data_type == "e", formula.value if formula.data_type == "f" else None,
                        )
            sheets[name] = cells
    finally:
        cached.close()
        if formulas is not None:
            formulas.close()
    return _Workbook(sheets, reading.slots)


def _agrees(source, value, unit, allow_cost_magnitude):
    from app.services.source_evidence import normalized_text, numeric_quote_error

    if unit == "text":
        return isinstance(value, str) and bool(value.strip()) and normalized_text(value) in normalized_text(_stored_cell(source))
    if isinstance(source, str):
        quote = {"source_sheet": "workbook", "source_excerpt": source}
        return not numeric_quote_error(value, quote, allow_workbook_ratio=unit == "percent")
    if (not isinstance(source, (int, float)) or isinstance(source, bool)
            or not isinstance(value, (int, float)) or isinstance(value, bool)):
        return False
    try:
        if not math.isfinite(source) or not math.isfinite(value):
            return False
        raw = abs(source) if allow_cost_magnitude else source
        # The extractor prints six decimals, and whole-dollar candidate costs
        # can round cents. Whole numbers in neighboring cells cannot match.
        tolerance = 0.5 if unit == "currency" and value == int(value) else 0.000000501
        return math.isclose(value, raw, rel_tol=0, abs_tol=tolerance) or (
            unit == "percent" and abs(raw) <= 1
            and math.isclose(value, raw * 100, rel_tol=0, abs_tol=tolerance * 100)
        )
    except OverflowError:
        return False


def _result(status, note, issue=""):
    return {"source_cell_status": status, "source_cell_note": note}, issue


class WorkbookCellEvidence:
    """Index each workbook at most once during a review validation request."""

    def __init__(self):
        self._workbooks = {}
        self._input_bytes = 0
        self._cell_slots = 0
        self._opened = 0

    def check(self, document, sheet, cell, *, value, unit, allow_cost_magnitude=False):
        if not getattr(document, "filename", "").lower().endswith((".xlsx", ".xlsm")) or not sheet or not cell:
            return {}, ""
        path = getattr(document, "file_path", "") or ""
        digest = (getattr(document, "file_sha256", "") or
                  (getattr(document, "extraction_quality", None) or {}).get("file_sha256", ""))
        recorded = isinstance(digest, str) and bool(_SHA256.fullmatch(digest))
        key = (path, digest if recorded else "")
        if key not in self._workbooks:
            self._workbooks[key] = self._load(path, digest if recorded else "")
        workbook, problem = self._workbooks[key]
        if workbook is None:
            if not problem:
                return _result("extracted_cell", "Checked against extracted text. The original workbook was unavailable.")
            return _result("unavailable", problem, problem)

        address = cell.replace("$", "").upper()
        reference = workbook._reference(address, sheet)
        if ":" in address or reference is None or sheet not in workbook.sheets:
            message = "The cited cell is outside the workbook reading limits or its sheet could not be found."
            return _result("unavailable", message, message)
        _, column, row, _, _ = reference
        original = workbook.sheets[sheet].get((row, column))
        if original is None:
            message = "The cited cell is empty in the original workbook."
            return _result("unavailable", message, message)
        issue = workbook.formula_issue(sheet, row, column)
        if issue:
            return _result("unsupported_formula", issue, issue)
        if original.formula is None:
            status, note = "literal", "Read directly from the original workbook cell."
        else:
            status, note = "cached_formula", "Saved formula result from this workbook. The formula was not recalculated."
        if not _agrees(original.value, value, unit, allow_cost_magnitude):
            return _result(status, note, "The original workbook cell does not contain the proposed value.")
        return _result(status, note)

    def _load(self, path, digest):
        try:
            if not path or not Path(path).is_file():
                return None, _UNAVAILABLE if digest else ""
            size = Path(path).stat().st_size
            if (self._opened >= _MAX_REVIEW_WORKBOOKS or self._input_bytes + size > _MAX_REVIEW_WORKBOOK_BYTES
                    or self._cell_slots >= _MAX_REVIEW_CELL_SLOTS):
                return None, _REVIEW_LIMIT
            check_input_size(path)
            self._opened += 1
            self._input_bytes += size
            if digest and sha256_file(path).lower() != digest.lower():
                return None, _CHANGED
            workbook = _index_workbook(path)
            self._cell_slots += workbook.slots
            if self._cell_slots > _MAX_REVIEW_CELL_SLOTS:
                return None, _REVIEW_LIMIT
            return workbook, ""
        except (OSError, ValueError, KeyError, IndexError, TypeError, SyntaxError, OverflowError, RuntimeError,
                ParseError, InvalidFileException, zipfile.BadZipFile, zlib.error):
            return None, _UNAVAILABLE
