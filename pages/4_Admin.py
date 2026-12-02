import io
import csv
import shutil
import subprocess
from datetime import date, datetime, timedelta

import streamlit as st
import db
import auth
import branding
import pdf_report
from qr_utils import machine_code_qr_png, machine_code_payload


branding.inject_css()
branding.show_header("Admin — Manage Structure & Users")

user = auth.require_role("admin")


def _initials_surname(full_name):
    """Display approval names as initials + surname, per the controlled-document form."""
    parts=[p for p in str(full_name or "").strip().split() if p]
    if not parts:
        return ""
    if len(parts)==1:
        return parts[0]
    surname=parts[-1]
    initials="".join(p[0].upper() for p in parts[:-1] if p)
    return f"{initials} {surname}"

tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8, tab9, tab10 = st.tabs(
    ["Areas", "Machines", "Lines", "Checklist Items", "Users", "Audit Log", "Backup", "Document Control", "Data Migration", "Telegram Notifications"]
)

# ============ AREAS ============
with tab1:
    branding.accent_heading("Areas")
    with st.form("add_area"):
        name = st.text_input("New area name")
        if st.form_submit_button("Add Area") and name.strip():
            db.add_area(name.strip())
            db.log_audit(user, "create_area", "area", None, f"Created area '{name.strip()}'")
            st.success(f"Added area '{name}'")
            st.rerun()

    show_archived_a = st.checkbox("Show archived areas", key="show_archived_areas")
    for a in db.get_areas(include_archived=show_archived_a):
        c1, c2, c3 = st.columns([4, 1, 1])
        label = f"- {a['name']}" + (" _(archived)_" if not a["active"] else "")
        c1.write(label)
        with c2.popover("✏️ Edit", key=f"editpop_a_{a['id']}"):
            new_name = st.text_input("Area name", value=a["name"], key=f"edit_area_name_{a['id']}")
            if st.button("Save", key=f"save_area_{a['id']}"):
                if new_name.strip() and new_name.strip() != a["name"]:
                    try:
                        db.update_area(a["id"], new_name.strip())
                        db.log_audit(user, "edit_area", "area", a["id"], f"Renamed '{a['name']}' -> '{new_name.strip()}'")
                        st.success("Updated.")
                        st.rerun()
                    except Exception as e:
                        if "Duplicate entry" in str(e):
                            st.error("An area with that name already exists.")
                        else:
                            st.error(f"Could not update: {e}")
        if a["active"]:
            if c3.button("Archive", key=f"del_a_{a['id']}"):
                db.archive_area(a["id"])
                db.log_audit(user, "archive_area", "area", a["id"], f"Archived area '{a['name']}'")
                st.warning(f"Archived area '{a['name']}'. Its Lines/Machines/Checklists/History are preserved "
                           f"and can be viewed by checking 'Show archived'.")
                st.rerun()
        else:
            if c3.button("Reactivate", key=f"react_a_{a['id']}"):
                db.reactivate_area(a["id"])
                db.log_audit(user, "reactivate_area", "area", a["id"], f"Reactivated area '{a['name']}'")
                st.success(f"Reactivated area '{a['name']}'.")
                st.rerun()

