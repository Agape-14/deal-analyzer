"""Reports router.

Exposes per-deal and portfolio-level report exports:

- ``GET /api/reports/deal/{deal_id}/pdf`` — PDF summary of a single deal.
- ``GET /api/reports/portfolio/excel`` — Excel workbook of all investments.
- ``GET /api/reports/portfolio/quarterly/pdf`` — Quarterly PDF performance report.
- ``GET /api/reports/export/json`` — Full JSON dump (deals + investments).
- ``GET /api/reports/export/csv`` — CSV dump (two sheets joined into one zip).

PDF generation uses reportlab, Excel uses openpyxl, JSON/CSV use stdlib.
"""

from __future__ import annotations
from app.services.portfolio_analytics import additional_exit_proceeds, active_distributions

import csv
import io
import json
import zipfile
from datetime import date, datetime, timezone
from unicodedata import normalize
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import Deal, Developer, Investment
from app.permissions import require_analyst
from app.services.portfolio_analytics import portfolio_analytics
from app.services.canonical_metrics import canonical_return_summary
from app.services.analysis import analysis_for_deal, effective_scores
from app.services.reviewed_details import reviewed_detail_rows
from app.services.financial_presentation import (
    RETURN_LABELS, accepted_return_fact, operating_fact_context, optional_sale_returns, return_context, return_evidence,
    cash_flow_check_context,
    schedule_context, schedule_source, source_reference,
)

router = APIRouter()


# ===== Helpers =====

def _fmt_money(v) -> str:
    if v is None:
        return "—"
    try:
        return f"${float(v):,.0f}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_pct(v) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return str(v)


def _pdf_style():
    """Shared reportlab styles for consistent branding across reports."""
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT

    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="BrandTitle",
        parent=styles["Title"],
        fontSize=22,
        textColor=colors.HexColor("#1a1a2e"),
        spaceAfter=8,
        alignment=TA_LEFT,
    ))
    styles.add(ParagraphStyle(
        name="SectionHeading",
        parent=styles["Heading2"],
        fontSize=13,
        textColor=colors.HexColor("#4361ee"),
        spaceBefore=12,
        spaceAfter=6,
        keepWithNext=1,
    ))
    styles.add(ParagraphStyle(
        name="Small",
        parent=styles["BodyText"],
        fontSize=9,
        textColor=colors.HexColor("#64748b"),
    ))
    return styles


def _metric_table(pairs: list[tuple[str, str]]):
    """Build a 2-column metric table from (label, value) pairs."""
    from reportlab.platypus import Table, TableStyle
    from reportlab.lib import colors

    t = Table(pairs, colWidths=[170, 300])
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#64748b")),
        ("TEXTCOLOR", (1, 0), (1, -1), colors.HexColor("#1a1a2e")),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica-Bold"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8f0")),
    ]))
    return t


def _pdf_return_value(display, fact, styles):
    details = "<br/>".join(escape(part) for part in (display, return_context(fact), return_evidence(fact)) if part)
    from reportlab.platypus import Paragraph
    return Paragraph(details, styles["Small"])


def _pdf_operating_value(display, fact, styles):
    from reportlab.platypus import Paragraph
    context = operating_fact_context(fact)
    source = source_reference((fact or {}).get("evidence"))
    return Paragraph("<br/>".join(escape(part) for part in (display, context, source) if part), styles["Small"])


