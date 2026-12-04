"""Bound a numeric citation to visible content in the original local PDF.

This is an additional evidence check, not a replacement for source identity,
metric semantics, or investor/period review. No provider, network or disk output
is used. Uncertain geometry/visibility stays unchecked rather than guessed.
"""
from __future__ import annotations

import hashlib
import io
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

import fitz


PDF_EVIDENCE_POLICY = "visible-original-pdf-v1"
MAX_ORIGINAL_BYTES = 50 * 1024 * 1024
MAX_PAGE_WORDS = 8000
MAX_TRACE_CHARS = 40000
MAX_RENDER_PIXELS = 4_000_000
OCR_DPI = 160
OCR_TIMEOUT_SECONDS = 5
_NUMBER = re.compile(
    r"(?<![\w.])\(?\s*(?:[-+−]\s*)?[$€£]?\s*(?:[-+−]\s*)?"
    r"\d+(?:[.,]\d+)*(?:\s*(?:%|[x×]|million|billion|mm|[mk]))?\s*\)?(?![\w.])", re.I,
)
_LABELS = {
    "unit_count": ("total units", "total apts", "units", "apartments"),
    "total_project_cost": ("total project cost", "cumulative project cost", "total development cost", "total cost",
                           "total sources of capital", "total uses of capital", "total land construction financing and soft costs"),
    "development_cost_before_financing": ("development cost before financing", "development costs before financing",
                                          "total development costs", "total development cost"),
    "land_cost_total": ("total land", "land acquisition", "land cost", "land costs"),
    "hard_costs_total": ("total hardcost", "hard costs", "hard cost", "total construction costs"),
    "soft_costs_total": ("total softcost", "soft costs", "soft cost"),
    "financing_costs": ("construction interest and loan costs", "financing costs", "financing expenses", "loan costs"),
    "interim_noi_adjustment": ("interim net operating income", "interim noi"),
    "land_and_design_carry_costs": ("land design carry cost", "land and design carry cost",
                                   "land design carry costs", "land and design carry costs"),
    "preferred_return": ("preferred return", "preferred rate", "pref return"),
    "minimum_investment": ("minimum investment", "minimum commitment", "minimum lp commitment", "minimum subscription", "one share"),
    "debt_amount": ("construction loan", "loan balance", "loan amount", "debt amount", "permanent loan proceeds", "lender commitment"),
    "construction_loan_amount": ("construction loan", "construction lender", "loan amount"),
    "permanent_loan_amount": ("permanent loan proceeds", "permanent loan", "loan amount"),
    "interest_rate": ("interest rate", "rate assumption", "interest"),
    "permanent_interest_rate": ("interest rate", "rate assumption", "interest"),
    "construction_interest_rate": ("construction interest rate", "interest rate", "interest"),
    "annual_debt_service": ("annual debt service", "debt service", "payment amm", "payment i o"),
    "interest_only_debt_service": ("annual debt service", "debt service", "io for", "payment i o"),
    "amortizing_debt_service": ("annual debt service", "debt service", "amortizing", "payment amm"),
    "dscr": ("debt service coverage ratio", "dscr"),
    "stabilized_noi": ("stabilized noi", "net operating income", "noi"),
    "untrended_noi": ("net operating income", "untrended noi", "noi"),
    "ltv": ("loan to value", "ltv"),
    "loan_to_cost": ("loan to cost", "ltc"),
}
_NEUTRAL = {"usd", "dollars", "percent", "annual", "annually", "per", "unit"}


