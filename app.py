from __future__ import annotations
import csv
import io
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from dotenv import load_dotenv
from env_settings import save_env_settings
import pymysql
import db
from branding import apply as apply_branding

load_dotenv()
st.set_page_config(page_title=os.getenv("APP_TITLE", "SMK-PH Spare Parts Inventory"), page_icon="📦", layout="wide")

from db import db_cursor, fetch_all, fetch_one, write_audit
from security import verify_password, hash_password
from workflow import create_withdrawal_request, release_parts, receive_stock, add_part, edit_part, adjust_physical_stock, decide_engineer_withdrawal_request, confirm_parts_received, delete_area_with_items, delete_part, preview_next_part_no
from door_controller import check_door_health, door_config_status
from mail_service import send_email, test_smtp_connection, log_mail_system_event
from telegram_config import token_env_key, validate_profile
from inventory_metrics import stock_availability_metrics, inventory_value_by_currency, format_inventory_value_by_currency
from withdrawal_reporting import (current_fiscal_year_number, fiscal_year_period, fiscal_year_label, monthly_period, month_label, recent_month_periods, build_fast_mover_summary)

APP_TITLE = os.getenv("APP_TITLE", "SMK-PH Spare Parts Inventory")
ROLES = ["ADMIN", "REQUESTOR", "PIC", "ENGINEER"]


def money(value) -> str:
    try:
        return f"₱{Decimal(str(value)):,.2f}"
    except Exception:
        return f"₱{value}"


def user_label(user: dict) -> str:
    return f"{user['display_name']} ({user['role']})"


def area_label(area: dict) -> str:
    """Unambiguous human-readable label for duplicate area names."""
    spare_type = str(area.get("spare_type") or "NORMAL").upper()
    type_label = "Critical" if spare_type == "CRITICAL" else "Normal"
    return f"{area.get('area_name', 'Area')} — {type_label} spare (ID {area.get('id')})"


def accessible_area_records(user: dict | None = None, *, include_inactive: bool = False) -> list[dict]:
    active_clause = "" if include_inactive else " WHERE a.active=1"
    if not user or str(user.get("role", "")).upper() == "ADMIN":
        return fetch_all(f"SELECT a.id, a.area_name, a.spare_type, a.active, a.created_at FROM areas a{active_clause} ORDER BY a.area_name, a.spare_type, a.id")
    access = fetch_one("SELECT area_access_configured FROM users WHERE id=%s", (int(user["id"]),))
    if not access or not int(access.get("area_access_configured") or 0):
        return fetch_all(f"SELECT a.id, a.area_name, a.spare_type, a.active, a.created_at FROM areas a{active_clause} ORDER BY a.area_name, a.spare_type, a.id")
    sql = ("SELECT a.id, a.area_name, a.spare_type, a.active, a.created_at FROM areas a "
           "JOIN user_area_access ua ON ua.area_id=a.id WHERE ua.user_id=%s")
    params: tuple = (int(user["id"]),)
    if not include_inactive:
        sql += " AND a.active=1"
    sql += " ORDER BY a.area_name, a.spare_type, a.id"
    return fetch_all(sql, params)


def accessible_area_ids(user: dict | None = None, *, include_inactive: bool = False) -> list[int]:
    return [int(a["id"]) for a in accessible_area_records(user, include_inactive=include_inactive)]


def user_can_access_menu(user: dict, page_key: str) -> bool:
    role = str(user.get("role", "")).upper()
    definition = next((p for p in NAV_PAGE_DEFINITIONS if p["key"] == page_key), None)
    if not definition or role not in definition["roles"]:
        return False
    # Always keep password recovery visible so a menu configuration cannot lock a
    # user out of changing their own password. Forced-password accounts see only it.
    if page_key == "change_password":
        return True
    if bool(user.get("must_change_password", 0)):
        return False
    # This page is a required workflow route for Engineers (physical release of
    # engineer-approved requests) and Requestors (receipt confirmation for their own
    # requests). The page keeps the stock-release controls restricted by role.
    if page_key == "release_parts" and role in ("REQUESTOR", "ENGINEER"):
        return True
    # In-app Engineer approval is a core workflow permission. Keep the page visible
    # to Engineer/Admin accounts even if a saved menu profile accidentally hides it.
    if page_key == "approval_status" and role in ("ENGINEER", "ADMIN"):
        return True
    # Admin always retains the administration and dashboard recovery routes.
    if role == "ADMIN" and page_key in ("administration", "dashboard"):
        return True
    snapshot = st.session_state.get("_menu_access_snapshot")
    if not isinstance(snapshot, dict) or int(snapshot.get("user_id", -1)) != int(user["id"]):
        # Fallback for direct calls outside the regular navigation pass.
        rows = fetch_all(
            "SELECT u.menu_access_configured, ma.page_key FROM users u "
            "LEFT JOIN user_menu_access ma ON ma.user_id=u.id AND ma.enabled=1 WHERE u.id=%s",
            (int(user["id"]),),
        )
        if not rows:
            return True
        configured = bool(int(rows[0].get("menu_access_configured") or 0))
        enabled = {str(r["page_key"]) for r in rows if r.get("page_key")}
    else:
        configured = bool(snapshot.get("configured"))
        enabled = snapshot.get("enabled", set())
    return True if not configured else page_key in enabled


def _refresh_menu_access_snapshot(user: dict) -> None:
    """Load menu access in one round-trip instead of querying once per nav item."""
    rows = fetch_all(
        "SELECT u.menu_access_configured, ma.page_key FROM users u "
        "LEFT JOIN user_menu_access ma ON ma.user_id=u.id AND ma.enabled=1 WHERE u.id=%s",
        (int(user["id"]),),
    )
    configured = bool(rows and int(rows[0].get("menu_access_configured") or 0))
    enabled = {str(r["page_key"]) for r in rows if r.get("page_key")}
    st.session_state["_menu_access_snapshot"] = {
        "user_id": int(user["id"]), "configured": configured, "enabled": enabled,
    }


def _require_area_scope(user: dict, area_id: int) -> None:
    if str(user.get("role", "")).upper() == "ADMIN":
        return
    if int(area_id) not in set(accessible_area_ids(user)):
        raise PermissionError("You do not have access to this spare-parts area.")

def load_inventory(user: dict | None = None) -> list[dict]:
    sql = (
        "SELECT p.*, a.area_name AS area_master_name, a.spare_type AS area_master_spare_type, "
        "(SELECT COALESCE(SUM(r.qty_requested-r.qty_released),0) FROM withdrawal_requests r "
        "WHERE r.part_id=p.id AND r.status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')) AS reserved_qty "
        "FROM parts p LEFT JOIN areas a ON a.id=p.area_id WHERE p.active=1"
    )
    params: tuple = ()
    if user and str(user.get("role", "")).upper() != "ADMIN":
        area_ids = accessible_area_ids(user)
        if not area_ids:
            return []
        sql += " AND p.area_id IN (" + ",".join(["%s"] * len(area_ids)) + ")"
        params = tuple(area_ids)
    sql += " ORDER BY COALESCE(a.area_name,p.area), COALESCE(a.spare_type,p.spare_type), p.part_no"
    rows = fetch_all(sql, params)
    for row in rows:
        row["area"] = str(row.get("area_master_name") or row.get("area") or "General")
        row["spare_type"] = str(row.get("area_master_spare_type") or row.get("spare_type") or "NORMAL").upper()
        row["area_label"] = f"{row['area']} — {'Critical' if row['spare_type']=='CRITICAL' else 'Normal'} spare (ID {row.get('area_id','?')})"
        row["available_qty"] = int(row["qty_on_hand"]) - int(row["reserved_qty"] or 0)
        row["stock_status"] = "OUT OF STOCK" if row["available_qty"] <= 0 else ("LOW STOCK" if row["available_qty"] <= int(row.get("order_point", row.get("min_qty", 0)) or 0) else "OK")
    return rows

def display_stock_status(status: str) -> str:
    """Translate the internal alert enum to the user-facing stock status wording."""
    normalized = str(status or "").strip().upper()
    if normalized == "LOW STOCK":
        return "Need to Order"
    if normalized == "OUT OF STOCK":
        return "Out of Stock"
    return "OK"

def load_requests(user: dict, *, mine_only: bool = False, include_all_areas: bool = False) -> list[dict]:
    sql = (
        "SELECT r.*, p.part_no, p.description AS part_description, p.location, p.area_id, "
        "COALESCE(a.area_name,p.area) AS part_area, COALESCE(a.spare_type,p.spare_type) AS part_spare_type, "
        "u.display_name AS requestor_name, u.email AS requestor_email, "
        "receipt_user.display_name AS requestor_confirmed_by_name "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id JOIN users u ON u.id=r.requestor_id "
        "LEFT JOIN areas a ON a.id=p.area_id "
        "LEFT JOIN users receipt_user ON receipt_user.id=r.requestor_confirmed_by "
    )
    clauses: list[str] = []
    params: list = []
    if mine_only:
        clauses.append("r.requestor_id=%s")
        params.append(int(user["id"]))
    role = str(user.get("role", "")).upper()
    # Engineer/Admin approval queues are cross-area workflow queues. A missing or
    # narrower inventory area assignment must not hide pending decisions from an
    # authorized Engineer. Other pages continue to use the user's assigned areas.
    if role != "ADMIN" and not (include_all_areas and role == "ENGINEER"):
        area_ids = accessible_area_ids(user)
        if not area_ids:
            return []
        clauses.append("p.area_id IN (" + ",".join(["%s"] * len(area_ids)) + ")")
        params.extend(area_ids)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY r.created_at DESC LIMIT 500"
    return fetch_all(sql, tuple(params))

def load_users() -> list[dict]:
    """Load account details and access labels in three queries, not 2 per user."""
    users = fetch_all("SELECT id, username, display_name, email, role, active, created_at, area_access_configured, menu_access_configured FROM users ORDER BY display_name")
    if not users:
        return []
    user_ids = [int(row["id"]) for row in users]
    marks = ",".join(["%s"] * len(user_ids))
    assigned_by_user: dict[int, list[dict]] = {user_id: [] for user_id in user_ids}
    area_rows = fetch_all(
        "SELECT ua.user_id, a.id, a.area_name, a.spare_type FROM user_area_access ua "
        "JOIN areas a ON a.id=ua.area_id WHERE ua.user_id IN (" + marks + ") "
        "ORDER BY a.area_name,a.spare_type,a.id",
        tuple(user_ids),
    )
    for area in area_rows:
        assigned_by_user.setdefault(int(area["user_id"]), []).append(area)
    menus_by_user: dict[int, list[str]] = {user_id: [] for user_id in user_ids}
    menu_rows = fetch_all(
        "SELECT user_id, page_key FROM user_menu_access WHERE enabled=1 AND user_id IN (" + marks + ") ORDER BY page_key",
        tuple(user_ids),
    )
    for menu in menu_rows:
        menus_by_user.setdefault(int(menu["user_id"]), []).append(str(menu["page_key"]))
    for row in users:
        user_id = int(row["id"])
        if not int(row.get("area_access_configured") or 0):
            row["areas"] = "All areas"
        else:
            assigned = assigned_by_user.get(user_id, [])
            row["areas"] = ", ".join(area_label(a) for a in assigned) or "No areas assigned"
        row["visible_menus"] = ", ".join(menus_by_user.get(user_id, []))
    return users

def login_screen() -> None:
    st.title(APP_TITLE)
    try:
        n = fetch_one("SELECT COUNT(*) AS n FROM users")
        if not n or int(n["n"]) == 0:
            st.error("No users are configured yet. Run INSTALL_WINDOWS.bat (or first_run_setup.py from the project virtual environment) to initialize the database and create the first administrator.")
    except Exception as exc:
        st.error("Cannot connect to MySQL/MariaDB. Verify the .env database settings and rerun INSTALL_WINDOWS.bat or first_run_setup.py.")
        st.code(f"{type(exc).__name__}: {exc}")
        return
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
    if submitted:
        row = fetch_one("SELECT * FROM users WHERE username=%s AND active=1", (username.strip(),))
        if row and verify_password(password, row["password_hash"]):
            st.session_state["user"] = {k: row[k] for k in ("id", "username", "display_name", "email", "role")}
            st.session_state["user"]["must_change_password"] = int(row.get("must_change_password") or 0)
            st.rerun()
        st.error("Invalid username or password.")


@st.fragment(run_every="30s")
def dashboard(user: dict) -> None:
    st.title("Inventory Dashboard")
    st.caption(f"Welcome, {user['display_name']} · {datetime.now():%d %b %Y %H:%M}")
    parts = load_inventory(user)
    requests = load_requests(user, mine_only=(user["role"] == "REQUESTOR"))
    pending_engineer = sum(1 for r in requests if r["status"] == "PENDING_ENGINEER")
    waiting_release = sum(1 for r in requests if r["status"] == "APPROVED_AWAITING_RELEASE")
    low = sum(1 for p in parts if p["stock_status"] == "LOW STOCK")
    out = sum(1 for p in parts if p["stock_status"] == "OUT OF STOCK")
    valuation = format_inventory_value_by_currency(inventory_value_by_currency(parts))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active part numbers", len(parts))
    c2.metric("Units on hand", sum(int(p["qty_on_hand"]) for p in parts))
    c3.metric("Inventory value (by currency)", valuation)
    c3.caption("Totals are separated by recorded currency; no FX conversion is applied.")
    c4.metric("Need to order / out of stock", f"{low} / {out}")
    st.divider()
    a, b, c = st.columns(3)
    a.metric("Pending engineer approval", pending_engineer)
    b.metric("Approved · awaiting release", waiting_release)
    c.metric("Rejected requests", sum(1 for r in requests if r["status"] == "REJECTED"))
    st.subheader("Stock alerts")
    alerts = [p for p in parts if p["stock_status"] != "OK"]
    if alerts:
        st.dataframe([{"Area": p.get("area", "General"), "Spare type": str(p.get("spare_type", "NORMAL")).title(), "Item No.": p["part_no"], "Description": p["description"], "Part No.": p.get("part_number", ""), "Location": p["location"], "On hand": p["qty_on_hand"], "Reserved": p["reserved_qty"], "Available": p["available_qty"], "Minimum": p["min_qty"], "Status": display_stock_status(p["stock_status"])} for p in alerts], width="stretch", hide_index=True)
    else:
        st.success("No current stock alerts in the inventory.")
    st.caption("Engineer email approval and Admin/Engineer in-app approval are supported. The Spare Parts PIC manages replenishment and confirms physical release; stock is deducted only at actual release.")


def inventory_page(user: dict) -> None:
    st.title("Parts Inventory")
    parts = load_inventory(user)
    search = st.text_input("Search part no., description, area, machine, supplier, or bin", key="inventory_search")

    # First choose the plain area name, then choose which spare type to view.
    # Area names may have both NORMAL and CRITICAL records in the database, so
    # the area selector intentionally does not expose type labels or database IDs.
    area_records = accessible_area_records(user)
    area_names = sorted({str(a.get("area_name") or "General") for a in area_records})
    area_names = sorted(set(area_names) | {str(p.get("area") or "General") for p in parts})
    area_filter_options = ["All areas"] + area_names
    chosen_area_name = st.selectbox("Area", area_filter_options, key="inventory_area_name_filter")
    chosen_type = st.selectbox(
        "Spare type",
        ["All", "NORMAL", "CRITICAL"],
        format_func=lambda x: {"All": "All types", "NORMAL": "Normal spare", "CRITICAL": "Critical spare"}[x],
        key="inventory_type_filter",
    )
    # Status filter follows Spare type so users can quickly isolate OK,
    # Need to Order, and Out of Stock items after narrowing by area/type.
    chosen_status = st.selectbox(
        "Status",
        ["ALL", "OK", "LOW STOCK", "OUT OF STOCK"],
        format_func=lambda x: {
            "ALL": "All statuses",
            "OK": "OK",
            "LOW STOCK": "Need to Order",
            "OUT OF STOCK": "Out of Stock",
        }[x],
        key="inventory_status_filter_v40",
    )

    q = search.strip().casefold()
    filtered = [
        part for part in parts
        if (chosen_area_name == "All areas" or str(part.get("area") or "General") == chosen_area_name)
        and (chosen_type == "All" or str(part.get("spare_type", "NORMAL")).upper() == chosen_type)
        and (chosen_status == "ALL" or str(part.get("stock_status", "OK")).upper() == chosen_status)
        and (not q or q in " ".join(str(part.get(k, "")) for k in ("part_no", "description", "area", "spare_type", "maker", "part_number", "machine_used", "supplier", "location")).casefold())
    ]
    st.caption(f"{len(filtered)} matching active spare-part records. Stock receipt, physical count, and part maintenance are handled on Spare Parts Management.")
    st.dataframe([
        {"Area": p.get("area", "General"), "Spare type": str(p.get("spare_type", "NORMAL")).title(),
         "Item No.": p["part_no"], "Part name": p["description"], "Maker": p.get("maker", ""),
         "Part/model no.": p.get("part_number", ""), "Machine used": p.get("machine_used", ""),
         "Bin": p["location"], "On hand": p["qty_on_hand"], "Reserved": p["reserved_qty"],
         "Available": p["available_qty"], "Maintaining qty": p.get("maintaining_qty", 0),
         "Order point": p.get("order_point", p["min_qty"]),
         "Unit cost": f"{p.get('unit_cost_currency','PHP')} {Decimal(str(p['unit_cost'])):,.2f}",
         "Status": display_stock_status(p["stock_status"]), "Supplier": p["supplier"]}
        for p in filtered
    ], width="stretch", hide_index=True)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Area", "Spare type", "Item No.", "Part name", "Maker", "Part/model no.", "Machine used", "Location", "On hand", "Reserved", "Available", "Maintaining qty", "Order point", "Order quantity", "Unit cost", "Currency", "Supplier", "Lead time", "Status"])
    for p in filtered:
        writer.writerow([p.get("area", "General"), p.get("spare_type", "NORMAL"), p["part_no"], p["description"],
                         p.get("maker", ""), p.get("part_number", ""), p.get("machine_used", ""), p["location"],
                         p["qty_on_hand"], p["reserved_qty"], p["available_qty"], p.get("maintaining_qty", 0),
                         p.get("order_point", p["min_qty"]), p.get("order_quantity", 0), p["unit_cost"],
                         p.get("unit_cost_currency", "PHP"), p["supplier"], p.get("lead_time", ""),
                         display_stock_status(p["stock_status"])])
    st.download_button("Download inventory CSV", output.getvalue().encode("utf-8-sig"), "spare_parts_inventory.csv", "text/csv")