# ============ LINES ============
with tab3:
    branding.accent_heading("Lines")
    st.caption("Lines are created after the Area's machine/checklist master list is prepared. A machine may be assigned to multiple Lines and keeps the same checklist, Document No., Machine No., and QR code.")
    areas=db.get_areas()
    if areas:
        area_names={a["name"]:a["id"] for a in areas}; area_choice=st.selectbox("Area",list(area_names.keys()),key="line_area")
        area_id=area_names[area_choice]
        with st.form("add_line"):
            name=st.text_input("New line name")
            if st.form_submit_button("Add Line") and name.strip():
                db.add_line(area_id,name.strip()); db.log_audit(user,"create_line","line",None,f"Created line '{name.strip()}' in '{area_choice}'")
                st.success(f"Added line '{name}' to {area_choice}"); st.rerun()

        st.divider()
        lines=db.get_lines(area_id)
        if lines:
            line_names={l["name"]:l["id"] for l in lines}; assign_line_choice=st.selectbox("Select Line to assign machines",list(line_names.keys()),key="assign_line")
            assign_line_id=line_names[assign_line_choice]
            all_machines=db.get_machines_by_area(area_id)
            current_line_instances=db.get_machines(assign_line_id,include_archived=True)
            assignment_counts={}
            for cm in current_line_instances:
                assignment_counts[cm["id"]]=assignment_counts.get(cm["id"],0)+1
            if all_machines:
                st.markdown("#### Select machine master(s) from this Area")
                st.caption("A single machine master/checklist may be used for multiple physical machines on the same Line. Machine No. may repeat across different machine types. The QR Machine Code is generated automatically in a separate global sequence, regardless of Machine No.")
                try:
                    import pandas as pd
                    table_rows=[]
                    for m in all_machines:
                        table_rows.append({
                            "Select": False,
                            "Machine Name": m.get("name") or "",
                            "Document No.": m.get("document_no") or "MISSING",
                            "Already on Line": assignment_counts.get(int(m["id"]),0),
                            "Machine No(s) to Add": "",
                            "Machine ID": int(m["id"]),
                        })
                    machine_df=pd.DataFrame(table_rows)
                    edited_df=st.data_editor(
                        machine_df, hide_index=True, width="stretch", num_rows="fixed",
                        column_config={
                            "Select": st.column_config.CheckboxColumn("Select",help="Select this machine master; it can be selected even if already on this Line",default=False),
                            "Machine Name": st.column_config.TextColumn("Machine Name",disabled=True),
                            "Document No.": st.column_config.TextColumn("Document No.",disabled=True),
                            "Already on Line": st.column_config.NumberColumn("Already on Line",disabled=True),
                            "Machine No(s) to Add": st.column_config.TextColumn("Machine No(s) to Add",help="Machine No. may be repeated for different machine types. For multiple units of the same master, enter numbers separated by commas, e.g. 03,04,05"),
                            "Machine ID": st.column_config.NumberColumn("Machine ID",disabled=True),
                        }, key=f"line_machine_table_{assign_line_id}",
                    )
                    selected_df=edited_df[edited_df["Select"]==True]
                    if not selected_df.empty:
                        st.info(f"{len(selected_df)} machine master(s) selected for '{assign_line_choice}'.")
                        if st.button("🔗 Assign Selected Machine Instance(s) to Line",type="primary",width="stretch",key=f"assign_table_{assign_line_id}"):
                            try:
                                for _, row in selected_df.iterrows():
                                    mid=int(row["Machine ID"])
                                    raw_nos=str(row["Machine No(s) to Add"] or "").strip()
                                    machine_nos=[x.strip() for x in raw_nos.split(",") if x.strip()]
                                    if not machine_nos:
                                        raise ValueError(f"Enter at least one Machine No. for '{row['Machine Name']}' (Machine ID {mid}).")
                                    mm=next(x for x in all_machines if int(x["id"])==mid)
                                    for machine_no in machine_nos:
                                        code=db.assign_machine_to_line(mid,assign_line_id,machine_no)
                                        db.log_audit(user,"assign_machine_to_line","machine",mid,f"Assigned instance of '{mm['name']}' to line '{assign_line_choice}' with Machine No. '{machine_no}' and Machine Code '{code}'")
                                st.success("Machine instance(s) assigned. Machine No. is a physical label and may repeat; each instance receives the next globally incremental Machine Code and QR.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Could not assign machine instance(s): {e}")
                except Exception as e:
                    st.error(f"Could not display the machine selection table: {e}")
            else:
                st.info("No active machines exist in this Area. Add the machine master first under Machines.")

            st.markdown("#### Machines currently on this Line")
            for m in db.get_machines(assign_line_id,include_archived=True):
                assignment_key=m.get("assignment_id") or f"legacy_{m['id']}"
                c1,c2,c3=st.columns([5,3,1])
                c1.write(f"**{m['name']}**")
                c1.caption(f"Doc No.: {m.get('document_no') or 'MISSING'}")
                c2.caption(f"Machine No.: {m.get('machine_no') or 'Not assigned'}  |  Code: {m.get('code') or 'Not generated'}")
                if m.get("code"):
                    with c2.popover("📷 QR", key=f"qr_line_{assign_line_id}_{assignment_key}"):
                        qr_bytes=machine_code_qr_png(m["code"],m["name"])
                        st.image(qr_bytes,width=180,caption=f"{m['name']} · {m['code']}")
                        st.caption(f"QR payload: `{machine_code_payload(m['code'])}`")
                        st.download_button("⬇️ Download QR PNG",data=qr_bytes,file_name=f"SMK_QR_{m['code']}_{m['name'].replace(' ','_')}.png",mime="image/png",key=f"qrdown_line_{assign_line_id}_{assignment_key}")
                if m["active"] and c3.button("Unassign",key=f"unassign_{assign_line_id}_{assignment_key}"):
                    db.unassign_machine_from_line(m["id"],assign_line_id,m.get("assignment_id")); db.log_audit(user,"unassign_machine_from_line","machine",m["id"],f"Unassigned '{m['name']}' from line '{assign_line_choice}'"); st.rerun()

        show_archived_l=st.checkbox("Show archived lines",key="show_archived_lines")
        for l in db.get_lines(area_id,include_archived=show_archived_l):
            c1,c2,c3=st.columns([4,1,1]); c1.write(f"- {l['name']}" + (" _(archived)_" if not l["active"] else ""))
            with c2.popover("✏️ Edit",key=f"editpop_l_{l['id']}"):
                new_name=st.text_input("Line name",value=l["name"],key=f"edit_line_name_{l['id']}")
                if st.button("Save",key=f"save_line_{l['id']}") and new_name.strip() and new_name.strip()!=l["name"]:
                    try:
                        db.update_line(l["id"],new_name.strip()); db.log_audit(user,"edit_line","line",l["id"],f"Renamed '{l['name']}' -> '{new_name.strip()}'"); st.success("Updated."); st.rerun()
                    except Exception as e: st.error(f"Could not update: {e}")
            if l["active"]:
                if c3.button("Archive",key=f"del_l_{l['id']}"):
                    db.archive_line(l["id"]); db.log_audit(user,"archive_line","line",l["id"],f"Archived line '{l['name']}'"); st.rerun()
            else:
                if c3.button("Reactivate",key=f"react_l_{l['id']}"):
                    db.reactivate_line(l["id"]); db.log_audit(user,"reactivate_line","line",l["id"],f"Reactivated line '{l['name']}'"); st.rerun()
    else:
        st.info("Add an Area first.")

# ============ MACHINES ============
with tab2:
    branding.accent_heading("Machines & Controlled Document Identity")
    st.caption("Create machines and their checklists at the Area level first. No Line is required at this stage. Each machine has its own Document No. QR is not assigned here. Machine No. and the QR Machine Code are generated only after this machine is selected under a Line and a Machine No. is assigned.")
    areas=db.get_areas()
    if areas:
        area_names={a["name"]:a["id"] for a in areas}; area_choice=st.selectbox("Area",list(area_names.keys()),key="machine_area")
        area_id=area_names[area_choice]
        with st.form("add_machine"):
            c1,c2=st.columns(2)
            with c1: name=st.text_input("Machine name")
            with c2: document_no=st.text_input("Document No. (optional)",placeholder="Auto-generated if blank")
            if st.form_submit_button("Add Machine") and name.strip():
                try:
                    machine_id,_=db.add_machine(area_id,name.strip(),document_no.strip() or None,"00")
                    db.log_audit(user,"create_machine","machine",machine_id,f"Created Area-owned machine '{name.strip()}' in '{area_choice}'")
                    st.success(f"Machine created in {area_choice}. Add its checklist before assigning it to a Line."); st.rerun()
                except Exception as e: st.error(f"Could not create machine: {e}")
        show_archived_m=st.checkbox("Show archived machines",key="show_archived_machines")
        for m in db.get_machines_by_area(area_id,include_archived=show_archived_m):
            lines_for_machine=db.get_machine_lines(m["id"])
            line_text=", ".join(x["name"] for x in lines_for_machine) if lines_for_machine else "Not assigned to a Line"
            status="🟢 Registered" if m.get("document_status")=="registered" else "🟠 Draft / Unregistered"
            c1,c2,c3=st.columns([4,2,1]); c1.markdown(f"**{m['name']}**")
            c1.caption(f"Machine No.: {m.get('machine_no') or 'Not assigned'}  |  Machine Code: {m.get('code') or 'Not generated'}  |  Doc No.: {m.get('document_no') or 'MISSING'}  |  Rev: {m.get('current_revision_no') or '00'}  |  {status}")
            c1.caption(f"Lines: {line_text}")
            with c2.popover("✏️ Edit identity",key=f"editpop_m_{m['id']}"):
                new_name=st.text_input("Machine name",value=m["name"],key=f"edit_machine_name_{m['id']}")
                new_doc=st.text_input("Document No.",value=m.get("document_no") or f"SMK-MCH-{m['id']:04d}",key=f"edit_doc_{m['id']}")
                if st.button("Save",key=f"save_machine_{m['id']}") and new_name.strip() and new_doc.strip():
                    db.update_machine(m["id"],new_name.strip())
                    with db.cursor() as (conn,cur): cur.execute("UPDATE machines SET document_no=%s WHERE id=%s",(new_doc.strip(),m["id"]))
                    db.log_audit(user,"edit_machine_document_identity","machine",m["id"],f"Updated machine/document identity: doc={new_doc.strip()}"); st.success("Updated."); st.rerun()
            if m["active"]:
                if c3.button("Archive",key=f"del_m_{m['id']}"):
                    db.archive_machine(m["id"]); db.log_audit(user,"archive_machine","machine",m["id"],f"Archived machine '{m['name']}'"); st.rerun()
            else:
                if c3.button("Reactivate",key=f"react_m_{m['id']}"):
                    db.reactivate_machine(m["id"]); db.log_audit(user,"reactivate_machine","machine",m["id"],f"Reactivated machine '{m['name']}'"); st.rerun()
    else: st.info("Add an Area first.")