def _text(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _lexical(value):
    return " ".join(re.findall(r"[a-z0-9]+", _text(value)))


def _result(status, code, detail, page=None, *, method=None, box=None):
    result = {"status": status, "code": code, "detail": detail,
              "policy": PDF_EVIDENCE_POLICY, "page": page, "method": method}
    if box is not None:
        result["bbox"] = [round(float(v), 2) for v in box]
    return result


def _read(document, name, default=None):
    return document.get(name, default) if isinstance(document, dict) else getattr(document, name, default)


def _stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


@lru_cache(maxsize=32)
def _original_hash(filename, stamp):
    digest = hashlib.sha256()
    with open(filename, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _numeric_value(token, *, grouped=False):
    token = _text(token).replace("−", "-")
    negative = token.strip().startswith("(") and token.strip().endswith(")")
    suffix = re.search(r"(million|billion|mm|[mk]|[%x×])\s*\)?$", token)
    suffix = suffix[1] if suffix else ""
    scale = {"million": 10**6, "mm": 10**6, "m": 10**6, "billion": 10**9, "k": 1000}.get(suffix, 1)
    raw = re.sub(r"[\s$€£()%x×]", "", token)
    raw = re.sub(r"(?:million|billion|mm|[mk])$", "", raw)
    if grouped and re.fullmatch(r"[-+]?\d{1,3}(?:[,.]\d{3}){2,}", raw):
        raw = raw.replace(",", "").replace(".", "")
    elif not re.fullmatch(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", raw):
        return None
    try:
        value = Decimal(raw.replace(",", "")) * scale
    except InvalidOperation:
        return None
    if negative:
        value = -abs(value)
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    tolerance = Decimal("0.5") * Decimal(10) ** -decimals * scale if decimals else Decimal("0.00000001")
    return value, tolerance


def _matches(value, token, unit, grouped, magnitude):
    if (unit not in {None, "percent"} and "%" in token
            or unit not in {None, "currency"} and re.search(r"[$€£]", token)
            or unit not in {None, "multiple"} and re.search(r"[x×]\s*\)?$", token, re.I)):
        return False
    parsed = _numeric_value(token, grouped=grouped and unit == "currency")
    if parsed is None:
        return False
    printed, tolerance = parsed
    if magnitude and unit == "currency":
        printed = abs(printed)
    return abs(Decimal(str(value)) - printed) <= tolerance


def _numeric_word(token):
    # Sentence punctuation is not a decimal digit. Preserve internal decimal
    # points and grouping punctuation, signs, percent/multiple suffixes.
    return token.strip().rstrip(".;:!?")


def _number_words(words, value, unit, grouped, magnitude):
    candidates = []
    for index, word in enumerate(words):
        # Native PDFs can emit a minus sign or currency symbol separately.
        chosen = [word]
        if index and re.fullmatch(r"[-−($€£]+", words[index - 1][4]) and _same_line(word, words[index - 1]):
            if word[0] - words[index - 1][2] < max(5, word[3] - word[1]):
                chosen.insert(0, words[index - 1])
        token = _numeric_word("".join(item[4] for item in chosen))
        if _NUMBER.fullmatch(token.strip()) and _matches(value, token, unit, grouped, magnitude):
            box = fitz.Rect(chosen[0][:4])
            for item in chosen[1:]:
                box |= fitz.Rect(item[:4])
            candidates.append((word, tuple(box), token))
    return candidates


def _same_line(a, b):
    height = min(a[3] - a[1], b[3] - b[1])
    return min(a[3], b[3]) - max(a[1], b[1]) >= height * .65


def _clusters(words):
    groups = []
    for word in sorted(words, key=lambda w: w[0]):
        if not re.search(r"[a-z]", _text(word[4])):
            if (groups and groups[-1] and _lexical(groups[-1][-1][4]) in {"year", "yr", "month", "fy"}
                    and re.fullmatch(r"\d{1,4}", word[4])):
                groups[-1].append(word)
                continue
            if groups:
                groups.append([])
            continue
        if not groups or not groups[-1] or word[0] - groups[-1][-1][2] > max(18, (word[3] - word[1]) * 1.8):
            groups.append([word])
        else:
            groups[-1].append(word)
    return [group for group in groups if group]


def _label_aliases(path, quote):
    name = path.rsplit(".", 1)[-1]
    if name in _LABELS:
        return _LABELS[name]
    if path.startswith("target_returns."):
        if "irr" in name:
            return ("irr", "internal rate of return")
        if "multiple" in name:
            return ("equity multiple", "investor multiple", "multiple")
        if "cash_on_cash" in name or "cash_on_cash" in path:
            return ("cash on cash",)
    # For other metrics require a label actually contained in the quote. Strip
    # generated table wrappers and short, non-descriptive unit-only fragments.
    fragments = re.split(r"\d[\d,.]*|[|=\n]", str(quote or ""))
    return tuple(_lexical(fragment) for fragment in fragments
                 if 2 <= len(_lexical(fragment).split()) <= 14
                 and not _lexical(fragment).startswith(("table ", "column ")))


def _label_group(candidate, words, aliases, quote):
    quote = " " + _lexical(quote) + " "

    def supported(group):
        label = " " + _lexical(" ".join(word[4] for word in group)) + " "
        return any(" " + _lexical(alias) + " " in label and " " + _lexical(alias) + " " in quote
                   for alias in aliases)

    left = _clusters([word for word in words if word[2] <= candidate[0] + .5 and _same_line(word, candidate)])
    right = _clusters([word for word in words if word[0] >= candidate[2] - .5 and _same_line(word, candidate)])
    # Only the adjacent label cluster can bind a number. Reaching across an
    # intervening 'Upfront Equity Calculations' label must not prove a pref.
    groups = []
    for side in (list(reversed(left)), right):
        while side and set(_lexical(" ".join(w[4] for w in side[0])).split()) <= _NEUTRAL:
            side.pop(0)
        if side:
            groups.append(side[0])
    for group in groups:
        if supported(group):
            return group
    # Ordinary statements may print the value directly below the label.
    above = [word for word in words if 0 <= candidate[1] - word[3] <= max(18, (candidate[3] - candidate[1]) * 1.6)]
    aligned = [word for word in above if abs(word[0] - candidate[0]) <= 12
               or min(word[2], candidate[2]) > max(word[0], candidate[0])]
    if aligned:
        anchor = max(aligned, key=lambda word: word[3])
        for group in _clusters([word for word in above if _same_line(word, anchor)]):
            if anchor in group and supported(group):
                return group
    return None


def _column_visible(candidate, words, column_label, *, max_distance=120):
    """A free-text multi-value row needs an explicit, aligned visible header."""
    expected = _lexical(column_label)
    if not expected:
        return None
    above = sorted([word for word in words if 0 <= candidate[1] - word[3] <= max_distance], key=lambda word: (word[1], word[0]))
    lines = []
    for word in above:
        line = next((line for line in reversed(lines[-3:]) if _same_line(line[0], word)), None)
        if line is None:
            lines.append([word])
        else:
            line.append(word)
    for line in lines:
        line = sorted(line, key=lambda word: word[0])
        for start in range(len(line)):
            for length in range(1, min(6, len(line) - start) + 1):
                group = line[start:start + length]
                if _lexical(" ".join(word[4] for word in group)) != expected:
                    continue
                left, right = group[0][0], group[-1][2]
                center = (candidate[0] + candidate[2]) * .5
                if left - 18 <= center <= right + 18:
                    return group
    return None


@lru_cache(maxsize=8)
def _page_snapshot(filename, stamp, page_number):
    with fitz.open(filename) as pdf:
        if pdf.needs_pass or not 1 <= page_number <= len(pdf):
            raise ValueError("page_unavailable")
        page = pdf[page_number - 1]
        words = tuple(tuple(word[:5]) for word in page.get_text("words"))
        if len(words) > MAX_PAGE_WORDS:
            raise ValueError("reading_limit")
        traces = []
        char_count = 0
        for span in page.get_texttrace():
            chars = tuple((chr(char[0]), tuple(char[3])) for char in span.get("chars", ())
                          if 0 <= char[0] <= 0x10FFFF)
            traces.append((chars, span.get("type", 3), span.get("opacity", 1), span.get("seqno", -1), tuple(span["bbox"])))
            char_count += len(chars)
            if char_count > MAX_TRACE_CHARS:
                raise ValueError("reading_limit")
        return words, tuple(traces), tuple(page.get_bboxlog()), tuple(page.rect), page.rotation


def _has_rendered_ink(page, box):
    # A contrast check catches white-on-white and fully covered native glyphs.
    # Complex later painting still requires OCR; background contrast alone does
    # not override a suspicious display-list/occlusion result.
    from PIL import Image, ImageStat
    area = fitz.Rect(box) & page.rect
    if area.is_empty or area.get_area() * 4 > MAX_RENDER_PIXELS:
        return False
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=area, colorspace=fitz.csGRAY, alpha=False)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    stats = ImageStat.Stat(image)
    low, high = stats.extrema[0]
    return high - low >= 16 and stats.var[0] >= 5


def _native_visibility(word, snapshot, page):
    _, traces, paints, page_box, _ = snapshot
    box = fitz.Rect(word[:4])
    if box.is_empty or (box & fitz.Rect(page_box)).get_area() < box.get_area() * .95:
        return "uncertain"
    wanted = re.sub(r"\s", "", _text(word[4]))
    matches = []
    for chars, kind, opacity, seqno, span_box in traces:
        if not box.intersects(fitz.Rect(span_box)):
            continue
        selected = [char for char, bounds in chars if box.contains(fitz.Rect(bounds).tl + (fitz.Rect(bounds).br - fitz.Rect(bounds).tl) * .5)]
        if re.sub(r"\s", "", _text("".join(selected))) == wanted:
            matches.append((kind, opacity, seqno))
    if not matches:
        return "uncertain"
    visible = [(kind, opacity, seqno) for kind, opacity, seqno in matches if kind != 3 and opacity > .05]
    if not visible or not _has_rendered_ink(page, box):
        return "not_visible"
    seqno = max(item[2] for item in visible)
    for later in paints[seqno + 1:]:
        kind, bounds = later[:2]
        if kind not in {"fill-path", "fill-image", "fill-shade", "stroke-path", "fill-text", "stroke-text"}:
            continue
        overlap = box & fitz.Rect(bounds)
        if not overlap.is_empty and overlap.get_area() >= box.get_area() * .25:
            return "uncertain"
    return "visible"


def _ocr_words(page):
    """OCR only an original rendered page, with bounded pixels and wall time."""
    try:
        import pytesseract
        from PIL import Image
        scale = OCR_DPI / 72
        if page.rect.get_area() * scale * scale > MAX_RENDER_PIXELS:
            return (), "render_limit"
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        image = Image.open(io.BytesIO(pix.tobytes("png")))
        data = pytesseract.image_to_data(image, config="--psm 6", timeout=OCR_TIMEOUT_SECONDS,
                                        output_type=pytesseract.Output.DICT)
        words = []
        for index, text in enumerate(data["text"]):
            if not text.strip() or float(data["conf"][index]) < 60:
                continue
            x, y = data["left"][index] / scale, data["top"][index] / scale
            words.append((x, y, x + data["width"][index] / scale,
                          y + data["height"][index] / scale, text.strip()))
            if len(words) > MAX_PAGE_WORDS:
                return (), "reading_limit"
        return tuple(words), ""
    except Exception:
        return (), "ocr_unavailable"


@lru_cache(maxsize=4)
def _rendered_words(filename, stamp, page_number):
    with fitz.open(filename) as pdf:
        return _ocr_words(pdf[page_number - 1])


@lru_cache(maxsize=8)
def _table_cells(filename, stamp, page_number):
    from app.services.pdf_extractor import _table_candidates
    output = []
    with fitz.open(filename) as pdf:
        for table in _table_candidates(pdf[page_number - 1]):
            rows = getattr(table, "rows", ())
            if len(rows) > 120:
                raise ValueError("reading_limit")
            output.append(tuple(tuple(tuple(cell) if cell else None for cell in row.cells[:20]) for row in rows))
            if len(output) > 32:
                raise ValueError("reading_limit")
    return tuple(output)


def clear_pdf_verification_cache():
    for cached in _VERIFICATION_CACHES:
        cached.cache_clear()


_VERIFICATION_CACHES = (_original_hash, _page_snapshot, _rendered_words, _table_cells)


def verify_pdf_number(document, citation, value, *, field_path="", unit=None,
                      allow_grouped_cost=False, allow_cost_magnitude=False, budget=None):
    """Return verified only for an original, visible, locally applicable value.

    The caller still checks current source set, cited quote and metric scope.
    ``source_cell_text`` may contain the already selected original PDF cell.
    A persisted raw byte SHA is required; a text-content hash is not a byte pin.
    Missing legacy files/extraction never become a successful visual check.
    """
    filename = str(_read(document, "filename", ""))
    page_number = citation.get("source_page")
    if not filename.casefold().endswith(".pdf") or not isinstance(value, (int, float)) or isinstance(value, bool):
        return _result("not_applicable", "not_pdf_number", "This check applies to numeric PDF citations.", page_number)
    if not math.isfinite(value) or type(page_number) is not int or page_number < 1:
        return _result("needs_review", "invalid_pdf_citation", "A valid PDF page and finite numeric value are required.", page_number)
    path = Path(str(_read(document, "file_path", "")))
    if not str(_read(document, "file_path", "")) or not path.is_file():
        return _result("unavailable", "original_missing", "The original PDF is unavailable for a visible-page check.", page_number)
    quality = _read(document, "extraction_quality", {}) or {}
    pinned = _read(document, "file_sha256", "") or quality.get("file_sha256", "")
    if not isinstance(pinned, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", pinned):
        return _result("unavailable", "original_unpinned", "This legacy source has no recorded original-file byte hash.", page_number)
    try:
        filename, stamp = str(path.resolve()), _stamp(path)
        if stamp[1] > MAX_ORIGINAL_BYTES:
            return _result("unavailable", "reading_limit", "The original PDF exceeds the bounded verification limit.", page_number)
        if _original_hash(filename, stamp) != pinned.casefold():
            return _result("needs_review", "original_hash_mismatch", "The original PDF bytes differ from the recorded source. Re-read the saved original.", page_number)
        snapshot = _page_snapshot(filename, stamp, page_number)
    except Exception:
        return _result("unavailable", "original_unreadable", "The original PDF or cited page could not be inspected.", page_number)
    words, _, _, _, rotation = snapshot
    quote = str(citation.get("source_excerpt") or "")
    cell_text = citation.get("source_cell_text")
    if cell_text is not None and not any(_matches(value, match[0], unit, allow_grouped_cost, allow_cost_magnitude)
                                         for match in _NUMBER.finditer(str(cell_text))):
        return _result("needs_review", "wrong_pdf_cell", "The selected PDF cell does not support this signed value.", page_number)
    area = None
    coordinates = tuple(citation.get(key) for key in ("source_table_index", "source_table_row", "source_table_column"))
    if any(coordinates):
        if not all(type(item) is int and item > 0 for item in coordinates):
            return _result("needs_review", "invalid_table_locator", "A PDF table citation needs a valid table, row and column.", page_number)
        try:
            area = _table_cells(filename, stamp, page_number)[coordinates[0] - 1][coordinates[1] - 1][coordinates[2] - 1]
            if area is None:
                raise ValueError("empty_cell")
        except Exception:
            return _result("needs_review", "table_cell_unavailable", "The original PDF table cell could not be independently located.", page_number)
    aliases = _label_aliases(field_path, quote)
    if not aliases:
        return _result("needs_review", "label_required", "Include the visible metric label with its value.", page_number)

    def applicable(source_words):
        for word, box, token in _number_words(source_words, value, unit, allow_grouped_cost, allow_cost_magnitude):
            if area is not None and not fitz.Rect(area).contains(fitz.Rect(box).tl + (fitz.Rect(box).br - fitz.Rect(box).tl) * .5):
                continue
            group = _label_group(word, source_words, aliases, quote)
            if group:
                label_end = max(item[2] for item in group)
                intervening_numbers = [item for item in source_words
                    if label_end <= item[0] and item[2] <= word[0] and _same_line(item, word)
                    and _NUMBER.fullmatch(_numeric_word(item[4]))]
                column = _column_visible(word, source_words, citation.get("source_column_label")) if area is None and intervening_numbers else None
                if area is None and intervening_numbers and not column:
                    # A leftmost metric label cannot substantiate every later
                    # year/scenario column merely because its number is quoted.
                    continue
                yield word, box, [*group, *(column or [])]

    native_candidates = list(applicable(words)) if not rotation else []
    try:
        with fitz.open(filename) as pdf:
            page = pdf[page_number - 1]
            for word, box, group in native_candidates:
                try:
                    visibility = [_native_visibility(item, snapshot, page) for item in [word, *group]]
                    if all(item == "visible" for item in visibility) and _stamp(path) == stamp:
                        return _result("verified", "visible_pdf_value", "The original rendered value and adjacent metric label agree.",
                                       page_number, method="native_geometry_and_render", box=box)
                    # Fully blank/covered glyph regions cannot be rescued by
                    # extracted text. Scanned visible glyphs can still pass OCR.
                    if "not_visible" in visibility and not _has_rendered_ink(page, box):
                        continue
                except Exception:
                    pass
            # OCR confirms actual pixels when native painting/geometry cannot
            # establish visibility, and supports image-only originals.
            key = (filename, stamp, page_number)
            if budget is not None:
                pages = budget.setdefault("rendered_pages", {})
                if key not in pages:
                    if len(pages) >= min(4, max(0, budget.get("max_ocr_pages", 2))):
                        return _result("needs_review", "ocr_budget", "This review reached its rendered-page verification budget. Check the remaining cited page.", page_number)
                    pages[key] = _rendered_words(filename, stamp, page_number)
                rendered, error = pages[key]
            else:
                rendered, error = _rendered_words(filename, stamp, page_number)
            if _stamp(path) != stamp:
                return _result("needs_review", "original_changed", "The original changed during verification. Recheck the current saved source.", page_number)
            if not error:
                for _, box, _ in applicable(rendered):
                    return _result("verified", "rendered_pdf_value", "The rendered page shows this value beside its cited metric label.",
                                   page_number, method="rendered_page_ocr", box=box)
    except Exception:
        return _result("unavailable", "original_unreadable", "The original PDF could not be rendered for verification.", page_number)
    if error:
        return _result("needs_review", error, "The value could not be independently confirmed on the rendered original. Check the cited page.", page_number)
    return _result("needs_review", "visible_value_or_row_not_confirmed",
                   "The cited number is not confirmed beside its applicable visible label or selected cell. Check the original page.", page_number)
