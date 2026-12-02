"""SMK-branded controlled-document and checklist PDF exports.

The RAW/Uncontrolled and DCC Controlled document exports follow the supplied
SMK spreadsheet form layout. The two variants follow the supplied spreadsheet form. Both Draft/RAW and Controlled
exports show the approval/stamping block; Draft approval names/dates remain blank until
DCC registration, while the permanent First Approved/First Implementation dates from
Rev. 00 remain visible on later Draft and Controlled revisions.
"""
import io
import os
import calendar
from datetime import date, datetime
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image, KeepTogether, Flowable

BRAND_BLUE = "#2E6FC4"
ACCENT_RED = "#E0494E"
TEXT_DARK = "#232C3D"
PANEL_LIGHT = "#F4F7FB"
BORDER = "#000000"
LOGO_PATH = os.path.join(os.path.dirname(__file__), "assets", "smk_logo.png")


def _esc(v):
    return escape(str(v)) if v is not None else ""


def _header_footer(canvas, doc, title="Daily Machine Maintenance Checklist"):
    """SMK letterhead + requested footer on every page."""
    canvas.saveState()
    width, height = A4 if doc.pagesize == A4 else landscape(A4)
    # Letterhead line and logo.
    canvas.setStrokeColor(colors.HexColor(BRAND_BLUE))
    canvas.setLineWidth(1.2)
    canvas.line(15 * mm, height - 18 * mm, width - 15 * mm, height - 18 * mm)
    if os.path.exists(LOGO_PATH):
        canvas.drawImage(LOGO_PATH, 15 * mm, height - 16.5 * mm, width=28 * mm, height=10.5 * mm,
                         preserveAspectRatio=True, mask="auto")
    canvas.setFillColor(colors.HexColor(TEXT_DARK))
    canvas.setFont("Helvetica-Bold", 9)
    canvas.drawString(47 * mm, height - 12.5 * mm, title)
    # Footer requested by user.
    canvas.setFillColor(colors.grey)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(15 * mm, 8.5 * mm, "SMK-PH | DCC")
    canvas.drawRightString(width - 15 * mm, 8.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _p(text, style):
    return Paragraph(_esc(text or ""), style)


def _label_value_row(label1, value1, label2, value2, body, label_style):
    return [
        Paragraph(_esc(label1), label_style), _p(value1, body),
        Paragraph(_esc(label2), label_style), _p(value2, body),
    ]


def _meta_table(meta, body, label_style):
    """Match the spreadsheet's Machine/Area/Line and document-control fields."""
    data = [
        _label_value_row("Machine", meta.get("machine_name", ""), "Document No.", meta.get("document_no", ""), body, label_style),
        _label_value_row("Area", meta.get("area_name", ""), "Revision No.", meta.get("revision_no", ""), body, label_style),
        _label_value_row("Line", meta.get("line_name", ""), "Effectivity Date", meta.get("effective_date", ""), body, label_style),
    ]
    t = Table(data, colWidths=[30*mm, 65*mm, 35*mm, 55*mm], rowHeights=[10.5*mm]*3)
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.black),
        ("BACKGROUND", (0,0), (0,-1), colors.white),
        ("BACKGROUND", (2,0), (2,-1), colors.white),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ("TOPPADDING", (0,0), (-1,-1), 2), ("BOTTOMPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def _notice_table(text, body, raw):
    style = ParagraphStyle("notice", parent=body, fontName="Helvetica-Bold", fontSize=8.5,
                           leading=11, textColor=colors.HexColor(ACCENT_RED if raw else TEXT_DARK))
    t = Table([[Paragraph(_esc("Document Control Notice:"), style)],
               [Paragraph(_esc(text), body)]], colWidths=[185*mm], rowHeights=[7*mm, 12*mm])
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.black),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ("TOPPADDING", (0,0), (-1,-1), 2), ("BOTTOMPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def _checklist_table(items, body):
    data = [["No.", "Checklist Requirement", "Frequency", "OK/NG", "Remarks"]]
    valid_items = []
    seen = set()
    for item in (items or []):
        desc = str(item.get("description") or "").strip()
        freq = str(item.get("frequency") or "daily").strip()
        if not desc:
            continue
        key = (desc.casefold(), freq.casefold())
        if key in seen:
            continue
        seen.add(key)
        valid_items.append(item)
    if not valid_items:
        data.append(["", Paragraph("No checklist items are recorded for this document revision.", body), "", "", ""])
    else:
        for i, item in enumerate(valid_items, 1):
            data.append([
                str(i), Paragraph(_esc(item.get("description") or ""), body),
                _p(str(item.get("frequency") or "daily").title(), body), "", ""
            ])
    t = Table(data, colWidths=[18*mm, 92*mm, 30*mm, 20*mm, 25*mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.black),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 8),
        ("BACKGROUND", (0,0), (-1,0), colors.white),
        ("ALIGN", (0,0), (0,-1), "CENTER"),
        ("ALIGN", (2,0), (3,-1), "CENTER"),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 3), ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def _approval_person_name(value):
    """Normalize approval names to initials + surname for revision-history exports."""
    parts=[p for p in str(value or "").strip().split() if p]
    if not parts:
        return ""
    if len(parts)==1:
        return parts[0]
    surname=parts[-1]
    initials="".join(p[0].upper() for p in parts[:-1] if p)
    return f"{initials} {surname}"