# ============ CHECKLIST ITEMS ============
with tab4:
    branding.accent_heading("Controlled Checklist Revision Editor")
    st.info("🟢 **Adding/editing/removing check items does NOT change the Revision No.** The Revision No. increases only when **Create Draft Revision** is pressed after DCC approval.")
    areas=db.get_areas()
    if areas:
        area_names={a["name"]:a["id"] for a in areas}; area_choice=st.selectbox("Area",list(area_names.keys()),key="rev_area")
        machines=db.get_machines_by_area(area_names[area_choice])
        if machines:
            machine_names={f"{m['name']} — {m.get('document_no','')}":m["id"] for m in machines}; machine_choice=st.selectbox("Machine / Document",list(machine_names.keys()),key="rev_machine")
            machine_id=machine_names[machine_choice]
            m=db.get_machine_document(machine_id)
            current=db.get_current_document_items(machine_id)
            current_rev=str(m.get("current_revision_no") or "00")
            status=str(m.get("document_status") or "draft").lower()
            next_rev=db.get_next_revision_no(machine_id)

            c1,c2,c3=st.columns(3)
            c1.metric("Document No.",m.get("document_no") or "MISSING")
            c2.metric("Current Revision",current_rev)
            c3.metric("Status",status.upper())

            # A draft is the editable working copy. Its revision number is fixed
            # until DCC registration and the next deliberate Create Draft Revision.
            state_key=f"draft_items_{machine_id}"
            if state_key not in st.session_state:
                st.session_state[state_key]=[
                    {"description":x.get("description", ""),"frequency":x.get("frequency", "daily")}
                    for x in current
                ]

            if status != "draft":
                # DCC-controlled revision: show the approved checklist as read-only.
                st.success(f"🔒 DCC registered Rev. {current_rev}. The approved checklist is read-only.")
                if current:
                    st.markdown("#### Approved checklist items")
                    for i,item in enumerate(current,1):
                        st.markdown(f"**{i}.** {item.get('description','')}  ")
                        st.caption(f"Frequency: {str(item.get('frequency') or 'daily').capitalize()}")
                else:
                    st.info("No checklist items are currently recorded for this approved revision.")

                st.divider()
                st.markdown(f"**Create Draft Revision:** approved Rev. **{current_rev}** → new editable draft will be **Rev. {next_rev}**.")
                with st.form(f"create_revision_from_registered_{machine_id}"):
                    change=st.text_area("Revision Details (required)",placeholder="Describe what changed in this revision (required for Rev. 01 and all later revisions)")
                    reason=st.text_area("Reason (required)",placeholder="Enter the reason for this revision")
                    if st.form_submit_button(f"Create Draft Revision — Rev. {next_rev}",type="primary",width="stretch"):
                        base_items=[
                            {"description":x.get("description","").strip(),"seq":i,"frequency":x.get("frequency") or "daily"}
                            for i,x in enumerate(current) if (x.get("description") or "").strip()
                        ]
                        if not change.strip():
                            st.error("Revision change description is required.")
                        elif not reason.strip():
                            st.error("Reason is required.")
                        elif not base_items:
                            st.error("The approved revision must contain at least one checklist requirement before a new draft can be created.")
                        else:
                            # IMPORTANT: this is the ONLY UI action that creates/increments a revision.
                            revision_to_create=db.get_next_revision_no(machine_id)
                            try:
                                rid=db.create_document_revision(machine_id,revision_to_create,change.strip(),reason.strip(),user["full_name"],base_items)
                            except Exception as exc:
                                # Keep the form usable and expose the actual database problem instead
                                # of leaving Streamlit on a traceback page. The DB layer also self-heals
                                # the legacy `reason` column before attempting the INSERT.
                                st.error(f"Unable to create Draft Revision {revision_to_create}: {exc}")
                            else:
                                db.log_audit(user,"create_document_revision","document_revision",rid,f"Created revision {revision_to_create} for {m.get('document_no')} — {change.strip()} — Reason: {reason.strip()}")
                                st.session_state.pop(state_key,None)
                                st.success(f"Draft revision {revision_to_create} created. Checklist items are now available for editing. The draft remains Rev. {revision_to_create} until DCC approves it.")
                                st.rerun()
            else:
                # CURRENT DRAFT: edits/additions/removals are all changes to the same
                # revision. There is intentionally NO Create Draft Revision button here.
                st.success(f"✏️ Editing Draft Rev. {current_rev}. You can add/edit/remove items freely. **Revision No. stays {current_rev}.**")
                st.markdown(f"#### Current draft checklist — Rev. {current_rev}")
                remove_indexes=[]
                for i,item in enumerate(st.session_state[state_key]):
                    c1,c2,c3=st.columns([6,2,1])
                    with c1:
                        st.session_state[state_key][i]["description"]=st.text_input(
                            f"Check Item {i+1}",value=item.get("description", ""),key=f"draft_desc_{machine_id}_{i}"
                        )
                    with c2:
                        freqs=["daily","weekly","monthly"]
                        val=item.get("frequency") if item.get("frequency") in freqs else "daily"
                        st.session_state[state_key][i]["frequency"]=st.selectbox(
                            "Frequency",freqs,index=freqs.index(val),key=f"draft_freq_{machine_id}_{i}"
                        )
                    with c3:
                        if st.button("🗑️",key=f"remove_draft_{machine_id}_{i}",help="Remove this check item from the draft"):
                            remove_indexes.append(i)
                if remove_indexes:
                    st.session_state[state_key]=[x for i,x in enumerate(st.session_state[state_key]) if i not in remove_indexes]
                    st.rerun()

                # Action buttons are deliberately at the BOTTOM of the checklist so
                # adding an item or saving the draft cannot be mistaken for revision creation.
                st.divider()
                add_col,save_col=st.columns(2)
                with add_col:
                    if st.button("➕ Add New Check Item",key=f"add_check_bottom_{machine_id}",type="secondary",width="stretch"):
                        st.session_state[state_key].append({"description":"","frequency":"daily"})
                        st.rerun()
                with save_col:
                    if st.button("💾 Save Draft Changes",key=f"save_draft_bottom_{machine_id}",type="secondary",width="stretch"):
                        cleaned=[]
                        for x in st.session_state[state_key]:
                            desc=(x.get("description") or "").strip()
                            if desc:
                                cleaned.append({"description":desc,"frequency":x.get("frequency") or "daily"})
                        if not cleaned:
                            st.error("The draft must contain at least one check item.")
                        else:
                            db.save_current_draft_items(machine_id,cleaned)
                            db.log_audit(user,"edit_draft_checklist","document_revision",None,f"Updated checklist items in draft revision {current_rev} for {m.get('document_no')}")
                            st.session_state[state_key]=cleaned
                            st.success(f"Draft revision {current_rev} saved. **Revision No. did not change.**")
                            st.rerun()
                st.caption("Add, edit, delete, reorder, and save checklist items here. **None of these actions increments the revision.** After DCC registers this draft, the next Create Draft Revision button will be Rev. " + next_rev + ".")
        else: st.info("Add a Machine first.")
    else: st.info("Add an Area first.")