def _pdf_reviewed_details(rows, styles):
    """Keep each reviewed value readable and independently identifiable in PDF text."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import CondPageBreak, PageBreak, Paragraph, Spacer

    label_style = ParagraphStyle(
        "ReviewedDetailLabel", parent=styles["BodyText"],
        fontSize=10, leading=13, spaceBefore=0, spaceAfter=2,
        keepWithNext=1,
    )
    path_style = ParagraphStyle(
        "ReviewedDetailPath", parent=styles["Small"],
        fontName="Courier", fontSize=7.5, leading=10, spaceBefore=0, spaceAfter=4,
        keepWithNext=0,
    )
    value_style = ParagraphStyle(
        "ReviewedDetailValue", parent=styles["BodyText"],
        fontSize=9.5, leading=13, spaceBefore=0, spaceAfter=5,
        keepWithNext=0, splitLongWords=1,
    )
    metadata_style = ParagraphStyle(
        "ReviewedDetailMetadata", parent=styles["Small"],
        fontSize=8, leading=11, spaceBefore=0, spaceAfter=2,
        keepWithNext=0, splitLongWords=1,
    )

    def plain_text(value):
        # Approved text is content, never ReportLab markup. Keep its meaningful
        # line breaks, including unit-mix rows, while allowing natural wrapping.
        return escape(str(value)).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")

    flowables = [
        PageBreak(),
        Paragraph("Reviewed Details", styles["SectionHeading"]),
        Paragraph("Published accepted facts, with their review status, context and source references.", styles["Small"]),
        Spacer(1, 8),
    ]
    if not rows:
        flowables.append(Paragraph("No reviewed details are available.", styles["Small"]))
        return flowables
    for row in rows:
        # Reserve room for an entry heading and its first value lines, without
        # putting a potentially multi-page value in an unsplittable table row.
        flowables.append(CondPageBreak(72))
        flowables.append(Paragraph(
            f"<b>{plain_text(row['label'])}</b> · {plain_text(row['section'])}", label_style,
        ))
        flowables.append(Paragraph(plain_text(row["path"]), path_style))
        # Readback contract: canonical path, then one plain display block, then
        # the standalone Status line. Do not prefix or repeat the display value.
        flowables.append(Paragraph(plain_text(row["display"]), value_style))
        flowables.append(Paragraph(f"Status: {plain_text(row['status'])}", metadata_style))
        for label, key in (("Context", "context"), ("Formula", "formula"), ("Source", "source")):
            if row.get(key):
                flowables.append(Paragraph(f"{label}: {plain_text(row[key])}", metadata_style))
        flowables.append(Spacer(1, 9))
    return flowables


# ===== Deal PDF =====

@router.get("/deal/{deal_id}/pdf")
async def deal_pdf_report(deal_id: int, db: AsyncSession = Depends(get_db)):
    """Generate a PDF summary report for a single deal."""
    from reportlab.lib.pagesizes import letter
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak

    result = await db.execute(
        select(Deal)
        .options(selectinload(Deal.developer), selectinload(Deal.documents))
        .where(Deal.id == deal_id, Deal.deleted_at.is_(None))
    )
    deal = result.scalar_one_or_none()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal not found")

    analysis = analysis_for_deal(deal)
    metrics = analysis["accepted_metrics"]
    scores = effective_scores(deal)
    ds = metrics.get("deal_structure", {}) or {}
    tr = metrics.get("target_returns", {}) or {}
    returns = analysis["returns"]
    financing = analysis.get("financing") or {}
    pd_ = metrics.get("project_details", {}) or {}
    fp = metrics.get("financial_projections", {}) or {}
    ml = metrics.get("market_location", {}) or {}

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=letter,
        leftMargin=48, rightMargin=48, topMargin=48, bottomMargin=48,
        title=f"{deal.project_name} Deal Report",
    )
    styles = _pdf_style()
    story = []

    # Header
    story.append(Paragraph(escape(deal.project_name), styles["BrandTitle"]))
    subtitle_parts = [
        deal.developer.name if deal.developer else None,
        deal.city or ml.get("city"),
        deal.state or ml.get("state"),
        (deal.property_type or "").title(),
    ]
    subtitle = " · ".join(p for p in subtitle_parts if p)
    if subtitle:
        story.append(Paragraph(escape(subtitle), styles["Small"]))
    story.append(Paragraph(
        f"Generated {date.today().isoformat()} · Status: {deal.status or 'reviewing'}",
        styles["Small"],
    ))
    story.append(Spacer(1, 12))
    story.append(Paragraph(f"Analysis revision {analysis['version']} · {len(analysis['questions'])} unresolved question groups. Unavailable facts are withheld.", styles["Small"]))

    # Scores
    story.append(Paragraph("Investment Scores", styles["SectionHeading"]))
    if scores:
        rows = [("Overall", f"{scores['overall']} / 10" if scores.get("overall") is not None else "Not scored")]
        if scores.get("overall") is None and scores.get("provisional_overall") is not None:
            coverage = scores.get("coverage") or {}
            rows.append(("Partial composite", f"{scores['provisional_overall']} / 10 · {coverage.get('supported_categories', 0)} of 7 categories"))
        for cat in ["returns", "market", "structure", "risk", "financials", "underwriting", "sponsor"]:
            c = scores.get(cat) or {}
            if c.get("score") is not None:
                rows.append((cat.title(), f"{c.get('score')} / 10  ({c.get('weight', 0)}% weight)"))
        story.append(_metric_table(rows))
        # Score notes
        for cat in ["returns", "market", "structure", "risk", "financials", "underwriting", "sponsor"]:
            c = scores.get(cat) or {}
            if c.get("notes"):
                story.append(Paragraph(f"<b>{cat.title()}:</b> {escape(str(c['notes']))}", styles["Small"]))
        calculation = (scores.get("returns") or {}).get("schedule_calculation")
        if calculation:
            story.append(Paragraph(
                f"<b>Calculated schedule median:</b> {_fmt_pct(calculation['value'])}. "
                "Each included source-quoted annual operating rate receives equal weight. "
                "Quoted zero years count; unavailable years and one-off sale or refinance distributions are omitted.",
                styles["Small"],
            ))
            for detail in (calculation.get("assumptions"), source_reference(calculation.get("evidence"))):
                if detail:
                    story.append(Paragraph(escape(detail), styles["Small"]))
    else:
        story.append(Paragraph("No scores computed yet.", styles["Small"]))

    # Deal structure
    investment_class = analysis.get("investor_class")
    story.append(Paragraph("Deal Structure", styles["SectionHeading"]))
    story.append(_metric_table([
        ("Investment Class", investment_class if investment_class and investment_class.casefold() not in {"unknown", "unspecified"} else "—"),
        ("Minimum Investment", _fmt_money(ds.get("minimum_investment"))),
        ("Total Project Cost", _fmt_money(ds.get("total_project_cost"))),
        ("Total Equity", _fmt_money(ds.get("total_equity_required"))),
        (Paragraph(escape(financing.get("debt_amount_label") or "Debt amount"), styles["Small"]), _fmt_money(ds.get("debt_amount"))),
        ("Loan-to-value", _pdf_operating_value(_fmt_pct(ds.get("ltv")), analysis["facts"].get("deal_structure.ltv"), styles)),
        ("Loan-to-cost", _pdf_operating_value(_fmt_pct(ds.get("loan_to_cost")), analysis["facts"].get("deal_structure.loan_to_cost"), styles)),
        ("Interest Rate", _fmt_pct(ds.get("interest_rate"))),
        ("Hold Period", f"{ds['hold_period_years']} years" if ds.get("hold_period_years") else "—"),
        ("Preferred Return", _pdf_return_value(_fmt_pct(ds["preferred_return"]), analysis["facts"].get("deal_structure.preferred_return"), styles)
         if ds.get("preferred_return") is not None else "—"),
        ("GP Co-Invest", _fmt_pct(ds.get("gp_equity_coinvest_pct"))),
        ("Asset Mgmt Fee", _fmt_pct(ds.get("fees_asset_mgmt"))),
    ]))

    reviewed_financing = [item for item in financing.get("measures", []) if item.get("state") == "checked"]
    if reviewed_financing:
        story.append(Paragraph("Construction Financing", styles["SectionHeading"]))
        for item in reviewed_financing:
            story.append(Paragraph(f"<b>{escape(item['label'])}</b> · {_fmt_money(item['amount'])}", styles["BodyText"]))
            reference = source_reference(item.get("evidence"))
            note = " · ".join(part for part in (reference, item.get("note")) if part)
            if note:
                story.append(Paragraph(escape(note), styles["Small"]))

    # Each accepted return carries its own context. Legacy facts can retain a
    # source note even when no structured context was recorded.
    story.append(Paragraph("Target Returns", styles["SectionHeading"]))
    return_rows = []
    for key, label in RETURN_LABELS:
        value = returns.get(key)
        display = f"{value}x" if key == "target_equity_multiple" and value is not None else _fmt_pct(value)
        if value is None:
            return_rows.append((label, display))
            continue
        fact = accepted_return_fact(analysis, key)
        return_rows.append((label, _pdf_return_value(display, fact, styles)))
    return_rows.append(("Projected Profit", _fmt_money(tr.get("projected_profit"))))
    story.append(_metric_table(return_rows))

    sale_facts = optional_sale_returns(analysis)
    if sale_facts:
        story.append(Paragraph("Optional Sale Scenario", styles["SectionHeading"]))
        rows = []
        for fact in sale_facts:
            value = f"{fact['value']}x" if fact["identity"]["unit"] == "multiple" else _fmt_pct(fact["value"])
            rows.append((fact["label"], _pdf_return_value(value, fact, styles)))
        story.append(_metric_table(rows))

    schedule = analysis.get("return_schedule")
    if schedule:
        story.append(Paragraph("Projected Cash-on-Cash by Year", styles["SectionHeading"]))
        for context in (schedule_context(schedule), schedule.get("assumptions"), schedule_source(schedule)):
            if context:
                story.append(Paragraph(escape(context), styles["Small"]))
        rows = []
        for period in schedule["rows"]:
            value = _fmt_pct(period["cash_on_cash_pct"]) if period["cash_on_cash_pct"] is not None else "Not projected"
            cell = f"Cell {period['source_cell']}" if period.get("source_cell") else None
            details = " · ".join(part for part in (value, period.get("note"), cell) if part)
            rows.append((f"Year {period['year']}", Paragraph(escape(details), styles["Small"])))
        story.append(_metric_table(rows))

    check = analysis.get("return_crosscheck")
    if check:
        story.append(Paragraph("PDF Cash-Flow Check", styles["SectionHeading"]))
        story.append(Paragraph(escape(cash_flow_check_context(check)), styles["Small"]))
        if check["status"] == "needs_review":
            story.append(Paragraph("Source version changed. Recheck the calculation.", styles["Small"]))
        else:
            multiple = check["cash_flow_multiple"]
            story.append(_metric_table([
                ("Annual-period IRR", _fmt_pct(check["annual_irr_pct"])),
                ("Cash-flow multiple", f"{multiple:.2f}x" if multiple is not None else "Unavailable"),
            ]))
            story.append(Paragraph(escape(check["calculation_basis"]), styles["Small"]))
            rows = []
            for period in check["rows"]:
                reference = source_reference([*period["evidence"], *period["event_evidence"]])
                details = " · ".join(part for part in (
                    f"{check['currency']} {period['amount']:,.2f}", period["flow_scope_label"], period["date_label"], reference,
                ) if part)
                rows.append((period["label"], Paragraph(escape(details), styles["Small"])))
            story.append(_metric_table(rows))

    # Project details
    project_cost_per_unit = (metrics.get("construction_costs") or {}).get("total_project_cost_per_unit")
    unit_cost_reason = (analysis.get("unit_cost_check") or {}).get("detail")
    unit_cost_display = _fmt_money(project_cost_per_unit)
    if project_cost_per_unit is None and unit_cost_reason:
        unit_cost_display = Paragraph(escape(unit_cost_reason), styles["Small"])
    story.append(Paragraph("Project Details", styles["SectionHeading"]))
    story.append(_metric_table([
        ("Unit Count", f"{pd_['unit_count']:,.0f}" if pd_.get("unit_count") is not None else "—"),
        ("Total Project Cost per Unit", unit_cost_display),
        ("Total SqFt", f"{pd_['total_sqft']:,}" if pd_.get("total_sqft") else "—"),
        ("Project Type", pd_.get("project_type") or "—"),
        ("Construction Type", pd_.get("construction_type") or "—"),
        ("Entitlement Status", pd_.get("entitlement_status") or "—"),
    ]))

    cost_facts = [fact for path, fact in analysis["facts"].items() if path.startswith("construction_costs.")
                  and fact["value"] is not None and fact["state"] in {"checked", "calculated", "manual"}]
    if cost_facts:
        story.append(Paragraph("Construction Costs", styles["SectionHeading"]))
        rows = []
        for fact in cost_facts:
            display = _fmt_pct(fact["value"]) if fact["identity"]["unit"] == "percent" else _fmt_money(fact["value"])
            details = [escape(display)]
            for note in (source_reference(fact.get("evidence")), fact.get("reason")):
                if note:
                    details.append(escape(str(note)))
            rows.append((fact["label"], Paragraph("<br/>".join(details), styles["Small"])))
        story.append(_metric_table(rows))

    # Financial projections
    story.append(Paragraph("Financial Projections", styles["SectionHeading"]))
    story.append(_metric_table([
        ("Stabilized NOI", _pdf_operating_value(_fmt_money(fp.get("stabilized_noi")), analysis["facts"].get("financial_projections.stabilized_noi"), styles)),
        ("Untrended NOI", _pdf_operating_value(_fmt_money(fp.get("untrended_noi")), analysis["facts"].get("financial_projections.untrended_noi"), styles)),
        ("Entry Cap Rate", _fmt_pct(fp.get("entry_cap_rate"))),
        ("Exit Cap Rate", _fmt_pct(fp.get("exit_cap_rate"))),
        ("Avg Rent / Unit", _fmt_money(fp.get("avg_rent_per_unit"))),
        ("Rent Growth", _fmt_pct(fp.get("rent_growth_assumption"))),
        ("Occupancy", _fmt_pct(fp.get("occupancy_assumption"))),
    ]))

    # Notes
    if deal.notes:
        story.append(PageBreak())
        story.append(Paragraph("Notes", styles["SectionHeading"]))
        story.append(Paragraph(escape(deal.notes).replace("\n", "<br/>"), styles["BodyText"]))

    # Documents
    if deal.documents:
        story.append(Spacer(1, 12))
        story.append(Paragraph("Source Documents", styles["SectionHeading"]))
        for d in deal.documents:
            description = d.doc_type
            if d.page_count and d.page_count > 0:
                unit = "sheet" if d.filename.lower().endswith((".xlsx", ".xlsm", ".xls", ".csv")) else "page"
                suffix = "" if d.page_count == 1 else "s"
                description = f"{description}, {d.page_count} {unit}{suffix}"
            line = f"• {d.filename}  ({description})"
            story.append(Paragraph(escape(line), styles["Small"]))

    story.extend(_pdf_reviewed_details(reviewed_detail_rows(analysis), styles))

    doc.build(story)
    buf.seek(0)

    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (deal.project_name or f"deal_{deal_id}"))
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe}_report.pdf"'},
    )


# ===== Portfolio Excel =====

@router.get("/portfolio/excel")
async def portfolio_excel_report(db: AsyncSession = Depends(get_db)):
    """Excel workbook with investments, distributions, and performance sheets."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    result = await db.execute(
        select(Investment).where(Investment.deleted_at.is_(None)).options(selectinload(Investment.distributions))
    )
    investments = result.scalars().all()

    analytics = portfolio_analytics(investments)
    perf_by_id = {p["investment_id"]: p for p in analytics["per_investment"]}

    wb = openpyxl.Workbook()
    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="1a1a2e", end_color="1a1a2e", fill_type="solid")
    thin = Border(
        left=Side(style="thin", color="e2e8f0"),
        right=Side(style="thin", color="e2e8f0"),
        top=Side(style="thin", color="e2e8f0"),
        bottom=Side(style="thin", color="e2e8f0"),
    )

    def _write_header(ws, headers, widths=None):
        for idx, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=idx, value=h)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")
            cell.border = thin
            if widths:
                ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = widths[idx - 1]

    # --- Sheet 1: Summary ---
    ws = wb.active
    ws.title = "Summary"
    s = analytics["summary"]
    ws["A1"] = "Portfolio Summary"
    ws["A1"].font = Font(bold=True, size=14)
    rows = [
        ("Total Investments", s["investment_count"]),
        ("Total Invested", s["total_invested"]),
        ("Total Distributions", s["total_distributions"]),
        ("Additional exit cash", s["total_exit_proceeds"]),
        ("Total Returned", s["total_returned"]),
        ("Cash returned less invested", s["net_profit"]),
        ("Cash returned multiple / DPI", s["overall_multiple"]),
        ("Total-value IRR (%)", s["overall_irr_pct"]),
        ("TVPI (dated residual value required)", s["tvpi"]),
        ("Residual value", s["residual_value"]),
        ("Valuation date", s["valuation_date"]),
    ]
    for i, (label, val) in enumerate(rows, 3):
        ws.cell(row=i, column=1, value=label).font = Font(bold=True)
        ws.cell(row=i, column=2, value=val)
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 20

    # --- Sheet 2: Investments ---
    ws = wb.create_sheet("Investments")
    headers = [
        "ID", "Project", "Sponsor", "Class", "Status",
        "Invest Date", "Invested", "Distributions", "Additional exit cash", "Total Returned",
        "Cash returned less invested", "Cash returned multiple", "DPI", "Total-value IRR (%)", "Years Held",
        "Projected IRR (%)", "Projected Multiple", "IRR vs Projected (pp)",
        "Pref Return (%)", "Hold Period (yrs)", "Notes",
    ]
    _write_header(ws, headers, widths=[6, 26, 22, 14, 12, 12, 14, 14, 14, 14, 14, 10, 8, 10, 10, 14, 14, 18, 12, 12, 40])
    for idx, inv in enumerate(investments, 2):
        perf = perf_by_id.get(inv.id, {})
        ws.cell(row=idx, column=1, value=inv.id)
        ws.cell(row=idx, column=2, value=inv.project_name)
        ws.cell(row=idx, column=3, value=inv.sponsor_name)
        ws.cell(row=idx, column=4, value=inv.investment_class)
        ws.cell(row=idx, column=5, value=inv.status)
        ws.cell(row=idx, column=6, value=inv.investment_date)
        ws.cell(row=idx, column=7, value=inv.amount_invested)
        ws.cell(row=idx, column=8, value=perf.get("total_distributions"))
        ws.cell(row=idx, column=9, value=perf.get("additional_exit_proceeds"))
        ws.cell(row=idx, column=10, value=perf.get("total_returned"))
        ws.cell(row=idx, column=11, value=perf.get("net_profit"))
        ws.cell(row=idx, column=12, value=perf.get("multiple"))
        ws.cell(row=idx, column=13, value=perf.get("dpi"))
        ws.cell(row=idx, column=14, value=perf.get("irr"))
        ws.cell(row=idx, column=15, value=perf.get("years_held"))
        ws.cell(row=idx, column=16, value=perf.get("projected_irr"))
        ws.cell(row=idx, column=17, value=perf.get("projected_multiple"))
        ws.cell(row=idx, column=18, value=perf.get("irr_vs_projected"))
        ws.cell(row=idx, column=19, value=inv.preferred_return)
        ws.cell(row=idx, column=20, value=inv.hold_period_years)
        ws.cell(row=idx, column=21, value=inv.notes)

    # --- Sheet 3: Distributions ---
    ws = wb.create_sheet("Distributions")
    _write_header(
        ws,
        ["Investment ID", "Project", "Date", "Amount", "Type", "Period", "Notes"],
        widths=[12, 26, 12, 14, 18, 14, 40],
    )
    r = 2
    for inv in investments:
        for d in sorted(active_distributions(inv), key=lambda x: x.date or date.min):
            ws.cell(row=r, column=1, value=inv.id)
            ws.cell(row=r, column=2, value=inv.project_name)
            ws.cell(row=r, column=3, value=d.date)
            ws.cell(row=r, column=4, value=d.amount)
            ws.cell(row=r, column=5, value=d.dist_type)
            ws.cell(row=r, column=6, value=d.period)
            ws.cell(row=r, column=7, value=d.notes)
            r += 1

    # --- Sheet 4: By Sponsor ---
    ws = wb.create_sheet("By Sponsor")
    _write_header(ws, ["Sponsor", "# Investments", "Invested", "Returned", "Multiple", "Share %"],
                  widths=[28, 14, 16, 16, 10, 10])
    for i, row in enumerate(analytics["by_sponsor"], 2):
        ws.cell(row=i, column=1, value=row["name"])
        ws.cell(row=i, column=2, value=row["count"])
        ws.cell(row=i, column=3, value=row["invested"])
        ws.cell(row=i, column=4, value=row["returned"])
        ws.cell(row=i, column=5, value=row["multiple"])
        ws.cell(row=i, column=6, value=row["share_pct"])

    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="portfolio_{date.today().isoformat()}.xlsx"'},
    )