def spare_parts_management_page(user: dict) -> None:
    st.title("Spare Parts Management")
    st.caption("For Spare Parts PIC, Machine Engineer, and Admin. Area type defines whether parts are Normal or Critical.")
    role = str(user.get("role", "")).upper()
    if role not in ("ADMIN", "PIC", "ENGINEER"):
        st.error("You do not have permission to manage spare parts.")
        return
    area_rows = accessible_area_records(user)
    area_options = {area_label(a): a for a in area_rows}
    if not area_options:
        st.warning("No areas are assigned to your account. Ask Admin to assign at least one area.")
        return
    tabs = st.tabs(["Add New Stock / Spare", "Edit Parts / Inventory Count", "Delete Spare Part"])
    with tabs[0]:
        st.subheader("Register a new spare part")
        # Keep the area selector outside the form so its change immediately refreshes
        # the ID preview. The backend allocates the authoritative ID under a DB lock.
        chosen_area_label = st.selectbox("Area *", list(area_options), key="register_area")
        area_record = area_options[chosen_area_label]
        st.caption(f"Spare type is inherited from this area: **{str(area_record['spare_type']).title()} spare**.")
        generated_part_no_preview = preview_next_part_no(int(area_record["id"]))
        with st.form("manage_register_spare", clear_on_submit=True):
            form_col1, form_col2 = st.columns(2)
            with form_col1:
                st.text_input("Item number / part ID (auto-generated)", value=generated_part_no_preview, disabled=True, help="Assigned automatically when you register the spare. The final ID may advance if another user registers a part at the same time.")
                description = st.text_input("Part name / description *")
                machine_used = st.text_input("Machine used")
                maker = st.text_input("Maker / manufacturer")
                part_number = st.text_input("Maker part number / model")
            with form_col2:
                location = st.text_input("Storage location / bin", value="Unassigned")
                supplier = st.text_input("Supplier")
                lead_time = st.text_input("Lead time", placeholder="e.g. 3-4 weeks")
                maintaining_qty = st.number_input("Maintaining quantity", min_value=0, step=1, value=0)
                order_point = st.number_input("Order point / alert threshold", min_value=0, step=1, value=0)
                order_quantity = st.number_input("Usual order quantity", min_value=0, step=1, value=0)
                unit_cost_currency = st.selectbox("Cost currency", ["PHP", "JPY", "USD", "CNY", "EUR", "SGD"])
                unit_cost = st.number_input("Unit cost", min_value=0.0, step=10.0, value=0.0)
                opening = st.number_input("Opening stock quantity", min_value=0, step=1, value=0)
                remarks = st.text_area("Remarks")
            register = st.form_submit_button("Register spare part", type="primary", width="stretch")
        if register:
            try:
                selected_area = area_options[chosen_area_label]
                _require_area_scope(user, int(selected_area["id"]))
                created_part_no = add_part(part_no=generated_part_no_preview, description=description, location=location,
                         qty_on_hand=int(opening), min_qty=int(order_point), unit_cost=float(unit_cost), supplier=supplier,
                         actor_user_id=int(user["id"]), area=str(selected_area["area_name"]), spare_type=str(selected_area["spare_type"]),
                         area_id=int(selected_area["id"]), maker=maker, part_number=part_number, machine_used=machine_used,
                         lead_time=lead_time, maintaining_qty=int(maintaining_qty), order_point=int(order_point),
                         order_quantity=int(order_quantity), unit_cost_currency=unit_cost_currency, remarks=remarks)
                st.success(f"Registered **{created_part_no}** under {chosen_area_label}.")
                st.rerun()
            except pymysql.err.IntegrityError:
                st.error("The generated item ID conflicted with an existing record. Please retry registration; the system will reallocate the next available ID.")
            except Exception as exc:
                st.error(f"Could not register spare part: {type(exc).__name__}: {exc}")

        st.divider()
        st.subheader("Replenish existing spare stock")
        active_parts = load_inventory(user)
        # Match the withdrawal page: select Area and Spare type first, then use
        # the searchable Spare part selector. Show maker/model Part No. first so
        # the PIC can identify the correct spare before recording a receipt.
        replenish_area_names = sorted(
            {str(p.get("area") or "General") for p in active_parts},
            key=str.casefold,
        )
        if not replenish_area_names:
            st.info("No active spare parts are available in your assigned areas.")
        else:
            replenish_area_filter = st.selectbox(
                "Area", replenish_area_names, key="manage_replenish_area_v39"
            )
            replenish_area_parts = [
                p for p in active_parts
                if str(p.get("area") or "General") == replenish_area_filter
            ]
            replenish_types_in_area = {
                str(p.get("spare_type") or "NORMAL").upper()
                for p in replenish_area_parts
            }
            replenish_default_type = (
                "CRITICAL"
                if "NORMAL" not in replenish_types_in_area and "CRITICAL" in replenish_types_in_area
                else "NORMAL"
            )
            replenish_type_filter = st.selectbox(
                "Spare type",
                ["NORMAL", "CRITICAL"],
                index=0 if replenish_default_type == "NORMAL" else 1,
                format_func=lambda x: "Normal spare" if x == "NORMAL" else "Critical spare",
                key="manage_replenish_type_v39",
            )
            replenishable_parts = [
                p for p in replenish_area_parts
                if str(p.get("spare_type") or "NORMAL").upper() == replenish_type_filter
            ]
            part_options = {
                f"Part No.: {str(p.get('part_number') or 'Not specified').strip()} | Item No.: {p['part_no']} — {p['description']} | On hand: {p['qty_on_hand']} | Bin: {p['location']}": p
                for p in replenishable_parts
            }
            st.caption("Search the spare-part list by Part No. (manufacturer/model number), Item No., or description.")
            if not part_options:
                st.info(
                    f"No {'Critical' if replenish_type_filter == 'CRITICAL' else 'Normal'} spare parts are registered under area '{replenish_area_filter}'. Choose the other spare type or ask the PIC to register the parts."
                )
            else:
                # Keep selection outside the form so changing parts updates the
                # displayed identification immediately, without submitting.
                selected_label = st.selectbox(
                    "Spare part", list(part_options), key=f"manage_replenish_part_select_v39_{replenish_area_filter}_{replenish_type_filter}"
                )
                part = part_options[selected_label]
                with st.container(border=True):
                    st.markdown(
                        f"**Part No.: {str(part.get('part_number') or 'Not specified').strip()} · Item No.: {part['part_no']} — {part['description']}**"
                    )
                    receipt_detail1, receipt_detail2, receipt_detail3 = st.columns(3)
                    receipt_detail1.metric("On hand", int(part["qty_on_hand"]))
                    receipt_detail2.metric("Available", int(part["available_qty"]))
                    receipt_detail3.metric("Storage bin", str(part.get("location") or "Unassigned"))
                    st.caption(
                        f"Area: {part.get('area', 'General')} · Spare type: {'Critical' if str(part.get('spare_type') or 'NORMAL').upper() == 'CRITICAL' else 'Normal'} · Maker: {part.get('maker') or 'Not specified'} · Supplier: {part.get('supplier') or 'Not specified'}"
                    )
                with st.form("manage_replenish_existing", clear_on_submit=True):
                    receipt_qty = st.number_input("Quantity received", min_value=1, step=1, value=1)
                    receipt_ref = st.text_input("PO / delivery / receiving reference")
                    receipt_notes = st.text_input("Receipt notes")
                    receipt_submit = st.form_submit_button("Record stock receipt", type="primary", width="stretch")
                if receipt_submit:
                    try:
                        _require_area_scope(user, int(part["area_id"]))
                        receive_stock(part_id=int(part["id"]), quantity=int(receipt_qty), actor_user_id=int(user["id"]), reference_no=receipt_ref, notes=receipt_notes)
                        st.success(f"Stock receipt recorded for {part['part_no']}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not record stock receipt: {type(exc).__name__}: {exc}")

    with tabs[1]:
        st.subheader("Edit part master details / remove from active inventory")
        allowed_ids = accessible_area_ids(user)
        if role == "ADMIN":
            all_parts = fetch_all("SELECT p.*, COALESCE(a.area_name,p.area) AS area_master_name, COALESCE(a.spare_type,p.spare_type) AS area_master_spare_type FROM parts p LEFT JOIN areas a ON a.id=p.area_id ORDER BY p.active DESC, a.area_name, a.spare_type, p.part_no")
        elif allowed_ids:
            marks = ",".join(["%s"] * len(allowed_ids))
            all_parts = fetch_all("SELECT p.*, COALESCE(a.area_name,p.area) AS area_master_name, COALESCE(a.spare_type,p.spare_type) AS area_master_spare_type FROM parts p LEFT JOIN areas a ON a.id=p.area_id WHERE p.area_id IN (" + marks + ") ORDER BY p.active DESC, a.area_name, a.spare_type, p.part_no", tuple(allowed_ids))
        else:
            all_parts = []
        if not all_parts:
            st.info("No parts are registered in your assigned areas.")
            return
        edit_area_names = sorted({str(p.get("area_master_name") or p.get("area") or "General") for p in all_parts}, key=str.casefold)
        efilter1, efilter2, efilter3 = st.columns([1.15, 1.0, 2.0])
        with efilter1:
            edit_area_filter = st.selectbox("Area", ["All areas"] + edit_area_names, key="manage_edit_area_filter")
        with efilter2:
            edit_type_filter = st.selectbox(
                "Spare type", ["All types", "NORMAL", "CRITICAL"],
                format_func=lambda x: {"All types": "All types", "NORMAL": "Normal spare", "CRITICAL": "Critical spare"}[x],
                key="manage_edit_type_filter",
            )
        with efilter3:
            edit_search = st.text_input("Search Item No., Part No., description, maker, machine, supplier or bin", key="manage_edit_search")
        edit_q = edit_search.strip().casefold()
        filtered_edit_parts = [
            p for p in all_parts
            if (edit_area_filter == "All areas" or str(p.get("area_master_name") or p.get("area") or "General") == edit_area_filter)
            and (edit_type_filter == "All types" or str(p.get("area_master_spare_type") or p.get("spare_type") or "NORMAL").upper() == edit_type_filter)
            and (not edit_q or edit_q in " ".join(str(p.get(k, "")) for k in ("part_no", "description", "maker", "part_number", "machine_used", "supplier", "location", "area_master_name", "area_master_spare_type", "machine_status")).casefold())
        ]
        editor_options = {f"{'ACTIVE' if p['active'] else 'INACTIVE'} | {p.get('area_master_name',p.get('area','General'))} | {'Critical' if str(p.get('area_master_spare_type',p.get('spare_type','NORMAL'))).upper() == 'CRITICAL' else 'Normal'} | {p['part_no']} — {p['description']}": p for p in filtered_edit_parts}
        if not editor_options:
            st.info("No spare parts match the selected area, spare type and search text.")
        else:
            chosen = st.selectbox("Select a part", list(editor_options), key="manage_edit_select")
            part = editor_options[chosen]
            edit_areas = {area_label(a): a for a in area_rows}
            part_area_label = next((label for label, a in edit_areas.items() if int(a["id"]) == int(part.get("area_id") or -1)), None)
            if part_area_label is None:
                st.warning("This part is assigned to an area outside your access. Ask Admin to reassign it.")
                return
            with st.form(f"manage_edit_master_{part['id']}"):
                col1, col2 = st.columns(2)
                with col1:
                    edit_part_no = st.text_input("Item number", value=str(part["part_no"]), key=f"edit_no_{part['id']}")
                    edit_desc = st.text_input("Part name / description", value=str(part["description"]), key=f"edit_desc_{part['id']}")
                    edit_area_label = st.selectbox("Area / spare type", list(edit_areas), index=list(edit_areas).index(part_area_label), key=f"edit_area_{part['id']}")
                    selected_edit_area = edit_areas[edit_area_label]
                    st.caption(f"Spare type: **{str(selected_edit_area['spare_type']).title()}**")
                    edit_machine = st.text_input("Machine used", value=str(part.get("machine_used") or ""), key=f"edit_machine_{part['id']}")
                    edit_maker = st.text_input("Maker / manufacturer", value=str(part.get("maker") or ""), key=f"edit_maker_{part['id']}")
                    edit_part_number = st.text_input("Maker part number / model", value=str(part.get("part_number") or ""), key=f"edit_model_{part['id']}")
                with col2:
                    edit_location = st.text_input("Storage location / bin", value=str(part.get("location") or "Unassigned"), key=f"edit_location_{part['id']}")
                    edit_supplier = st.text_input("Supplier", value=str(part.get("supplier") or ""), key=f"edit_supplier_{part['id']}")
                    edit_lead_time = st.text_input("Lead time", value=str(part.get("lead_time") or ""), key=f"edit_lead_{part['id']}")
                    edit_maintaining = st.number_input("Maintaining quantity", min_value=0, step=1, value=int(part.get("maintaining_qty") or 0), key=f"edit_maintaining_{part['id']}")
                    edit_order_point = st.number_input("Order point / stock alert threshold", min_value=0, step=1, value=int(part.get("order_point", part.get("min_qty", 0)) or 0), key=f"edit_order_point_{part['id']}")
                    edit_order_quantity = st.number_input("Usual order quantity", min_value=0, step=1, value=int(part.get("order_quantity") or 0), key=f"edit_order_qty_{part['id']}")
                    currencies = ["PHP", "JPY", "USD", "CNY", "EUR", "SGD"]
                    curr_currency = str(part.get("unit_cost_currency") or "PHP")
                    curr_options = list(dict.fromkeys(currencies + [curr_currency]))
                    edit_currency = st.selectbox("Cost currency", curr_options, index=curr_options.index(curr_currency), key=f"edit_currency_{part['id']}")
                    edit_cost = st.number_input("Unit cost", min_value=0.0, step=10.0, value=float(part.get("unit_cost") or 0), key=f"edit_cost_{part['id']}")
                    status_options = ["Active", "Inactive", "Repair", "Decommissioned"]
                    old_status = str(part.get("machine_status") or "Active")
                    edit_status = st.selectbox("Machine status", status_options, index=status_options.index(old_status if old_status in status_options else "Active"), key=f"edit_machine_status_{part['id']}")
                    keep_active = st.checkbox("Keep part in active inventory (untick to deactivate without deleting history)", value=bool(part["active"]), key=f"edit_active_{part['id']}")
                    edit_remarks = st.text_area("Remarks", value=str(part.get("remarks") or ""), key=f"edit_remarks_{part['id']}")
                edit_submit = st.form_submit_button("Save part details", type="primary", width="stretch")
            if edit_submit:
                try:
                    selected_edit_area = edit_areas[edit_area_label]
                    _require_area_scope(user, int(selected_edit_area["id"]))
                    edit_part(part_id=int(part["id"]), part_no=edit_part_no, description=edit_desc,
                              area=str(selected_edit_area["area_name"]), area_id=int(selected_edit_area["id"]),
                              spare_type=str(selected_edit_area["spare_type"]), location=edit_location,
                              maker=edit_maker, part_number=edit_part_number, machine_used=edit_machine, lead_time=edit_lead_time,
                              maintaining_qty=int(edit_maintaining), order_point=int(edit_order_point), order_quantity=int(edit_order_quantity),
                              unit_cost=float(edit_cost), unit_cost_currency=edit_currency, supplier=edit_supplier, remarks=edit_remarks,
                              machine_status=edit_status, active=keep_active, actor_user_id=int(user["id"]))
                    st.success("Part details updated. Stock transaction and request history remain intact.")
                    st.rerun()
                except pymysql.err.IntegrityError:
                    st.error("That item number is already used by another part.")
                except Exception as exc:
                    st.error(f"Could not update part: {type(exc).__name__}: {exc}")

            st.divider()
            st.subheader("Physical inventory count")
            st.write(f"Current recorded on-hand quantity: **{int(part['qty_on_hand'])}**. This sets the verified physical quantity, not an additional receipt.")
            with st.form(f"manage_stocktake_{part['id']}"):
                counted_qty = st.number_input("Verified physical quantity", min_value=0, step=1, value=int(part["qty_on_hand"]), key=f"count_qty_{part['id']}")
                count_ref = st.text_input("Inventory count / adjustment reference", key=f"count_ref_{part['id']}")
                count_notes = st.text_input("Count notes / reason", key=f"count_notes_{part['id']}")
                count_confirm = st.checkbox("I verified this quantity by physical inventory count.", key=f"count_confirm_{part['id']}")
                count_submit = st.form_submit_button("Apply physical count", type="primary")
            if count_submit:
                if not count_confirm:
                    st.error("Confirm that a physical count was done before adjusting inventory.")
                else:
                    try:
                        _require_area_scope(user, int(part["area_id"]))
                        delta = adjust_physical_stock(part_id=int(part["id"]), new_quantity=int(counted_qty), actor_user_id=int(user["id"]), reference_no=count_ref, notes=count_notes)
                        st.success(f"Physical count saved. Stock delta: {delta:+d} units.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not apply physical count: {type(exc).__name__}: {exc}")

    with tabs[2]:
        st.subheader("Permanently delete a spare part")
        st.caption("Admin, PIC, and Engineer can delete parts within their allowed area scope. Your password, an exact part-number match, and the confirmation checkbox are required.")
        st.warning(
            "This permanently removes the selected part, stock transactions, and closed withdrawal records. "
            "Related audit entries are retained but detached from deleted requests. Requests pending engineer approval "
            "or physical release block deletion. If you only need to stop using a part, use Edit Parts / Inventory Count "
            "and untick its active-inventory checkbox instead."
        )
        delete_area_scope = accessible_area_ids(user, include_inactive=True)
        if role == "ADMIN":
            delete_parts = fetch_all(
                "SELECT p.id, p.part_no, p.description, p.area_id, p.qty_on_hand, p.active, "
                "COALESCE(a.area_name,p.area) AS area_name, COALESCE(a.spare_type,p.spare_type) AS spare_type "
                "FROM parts p LEFT JOIN areas a ON a.id=p.area_id "
                "ORDER BY p.active DESC, a.area_name, a.spare_type, p.part_no"
            )
        elif delete_area_scope:
            marks = ",".join(["%s"] * len(delete_area_scope))
            delete_parts = fetch_all(
                "SELECT p.id, p.part_no, p.description, p.area_id, p.qty_on_hand, p.active, "
                "COALESCE(a.area_name,p.area) AS area_name, COALESCE(a.spare_type,p.spare_type) AS spare_type "
                "FROM parts p LEFT JOIN areas a ON a.id=p.area_id WHERE p.area_id IN (" + marks + ") "
                "ORDER BY p.active DESC, a.area_name, a.spare_type, p.part_no",
                tuple(delete_area_scope),
            )
        else:
            delete_parts = []
        delete_part_options = {
            f"{'ACTIVE' if bool(p['active']) else 'INACTIVE'} | {p['area_name']} — {str(p['spare_type']).title()} spare (Area ID {p['area_id']}) | {p['part_no']} — {p['description']} | on hand: {p['qty_on_hand']}": p
            for p in delete_parts
        }
        if not delete_part_options:
            st.info("No spare parts are available in your managed areas to delete.")
        else:
            delete_selected_label = st.selectbox("Select part to delete", list(delete_part_options), key="manage_delete_part_select")
            delete_part_row = delete_part_options[delete_selected_label]
            related_requests = fetch_all(
                "SELECT request_no, status FROM withdrawal_requests WHERE part_id=%s ORDER BY created_at DESC LIMIT 20",
                (int(delete_part_row["id"]),),
            )
            tx_summary = fetch_one("SELECT COUNT(*) AS n FROM stock_transactions WHERE part_id=%s", (int(delete_part_row["id"]),)) or {"n": 0}
            st.caption(
                f"Selected: part ID {delete_part_row['id']} · on hand {delete_part_row['qty_on_hand']} · "
                f"{int(tx_summary.get('n') or 0)} stock transaction(s) · {len(related_requests)} recent request record(s) shown."
            )
            blocking_requests = fetch_all(
                "SELECT request_no, status FROM withdrawal_requests WHERE part_id=%s "
                "AND status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE','PENDING_PIC') ORDER BY created_at DESC",
                (int(delete_part_row["id"]),),
            )
            if blocking_requests:
                st.error("This part has a request awaiting approval or physical release. Resolve the open request before deletion.")
            with st.form(f"delete_part_form_{delete_part_row['id']}"):
                st.markdown(f"Type **{delete_part_row['part_no']}** exactly to confirm.")
                typed_part_no = st.text_input("Part number confirmation", key=f"delete_part_typed_{delete_part_row['id']}")
                confirm_delete_part = st.checkbox("I understand this permanently deletes the selected part and its related transaction/request history.", key=f"delete_part_confirm_{delete_part_row['id']}")
                deletion_password = st.text_input("Your current password", type="password", key=f"delete_part_pw_{delete_part_row['id']}")
                submit_delete_part = st.form_submit_button("Permanently delete spare part", type="primary", disabled=bool(blocking_requests), width="stretch")
            if submit_delete_part:
                try:
                    if not confirm_delete_part:
                        raise ValueError("Tick the confirmation checkbox before deletion.")
                    if typed_part_no.strip().casefold() != str(delete_part_row["part_no"]).strip().casefold():
                        raise ValueError("The typed part number does not match the selected part.")
                    if str(user.get("role", "")).upper() != "ADMIN" and int(delete_part_row["area_id"]) not in set(accessible_area_ids(user, include_inactive=True)):
                        raise PermissionError("You do not have access to this spare-parts area.")
                    current_auth = fetch_one("SELECT password_hash, role FROM users WHERE id=%s AND active=1", (int(user["id"]),))
                    if not current_auth or str(current_auth.get("role", "")).upper() not in ("ADMIN", "PIC", "ENGINEER") or not verify_password(deletion_password, current_auth["password_hash"]):
                        raise ValueError("Your current password is incorrect.")
                    result = delete_part(part_id=int(delete_part_row["id"]), actor_user_id=int(user["id"]))
                    st.success(f"Deleted {result['part_no']} — {result['description']}. Removed {result['transactions_deleted']} stock transaction(s) and {result['requests_deleted']} request record(s).")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Part deletion blocked or failed: {type(exc).__name__}: {exc}")

