from datetime import date
import cv2
import numpy as np
import streamlit as st
import db
import auth
import branding
from qr_utils import parse_machine_code_payload

# st.camera_input has no setting for which camera (front/back) opens by
# default — that choice is made entirely by the browser/device, which is why
# behavior differs between phones/tablets (some show a switch-camera icon,
# some don't, and some default to the front camera). To force the rear
# camera on by default (and get a switch button when more than one camera is
# available), we use the small `streamlit-back-camera-input` component
# instead. If it isn't installed, we fall back to the normal camera_input so
# the page still works.
try:
    from streamlit_back_camera_input import back_camera_input
    _HAS_BACK_CAMERA = True
except ImportError:
    _HAS_BACK_CAMERA = False

@st.cache_resource
def get_qr_detector():
    return cv2.QRCodeDetector()

qr_detector = get_qr_detector()


branding.inject_css()
branding.show_header("Technician — QR Machine Checklist")

user = auth.require_role("technician", "engineer", "admin")
technician = user["full_name"]
today_str = date.today().isoformat()

# ---- Area is determined from the user account; no active-line selection is required ----
areas = db.get_areas()
if not areas:
    st.warning("No areas set up yet. Ask your Admin to add Areas/Lines/Machines first.")
    st.stop()

if user["role"] == "admin":
    area_names = {a["name"]: a["id"] for a in areas}
    area_choice = st.selectbox("Area", list(area_names.keys()), key="qr_admin_area")
    area_id = area_names[area_choice]
else:
    if not user.get("area_id"):
        st.error("Your account isn't assigned to an Area yet. Ask your Admin to set this on your account.")
        st.stop()
    matching = [a for a in areas if a["id"] == user["area_id"]]
    if not matching:
        st.error("Your assigned Area no longer exists. Ask your Admin to fix your account.")
        st.stop()
    area_choice = matching[0]["name"]
    area_id = user["area_id"]

branding.accent_heading(f"Area: {area_choice}")
st.caption(f"Technician: {technician}  •  Date: {today_str}")

# ---- Daily line summary ----
branding.accent_heading("📊 Today's Line Checklist Status")
summary = db.get_line_check_summary(area_id, today_str)
unchecked = db.get_unchecked_machines_by_line(area_id, today_str)
by_line = {}
for row in unchecked:
    by_line.setdefault(row["line_id"], []).append(row)

if summary:
    for row in summary:
        total = int(row.get("total_machines") or 0)
        checked = int(row.get("checked_machines") or 0)
        remaining = max(total - checked, 0)
        pct = int(round((checked / total) * 100)) if total else 0
        status = "✅ Complete" if remaining == 0 and total else ("🟡 In progress" if checked else "🔴 Not started")
        with st.expander(f"{row['line_name']} — {checked}/{total} checked • {status}", expanded=(remaining > 0)):
            c1,c2,c3 = st.columns(3)
            c1.metric("Checked", checked)
            c2.metric("Not yet checked", remaining)
            c3.metric("Completion", f"{pct}%")
            if remaining:
                st.markdown("**Machines not yet checked today:**")
                for m in by_line.get(row["line_id"], []):
                    st.write(f"• {m['machine_name']} — Machine No. **{m.get('machine_no') or 'Not assigned'}**")
            else:
                st.success("All active machines on this line have a checklist submission today.")
else:
    st.info("No active lines/machines are configured for this area yet.")

st.divider()

# ---- QR scanner ----
branding.accent_heading("📷 Scan Machine QR Code")
st.write("Scan the QR label attached to the machine. The QR uses the machine's unique Machine Code; the current checklist revision opens automatically.")

if _HAS_BACK_CAMERA:
    st.caption("Tap the video preview to capture (opens on the rear camera by default).")
    camera = back_camera_input(key="machine_qr_camera")
else:
    st.warning(
        "Optional dependency `streamlit-back-camera-input` is not installed, "
        "so the camera may open on the front lens by default on some devices. "
        "Run `pip install streamlit-back-camera-input` and restart the app to fix this.",
        icon="⚠️",
    )
    camera = st.camera_input("Point the camera at the machine QR code", key="machine_qr_camera")

