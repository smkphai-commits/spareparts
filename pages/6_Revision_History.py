import io
import csv
import json
import streamlit as st
import db
import auth
import branding

branding.inject_css()
branding.show_header("Document Revision History")

user=auth.require_role("engineer","manager","admin")


def _initials_surname(full_name):
    parts=[p for p in str(full_name or "").strip().split() if p]
    if not parts:
        return ""
    if len(parts)==1:
        return parts[0]
    return f"{"".join(p[0].upper() for p in parts[:-1])} {parts[-1]}"
st.caption("Controlled-document revision history. Filter by Area → Line → Machine. Every machine checklist is one document with its own Document No. and Revision No.")

areas=db.get_areas(include_archived=True)
if user.get("area_id"):
    areas=[a for a in areas if a["id"]==user["area_id"]]
area_options={"All areas":None}; area_options.update({a["name"]:a["id"] for a in areas})
area_choice=st.selectbox("Area",list(area_options.keys()))
area_id=area_options[area_choice]

line_options={"All lines":None}
if area_id: line_options.update({l["name"]:l["id"] for l in db.get_lines(area_id,include_archived=True)})
line_choice=st.selectbox("Line",list(line_options.keys())); line_id=line_options[line_choice]

machine_options={"All machines":None}
if line_id: machine_options.update({f"{m['name']} — {m.get('document_no','')}":m["id"] for m in db.get_machines(line_id,include_archived=True)})
machine_choice=st.selectbox("Machine",list(machine_options.keys())); machine_id=machine_options[machine_choice]

records=db.get_document_revisions(machine_id=machine_id,area_id=area_id if not line_id else None,line_id=line_id if line_id and not machine_id else None)
st.divider()
st.metric("Revision Records",len(records))

if records:
    rows=[]
    for r in records:
        rows.append({"Area":r["area_name"],"Line":r["line_name"],"Machine":r["machine_name"],"Document No.":r["document_no"],"Revision":r["revision_no"],"Status":r["status"].upper(),"Created By":r.get("created_by") or "","Created At":str(r.get("created_at") or ""),"DCC Registered By":_initials_surname(r.get("registered_by") or ""),"Registered At":str(r.get("registered_at") or ""),"Effective Date":str(r.get("effective_date") or ""),"Revision Details":r.get("change_description") or "", "Reason":r.get("reason") or ("Initial Release" if str(r.get("revision_no")) == "00" else ""), "Approved":_initials_surname(r.get("approved_by") or ""), "Prepared":_initials_surname(r.get("prepared_by") or "")})
    st.dataframe(rows,width="stretch",hide_index=True)
    buf=io.StringIO(); w=csv.DictWriter(buf,fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    st.download_button("⬇️ Export Revision History CSV",buf.getvalue(),file_name="document_revision_history.csv",mime="text/csv")

    branding.accent_heading("Revision Details")
    options={f"{r['document_no']} Rev {r['revision_no']} — {r['status'].upper()} — {r['created_at']}":r["id"] for r in records}
    pick=st.selectbox("Select revision",list(options.keys()))
    rev=db.get_revision(options[pick])
    c1,c2,c3=st.columns(3); c1.metric("Document No.",rev["document_no"]); c2.metric("Revision",rev["revision_no"]); c3.metric("Status",rev["status"].upper())
    st.write(f"**Revision Details:** {rev.get('change_description') or '—'}")
    st.write(f"**Reason:** {rev.get('reason') or ('Initial Release' if str(rev.get('revision_no')) == '00' else '—')}")
    st.write(f"**Created by:** {rev.get('created_by') or '—'}  |  **DCC registered by:** {_initials_surname(rev.get('registered_by') or "") or '—'}  |  **Effective date:** {rev.get('effective_date') or '—'}")
    st.write(f"**Approved:** {_initials_surname(rev.get('approved_by') or "") or '—'} ({rev.get('approved_date') or '—'})  |  **Prepared:** {_initials_surname(rev.get('prepared_by') or "") or '—'} ({rev.get('prepared_date') or '—'})")
    try:
        snap=json.loads(rev.get("snapshot_json") or "[]")
        st.dataframe([{"No.":i+1,"Requirement":x.get("description",""),"Frequency":x.get("frequency","daily")} for i,x in enumerate(snap)],width="stretch",hide_index=True)
    except Exception:
        st.info("Revision snapshot is unavailable for this legacy record.")
else:
    st.info("No revision history matches the selected filters.")