def _revision_history_table(revision_history, body, export_prepared_name=""):

    history = list(revision_history or [])
    def sort_key(r):
        try: return int(str(r.get("revision_no", "0")))
        except Exception: return 0
    # Export the COMPLETE revision history. Do not limit this to the latest 3
    # revisions: a Rev. 10 document must show Rev. 00 through Rev. 10.
    # ReportLab will split the table across pages when necessary, while the
    # header row is repeated on each page.
    history = sorted(history, key=sort_key)
    data = [["Revision\nNo.", "Revision Details", "Reason", "Date", "Approved", "Prepared"]]
    if not history:
        history = [{"revision_no":"00", "change_description":"Initial Release", "reason":"Initial Release", "effective_date":""}]
    latest_revision_no = str(history[-1].get("revision_no") or "00") if history else "00"
    for idx, r in enumerate(history):
        rev = str(r.get("revision_no") or "00")
        details = r.get("change_description") or ("Initial Release" if rev in ("0", "00") else "")
        reason = r.get("reason") or ("Initial Release" if rev in ("0", "00") else "")
        date_value = r.get("effective_date") or ""
        # Latest draft date stays blank until DCC registration.
        if rev == latest_revision_no and str(r.get("status", "")).lower() == "draft":
            date_value = ""
        approved = _approval_person_name(r.get("approved_by") or r.get("registered_by") or r.get("dcc_registered_by") or "")
        prepared_source = r.get("prepared_by") or r.get("created_by") or ""
        # Rev. 00 is automatically created by the system, so never expose the
        # technical SYSTEM account in the exported Prepared column. If there is
        # no real preparer recorded, use the account that exported the document.
        if not prepared_source or str(prepared_source).strip().upper() == "SYSTEM":
            prepared_source = export_prepared_name or ""
        prepared = _approval_person_name(prepared_source)
        data.append([
            Paragraph(_esc(rev), body), Paragraph(_esc(details), body), Paragraph(_esc(reason), body),
            Paragraph(_esc(date_value), body), Paragraph(_esc(approved), body), Paragraph(_esc(prepared), body)
        ])
    t = Table(data, colWidths=[18*mm, 52*mm, 40*mm, 25*mm, 25*mm, 25*mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.black),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 7.5),
        ("ALIGN", (0,0), (0,-1), "CENTER"),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 3), ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def _approval_block(meta, controlled=True):
    """Spreadsheet-style bottom approval block.

    Layout matches the supplied reference:
      - left side has two stacked rows: First Approved Date / First Implementation Date
      - right side has four approval columns: DCC / Approved / Checked / Prepared
      - each approval column is one tall stamp box spanning both date rows
      - names and dates are shown inside the stamp box; labels are anchored at the bottom
      - approval/stamp columns are 20 mm wide; the reference form uses a tall 2-row box
    """
    label = ParagraphStyle("ApprovalLabel", fontName="Helvetica-Bold", fontSize=7,
                           leading=8, alignment=1, textColor=colors.black)
    blue = colors.HexColor(BRAND_BLUE)
    stamp = ParagraphStyle("ApprovalStamp", fontName="Helvetica-Bold", fontSize=5.5,
                           leading=6.2, alignment=1, textColor=blue)
    small = ParagraphStyle("ApprovalDate", fontName="Helvetica", fontSize=8,
                           leading=9, textColor=colors.black)

    def stamp_content(name, dt, role):
        # Keep approval names/dates in SMK blue. The role label is rendered at the
        # bottom of the same tall box, matching the supplied spreadsheet reference.
        parts = []
        if name:
            parts.append(_esc(name))
        if dt:
            parts.append(_esc(str(dt)[:10]))
        if role:
            parts.append(f"<br/><br/>{_esc(role)}")
        if not parts:
            # Still show the role label in an unregistered draft.
            parts = [f"<br/><br/>{_esc(role)}"]
        return Paragraph("<br/>".join(parts), stamp)

    left_w = 100 * mm
    box_w = 20 * mm
    # The supplied reference has the four approval boxes spanning the two
    # First Approved/First Implementation rows. Keep their width at 20 mm.
    # Four approval cells must be square: 20 mm wide x 20 mm high.
    # They span the two 10 mm date rows on both RAW and Controlled exports.
    row_h = 10 * mm
    data = [
        [Paragraph(f"First Approved Date: {_esc(meta.get('first_approved_date') or '')}", small),
         stamp_content(meta.get("dcc_name"), meta.get("dcc_date"), "DCC"),
         stamp_content(meta.get("approved_name"), meta.get("approved_date"), "Approved"),
         stamp_content(meta.get("checked_name"), meta.get("checked_date"), "Checked"),
         stamp_content(meta.get("prepared_name"), meta.get("prepared_date"), "Prepared")],
        [Paragraph(f"First Implementation Date: {_esc(meta.get('first_implementation_date') or '')}", small),
         "", "", "", ""],
    ]
    t = Table(data, colWidths=[left_w, box_w, box_w, box_w, box_w],
              rowHeights=[row_h, row_h], repeatRows=0)
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.8, colors.black),
        # Each approval box occupies both rows, exactly like the reference image.
        ("SPAN", (1,0), (1,1)),
        ("SPAN", (2,0), (2,1)),
        ("SPAN", (3,0), (3,1)),
        ("SPAN", (4,0), (4,1)),
        ("VALIGN", (0,0), (0,1), "MIDDLE"),
        ("VALIGN", (1,0), (-1,-1), "BOTTOM"),
        ("ALIGN", (1,0), (-1,-1), "CENTER"),
        ("ALIGN", (0,0), (0,-1), "LEFT"),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ("TOPPADDING", (0,0), (-1,-1), 1), ("BOTTOMPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def generate_raw_document_pdf(meta, items, controlled=False, raw=True, revision_history=None):
    """Export the SMK spreadsheet-style RAW/Draft or DCC Controlled document."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=24*mm, bottomMargin=12*mm,
                            leftMargin=15*mm, rightMargin=15*mm,
                            title="Daily Machine Maintenance Checklist")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("SMKBody", parent=styles["BodyText"], fontName="Helvetica", fontSize=8,
                          leading=10, textColor=colors.HexColor(TEXT_DARK), spaceAfter=0)
    label = ParagraphStyle("SMKLabel", parent=body, fontName="Helvetica-Bold", fontSize=8.5, leading=10)
    title = ParagraphStyle("SMKTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=14,
                           leading=16, alignment=1, textColor=colors.black, spaceAfter=5)
    heading = ParagraphStyle("SMKHeading", parent=body, fontName="Helvetica-Bold", fontSize=9.5, leading=11, spaceBefore=4, spaceAfter=2)
    story = [Spacer(1, 1*mm), Paragraph("Daily Machine Maintenance Checklist", title)]
    story += [_meta_table(meta, body, label), Spacer(1, 3*mm)]

    notice = (
        "RAW / UNCONTROLLED DOCUMENT — NOT DCC REGISTERED. This copy is for review and registration processing only."
        if raw else
        "CONTROLLED COPY — DCC REGISTERED DOCUMENT. Verify the current revision before use."
    )
    story += [_notice_table(notice, body, raw), Spacer(1, 3*mm)]

    story += [Paragraph("CHECKLIST ITEMS", heading), _checklist_table(items, body), Spacer(1, 4*mm)]
    story += [Paragraph("REVISION HISTORY", heading),
              _revision_history_table(revision_history, body, meta.get("export_prepared_name") or ""), Spacer(1, 3*mm)]

    status = "DRAFT / RAW / UNCONTROLLED" if raw else "CONTROLLED / DCC REGISTERED"
    status_table = Table([[Paragraph("Document Status", label), Paragraph(_esc(status), body)]], colWidths=[40*mm, 65*mm], rowHeights=[9*mm])
    status_table.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.black), ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
    ]))
    story += [status_table]

    # Both Draft/RAW and Controlled exports use the same spreadsheet approval block.
    # Draft approval names/dates are blank until DCC registration; the permanent
    # first-release dates remain visible on both variants.
    approval = _approval_block(meta, controlled=controlled)
    story += [Spacer(1, 5*mm), approval]

    doc.build(story, onFirstPage=_header_footer, onLaterPages=_header_footer)
    return buf.getvalue()


def _record_meta_table(meta, body, label_style):
    """Legacy checklist-record metadata layout from the supplied PDF reference.

    The machine name and machine number each occupy a full-width row so long
    machine names remain readable. Area/Line share a row, followed by
    Document No./Revision No.
    """
    data = [
        [Paragraph(_esc("Area"), label_style), _p(meta.get("area_name", ""), body),
         Paragraph(_esc("Line"), label_style), _p(meta.get("line_name", ""), body)],
        [Paragraph(_esc("Machine: " + str(meta.get("machine_name", ""))), label_style), "", "", ""],
        [Paragraph(_esc("Machine No.: " + str(meta.get("machine_no", ""))), label_style), "", "", ""],
        [Paragraph(_esc("Document No."), label_style), _p(meta.get("document_no", ""), body),
         Paragraph(_esc("Revision No."), label_style), _p(meta.get("revision_no", ""), body)],
    ]
    t = Table(data, colWidths=[30*mm, 65*mm, 35*mm, 55*mm],
              rowHeights=[9*mm, 8*mm, 8*mm, 9*mm])
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.7, colors.HexColor("#B8C2CF")),
        ("BACKGROUND", (0,0), (0,-1), colors.HexColor("#EAF0F8")),
        ("BACKGROUND", (2,0), (2,0), colors.HexColor("#EAF0F8")),
        ("BACKGROUND", (0,1), (-1,2), colors.HexColor("#F4F7FB")),
        ("SPAN", (0,1), (-1,1)),
        ("SPAN", (0,2), (-1,2)),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("LEFTPADDING", (0,0), (-1,-1), 3), ("RIGHTPADDING", (0,0), (-1,-1), 3),
        ("TOPPADDING", (0,0), (-1,-1), 2), ("BOTTOMPADDING", (0,0), (-1,-1), 2),
    ]))
    return t


def _record_checklist_table(result_rows, body):
    """Legacy checklist-record table with the blue SMK header styling."""
    header_bg = colors.HexColor(BRAND_BLUE)
    header_fg = colors.white
    data = [["#", "Checklist Item", "Frequency", "Checked", "Remarks"]]
    for i, r in enumerate(result_rows, 1):
        data.append([
            str(i),
            Paragraph(_esc(r.get("description") or ""), body),
            Paragraph(_esc(str(r.get("frequency") or "daily").title()), body),
            Paragraph(_esc("YES" if r.get("checked") in (1, True, "1", "YES", "Yes", "yes") else "NO"), body),
            Paragraph(_esc(r.get("remarks") or ""), body),
        ])
    if len(data) == 1:
        data.append(["", Paragraph("No checklist results recorded.", body), "", "", ""])
    t = Table(data, colWidths=[10*mm, 92*mm, 28*mm, 25*mm, 30*mm], repeatRows=1)
    row_bgs = []
    for row in range(1, len(data)):
        if row % 2 == 0:
            row_bgs.append(("BACKGROUND", (0,row), (-1,row), colors.HexColor("#F4F7FB")))
    t.setStyle(TableStyle([
        ("GRID", (0,0), (-1,-1), 0.65, colors.HexColor("#AEB8C5")),
        ("BACKGROUND", (0,0), (-1,0), header_bg),
        ("TEXTCOLOR", (0,0), (-1,0), header_fg),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 7.5),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("ALIGN", (0,0), (0,-1), "CENTER"),
        ("ALIGN", (2,0), (3,-1), "CENTER"),
        ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ("TOPPADDING", (0,0), (-1,-1), 3), ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        *row_bgs,
    ]))
    return t



def _display_person_name(name):
    """Display a person as initials + surname, e.g. Patrick Loui Canda -> PLC Canda."""
    if not name:
        return ""
    text = " ".join(str(name).strip().split())
    if not text or text.upper() == "SYSTEM":
        return ""
    parts = text.split(" ")
    if len(parts) == 1:
        return parts[0]
    surname = parts[-1]
    initials = "".join(part[0].upper() for part in parts[:-1] if part)
    return f"{initials} {surname}".strip()




def _monthly_result_mapping(row):
    """Normalize checklist result rows so monthly export works with dict or tuple cursors.

    Normal application queries use DictCursor, but some deployments/legacy database
    connections can return tuples.  The monthly exporter must never call .get() on a
    tuple, because that causes the History-page export to fail.
    """
    if hasattr(row, "get"):
        return row
    if isinstance(row, (tuple, list)):
        # SELECT r.*, ci.description, ci.seq, ci.frequency
        keys = ["id", "session_id", "item_id", "checked", "remarks",
                "description", "seq", "frequency"]
        return dict(zip(keys, row))
    return {}


def _parse_session_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except Exception:
        return None


class _MonthlyMark(Flowable):
    """Draw a true circle for YES or an X for NO inside a monthly grid cell."""
    def __init__(self, checked, size=4.2*mm):
        Flowable.__init__(self)
        self.checked = checked in (1, True, "1", "YES", "Yes", "yes", "Y", "y")
        self.size = size
        self.width = size
        self.height = size
    def draw(self):
        c = self.canv
        c.saveState()
        c.setStrokeColor(colors.HexColor(BRAND_BLUE))
        c.setFillColor(colors.HexColor(BRAND_BLUE))
        c.setLineWidth(0.75)
        if self.checked:
            c.circle(self.size/2, self.size/2, self.size*0.36, stroke=1, fill=0)
        else:
            c.setLineWidth(0.8)
            c.line(self.size*0.22, self.size*0.22, self.size*0.78, self.size*0.78)
            c.line(self.size*0.78, self.size*0.22, self.size*0.22, self.size*0.78)
        c.restoreState()


def _monthly_marker(checked):
    return _MonthlyMark(checked) if checked is not None else ""


class _VerticalText(Flowable):
    """Compact vertical text for the monthly inspector/confirmation rows."""
    def __init__(self, text, width=6.55*mm, height=25*mm, font_size=5.4):
        Flowable.__init__(self)
        self.text = str(text or "")
        self.width = width
        self.height = height
        self.font_size = font_size
    def draw(self):
        if not self.text:
            return
        c = self.canv
        c.saveState()
        c.setFillColor(colors.HexColor(TEXT_DARK))
        c.setFont("Helvetica", self.font_size)
        # Rotate so the name reads bottom-to-top and stays inside the narrow day cell.
        c.translate(self.width/2, 2)
        c.rotate(90)
        c.drawCentredString(self.height/2, -self.font_size/3, self.text)
        c.restoreState()


def _monthly_checklist_table(item_map, sessions_by_day, day_meta, year, month, body):
    """Landscape monthly checklist grid: items/frequency on left, days 1-31 on right."""
    day_count = calendar.monthrange(year, month)[1]
    headers = ["No.", "Daily Check Items", "Frequency"] + [str(d) for d in range(1, day_count + 1)]
    data = [headers]
    ordered_items = sorted(item_map.values(), key=lambda r: (int(r.get("seq") or 0), int(r.get("id") or 0)))

    for idx, item in enumerate(ordered_items, 1):
        row = [
            str(idx),
            Paragraph(_esc(item.get("description") or ""), body),
            Paragraph(_esc(str(item.get("frequency") or "daily").title()), body),
        ]
        for day in range(1, day_count + 1):
            session_items = sessions_by_day.get(day, {})
            result = session_items.get(item.get("id"))
            if result is None:
                # Match by sequence for older/historical snapshots where item IDs may differ.
                result = session_items.get(("seq", item.get("seq")))
            row.append(_monthly_marker(result.get("checked")) if result is not None else "")
        data.append(row)

    # Standing identification rows: the technician/engineer can differ by day,
    # so each date cell carries the actual person for that day's submission.
    inspector_row = ["", Paragraph("Inspected by", body), ""]
    confirmer_row = ["", Paragraph("Confirmed by", body), ""]
    for day in range(1, day_count + 1):
        dm = day_meta.get(day) or {}
        inspector = _display_person_name(dm.get("technician") or dm.get("submitted_by"))
        confirmer = _display_person_name(dm.get("engineer") or dm.get("confirmed_by"))
        inspector_row.append(_VerticalText(inspector) if inspector else "")
        confirmer_row.append(_VerticalText(confirmer) if confirmer else "")
    data.append(inspector_row)
    data.append(confirmer_row)

    if len(data) == 1:
        data.append(["", Paragraph("No checklist items recorded for this month.", body), ""] + [""] * day_count)

    # A4 landscape with compact 31-day grid. Left columns stay readable.
    widths = [7*mm, 56*mm, 20*mm] + [6.55*mm] * day_count
    row_heights = [7*mm] + [None] * max(0, len(data) - 3) + [25*mm, 25*mm]
    t = Table(data, colWidths=widths, rowHeights=row_heights, repeatRows=1)
    styles = [
        ("GRID", (0,0), (-1,-1), 0.45, colors.black),
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor(BRAND_BLUE)),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,0), 5.2),
        ("FONTSIZE", (0,1), (-1,-1), 6.2),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("ALIGN", (0,0), (0,-1), "CENTER"),
        ("ALIGN", (2,0), (-1,-1), "CENTER"),
        ("LEFTPADDING", (0,0), (-1,-1), 1.2),
        ("RIGHTPADDING", (0,0), (-1,-1), 1.2),
        ("TOPPADDING", (0,0), (-1,-1), 1.7),
        ("BOTTOMPADDING", (0,0), (-1,-1), 1.7),
        ("FONTNAME", (1,-2), (1,-1), "Helvetica-Bold"),
        ("BACKGROUND", (0,-2), (2,-1), colors.HexColor(PANEL_LIGHT)),
        ("VALIGN", (0,-2), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,-2), (-1,-1), 1),
        ("BOTTOMPADDING", (0,-2), (-1,-1), 1),
    ]
    for r in range(1, len(data)):
        if r % 2 == 0:
            styles.append(("BACKGROUND", (0,r), (-1,r), colors.HexColor(PANEL_LIGHT)))
    t.setStyle(TableStyle(styles))
    return t


def generate_monthly_checklist_pdf(sessions_with_results):
    """Generate one landscape monthly checklist sheet per physical machine and month.

    Each machine instance is identified by assignment/machine code/no., so identical
    machine names remain independent. A circle marks YES and X marks NO on the actual
    session date; days without a submission remain blank.
    """
    groups = {}
    for entry in sessions_with_results or []:
        if isinstance(entry, tuple) and len(entry) == 2:
            s, results = entry
        else:
            s, results = entry, []
        s = s or {}
        if not hasattr(s, "get"):
            # Legacy tuple-session fallback: the standard DB SELECT order is used.
            skeys = ["id", "machine_id", "technician", "created_at", "status",
                     "engineer", "engineer_comment", "confirmed_at", "manager",
                     "manager_comment", "manager_approved_at", "document_no",
                     "document_revision", "document_revision_id", "assignment_id",
                     "machine_no", "machine_code", "machine_name", "machine_no",
                     "area_name", "line_name"]
            s = dict(zip(skeys, s)) if isinstance(s, (tuple, list)) else {}
        results = [_monthly_result_mapping(r) for r in (results or [])]
        d = _parse_session_date(s.get("created_at"))
        if not d:
            continue
        key = (
            s.get("assignment_id") or s.get("machine_code") or s.get("machine_no") or s.get("machine_id"),
            d.year, d.month,
        )
        g = groups.setdefault(key, {"sessions": {}, "items": {}, "meta": s, "day_created": {}, "day_meta": {}})
        # If multiple submissions exist on one day, retain the latest submission.
        day = d.day
        current_created = g["day_created"].get(day)
        incoming_created = s.get("created_at")
        replace_day = day not in g["sessions"] or current_created is None or (incoming_created and incoming_created > current_created)
        if replace_day:
            g["sessions"][day] = {}
            g["day_created"][day] = incoming_created
            g["day_meta"][day] = s
        for r in results:
            r = _monthly_result_mapping(r)
            rid = r.get("item_id")
            g["items"][rid] = r
            if replace_day:
                g["sessions"][day][rid] = r
                # Sequence fallback for migrated/historical data.
                if r.get("seq") is not None:
                    g["sessions"][day][("seq", r.get("seq"))] = r

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4), topMargin=17*mm, bottomMargin=12*mm,
        leftMargin=5*mm, rightMargin=5*mm,
        title="Daily Machine Maintenance Checklist — Monthly Checklist Record"
    )
    styles = getSampleStyleSheet()
    body = ParagraphStyle("monthlybody", parent=styles["BodyText"], fontName="Helvetica",
                          fontSize=6.2, leading=7.1, textColor=colors.HexColor(TEXT_DARK))
    small = ParagraphStyle("monthlysmall", parent=body, fontSize=6.5, leading=7.5)
    title = ParagraphStyle("monthlytitle", parent=styles["Title"], fontName="Helvetica-Bold",
                           fontSize=13, leading=14, alignment=1, textColor=TEXT_DARK, spaceAfter=2)
    label = ParagraphStyle("monthlylabel", parent=body, fontName="Helvetica-Bold", fontSize=7.2, leading=8)

    for idx, g in enumerate(groups.values()):
        s = g["meta"] or {}
        # Build a stable, human-readable item definition map.
        item_map = {}
        for r in g["items"].values():
            iid = r.get("item_id")
            if iid is not None:
                item_map[iid] = r
        # Include every item from each result set, not only the last result per day.
        for day_rows in g["sessions"].values():
            for key, r in day_rows.items():
                if isinstance(key, tuple):
                    continue
                r = _monthly_result_mapping(r)
                if r:
                    item_map[key] = r
        first_day = next(iter(g["sessions"].keys()), 1)
        year = _parse_session_date(s.get("created_at"))
        if not year:
            year = date.today()
        month_name = calendar.month_name[year.month]

        story_title = f"DAILY MACHINE MAINTENANCE CHECKLIST — MONTHLY RECORD ({month_name.upper()} {year.year})"
        story = [Paragraph(_esc(story_title), title)]
        meta = [
            [Paragraph("Machine", label), _p(s.get("machine_name", ""), small),
             Paragraph("Machine No.", label), _p(s.get("machine_no") or "", small),
             Paragraph("Document No.", label), _p(s.get("document_no", ""), small)],
            [Paragraph("Area", label), _p(s.get("area_name", ""), small),
             Paragraph("Line", label), _p(s.get("line_name", ""), small),
             Paragraph("Revision No.", label), _p(s.get("document_revision") or s.get("revision_no") or "", small)],
        ]
        mt = Table(meta, colWidths=[18*mm, 68*mm, 22*mm, 35*mm, 24*mm, 35*mm], rowHeights=[7*mm, 7*mm])
        mt.setStyle(TableStyle([
            ("GRID", (0,0), (-1,-1), 0.55, colors.black),
            ("BACKGROUND", (0,0), (0,-1), colors.HexColor(PANEL_LIGHT)),
            ("BACKGROUND", (2,0), (2,-1), colors.HexColor(PANEL_LIGHT)),
            ("BACKGROUND", (4,0), (4,-1), colors.HexColor(PANEL_LIGHT)),
            ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
            ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ]))
        story += [mt, Spacer(1, 2*mm), _monthly_checklist_table(item_map, g["sessions"], g.get("day_meta", {}), year.year, year.month, body)]
        # The monthly table already contains the per-day standing Inspected by and
        # Confirmed by rows. Do NOT append the old one-line footer; it can overflow
        # onto a second page and duplicate the personnel information.
        doc_story = story
        # Build page-by-page using a temporary list.
        if idx == 0:
            all_story = doc_story
        else:
            all_story += [PageBreak()] + doc_story

    if not groups:
        all_story = [Paragraph("No checklist records found for the selected period.", title)]
    doc.build(all_story, onFirstPage=lambda c,d: _header_footer(c,d,"Daily Machine Maintenance Checklist"),
              onLaterPages=lambda c,d: _header_footer(c,d,"Daily Machine Maintenance Checklist"))
    return buf.getvalue()

def generate_checklist_pdf(sessions_with_results):
    """Checklist record export matching the supplied legacy checklist-record PDF."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, topMargin=24*mm, bottomMargin=12*mm,
        leftMargin=15*mm, rightMargin=15*mm,
        title="Daily Machine Maintenance Checklist — Checklist Record"
    )
    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "recordbody", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=7.5, leading=9, textColor=colors.HexColor(TEXT_DARK)
    )
    label = ParagraphStyle(
        "recordlabel", parent=body, fontName="Helvetica-Bold",
        fontSize=7.5, leading=9, textColor=TEXT_DARK
    )
    title = ParagraphStyle(
        "recordtitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=14, leading=16, alignment=1, textColor=TEXT_DARK,
        spaceAfter=6
    )
    footer_style = ParagraphStyle(
        "recordfooter", parent=body, fontName="Helvetica-Bold", fontSize=8,
        leading=10, textColor=TEXT_DARK
    )
    story = []

    for idx, entry in enumerate(sessions_with_results or []):
        if isinstance(entry, tuple) and len(entry) == 2:
            s, result_rows = entry
        else:
            s, result_rows = entry, []
        s = s or {}
        result_rows = result_rows or []

        story.append(Paragraph("CHECKLIST RECORD", title))
        meta = {
            "machine_name": s.get("machine_name", ""),
            "machine_no": s.get("machine_no") or "",
            "area_name": s.get("area_name", ""),
            "line_name": s.get("line_name", ""),
            "document_no": s.get("document_no", ""),
            "revision_no": s.get("document_revision", "") or s.get("revision_no", ""),
        }
        story += [_record_meta_table(meta, body, label), Spacer(1, 3*mm)]
        story.append(_record_checklist_table(result_rows, body))
        story.append(Spacer(1, 5*mm))

        submitted_by = _display_person_name(s.get("technician") or s.get("submitted_by") or "")
        created_at = s.get("created_at") or ""
        engineer = _display_person_name(s.get("engineer") or s.get("confirmed_by") or "")
        confirmed_at = s.get("confirmed_at") or "-"
        status = s.get("status") or s.get("record_status") or "CONFIRMED"
        story.append(Paragraph(
            f"<b>Submitted by:</b> {_esc(submitted_by)} at {_esc(created_at)}", footer_style
        ))
        if engineer:
            story.append(Paragraph(
                f"<b>Engineer:</b> {_esc(engineer)} at {_esc(confirmed_at)}", footer_style
            ))
        story.append(Paragraph(f"<b>Record status:</b> {_esc(status)}", footer_style))

        if idx < len(sessions_with_results or []) - 1:
            story.append(PageBreak())

    doc.build(story, onFirstPage=_header_footer, onLaterPages=_header_footer)
    return buf.getvalue()