def data_migration_page(user: dict) -> None:
    st.title("Legacy Inventory Data Migration")
    st.caption("Import a legacy spare-parts Excel export. Select an area name first, then choose Normal or Critical spare to merge the workbook into that area/type combination.")
    uploaded = st.file_uploader("Choose old system Excel export (.xlsx)", type=["xlsx"], key="legacy_inventory_upload")
    filename = uploaded.name if uploaded else ""
    default_area = "CS" if "CS" in filename.upper() else ("RC" if "RC" in filename.upper() else ("TS" if "TS" in filename.upper() else "General"))
    default_type = "CRITICAL" if "CRITICAL" in filename.upper() else "NORMAL"
    area_rows = fetch_all("SELECT id, area_name, spare_type, active FROM areas WHERE active=1 ORDER BY area_name, spare_type, id")
    area_mode = st.radio("Destination", ["Use an existing area", "Create a new area"], horizontal=True, key="legacy_area_mode")
    selected_area_id = None
    create_new_area = area_mode == "Create a new area"

    if not create_new_area and area_rows:
        area_names = sorted({str(a["area_name"]) for a in area_rows})
        suggested_area = next((name for name in area_names if name.casefold() == default_area.casefold()), area_names[0])
        selected_area_name = st.selectbox("Select area", area_names, index=area_names.index(suggested_area), key="legacy_target_area_name")
        area = selected_area_name
        spare_type = st.selectbox(
            "Spare type to merge into this area",
            ["NORMAL", "CRITICAL"],
            index=1 if default_type == "CRITICAL" else 0,
            format_func=lambda x: "Normal spare" if x == "NORMAL" else "Critical spare",
            key="legacy_target_spare_type",
        )
        matching_area_rows = [
            a for a in area_rows
            if str(a["area_name"]).casefold() == selected_area_name.casefold()
            and str(a["spare_type"]).upper() == spare_type
        ]
        if matching_area_rows:
            # If old data contains duplicate rows with the same name and type,
            # deterministically merge into the first active matching record.
            selected_area_id = int(sorted(matching_area_rows, key=lambda a: int(a["id"]))[0]["id"])
            st.caption(f"Destination: **{area} — {'Critical' if spare_type == 'CRITICAL' else 'Normal'} spare**.")
        else:
            st.info(f"No existing {'Critical' if spare_type == 'CRITICAL' else 'Normal'} spare record exists under '{area}'. Import will create that area/type combination and merge the workbook into it.")
    else:
        if not create_new_area and not area_rows:
            st.info("No active areas exist yet. Enter a new area below.")
            create_new_area = True
        area = st.text_input("New area name *", value=default_area, key="legacy_import_new_area")
        spare_type = st.selectbox("Spare type for this new area", ["NORMAL", "CRITICAL"], index=1 if default_type == "CRITICAL" else 0, format_func=lambda x: "Normal spare" if x == "NORMAL" else "Critical spare", key="legacy_import_new_type")

    if not uploaded:
        st.info("For legacy Excel exports, the importer reads current on-hand quantity from a recognized stock column such as 'Remaining Qty' or 'After Qty', 'Maintaining Qty' as the maintaining target, and 'Order Point' as the stock alert threshold.")
        return
    try:
        from legacy_migration import parse_legacy_xlsx, import_legacy_rows
        parsed = parse_legacy_xlsx(uploaded.getvalue())
    except Exception as exc:
        st.error(f"Could not read workbook: {type(exc).__name__}: {exc}")
        return
    rows = parsed["rows"]
    st.success(f"Detected sheet '{parsed['sheet']}' with {len(rows)} unique part rows.")
    stock_source = next((str(r.get("stock_qty_source") or "").strip() for r in rows if r.get("stock_qty_source")), "current stock quantity")
    preview = [{"Source Item No.": r.get("source_item_no") or r["part_no"], "App Item No.": r["part_no"], "Part Name": r["description"], "Maker": r["maker"], "Part Number": r["part_number"], "Maintaining Qty": r["maintaining_qty"], "Order Point": r["order_point"], f"Current stock ({stock_source})": r["qty_on_hand"], "Supplier": r["supplier"], "Location": r["location"]} for r in rows]
    st.dataframe(preview[:100], width="stretch", hide_index=True)
    duplicate_source_ids = sum(1 for r in rows if (r.get("source_item_no") or r["part_no"]) != r["part_no"])
    if duplicate_source_ids:
        st.warning(f"{duplicate_source_ids} row(s) reuse an Item No. inside this workbook. They are preserved with a unique App Item No. suffix instead of being silently dropped.")
    st.info("Stock quantity is read from the detected current-stock column (including 'Remaining Qty'). Re-importing a prior bad import can repair zero-stock rows only when they have no stock transactions or withdrawal requests. If the same legacy Item No. already exists in another area, the app will prefix the destination area because app Item Nos. must be unique across the database. Existing rows with transaction/request history are protected from automatic quantity changes.")
    if parsed["warnings"]:
        with st.expander(f"Import warnings ({len(parsed['warnings'])})"):
            for warning in parsed["warnings"]:
                st.warning(warning)
    destination = f"{area.strip()} — {'Critical' if spare_type == 'CRITICAL' else 'Normal'} spare"
    if selected_area_id is None and not create_new_area:
        destination += " (existing area name; type record will be created if missing)"
    elif create_new_area:
        destination = f"new area '{area.strip()}' — {'Critical' if spare_type == 'CRITICAL' else 'Normal'} spare"
    st.caption(f"Import destination: **{destination}**. Only new item numbers are inserted; existing item numbers are skipped and current stock is not overwritten except safe zero-stock repairs.")
    confirm = st.checkbox("I reviewed the preview. Import new items and opening quantities, repair safe zero-stock imports, and skip existing rows with activity.", key="legacy_import_confirm")
    if st.button("Import / Repair Legacy Spare Parts", type="primary", disabled=not confirm, width="stretch"):
        try:
            if not area.strip():
                raise ValueError("Enter the area name before importing.")
            result = import_legacy_rows(rows, area=area, spare_type=spare_type, actor_user_id=int(user["id"]), source_name=filename, area_id=selected_area_id, create_new_area=create_new_area)
            st.success(f"Migration completed: {result['inserted']} inserted, {result.get('repaired_zero_stock', 0)} previous zero-stock rows repaired, {result.get('namespaced_cross_area_items', 0)} item numbers prefixed to resolve cross-area duplicates, {result['skipped_existing']} existing rows skipped, {result['source_rows']} source rows. Area: {result['area']}; type: {result['spare_type']}.")
            if result.get("protected_with_history", 0):
                st.warning(f"{result['protected_with_history']} matching zero-stock row(s) were not changed because stock transactions or withdrawal requests already exist. Review these rows manually to protect inventory history.")
            st.info("Imported/repaired quantities are treated as opening stock only when no activity exists. This workbook is a current-stock export, not a transaction history, so old receipts/issues cannot be reconstructed from it alone.")
        except Exception as exc:
            st.error(f"Migration failed; database transaction was rolled back where supported: {type(exc).__name__}: {exc}")

def request_page(user: dict) -> None:
    st.title("Request Spare Parts Withdrawal")
    parts = load_inventory(user)
    if not parts:
        st.warning("No active spare parts are available in your assigned areas. Ask Admin to assign areas or ask the PIC to register stock.")
        return

    # Keep the area selector pure (area name only); the separate type selector
    # below decides which spare type's parts are shown within that named area.
    area_names = sorted({str(p.get("area") or "General") for p in parts})
    chosen_area_name = st.selectbox("Area", area_names, key="withdraw_area_name")
    type_options = ["NORMAL", "CRITICAL"]
    types_in_area = {str(p.get("spare_type") or "NORMAL").upper() for p in parts if str(p.get("area") or "General") == chosen_area_name}
    default_type_index = 1 if "NORMAL" not in types_in_area and "CRITICAL" in types_in_area else 0
    chosen_type = st.selectbox(
        "Spare type",
        type_options,
        index=default_type_index,
        format_func=lambda x: "Normal spare" if x == "NORMAL" else "Critical spare",
        key="withdraw_spare_type",
    )
    area_type_parts = [
        p for p in parts
        if str(p.get("area") or "General") == chosen_area_name
        and str(p.get("spare_type") or "NORMAL").upper() == chosen_type
    ]
    if not area_type_parts:
        st.warning(f"No {('Critical' if chosen_type == 'CRITICAL' else 'Normal').lower()} spare parts are registered under area '{chosen_area_name}'. Choose the other spare type or ask the PIC to register the parts.")
        return
    eligible = [p for p in area_type_parts if int(p["available_qty"]) > 0]
    if not eligible:
        st.warning(f"There are no parts with available stock in {chosen_area_name} — {'Critical' if chosen_type == 'CRITICAL' else 'Normal'} spare. Contact the Spare Parts PIC to review stock or replenish spares.")
        return

    # Put the maker/model Part No. first so native selectbox search follows the
    # identifiers operators normally use. Keep the internal Item No. secondary.
    choices = {
        f"Part No.: {str(p.get('part_number') or 'Not specified').strip()} | Item No.: {p['part_no']} — {p['description']} | Available: {p['available_qty']} | Bin: {p['location']}": p
        for p in eligible
    }
    st.caption("Search the spare-part list by Part No. (manufacturer/model number), Item No., or description.")
    selected = st.selectbox("Spare part", list(choices), key=f"withdraw_part_{chosen_area_name}_{chosen_type}")
    part = choices[selected]
    with st.container(border=True):
        st.markdown(f"**Part No.: {str(part.get('part_number') or 'Not specified').strip()} · Item No.: {part['part_no']} — {part['description']}**")
        machine_used_detail = str(part.get("machine_used") or "Not specified").strip()
        st.caption(f"Machine used: {machine_used_detail}")
        details_col1, details_col2, details_col3 = st.columns(3)
        details_col1.metric("Available to request", int(part["available_qty"]))
        details_col2.metric("On hand", int(part["qty_on_hand"]))
        details_col3.metric("Reserved", int(part["reserved_qty"]))
        st.caption(f"Area: {part.get('area', 'General')} · Spare type: {'Critical' if str(part.get('spare_type') or 'NORMAL').upper() == 'CRITICAL' else 'Normal'} · Bin: {part['location']} · Supplier: {part['supplier']}")
        st.caption(f"Unit cost: {str(part.get('unit_cost_currency') or 'PHP').upper()} {Decimal(str(part['unit_cost'])):,.2f}")
    # Use part-specific widget keys so changing the selected spare cannot carry
    # over quantity, machine, work order, reason, or confirmation from another part.
    part_widget_suffix = str(int(part["id"]))
    with st.form("withdraw_request", clear_on_submit=True):
        qty = st.number_input(
            "Requested quantity", min_value=1, max_value=max(1, int(part["available_qty"])),
            value=1, step=1, key=f"withdraw_qty_{part_widget_suffix}"
        )
        machine = st.text_input(
            "Machine / equipment number *", placeholder="e.g. MC-001",
            key=f"withdraw_machine_{part_widget_suffix}"
        )
        work_order = st.text_input(
            "Maintenance work order / job reference", placeholder="e.g. WO-2026-001",
            key=f"withdraw_work_order_{part_widget_suffix}"
        )
        reason = st.text_area(
            "Reason for withdrawal *", placeholder="Describe the breakdown, PM activity, or replacement need.",
            key=f"withdraw_reason_{part_widget_suffix}"
        )
        confirm = st.checkbox(
            "I confirm this request is for the stated machine and maintenance purpose.",
            key=f"withdraw_confirm_{part_widget_suffix}"
        )
        submit = st.form_submit_button("Submit withdrawal request", type="primary", width="stretch")
    if submit:
        if not confirm:
            st.error("Please confirm the request details before submitting.")
            return
        try:
            _require_area_scope(user, int(part["area_id"]))
            request_no, mail_error = create_withdrawal_request(requestor_id=int(user["id"]), part_id=int(part["id"]), quantity=int(qty), machine_no=machine, reason=reason, work_order=work_order)
            st.success(f"Request {request_no} was saved. An authorized Engineer or Admin must review it in the system under Engineer Approval.")
            st.session_state["last_request_no"] = request_no
        except Exception as exc:
            st.error(f"Request was not submitted: {exc}")

def _format_dt(value) -> str:
    if not value:
        return ""
    return value.strftime("%Y-%m-%d %H:%M:%S") if hasattr(value, "strftime") else str(value)


def request_details_table(rows: list[dict]) -> None:
    if not rows:
        st.info("No requests to display.")
        return
    status_labels = {
        "PENDING_ENGINEER": "Pending Engineer Approval",
        "APPROVED_AWAITING_RELEASE": "ENGINEER APPROVED — Awaiting Physical Release",
        "REJECTED": "Rejected",
        "RELEASED": "Awaiting Requestor Confirmation",
        "COMPLETED": "Completed",
        "PARTIALLY_RELEASED": "Partially Released",
        "CANCELLED": "Cancelled",
    }
    table_rows = []
    for r in rows:
        confirmed_at = r.get("requestor_confirmed_at")
        table_rows.append({
            "Request ID": r["request_no"], "Date": _format_dt(r.get("created_at")), "Requestor": r["requestor_name"],
            "Area": str(r.get("part_area", "General")), "Type": str(r.get("part_spare_type", "NORMAL")).title(),
            "Part No.": r["part_no"], "Description": r["part_description"], "Qty Requested": r["qty_requested"],
            "Qty Released": r["qty_released"], "Machine Used": r["machine_no"], "Work Order": r["work_order"],
            "Status": status_labels.get(str(r["status"]).upper(), str(r["status"])),
            "Engineer Approved By": r.get("engineer_approved_by") or "",
            "Engineer Approved At": _format_dt(r.get("engineer_approved_at")),
            "Receipt Confirmed At": _format_dt(confirmed_at),
            "Receipt Confirmed By": r.get("requestor_confirmed_by_name") or ("Requestor" if confirmed_at else ""),
            "Rejected Stage": r.get("rejected_stage") or "", "Rejection Reason": r.get("rejection_reason") or "",
            "Reason for Withdrawal": r.get("reason") or "",
        })
    st.dataframe(table_rows, width="stretch", hide_index=True)


@st.fragment(run_every="30s")
def my_requests_page(user: dict) -> None:
    st.title("Withdrawal Requests")
    mine = user["role"] == "REQUESTOR"
    rows = load_requests(user, mine_only=mine)
    statuses = ["All"] + sorted({str(r["status"]) for r in rows})
    status_filter = st.selectbox("Status filter", statuses)
    view = rows if status_filter == "All" else [r for r in rows if r["status"] == status_filter]
    request_details_table(view)
    # Receipt confirmation is centralized on Release Approved Parts so that the
    # requestor's final acknowledgment and Arduino relock are one clear action.


