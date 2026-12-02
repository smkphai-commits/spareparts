from datetime import date, timedelta
import io
import csv
import streamlit as st
import db
import auth
import pdf_report
import branding


branding.inject_css()
branding.show_header("Checklist History")

user = auth.require_role("engineer", "manager", "admin")

st.caption("Browse and export all past checklist submissions, regardless of status.")

areas = db.get_areas(include_archived=True)

col1, col2, col3, col4, col5 = st.columns(5)

if not user.get("area_id"):
    # Unrestricted account (Admin, or a Manager without a fixed Area) — full picker
    area_names = {"All areas": None}
    area_names.update({a["name"] + (" (archived)" if not a["active"] else ""): a["id"] for a in areas})
    with col1:
        area_choice = st.selectbox("Area", list(area_names.keys()))
        area_id = area_names[area_choice]
else:
    matching = [a for a in areas if a["id"] == user["area_id"]]
    area_choice = matching[0]["name"] if matching else "Unknown"
    area_id = user["area_id"]
    with col1:
        st.text_input("Area", value=area_choice, disabled=True)

line_names = {"All lines": None}
if area_id:
    for l in db.get_lines(area_id, include_archived=True):
        line_names[l["name"] + (" (archived)" if not l["active"] else "")] = l["id"]
with col2:
    line_choice = st.selectbox("Line", list(line_names.keys()))
    line_id = line_names[line_choice]

machine_names = {"All machines": None}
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
with col3:
    machine_choice = st.selectbox("Machine", list(machine_names.keys()))
    machine_id = machine_names[machine_choice]

with col4:
    status_choice = st.selectbox("Status", ["all", "pending", "confirmed", "rejected", "awaiting_manager", "approved", "manager_rejected"])
    status = None if status_choice == "all" else status_choice

with col5:
    date_range = st.date_input("Date range", value=(date.today() - timedelta(days=30), date.today()))

date_from = date_range[0].isoformat() if isinstance(date_range, tuple) and len(date_range) > 0 else None
date_to = date_range[1].isoformat() if isinstance(date_range, tuple) and len(date_range) > 1 else date_from

records = db.get_history(area_id=area_id, line_id=line_id, machine_id=machine_id,
                          status=status, date_from=date_from, date_to=date_to)

st.divider()
st.caption(f"{len(records)} record(s) found.")