# ===== Quarterly PDF =====

def _quarter_key(d: date) -> str:
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


@router.get("/portfolio/quarterly/pdf")
async def portfolio_quarterly_pdf(db: AsyncSession = Depends(get_db)):
    """Quarterly performance PDF: distributions bucketed by quarter."""
    from reportlab.lib.pagesizes import letter
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib import colors

    result = await db.execute(
        select(Investment).where(Investment.deleted_at.is_(None)).options(selectinload(Investment.distributions))
    )
    investments = result.scalars().all()
    analytics = portfolio_analytics(investments)
    s = analytics["summary"]

    # Bucket distributions & exits by quarter
    quarters: dict[str, dict] = {}
    for inv in investments:
        for d in active_distributions(inv):
            if d.date and d.amount:
                q = _quarter_key(d.date)
                b = quarters.setdefault(q, {"distributions": 0.0, "exit": 0.0, "new_invested": 0.0})
                b["distributions"] += float(d.amount)
        if inv.exit_date and additional_exit_proceeds(inv):
            q = _quarter_key(inv.exit_date)
            b = quarters.setdefault(q, {"distributions": 0.0, "exit": 0.0, "new_invested": 0.0})
            b["exit"] += additional_exit_proceeds(inv)
        if inv.investment_date and inv.amount_invested:
            q = _quarter_key(inv.investment_date)
            b = quarters.setdefault(q, {"distributions": 0.0, "exit": 0.0, "new_invested": 0.0})
            b["new_invested"] += float(inv.amount_invested)

    sorted_quarters = sorted(quarters.items())

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=48, rightMargin=48, topMargin=48, bottomMargin=48)
    styles = _pdf_style()
    story = []

    story.append(Paragraph("Portfolio Performance Report", styles["BrandTitle"]))
    story.append(Paragraph(f"Generated {date.today().isoformat()}", styles["Small"]))
    story.append(Spacer(1, 12))

    story.append(Paragraph("Summary", styles["SectionHeading"]))
    story.append(_metric_table([
        ("Total Investments", str(s["investment_count"])),
        ("Total Invested", _fmt_money(s["total_invested"])),
        ("Total Distributions", _fmt_money(s["total_distributions"])),
        ("Additional exit cash", _fmt_money(s["total_exit_proceeds"])),
        ("Total Returned", _fmt_money(s["total_returned"])),
        ("Cash returned less invested", _fmt_money(s["net_profit"])),
        ("Cash returned multiple / DPI", f"{s['overall_multiple']}x"),
        ("Total-value IRR", _fmt_pct(s["overall_irr_pct"])),
        ("TVPI", "Unavailable" if s["tvpi"] is None else str(s["tvpi"])),
        ("Residual value", "Unavailable" if s["residual_value"] is None else _fmt_money(s["residual_value"])),
    ]))

    story.append(Paragraph("Quarterly Cash Flows", styles["SectionHeading"]))
    if sorted_quarters:
        table_data = [["Quarter", "New Invested", "Distributions", "Additional exit cash", "Net Flow"]]
        for q, b in sorted_quarters:
            net = b["distributions"] + b["exit"] - b["new_invested"]
            table_data.append([
                q,
                _fmt_money(b["new_invested"]) if b["new_invested"] else "—",
                _fmt_money(b["distributions"]) if b["distributions"] else "—",
                _fmt_money(b["exit"]) if b["exit"] else "—",
                _fmt_money(net),
            ])
        tbl = Table(table_data, colWidths=[70, 90, 95, 90, 90])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a1a2e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8f0")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ]))
        story.append(tbl)
    else:
        story.append(Paragraph("No dated cash flows yet.", styles["Small"]))

    # Top performers
    story.append(Paragraph("Realized Performers (by IRR)", styles["SectionHeading"]))
    top = analytics["top_performers"]
    if top:
        by_id = {inv.id: inv for inv in investments}
        data = [["Investment", "Sponsor", "IRR", "Multiple", "Years"]]
        for p in top[:10]:
            inv = by_id.get(p["investment_id"])
            if not inv:
                continue
            data.append([
                inv.project_name or "—",
                inv.sponsor_name or "—",
                f"{p['irr']:.2f}%",
                f"{p['multiple']}x",
                f"{p['years_held'] or '—'}",
            ])
        tbl = Table(data, colWidths=[160, 140, 60, 60, 50])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a1a2e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8f0")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ]))
        story.append(tbl)
    else:
        story.append(Paragraph("Realized performance requires complete dated cash flows and a recorded exit. Active total-value IRR requires a dated residual value.", styles["Small"]))

    doc.build(story)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="quarterly_{date.today().isoformat()}.pdf"'},
    )


