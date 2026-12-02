import streamlit as st
import db


def login_form():
    """Render the login form.

    On successful login, trigger one Streamlit rerun so the login form is removed
    from the rendered page. Database initialization is cached in app.py, so this
    rerun does not repeat the expensive startup/migration work.
    """
    st.subheader("🔐 Log in")
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in", type="primary")
        if submitted:
            try:
                user = db.verify_login(username.strip(), password)
            except db.AccountLockedError as e:
                db.log_audit(username.strip(), "login_locked", "user", None, str(e))
                st.error(f"🔒 {e}")
                return st.session_state.get("user")

            if user:
                st.session_state["user"] = {
                    "id": user["id"],
                    "username": user["username"],
                    "full_name": user["full_name"],
                    "role": user["role"],
                    "area_id": user["area_id"],
                }
                db.log_audit(st.session_state["user"], "login_success", "user", user["id"])
                # A rerun is required here because Streamlit cannot remove widgets
                # that were already rendered earlier in the same script run.
                # initialize_database_once() in app.py is cached, so this is only
                # a fast UI-state rerun rather than a second database initialization.
                st.rerun()
            else:
                db.log_audit(username.strip(), "login_failed", "user", None,
                              f"Failed login attempt for username '{username.strip()}'")
                st.error("Invalid username or password, or account is disabled.")
    return st.session_state.get("user")


def current_user():
    return st.session_state.get("user")


def logout_button():
    user = current_user()
    if user:
        with st.sidebar:
            st.caption(f"Logged in as **{user['full_name']}** ({user['role']})")
            if st.button("Log out"):
                db.log_audit(user, "logout", "user", user["id"])
                del st.session_state["user"]
                st.rerun()


def require_role(*allowed_roles):
    """Call at the top of a page. Stops the page (after showing login/error) if not authorized."""
    user = current_user()
    if not user:
        user = login_form()
        if not user:
            st.stop()
    if user["role"] not in allowed_roles:
        st.error(f"Your account role ('{user['role']}') doesn't have access to this page.")
        st.stop()
    logout_button()
    return user
