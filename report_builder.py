"""SMK-PH weekly PDF builders for area-level spare-parts reporting."""
from __future__ import annotations

from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path
import re

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, KeepTogether
from inventory_metrics import inventory_value_by_currency, format_inventory_value_by_currency

SMK_BLUE = colors.HexColor("#387DCE")
SMK_BLUE_DARK = colors.HexColor("#173F70")
SMK_LIGHT = colors.HexColor("#EEF1F4")
SMK_GREY = colors.HexColor("#596879")


def _p(value, style):
    text = "" if value is None else str(value)
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


def _safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "Area")).strip("_")
    return (safe[:60] or "Area")


def _part_status_details(part: dict) -> tuple[int, str, str]:
    """Return available quantity, display status, and status color for PDF reports."""
    on_hand = int(part.get("qty_on_hand") or 0)
    reserved = int(part.get("reserved_qty") or 0)
    available = int(part.get("available_qty") if part.get("available_qty") is not None else on_hand - reserved)
    order_point = int(part.get("order_point_effective") or part.get("order_point") or part.get("min_qty") or 0)
    if available <= 0:
        return available, "Out of Stock", "#C62828"
    if available <= order_point:
        return available, "Need to Order", "#8A6D00"
    return available, "OK", "#237A3B"


def _sort_parts_by_status(parts: list[dict]) -> list[dict]:
    """Sort full area inventory so out-of-stock parts appear first, then need-to-order, then OK."""
    priority = {"Out of Stock": 0, "Need to Order": 1, "OK": 2}
    def key(part: dict):
        _, status, _ = _part_status_details(part)
        return (priority[status], str(part.get("part_no") or "").casefold(), str(part.get("description") or "").casefold())
    return sorted(parts, key=key)