@st.fragment(run_every="30s")
def approvals_page(user: dict) -> None:
    st.title("Engineer Approval")
    st.caption(
        "Review and approve or reject withdrawal requests directly in this application. "
        "The approval queue is shared across areas for authorized Engineer/Admin accounts, "
        "so an assigned inventory-area filter will not hide requests awaiting a decision. "
        "Approvals are recorded in the system; no email inbox is used for approval decisions."
    )
    pending_tab, status_tab = st.tabs(["Pending Approvals", "Status"])

    rows = load_requests(user, mine_only=False, include_all_areas=(str(user.get("role") or "").upper() == "ENGINEER"))
    pending = [row for row in rows if str(row.get("status") or "").upper() == "PENDING_ENGINEER"]
    can_decide = str(user.get("role") or "").upper() in ("ENGINEER", "ADMIN")

    with pending_tab:
        st.subheader("Spare withdrawal requests awaiting your decision")
        st.metric("Pending requests", len(pending))
        st.caption("This list refreshes automatically about every 30 seconds. Requests disappear after an Engineer/Admin records an in-app decision.")
        if str(user.get("role") or "").upper() == "ADMIN":
            st.info("Admin override is enabled: Admin and Engineer accounts can approve or reject withdrawal requests here.")
        if not pending:
            st.success("There are no withdrawal requests waiting for Engineer approval.")
        else:
            for req in pending:
                req_id = int(req["id"])
                area_label_text = f"{req.get('part_area', 'General')} — {str(req.get('part_spare_type') or 'NORMAL').title()}"
                with st.container(border=True):
                    head = st.columns([2, 1, 1, 1])
                    head[0].markdown(f"**{req['request_no']}**")
                    head[1].markdown(f"**Requestor**\n{req.get('requestor_name') or 'Unknown'}")
                    head[2].markdown(f"**Area / type**\n{area_label_text}")
                    head[3].markdown(f"**Qty requested**\n{int(req.get('qty_requested') or 0)}")
                    st.markdown(f"**Spare:** {req.get('part_no', '')} — {req.get('part_description', '')}")
                    details = st.columns(3)
                    details[0].write(f"**Date:** {req.get('created_at', '')}")
                    details[1].write(f"**Machine:** {req.get('machine_no') or '—'}")
                    details[2].write(f"**Work order:** {req.get('work_order') or '—'}")
                    st.write(f"**Reason for withdrawal:** {req.get('reason') or '—'}")
                    rejection_reason = st.text_input(
                        "Rejection reason (optional)",
                        key=f"engineer_reject_reason_{req_id}",
                        placeholder="Optional note explaining why this request is rejected",
                        disabled=not can_decide,
                    )
                    approve_col, reject_col, _ = st.columns([1, 1, 4])
                    if approve_col.button("Approve Request", key=f"engineer_approve_{req_id}", type="primary", disabled=not can_decide, width="stretch"):
                        try:
                            resulting_status, door_result = decide_engineer_withdrawal_request(
                                request_no=str(req["request_no"]), decision="APPROVE", actor_user_id=int(user["id"]),
                                return_door_result=True,
                            )
                            st.session_state["engineer_approval_notice"] = (
                                f"Request {req['request_no']} approved. It is now awaiting physical release by an authorized Admin, PIC, or Engineer; stock is deducted only when the physical release is recorded."
                            )
                            if door_result and door_result.get("ok"):
                                st.session_state["engineer_approval_door_notice"] = ("success", "Arduino door unlock command confirmed.")
                            elif door_result and door_result.get("skipped"):
                                st.session_state["engineer_approval_door_notice"] = ("info", "Door integration is disabled. The request is approved; the existing RFID access remains available.")
                            else:
                                st.session_state["engineer_approval_door_notice"] = ("warning", f"Request is approved, but the Arduino unlock command did not succeed: {(door_result or {}).get('message', 'door result unavailable')}. Check Admin → Arduino Door and logs.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Could not approve {req['request_no']}: {exc}")
                    if reject_col.button("Reject Request", key=f"engineer_reject_{req_id}", disabled=not can_decide, width="stretch"):
                        try:
                            decide_engineer_withdrawal_request(
                                request_no=str(req["request_no"]), decision="REJECT", actor_user_id=int(user["id"]), rejection_reason=rejection_reason
                            )
                            st.session_state["engineer_approval_notice"] = f"Request {req['request_no']} rejected."
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Could not reject {req['request_no']}: {exc}")
        notice = st.session_state.pop("engineer_approval_notice", None)
        if notice:
            st.success(notice)
        door_notice = st.session_state.pop("engineer_approval_door_notice", None)
        if door_notice:
            kind, door_message = door_notice
            if kind == "success":
                st.success(door_message)
            elif kind == "warning":
                st.warning(door_message)
            else:
                st.info(door_message)

    with status_tab:
        st.subheader("System approval and withdrawal status")
        st.caption(
            "All Engineer approvals and rejections are performed in this application. No email inbox is monitored for approval decisions. "
            "Status meanings: Awaiting Physical Release = Engineer approved; Awaiting Requestor Confirmation = an authorized Admin, PIC, or Engineer recorded the full physical issue and the original requestor still needs to confirm receipt; Completed = the requestor confirmed receipt and the workflow is finished. "
            "The table shows the final confirmation time and user when complete."
        )
        request_details_table(rows)


@st.fragment(run_every="15s")
def release_page(user: dict) -> None:
    role = str(user.get("role", "")).upper()
    if role in ("ADMIN", "PIC", "ENGINEER"):
        st.title("Release Approved Parts")
        st.caption("Admin, PIC, and Engineer accounts can record the actual physical quantity handed over for an Engineer-approved request. Stock is deducted here; after that, the original requestor confirms receipt below. This permission is limited to physical release and does not grant additional PIC inventory-management access.")
        sql = ("SELECT r.*, p.part_no, p.description AS part_description, p.location, p.area_id, "
               "COALESCE(a.area_name,p.area) AS part_area, COALESCE(a.spare_type,p.spare_type) AS part_spare_type, "
               "u.display_name AS requestor_name FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
               "JOIN users u ON u.id=r.requestor_id LEFT JOIN areas a ON a.id=p.area_id WHERE r.status='APPROVED_AWAITING_RELEASE'")
        params: tuple = ()
        # Engineer approval is cross-area, so the same authorized Engineer role
        # must be able to physically release those approved requests even when their
        # inventory-area assignment is narrower. PIC users remain area-scoped.
        if role == "PIC":
            ids = accessible_area_ids(user)
            if not ids:
                rows = []
            else:
                sql += " AND p.area_id IN (" + ",".join(["%s"]*len(ids)) + ")"
                params = tuple(ids)
                sql += " ORDER BY r.created_at"
                rows = fetch_all(sql, params)
        else:
            sql += " ORDER BY r.created_at"
            rows = fetch_all(sql, params)

        if not rows:
            st.success("No approved requests are waiting for physical release.")
        else:
            choices = {f"{r['request_no']} — {r['part_no']} {r['part_description']} — {int(r['qty_requested'])-int(r['qty_released'])} remaining — {r['requestor_name']}": r for r in rows}
            with st.form("release_parts"):
                choice = st.selectbox("Approved request", list(choices))
                request = choices[choice]
                remaining = int(request["qty_requested"]) - int(request["qty_released"])
                st.write(f"Requestor: **{request['requestor_name']}** · Area: **{request['part_area']}** · Type: **{request['part_spare_type']}**")
                st.write(f"Machine: **{request['machine_no']}** · Work order: **{request['work_order'] or 'Not provided'}**")
                st.write(f"Approved quantity: **{request['qty_requested']}** · Previously released: **{request['qty_released']}** · Remaining: **{remaining}**")
                qty = st.number_input("Actual quantity physically released", min_value=1, max_value=max(1, remaining), value=remaining, step=1)
                reference = st.text_input("Material withdrawal / release reference", placeholder="e.g. MIS-2026-0031")
                notes = st.text_input("Release notes")
                physically_handed_over = st.checkbox("I confirm these parts have physically been handed over.")
                submit = st.form_submit_button("Record Physical Release", type="primary")
            if submit:
                if not physically_handed_over:
                    st.error("Please confirm the physical handover before updating stock.")
                else:
                    try:
                        new_status = release_parts(request_no=request["request_no"], quantity=int(qty), actor_user_id=int(user["id"]), reference_no=reference, notes=notes)
                        if new_status == "RELEASED":
                            st.success(f"Physical release recorded and stock deducted by {int(qty)}. Status: Awaiting Requestor Confirmation.")
                        else:
                            st.success(f"Partial physical release recorded. Stock deducted by {int(qty)}; remaining quantity is still awaiting release.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Release was not recorded: {exc}")
    else:
        st.title("Confirm Released Parts")
        st.caption("Select a fully released withdrawal that you personally submitted. Your confirmation immediately marks the request Completed and dispatches the Arduino LOCK command. A newer Engineer approval made after your confirmation takes priority over a stale lock command.")

    # Requestor confirmation is presented on this page for all roles, but each account
    # sees only requests whose requestor_id matches that account. Admin/PIC/Engineer
    # can also access the specific physical-release controls above.
    try:
        own_rows = [r for r in load_requests(user, mine_only=False)
                    if int(r.get("requestor_id") or 0) == int(user["id"])
                    and str(r.get("status") or "").upper() == "RELEASED"
                    and r.get("requestor_confirmed_at") is None
                    and int(r.get("qty_released") or 0) >= int(r.get("qty_requested") or 0)]
    except Exception as exc:
        own_rows = []
        st.warning(f"Could not load your released requests: {type(exc).__name__}: {exc}")

    st.divider()
    if role in ("ADMIN", "PIC", "ENGINEER"):
        st.subheader("Confirm receipt of your own released parts")
    else:
        st.subheader("Confirm receipt")
    if not own_rows:
        st.info("You have no fully released requests waiting for your receipt confirmation.")
    else:
        confirm_choices = {
            f"{r['request_no']} — {r['part_no']} {r['part_description']} — {int(r['qty_released'])} pcs — {r.get('part_area') or 'General'}": r
            for r in own_rows
        }
        with st.form("requestor_confirm_receipt_form"):
            selected_label = st.selectbox("Released request", list(confirm_choices))
            selected = confirm_choices[selected_label]
            st.write(f"Area / type: **{selected.get('part_area') or 'General'} / {str(selected.get('part_spare_type') or 'NORMAL').title()}**")
            st.write(f"Machine used: **{selected.get('machine_no') or '—'}** · Reason: **{selected.get('reason') or '—'}**")
            receipt_check = st.checkbox("I confirm I have received the full quantity recorded as released for this request.")
            receipt_submit = st.form_submit_button("Confirm Receipt & Finish Request", type="primary")
        if receipt_submit:
            if not receipt_check:
                st.error("Please confirm receipt before submitting.")
            else:
                try:
                    result = confirm_parts_received(request_no=str(selected["request_no"]), actor_user_id=int(user["id"]))
                    if result.get("door_lock_queued"):
                        st.success(f"Request {selected['request_no']} is COMPLETED. Arduino LOCK command was dispatched immediately in the background.")
                    elif result.get("door_lock_sent"):
                        door_result = result.get("door_result") or {}
                        if door_result.get("ok"):
                            st.success(f"Request {selected['request_no']} is COMPLETED and the Arduino lock command was confirmed.")
                        elif door_result.get("skipped"):
                            st.success(f"Request {selected['request_no']} is COMPLETED. Door integration is disabled; RFID remains available.")
                        else:
                            st.warning(f"Request is COMPLETED, but the Arduino lock command failed: {door_result.get('message', 'unknown error')}. Check Administration → Arduino Door and logs.")
                    elif not result.get("door_managed_request"):
                        st.success(f"Request {selected['request_no']} is COMPLETED. No Arduino lock command was needed for this request.")
                    else:
                        st.success(f"Request {selected['request_no']} is COMPLETED. {result['remaining_door_requests']} other request(s) are still awaiting physical release or receipt confirmation, so the shared door will lock after the last outstanding request is completed.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not confirm receipt: {exc}")


def transactions_page(user: dict) -> None:
    st.title("Stock Transactions")
    st.caption(
        "Withdrawal-related stock movements are shown as WITHDRAWAL in the filters and table. "
        "Rows use the same core fields as the weekly withdrawal summary, with transaction-specific details retained."
    )
    movement_choices = {
        "All": None, "OPENING": "OPENING", "RECEIPT": "RECEIPT",
        "WITHDRAWAL": "ISSUE", "RETURN": "RETURN", "ADJUSTMENT": "ADJUSTMENT",
    }
    chosen_type = st.selectbox("Transaction type", list(movement_choices))
    limit = st.selectbox("Rows", [100, 250, 500, 1000], index=1)
    sql = ("SELECT t.created_at, t.movement_type, a.id AS area_id, COALESCE(a.area_name,p.area) AS area, "
           "COALESCE(a.spare_type,p.spare_type) AS spare_type, p.part_no, p.description, t.qty, t.reference_no, t.notes, "
           "COALESCE(actor.display_name, 'System') AS actor_name, COALESCE(req_user.display_name, '') AS requestor_name, "
           "COALESCE(r.request_no, '') AS request_no, r.qty_requested, r.machine_no, r.reason "
           "FROM stock_transactions t JOIN parts p ON p.id=t.part_id LEFT JOIN areas a ON a.id=p.area_id "
           "LEFT JOIN users actor ON actor.id=t.actor_user_id LEFT JOIN withdrawal_requests r ON r.id=t.request_id "
           "LEFT JOIN users req_user ON req_user.id=r.requestor_id ")
    clauses = []
    params: list = []
    movement_db_value = movement_choices[chosen_type]
    if movement_db_value:
        clauses.append("t.movement_type=%s")
        params.append(movement_db_value)
    if str(user.get("role", "")).upper() != "ADMIN":
        ids = accessible_area_ids(user)
        if not ids:
            st.info("No areas are assigned to your account.")
            return
        clauses.append("p.area_id IN (" + ",".join(["%s"]*len(ids)) + ")")
        params.extend(ids)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY t.created_at DESC LIMIT %s"
    params.append(int(limit))
    rows = fetch_all(sql, tuple(params))

    def movement_label(raw: object) -> str:
        value = str(raw or "").upper()
        return "WITHDRAWAL" if value == "ISSUE" else value

    display_rows = []
    for r in rows:
        movement = movement_label(r.get("movement_type"))
        requestor = r.get("requestor_name") or "—"
        reason = str(r.get("reason") or "").strip()
        reference = str(r.get("reference_no") or "").strip()
        if movement != "WITHDRAWAL":
            # For movements unrelated to a withdrawal request, keep the main
            # withdrawal-summary columns present and put transaction notes in the
            # reason field; transaction quantity and actor remain explicit extras.
            reason = str(r.get("notes") or "").strip()
            if not reason and reference:
                reason = f"Reference: {reference}"
        display_rows.append({
            # First seven columns mirror the weekly email withdrawal summary.
            "Date": _format_dt(r.get("created_at")),
            "Requestor": requestor,
            "Area": str(r.get("area") or "General"),
            "Type": str(r.get("spare_type") or "NORMAL").title(),
            "Qty Requested": int(r.get("qty_requested") or 0) if r.get("request_no") else None,
            "Machine Used": str(r.get("machine_no") or "—"),
            "Reason for Withdrawal": reason or "—",
            # Keep stock-ledger fields as extras so different transaction types
            # remain distinguishable and the actual movement quantity is not lost.
            "Transaction Type": movement,
            "Transaction Qty": int(r.get("qty") or 0),
            "Item No.": str(r.get("part_no") or ""),
            "Description": str(r.get("description") or ""),
            "Reference": reference,
            "Actor": str(r.get("actor_name") or "System"),
        })
    if not display_rows:
        st.info("No stock transactions match the selected filter.")
    else:
        st.dataframe(display_rows, width="stretch", hide_index=True)

    output = io.StringIO()
    writer = csv.writer(output)
    columns = ["Date", "Requestor", "Area", "Type", "Qty Requested", "Machine Used",
               "Reason for Withdrawal", "Transaction Type", "Transaction Qty", "Item No.", "Description", "Reference", "Actor"]
    writer.writerow(columns)
    for row in display_rows:
        writer.writerow([row.get(col, "") for col in columns])
    st.download_button("Download transaction CSV", output.getvalue().encode("utf-8-sig"), "stock_transactions.csv", "text/csv")

