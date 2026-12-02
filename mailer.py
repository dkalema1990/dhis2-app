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
    cfg = dict(cfg, username=str(cfg["username"]).strip(), password=str(cfg.get("password", "")).strip())
    if "gmail" in str(cfg["host"]).lower():
        cfg["password"] = re.sub(r"[^A-Za-z0-9]", "", cfg["password"])          # Google shows the app password in groups of 4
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
    except smtplib.SMTPAuthenticationError as e:
        detail = (e.smtp_error.decode("utf-8", "ignore") if isinstance(e.smtp_error, bytes) else str(e.smtp_error))[:160]
        raise RuntimeError(f"The email server refused the username or password (server said: {e.smtp_code} {detail}). "
                           + ("Microsoft 365 / Outlook: the mailbox must have 'Authenticated SMTP' enabled by your administrator, and if the account "
                              "uses multi-factor sign-in you need an app password. Microsoft is also switching off basic SMTP sign-in."
                              if any(x in str(cfg["host"]).lower() for x in ("office365", "outlook", "hotmail", "live.com"))
                              else "Gmail needs an App Password (not your normal password)."))
    except smtplib.SMTPServerDisconnected as e:
        host = str(cfg["host"]).lower()
        ms = any(x in host for x in ("office365", "outlook", "hotmail", "live.com"))
        raise RuntimeError(
            f"The email server hung up before the message was sent ({e}). Server {cfg['host']}, port {port}. "
            + ("Microsoft 365 usually does this when SMTP AUTH is switched off for the mailbox or the whole organisation "
               "(Exchange admin: Users > Active users > the mailbox > Mail > Manage email apps > tick 'Authenticated SMTP'; "
               "also check the organisation-wide SMTP AUTH setting). Host must be smtp.office365.com, port 587, starttls = true, "
               "and the username must be the full mailbox address. If your admin will not enable it, use a dedicated Gmail account with an App Password instead."
               if ms else
               "Check the host and port match: 587 needs starttls = true, 465 is SSL. If both are right, the provider is refusing the sign-in method; "
               "try the other port."))
    except (smtplib.SMTPException, OSError) as e:
        raise RuntimeError(f"Couldn't send the email: {e} (server {cfg['host']}, port {port})")


def diagnose(cfg=None) -> list:
    """Step-by-step connection test (no email is sent). Returns lines to show an admin."""
    import socket
    cfg = cfg or config()
    host, port = str(cfg["host"]).strip(), int(cfg.get("port") or 587)
    out = [f"Settings in use: host={host}, port={port}, starttls={cfg.get('starttls', True)}, username={cfg.get('username')}"]
    if "gmail" in host.lower() and not str(cfg.get("username", "")).lower().endswith(("@gmail.com", "@googlemail.com")):
        out.append("⚠ Host is Gmail but the username isn't a gmail address (a Google Workspace address is fine if it is a Google account).")
    if port == 465 and cfg.get("starttls") in (True, "true"):
        out.append("ℹ Port 465 uses SSL; starttls is ignored.")
    try:
        socket.create_connection((host, port), timeout=15).close()
        out.append("✅ 1. Reached the server.")
    except OSError as e:
        out.append(f"❌ 1. Could not reach {host}:{port} ({e}). The app's hosting may block outgoing email on this port, or the host name is wrong. Try the other port (587 <-> 465).")
        return out
    try:
        if port == 465:
            s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20)
        else:
            s = smtplib.SMTP(host, port, timeout=20); s.ehlo()
            if cfg.get("starttls", True) not in (False, "false", "no"):
                s.starttls(context=ssl.create_default_context()); s.ehlo()
        out.append("✅ 2. Secure connection set up.")
    except Exception as e:
        out.append(f"❌ 2. Secure connection failed: {e}. Port and starttls don't match: use port 587 with starttls = true, or port 465.")
        return out
    try:
        pw = str(cfg.get("password", "")).strip()
        if "gmail" in host.lower():
            pw = re.sub(r"[^A-Za-z0-9]", "", pw)
        s.login(str(cfg["username"]).strip(), pw)
        out.append("✅ 3. Sign-in accepted. Sending should work.")
    except smtplib.SMTPAuthenticationError as e:
        out.append(f"❌ 3. Sign-in refused ({e.smtp_code}). For Gmail use a 16-character App Password and the full address.")
    except Exception as e:
        out.append(f"❌ 3. Server closed the connection at sign-in: {e}.")
    finally:
        try: s.quit()
        except Exception: pass
    return out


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
            if st.button("🔧 Test email connection (sends nothing)", key=f"{key}_diag"):
                for line in diagnose():
                    st.write(line)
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