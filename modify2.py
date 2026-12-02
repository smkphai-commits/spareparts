from pathlib import Path
p=Path('/mnt/data/v48work/pdf_report.py')
s=p.read_text(encoding='utf-8')
s=s.replace('from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image, KeepTogether', 'from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image, KeepTogether, Flowable')
old='''def _monthly_marker(checked):
    """Return the legacy monthly-grid mark: circle for YES, X for NO."""
    return "○" if checked in (1, True, "1", "YES", "Yes", "yes", "Y", "y") else "X"
'''
new='''class _MonthlyMark(Flowable):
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
'''
if old not in s: raise SystemExit('marker missing')
s=s.replace(old,new)
p.write_text(s,encoding='utf-8')

p=Path('/mnt/data/v48work/pages/5_📜_History.py')
s=p.read_text(encoding='utf-8')
old='''machine_names = {"All machines": None}
if line_id:
    for m in db.get_machines(line_id, include_archived=True):
        machine_names[m["name"] + (" (archived)" if not m["active"] else "")] = m["id"]
'''
new='''machine_names = {"All machines": None}
if line_id:
    for m in db.get_machines(line_id, include_archived=True):
        # Keep identical machine names as separate selectable physical instances.
        mno = m.get("machine_no") or "—"
        mcode = m.get("code") or ""
        suffix = " (archived)" if not m["active"] else ""
        label = f"{m['name']} — Machine No. {mno}"
        if mcode:
            label += f" [{mcode}]"
        machine_names[label + suffix] = m["id"]
'''
if old not in s: raise SystemExit('machine block missing')
s=s.replace(old,new)
old='''    with c2:
        if st.button("📄 Generate PDF Report (one page per machine)"):
            with st.spinner(f"Building PDF for {len(records)} record(s)..."):
                sessions_with_results = []
                for s in records:
                    detail, item_results = db.get_session_detail(s["id"])
                    sessions_with_results.append((detail, item_results))
                st.session_state["history_pdf_bytes"] = pdf_report.generate_checklist_pdf(sessions_with_results)
            st.success("PDF ready — click below to download.")
'''
new='''    with c2:
        if st.button("📄 Generate Monthly PDF (per machine)"):
            with st.spinner(f"Building monthly checklist sheets for {len(records)} record(s)..."):
                sessions_with_results = []
                for s in records:
                    detail, item_results = db.get_session_detail(s["id"])
                    sessions_with_results.append((detail, item_results))
                st.session_state["history_pdf_bytes"] = pdf_report.generate_monthly_checklist_pdf(sessions_with_results)
            st.success("Monthly PDF ready — one monthly sheet per machine instance.")
'''
if old not in s: raise SystemExit('button block missing')
s=s.replace(old,new)
s=s.replace('file_name=f"checklist_report_{date.today().isoformat()}.pdf"', 'file_name=f"checklist_monthly_report_{date.today().isoformat()}.pdf"')
p.write_text(s,encoding='utf-8')