def reports_page(user: dict) -> None:
    st.title("Inventory Reports")
    parts = load_inventory(user)
    overall = stock_availability_metrics(parts)
    area_rows = accessible_area_records(user)

    inventory_tab, withdrawal_tab = st.tabs(["Inventory Report by Area", "Withdrawal Summary"])

    with inventory_tab:
        st.subheader("Inventory report by area")
        st.caption(
            "Each active part number is counted once. With Spare means on-hand quantity is greater than zero; "
            "Out of Stock means the current on-hand quantity is zero. Maintaining quantity does not affect availability percentage."
        )
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Active part numbers", int(overall["part_numbers"]))
        c2.metric("Part numbers with stock", int(overall["available_part_numbers"]))
        c3.metric("Out-of-stock part numbers", int(overall["zero_stock_part_numbers"]))
        c4.metric("Part-number availability", f"{(overall['availability_percent'] or 0):.1f}%")

        metrics = []
        chart_rows = []
        for area in area_rows:
            scoped_area = [p for p in parts if int(p.get("area_id") or 0) == int(area["id"])]
            m = stock_availability_metrics(scoped_area)
            pct = m["availability_percent"]
            area_text = f"{area['area_name']} (ID {area['id']})"
            metrics.append({
                "Area": area_text,
                "Spare type": str(area["spare_type"]).title(),
                "Total Items": int(m["part_numbers"]),
                "With Spare": int(m["available_part_numbers"]),
                "Out of Stock": int(m["zero_stock_part_numbers"]),
                "Availability %": f"{pct:.1f}%" if pct is not None else "—",
            })
            chart_rows.append({"Area": area_text, "Availability (%)": float(pct or 0)})

        if metrics:
            st.dataframe(metrics, width="stretch", hide_index=True)
            chart_col1, chart_col2 = st.columns([2, 1])
            with chart_col1:
                st.bar_chart(
                    {r["Area"]: r["Availability (%)"] for r in chart_rows},
                    y_label="Part numbers with stock (%)", x_label="Area",
                )
            with chart_col2:
                st.metric("Areas configured", len(area_rows))
                st.metric("Active part numbers", len(parts))
        else:
            st.info("No active areas are available for your account.")

        out_csv = io.StringIO()
        fieldnames = ["Area", "Spare type", "Total Items", "With Spare", "Out of Stock", "Availability %"]
        writer = csv.DictWriter(out_csv, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(metrics)
        st.download_button(
            "Download area inventory report CSV", out_csv.getvalue().encode("utf-8-sig"),
            "area_inventory_report.csv", "text/csv",
        )

    with withdrawal_tab:
        st.subheader("Withdrawal Summary")
        st.caption(
            "Based on actual physical stock issues (ISSUE transactions), dated when the inventory was deducted. "
            "The selected month or fiscal year controls both the withdrawal details and fast-moving-spares ranking. "
            "FY105 runs from 1 April 2026 through 31 March 2027."
        )

        filter_col1, filter_col2, filter_col3 = st.columns([1.4, 1, 1])
        # Match the Parts Inventory page exactly: select the plain area name,
        # then select All / NORMAL / CRITICAL as a separate filter. Area names
        # can exist for both spare types, so labels intentionally do not include
        # type or database IDs.
        area_names = sorted({str(a.get("area_name") or "General") for a in area_rows})
        area_names = sorted(set(area_names) | {str(p.get("area") or "General") for p in parts})
        area_filter_options = ["All areas"] + area_names
        with filter_col1:
            selected_area_name = st.selectbox(
                "Area", area_filter_options, key="withdraw_summary_area_name_filter_v53"
            )
        with filter_col2:
            selected_type = st.selectbox(
                "Spare type",
                ["All", "NORMAL", "CRITICAL"],
                format_func=lambda x: {"All": "All types", "NORMAL": "Normal spare", "CRITICAL": "Critical spare"}[x],
                key="withdraw_summary_type_filter_v53",
            )
        with filter_col3:
            period_basis = st.selectbox(
                "Period Basis", ["Monthly", "Fiscal Year"], key="withdraw_summary_basis_v53"
            )

        today = datetime.now().date()
        if period_basis == "Monthly":
            periods = recent_month_periods(today, 48)
            period_labels = [row[0] for row in periods]
            selected_period_label = st.selectbox(
                "Month", period_labels, index=0, key="withdraw_summary_month_v52"
            )
            _, period_start, period_end = next(row for row in periods if row[0] == selected_period_label)
            period_file_label = selected_period_label.replace(" ", "_")
        else:
            current_fy = current_fiscal_year_number(today)
            fiscal_years = list(range(current_fy, current_fy - 11, -1))
            fiscal_labels = {fiscal_year_label(fy): fy for fy in fiscal_years}
            selected_fy_label = st.selectbox(
                "Fiscal Year", list(fiscal_labels), index=0, key="withdraw_summary_fy_v52"
            )
            selected_fy = fiscal_labels[selected_fy_label]
            period_start, period_end = fiscal_year_period(selected_fy)
            period_file_label = f"FY{selected_fy}"

        st.caption(f"Report period: {period_start.strftime('%d %b %Y')} – {(period_end.fromordinal(period_end.toordinal()-1)).strftime('%d %b %Y')}")

        sql = (
            "SELECT t.id AS transaction_id, t.created_at AS released_at, t.qty AS qty_released, "
            "t.reference_no, p.id AS part_id, p.part_no AS item_no, p.part_number, p.description, "
            "COALESCE(a.area_name,p.area,'General') AS area, "
            "COALESCE(a.spare_type,p.spare_type,'NORMAL') AS spare_type, p.qty_on_hand, "
            "COALESCE(r.request_no,'') AS request_no, r.qty_requested, r.machine_no, r.work_order, r.reason, "
            "COALESCE(req.display_name,'') AS requestor_name, COALESCE(actor.display_name,'System') AS actor_name "
            "FROM stock_transactions t JOIN parts p ON p.id=t.part_id "
            "LEFT JOIN areas a ON a.id=p.area_id "
            "LEFT JOIN withdrawal_requests r ON r.id=t.request_id "
            "LEFT JOIN users req ON req.id=r.requestor_id "
            "LEFT JOIN users actor ON actor.id=t.actor_user_id "
            "WHERE t.movement_type='ISSUE' AND t.created_at >= %s AND t.created_at < %s"
        )
        params: list = [period_start, period_end]
        accessible_ids = accessible_area_ids(user)
        if str(user.get("role", "")).upper() != "ADMIN":
            if not accessible_ids:
                st.info("No areas are assigned to your account.")
                return
            sql += " AND p.area_id IN (" + ",".join(["%s"] * len(accessible_ids)) + ")"
            params.extend(accessible_ids)
        if selected_area_name != "All areas":
            sql += " AND COALESCE(a.area_name,p.area,'General')=%s"
            params.append(selected_area_name)
        if selected_type != "All":
            sql += " AND UPPER(COALESCE(a.spare_type,p.spare_type,'NORMAL'))=%s"
            params.append(selected_type)
        sql += " ORDER BY t.created_at DESC, t.id DESC"
        withdrawal_rows = fetch_all(sql, tuple(params))

        total_units = sum(int(r.get("qty_released") or 0) for r in withdrawal_rows)
        distinct_parts = len({int(r.get("part_id") or 0) for r in withdrawal_rows})
        distinct_requests = len({str(r.get("request_no") or "") for r in withdrawal_rows if r.get("request_no")})
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Units withdrawn", f"{total_units:,}")
        k2.metric("Release transactions", f"{len(withdrawal_rows):,}")
        k3.metric("Distinct spare items moved", f"{distinct_parts:,}")
        k4.metric("Withdrawal requests", f"{distinct_requests:,}")

        withdrawal_display = []
        for row in withdrawal_rows:
            released_at = row.get("released_at")
            if isinstance(released_at, datetime):
                released_at_text = released_at.strftime("%Y-%m-%d %H:%M")
            else:
                released_at_text = str(released_at or "—")
            withdrawal_display.append({
                "Release Date": released_at_text,
                "Request No.": str(row.get("request_no") or "—"),
                "Requestor": str(row.get("requestor_name") or "—"),
                "Area": str(row.get("area") or "General"),
                "Spare Type": str(row.get("spare_type") or "NORMAL").title(),
                "Item No.": str(row.get("item_no") or ""),
                "Part No./Model No.": str(row.get("part_number") or "—"),
                "Description": str(row.get("description") or ""),
                "Qty Requested": int(row.get("qty_requested") or 0) if row.get("request_no") else None,
                "Qty Released": int(row.get("qty_released") or 0),
                "Machine Used": str(row.get("machine_no") or "—"),
                "Work Order": str(row.get("work_order") or "—"),
                "Reason for Withdrawal": str(row.get("reason") or "—"),
                "Reference": str(row.get("reference_no") or "—"),
                "Released By": str(row.get("actor_name") or "System"),
            })

        details_tab, movers_tab = st.tabs(["Withdrawal Details", "Fast-Moving Spares"])
        with details_tab:
            if withdrawal_display:
                st.dataframe(withdrawal_display, width="stretch", hide_index=True)
            else:
                st.info("No physical withdrawals match the selected area, spare type, and period.")
            details_csv = io.StringIO()
            detail_columns = [
                "Release Date", "Request No.", "Requestor", "Area", "Spare Type", "Item No.",
                "Part No./Model No.", "Description", "Qty Requested", "Qty Released", "Machine Used",
                "Work Order", "Reason for Withdrawal", "Reference", "Released By",
            ]
            writer = csv.DictWriter(details_csv, fieldnames=detail_columns)
            writer.writeheader()
            writer.writerows(withdrawal_display)
            st.download_button(
                "Download withdrawal summary CSV", details_csv.getvalue().encode("utf-8-sig"),
                f"withdrawal_summary_{period_file_label}.csv", "text/csv",
            )

        with movers_tab:
            st.markdown("#### Fast-moving spares")
            st.caption(
                "Ranking uses actual units physically released in the selected month or fiscal year. "
                "FAST-MOVING marks the top 25% of distinct items by released quantity (at least one item when there is activity). "
                "Release transaction and distinct request counts help distinguish frequent demand from one large issue."
            )
            movers = build_fast_mover_summary(withdrawal_rows)
            if movers:
                st.dataframe(movers, width="stretch", hide_index=True)
                movers_csv = io.StringIO()
                mover_columns = [
                    "Rank", "Movement Class", "Item No.", "Part No./Model No.", "Description", "Area",
                    "Spare Type", "Total Qty Released", "Release Transactions", "Distinct Requests",
                    "Last Release", "On-hand Qty (current)",
                ]
                writer = csv.DictWriter(movers_csv, fieldnames=mover_columns)
                writer.writeheader()
                writer.writerows(movers)
                st.download_button(
                    "Download fast-moving spares CSV", movers_csv.getvalue().encode("utf-8-sig"),
                    f"fast_moving_spares_{period_file_label}.csv", "text/csv",
                )
            else:
                st.info("No physical withdrawals were recorded for this period. Fast-moving rankings will appear when actual issues have been recorded.")

def _persist_mail_settings(settings: dict[str, str]) -> None:
    """Persist all mail settings in one Windows-safe .env update.

    Writing settings one-by-one used python-dotenv's replace operation for each
    key. Windows could deny one of those renames (WinError 5), especially when
    .env was read-only or temporarily held by another process. Stage all edits
    in a temporary file and replace .env once; update the current process only
    after the file write succeeds.
    """
    env_path = Path(__file__).resolve().parent / ".env"
    save_env_settings(env_path, settings)
    os.environ.update({str(key): str(value) for key, value in settings.items()})


def _mail_is_configured(key: str) -> bool:
    value = os.getenv(key, "").strip()
    return bool(value) and not value.endswith(".example") and "your." not in value.lower()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def telegram_setup_admin_tab(user: dict) -> None:
    """Admin UI for multiple area-to-Telegram approval connection profiles."""
    st.subheader("Area-based Telegram approval routing")
    st.caption("Use one connection profile for every area that shares the same bot, group chat, and system approval account. Create a separate profile with a different bot token for any area that requires its own bot, group, or approval account.")
    st.info("Bot API tokens are saved in this server's local .env file under profile-specific keys. The database stores only the profile name, group ID, system user ID, and area routes. Tokens are never displayed after saving.")

    area_rows = fetch_all("SELECT id,area_name,spare_type,active FROM areas WHERE active=1 ORDER BY area_name,spare_type,id")
    user_rows = fetch_all("SELECT id,username,display_name,role,active FROM users WHERE active=1 AND UPPER(role) IN ('ENGINEER','ADMIN') ORDER BY display_name,username")
    profiles = fetch_all(
        "SELECT tp.id,tp.profile_name,tp.chat_id,tp.service_user_id,tp.active,tp.created_at,"
        "u.username AS service_username,u.display_name AS service_display_name,u.role AS service_role "
        "FROM telegram_approval_profiles tp LEFT JOIN users u ON u.id=tp.service_user_id "
        "ORDER BY tp.profile_name,tp.id"
    )
    route_rows = fetch_all(
        "SELECT tar.area_id,tar.profile_id,a.area_name,a.spare_type,tp.profile_name,tp.chat_id "
        "FROM telegram_area_routes tar JOIN areas a ON a.id=tar.area_id "
        "JOIN telegram_approval_profiles tp ON tp.id=tar.profile_id "
        "ORDER BY a.area_name,a.spare_type,a.id"
    )

    with st.expander("Current Telegram connection profiles", expanded=True):
        if profiles:
            st.dataframe([
                {
                    "Profile ID": int(p["id"]), "Profile name": p["profile_name"],
                    "Group chat ID": p["chat_id"],
                    "System approval user": f"{p.get('service_display_name') or p.get('service_username') or ''} (ID {p['service_user_id']})",
                    "Role": p.get("service_role", ""), "Active": bool(p["active"]),
                    "Token saved": bool(os.getenv(token_env_key(int(p["id"])), "").strip()),
                } for p in profiles
            ], width="stretch", hide_index=True)
        else:
            st.info("No Telegram profiles have been created yet.")

    # Offer one-time migration of older V45 .env settings into the profile-based model.
    # The profile is imported without automatically assigning any area, because different
    # areas may now intentionally use different Telegram groups/bots.
    legacy_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    legacy_group = os.getenv("TELEGRAM_GROUP_CHAT_ID", "").strip()
    legacy_user_raw = os.getenv("TELEGRAM_SERVICE_USER_ID", "").strip()
    if not profiles and legacy_token and legacy_group and legacy_user_raw:
        with st.expander("Import previous V45 Telegram settings", expanded=False):
            st.caption("Previous single-bot Telegram settings were detected in .env. Importing creates one profile and moves the existing token to a profile-specific .env key. No areas are assigned automatically; you choose area routes below.")
            if st.button("Import previous Telegram settings", key="telegram_import_legacy_profile"):
                try:
                    if not legacy_group.lstrip("-").isdigit():
                        raise ValueError("The legacy group ID is not numeric. Create a new profile below with the correct group ID.")
                    try:
                        legacy_user_id = int(legacy_user_raw)
                    except ValueError:
                        raise ValueError("The legacy TELEGRAM_SERVICE_USER_ID is not a numeric database user ID.") from None
                    legacy_user = fetch_one("SELECT id,role,active FROM users WHERE id=%s", (legacy_user_id,))
                    if not legacy_user or not int(legacy_user.get("active") or 0) or str(legacy_user.get("role") or "").upper() not in ("ENGINEER", "ADMIN"):
                        raise ValueError("The legacy service account must be active and have the Engineer or Admin role. Create a profile manually with a valid account.")
                    with db_cursor() as (_, cur):
                        cur.execute("INSERT INTO telegram_approval_profiles(profile_name,chat_id,service_user_id,active) VALUES(%s,%s,%s,1)",
                                    ("Imported V45 Telegram Profile", legacy_group, legacy_user_id))
                        imported_id = int(cur.lastrowid)
                        write_audit(cur, "TELEGRAM_PROFILE_IMPORTED", f"Imported legacy V45 Telegram profile ID={imported_id}; group_id={legacy_group}; service_user_id={legacy_user_id}; no areas assigned automatically", actor_user_id=int(user["id"]))
                    env_path = Path(__file__).resolve().parent / ".env"
                    save_env_settings(env_path, {token_env_key(imported_id): legacy_token})
                    os.environ[token_env_key(imported_id)] = legacy_token
                    st.success("Previous Telegram settings imported. Test the connection and assign the correct areas to this profile.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not import previous Telegram settings: {type(exc).__name__}: {exc}")

    create_label = "＋ Create new profile"
    profile_selector_labels = [create_label] + [f"{p['profile_name']} (ID {p['id']})" for p in profiles]
    profile_label_to_record = {f"{p['profile_name']} (ID {p['id']})": p for p in profiles}
    selected_profile_label = st.selectbox("Profile to create or edit", profile_selector_labels, key="telegram_profile_edit_selector")
    selected_profile = profile_label_to_record.get(selected_profile_label)
    service_users = {f"{u['display_name']} — {u['role']} (ID {u['id']})": int(u["id"]) for u in user_rows}
    if not service_users:
        st.error("Create or activate an Engineer/Admin user before configuring Telegram approvals.")

    with st.form("telegram_profile_settings_form"):
        st.markdown("#### Connection profile")
        default_name = str(selected_profile.get("profile_name", "")) if selected_profile else ""
        profile_name = st.text_input("Profile name *", value=default_name, key=f"telegram_profile_name_{int(selected_profile['id']) if selected_profile else 'new'}", placeholder="e.g. Shared Production Areas or CS Separate Bot")
        default_chat_id = str(selected_profile.get("chat_id", "")) if selected_profile else ""
        chat_id = st.text_input("Telegram group chat ID *", value=default_chat_id, key=f"telegram_profile_chat_id_{int(selected_profile['id']) if selected_profile else 'new'}", placeholder="e.g. -1004298089811")
        default_service_id = int(selected_profile.get("service_user_id") or 0) if selected_profile else 0
        service_labels = list(service_users)
        service_default = next((i for i, label in enumerate(service_labels) if service_users[label] == default_service_id), 0)
        service_label = st.selectbox("System approval account (active Engineer/Admin) *", service_labels,
                                     index=service_default if service_labels else None, disabled=not service_labels, key=f"telegram_profile_service_user_{int(selected_profile['id']) if selected_profile else 'new'}")
        token_key = token_env_key(int(selected_profile["id"])) if selected_profile else ""
        token_is_saved = bool(os.getenv(token_key, "").strip()) if token_key else False
        token_help = "Leave blank to keep the saved token. Enter a token only to set or replace it." if selected_profile else "Paste the API token from BotFather. It will be stored in .env, not in the database."
        token_nonce = int(st.session_state.get("telegram_token_widget_nonce", 0))
        token_widget_key = f"telegram_profile_token_{int(selected_profile['id']) if selected_profile else 'new'}_{token_nonce}"
        bot_token = st.text_input("Telegram Bot API token", value="", key=token_widget_key, type="password", placeholder="Paste token to set or rotate", help=token_help)
        if selected_profile:
            st.caption("Token status: " + ("saved" if token_is_saved else "NOT SAVED — enter a token before activating this profile"))
        default_active = bool(selected_profile.get("active", 1)) if selected_profile else True
        profile_active = st.checkbox("Profile active", value=default_active, key=f"telegram_profile_active_{int(selected_profile['id']) if selected_profile else 'new'}", help="Inactive profiles do not send approval messages or process their buttons.")
        save_profile = st.form_submit_button("Save Telegram profile", type="primary", width="stretch", disabled=not service_labels)

    if save_profile:
        try:
            clean_name = profile_name.strip()
            clean_chat = chat_id.strip()
            if not clean_name:
                raise ValueError("Enter a profile name.")
            if not clean_chat or not clean_chat.lstrip("-").isdigit():
                raise ValueError("Enter the numeric Telegram group chat ID, including the minus sign (for example -1004298089811).")
            service_user_id = int(service_users[service_label])
            if not selected_profile and not bot_token.strip():
                raise ValueError("A BotFather API token is required for a new profile.")
            if selected_profile:
                profile_id = int(selected_profile["id"])
                with db_cursor() as (_, cur):
                    cur.execute("UPDATE telegram_approval_profiles SET profile_name=%s,chat_id=%s,service_user_id=%s,active=%s,updated_at=NOW() WHERE id=%s",
                                (clean_name, clean_chat, service_user_id, int(profile_active), profile_id))
                    write_audit(cur, "TELEGRAM_PROFILE_UPDATED", f"profile_id={profile_id}; name={clean_name}; group_id={clean_chat}; service_user_id={service_user_id}; active={int(profile_active)}", actor_user_id=int(user["id"]))
            else:
                with db_cursor() as (_, cur):
                    cur.execute("INSERT INTO telegram_approval_profiles(profile_name,chat_id,service_user_id,active) VALUES(%s,%s,%s,%s)",
                                (clean_name, clean_chat, service_user_id, int(profile_active)))
                    profile_id = int(cur.lastrowid)
                    write_audit(cur, "TELEGRAM_PROFILE_CREATED", f"profile_id={profile_id}; name={clean_name}; group_id={clean_chat}; service_user_id={service_user_id}; active={int(profile_active)}", actor_user_id=int(user["id"]))
            if bot_token.strip():
                env_path = Path(__file__).resolve().parent / ".env"
                save_env_settings(env_path, {token_env_key(profile_id): bot_token.strip()})
                os.environ[token_env_key(profile_id)] = bot_token.strip()
                # Change the token widget key so the secret is not retained in UI state after saving.
                st.session_state["telegram_token_widget_nonce"] = int(st.session_state.get("telegram_token_widget_nonce", 0)) + 1
            elif not os.getenv(token_env_key(profile_id), "").strip():
                raise ValueError("Profile details were saved, but no token is saved. Enter its BotFather API token and save again.")
            st.success(f"Telegram profile {clean_name!r} saved. Use Test connection below, then assign area routes.")
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save Telegram profile: {type(exc).__name__}: {exc}")

    st.divider()
    st.markdown("#### Test a Telegram connection")
    active_test_profiles = [p for p in profiles if os.getenv(token_env_key(int(p["id"])), "").strip()]
    # Include just-saved profiles on the next rerun; this area displays the most recent database state.
    test_label_map = {f"{p['profile_name']} (ID {p['id']})": p for p in active_test_profiles}
    if test_label_map:
        test_label = st.selectbox("Connection to test", list(test_label_map), key="telegram_test_profile_selector")
        test_profile = test_label_map[test_label]
        if st.button("Test bot token, group, and membership", key="telegram_test_profile_button", type="primary"):
            try:
                result = validate_profile(os.getenv(token_env_key(int(test_profile["id"])), ""), str(test_profile["chat_id"]))
                service = fetch_one("SELECT id,username,display_name,role,active FROM users WHERE id=%s", (int(test_profile["service_user_id"]),))
                if not service or not int(service.get("active") or 0) or str(service.get("role") or "").upper() not in ("ENGINEER", "ADMIN"):
                    raise RuntimeError("The profile's system approval account is inactive or not an Engineer/Admin.")
                st.success(f"Connection passed. Bot: @{result['username']}; group: {result['chat_title']} ({result['chat_type']}, ID {result['chat_id']}); bot membership: {result['membership']}; system user: {service['display_name']} (ID {service['id']}).")
            except Exception as exc:
                st.error(f"Telegram connection test failed: {exc}")
    else:
        st.info("Save a profile with a BotFather token to test its connection.")

    st.divider()
    st.markdown("#### Assign areas to Telegram profiles")
    st.caption("Each area can use one profile. Assign multiple areas to the same profile when they share the same group and system approval account. Assign the separate area to a different profile configured with its own bot token, group ID, and system account.")
    active_profiles = [p for p in profiles if int(p.get("active") or 0)]
    if not area_rows:
        st.info("Create active areas first in the Areas tab.")
    elif not active_profiles:
        st.info("Create and activate at least one profile first.")
    else:
        area_option_map = {area_label(a): int(a["id"]) for a in area_rows}
        profile_option_map = {f"{p['profile_name']} — group {p['chat_id']} (ID {p['id']})": int(p["id"]) for p in active_profiles}
        with st.form("telegram_area_route_form"):
            selected_area_labels = st.multiselect("Areas to assign *", list(area_option_map), key="telegram_route_areas")
            selected_route_profile = st.selectbox("Connection profile *", list(profile_option_map), key="telegram_route_profile")
            save_routes = st.form_submit_button("Assign selected areas to this profile", type="primary", width="stretch")
        if save_routes:
            try:
                if not selected_area_labels:
                    raise ValueError("Select at least one area.")
                profile_id = int(profile_option_map[selected_route_profile])
                with db_cursor() as (_, cur):
                    for label in selected_area_labels:
                        area_id = int(area_option_map[label])
                        cur.execute("INSERT INTO telegram_area_routes(area_id,profile_id) VALUES(%s,%s) ON DUPLICATE KEY UPDATE profile_id=VALUES(profile_id),updated_at=NOW()", (area_id, profile_id))
                    write_audit(cur, "TELEGRAM_AREA_ROUTES_UPDATED", f"profile_id={profile_id}; area_ids={[area_option_map[x] for x in selected_area_labels]}", actor_user_id=int(user["id"]))
                st.success(f"Assigned {len(selected_area_labels)} area(s) to {selected_route_profile}.")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save area routes: {type(exc).__name__}: {exc}")

        route_current_map = {area_label(a): int(a["id"]) for a in area_rows}
        with st.form("telegram_clear_route_form"):
            clear_area_labels = st.multiselect("Areas to remove from Telegram routing", list(route_current_map), key="telegram_clear_route_areas")
            clear_routes = st.form_submit_button("Remove routing for selected areas")
        if clear_routes:
            try:
                if not clear_area_labels:
                    raise ValueError("Select at least one area.")
                with db_cursor() as (_, cur):
                    for label in clear_area_labels:
                        cur.execute("DELETE FROM telegram_area_routes WHERE area_id=%s", (int(route_current_map[label]),))
                    write_audit(cur, "TELEGRAM_AREA_ROUTES_CLEARED", f"area_ids={[route_current_map[x] for x in clear_area_labels]}", actor_user_id=int(user["id"]))
                st.success("Selected area routing removed. Requests in those areas will not be sent to Telegram until reassigned.")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not remove area routes: {type(exc).__name__}: {exc}")

    st.markdown("#### Current area routing")
    if route_rows:
        st.dataframe([{
            "Area": f"{r['area_name']} — {str(r['spare_type']).title()} spare (ID {r['area_id']})",
            "Profile": r["profile_name"], "Group chat ID": r["chat_id"],
        } for r in route_rows], width="stretch", hide_index=True)
    else:
        st.info("No areas are assigned to Telegram yet. No requests will be posted until routes are saved.")


def admin_page(user: dict) -> None:
    st.title("Administration")
    tabs = st.tabs(["Areas", "Users", "Mail Setup", "Mail Logs", "Audit Log", "Data Migration", "Telegram Setup", "Arduino Door"])
    with tabs[0]:
        st.subheader("Area master")
        st.caption("Each area record is Normal or Critical. Duplicate area names are allowed; the area ID and type distinguish records.")
        area_rows = fetch_all(
            "SELECT a.id, a.area_name, a.spare_type, a.active, a.created_at, COUNT(p.id) AS part_numbers "
            "FROM areas a LEFT JOIN parts p ON p.area_id=a.id "
            "GROUP BY a.id, a.area_name, a.spare_type, a.active, a.created_at "
            "ORDER BY a.area_name, a.spare_type, a.id"
        )
        st.dataframe([{"Area ID": r["id"], "Area name": r["area_name"], "Spare type": str(r["spare_type"]).title(), "Active": bool(r["active"]), "Part numbers": r["part_numbers"], "Created": r["created_at"]} for r in area_rows], width="stretch", hide_index=True)
        with st.form("create_area_form", clear_on_submit=True):
            area_name = st.text_input("New area name *", placeholder="e.g. CS, Molding, Electrical")
            area_spare_type = st.selectbox("Spare type for this area *", ["NORMAL", "CRITICAL"], format_func=lambda x: "Normal spare" if x == "NORMAL" else "Critical spare")
            add_area_submit = st.form_submit_button("Add area", type="primary", width="stretch")
        if add_area_submit:
            if not area_name.strip():
                st.error("Enter an area name.")
            else:
                try:
                    with db_cursor() as (_, cur):
                        cur.execute("INSERT INTO areas (area_name, spare_type, active) VALUES (%s,%s,1)", (area_name.strip(), area_spare_type))
                        new_area_id = int(cur.lastrowid)
                        write_audit(cur, "AREA_CREATED", f"Area ID={new_area_id}; name={area_name.strip()}; spare_type={area_spare_type}. Duplicate names are permitted.", actor_user_id=int(user["id"]))
                    st.success(f"Area {area_name.strip()} ({area_spare_type.title()}, ID {new_area_id}) added. Assign it to users in the Users tab before they can view it.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not add area: {type(exc).__name__}: {exc}")

        st.divider()
        st.subheader("Delete area and all its spare parts")
        st.warning("This permanently deletes the selected area's spare parts, transactions, and closed withdrawal records. Historical audit log entries remain. Areas with requests pending approval or physical release cannot be deleted until those requests are resolved.")
        area_all = fetch_all("SELECT id, area_name, spare_type, active FROM areas ORDER BY area_name, spare_type, id")
        delete_area_opts = {area_label(a): a for a in area_all}
        with st.form("delete_area_form"):
            selected_delete_label = st.selectbox("Area to delete", list(delete_area_opts), disabled=not delete_area_opts)
            selected_delete_area = delete_area_opts.get(selected_delete_label)
            if selected_delete_area:
                st.caption(f"Selected record: ID {selected_delete_area['id']} · {selected_delete_area['area_name']} · {str(selected_delete_area['spare_type']).title()}")
                typed_area_name = st.text_input("Type the exact area name to confirm", placeholder=str(selected_delete_area["area_name"]))
            else:
                typed_area_name = ""
            delete_confirm = st.checkbox("I understand that this permanently deletes the selected area and all items in it.")
            delete_password = st.text_input("Current administrator password", type="password")
            delete_submit = st.form_submit_button("Permanently delete area and its items", type="primary", disabled=not bool(delete_area_opts), width="stretch")
        if delete_submit:
            try:
                if not selected_delete_area:
                    raise ValueError("Select an area first.")
                if not delete_confirm:
                    raise ValueError("Tick the confirmation checkbox before deleting.")
                if typed_area_name.strip().casefold() != str(selected_delete_area["area_name"]).strip().casefold():
                    raise ValueError("The typed area name does not match the selected area.")
                admin_auth = fetch_one("SELECT password_hash, role FROM users WHERE id=%s AND active=1", (int(user["id"]),))
                if not admin_auth or str(admin_auth.get("role", "")).upper() != "ADMIN" or not verify_password(delete_password, admin_auth["password_hash"]):
                    raise ValueError("Administrator password is incorrect.")
                result = delete_area_with_items(area_id=int(selected_delete_area["id"]), actor_user_id=int(user["id"]))
                st.success(f"Deleted area {result['area_name']} ({result['spare_type']}). Removed {result['parts_deleted']} part(s) and {result['requests_deleted']} closed request(s).")
                st.rerun()
            except Exception as exc:
                st.error(f"Area deletion blocked or failed: {exc}")

    with tabs[1]:
        st.subheader("User accounts, area access, and left-menu control")
        st.caption("Non-admin users can see spare parts only from their assigned areas. The Admin role remains an all-area supervisor. Unchecked left-menu items are hidden and blocked if opened directly. Change Password is always kept visible so users can recover access.")
        user_rows = load_users()
        st.dataframe([{"ID": r["id"], "Username": r["username"], "Name": r["display_name"], "Role": r["role"], "Active": bool(r["active"]), "Assigned areas": r.get("areas", ""), "Visible menus": r.get("visible_menus", "") or ("Role defaults" if not r.get("menu_access_configured") else "None")} for r in user_rows], width="stretch", hide_index=True)
        active_area_records = fetch_all("SELECT id, area_name, spare_type, active FROM areas WHERE active=1 ORDER BY area_name, spare_type, id")
        area_option_map = {area_label(a): a for a in active_area_records}
        menu_options = {f"{p['icon']} {p['title']}": p for p in NAV_PAGE_DEFINITIONS}
        all_menu_labels = list(menu_options)

        st.markdown("#### Create user")
        with st.form("create_user_form"):
            username = st.text_input("Username")
            display_name = st.text_input("Display name")
            role = st.selectbox("Role", ROLES)
            password = st.text_input("Temporary password (6+ characters)", type="password")
            confirm_password = st.text_input("Confirm temporary password", type="password")
            create_area_scope = st.selectbox(
                "Area access scope",
                ["Selected areas only", "All areas"],
                index=1 if role == "ADMIN" else 0,
                help="Selected areas only limits viewing, withdrawal, stock management, reports, and release actions to the chosen areas. All areas grants access across every area. Admin is always an all-area supervisor.",
            )
            create_area_labels = st.multiselect(
                "Assigned areas (select multiple)",
                list(area_option_map),
                disabled=(create_area_scope == "All areas" or role == "ADMIN"),
                help="Choose one or more areas. Users with selected-area access can only view and manage parts in these areas.",
            )
            create_role_menus = [p for p in NAV_PAGE_DEFINITIONS if role in p["roles"]]
            create_role_menu_labels = [f"{p['icon']} {p['title']}" for p in create_role_menus]
            default_create_menus = create_role_menu_labels
            create_menu_labels = st.multiselect("Left menus visible to this user", create_role_menu_labels, default=default_create_menus)
            submit_user = st.form_submit_button("Create user")
        if submit_user:
            if not username.strip() or not display_name.strip():
                st.error("Username and display name are required.")
            elif password != confirm_password:
                st.error("Passwords do not match.")
            elif len(password) < 6:
                st.error("Password must be at least 6 characters.")
            elif role != "ADMIN" and create_area_scope == "Selected areas only" and not create_area_labels:
                st.error("Select at least one area, or change Area access scope to All areas.")
            else:
                try:
                    hashed = hash_password(password)
                    selected_area_ids = [int(area_option_map[label]["id"]) for label in create_area_labels]
                    all_area_access = role == "ADMIN" or create_area_scope == "All areas"
                    selected_menu_keys = {menu_options[label]["key"] for label in create_menu_labels}
                    role_menu_keys = {p["key"] for p in NAV_PAGE_DEFINITIONS if role in p["roles"]}
                    selected_menu_keys &= role_menu_keys
                    # Change Password is always visible as the recovery route and is stored as enabled.
                    selected_menu_keys.add("change_password")
                    if role == "ADMIN":
                        selected_menu_keys.update({"administration", "dashboard"})
                    with db_cursor() as (_, cur):
                        cur.execute("INSERT INTO users (username, display_name, email, role, password_hash, area_access_configured, menu_access_configured) VALUES (%s,%s,NULL,%s,%s,%s,1)", (username.strip(), display_name.strip(), role, hashed, 0 if all_area_access else 1))
                        created_user_id = int(cur.lastrowid)
                        # An unconfigured area scope means explicit all-area access. Selected-area
                        # accounts have one mapping per selected area, supporting multi-area users.
                        for aid in ([] if all_area_access else selected_area_ids):
                            cur.execute("INSERT IGNORE INTO user_area_access (user_id, area_id) VALUES (%s,%s)", (created_user_id, aid))
                        for menu in NAV_PAGE_DEFINITIONS:
                            enabled = 1 if menu["key"] in selected_menu_keys and role in menu["roles"] else 0
                            if role == "ADMIN" and menu["key"] == "administration":
                                enabled = 1
                            cur.execute("INSERT INTO user_menu_access (user_id,page_key,enabled,updated_at) VALUES (%s,%s,%s,NOW())", (created_user_id, menu["key"], enabled))
                        write_audit(cur, "USER_CREATED", f"username={username.strip()}; role={role}; area_scope={'ALL' if all_area_access else 'SELECTED'}; area_ids={selected_area_ids if not all_area_access else []}; visible_menus={sorted(selected_menu_keys)}", actor_user_id=int(user["id"]))
                    scope_label = "all areas" if all_area_access else f"{len(selected_area_ids)} assigned area(s)"
                    st.success(f"Created user {username} with role {role}, access to {scope_label}, and left-menu permissions.")
                    st.rerun()
                except pymysql.err.IntegrityError:
                    st.error("That username already exists.")
                except Exception as exc:
                    st.error(f"Could not create user: {type(exc).__name__}: {exc}")

        st.divider()
        st.markdown("#### Modify an existing account")
        if not user_rows:
            st.info("No users are available to manage.")
        else:
            user_choices = {f"{r['username']} — {r['display_name']} ({r['role']}, ID {r['id']})": r for r in user_rows}
            edit_user_label = st.selectbox("Account to configure", list(user_choices), key="admin_edit_user_choice")
            target = user_choices[edit_user_label]
            target_role = str(target["role"]).upper()
            target_role_menus = [p for p in NAV_PAGE_DEFINITIONS if target_role in p["roles"]]
            target_menu_rows = fetch_all("SELECT page_key, enabled FROM user_menu_access WHERE user_id=%s", (int(target["id"]),))
            target_menu_configured = bool(target.get("menu_access_configured"))
            if target_menu_configured:
                target_menu_defaults = [f"{p['icon']} {p['title']}" for p in target_role_menus if any(r["page_key"] == p["key"] and int(r["enabled"]) == 1 for r in target_menu_rows)]
            else:
                target_menu_defaults = [f"{p['icon']} {p['title']}" for p in target_role_menus]
            existing_area_rows = fetch_all("SELECT area_id FROM user_area_access WHERE user_id=%s", (int(target["id"]),))
            target_area_ids = {int(r["area_id"]) for r in existing_area_rows} if target.get("area_access_configured") else set()
            target_area_defaults = [label for label, a in area_option_map.items() if int(a["id"]) in target_area_ids]
            with st.form(f"modify_user_access_{target['id']}"):
                target_active = st.checkbox("Account active", value=bool(target["active"]))
                edit_area_scope = st.selectbox(
                    "Area access scope",
                    ["Selected areas only", "All areas"],
                    index=0 if target.get("area_access_configured") and target_role != "ADMIN" else 1,
                    help="Selected areas only restricts this account to the chosen areas. All areas grants access across every area. Admin always has all-area access.",
                )
                edit_area_labels = st.multiselect(
                    "Assigned areas (select multiple)",
                    list(area_option_map),
                    default=target_area_defaults,
                    disabled=(edit_area_scope == "All areas" or target_role == "ADMIN"),
                )
                edit_menu_labels = st.multiselect("Visible left menus", [f"{p['icon']} {p['title']}" for p in target_role_menus], default=target_menu_defaults)
                save_user_access = st.form_submit_button("Save account access", type="primary", width="stretch")
            if save_user_access:
                try:
                    all_area_access = target_role == "ADMIN" or edit_area_scope == "All areas"
                    if target_role != "ADMIN" and not all_area_access and not edit_area_labels:
                        raise ValueError("Select at least one area, or change Area access scope to All areas.")
                    new_area_ids = [int(area_option_map[label]["id"]) for label in edit_area_labels]
                    new_menu_keys = {p["key"] for p in target_role_menus if f"{p['icon']} {p['title']}" in edit_menu_labels}
                    # Keep password recovery accessible; Admin also keeps administration/dashboard access.
                    new_menu_keys.add("change_password")
                    if target_role == "ADMIN":
                        new_menu_keys.update({"administration", "dashboard"})
                    with db_cursor() as (_, cur):
                        cur.execute("UPDATE users SET active=%s, area_access_configured=%s, menu_access_configured=1, updated_at=NOW() WHERE id=%s", (1 if target_active else 0, 0 if all_area_access else 1, int(target["id"])))
                        cur.execute("DELETE FROM user_area_access WHERE user_id=%s", (int(target["id"]),))
                        for aid in ([] if all_area_access else new_area_ids):
                            cur.execute("INSERT INTO user_area_access (user_id,area_id) VALUES (%s,%s)", (int(target["id"]), aid))
                        for menu in NAV_PAGE_DEFINITIONS:
                            enabled = 1 if menu["key"] in new_menu_keys and target_role in menu["roles"] else 0
                            if target_role == "ADMIN" and menu["key"] == "administration":
                                enabled = 1
                            cur.execute("INSERT INTO user_menu_access (user_id,page_key,enabled,updated_at) VALUES (%s,%s,%s,NOW()) ON DUPLICATE KEY UPDATE enabled=VALUES(enabled), updated_at=NOW()", (int(target["id"]), menu["key"], enabled))
                        write_audit(cur, "USER_ACCESS_UPDATED", f"target_user_id={target['id']}; active={target_active}; area_ids={new_area_ids}; visible_menus={sorted(new_menu_keys)}", actor_user_id=int(user["id"]))
                    st.success(f"User access updated: {'all areas' if all_area_access else str(len(new_area_ids)) + ' assigned area(s)'}, active status, and left-menu permissions.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not update user access: {type(exc).__name__}: {exc}")

    with tabs[2]:
        st.subheader("Outgoing Mail Setup")
        st.caption("V50 — General Mail Setup (SMTP ONLY)")
        st.success(
            "PROFILE-ONLY NOTIFICATIONS ACTIVE: the old global recipient fields for items 2, 3, 4, and 5 "
            "have been removed. Parts Released, Stock Adjustment, Out of Stock, Need to Order, and Weekly "
            "Report recipients are configured only in Area-based Email Profiles. This General Mail Setup "
            "section contains only shared SMTP credentials and cannot override profile settings."
        )
        st.caption(
            "This section configures only the shared SMTP sending account. Notification recipients, area routing, "
            "and weekly weekday/time are managed exclusively in Area-based Email Profiles below. "
            "If you still see the old global recipient fields, close the older Streamlit process and launch RUN_WINDOWS.bat "
            "from the V50 folder."
        )
        env_path = Path(__file__).resolve().parent / ".env"
        if not env_path.exists():
            st.warning(f"Local .env file not found at {env_path}. Save settings here to create it.")
        smtp_user_now = os.getenv("SMTP_USERNAME", "").strip()
        saved_mail_password = bool(os.getenv("SMTP_PASSWORD", ""))

        with st.form("mail_settings_form"):
            st.markdown("#### Outgoing mail account")
            mail_col1, mail_col2 = st.columns(2)
            with mail_col1:
                smtp_host = st.text_input("Outgoing SMTP host", value=os.getenv("SMTP_HOST", "smtp.gmail.com"), key="mail_smtp_host")
                smtp_port = st.text_input("Outgoing SMTP port", value=os.getenv("SMTP_PORT", "587"), key="mail_smtp_port", help="Gmail STARTTLS commonly uses 587; implicit TLS commonly uses 465.")
                mail_account_email = st.text_input("Mail account email address", value=smtp_user_now, key="mail_account_email", help="The shared account used to send all profile-routed inventory notifications.")
            with mail_col2:
                mail_account_password_new = st.text_input("Mail account password / Gmail App Password", value="", type="password", placeholder="Leave blank to keep the saved password", key=f"mail_account_password_{st.session_state.get('mail_form_nonce', 0)}")
                st.caption("Password currently saved: " + ("Yes" if saved_mail_password else "No"))
                st.info("SMTP is outgoing-only. Engineer approvals are handled in the application/Telegram workflows, not through email.")
            save_settings = st.form_submit_button("Save SMTP settings", type="primary", width="stretch")

        if save_settings:
            try:
                from inventory_notifications import parse_recipients
                smtp_port_num = int(smtp_port.strip())
                if not (1 <= smtp_port_num <= 65535):
                    raise ValueError("SMTP port must be between 1 and 65535.")
                account_addresses = parse_recipients(mail_account_email)
                if len(account_addresses) != 1:
                    raise ValueError("Enter exactly one valid outgoing mail account email address.")
                mail_account_email = account_addresses[0]
                previous_mail_account = os.getenv("SMTP_USERNAME", "").strip()
                secret = mail_account_password_new.strip()
                if secret and "gmail.com" in smtp_host.lower():
                    secret = "".join(secret.split())
                if not secret:
                    if previous_mail_account.casefold() != mail_account_email.casefold():
                        raise ValueError("You changed the mail account email. Enter the new account password/App Password so SMTP can authenticate.")
                    secret = os.getenv("SMTP_PASSWORD", "")
                if not secret:
                    raise ValueError("Enter the outgoing mail account password or Gmail App Password.")
                values = {
                    "SMTP_HOST": smtp_host.strip(), "SMTP_PORT": str(smtp_port_num),
                    "SMTP_USERNAME": mail_account_email, "SMTP_FROM": mail_account_email,
                    "SMTP_PASSWORD": secret,
                    "IMAP_HOST": "", "IMAP_PORT": "993", "IMAP_USERNAME": "", "IMAP_PASSWORD": "",
                    "APPROVAL_MAILBOX": "", "IMAP_FOLDER": "INBOX", "IMAP_FETCH_LIMIT": "100",
                    "ENGINEER_EMAIL": "", "APPROVAL_TOKEN_TTL_HOURS": "", "APPROVAL_POLL_INTERVAL_SECONDS": "30",
                    # Only non-routing operational retry controls remain global. Legacy notification
                    # recipients and weekly schedule keys are removed after DB profile migration by db.init_db.
                    "WEEKLY_SUMMARY_RETRY_MINUTES": "60", "STOCK_ALERT_RETRY_MINUTES": "",
                    "PIC_EMAIL": "", "ENGINEER_APPROVAL_CC": "", "DECISION_NOTIFICATION_CC": "",
                    "AWAITING_RELEASE_EMAILS": "", "AWAITING_RELEASE_CC": "",
                }
                _persist_mail_settings(values)
                st.session_state["mail_settings_notice"] = f"SMTP settings saved to {env_path}. Notification recipients and schedules remain profile-based."
                st.session_state["mail_form_nonce"] = st.session_state.get("mail_form_nonce", 0) + 1
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save SMTP settings: {type(exc).__name__}: {exc}")

        notice = st.session_state.pop("mail_settings_notice", None)
        if notice:
            st.success(notice)

        st.divider()
        st.subheader("Outgoing SMTP connection test")
        st.caption("Tests the shared SMTP account only. Recipient addresses are configured in each email profile.")
        if st.button("Test outgoing SMTP connection", width="stretch"):
            try:
                st.success(test_smtp_connection())
            except Exception as exc:
                st.error(f"SMTP test failed: {type(exc).__name__}: {exc}")

        st.divider()
        st.subheader("Area-based Email Profiles")
        st.caption("V50 — profile-specific recipients and weekly report weekday/time")
        st.caption(
            "Use the same routing pattern as Telegram Setup. Each active area is assigned to one email profile, and one profile may contain multiple areas. "
            "Each profile has independent To/CC recipients for Parts Released, Stock Adjustment, Out of Stock, Need to Order, and Weekly Report. "
            "The subject line begins: SMK-PH Spare Parts Monitoring - [Profile Name] - [Notification Type] - [Timestamp]. "
            "SMTP credentials are shared globally; profile recipients and area routes are saved in MariaDB."
        )
        st.info(
            "All notification categories 2–5 are profile-only. Each active area must be assigned to an active email profile; "
            "there is no global recipient or global weekly-schedule fallback. The selected profile controls To/CC recipients, subject profile name, "
            "and weekly send day/time. Requestors with a deliverable email may also receive the profile-routed Parts Released notice."
        )

        email_profile_rows = fetch_all("SELECT * FROM email_notification_profiles ORDER BY profile_name,id")
        email_area_rows = fetch_all("SELECT id,area_name,spare_type,active FROM areas WHERE active=1 ORDER BY area_name,spare_type,id")
        email_area_option_map = {area_label(a): int(a["id"]) for a in email_area_rows}
        email_profile_choice_map = {"Create new profile": None}
        for ep in email_profile_rows:
            email_profile_choice_map[f"{ep['profile_name']} (ID {ep['id']})"] = ep
        selected_email_profile_label = st.selectbox(
            "Email profile to create or edit", list(email_profile_choice_map), key="admin_email_profile_selector"
        )
        selected_email_profile = email_profile_choice_map[selected_email_profile_label]
        selected_email_profile_id = int(selected_email_profile["id"]) if selected_email_profile else None
        profile_key = str(selected_email_profile_id or "new")
        if selected_email_profile_id:
            mail_profile_assigned = fetch_all(
                "SELECT area_id FROM email_area_routes WHERE profile_id=%s", (selected_email_profile_id,)
            )
            mail_profile_area_ids = {int(r["area_id"]) for r in mail_profile_assigned}
        else:
            mail_profile_area_ids = set()
        selected_email_area_defaults = [label for label, aid in email_area_option_map.items() if aid in mail_profile_area_ids]

        with st.form(f"mail_profile_form_{profile_key}"):
            profile_name_input = st.text_input(
                "Profile name *", value=str((selected_email_profile or {}).get("profile_name") or ""),
                max_chars=120, key=f"mail_profile_name_{profile_key}",
                help="This name is inserted into every subject sent through this profile."
            )
            profile_active_input = st.checkbox(
                "Profile active", value=bool((selected_email_profile or {}).get("active", 1)),
                key=f"mail_profile_active_{profile_key}",
                help="Inactive profiles do not send area-routed email notifications."
            )
            profile_area_labels = st.multiselect(
                "Areas routed to this profile * (select multiple)", list(email_area_option_map),
                default=selected_email_area_defaults, key=f"mail_profile_areas_{profile_key}"
            )
            st.markdown("##### 2. Parts released recipients")
            rel_left, rel_right = st.columns(2)
            with rel_left:
                profile_release_to = st.text_area("Parts Released — To", value=str((selected_email_profile or {}).get("release_to") or ""), height=70, key=f"mail_profile_release_to_{profile_key}")
            with rel_right:
                profile_release_cc = st.text_area("Parts Released — CC", value=str((selected_email_profile or {}).get("release_cc") or ""), height=70, key=f"mail_profile_release_cc_{profile_key}")

            st.markdown("##### 3. Stock adjustment recipients")
            adj_left, adj_right = st.columns(2)
            with adj_left:
                profile_adjustment_to = st.text_area("Stock Adjustment — To", value=str((selected_email_profile or {}).get("adjustment_to") or ""), height=70, key=f"mail_profile_adjustment_to_{profile_key}")
            with adj_right:
                profile_adjustment_cc = st.text_area("Stock Adjustment — CC", value=str((selected_email_profile or {}).get("adjustment_cc") or ""), height=70, key=f"mail_profile_adjustment_cc_{profile_key}")

            st.markdown("##### 4. Stock threshold alert recipients")
            threshold_l, threshold_r = st.columns(2)
            with threshold_l:
                profile_out_to = st.text_area("Out of Stock — To", value=str((selected_email_profile or {}).get("out_of_stock_to") or ""), height=70, key=f"mail_profile_out_to_{profile_key}")
                profile_out_cc = st.text_area("Out of Stock — CC", value=str((selected_email_profile or {}).get("out_of_stock_cc") or ""), height=70, key=f"mail_profile_out_cc_{profile_key}")
            with threshold_r:
                profile_low_to = st.text_area("Need to Order — To", value=str((selected_email_profile or {}).get("low_stock_to") or ""), height=70, key=f"mail_profile_low_to_{profile_key}")
                profile_low_cc = st.text_area("Need to Order — CC", value=str((selected_email_profile or {}).get("low_stock_cc") or ""), height=70, key=f"mail_profile_low_cc_{profile_key}")

            st.markdown("##### 5. Weekly report recipients and schedule")
            week_l, week_r = st.columns(2)
            with week_l:
                profile_weekly_to = st.text_area("Weekly Report — To", value=str((selected_email_profile or {}).get("weekly_to") or ""), height=70, key=f"mail_profile_weekly_to_{profile_key}")
            with week_r:
                profile_weekly_cc = st.text_area("Weekly Report — CC", value=str((selected_email_profile or {}).get("weekly_cc") or ""), height=70, key=f"mail_profile_weekly_cc_{profile_key}")
            weekly_day_options = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
            default_profile_day = str((selected_email_profile or {}).get("weekly_day") or "MONDAY").strip().upper()
            profile_schedule_l, profile_schedule_r = st.columns(2)
            with profile_schedule_l:
                profile_weekly_day = st.selectbox(
                    "This profile's weekly report day", weekly_day_options,
                    index=(weekly_day_options.index(default_profile_day) if default_profile_day in weekly_day_options else 0),
                    key=f"mail_profile_weekly_day_{profile_key}",
                )
            with profile_schedule_r:
                profile_weekly_time = st.text_input(
                    "This profile's weekly report time (24-hour, server local time)",
                    value=str((selected_email_profile or {}).get("weekly_time") or "08:00"),
                    key=f"mail_profile_weekly_time_{profile_key}", help="HH:MM, for example 08:00. This schedule belongs only to this profile."
                )
            st.caption("This profile sends only on its own configured weekday/time and includes only its assigned areas in the summary and PDF attachments.")
            save_email_profile = st.form_submit_button("Save Email Profile, Recipients, Schedule and Area Routing", type="primary", width="stretch")

        if save_email_profile:
            try:
                from inventory_notifications import parse_recipients
                clean_name = profile_name_input.strip()
                if not clean_name:
                    raise ValueError("Enter a profile name.")
                if profile_active_input and email_area_rows and not profile_area_labels:
                    raise ValueError("An active email profile must be assigned at least one active area.")
                all_profile_recipient_values = {
                    "release_to": profile_release_to, "release_cc": profile_release_cc,
                    "adjustment_to": profile_adjustment_to, "adjustment_cc": profile_adjustment_cc,
                    "out_of_stock_to": profile_out_to, "out_of_stock_cc": profile_out_cc,
                    "low_stock_to": profile_low_to, "low_stock_cc": profile_low_cc,
                    "weekly_to": profile_weekly_to, "weekly_cc": profile_weekly_cc,
                }
                for recipient_field, recipient_value in all_profile_recipient_values.items():
                    try:
                        parse_recipients(recipient_value)
                    except ValueError as exc:
                        raise ValueError(f"{recipient_field.replace('_', ' ').title()}: {exc}") from exc
                try:
                    hour_text, minute_text = profile_weekly_time.strip().split(":", 1)
                    if not (0 <= int(hour_text) <= 23 and 0 <= int(minute_text) <= 59):
                        raise ValueError
                    profile_weekly_time = f"{int(hour_text):02d}:{int(minute_text):02d}"
                except (ValueError, TypeError):
                    raise ValueError("Profile weekly report time must be in 24-hour HH:MM format, for example 08:00.")
                if profile_weekly_day not in {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"}:
                    raise ValueError("Choose a valid weekly report day for this profile.")
                chosen_email_area_ids = sorted({int(email_area_option_map[label]) for label in profile_area_labels})
                with db_cursor() as (_, cur):
                    if selected_email_profile_id:
                        cur.execute(
                            "UPDATE email_notification_profiles SET profile_name=%s,release_to=%s,release_cc=%s,adjustment_to=%s,adjustment_cc=%s,"
                            "out_of_stock_to=%s,out_of_stock_cc=%s,low_stock_to=%s,low_stock_cc=%s,weekly_to=%s,weekly_cc=%s,weekly_day=%s,weekly_time=%s,active=%s,updated_at=NOW() WHERE id=%s",
                            (clean_name, profile_release_to.strip(), profile_release_cc.strip(), profile_adjustment_to.strip(), profile_adjustment_cc.strip(),
                             profile_out_to.strip(), profile_out_cc.strip(), profile_low_to.strip(), profile_low_cc.strip(),
                             profile_weekly_to.strip(), profile_weekly_cc.strip(), profile_weekly_day, profile_weekly_time, 1 if profile_active_input else 0, selected_email_profile_id),
                        )
                        saved_profile_id = selected_email_profile_id
                        cur.execute("DELETE FROM email_area_routes WHERE profile_id=%s", (saved_profile_id,))
                    else:
                        cur.execute(
                            "INSERT INTO email_notification_profiles (profile_name,release_to,release_cc,adjustment_to,adjustment_cc,out_of_stock_to,out_of_stock_cc,low_stock_to,low_stock_cc,weekly_to,weekly_cc,weekly_day,weekly_time,active) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (clean_name, profile_release_to.strip(), profile_release_cc.strip(), profile_adjustment_to.strip(), profile_adjustment_cc.strip(),
                             profile_out_to.strip(), profile_out_cc.strip(), profile_low_to.strip(), profile_low_cc.strip(),
                             profile_weekly_to.strip(), profile_weekly_cc.strip(), profile_weekly_day, profile_weekly_time, 1 if profile_active_input else 0),
                        )
                        saved_profile_id = int(cur.lastrowid)
                    for area_id in chosen_email_area_ids:
                        cur.execute(
                            "INSERT INTO email_area_routes(area_id,profile_id) VALUES(%s,%s) "
                            "ON DUPLICATE KEY UPDATE profile_id=VALUES(profile_id),updated_at=NOW()",
                            (area_id, saved_profile_id),
                        )
                    write_audit(
                        cur, "EMAIL_PROFILE_SAVED",
                        f"profile_id={saved_profile_id}; profile_name={clean_name}; active={profile_active_input}; area_ids={chosen_email_area_ids}",
                        actor_user_id=int(user["id"]),
                    )
                st.session_state["mail_profile_notice"] = f"Email profile '{clean_name}' saved with {len(chosen_email_area_ids)} area route(s), weekly schedule {profile_weekly_day.title()} at {profile_weekly_time}."
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save Email Profile: {type(exc).__name__}: {exc}")

        profile_notice = st.session_state.pop("mail_profile_notice", None)
        if profile_notice:
            st.success(profile_notice)

        st.markdown("#### Current email area routing")
        email_route_rows = fetch_all(
            "SELECT a.id AS area_id,a.area_name,a.spare_type,ep.id AS profile_id,ep.profile_name,ep.active "
            "FROM email_area_routes er JOIN areas a ON a.id=er.area_id "
            "JOIN email_notification_profiles ep ON ep.id=er.profile_id "
            "ORDER BY a.area_name,a.spare_type,a.id"
        )
        if email_route_rows:
            st.dataframe([{
                "Area": f"{r['area_name']} — {str(r['spare_type']).title()} (ID {r['area_id']})",
                "Profile": r["profile_name"], "Profile Active": bool(r["active"]), "Profile ID": r["profile_id"],
            } for r in email_route_rows], width="stretch", hide_index=True)
        else:
            st.warning("No email areas are routed yet. Create an active profile and assign one or more areas. No profile-based category 2–5 email will be sent until an area has an active profile.")

        with st.form("mail_clear_area_routes_form"):
            current_route_options = {
                f"{r['area_name']} — {str(r['spare_type']).title()} (Area ID {r['area_id']}) → {r['profile_name']}": int(r["area_id"])
                for r in email_route_rows
            }
            areas_to_unroute = st.multiselect("Areas to remove from email routing", list(current_route_options), key="mail_unroute_areas")
            unroute_submit = st.form_submit_button("Remove selected email routes")
        if unroute_submit:
            try:
                if not areas_to_unroute:
                    raise ValueError("Select one or more routed areas.")
                removed_ids = [int(current_route_options[label]) for label in areas_to_unroute]
                with db_cursor() as (_, cur):
                    for area_id in removed_ids:
                        cur.execute("DELETE FROM email_area_routes WHERE area_id=%s", (area_id,))
                    write_audit(cur, "EMAIL_AREA_ROUTES_CLEARED", f"area_ids={removed_ids}", actor_user_id=int(user["id"]))
                st.success(f"Removed {len(removed_ids)} email area route(s).")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not remove email routes: {type(exc).__name__}: {exc}")

        st.divider()
        st.subheader("Weekly report tools for the selected profile")
        if not selected_email_profile_id:
            st.info("Save a profile first to send or preview its weekly report.")
        else:
            st.caption("These actions use only the selected profile's recipients, assigned areas, subject profile name, and saved weekly schedule. Sending now bypasses the scheduled time once for this profile only.")
            from inventory_notifications import send_weekly_summary, build_weekly_summary, build_weekly_area_pdfs, parse_recipients
            tool_col1, tool_col2 = st.columns(2)
            with tool_col1:
                if st.button("Send this profile's weekly report now", type="primary", width="stretch", key=f"send_weekly_profile_{selected_email_profile_id}"):
                    try:
                        outcomes = send_weekly_summary(force=True, profile_id=selected_email_profile_id)
                        for result in outcomes:
                            st.write(result)
                        if any(str(result).startswith("FAILED") for result in outcomes):
                            st.warning("This profile's weekly report had one or more failures. Check Mail Logs.")
                        elif outcomes:
                            st.success("Selected profile's weekly send attempt completed. Check Mail Logs for delivery results.")
                    except Exception as exc:
                        st.error(f"Selected profile's weekly report failed: {type(exc).__name__}: {exc}")
            with tool_col2:
                if st.button("Preview this profile's weekly report", width="stretch", key=f"preview_weekly_profile_{selected_email_profile_id}"):
                    try:
                        from email_routing import get_area_ids_for_profile
                        preview_time = datetime.now()
                        preview_area_ids = set(get_area_ids_for_profile(selected_email_profile_id))
                        if not preview_area_ids:
                            raise ValueError("This profile is not assigned to any active area.")
                        preview_subject, preview_text, preview_html = build_weekly_summary(
                            preview_time, area_ids=preview_area_ids, profile_name=str(selected_email_profile.get("profile_name") or "")
                        )
                        preview_attachments = build_weekly_area_pdfs(preview_time, area_ids=preview_area_ids)
                        st.session_state["weekly_profile_preview"] = {
                            "profile_id": selected_email_profile_id,
                            "subject": preview_subject, "text": preview_text, "html": preview_html,
                            "attachments": preview_attachments, "built_at": preview_time,
                            "to": str(selected_email_profile.get("weekly_to") or ""),
                            "cc": str(selected_email_profile.get("weekly_cc") or ""),
                        }
                        st.success("Selected-profile preview built. No email was sent.")
                    except Exception as exc:
                        st.error(f"Could not build profile weekly preview: {type(exc).__name__}: {exc}")
            preview_payload = st.session_state.get("weekly_profile_preview")
            if preview_payload and int(preview_payload.get("profile_id") or 0) == selected_email_profile_id:
                st.markdown("**Selected profile's email headers**")
                st.write({
                    "Profile": str(selected_email_profile.get("profile_name") or ""),
                    "Subject": preview_payload["subject"],
                    "To": preview_payload["to"] or "(not configured)",
                    "CC": preview_payload["cc"] or "(none)",
                    "Scheduled": f"{str(selected_email_profile.get('weekly_day') or 'MONDAY').title()} at {str(selected_email_profile.get('weekly_time') or '08:00')}",
                    "Preview built": preview_payload["built_at"].strftime("%Y-%m-%d %H:%M:%S"),
                })
                if preview_payload["attachments"]:
                    st.markdown("**Attachments for this profile (one PDF per assigned area)**")
                    for attachment_index, (attachment_name, attachment_bytes, attachment_type) in enumerate(preview_payload["attachments"]):
                        st.download_button(
                            f"Download {attachment_name}", data=attachment_bytes, file_name=attachment_name,
                            mime=attachment_type, key=f"weekly_profile_preview_pdf_{selected_email_profile_id}_{attachment_index}_{hash(attachment_name)}",
                        )
                else:
                    st.info("No assigned active areas produced PDF attachments for this profile.")
                with st.expander("View exact HTML email content", expanded=True):
                    components.html(preview_payload["html"], height=950, scrolling=True)
                with st.expander("View plain-text fallback content"):
                    st.text(preview_payload["text"])
                st.download_button(
                    "Download this profile's plain-text weekly report",
                    data=preview_payload["text"].encode("utf-8"),
                    file_name=f"SMK_SpareParts_Weekly_{str(selected_email_profile.get('profile_name') or 'Profile').replace(' ', '_')}_Preview.txt",
                    mime="text/plain", key=f"weekly_profile_preview_text_{selected_email_profile_id}",
                )

    with tabs[3]:
        st.subheader("Outgoing email attempts")
        send_logs = fetch_all("SELECT created_at, result, purpose, request_no, stage, recipient, to_recipients, cc_recipients, attachment_names, subject, details FROM email_send_log ORDER BY id DESC LIMIT 300")
        sent_n = sum(1 for row in send_logs if row.get("result") == "SENT")
        failed_n = sum(1 for row in send_logs if row.get("result") == "FAILED")
        m1, m2, m3 = st.columns(3)
        m1.metric("Logged attempts", len(send_logs))
        m2.metric("SMTP accepted", sent_n)
        m3.metric("Failed attempts", failed_n)
        st.caption("SENT means the SMTP server accepted the message for delivery; it does not guarantee it reached the Inbox. FAILED rows include SMTP/configuration errors when the database is available.")
        if send_logs:
            st.dataframe(send_logs, width="stretch", hide_index=True)
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=list(send_logs[0].keys()))
            writer.writeheader(); writer.writerows(send_logs)
            st.download_button("Download email send log CSV", output.getvalue().encode("utf-8-sig"), "email_send_log.csv", "text/csv")
        else:
            st.info("No email attempts have been logged yet. Use the SMTP connection test or send a stock/weekly notification after saving mail settings.")

        st.divider()
        st.subheader("Mail system / connection diagnostics")
        system_logs = fetch_all("SELECT created_at, event, result, details FROM email_system_log ORDER BY id DESC LIMIT 200")
        st.dataframe(system_logs, width="stretch", hide_index=True) if system_logs else st.info("No SMTP connection tests or inventory notification events have been logged yet.")
        st.divider()
        st.subheader("Stock-alert state")
        stock_states = fetch_all("SELECT s.updated_at, p.part_no, p.description, s.current_status, s.last_notified_status, s.last_attempt_at, s.last_notified_at, s.last_error FROM stock_alert_state s JOIN parts p ON p.id=s.part_id ORDER BY s.last_attempt_at DESC LIMIT 200")
        if stock_states:
            st.dataframe(stock_states, width="stretch", hide_index=True)
        else:
            st.info("No stock-alert states have been evaluated yet. The worker will evaluate alerts on its next cycle.")
        st.subheader("Scheduled weekly-summary deliveries")
        report_logs = fetch_all("SELECT report_type, schedule_key, recipient, result, details, attempted_at, sent_at FROM scheduled_report_log ORDER BY id DESC LIMIT 200")
        st.dataframe(report_logs, width="stretch", hide_index=True) if report_logs else st.info("No weekly-summary deliveries have been attempted yet.")

    with tabs[4]:
        st.subheader("Audit trail")
        logs = fetch_all("SELECT a.created_at, COALESCE(u.username, a.actor_email, 'system') AS actor, a.action, r.request_no, a.details FROM audit_log a LEFT JOIN users u ON u.id=a.actor_user_id LEFT JOIN withdrawal_requests r ON r.id=a.request_id ORDER BY a.id DESC LIMIT 300")
        st.dataframe(logs, width="stretch", hide_index=True)

    with tabs[5]:
        data_migration_page(user)

    with tabs[6]:
        telegram_setup_admin_tab(user)

    with tabs[7]:
        st.subheader("Arduino UNO R4 WiFi storage-door integration")
        st.caption("This page checks connectivity only; it does not unlock or lock the door manually. Configure the host and shared API key in this server's .env and in the Arduino sketch.")
        door_cfg = door_config_status()
        if door_cfg["enabled"] and door_cfg["configured"]:
            st.success(door_cfg["message"])
            st.write(f"Arduino base URL: `{door_cfg['base_url']}`")
            if st.button("Check Arduino connection and relay status", type="primary", key="admin_check_arduino_door"):
                health = check_door_health()
                if health.get("ok"):
                    payload = health.get("payload") or {}
                    st.success(f"Arduino is reachable. Relay state: {payload.get('relay', payload.get('state', 'reported'))}; server unlock active: {payload.get('server_unlock_active', 'unknown')}; RFID unlock active: {payload.get('rfid_unlock_active', 'unknown')}.")
                else:
                    st.error(health.get("message", "Arduino health check failed."))
        elif door_cfg["enabled"]:
            st.warning(door_cfg["message"])
        else:
            st.info(door_cfg["message"])
        with st.expander("Configuration checklist", expanded=not door_cfg["configured"]):
            st.markdown(
                "1. Set `ARDUINO_DOOR_ENABLED=1` in `.env`. \n"
                "2. Set `ARDUINO_DOOR_BASE_URL=http://<reserved-arduino-ip>` in `.env`. \n"
                "3. Set `ARDUINO_DOOR_API_KEY` to the same unique random key used in `arduino_secrets.h` (at least 32 characters). \n"
                "4. Save `.env` and restart Streamlit / the approval processor. \n"
                "5. Upload the supplied `RFID_Storage_Network.ino` to the UNO R4 WiFi. Reserve its IP address in the router and restrict port 80 to the application server where possible."
            )
        st.warning("Safety behavior: relay HIGH is locked and LOW is unlocked. The Arduino auto-locks after its configured timeout if no receipt confirmation arrives. RFID remains enabled as the backup. Keep the Arduino on a trusted internal network; the HTTP API key is not encrypted in transit.")
        door_logs_path = Path(__file__).resolve().parent / "logs" / "door_control.log"
        if door_logs_path.exists():
            try:
                log_lines = door_logs_path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
                st.subheader("Recent door-control log")
                st.code("\n".join(log_lines) or "No door-control events logged yet.", language="json")
            except OSError as exc:
                st.caption(f"Door log could not be read: {exc}")