# ===== Bulk JSON / CSV =====

def _json_default(obj):
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    raise TypeError(f"Not serializable: {type(obj)}")


@router.get("/export/json", dependencies=[Depends(require_analyst)])
async def export_all_json(db: AsyncSession = Depends(get_db)):
    """Bulk JSON dump of developers, deals, investments and distributions."""
    devs_r = await db.execute(select(Developer))
    developers = [{
        "id": d.id, "name": d.name, "contact_name": d.contact_name,
        "contact_email": d.contact_email, "phone": d.phone,
        "track_record": d.track_record, "notes": d.notes,
        "created_at": d.created_at,
    } for d in devs_r.scalars().all()]

    deals_r = await db.execute(select(Deal).options(selectinload(Deal.documents)).where(Deal.deleted_at.is_(None)))
    deals = [{
        "id": d.id, "developer_id": d.developer_id, "project_name": d.project_name,
        "location": d.location, "city": d.city, "state": d.state,
        "property_type": d.property_type, "status": d.status,
        "metrics": d.metrics, "scores": d.scores, "notes": d.notes,
        "created_at": d.created_at,
        "documents": [{
            "id": doc.id, "filename": doc.filename, "doc_type": doc.doc_type,
            "page_count": doc.page_count, "upload_date": doc.upload_date,
        } for doc in d.documents],
    } for d in deals_r.scalars().all()]

    inv_r = await db.execute(select(Investment).where(Investment.deleted_at.is_(None)).options(selectinload(Investment.distributions)))
    investments = [{
        "id": i.id, "deal_id": i.deal_id, "project_name": i.project_name,
        "sponsor_name": i.sponsor_name, "investment_date": i.investment_date,
        "amount_invested": i.amount_invested, "shares": i.shares,
        "investment_class": i.investment_class, "preferred_return": i.preferred_return,
        "projected_irr": i.projected_irr, "projected_equity_multiple": i.projected_equity_multiple,
        "projected_cash_on_cash": i.projected_cash_on_cash,
        "forecast_snapshot": i.forecast_snapshot, "terms_overrides": i.terms_overrides,
        "source_analysis_version": i.source_analysis_version, "source_analysis_input_hash": i.source_analysis_input_hash,
        "terms_context": i.terms_context, "residual_value": i.residual_value, "valuation_date": i.valuation_date,
        "hold_period_years": i.hold_period_years, "status": i.status,
        "exit_date": i.exit_date, "exit_amount": i.exit_amount, "notes": i.notes,
        "created_at": i.created_at,
        "distributions": [{
            "id": d.id, "date": d.date, "amount": d.amount,
            "dist_type": d.dist_type, "period": d.period, "notes": d.notes,
        } for d in active_distributions(i)],
        "distribution_ledger": [{"id": d.id, "date": d.date, "amount": d.amount,
            "dist_type": d.dist_type, "period": d.period, "notes": d.notes,
            "deleted_at": d.deleted_at, "revision": d.revision, "history": d.history or []}
            for d in i.distributions],
    } for i in inv_r.scalars().all()]

    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "developers": developers,
        "deals": deals,
        "investments": investments,
    }
    data = json.dumps(payload, default=_json_default, indent=2)
    return StreamingResponse(
        io.BytesIO(data.encode("utf-8")),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="export_{date.today().isoformat()}.json"'},
    )