# ============ USERS ============
with tab5:
    branding.accent_heading("User Accounts")
    st.caption("Create login accounts for Technicians, Engineers, Managers, and Admins. Technicians and "
               "Engineers are assigned to one Area and only see that Area's data. Engineers can also use "
               "the Technician page for their own Area. Managers and Admins have access across all Areas.")

    areas = db.get_areas()
    area_options = {a["name"]: a["id"] for a in areas}

    with st.form("add_user", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            new_username = st.text_input("Username (for login)")
            new_full_name = st.text_input("Full name (shown on checklists/reports)")
            new_role = st.selectbox("Role", ["technician", "engineer", "manager", "admin"])
        with c2:
            new_password = st.text_input("Password", type="password")
            if new_role in ("technician", "engineer"):
                if area_options:
                    new_area_choice = st.selectbox("Assigned Area (required)", list(area_options.keys()))
                    new_area_id = area_options[new_area_choice]
                else:
                    st.warning("Add an Area first before creating technician/engineer accounts.")
                    new_area_id = None
            else:
                st.caption("Manager and Admin accounts have access to all Areas — no assignment needed.")
                new_area_id = None

        if st.form_submit_button("Create Account"):
            if not new_username.strip() or not new_full_name.strip() or not new_password:
                st.error("Please fill in username, full name, and password.")
            elif len(new_password) < 6:
                st.error("Password must be at least 6 characters.")
            elif new_role in ("technician", "engineer") and not new_area_id:
                st.error("Please assign an Area for this role.")
            else:
                try:
                    db.add_user(new_username.strip(), new_full_name.strip(), new_password, new_role, area_id=new_area_id)
                    db.log_audit(user, "create_user", "user", None,
                                 f"Created {new_role} account '{new_username.strip()}' ({new_full_name.strip()})")
                    st.success(f"Created {new_role} account for {new_full_name}.")
                    st.rerun()
                except Exception as e:
                    if "Duplicate entry" in str(e):
                        st.error(f"Username '{new_username}' is already taken.")
                    else:
                        st.error(f"Could not create account: {e}")

    st.divider()
    branding.accent_heading("Existing Accounts")
    st.caption(
        "Edit a user's display name, role, or assigned Area. For resigned employees, use "
        "Remove Account. Removal disables login but preserves historical checklist records and audit attribution."
    )
    users = db.get_users()
    area_choices = {"— No Area (Manager/Admin) —": None}
    area_choices.update({a["name"]: a["id"] for a in areas if int(a.get("active", 1)) == 1})
    role_choices = ["technician", "engineer", "manager", "admin"]

    for u in users:
        with st.expander(f"{u['full_name']} ({u['username']}) — {u['role']} — {u['area_name'] or 'All Areas'}"):
            is_self = int(u["id"]) == int(user.get("id") or -1)
            current_area_label = next(
                (name for name, aid in area_choices.items() if aid == u.get("area_id")),
                "— No Area (Manager/Admin) —",
            )
            with st.form(f"edit_user_{u['id']}"):
                ec1, ec2 = st.columns(2)
                with ec1:
                    edit_full_name = st.text_input("Full name", value=u["full_name"], key=f"edit_user_name_{u['id']}")
                    edit_role = st.selectbox(
                        "Role", role_choices, index=role_choices.index(u["role"]) if u["role"] in role_choices else 0,
                        key=f"edit_user_role_{u['id']}"
                    )
                with ec2:
                    st.text_input("Username (cannot be changed)", value=u["username"], disabled=True, key=f"edit_user_username_{u['id']}")
                    area_labels = list(area_choices.keys())
                    edit_area_label = st.selectbox(
                        "Assigned Area (required for Technician/Engineer)", area_labels,
                        index=area_labels.index(current_area_label), key=f"edit_user_area_{u['id']}"
                    )
                save_edit = st.form_submit_button("Save User Changes", type="primary")
                if save_edit:
                    new_area_id = area_choices[edit_area_label]
                    if not edit_full_name.strip():
                        st.error("Full name cannot be blank.")
                    elif edit_role in ("technician", "engineer") and new_area_id is None:
                        st.error("Technician and Engineer accounts must have an assigned Area.")
                    elif is_self and edit_role != "admin":
                        st.error("You cannot remove your own Admin role.")
                    else:
                        try:
                            db.update_user(u["id"], edit_full_name, edit_role, new_area_id)
                            db.log_audit(
                                user, "edit_user", "user", u["id"],
                                f"Updated account '{u['username']}': full_name={edit_full_name.strip()}; role={edit_role}; area_id={new_area_id}"
                            )
                            st.success("User account updated.")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Could not update account: {e}")

            status_col, action_col = st.columns([3, 2])
            is_locked = bool(u.get("locked_until")) and u["locked_until"] > db.datetime.now()
            if not u["active"]:
                status_col.write("⚪ Disabled / removed")
            elif is_locked:
                status_col.write(f"🔒 Locked until {u['locked_until'].strftime('%H:%M')}")
            else:
                status_col.write("🟢 Active")

            with action_col:
                if not is_self:
                    if u["active"]:
                        if st.button("Disable Account", key=f"disable_{u['id']}"):
                            db.set_user_active(u["id"], False)
                            db.log_audit(user, "disable_user", "user", u["id"], f"Disabled account '{u['username']}'")
                            st.rerun()
                    else:
                        if st.button("Re-enable Account", key=f"enable_{u['id']}"):
                            db.set_user_active(u["id"], True)
                            db.log_audit(user, "enable_user", "user", u["id"], f"Re-enabled account '{u['username']}'")
                            st.rerun()
                    if st.checkbox("Confirm removal for resigned employee", key=f"confirm_remove_{u['id']}"):
                        if st.button("Remove Account", key=f"remove_user_{u['id']}", type="secondary"):
                            db.delete_user(u["id"])
                            db.log_audit(user, "remove_resigned_user", "user", u["id"], f"Removed login for '{u['username']}' (historical records retained)")
                            st.success(f"Account '{u['username']}' removed from active use. Historical records are preserved.")
                            st.rerun()
                if is_locked:
                    if st.button("Unlock Account", key=f"unlock_{u['id']}"):
                        db.clear_lockout(u["id"])
                        db.log_audit(user, "manual_unlock", "user", u["id"], f"Manually cleared lockout for '{u['username']}'")
                        st.rerun()

    st.divider()
    branding.accent_heading("Reset a Password")
    if users:
        user_options = {f"{u['full_name']} ({u['username']})": u["id"] for u in users}
        with st.form("reset_pw"):
            pick = st.selectbox("Account", list(user_options.keys()))
            new_pw = st.text_input("New password", type="password")
            if st.form_submit_button("Reset Password"):
                if len(new_pw) < 6:
                    st.error("Password must be at least 6 characters.")
                else:
                    db.reset_password(user_options[pick], new_pw)
                    db.log_audit(user, "reset_password", "user", user_options[pick], f"Password reset for '{pick}'")
                    st.success("Password reset.")

# ============ AUDIT LOG ============
with tab6:
    branding.accent_heading("📋 Audit Log")
    st.caption("Every login, structural change, and account change is recorded here for traceability "
               "(IATF 16949 §7.1.5 / §7.5.3.1). This log itself cannot be edited or deleted from the app.")

    c1, c2, c3 = st.columns(3)
    with c1:
        filter_username = st.text_input("Filter by username (optional)")
    with c2:
        filter_action = st.text_input("Filter by action (optional, e.g. 'archive_area')")
    with c3:
        log_date_range = st.date_input("Date range", value=(date.today() - timedelta(days=30), date.today()))

    log_date_from = log_date_range[0].isoformat() if isinstance(log_date_range, tuple) and len(log_date_range) > 0 else None
    log_date_to = log_date_range[1].isoformat() if isinstance(log_date_range, tuple) and len(log_date_range) > 1 else log_date_from

    entries = db.get_audit_log(
        username=filter_username.strip() or None,
        action=filter_action.strip() or None,
        date_from=log_date_from,
        date_to=log_date_to,
    )
    st.caption(f"{len(entries)} entr{'y' if len(entries)==1 else 'ies'} found (showing most recent first, max 500).")

    if entries:
        rows = [{
            "Time": str(e["occurred_at"]),
            "User": e["username"] or "",
            "Full Name": e["full_name"] or "",
            "Role": e["role"] or "",
            "Action": e["action"],
            "Entity": e["entity_type"] or "",
            "Details": e["details"] or "",
        } for e in entries]
        st.dataframe(rows, width="stretch", hide_index=True)

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        st.download_button("⬇️ Export Audit Log as CSV", data=buf.getvalue(),
                            file_name=f"audit_log_{date.today().isoformat()}.csv", mime="text/csv")
    else:
        st.info("No audit log entries match this filter.")

# ============ BACKUP ============
with tab7:
    branding.accent_heading("💾 Database Backup")
    st.caption("Generates a full SQL backup of the checklist database on demand, for disaster-recovery "
               "and record-retention purposes (IATF 16949 §7.5.3.1). Requires `mysqldump` to be available "
               "on this server (it ships with XAMPP/MySQL/MariaDB installs).")

    mysqldump_path = shutil.which("mysqldump")
    if not mysqldump_path:
        st.error("`mysqldump` was not found on this server's PATH. On a XAMPP install, add "
                 "`C:\\xampp\\mysql\\bin` to your system PATH, or use phpMyAdmin's Export feature instead.")
    else:
        st.success(f"`mysqldump` found at: {mysqldump_path}")
        if st.button("📦 Generate Backup Now"):
            with st.spinner("Running mysqldump..."):
                try:
                    cmd = [
                        mysqldump_path,
                        f"--host={db.DB_HOST}", f"--port={db.DB_PORT}",
                        f"--user={db.DB_USER}", f"--password={db.DB_PASSWORD}",
                        "--single-transaction", "--routines", "--events",
                        db.DB_NAME,
                    ]
                    result = subprocess.run(cmd, capture_output=True, timeout=120)
                    if result.returncode != 0:
                        st.error(f"mysqldump failed: {result.stderr.decode(errors='replace')[:500]}")
                    else:
                        backup_bytes = result.stdout
                        db.log_audit(user, "manual_backup", "database", None,
                                     f"Manual backup generated ({len(backup_bytes)} bytes)")
                        st.session_state["backup_bytes"] = backup_bytes
                        st.success(f"Backup generated — {len(backup_bytes):,} bytes.")
                except FileNotFoundError:
                    st.error("Could not run mysqldump — check the path above is correct and accessible.")
                except subprocess.TimeoutExpired:
                    st.error("mysqldump timed out after 120 seconds — the database may be too large for this method.")

        if st.session_state.get("backup_bytes"):
            st.download_button(
                "⬇️ Download Backup (.sql)",
                data=st.session_state["backup_bytes"],
                file_name=f"checklist_app_backup_{date.today().isoformat()}.sql",
                mime="application/sql",
            )

    st.divider()
    st.markdown("""
    **Recommended: automate this too.** A manual button is useful for an ad-hoc backup before a big change,
    but for real disaster-recovery coverage, schedule a nightly backup outside this app — e.g. Windows Task
    Scheduler running:
    ```
    mysqldump -h 127.0.0.1 -u checklist_user -p<password> checklist_app > backup_%date%.sql
    ```
    and copy the result to a separate drive or network location (a backup that lives on the same disk as
    the database doesn't protect against that disk failing).
    """)


# ============ DOCUMENT CONTROL ============
with tab8:
    branding.accent_heading("Document Control & DCC Registration")
    st.caption("Controlled-document workflow: Draft Revision → RAW export for DCC review → DCC Registration → Controlled Copy.")
    areas=db.get_areas()
    area_names={"All areas":None}; area_names.update({a["name"]:a["id"] for a in areas})
    area_choice=st.selectbox("Area",list(area_names.keys()),key="dc_area"); area_id=area_names[area_choice]
    line_names={"All lines":None}
    if area_id:
        line_names.update({l["name"]:l["id"] for l in db.get_lines(area_id)})
    line_choice=st.selectbox("Line",list(line_names.keys()),key="dc_line"); line_id=line_names[line_choice]
    machine_names={"All machines":None}
    if area_id:
        machine_source=db.get_machines(line_id) if line_id else db.get_machines_by_area(area_id)
        machine_names.update({f"{m['name']} — {m.get('document_no','')}":m["id"] for m in machine_source})
    else:
        machine_source=db.get_all_active_machines()
        machine_names.update({f"{m['name']} — {m.get('document_no','')}":m["id"] for m in machine_source})
    machine_choice=st.selectbox("Machine",list(machine_names.keys()),key="dc_machine"); machine_id=machine_names[machine_choice]
    if machine_id:
        revisions=db.get_document_revisions(machine_id=machine_id)
        if revisions:
            latest=revisions[0]
            for r in revisions:
                if r["status"] in ("draft","registered"):
                    latest=r; break
            st.markdown(f"**Document No.:** `{latest['document_no']}`  |  **Revision:** `{latest['revision_no']}`  |  **Status:** `{latest['status'].upper()}`")
            # Export the exact revision selected above. Do not rely on the globally
            # active checklist rows because they can be empty/changed during revision
            # transitions. The revision snapshot is the controlled source of truth.
            items=db.get_revision_items(latest["id"])
            # Rev. 00 DCC registration establishes the permanent First Approved and
            # First Implementation dates. Starting with Rev. 01, those same dates
            # remain visible on both Draft and Controlled exports.
            rev0 = next((r for r in revisions if str(r.get("revision_no")) in ("0","00")), None)
            first_release_date = (rev0 or {}).get("effective_date") or (rev0 or {}).get("registered_at") or ""
            meta={"area_name":latest["area_name"],"line_name":latest["line_name"],"machine_name":latest["machine_name"],"document_no":latest["document_no"],"revision_no":latest["revision_no"],"status":latest["status"].upper(),"effective_date":latest.get("effective_date") or "","change_description":latest.get("change_description") or "",
                  "first_approved_date":first_release_date,"first_implementation_date":first_release_date,
                  "dcc_name":_initials_surname(latest.get("registered_by") or ""),"dcc_date":latest.get("effective_date") or latest.get("registered_at") or "",
                  "prepared_name":latest.get("prepared_by") or "","prepared_date":latest.get("prepared_date") or "",
                  "export_prepared_name":_initials_surname(user.get("full_name") or ""),
                  "checked_name":latest.get("checked_by") or "","checked_date":latest.get("checked_date") or "",
                  "approved_name":latest.get("approved_by") or "","approved_date":latest.get("approved_date") or ""}
            raw_pdf=pdf_report.generate_raw_document_pdf(meta,items,raw=True,controlled=False,revision_history=revisions)
            st.download_button("⬇️ Export RAW Document — NOT DCC REGISTERED",raw_pdf,file_name=f"{latest['document_no']}_Rev_{latest['revision_no']}_RAW.pdf",mime="application/pdf",type="primary")
            if latest["status"]=="draft":
                st.markdown("#### Hard-copy approval / stamping details")
                st.caption("Select the person and date for each hard-copy step before DCC registration. Names are printed as initials + surname.")
                active_users=[u for u in db.get_users() if int(u.get("active") or 0)==1]
                user_options={_initials_surname(u.get("full_name")): _initials_surname(u.get("full_name")) for u in active_users}
                user_options={"— Select —":"", **user_options}
                with st.form("register_doc"):
                    p1,p2=st.columns(2)
                    with p1:
                        prepared_name=st.selectbox("Prepared by",list(user_options.keys()),key=f"prep_by_{latest['id']}")
                        prepared_date=st.date_input("Prepared date",value=date.today(),key=f"prep_date_{latest['id']}")
                        checked_name=st.selectbox("Checked by",list(user_options.keys()),key=f"check_by_{latest['id']}")
                        checked_date=st.date_input("Checked date",value=date.today(),key=f"check_date_{latest['id']}")
                    with p2:
                        approved_name=st.selectbox("Approved by",list(user_options.keys()),key=f"approved_by_{latest['id']}")
                        approved_date=st.date_input("Approved date",value=date.today(),key=f"approved_date_{latest['id']}")
                        eff=st.date_input("DCC registration / effectivity date",value=date.today(),key=f"dcc_date_{latest['id']}")
                        st.info(f"DCC: {_initials_surname(user.get('full_name'))} — {eff}")
                    confirm=st.checkbox("I confirm the hard-copy Prepared, Checked and Approved steps are complete and this revision is ready for DCC registration.",key=f"reg_confirm_{latest['id']}")
                    if st.form_submit_button("✅ Mark DCC Registered",type="primary"):
                        missing=[]
                        if not prepared_name: missing.append("Prepared by")
                        if not checked_name: missing.append("Checked by")
                        if not approved_name: missing.append("Approved by")
                        if missing: st.error("Please select: " + ", ".join(missing) + ".")
                        elif not confirm: st.error("Confirmation is required before registration.")
                        elif prepared_date > checked_date or checked_date > approved_date or approved_date > eff:
                            st.error("Approval dates must follow the order Prepared → Checked → Approved → DCC Registration/Effectivity.")
                        else:
                            db.register_document_revision(latest["id"],_initials_surname(user["full_name"]),eff,prepared_name,prepared_date,checked_name,checked_date,approved_name,approved_date)
                            db.log_audit(user,"register_document_revision","document_revision",latest["id"],f"DCC registered {latest['document_no']} Rev {latest['revision_no']} — Prepared: {prepared_name} {prepared_date}; Checked: {checked_name} {checked_date}; Approved: {approved_name} {approved_date}")
                            st.success("Revision registered as the current controlled document."); st.rerun()
                # Export the draft again below the approval-entry form so its boxes are visible
                # (names remain blank until registration, while the permanent first-release dates remain shown).
                draft_pdf=pdf_report.generate_raw_document_pdf(meta,items,raw=True,controlled=False,revision_history=revisions)
                st.download_button("⬇️ Export DRAFT / RAW Document",draft_pdf,file_name=f"{latest['document_no']}_Rev_{latest['revision_no']}_DRAFT.pdf",mime="application/pdf",key=f"draft_export_{latest['id']}")
            else:
                controlled_pdf=pdf_report.generate_raw_document_pdf(meta,items,raw=False,controlled=True,revision_history=revisions)
                st.download_button("⬇️ Export CONTROLLED COPY",controlled_pdf,file_name=f"{latest['document_no']}_Rev_{latest['revision_no']}_CONTROLLED.pdf",mime="application/pdf")
        else: st.info("No document revision found for this machine.")


# ============ DATA MIGRATION ============
with tab9:
    branding.accent_heading("↔️ Import from checklist_app")
    st.warning("This installation uses the official checklist_app database. The migration utility is retained only for legacy recovery/import scenarios; normal operation should use the current database directly.")
    st.markdown("""
**Recommended sequence**
1. Add a `document_no` column to `checklist_app.machines` using the supplied SQL file.
2. Fill in one unique Document No. for every machine you want to migrate.
3. Preview the source data here.
4. If legacy migration is required, use the configured database shown by the app; normal official operation does not require this migration step.

The import carries Areas → Lines → Machines → Checklist Items and, when available, document-control/history records. Source data is never modified.
""")
    source_db = st.text_input("Source database", value="checklist_app", key="migration_source_db")
    source_host = st.text_input("Source MySQL host", value=db.DB_HOST, key="migration_source_host")
    source_port = st.number_input("Source MySQL port", value=db.DB_PORT, min_value=1, max_value=65535, key="migration_source_port")
    source_user = st.text_input("Source MySQL user", value=db.DB_USER, key="migration_source_user")
    source_password = st.text_input("Source MySQL password", value=db.DB_PASSWORD, type="password", key="migration_source_password")
    if st.button("🔎 Preview checklist_app", key="preview_migration"):
        try:
            preview = db.preview_source_database(source_host, int(source_port), source_user, source_password, source_db)
            st.success(f"Found {preview['areas']} areas, {preview['lines']} lines, {preview['machines']} machines, {preview['checklist_items']} checklist items.")
            if preview['missing_document_no']:
                st.error(f"{preview['missing_document_no']} machine(s) have no Document No. — fill these in before importing.")
        except Exception as exc:
            st.error(f"Source database connection/read failed: {exc}")
    if st.button("⬇️ Import checklist_app into the configured database", type="primary", key="run_migration"):
        try:
            result = db.import_from_source_database(source_host, int(source_port), source_user, source_password, source_db)
            db.log_audit(user, "import_checklist_app", "database", None, str(result))
            st.success(f"Import complete: {result}")
            st.rerun()
        except Exception as exc:
            st.error(f"Import failed. No source records were modified. Error: {exc}")


# ============ TELEGRAM NOTIFICATIONS ============
with tab10:
    branding.accent_heading("Daily Telegram Checklist Report")
    st.write("Send one daily summary to your Telegram group, showing technician submissions and Engineer confirmations for the Areas you select.")
    st.caption("The scheduler runs as a separate background process on the server. Save the settings here, then start run_telegram_notifications.bat and keep it running.")
    try:
        import json
        from telegram_notifications import send_telegram_message, get_telegram_bot_info
        cfg = db.get_telegram_notification_config()
        saved_area_ids = set(int(x) for x in json.loads(cfg.get("area_ids") or "[]"))
        active_areas = db.get_areas()
        with st.form("telegram_daily_settings"):
            bot_token = st.text_input("Telegram Bot Token", value=cfg.get("bot_token") or "", type="password", help="Token supplied by @BotFather. Stored in the configured application database.")
            group_chat_id = st.text_input("Telegram Group Chat ID", value=cfg.get("group_chat_id") or "", help="Use the numeric ID of the group/supergroup, commonly a negative number beginning with -100 for supergroups.")
            send_time = st.text_input("Daily notification time (24-hour HH:MM)", value=cfg.get("send_time") or "17:00", help="Server local time. Example: 17:00 for 5:00 PM.")
            st.markdown("**Include these Areas in the report**")
            selected_area_ids = []
            area_cols = st.columns(3) if active_areas else []
            for idx, area in enumerate(active_areas):
                with area_cols[idx % len(area_cols)]:
                    if st.checkbox(area["name"], value=(area["id"] in saved_area_ids), key=f"telegram_area_{area['id']}"):
                        selected_area_ids.append(area["id"])
            enabled = st.checkbox("Enable daily scheduled notification", value=bool(cfg.get("enabled")), help="The report is sent once per day at the selected time.")
            save_clicked = st.form_submit_button("Save Telegram Notification Settings", type="primary")
        if save_clicked:
            import re
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", send_time.strip()):
                st.error("Enter the send time as 24-hour HH:MM, for example 08:30 or 17:00.")
            elif enabled and (not bot_token.strip() or not group_chat_id.strip() or not selected_area_ids):
                st.error("To enable notifications, enter the bot token, group chat ID, and select at least one Area.")
            elif group_chat_id.strip() and not re.fullmatch(r"-?\d+", group_chat_id.strip()):
                st.error("Group Chat ID must be numeric. Do not enter the group name or @username.")
            else:
                db.save_telegram_notification_config(bot_token, group_chat_id, send_time.strip(), selected_area_ids, enabled)
                db.mark_telegram_notification_result("Settings saved; waiting for scheduled send.")
                db.log_telegram_notification("INFO", "SETTINGS_SAVED", f"Admin {user.get('username', 'unknown')} saved settings; enabled={enabled}; send_time={send_time.strip()}; selected_area_ids={selected_area_ids}; group_chat_id_configured={bool(group_chat_id.strip())}.")
                db.log_audit(user, "save_telegram_notification_settings", "telegram_notification", 1, f"enabled={enabled}; time={send_time}; area_ids={selected_area_ids}")
                st.success("Telegram notification settings saved.")
                st.rerun()

        cfg = db.get_telegram_notification_config()
        c1, c2, c3 = st.columns([1.35, 1.15, 1])
        with c1:
            if st.button("Verify Bot Token", key="telegram_verify_token"):
                try:
                    if not cfg.get("bot_token"):
                        st.error("Save the BotFather token first.")
                    else:
                        bot_info = get_telegram_bot_info(cfg["bot_token"])
                        bot = bot_info.get("result", {})
                        db.log_telegram_notification("INFO", "TOKEN_VERIFIED", f"Token verification succeeded for @{bot.get('username', 'unknown')} (bot ID {bot.get('id', 'unknown')}).")
                        st.success(f"Token valid. Connected bot: @{bot.get('username', 'unknown')} (ID {bot.get('id', 'unknown')}).")
                        st.info("This verifies the token only. It does not check group membership, Chat ID, or group send permissions.")
                except Exception as exc:
                    try: db.log_telegram_notification("ERROR", "TOKEN_VERIFY_FAILED", f"Bot token verification failed: {type(exc).__name__}: {exc}")
                    except Exception: pass
                    st.error(f"Bot token verification failed: {exc}")
        with c2:
            if st.button("Send Test Message Now", key="telegram_test_send", type="primary"):
                try:
                    selected = json.loads(cfg.get("area_ids") or "[]")
                    if not cfg.get("bot_token") or not cfg.get("group_chat_id"):
                        st.error("Save the bot token and group chat ID first.")
                    elif not selected:
                        st.error("Select and save at least one Area first.")
                    else:
                        msg = db.build_telegram_daily_report(selected, date.today())
                        send_telegram_message(cfg["bot_token"], cfg["group_chat_id"], "TEST MESSAGE\n" + msg)
                        db.mark_telegram_notification_result(f"Test message sent successfully at {datetime.now():%Y-%m-%d %H:%M:%S}")
                        db.log_telegram_notification("INFO", "TEST_SEND_SUCCESS", f"Manual test message sent successfully at {datetime.now():%Y-%m-%d %H:%M:%S}.")
                        db.log_audit(user, "telegram_test_message", "telegram_notification", 1, "Test message sent")
                        st.success("Test message sent. Check the target Telegram group.")
                except Exception as exc:
                    db.mark_telegram_notification_result(f"Test send failed: {type(exc).__name__}: {exc}")
                    try: db.log_telegram_notification("ERROR", "TEST_SEND_FAILED", f"Manual test send failed: {type(exc).__name__}: {exc}")
                    except Exception: pass
                    st.error(f"Telegram test failed: {exc}")
        with c3:
            st.metric("Scheduled notifications", "Enabled" if cfg.get("enabled") else "Disabled")
        st.caption(f"Last status: {cfg.get('last_result') or 'No send attempt recorded'}")
        if cfg.get("enabled"):
            st.warning("For scheduled delivery, keep run_telegram_notifications.bat running on the server. The schedule uses the server's local clock, not the browser/tablet clock. After saving a new time, the worker reloads the settings automatically.")
        st.markdown("**Notification Activity Logs**")
        st.caption("These logs include scheduler startup/heartbeat, loaded settings, scheduled send attempts, successes, and errors. The scheduler must be running for heartbeat entries to appear.")
        log_controls = st.columns([1, 1, 2])
        with log_controls[0]:
            log_level = st.selectbox("Log level", ["ALL", "INFO", "WARNING", "ERROR", "CRITICAL"], key="telegram_log_level")
        with log_controls[1]:
            log_limit = st.selectbox("Rows", [50, 100, 200, 500], index=2, key="telegram_log_limit")
        with log_controls[2]:
            st.write("")
            if st.button("Refresh Notification Logs", key="refresh_telegram_logs"):
                st.rerun()
        log_rows = db.get_telegram_notification_logs(limit=log_limit, level=log_level)
        if log_rows:
            # Render logs with native Streamlit text/layout elements rather than st.dataframe.
            # This avoids the DataFrame frontend CSS chunk that can fail to preload on some
            # cached HTTPS deployments, while retaining readable logs and CSV export.
            csv_buf = io.StringIO()
            csv_writer = __import__("csv").DictWriter(
                csv_buf, fieldnames=["id", "occurred_at", "level", "event", "message"], extrasaction="ignore"
            )
            csv_writer.writeheader()
            for log_row in log_rows:
                csv_writer.writerow({k: (v.isoformat(sep=" ") if hasattr(v, "isoformat") else v) for k, v in log_row.items()})
            st.download_button("Download Notification Logs (CSV)", data=csv_buf.getvalue(),
                               file_name=f"telegram_notification_logs_{date.today().isoformat()}.csv",
                               mime="text/csv", key="download_telegram_logs")
            for log_row in log_rows:
                occurred = log_row.get("occurred_at")
                if hasattr(occurred, "strftime"):
                    occurred = occurred.strftime("%Y-%m-%d %H:%M:%S")
                level_value = str(log_row.get("level") or "INFO").upper()
                heading = f"{occurred or ''} | {level_value} | {log_row.get('event') or ''}"
                with st.expander(heading, expanded=(level_value in ("ERROR", "CRITICAL"))):
                    st.write(str(log_row.get("message") or ""))
                    st.caption(f"Log ID: {log_row.get('id', '')}")
        else:
            st.info("No Telegram notification activity logs yet. Start run_telegram_notifications.bat; the worker should log startup and heartbeat entries here.")
        st.markdown("**Message format**")
        st.code("Area: Area 1\nLine: Line 01 (9/9) checked by technician (0/9) confirmed by engineer", language="text")
        st.info("Technician count means a checklist was submitted for that physical machine instance today. Engineer count means the latest submission for that instance is confirmed. Each count is shown against the total active machine instances assigned to that Line.")
    except Exception as exc:
        st.error(f"Could not load Telegram settings: {type(exc).__name__}: {exc}")
