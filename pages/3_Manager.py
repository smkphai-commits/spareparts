from datetime import date
import streamlit as st
import db
import auth
import branding


branding.inject_css()
branding.show_header("Manager Dashboard")

user = auth.require_role("manager", "admin")
manager = user["full_name"]

st.caption(f"Viewing as {manager} — daily summary of checksheets, with optional comments. "
           "This is an oversight view; it doesn't gate Engineer confirmation.")

areas = db.get_areas()

col1, col2 = st.columns(2)
with col1:
    selected_date = st.date_input("Date", value=date.today())

if not user.get("area_id"):
    # Managers are now unrestricted by default (same as Admin) — an old Manager account
    # that still has an Area assigned falls into the locked branch below instead.
    area_names = {a["name"]: a["id"] for a in areas}
    if not area_names:
        st.warning("No areas set up yet.")
        st.stop()
    with col2:
        area_choice = st.selectbox("Area", list(area_names.keys()))
        area_id = area_names[area_choice]
else:
    matching = [a for a in areas if a["id"] == user["area_id"]]
    area_choice = matching[0]["name"] if matching else "Unknown"
    area_id = user["area_id"]
    with col2:
        st.text_input("Area", value=area_choice, disabled=True)

date_str = selected_date.isoformat()

# ---- Summary metrics for the selected day/area ----
sessions_today = db.get_history(area_id=area_id, date_from=date_str, date_to=date_str)
total = len(sessions_today)
confirmed = sum(1 for s in sessions_today if s["status"] == "confirmed")
pending = sum(1 for s in sessions_today if s["status"] == "pending")
rejected = sum(1 for s in sessions_today if s["status"] == "rejected")

st.divider()
m1, m2, m3, m4 = st.columns(4)
m1.metric("Total Submitted", total)
m2.metric("✅ Confirmed", confirmed)
m3.metric("🟡 Pending Review", pending)
m4.metric("🔴 Rejected", rejected)
st.divider()

# ---- Per-machine breakdown, based on which lines were active that day ----
active_line_ids = set(db.get_active_lines(date_str))
all_lines_in_area = db.get_lines(area_id)
active_lines_here = [l for l in all_lines_in_area if l["id"] in active_line_ids]

if not active_lines_here:
    st.info(f"No lines were marked active for **{area_choice}** on {selected_date.strftime('%B %d, %Y')}.")
else:
    status_map = {"pending": "🟡 Pending Engineer Review", "confirmed": "✅ Confirmed", "rejected": "🔴 Rejected"}
    freq_label = {"daily": "", "weekly": " 🔵 *(weekly)*", "monthly": " 🟣 *(monthly)*"}

    for line in active_lines_here:
        machines = db.get_machines(line["id"])
        if not machines:
            continue
        st.markdown(f"### {line['name']}")

        for m in machines:
            session = db.get_latest_session_for_machine(m["id"], date_str)
            status_label = status_map.get(session["status"], session["status"]) if session else "⬜ Not checked"

            with st.expander(f"**{m['name']}** — {status_label}"):
                if not session:
                    st.info("No checklist was submitted for this machine on this date.")
                    continue

                detail, results = db.get_session_detail(session["id"])
                total_items = len(results)
                checked_count = sum(1 for r in results if r["checked"])
                st.write(f"**{checked_count}/{total_items} items checked** — submitted by "
                         f"**{detail['technician']}** at {detail['created_at']}")

                if detail["engineer"]:
                    st.caption(f"Engineer: {detail['engineer']} at {detail['confirmed_at'] or '—'}"
                               + (f" — {detail['engineer_comment']}" if detail["engineer_comment"] else ""))

                for r in results:
                    icon = "✅" if r["checked"] else "❌"
                    line_text = f"{icon} {r['description']}" + freq_label.get(r.get("frequency"), "")
                    if r["remarks"]:
                        line_text += f"  —  *{r['remarks']}*"
                    st.markdown(line_text)

                st.divider()
                existing_comment = detail.get("manager_comment") or ""
                new_comment = st.text_area("Manager comment (optional)", value=existing_comment,
                                            key=f"mgr_comment_{session['id']}")
                if st.button("💾 Save Comment", key=f"save_comment_{session['id']}", type='primary'):
                    db.add_manager_comment(session["id"], manager, new_comment)
                    db.log_audit(user, "manager_comment", "session", session["id"],
                                 f"Comment on '{m['name']}' ({detail['status']})" + (f": {new_comment}" if new_comment else ""))
                    st.success("Comment saved.")
                    st.rerun()

                if detail.get("manager") and detail.get("manager_approved_at"):
                    st.caption(f"Last commented by {detail['manager']} at {detail['manager_approved_at']}")