def change_password_page(user: dict) -> None:
    st.title("Change Password")
    if user.get("must_change_password"):
        st.warning("This is the initial administrator account. Change the default password before accessing the inventory system.")
    st.caption("Choose a unique password with at least 6 characters.")
    with st.form("change_password_form"):
        current_password = st.text_input("Current password", type="password")
        new_password = st.text_input("New password (6+ characters)", type="password")
        confirm_password = st.text_input("Confirm new password", type="password")
        submit = st.form_submit_button("Update password", type="primary", width="stretch")
    if not submit:
        return
    if new_password != confirm_password:
        st.error("The new password and confirmation do not match.")
        return
    if new_password == current_password:
        st.error("The new password must be different from the current password.")
        return
    try:
        row = fetch_one("SELECT password_hash FROM users WHERE id=%s AND active=1", (int(user["id"]),))
        if not row or not verify_password(current_password, row["password_hash"]):
            st.error("The current password is incorrect.")
            return
        new_hash = hash_password(new_password)
        with db_cursor() as (_, cur):
            cur.execute(
                "UPDATE users SET password_hash=%s, must_change_password=0, updated_at=NOW() WHERE id=%s",
                (new_hash, int(user["id"])),
            )
            write_audit(cur, "PASSWORD_CHANGED", "User changed their own password.", actor_user_id=int(user["id"]), actor_email=str(user.get("email", "")))
        st.session_state["user"]["must_change_password"] = 0
        st.session_state["password_change_notice"] = "Password updated successfully. You can now access your permitted pages."
        st.rerun()
    except Exception as exc:
        st.error(f"Could not update the password: {type(exc).__name__}: {exc}")


