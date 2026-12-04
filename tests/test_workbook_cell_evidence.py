from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook

from app.services.document_context import sha256_file
from app.services.workbook_cell_evidence import WorkbookCellEvidence


_CELL = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c"
_VALUE = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v"


def _workbook(tmp_path):
    original = tmp_path / "uncalculated.xlsx"
    wb = Workbook()
    inputs = wb.active
    inputs.title = "Investment Summary"
    inputs["Q26"] = "='Cash Flow'!E236"
    inputs["S26"] = 0.0825
    inputs["T26"] = 21
    inputs["V26"] = "='[1]External Assumptions'!A1"
    inputs["S37"] = -88800276.33
    inputs["T37"] = 88800277
    cash_flow = wb.create_sheet("Cash Flow")
    cash_flow["E236"] = 18675000
    cash_flow["D321"] = "=XIRR(B321:C321,B320:C320)"
    cash_flow["D334"] = "=IFERROR(E365,0)"
    cash_flow["E365"] = "=SUM(E366:E367)"
    cash_flow["E366"] = "=IFERROR('Investment Summary'!#REF!,0)"
    cash_flow["H1"] = "=I1"
    cash_flow["I1"] = "=H1"
    cash_flow["H2"] = '=INDIRECT("E236")'
    cash_flow["H3"] = "=E236"
    cash_flow["H4"] = "=SUM(E236:XFD236)"
    cash_flow["H5"] = "='Investment Summary'!V26"
    cash_flow["H6"] = "=SUM(L1:AZ180)"
    cash_flow["H7"] = "=IFERROR(H3,0)"
    wb.save(original)
    wb.close()

    caches = {
        "xl/worksheets/sheet1.xml": {"Q26": ("n", 18675000), "V26": ("n", 21200000)},
        "xl/worksheets/sheet2.xml": {
            "D321": ("e", "#NUM!"), "D334": ("n", 0), "E365": ("n", 0), "E366": ("n", 0),
            "H1": ("n", 1), "I1": ("n", 1), "H2": ("n", 18675000), "H4": ("n", 18675000),
            "H5": ("n", 21200000), "H6": ("n", 0), "H7": ("n", 0),
        },
    }
    path = tmp_path / "underwriting.xlsx"
    with ZipFile(original) as source, ZipFile(path, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name in caches:
                sheet = ElementTree.fromstring(data)
                for cell in sheet.iter(_CELL):
                    if cell.get("r") in caches[name]:
                        kind, cached = caches[name][cell.get("r")]
                        cell.set("t", kind)
                        cell.find(_VALUE).text = str(cached)
                data = ElementTree.tostring(sheet, encoding="utf-8")
            target.writestr(name, data)
    return SimpleNamespace(filename=path.name, file_path=str(path), file_sha256=sha256_file(str(path)))


def test_exact_workbook_cell_accepts_usable_literals_and_cached_results(tmp_path):
    document = _workbook(tmp_path)
    reader = WorkbookCellEvidence()
    sheet = "Investment Summary"
    rate, issue = reader.check(document, sheet, "S26", value=8.25, unit="percent")
    assert not issue
    assert rate["source_cell_status"] == "literal"
    assert reader.check(document, sheet, "S26", value=21, unit="percent")[1]
    months, issue = reader.check(document, sheet, "T26", value=21, unit="months")
    assert not issue
    assert months["source_cell_status"] == "literal"
    loan, issue = reader.check(document, sheet, "Q26", value=18675000, unit="currency")
    assert not issue
    assert loan["source_cell_status"] == "cached_formula"
    assert "was not recalculated" in loan["source_cell_note"]
    assert not reader.check(document, sheet, "S37", value=88800276, unit="currency", allow_cost_magnitude=True)[1]
    assert reader.check(document, sheet, "T37", value=88800276, unit="currency")[1]
    assert len(reader._workbooks) == 1


def test_workbook_rejects_cached_zero_whose_inputs_have_a_broken_reference(tmp_path):
    document = _workbook(tmp_path)
    reader = WorkbookCellEvidence()
    for cell in ("D321", "D334", "E365", "E366"):
        proof, issue = reader.check(document, "Cash Flow", cell, value=0, unit="percent")
        assert proof["source_cell_status"] == "unsupported_formula"
        assert "broken cell or Excel error" in issue
    assert "external source" in reader.check(document, "Cash Flow", "H5", value=21200000, unit="currency")[1]


def test_workbook_dependency_uncertainty_is_explicit_and_blocks_auto_verification(tmp_path):
    document = _workbook(tmp_path)
    reader = WorkbookCellEvidence()
    checks = {
        "H1": "circular cell reference",
        "H2": "dependencies could not be checked",
        "H3": "has no saved result",
        "H4": "dependencies could not be checked",
        "H6": "dependencies could not be checked",
        "H7": "has no saved result",
    }
    for cell, expected in checks.items():
        proof, issue = reader.check(document, "Cash Flow", cell, value=0, unit="currency")
        assert proof["source_cell_status"] == "unsupported_formula"
        assert expected in issue


def test_workbook_checks_recorded_digest_and_documents_legacy_fallback(tmp_path):
    document = _workbook(tmp_path)
    document.file_sha256 = "f" * 64
    proof, issue = WorkbookCellEvidence().check(document, "Cash Flow", "E236", value=18675000, unit="currency")
    assert proof["source_cell_status"] == "unavailable"
    assert "differs from the reviewed copy" in issue

    document.file_path = str(tmp_path / "missing.xlsx")
    assert "could not be checked" in WorkbookCellEvidence().check(
        document, "Cash Flow", "E236", value=18675000, unit="currency",
    )[1]
    document.file_sha256 = ""
    proof, issue = WorkbookCellEvidence().check(document, "Cash Flow", "E236", value=18675000, unit="currency")
    assert proof["source_cell_status"] == "extracted_cell"
    assert not issue
