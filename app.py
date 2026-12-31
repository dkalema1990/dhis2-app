import os
import streamlit as st
import gsheets
import auth
import ui

st.set_page_config(page_title="DHIS2 Performance & Action Tracker", page_icon="📊", layout="wide")
ui.apply()                      # one look for every page (see ui.py)

# ---------------------------------------------------------------------
# Login (backed by the "Users" worksheet in Google Sheets)
# ---------------------------------------------------------------------
if "user" not in st.session_state:
    st.markdown("<style>[data-testid='stSidebar'], [data-testid='stSidebarCollapsedControl']{display:none}</style>",
                unsafe_allow_html=True)       # no menu before login
    _l, _m, _r = st.columns([1, 1.5, 1])
    with _m:
        st.markdown("<div style='text-align:center;font-size:3rem;margin-top:1.5rem'>📊</div>", unsafe_allow_html=True)
        st.markdown("<div style='text-align:center;font-size:1.7rem;font-weight:800'>Facility Performance &amp; Action Tracker</div>"
                    "<div style='text-align:center;color:#5B6B7B;margin-bottom:1.2rem'>Support supervision, data quality and follow-up in one place</div>",
                    unsafe_allow_html=True)
        if gsheets.is_configured():
            try:
                gsheets.init_sheets()  # creates worksheets + seeds default admin if first run
            except RuntimeError as e:
                st.error(f"Couldn't connect to your Google Sheet: {e}")
                st.info("Double-check: the sheet is shared with your service account's `client_email` as "
                        "**Editor**, `gsheet_id` in your secrets matches the sheet's URL exactly, and the "
                        "Sheets + Drive APIs are enabled on the same Google Cloud project as the service account.")
                st.stop()
            with st.form("login"):
                st.subheader("🔐 Log in")
                u = st.text_input("Username")
                p = st.text_input("Password", type="password")
                go = st.form_submit_button("Log in", type="primary", use_container_width=True)
            if go:
                try:
                    user = auth.verify_login(u, p)
                except RuntimeError as e:
                    st.error(f"Couldn't reach Google Sheets to check your login: {e}")
                    st.stop()
                if user:
                    st.session_state["user"] = user
                    st.rerun()
                else:
                    st.error("Invalid username or password.")
            st.caption("First time? Default admin login is **admin / admin123** — change it in My account as soon as you're in.")
            st.stop()
        else:
            st.warning(
                "**Google Sheets backend isn't configured yet.** Add `gsheet_id` and "
                "`[gcp_service_account]` to your Streamlit secrets to enable login, forms, "
                "and data storage (see README). Until then you can preview the dashboard "
                "with demo data, read-only.")
            if st.button("Continue in read-only preview mode", use_container_width=True):
                st.session_state["user"] = {"username": "preview", "role": "viewer",
                                            "display_name": "Preview (read-only)"}
                st.session_state["use_mock"] = True
                st.rerun()
            st.stop()

# ---------------------------------------------------------------------
# Role-based navigation, grouped so people find things fast.
# Pages left out of st.navigation disappear from the sidebar; each page still checks the role itself too.
# To change who sees what, edit ROLE_ACCESS below (the page keys are the names on the left).
# ---------------------------------------------------------------------
role = st.session_state["user"]["role"]
HERE = os.path.dirname(os.path.abspath(__file__))

# key: (file, sidebar title, icon, section)
PAGES = {
    "home":       ("pages/0_home.py",                "Home",                   "🏠", "Overview"),
    "facility":   ("pages/1_facility_dashboard.py",  "Facility dashboard",     "🏥", "Overview"),
    "activities": ("pages/5_activities_dashboard.py", "Activities dashboard",  "📊", "Overview"),
    "visit":      ("pages/9_visit_tools.py",         "Supervision visit", "🤝", "Visits & quality"),
    "dqa":        ("pages/11_dqa.py",                "Data quality (RDQA)",    "✅", "Visits & quality"),
    "competency": ("pages/6_competency.py",          "Competency",             "🎓", "Visits & quality"),
    "evidence":   ("pages/7_visit_evidence.py",      "Visit evidence",         "📎", "Visits & quality"),
    "reports":    ("pages/10_reports.py",            "Reports",                "📄", "Reports"),
    "manage":     ("pages/12_manage_records.py",     "Edit records & evidence", "🛠️", "Admin"),
    "account":    ("pages/8_account.py",             "My account",             "👤", "Account"),
}
ALL = list(PAGES)
ROLE_ACCESS = {
    "viewer":    ["facility", "activities", "reports", "evidence"],
    "submitter": [k for k in ALL if k not in ("manage", "account")],      # submitters do not see My account
    "admin":     ALL,
}
allowed = ROLE_ACCESS.get(role, ROLE_ACCESS["viewer"])

sections = {}
for key in ALL:
    path, title, icon, section = PAGES[key]
    if key in allowed and os.path.exists(os.path.join(HERE, path)):     # skip a page whose file isn't there yet
        sections.setdefault(section, []).append(st.Page(path, title=title, icon=icon))

nav = st.navigation(sections if len(sections) > 1 else next(iter(sections.values())))
nav.run()