def _render_navigation_page(page_key: str) -> None:
    notice = st.session_state.pop("password_change_notice", None)
    if notice and page_key != "change_password":
        st.success(notice)
    if page_key == "login":
        login_screen()
        return

    user = st.session_state.get("user")
    if not user:
        login_screen()
        return

    # Default admin credentials are temporary. The database flag is checked on
    # every rerun and only the Change Password page is exposed until changed.
    if user.get("must_change_password") and page_key != "change_password":
        change_password_page(user)
        return

    if not user_can_access_menu(user, page_key):
        st.error("Access denied. This page is not enabled for your account. Ask Admin to update your left-menu permissions.")
        st.stop()

    if page_key == "dashboard":
        dashboard(user)
    elif page_key == "inventory":
        inventory_page(user)
    elif page_key == "spare_management":
        spare_parts_management_page(user)
    elif page_key == "data_migration":
        data_migration_page(user)
    elif page_key == "request_withdrawal":
        request_page(user)
    elif page_key == "my_requests":
        my_requests_page(user)
    elif page_key == "transactions":
        transactions_page(user)
    elif page_key == "reports":
        reports_page(user)
    elif page_key == "approval_status":
        approvals_page(user)
    elif page_key == "release_parts":
        release_page(user)
    elif page_key == "change_password":
        change_password_page(user)
    elif page_key == "administration":
        admin_page(user)


