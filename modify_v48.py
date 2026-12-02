from pathlib import Path
p=Path('/mnt/data/v48work/pdf_report.py')
s=p.read_text(encoding='utf-8')
# Add imports
s=s.replace('import os\n', 'import os\nimport calendar\nfrom datetime import date, datetime\n')
# Insert helpers/function before generate_checklist_pdf
marker='\ndef generate_checklist_pdf(sessions_with_results):\n'
new=r'''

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


def _monthly_marker(checked):
    """Return the legacy monthly-grid mark: circle for YES, X for NO."""
    return "○" if checked in (1, True, "1", "YES", "Yes", "yes", "Y", "y") else "X"


def _monthly_checklist_table(item_map, sessions_by_day, year, month, body):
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

    if len(data) == 1:
        data.append(["", Paragraph("No checklist items recorded for this month.", body), ""] + [""] * day_count)

    # A4 landscape with compact 31-day grid. Left columns stay readable.
    widths = [7*mm, 56*mm, 20*mm] + [6.85*mm] * day_count
    t = Table(data, colWidths=widths, repeatRows=1)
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
        results = results or []
        d = _parse_session_date(s.get("created_at"))
        if not d:
            continue
        key = (
            s.get("assignment_id") or s.get("machine_code") or s.get("machine_no") or s.get("machine_id"),
            d.year, d.month,
        )
        g = groups.setdefault(key, {"sessions": {}, "items": {}, "meta": s})
        # If multiple submissions exist on one day, latest in the supplied records wins.
        day = d.day
        g["sessions"].setdefault(day, {})
        for r in results:
            rid = r.get("item_id")
            g["items"][rid] = r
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
        story += [mt, Spacer(1, 2*mm), _monthly_checklist_table(item_map, g["sessions"], year.year, year.month, body)]
        story.append(Spacer(1, 3*mm))

        techs = []
        engineers = []
        for entry2 in sessions_with_results or []:
            ss = entry2[0] if isinstance(entry2, tuple) and len(entry2) == 2 else entry2
            dd = _parse_session_date((ss or {}).get("created_at"))
            if dd and dd.year == year.year and dd.month == year.month:
                same_key = ((ss or {}).get("assignment_id") or (ss or {}).get("machine_code") or (ss or {}).get("machine_no") or (ss or {}).get("machine_id"))
                group_key = (same_key, year.year, year.month)
                # Match this machine/month group.
                current_key = next((k for k,v in groups.items() if v is g), None)
                if group_key == current_key:
                    tn = _display_person_name((ss or {}).get("technician") or (ss or {}).get("submitted_by"))
                    en = _display_person_name((ss or {}).get("engineer"))
                    if tn and tn not in techs: techs.append(tn)
                    if en and en not in engineers: engineers.append(en)

        footer = Table([
            [Paragraph("Inspected by:", label), Paragraph(_esc(", ".join(techs)), small),
             Paragraph("Confirmed by:", label), Paragraph(_esc(", ".join(engineers)), small)]
        ], colWidths=[28*mm, 100*mm, 28*mm, 100*mm], rowHeights=[9*mm])
        footer.setStyle(TableStyle([
            ("GRID", (0,0), (-1,-1), 0.55, colors.black),
            ("BACKGROUND", (0,0), (0,0), colors.HexColor(PANEL_LIGHT)),
            ("BACKGROUND", (2,0), (2,0), colors.HexColor(PANEL_LIGHT)),
            ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
            ("LEFTPADDING", (0,0), (-1,-1), 2), ("RIGHTPADDING", (0,0), (-1,-1), 2),
        ]))
        story.append(footer)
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
'''
if marker not in s: raise SystemExit('marker missing')
s=s.replace(marker,new+marker)
p.write_text(s,encoding='utf-8')