if records:
    rows = []
    for s in records:
        rows.append({
            "Date/Time": str(s["created_at"]) if s["created_at"] else "",
            "Area": s["area_name"],
            "Line": s["line_name"],
            "Machine": s["machine_name"],
            "Machine No.": s.get("machine_no") or "",
            "Machine Code": s.get("machine_code") or "",
            "Technician": s["technician"],
            "Status": s["status"],
            "Engineer": s["engineer"] or "",
            "Engineer Confirmed At": str(s["confirmed_at"]) if s["confirmed_at"] else "",
            "Engineer Comment": s["engineer_comment"] or "",
            "Manager": s["manager"] or "",
            "Manager Commented At": str(s["manager_approved_at"]) if s["manager_approved_at"] else "",
            "Manager Comment": s["manager_comment"] or "",
        })
    # Avoid Streamlit's DataFrame frontend bundle on the HTTPS History page.
    # The plain HTML grid prevents stale/mismatched DataFrame.*.css preload
    # errors while retaining the same history information.
    import html

    def _cell(value):
        return html.escape("" if value is None else str(value))

    history_columns = list(rows[0].keys())
    table_head = "".join(f"<th>{_cell(c)}</th>" for c in history_columns)
    table_body = []
    for row in rows:
        cells = "".join(f"<td>{_cell(row.get(c, ''))}</td>" for c in history_columns)
        table_body.append("<tr>" + cells + "</tr>")
    table_html = "".join(table_body)

    st.markdown(
        """
        <div style="overflow-x:auto;width:100%;border:1px solid #d9dee7;border-radius:6px;">
          <table style="width:100%;border-collapse:collapse;font-size:13px;">
            <thead><tr style="background:#f4f7fb;">TABLE_HEAD</tr></thead>
            <tbody>TABLE_BODY</tbody>
          </table>
        </div>
        <style>
          table th, table td {
            border-bottom:1px solid #e1e5eb;
            border-right:1px solid #e1e5eb;
            padding:7px 9px;
            text-align:left;
            vertical-align:top;
            white-space:nowrap;
          }
          table th { font-weight:600; }
          table tbody tr:hover { background:#fafcff; }
        </style>
        """.replace("TABLE_HEAD", table_head).replace("TABLE_BODY", table_html),
        unsafe_allow_html=True,
    )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)

    st.subheader("PDF Export")
    pdf_c1, pdf_c2 = st.columns(2)

    # Daily export: restores the original one-record/one-machine-page format
    # so remarks and the actual checked result remain visible.
    with pdf_c1:
        if st.button("📄 Daily PDF — per machine", use_container_width=True):
            with st.spinner(f"Building daily checklist records for {len(records)} submission(s)..."):
                sessions_with_results = []
                for s in records:
                    detail, item_results = db.get_session_detail(s["id"])
                    sessions_with_results.append((detail, item_results))
                st.session_state["history_daily_pdf_bytes"] = pdf_report.generate_checklist_pdf(sessions_with_results)
            st.session_state["history_pdf_kind"] = "daily"
            st.success("Daily PDF ready — remarks and item-level results are included.")

    # Monthly export: one sheet per physical machine instance/month.
    with pdf_c2:
        if st.button("📊 Monthly PDF — per machine", use_container_width=True):
            with st.spinner(f"Building monthly checklist sheets for {len(records)} record(s)..."):
                sessions_with_results = []
                for s in records:
                    detail, item_results = db.get_session_detail(s["id"])
                    sessions_with_results.append((detail, item_results))
                st.session_state["history_monthly_pdf_bytes"] = pdf_report.generate_monthly_checklist_pdf(sessions_with_results)
            st.session_state["history_pdf_kind"] = "monthly"
            st.success("Monthly PDF ready — daily marks and inspector/confirmation rows are included.")

    if st.session_state.get("history_daily_pdf_bytes"):
        st.download_button(
            "⬇️ Download Daily PDF Report",
            data=st.session_state["history_daily_pdf_bytes"],
            file_name=f"checklist_daily_report_{date.today().isoformat()}.pdf",
            mime="application/pdf",
            key="download_daily_pdf",
        )
    if st.session_state.get("history_monthly_pdf_bytes"):
        st.download_button(
            "⬇️ Download Monthly PDF Report",
            data=st.session_state["history_monthly_pdf_bytes"],
            file_name=f"checklist_monthly_report_{date.today().isoformat()}.pdf",
            mime="application/pdf",
            key="download_monthly_pdf",
        )

    st.divider()
    branding.accent_heading("Drill into a record")
    options = {f"{s['created_at']} — {s['machine_name']} — Machine No. {s.get('machine_no') or '—'} ({s['status']})": s["id"] for s in records}
    pick = st.selectbox("Select a submission to see item-level detail", list(options.keys()))
    if pick:
        detail, results = db.get_session_detail(options[pick])
        st.write(f"**{detail['machine_name']}** — **Machine No. {detail.get('machine_no') or '—'}** — {detail['area_name']} / {detail['line_name']} — by {detail['technician']}")
        freq_label = {"daily": "", "weekly": " 🔵 *(weekly)*", "monthly": " 🟣 *(monthly)*"}
        for r in results:
            icon = "✅" if r["checked"] else "❌"
            line_text = f"{icon} {r['description']}" + freq_label.get(r.get("frequency"), "")
            if r["remarks"]:
                line_text += f"  —  *{r['remarks']}*"
            st.markdown(line_text)
else:
    st.info("No records match this filter.")
