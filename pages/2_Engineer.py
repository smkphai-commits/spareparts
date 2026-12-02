import streamlit as st
import db
import auth
import branding


branding.inject_css()
branding.show_header("Engineer — Checklist Review")

user = auth.require_role("engineer", "admin")
engineer = user["full_name"]

st.caption(f"Reviewing as {engineer}")
st.info("Confirming here is the final review step. Managers can view a daily summary and leave comments, but don't gate approval.")

areas = db.get_areas()

col1, col2, col3 = st.columns(3)
with col1:
    status_filter = st.selectbox("Status", ["pending", "confirmed", "rejected", "all"], index=0)

if user["role"] == "admin":
    area_names = {"All areas": None}
    area_names.update({a["name"]: a["id"] for a in areas})
    with col2:
        area_choice = st.selectbox("Area", list(area_names.keys()))
        area_id = area_names[area_choice]
else:
    if not user.get("area_id"):
        st.error("Your account isn't assigned to an Area yet. Ask your Admin to set this on your account.")
        st.stop()
    matching = [a for a in areas if a["id"] == user["area_id"]]
    area_choice = matching[0]["name"] if matching else "Unknown"
    area_id = user["area_id"]
    with col2:
        st.text_input("Area", value=area_choice, disabled=True)

line_names = {"All lines": None}
if area_id:
    for l in db.get_lines(area_id):
        line_names[l["name"]] = l["id"]
with col3:
    line_choice = st.selectbox("Line", list(line_names.keys()))
    line_id = line_names[line_choice]

status = None if status_filter == "all" else status_filter
sessions = db.get_sessions(status=status, area_id=area_id, line_id=line_id)

st.divider()

if not sessions:
    st.info("No checklist submissions match this filter.")
else:
    st.caption(f"{len(sessions)} submission(s) found.")
    status_emoji_map = {"pending": "🟡", "confirmed": "✅", "rejected": "🔴"}
    for s in sessions:
        status_emoji = status_emoji_map.get(s["status"], "")
        header = f"{status_emoji} **{s['machine_name']}** — Machine No. **{s.get('machine_no') or '—'}** — {s['area_name']} / {s['line_name']} — by {s['technician']} at {s['created_at']}"
        with st.expander(header):
            session_detail, results = db.get_session_detail(s["id"])
            total = len(results)
            checked_count = sum(1 for r in results if r["checked"])
            st.write(f"**Machine No.: {session_detail.get('machine_no') or '—'}**  |  **{checked_count}/{total} items checked**")

            freq_label = {"daily": "", "weekly": " 🔵 *(weekly)*", "monthly": " 🟣 *(monthly)*"}
            for r in results:
                icon = "✅" if r["checked"] else "❌"
                line_text = f"{icon} {r['description']}" + freq_label.get(r.get("frequency"), "")
                if r["remarks"]:
                    line_text += f"  —  *{r['remarks']}*"
                st.markdown(line_text)

            if s["status"] == "pending":
                comment = st.text_area("Comment (optional)", key=f"comment_{s['id']}")
                c1, c2 = st.columns(2)
                with c1:
                    if st.button("✅ Confirm", key=f"confirm_{s['id']}", width='stretch', type='primary'):
                        db.update_session_status(s["id"], "confirmed", engineer, comment)
                        db.log_audit(user, "confirm_checklist", "session", s["id"],
                                     f"Confirmed '{s['machine_name']}' submission" + (f" — {comment}" if comment else ""))
                        st.success("Confirmed.")
                        st.rerun()
                with c2:
                    if st.button("🔴 Reject", key=f"reject_{s['id']}", width='stretch'):
                        db.update_session_status(s["id"], "rejected", engineer, comment)
                        db.log_audit(user, "reject_checklist", "session", s["id"],
                                     f"Rejected '{s['machine_name']}' submission" + (f" — {comment}" if comment else ""))
                        st.warning("Rejected — technician will need to recheck.")
                        st.rerun()
            else:
                if s["engineer"]:
                    st.info(f"Engineer: **{s['engineer']}** at {s['confirmed_at'] or '—'}"
                            + (f"\n\nComment: {s['engineer_comment']}" if s["engineer_comment"] else ""))
                if s["manager"]:
                    st.info(f"Manager's comment from **{s['manager']}** at {s['manager_approved_at'] or '—'}"
                            + (f": {s['manager_comment']}" if s["manager_comment"] else ""))
