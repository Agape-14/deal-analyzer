"""Find a few explicitly labeled facts that the first review omitted."""

import re
from collections import defaultdict

from app.services.document_context import split_text_pages


_LABEL_PATHS = {
    "total units": "project_details.unit_count",
    "total apartment units": "project_details.unit_count",
    "unit count": "project_details.unit_count",
    "number of units": "project_details.unit_count",
    "total project cost": "construction_costs.total_project_cost",
    "minimum investment": "deal_structure.minimum_investment",
    "minimum commitment": "deal_structure.minimum_investment",
    "minimum lp commitment": "deal_structure.minimum_investment",
    "minimum subscription": "deal_structure.minimum_investment",
}
_PATHS = set(_LABEL_PATHS.values())
_COUNT_PATH = "project_details.unit_count"
_COST_PATH = "construction_costs.total_project_cost"
_LABEL = re.compile(
    r"^(?P<label>" + "|".join(re.escape(label) for label in _LABEL_PATHS)
    + r")(?:\s*(?P<currency>\(USD\)))?(?:\s*[:=|]\s*|\s+)(?P<value>.+)$",
    re.IGNORECASE,
)
_INTEGER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_COUNT = re.compile(rf"({_INTEGER})(?:\s+units)?", re.IGNORECASE)
_UNIT_TOTAL_AFTER_VALUE = re.compile(rf"[-–—•]?\s*({_INTEGER})\s+units\s+total", re.IGNORECASE)
_UNITS_AND_BEDROOMS = re.compile(rf"[-–—•]?\s*({_INTEGER})\s+units,\s+{_INTEGER}\s+bedrooms", re.IGNORECASE)
_MONEY = re.compile(rf"(?:(USD|\$)\s*)?({_INTEGER}(?:\.\d{{1,2}})?)(?:\s*(USD))?", re.IGNORECASE)
_SHEET_HEADER = re.compile(r"^--- Sheet: (.+) ---$")
_CELL = re.compile(r"([A-Z]{1,3}[1-9]\d*)=(.*)")
_MAX_TEXT = 4_000_000
_MAX_VALUES = 3
_VALUE_COLUMNS = {"units", "count", "quantity", "total units", "total", "cost", "project cost", "cost (usd)"}


def _number(path, text, *, explicit_currency=False):
    text = text.strip().removesuffix(".")
    if path == _COUNT_PATH:
        match = _COUNT.fullmatch(text)
        if match:
            value = float(match[1].replace(",", ""))
            return (value, None) if 0 < value <= 1_000_000 else None
        return None
    match = _MONEY.fullmatch(text)
    if not match or not (explicit_currency or match[1] or match[3]):
        return None
    if match[1] == "$" and not (explicit_currency or match[3]):
        # A dollar symbol by itself cannot establish the currency of a deal.
        return None
    value = float(match[2].replace(",", ""))
    return (value, "USD") if 0 <= value < 1_000_000_000_000 else None