machine_id = None
document_no = None
machine_code = None
if camera is not None:
    try:
        if hasattr(camera, "getvalue"):
            # st.camera_input (and file-like objects) — raw image bytes
            image = cv2.imdecode(np.frombuffer(camera.getvalue(), np.uint8), cv2.IMREAD_COLOR)
        else:
            # back_camera_input returns a PIL Image
            rgb_array = np.array(camera.convert("RGB"))
            image = cv2.cvtColor(rgb_array, cv2.COLOR_RGB2BGR)
        # Resize the uploaded camera frame before QR decoding. This reduces WSS payload/CPU
        # cost on HTTPS without changing the stored checklist data.
        h, w = image.shape[:2]
        max_side = 1280
        if max(h, w) > max_side:
            scale = max_side / float(max(h, w))
            image = cv2.resize(image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        value, points, _ = qr_detector.detectAndDecode(image)
        machine_code = parse_machine_code_payload(value)
        if not machine_code:
            st.error("QR code detected, but it is not a valid SMK Machine Code QR code.")
    except Exception as exc:
        st.error(f"Unable to read the QR image: {exc}")

# Optional desktop fallback for already-captured QR images
with st.expander("Use an existing QR image instead", expanded=False):
    uploaded = st.file_uploader("Upload QR image", type=["png", "jpg", "jpeg"], key="qr_upload")
    if uploaded is not None and machine_id is None:
        try:
            image = cv2.imdecode(np.frombuffer(uploaded.getvalue(), np.uint8), cv2.IMREAD_COLOR)
            value, points, _ = qr_detector.detectAndDecode(image)
            machine_code = parse_machine_code_payload(value)
            if not machine_code:
                st.error("The uploaded image does not contain a valid SMK Document No. QR code.")
        except Exception as exc:
            st.error(f"Unable to read the QR image: {exc}")

if machine_code:
    machine = db.get_machine_by_code(machine_code)
    if not machine:
        st.error(f"Machine Code '{machine_code}' is not registered. Please ask Admin to verify the QR code.")
        st.stop()
    if not machine.get("active"):
        st.error(f"Machine Code '{machine_code}' belongs to an inactive/archived machine. Please ask Admin to reactivate it.")
        st.stop()
    if machine.get("line_active") is not None and not machine.get("line_active"):
        st.error(f"Machine Code '{machine_code}' belongs to an inactive line '{machine.get('line_name')}'. Please ask Admin to reactivate the line.")
        st.stop()
    if machine.get("area_active") is not None and not machine.get("area_active"):
        st.error(f"Machine Code '{machine_code}' belongs to an inactive area '{machine.get('area_name')}'. Please ask Admin to reactivate the area.")
        st.stop()
    machine_id = machine["id"]
    machine_area_id = machine.get("area_id")
    if machine_area_id is None:
        st.error("This QR is linked to a machine whose line has no valid Area assignment. Please ask Admin to verify the machine's Area/Line setup.")
        st.stop()
    if machine_area_id != area_id:
        st.error(f"This QR belongs to area '{machine.get('area_name')}', not your assigned area '{area_choice}'.")
        st.stop()

    st.success(f"Machine identified: **{machine['name']}** — Machine No. **{machine.get('machine_no') or 'Not assigned'}**  |  Line: **{machine.get('line_name') or '—'}**  |  Doc No. **{machine.get('document_no')}**  |  Rev. **{machine.get('current_revision_no')}**")
    session = db.get_latest_session_for_assignment(machine.get('assignment_id'), today_str) if machine.get('assignment_id') else db.get_latest_session_for_machine(machine_id, today_str)
    if session:
        status_map = {"pending":"🟡 Submitted — awaiting engineer", "confirmed":"✅ Confirmed", "rejected":"🔴 Rejected — needs recheck"}
        st.info(f"Today's latest submission: {status_map.get(session['status'], session['status'])} at {session['created_at']}")

    due_items = db.get_due_checklist_items(machine_id, date.today())
    if not due_items:
        st.warning("No checklist items are due for this machine today.")
    else:
        with st.form(key=f"qr_form_{machine_id}"):
            responses = {}
            for item in due_items:
                freq_badge = {"daily":"", "weekly":" 🔵 *(weekly)*", "monthly":" 🟣 *(monthly)*"}.get(item["frequency"], "")
                checked = st.checkbox(item["description"] + freq_badge, key=f"qr_chk_{machine_id}_{item['id']}")
                remarks = st.text_input("Remarks (optional)", key=f"qr_rmk_{machine_id}_{item['id']}", label_visibility="collapsed", placeholder="Remarks (optional)")
                responses[item["id"]] = {"item_id": item["id"], "checked": checked, "remarks": remarks}
            submitted = st.form_submit_button("✅ Submit Checklist", width='stretch', type='primary')
            if submitted:
                unchecked_items = [item["description"] for item in due_items if not responses[item["id"]]["checked"]]
                session_id = db.create_session(machine_id, technician, list(responses.values()), assignment_id=machine.get('assignment_id'))
                db.log_audit(user, "submit_checklist_qr", "session", session_id, f"Submitted QR checklist for '{machine['name']}' — {len(due_items)-len(unchecked_items)}/{len(due_items)} checked")
                st.success(f"Checklist submitted for {machine['name']}! Sent to engineer for confirmation.")
                if unchecked_items:
                    st.warning(f"⚠️ {len(unchecked_items)} item(s) left unchecked: " + ", ".join(unchecked_items))
                st.rerun()
