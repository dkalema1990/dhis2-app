"""
mailer.py
---------
Email a report (Word / Excel) to supervisors from inside the app, over any SMTP account.

Secrets (Streamlit "Secrets"):

    [email]
    host = "smtp.gmail.com"          # Office 365: smtp.office365.com
    port = 587                       # 465 = SSL, 587 = STARTTLS
    username = "you@gmail.com"
    password = "app password"        # Gmail: an App Password, not the normal password
    from_name = "Facility Support Reports"     # optional
    from_address = "you@gmail.com"             # optional, defaults to username

The supervisors' addresses are kept in the Sheet (tab Recipients) and edited by an admin; each send is logged (EmailLog).
"""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

import pandas as pd
import streamlit as st

MAX_RECIPIENTS = 25
MAX_BYTES = 20 * 1024 * 1024
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def config() -> dict | None:
    try:
        c = st.secrets.get("email")
    except Exception:
        return None
    if not c:
        return None
    c = dict(c)
    return c if c.get("host") and c.get("username") and c.get("password") else None


def is_configured() -> bool:
    return config() is not None


def valid(addr: str) -> bool:
    return bool(_EMAIL.match((addr or "").strip()))


def parse_addresses(text: str) -> tuple[list, list]:
    """'a@x.org, b@y.org' (commas, semicolons, spaces or new lines) -> (valid, invalid), de-duplicated."""
    good, bad = [], []
    for a in re.split(r"[,;\s]+", text or ""):
        a = a.strip().strip("<>")
        if not a:
            continue
        (good if valid(a) else bad).append(a)
    return list(dict.fromkeys(x.lower() for x in good)), bad


def _clean_header(s: str) -> str:
    return re.sub(r"[\r\n]+", " ", s or "").strip()           # no header injection through the subject / names


def send(to: list, subject: str, body: str, attachments: list, cfg: dict | None = None) -> None:
    """attachments: [(filename, bytes, mime)]. Raises RuntimeError with a readable message."""
    cfg = cfg or config()
    if not cfg:
        raise RuntimeError("Email isn't set up yet: add an [email] section to the app's secrets.")
    to = [a for a in dict.fromkeys(to) if valid(a)]
    if not to:
        raise RuntimeError("No valid email address to send to.")
    if len(to) > MAX_RECIPIENTS:
        raise RuntimeError(f"At most {MAX_RECIPIENTS} recipients at a time.")
    if sum(len(b) for _, b, _ in attachments) > MAX_BYTES:
        raise RuntimeError("The attachment is too large to email (over 20 MB).")
    msg = EmailMessage()
    sender = cfg.get("from_address") or cfg["username"]
    msg["From"] = formataddr((_clean_header(cfg.get("from_name", "")), sender))
    msg["To"] = ", ".join(to)
    msg["Subject"] = _clean_header(subject) or "Report"
    msg.set_content(body or "Please find the report attached.")
    for name, data, mime in attachments:
        main, _, sub = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=_clean_header(name))
    port = int(cfg.get("port") or 587)
    try:
        if port == 465:
            with smtplib.SMTP_SSL(cfg["host"], port, context=ssl.create_default_context(), timeout=30) as s:
                s.login(cfg["username"], cfg["password"]); s.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], port, timeout=30) as s:
                s.ehlo()
                if cfg.get("starttls", True) not in (False, "false", "no"):
                    s.starttls(context=ssl.create_default_context()); s.ehlo()
                if cfg.get("password"):
                    s.login(cfg["username"], cfg["password"])
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise RuntimeError("The email server refused the username or password. Gmail needs an App Password (not your normal password).")
    except (smtplib.SMTPException, OSError) as e:
        raise RuntimeError(f"Couldn't send the email: {e}")