def _pdf_candidates(document, missing, *, check_residential_summary=False):
    for table in (document.extraction_quality or {}).get("pdf_tables") or []:
        quotes = {item["row"]: item["text"] for item in table["review_rows"]}
        for index, cells in enumerate(table["rows"], 1):
            if not cells or index not in quotes:
                continue
            label = " ".join((cells[0] or "").split()).lower().rstrip(":")
            path = _LABEL_PATHS.get(label.removesuffix(" (usd)"))
            if path not in missing:
                continue
            values = [(column, value) for column, value in enumerate(cells[1:], 2) if value and value.strip()]
            if len(values) > 1:
                values = [(column, value) for column, value in values
                          if column <= len(table["column_labels"])
                          and table["column_labels"][column - 1].strip().lower() in _VALUE_COLUMNS]
            if len(values) != 1:
                continue
            column, text = values[0]
            quote = quotes[index]
            header = table["column_labels"][column - 1] if column <= len(table["column_labels"]) else ""
            explicit_currency = label.endswith(" (usd)") or bool(re.search(r"\bUSD\b", header, re.I))
            result = _number(path, text, explicit_currency=explicit_currency)
            if result and 8 <= len(quote) <= 1500:
                value, currency = result
                yield {"path": path, "value": value, "currency": currency, "source_doc_id": document.id,
                       "source_page": table["page"], "source_excerpt": quote, "source_table_index": table["table_index"],
                       "source_table_row": index, "source_table_column": column}

    for page, body in split_text_pages(document.extracted_text or ""):
        if page is None:
            continue
        lines = [" ".join(raw_line.split()) for raw_line in body.splitlines() if raw_line.strip()]
        for index, line in enumerate(lines):
            if 8 <= len(line) <= 1500 and (check_residential_summary or _COUNT_PATH in missing):
                headline = _UNITS_AND_BEDROOMS.fullmatch(line)
                if not headline and _COUNT_PATH in missing:
                    headline = _UNIT_TOTAL_AFTER_VALUE.fullmatch(line)
                if headline and (result := _number(_COUNT_PATH, headline[1])):
                    yield {"path": _COUNT_PATH, "value": result[0], "currency": None,
                           "source_doc_id": document.id, "source_page": page, "source_excerpt": line}
                    continue
            quote = line
            match = _LABEL.fullmatch(line)
            if not match and index + 1 < len(lines):
                next_line = lines[index + 1]
                # A stacked label and value still need to pass the original
                # page's geometry and visibility checks.
                match = _LABEL.fullmatch(f"{line} {next_line}")
                if match:
                    quote = f"{line}\n{next_line}"
            if not match or not 8 <= len(quote) <= 1500:
                continue
            path = _LABEL_PATHS[match["label"].lower()]
            if path in missing and (result := _number(path, match["value"], explicit_currency=bool(match["currency"]))):
                value, currency = result
                yield {"path": path, "value": value, "currency": currency, "source_doc_id": document.id,
                       "source_page": page, "source_excerpt": quote}


def _workbook_candidates(document, missing):
    sheet = None
    for line in (document.extracted_text or "").splitlines():
        if match := _SHEET_HEADER.fullmatch(line):
            sheet = match[1]
        if not sheet or not 8 <= len(line) <= 1500:
            continue
        cells = [_CELL.fullmatch(part) for part in line.split(" | ")]
        if len(cells) != 2 or not all(cells):
            # A row with competing amounts needs its column heading reviewed.
            continue
        label_cell, value_cell = cells
        if re.search(r"\d+$", label_cell[1])[0] != re.search(r"\d+$", value_cell[1])[0]:
            continue
        label = label_cell[2].strip().lower().rstrip(":")
        explicit_currency = label.endswith(" (usd)")
        path = _LABEL_PATHS.get(label.removesuffix(" (usd)"))
        if path in missing and (result := _number(path, value_cell[2], explicit_currency=explicit_currency)):
            value, currency = result
            yield {"path": path, "value": value, "currency": currency, "source_doc_id": document.id,
                   "source_sheet": sheet, "source_cell": value_cell[1], "source_excerpt": line.strip()}


def recover_labeled_facts(documents, existing_paths, property_type):
    """Return draft candidates only. Each still passes normal evidence and approval checks."""
    missing = _PATHS.difference(existing_paths)
    if "deal_structure.total_project_cost" in existing_paths:
        missing.discard(_COST_PATH)
    # Some older residential deals were filed as "other". An explicit unit
    # and bedroom headline identifies the count without changing the deal type.
    check_residential_summary = property_type == "other" and _COUNT_PATH in missing
    if property_type not in {"multifamily", "mixed-use", "development"}:
        missing.discard(_COUNT_PATH)
    if (not missing and not check_residential_summary) or sum(
        len(doc.extracted_text or "") for doc in documents
    ) > _MAX_TEXT:
        return []

    unique = defaultdict(dict)
    for document in documents:
        name = document.filename.lower()
        if name.endswith(".pdf"):
            candidates = _pdf_candidates(document, missing, check_residential_summary=check_residential_summary)
        elif name.endswith((".xlsx", ".xlsm")):
            candidates = _workbook_candidates(document, missing)
        else:
            continue
        for row in candidates:
            values = unique[row["path"]]
            if len(values) <= _MAX_VALUES:
                values.setdefault((row["value"], row["currency"]), row)
    return [row for values in unique.values() if len(values) <= _MAX_VALUES for row in values.values()]