def build_area_weekly_pdf(
    area: dict,
    parts: list[dict],
    withdrawals: list[dict],
    period_start: datetime,
    period_end: datetime,
) -> bytes:
    """Build one SMK-branded PDF for an area, including the last-7-day withdrawal summary."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=landscape(A4),
        rightMargin=12 * mm, leftMargin=12 * mm,
        topMargin=12 * mm, bottomMargin=13 * mm,
        title=f"SMK-PH Spare Parts Weekly Report - {area.get('area_name', 'Area')}",
        author="SMK-PH Spare Parts Inventory",
    )
    base = getSampleStyleSheet()
    title_style = ParagraphStyle("SMKTitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=SMK_BLUE_DARK, alignment=0, spaceAfter=3)
    subtitle_style = ParagraphStyle("SMKSubtitle", parent=base["Normal"], fontName="Helvetica", fontSize=9, leading=12, textColor=SMK_GREY, spaceAfter=10)
    section_style = ParagraphStyle("SMKSection", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=SMK_BLUE_DARK, spaceBefore=8, spaceAfter=5)
    cell_style = ParagraphStyle("SMKCell", parent=base["BodyText"], fontName="Helvetica", fontSize=7, leading=9, wordWrap="CJK")
    cell_bold = ParagraphStyle("SMKCellBold", parent=cell_style, fontName="Helvetica-Bold")
    small_style = ParagraphStyle("SMKSmall", parent=base["BodyText"], fontSize=8, leading=10, textColor=SMK_GREY)

    total_items = len(parts)
    with_spare = sum(1 for p in parts if int(p.get("qty_on_hand") or 0) > 0)
    out_of_stock = total_items - with_spare
    pct = (100.0 * with_spare / total_items) if total_items else 0.0
    units = sum(int(p.get("qty_on_hand") or 0) for p in parts)
    valuation_by_currency = inventory_value_by_currency(parts)

    story = []
    logo_path = Path(__file__).resolve().parent / "assets" / "smk_logo.png"
    if logo_path.exists():
        try:
            logo = Image(str(logo_path), width=26 * mm, height=12 * mm, kind="proportional")
            story.append(logo)
            story.append(Spacer(1, 3 * mm))
        except Exception:
            pass
    story.append(Paragraph("SMK-PH SPARE PARTS WEEKLY REPORT", title_style))
    story.append(Paragraph(
        f"Area: {escape(str(area.get('area_name', 'Area')))}; "
        f"Spare type: {escape(str(area.get('spare_type', 'NORMAL')).title())}; "
        f"Period: {period_start:%d %b %Y} - {period_end:%d %b %Y}", subtitle_style
    ))
    story.append(Paragraph("Area inventory summary", section_style))
    summary_data = [["Area", "Spare type", "Total Items", "With Spare", "Out of Stock", "Availability %", "Units on Hand", "Stock Value (by currency)"]]
    summary_data.append([
        _p(str(area.get('area_name', 'Area')), cell_bold),
        _p(str(area.get("spare_type", "NORMAL")).title(), cell_style),
        str(total_items), str(with_spare), str(out_of_stock), f"{pct:.1f}%", f"{units:,}", _p(format_inventory_value_by_currency(valuation_by_currency), cell_style),
    ])
    table = Table(summary_data, repeatRows=1, colWidths=[40*mm, 22*mm, 20*mm, 20*mm, 22*mm, 24*mm, 22*mm, 49*mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), SMK_BLUE), ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("FONTSIZE", (0,0), (-1,0), 8),
        ("GRID", (0,0), (-1,-1), 0.35, colors.HexColor("#DDE4EC")),
        ("BACKGROUND", (0,1), (-1,1), colors.HexColor("#F6F9FC")),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 6),
        ("RIGHTPADDING", (0,0), (-1,-1), 6), ("TOPPADDING", (0,0), (-1,-1), 6), ("BOTTOMPADDING", (0,0), (-1,-1), 6),
    ]))
    story.extend([table, Spacer(1, 4*mm)])

    story.append(Paragraph("Full area inventory and replenishment status (sorted by urgency)", section_style))
    watch_rows = [["Item No.", "Description", "Part No.", "Available", "Maintaining", "Suggested Replenishment Qty", "Status", "Supplier", "Location"]]
    sorted_parts = _sort_parts_by_status(parts)
    for p in sorted_parts:
        available, status_text, status_color = _part_status_details(p)
        status_style = ParagraphStyle(
            f"SMKStatus{len(watch_rows)}", parent=cell_bold,
            textColor=colors.HexColor(status_color),
        )
        watch_rows.append([
            _p(p.get("part_no", ""), cell_bold), _p(p.get("description", ""), cell_style),
            _p(p.get("part_number", "") or "-", cell_style), str(available),
            str(int(p.get("maintaining_qty") or 0)), str(int(p.get("order_quantity") or 0)),
            Paragraph(status_text, status_style), _p(p.get("supplier", "") or "-", cell_style),
            _p(p.get("location", "") or "-", cell_style),
        ])
    if len(watch_rows) == 1:
        watch_rows.append([_p("No inventory records are available for this area.", cell_style), "", "", "", "", "", "", "", ""])
    t = Table(watch_rows, repeatRows=1, colWidths=[24*mm, 48*mm, 30*mm, 17*mm, 19*mm, 28*mm, 24*mm, 37*mm, 27*mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), SMK_BLUE), ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("FONTSIZE", (0,0), (-1,0), 7),
        ("GRID", (0,0), (-1,-1), 0.3, colors.HexColor("#DDE4EC")),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F7F9FB")]),
        ("VALIGN", (0,0), (-1,-1), "TOP"), ("LEFTPADDING", (0,0), (-1,-1), 4),
        ("RIGHTPADDING", (0,0), (-1,-1), 4), ("TOPPADDING", (0,0), (-1,-1), 4), ("BOTTOMPADDING", (0,0), (-1,-1), 4),
    ]))
    story.extend([t, Spacer(1, 4*mm)])

    story.append(Paragraph("Withdrawal summary - last 7 days", section_style))
    detail_rows = [["Date", "Requestor", "Area", "Type", "Description", "Part No.", "Qty Requested", "Machine Used", "Reason for Withdrawal"]]
    for r in withdrawals:
        created_at = r.get("created_at")
        if isinstance(created_at, datetime):
            report_date = created_at.strftime("%d %b %Y %H:%M")
        else:
            raw_date = str(created_at or "").strip()
            try:
                report_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).strftime("%d %b %Y %H:%M") if raw_date else ""
            except ValueError:
                report_date = raw_date[:16]
        spare_type = str(r.get("effective_spare_type") or "NORMAL").strip().upper()
        if spare_type not in {"NORMAL", "CRITICAL"}:
            spare_type = "NORMAL"
        detail_rows.append([
            _p(report_date, cell_style), _p(r.get("requestor_name") or "-", cell_style),
            _p(r.get("area_name") or "General", cell_style), _p(spare_type.title(), cell_style),
            _p(r.get("part_description") or "-", cell_style), _p(r.get("manufacturer_part_no") or "-", cell_style),
            str(int(r.get("qty_requested") or 0)), _p(r.get("machine_no") or "-", cell_style),
            _p(r.get("reason") or "-", cell_style),
        ])
    if len(detail_rows) == 1:
        detail_rows.append([_p("No withdrawal requests were created in the last 7 days.", cell_style), "", "", "", "", "", "", "", ""])
    td = Table(detail_rows, repeatRows=1, colWidths=[21*mm, 27*mm, 27*mm, 16*mm, 31*mm, 26*mm, 18*mm, 25*mm, 82*mm])
    td.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), SMK_BLUE), ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("FONTSIZE", (0,0), (-1,0), 7),
        ("GRID", (0,0), (-1,-1), 0.3, colors.HexColor("#DDE4EC")),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F7F9FB")]),
        ("VALIGN", (0,0), (-1,-1), "TOP"), ("LEFTPADDING", (0,0), (-1,-1), 4),
        ("RIGHTPADDING", (0,0), (-1,-1), 4), ("TOPPADDING", (0,0), (-1,-1), 4), ("BOTTOMPADDING", (0,0), (-1,-1), 4),
    ]))
    story.extend([td, Spacer(1, 3*mm), Paragraph("Generated by SMK-PH Spare Parts Inventory. The PDF includes all active parts in this area, sorted Out of Stock first, then Need to Order, then OK. Out of Stock is shown in red, Need to Order in dark yellow, and OK in green. Maintaining quantity is a planning reference; Suggested Replenishment Qty is taken directly from the configured Order Quantity. Inventory values are subtotaled by recorded currency; no FX conversion is applied.", small_style)])

    def page_footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(SMK_BLUE)
        canvas.setLineWidth(1.2)
        canvas.line(12*mm, 10*mm, landscape(A4)[0] - 12*mm, 10*mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(SMK_GREY)
        canvas.drawString(12*mm, 5*mm, "SMK-PH Spare Parts Inventory - Confidential operational report")
        canvas.drawRightString(landscape(A4)[0] - 12*mm, 5*mm, f"Page {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=page_footer, onLaterPages=page_footer)
    return buffer.getvalue()
