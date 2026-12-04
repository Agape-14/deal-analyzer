"""Recover a completion date only from a visible, explicitly estimated timeline."""
import re
from pathlib import Path

import fitz

from app.services.document_context import split_text_pages
from app.services.pdf_evidence_validation import (
    MAX_ORIGINAL_BYTES,
    _lexical,
    _native_visibility,
    _original_hash,
    _page_snapshot,
    _read,
    _same_line,
    _stamp,
)


COMPLETION_PATH = "project_details.completion_date"
COMPLETION_QUOTE = "Complete construction"
_COMPLETION_WORDS = ("complete", "construction")
_TIMELINE_TITLES = {
    "timeline est",
    "estimated timeline",
    "estimated project timeline",
    "estimated development timeline",
}
_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_MONTH_NAMES = {key: month for month in _MONTHS for key in (month.lower(), month[:3].lower())}
_MONTH_NAMES["sept"] = "September"
_ESTIMATED_DATE = re.compile(r"(?:" + "|".join(_MONTHS) + r") 20[0-9]{2} \(estimated\)")
_YEAR = re.compile(r"20[0-9]{2}")
_MAX_LABEL_ANCHORS = 16
_MAX_TENTATIVE_PAGES = 8
_MAX_PACKAGE_TEXT = 4_000_000
_MAX_RECOVERED_DATES = 3


def is_timeline_completion_citation(path, value, quote):
    """Recognize the canonical value that requires the original-layout check."""
    return (
        path == COMPLETION_PATH and isinstance(value, str)
        and bool(_ESTIMATED_DATE.fullmatch(value))
        and _lexical(quote) == "complete construction"
    )


def _line(anchor, words):
    return tuple(sorted((word for word in words if _same_line(word, anchor)), key=lambda word: word[0]))


def _line_label(line):
    return " ".join(_lexical(word[4]) for word in line)


def _timeline_completion(snapshot, page):
    words, _, _, _, rotation = snapshot
    if rotation:
        return None
    title_anchors = [word for word in words if _lexical(word[4]) == "timeline"]
    if len(title_anchors) > _MAX_LABEL_ANCHORS:
        return None
    title_lines = (_line(word, words) for word in title_anchors)
    titles = [line for line in title_lines if _line_label(line) in _TIMELINE_TITLES]
    if len(titles) != 1:
        return None
    [title] = titles
    title_bottom = max(word[3] for word in title)

    event_anchors = [
        word for word in words
        if word[1] > title_bottom and _lexical(word[4]) == "complete"
    ]
    if len(event_anchors) > _MAX_LABEL_ANCHORS:
        return None
    event_lines = (_line(word, words) for word in event_anchors)
    events = [
        line for line in event_lines
        if tuple(_lexical(item[4]) for item in line[-2:]) == _COMPLETION_WORDS
    ]
    if len(events) != 1 or len(events[0]) != 3:
        return None
    [event] = events
    month, *label = event
    month_name = _MONTH_NAMES.get(_lexical(month[4]))
    if not month_name or month[2] >= label[0][0]:
        return None

    # The year belongs to a dedicated column strictly to the left of the
    # month, and the row must sit between adjacent year labels in that column.
    years = sorted(
        (word for word in words
         if _YEAR.fullmatch(word[4]) and word[1] > title_bottom and word[2] < month[0]),
        key=lambda word: word[1],
    )
    if len(years) < 2 or max(word[0] for word in years) - min(word[0] for word in years) > 12:
        return None
    if any(a[3] >= b[1] or a[4] >= b[4] for a, b in zip(years, years[1:])):
        return None
    row_top = min(word[1] for word in event)
    row_bottom = max(word[3] for word in event)
    bracket = next(
        ((first, last) for first, last in zip(years, years[1:])
         if first[3] < row_top and row_bottom < last[1]),
        None,
    )
    if bracket is None:
        return None
    first, last = bracket
    if abs(first[0] - title[0][0]) > 36:
        return None
    anchors = (*title, first, last, month, *label)
    if any(_native_visibility(word, snapshot, page) != "visible" for word in anchors):
        return None
    return f"{month_name} {first[4]} (estimated)"


def estimated_completion_from_pdf(document, page_number):
    """Read a pinned original page and return a date only when its layout proves it."""
    if (not str(_read(document, "filename", "")).casefold().endswith(".pdf")
            or type(page_number) is not int or page_number < 1):
        return None
    file_path = _read(document, "file_path", "")
    quality = _read(document, "extraction_quality", {}) or {}
    pinned = _read(document, "file_sha256", "") or quality.get("file_sha256", "")
    if not file_path or not isinstance(pinned, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", pinned):
        return None
    try:
        path = Path(file_path).resolve()
        stamp = _stamp(path)
        if stamp[1] > MAX_ORIGINAL_BYTES or _original_hash(str(path), stamp) != pinned.casefold():
            return None
        snapshot = _page_snapshot(str(path), stamp, page_number)
        with fitz.open(str(path)) as pdf:
            value = _timeline_completion(snapshot, pdf[page_number - 1])
        return value if _stamp(path) == stamp else None
    except Exception:
        return None


def recover_pdf_completion_dates(documents, existing_paths):
    """Suggest only new completion values, using extracted text to shortlist pages."""
    if COMPLETION_PATH in existing_paths:
        return []
    page_locations = []
    package_text = 0
    for document in documents:
        if not str(_read(document, "filename", "")).casefold().endswith(".pdf"):
            continue
        extracted = _read(document, "extracted_text", "") or ""
        package_text += len(extracted)
        if package_text > _MAX_PACKAGE_TEXT:
            return []
        for page, body in split_text_pages(extracted):
            lines = {_lexical(line) for line in body.splitlines()}
            if (page is not None and lines.intersection(_TIMELINE_TITLES)
                    and any("complete construction" in line for line in lines)):
                page_locations.append((document, page))
                if len(page_locations) > _MAX_TENTATIVE_PAGES:
                    return []
    by_date = {}
    for document, page in page_locations:
        if value := estimated_completion_from_pdf(document, page):
            by_date.setdefault(value, {
                "path": COMPLETION_PATH,
                "value": value,
                "source_doc_id": _read(document, "id"),
                "source_page": page,
                "source_excerpt": COMPLETION_QUOTE,
            })
            if len(by_date) > _MAX_RECOVERED_DATES:
                return []
    return list(by_date.values())