def _make_nav_entry(page_key: str):
    def _entrypoint():
        _render_navigation_page(page_key)
    _entrypoint.__name__ = f"spare_parts_page_{page_key}"
    return _entrypoint


NAV_PAGE_DEFINITIONS = [
    {"key": "dashboard", "title": "Dashboard", "icon": "📊", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "inventory", "title": "Parts Inventory", "icon": "📦", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "spare_management", "title": "Spare Parts Management", "icon": "🧰", "roles": ("ADMIN", "PIC", "ENGINEER")},
    {"key": "request_withdrawal", "title": "Request Withdrawal", "icon": "📝", "roles": ("ADMIN", "REQUESTOR")},
    {"key": "my_requests", "title": "My Requests", "icon": "📋", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "transactions", "title": "Stock Transactions", "icon": "🔄", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "reports", "title": "Reports", "icon": "📈", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "approval_status", "title": "Engineer Approval", "icon": "✅", "roles": ("ADMIN", "ENGINEER")},
    {"key": "release_parts", "title": "Release Approved Parts", "icon": "📤", "roles": ("ADMIN", "PIC", "REQUESTOR", "ENGINEER")},
    {"key": "change_password", "title": "Change Password", "icon": "🔑", "roles": ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")},
    {"key": "administration", "title": "Administration", "icon": "⚙️", "roles": ("ADMIN",)},
]


def run_navigation() -> None:
    user = st.session_state.get("user")
    if user:
        must_change = bool(user.get("must_change_password", 0))
        with st.sidebar:
            st.divider()
            st.caption(f"Signed in: {user_label(user)}")
            if must_change:
                st.warning("Change the initial password to continue.")
            else:
                if st.button("Sign out", key="sidebar_sign_out", width="stretch"):
                    st.session_state.pop("user", None)
                    st.session_state.pop("_menu_access_snapshot", None)
                    st.rerun()
            if not must_change:
                st.caption("Engineer/Admin approval starts the withdrawal. Admin, PIC, or Engineer can record the physical stock release; the original requestor confirms receipt on Release Approved Parts to complete the request and relock the Arduino door.")

        if must_change:
            page_defs = [next(p for p in NAV_PAGE_DEFINITIONS if p["key"] == "change_password")]
        else:
            role = str(user.get("role", "")).upper()
            _refresh_menu_access_snapshot(user)
            page_defs = [
                p for p in NAV_PAGE_DEFINITIONS
                if role in p["roles"] and user_can_access_menu(user, p["key"])
            ]
            if not page_defs:
                # Change Password is always allowed and serves as the recovery route.
                page_defs = [next(p for p in NAV_PAGE_DEFINITIONS if p["key"] == "change_password")]
        default_key = "change_password" if must_change else (
            "dashboard" if any(p["key"] == "dashboard" for p in page_defs) else page_defs[0]["key"]
        )
        pages = [
            st.Page(
                _make_nav_entry(item["key"]),
                title=item["title"],
                icon=item["icon"],
                default=(item["key"] == default_key),
            )
            for item in page_defs
        ]
    else:
        st.session_state.pop("_menu_access_snapshot", None)
        pages = [st.Page(_make_nav_entry("login"), title="Login", icon="🔐", default=True)]

    selected_page = st.navigation(pages, position="sidebar")
    selected_page.run()


@st.cache_resource(show_spinner="Checking database and creating tables if needed…")
def initialize_database_on_startup() -> bool:
    # The database and tables are created automatically on first launch.
    db.init_db()
    # Establish one silent stock-alert baseline for pre-existing/migrated inventory.
    # Legacy stock must not generate bulk notification email just because the new
    # alert-state table is missing or stale. New imports seed their own baseline.
    from inventory_notifications import initialize_stock_alert_baseline
    initialize_stock_alert_baseline()
    return True


# Use the SMK visual identity from the supplied Production + Andon dashboard.
apply_branding()

try:
    initialize_database_on_startup()
except Exception as exc:
    st.title("Database setup required")
    st.error("The application could not connect to MySQL/MariaDB or create its database/tables.")
    st.markdown(
        "Check `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, and `DB_NAME` in the local `.env` file. "
        "The configured database account must be allowed to create the database during first startup. "
        "Save `.env` and restart the application after correcting the settings."
    )
    st.code(f"{type(exc).__name__}: {exc}")
    st.stop()


if __name__ == "__main__":
    run_navigation()