def panel(key: str, attachments: list, default_subject: str, default_body: str, report_name: str):
    """The 'Email this report' box. `attachments` = [(filename, bytes, mime)]."""
    import gsheets
    user = st.session_state.get("user") or {}
    role = user.get("role")
    with st.expander("📧 Email this report to supervisors"):
        if not is_configured():
            if role == "admin":
                st.info("Email isn't set up. Add this to the app's **Secrets**, then reboot the app:")
                st.code('[email]\nhost = "smtp.gmail.com"\nport = 587\nusername = "you@gmail.com"\npassword = "your app password"\n'
                        'from_name = "Facility Support Reports"', language="toml")
                st.caption("Gmail: turn on 2-step verification, then create an **App Password** and use it as the password. "
                           "Office 365: host `smtp.office365.com`, port 587 (the account must allow SMTP).")
            else:
                st.info("Email isn't set up yet. Ask an admin.")
            return
        if role not in ("submitter", "admin"):
            st.info("Only submitters and admins can email reports.")
            return
        try:
            rec = gsheets.get_recipients()
        except RuntimeError as e:
            st.error(f"Couldn't load the supervisors list: {e}")
            return
        rec = rec[(rec["active"].astype(str).str.lower() != "no") & (rec["email"].astype(str).str.strip() != "")] if not rec.empty else rec
        names = {f"{r['name'] or r['email']} <{r['email']}>": r["email"] for _, r in rec.iterrows()}
        picked = st.multiselect("Supervisors", list(names), key=f"{key}_to",
                                help="The list is kept by an admin in the box at the bottom.") if names else []
        if not names:
            st.caption("No supervisors saved yet. Type addresses below, or an admin can save a list at the bottom.")
        extra = st.text_area("Other email addresses (optional)", key=f"{key}_extra", height=70, placeholder="name@example.org, another@example.org")
        subject = st.text_input("Subject", default_subject, key=f"{key}_subj")
        body = st.text_area("Message", default_body, key=f"{key}_body", height=140)
        st.caption("Attached: " + ", ".join(f"{n} ({len(b) / 1024:.0f} KB)" for n, b, _ in attachments))
        if st.button("📨 Send email", type="primary", key=f"{key}_send"):
            ex_ok, ex_bad = parse_addresses(extra)
            to = list(dict.fromkeys([names[p] for p in picked] + ex_ok))
            if ex_bad:
                st.error("These don't look like email addresses: " + ", ".join(ex_bad))
            elif not to:
                st.warning("Pick a supervisor or type an address first.")
            else:
                try:
                    with st.spinner("Sending..."):
                        send(to, subject, body, attachments)
                    st.success(f"Sent to {len(to)} recipient(s): " + ", ".join(to))
                    status = "sent"
                except RuntimeError as e:
                    st.error(str(e))
                    status = "failed: " + str(e)[:120]
                try:
                    gsheets.append_record("EmailLog", {"sent_by": user.get("display_name", ""), "report": report_name,
                                                       "recipients": ", ".join(to), "subject": subject, "status": status})
                except RuntimeError:
                    pass
        if role == "admin":
            st.markdown("**Supervisors list** (admin)")
            base = gsheets.get_recipients()
            if base.empty:
                base = pd.DataFrame({"name": [""], "email": [""], "title": [""], "active": ["yes"]})
            ed = st.data_editor(base, num_rows="dynamic", hide_index=True, use_container_width=True, key=f"{key}_rec_editor",
                                column_config={"active": st.column_config.SelectboxColumn(options=["yes", "no"])})
            if st.button("💾 Save supervisors list", key=f"{key}_rec_save"):
                bad = [e for e in ed["email"].astype(str).str.strip() if e and not valid(e)]
                if bad:
                    st.error("Fix these addresses first: " + ", ".join(bad))
                else:
                    try:
                        gsheets.save_recipients(ed.assign(active=ed["active"].replace("", "yes")))
                        st.success("Saved.")
                        st.rerun()
                    except RuntimeError as e:
                        st.error(f"Couldn't save: {e}")