def _csv_cell(value):
    if value is None:
        return ""
    if isinstance(value, str):
        normalized = normalize("NFKC", value)
        if normalized.startswith(("\t", "\r", "\n")) or normalized.lstrip("\ufeff \t\r\n").startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


@router.get("/export/csv", dependencies=[Depends(require_analyst)])
async def export_all_csv(db: AsyncSession = Depends(get_db)):
    """Bulk CSV export as a zip (one CSV per table)."""
    devs_r = await db.execute(select(Developer))
    developers = devs_r.scalars().all()
    deals_r = await db.execute(select(Deal).where(Deal.deleted_at.is_(None)))
    deals = deals_r.scalars().all()
    inv_r = await db.execute(select(Investment).where(Investment.deleted_at.is_(None)).options(selectinload(Investment.distributions)))
    investments = inv_r.scalars().all()

    def _csv(rows: list[list], header: list[str]) -> bytes:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(header)
        for row in rows:
            w.writerow([_csv_cell(v) for v in row])
        return out.getvalue().encode("utf-8")

    dev_bytes = _csv(
        [[d.id, d.name, d.contact_name, d.contact_email, d.phone, d.track_record, d.notes,
          d.created_at.isoformat() if d.created_at else ""] for d in developers],
        ["id", "name", "contact_name", "contact_email", "phone", "track_record", "notes", "created_at"],
    )
    deal_bytes = _csv(
        [[d.id, d.developer_id, d.project_name, d.location, d.city, d.state, d.property_type,
          d.status, (d.scores or {}).get("overall"), d.notes,
          d.created_at.isoformat() if d.created_at else ""] for d in deals],
        ["id", "developer_id", "project_name", "location", "city", "state", "property_type",
         "status", "overall_score", "notes", "created_at"],
    )
    inv_bytes = _csv(
        [[i.id, i.deal_id, i.project_name, i.sponsor_name,
          i.investment_date.isoformat() if i.investment_date else "",
          i.amount_invested, i.investment_class, i.preferred_return,
          i.projected_irr, i.projected_equity_multiple, i.hold_period_years, i.status,
          i.exit_date.isoformat() if i.exit_date else "",
          i.exit_amount, i.notes] for i in investments],
        ["id", "deal_id", "project_name", "sponsor_name", "investment_date",
         "amount_invested", "investment_class", "preferred_return",
         "projected_irr", "projected_equity_multiple", "hold_period_years", "status",
         "exit_date", "exit_amount", "notes"],
    )
    dist_rows = []
    for i in investments:
        for d in active_distributions(i):
            dist_rows.append([
                d.id, i.id, i.project_name,
                d.date.isoformat() if d.date else "",
                d.amount, d.dist_type, d.period, d.notes,
            ])
    dist_bytes = _csv(
        dist_rows,
        ["id", "investment_id", "investment_project", "date", "amount", "dist_type", "period", "notes"],
    )

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("developers.csv", dev_bytes)
        zf.writestr("deals.csv", deal_bytes)
        zf.writestr("investments.csv", inv_bytes)
        zf.writestr("distributions.csv", dist_bytes)
    zbuf.seek(0)
    return StreamingResponse(
        zbuf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="export_csv_{date.today().isoformat()}.zip"'},
    )
