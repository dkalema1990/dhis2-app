"""
kobo.py
--------
Pulls DQA / Support Supervision / Learning Visit submissions from KoboToolbox
into the matching Google Sheet tabs, so the Activities Dashboard (and its admin
edit/delete panel) keeps working from ONE place: the Sheet.

How it works
  * Each submission is stored once, tagged with its Kobo ID in a `kobo_id` column.
  * Syncing is safe to repeat: submissions already in the Sheet are skipped.
  * Deleting a row in the app does NOT delete it from Kobo (Kobo stays the raw
    record); the app remembers the deleted ID so the next sync doesn't re-import it.
  * Edits made in the app stay in the Sheet. A sync never overwrites an imported row.

Configuration (Streamlit secrets) — see KOBO_SETUP section of the README:

    [kobo]
    server = "https://kf.kobotoolbox.org"   # or https://eu.kobotoolbox.org, or your own server
    token  = "your-api-token"
    auto_sync = false                        # true = sync once per session when the dashboard opens

    [kobo.forms.DQA]                         # also: SSM, LV
    asset_uid = "aBcDeFgHiJkLmNoPqRsTuV"     # the project's ID, from its URL in Kobo
    form_url  = "https://ee.kobotoolbox.org/x/AbCdEfGh"   # optional: web-form link for the dashboard buttons
    [kobo.forms.DQA.map]                     # optional: sheet column = Kobo question name
    facility = "facility_name"
"""

import json
from urllib.parse import quote

import requests
import streamlit as st

import competency
import gsheets
import dqa
import visit_tools

# Form keys as they appear in the secrets ([kobo.forms.<KEY>]) -> the Sheet tab they feed.
FORM_SHEETS = ("DQA", "SSM", "LV", "COMP", "TOOLS", "RDQA")
SHEET_FOR = {"DQA": "DQA", "SSM": "SSM", "LV": "LV", "COMP": "Competency", "TOOLS": "VisitTools", "RDQA": "DQAVisit"}
FORM_LABEL = {"DQA": "DQA", "SSM": "Support Supervision", "LV": "Learning Visit", "COMP": "Competency", "TOOLS": "Visit tools", "RDQA": "Full DQA tool"}

# The forms we generate store choice *names* (machine values) in Kobo; the Sheet has always
# held the readable text (that's what the in-app forms write). Translate on the way in.
# Anything not listed here passes through unchanged, so custom forms keep working.
CHOICE_LABELS = {
    ("DQA", "root_cause"): {
        "data_entry_error": "Data entry error",
        "register_source_issue": "Register/source document issue",
        "reporting_timeliness": "Reporting timeliness",
        "double_counting": "Double counting / duplication",
        "denominator_issue": "Denominator issue",
        "staff_not_trained": "Staff not trained",
        "system_technical_issue": "System/technical issue",
        "no_discrepancy": "No discrepancy found",
        "other": "Other",
    },
}


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------
def _plain(x):
    """Streamlit secrets come back as read-only mapping objects; make plain dicts."""
    if hasattr(x, "items"):
        return {k: _plain(v) for k, v in x.items()}
    return x


def config() -> dict:
    """The [kobo] secrets section as a plain dict ({} if absent or secrets missing)."""
    try:
        if "kobo" not in st.secrets:
            return {}
        return _plain(st.secrets["kobo"])
    except Exception:
        return {}


def is_configured() -> bool:
    cfg = config()
    return bool(cfg.get("token")) and any(
        isinstance(v, dict) and v.get("asset_uid") for v in (cfg.get("forms") or {}).values())


def configured_sheets() -> list:
    forms = config().get("forms") or {}
    return [s for s in FORM_SHEETS if isinstance(forms.get(s), dict) and forms[s].get("asset_uid")]


def _server(cfg: dict) -> str:
    return (cfg.get("server") or "https://kf.kobotoolbox.org").rstrip("/")


# ---------------------------------------------------------------------
# Kobo API
# ---------------------------------------------------------------------
def fetch_submissions(server: str, token: str, asset_uid: str, page_size: int = 1000,
                      max_pages: int = 500) -> list:
    """All submissions of one Kobo project, following the API's pagination."""
    url = f"{server}/api/v2/assets/{asset_uid}/data/"
    params = {"format": "json", "limit": page_size}
    headers = {"Authorization": f"Token {token}"}
    out = []
    for _ in range(max_pages):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=60)
        except requests.RequestException as e:
            raise RuntimeError(f"Couldn't reach Kobo at {server}: {e}")
        if r.status_code in (401, 403):
            raise RuntimeError("Kobo rejected the API token (or it has no access to this project). "
                               "Check the token and the project's sharing settings.")
        if r.status_code == 404:
            raise RuntimeError(f"Kobo project '{asset_uid}' wasn't found on {server}. "
                               "Check the asset_uid and which Kobo server you use.")
        if not r.ok:
            raise RuntimeError(f"Kobo returned an error ({r.status_code}): {r.text[:200]}")
        payload = r.json()
        if isinstance(payload, list):                      # some servers return a bare list
            return out + payload
        out.extend(payload.get("results", []))
        url, params = payload.get("next"), None            # `next` already carries its own parameters
        if not url:
            break
    return out


# ---------------------------------------------------------------------
# Location + attachments inside a submission
# ---------------------------------------------------------------------
PHOTO_FIELDS = ("photo_1", "photo_2", "photo_3")
ATTENDANCE_FIELDS = ("attendance_photo", "attendance_file")
LINK_SEP = " | "


def _parse_location(sub: dict, field: str = "location"):
    """(latitude, longitude, accuracy_m) from a Kobo geopoint answer ('lat lon altitude accuracy'),
    falling back to Kobo's own _geolocation. Missing pieces come back as ''."""
    v = _lookup(sub, field)
    if isinstance(v, str) and v.strip():
        parts = v.split()
        try:
            return (str(float(parts[0])), str(float(parts[1])),
                    str(round(float(parts[3]), 1)) if len(parts) > 3 else "")
        except (ValueError, IndexError):
            pass
    geo = sub.get("_geolocation")
    if isinstance(geo, (list, tuple)) and len(geo) >= 2 and geo[0] is not None and geo[1] is not None:
        return str(geo[0]), str(geo[1]), ""
    return "", "", ""


def _abs_url(url: str, server: str) -> str:
    return url if url.startswith("http") else f"{server}{url if url.startswith('/') else '/' + url}"


def _attachment_links(sub: dict, fields, server: str, used: set) -> list:
    """Download links for the attachments belonging to the named file/image questions."""
    atts = sub.get("_attachments") or []
    links = []
    for field in fields:
        fname = _lookup(sub, field)
        if not fname:
            continue
        fname = str(fname).strip()
        for a in atts:
            full = str(a.get("filename") or "")
            hit = (str(a.get("media_file_basename") or "") == fname or full == fname
                   or full.endswith("/" + fname)
                   or str(a.get("question_xpath") or "").split("/")[-1] == field)
            url = a.get("download_url") or ""
            if hit and url and url not in used:
                used.add(url)
                links.append(_abs_url(url, server))
                break
    return links


def _links_by_filenames(sub: dict, names, server: str, used: set) -> list:
    """Download links for attachments whose file name was given as an answer (works for questions
    inside repeating groups, where the answer is just the file name)."""
    atts = sub.get("_attachments") or []
    links = []
    for fname in names:
        fname = str(fname).strip()
        for a in atts:
            full = str(a.get("filename") or "")
            url = a.get("download_url") or ""
            if url and url not in used and (str(a.get("media_file_basename") or "") == fname or full == fname
                                            or full.endswith("/" + fname)):
                used.add(url)
                links.append(_abs_url(url, server))
                break
    return links


def fetch_attachment(url: str):
    """Download one Kobo attachment with the API token. Only URLs on the configured Kobo server are
    fetched, so the token can never be sent anywhere else. Returns (bytes, content_type)."""
    cfg = config()
    server = _server(cfg)
    if not cfg.get("token") or not url.startswith(server + "/"):
        raise RuntimeError("That link isn't on your configured Kobo server.")
    try:
        r = requests.get(url, headers={"Authorization": f"Token {cfg['token']}"}, timeout=60)
    except requests.RequestException as e:
        raise RuntimeError(f"Couldn't reach Kobo: {e}")
    if not r.ok:
        raise RuntimeError(f"Kobo returned {r.status_code} for that attachment.")
    return r.content, r.headers.get("Content-Type", "")


def is_kobo_link(url: str) -> bool:
    server = _server(config())
    return bool(url) and url.startswith(server + "/")


# ---------------------------------------------------------------------
# Submission -> Sheet row
# ---------------------------------------------------------------------
def _lookup(sub: dict, name: str):
    """Value for a Kobo question: exact key first, then by last path segment so questions
    inside groups ('group/facility') match without any configuration."""
    if name in sub:
        return sub[name]
    for k, v in sub.items():
        if isinstance(k, str) and k.split("/")[-1] == name:
            return v
    return None


def submission_id(sub: dict) -> str:
    return str(sub.get("_uuid") or sub.get("_id") or "").strip()


def submission_to_record(sheet: str, sub: dict, column_map: dict | None = None, server: str = "") -> dict:
    """Turn one Kobo submission into a dict keyed by the Sheet's column names."""
    column_map = column_map or {}
    record = {}
    for col in gsheets.SHEET_COLUMNS[sheet]:
        if col == "kobo_id":
            continue
        val = _lookup(sub, column_map.get(col, col))
        if val is None:
            val = ""
        elif isinstance(val, (list, dict)):                # repeat groups etc. kept as text
            val = json.dumps(val, ensure_ascii=False)
        val = str(val)
        record[col] = CHOICE_LABELS.get((sheet, col), {}).get(val, val)

    # Fall back to Kobo's own metadata where the form has no matching question
    if not record.get("timestamp"):
        record["timestamp"] = str(sub.get("_submission_time", ""))
    if "submitted_by" in record and not record["submitted_by"]:
        record["submitted_by"] = str(sub.get("_submitted_by") or "")
    if sheet == "DQA" and not record.get("pushed_to_dhis2"):
        record["pushed_to_dhis2"] = "no"
    record["kobo_id"] = submission_id(sub)

    # Where it happened and what was attached (location question + photo / attendance questions)
    record["latitude"], record["longitude"], record["gps_accuracy_m"] = _parse_location(sub, column_map.get("location", "location"))
    used: set = set()
    attendance = _attachment_links(sub, ATTENDANCE_FIELDS, server, used)
    photos = _attachment_links(sub, PHOTO_FIELDS, server, used)
    for a in sub.get("_attachments") or []:                     # anything else attached still gets kept
        url = a.get("download_url") or ""
        if url and url not in used:
            used.add(url)
            photos.append(_abs_url(url, server))
    record["photo_links"] = LINK_SEP.join(photos)
    record["attendance_links"] = LINK_SEP.join(attendance)
    return record


# ---------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------
def sync_form(form_key: str) -> dict:
    """Import new submissions for one form. Returns counts: fetched / new / already_in_sheet / deleted_skipped.
    For the competency form one submission becomes many rows; `new` counts assessments, `rows` the rows added."""
    cfg = config()
    form = (cfg.get("forms") or {}).get(form_key) or {}
    if not cfg.get("token") or not form.get("asset_uid"):
        raise RuntimeError(f"Kobo isn't configured for {form_key}.")
    sheet = SHEET_FOR[form_key]

    subs = fetch_submissions(_server(cfg), cfg["token"], form["asset_uid"])

    # compare against the live Sheet: read every kobo_id column needed in ONE request
    need = [sheet]
    if form_key == "TOOLS":
        need += list(visit_tools.CHILD_TABS) + ["Competency", "SSM"]
    elif form_key == "RDQA":
        need += list(dqa.CHILD_TABS)
    gsheets.prefetch_kobo_ids(need)
    known = gsheets.get_kobo_ids(sheet)
    deleted = gsheets.get_kobo_deleted_ids(sheet)
    items = competency.load_items() if form_key == "COMP" else None
    if form_key == "COMP" and items.empty:
        raise RuntimeError("The competency checklist is empty, so Kobo submissions can't be read. Open the "
                           "Competency assessment page once as an admin (it creates the checklist), then sync again.")

    pending = {t: [] for t in (visit_tools.MAIN_TAB,) + visit_tools.CHILD_TABS + ("Competency", "SSM")}
    child_known, ipi_labels, routine_labels = {}, {}, {}
    comp_known = comp_deleted = ssm_known = ssm_deleted = set()
    comp_assessments = ssm_reports = comp_empty = 0
    if form_key == "TOOLS":
        child_known = {t: gsheets.get_kobo_ids(t) for t in visit_tools.CHILD_TABS}
        ipi_df, rout_df = visit_tools.load_lists()                  # restore readable indicator names
        ipi_labels = dict(zip(ipi_df["ipi_id"], ipi_df["indicator"]))
        routine_labels = dict(zip(rout_df["indicator_id"], rout_df["indicator"]))
        parts_df = gsheets.get_topic_parts()                        # Parts D/E/F of the topic tools
        items = competency.load_items()                              # the competency part of the visit form
        if items.empty and any(visit_tools._repeat(s_, "rep_competency") for s_ in subs):
            raise RuntimeError("These visits include competency assessments, but the competency checklist is empty. "
                               "Open the Competency assessment page once as an admin (it creates the checklist), "
                               "then sync again.")
        comp_known, comp_deleted = gsheets.get_kobo_ids("Competency"), gsheets.get_kobo_deleted_ids("Competency")
        ssm_known, ssm_deleted = gsheets.get_kobo_ids("SSM"), gsheets.get_kobo_deleted_ids("SSM")

    dqa_lib, dqa_pending, dqa_known = None, {}, {}
    if form_key == "RDQA":
        dqa_lib = gsheets.get_dqa_library()
        if dqa_lib.empty:
            raise RuntimeError("The DQA question library is empty, so the submissions can't be read. Open the DQA tool page, "
                               "import the Excel tool once, then sync again.")
        dqa_pending = {t: [] for t in (dqa.MAIN_TAB,) + dqa.CHILD_TABS}
        dqa_known = {t: gsheets.get_kobo_ids(t) for t in dqa.CHILD_TABS}

    new_records, new_subs, already, skipped_deleted, empty, seen = [], 0, 0, 0, 0, set()
    for sub in subs:
        sid = submission_id(sub)
        if not sid or sid in seen:
            continue
        seen.add(sid)
        if sid in deleted:
            skipped_deleted += 1
        elif sid in known:
            already += 1
        elif form_key == "TOOLS":
            used: set = set()
            tables = visit_tools.submission_to_tables(
                sub, lambda names, _s=sub, _u=used: _links_by_filenames(_s, names, _server(cfg), _u),
                ipi_labels, routine_labels, parts_df)
            for tab in visit_tools.CHILD_TABS:
                if sid not in child_known[tab]:                      # a retry after a partial save never duplicates
                    pending[tab].extend(tables[tab])
            pending[visit_tools.MAIN_TAB].extend(tables[visit_tools.MAIN_TAB])
            # the competency assessments and the support supervision report done inside the same visit
            c_rows, c_empty = visit_tools.competency_rows_from_visit(sub, items)
            fresh = [r for r in c_rows if r["kobo_id"] not in comp_known and r["kobo_id"] not in comp_deleted]
            pending["Competency"].extend(fresh)
            comp_assessments += len({r["assessment_id"] for r in fresh})
            comp_empty += c_empty
            ssm_row = visit_tools.ssm_row_from_visit(
                sub, lambda names, _s=sub, _u=used: _links_by_filenames(_s, names, _server(cfg), _u),
                visit_tools.competency_average(c_rows), _parse_location(sub),
                tables[visit_tools.MAIN_TAB][0]["attendance_upload_links"])
            if ssm_row and sid not in ssm_known and sid not in ssm_deleted:
                pending["SSM"].append(ssm_row)
                ssm_reports += 1
            new_subs += 1
        elif form_key == "RDQA":
            tables = dqa.submission_to_tables(sub, dqa_lib)
            for tab in dqa.CHILD_TABS:
                if sid not in dqa_known[tab]:                          # a retry after a partial save never duplicates
                    dqa_pending[tab].extend(tables[tab])
            dqa_pending[dqa.MAIN_TAB].extend(tables[dqa.MAIN_TAB])
            new_subs += 1
        elif form_key == "COMP":
            rows = competency.submission_to_rows(sub, items, form.get("map") or {})
            if rows:
                new_records.extend(rows)
                new_subs += 1
            else:
                empty += 1                                 # no recognisable answers (checklist changed?)
        else:
            new_records.append(submission_to_record(sheet, sub, form.get("map") or {}, _server(cfg)))
            new_subs += 1

    if form_key == "TOOLS":
        rows_added = 0
        for tab in visit_tools.CHILD_TABS:                           # the visit row goes LAST: it marks the visit as imported
            rows_added += gsheets.append_kobo_rows(tab, pending[tab])
        gsheets.append_kobo_rows("Competency", pending["Competency"])
        gsheets.append_kobo_rows("SSM", pending["SSM"])
        gsheets.append_kobo_rows(visit_tools.MAIN_TAB, pending[visit_tools.MAIN_TAB])
    elif form_key == "RDQA":
        rows_added = 0
        for tab in dqa.CHILD_TABS:                                     # the visit row goes LAST: it marks the assessment as imported
            rows_added += gsheets.append_kobo_rows(tab, dqa_pending[tab])
        gsheets.append_kobo_rows(dqa.MAIN_TAB, dqa_pending[dqa.MAIN_TAB])
    else:
        rows_added = gsheets.append_kobo_rows(sheet, new_records)
    res = {"fetched": len(subs), "new": new_subs, "already_in_sheet": already, "deleted_skipped": skipped_deleted}
    if form_key in ("COMP", "TOOLS", "RDQA"):
        res.update(rows=rows_added, empty=empty)
    gsheets.get_all.clear()                                # new rows were added: dashboards must re-read
    if form_key == "TOOLS":
        res.update(assessments=comp_assessments, reports=ssm_reports, comp_empty=comp_empty)
    return res


def reconcile_ssm_scores() -> int:
    """Fill BLANK Support Supervision scores with the competency average of the same visit (matched by
    visit reference, else facility + date). Returns how many scores were filled."""
    gsheets.get_all.clear()
    ssm = gsheets.get_all("SSM")
    if ssm.empty or "score" not in ssm.columns:
        return 0
    blank = ssm[ssm["score"].isna()]
    if blank.empty:
        return 0
    comp_df = competency.get_assessments()
    if comp_df.empty:
        return 0
    updates = []
    for _, r in blank.iterrows():
        avg, _n = competency.visit_average(comp_df, r.get("facility", ""), r.get("visit_ref", ""),
                                           str(r.get("timestamp", ""))[:10])
        if avg is not None:
            updates.append((int(r["_row"]), "score", competency.score_from_pct(avg)))
    gsheets.set_cells("SSM", updates)
    return len(updates)


def sync_all() -> dict:
    """Sync every configured form. One form failing doesn't stop the others."""
    gsheets.ensure_kobo_columns()
    results = {}
    for sheet in configured_sheets():
        try:
            results[sheet] = sync_form(sheet)
        except RuntimeError as e:
            results[sheet] = {"error": str(e)}
    if any(s in results for s in ("SSM", "COMP")):
        try:
            filled = reconcile_ssm_scores()
            if filled:
                results["_scores_filled"] = filled
        except RuntimeError as e:
            results["_scores_error"] = str(e)
    return results


# ---------------------------------------------------------------------
# Prefilled link to the Kobo web form (used by the dashboard's action buttons)
# ---------------------------------------------------------------------
# The steps of a support supervision visit that are done in Kobo, in order.
STEP_INFO = {
    "TOOLS": ("Support supervision visit (all-in-one form)",
              "The visit tools first; then it asks whether to continue to the competency assessment of each "
              "health worker, and then to the support supervision report."),
    "COMP": ("Competency assessment", "Submit one form per health worker."),
    "SSM": ("Support supervision / mentorship form", "The visit report. Leave the score blank to have it filled in "
                                                     "from the competency average."),
}


def visit_step_keys() -> list:
    """Kobo steps of a visit that have a web-form link in the secrets, in the order they're done. When the
    all-in-one visit form (TOOLS) is linked it already contains the competency assessment and the support
    supervision report, so it is the only step."""
    forms = config().get("forms") or {}
    linked = [k for k in ("TOOLS", "COMP", "SSM") if isinstance(forms.get(k), dict) and forms[k].get("form_url")]
    return ["TOOLS"] if "TOOLS" in linked else linked


def visit_steps(facility: str, data_element: str, period, visit_ref: str, prev_actions: str = "", followup_due: str = "", prev_slots: dict | None = None) -> list:
    """The ordered Kobo steps of a visit, each with a prefilled link carrying the SAME visit reference."""
    out = []
    for key in visit_step_keys():
        url = prefilled_link(key, facility, data_element if key in ("SSM", "TOOLS") else "", period if key == "SSM" else None,
                             extra={"visit_ref": visit_ref, **({"prev_actions": prev_actions, "followup_due": followup_due, "visit_source": "dashboard", **(prev_slots or {})} if key == "TOOLS" else {})})
        title, note = STEP_INFO[key]
        out.append({"key": key, "title": title, "note": note, "url": url})
    return out


def prefilled_link(sheet: str, facility: str, data_element: str, period: str | None = None, extra: dict | None = None):
    """Kobo web-form URL with facility / data element (/ period) filled in, or None if this
    form has no `form_url` configured. Uses Enketo's ?d[question]=value convention."""
    form = (config().get("forms") or {}).get(sheet) or {}
    base = form.get("form_url")
    if not base:
        return None
    cmap = form.get("map") or {}
    values = {"facility": facility, "data_element": data_element}
    if period:
        values["period"] = period
    values.update({kk: vv for kk, vv in (extra or {}).items() if vv})
    parts = [f"d[{cmap.get(col, col)}]={quote(str(v), safe='')}" for col, v in values.items() if v]
    if not parts:
        return base
    return base + ("&" if "?" in base else "?") + "&".join(parts)


# ---------------------------------------------------------------------
# Sync panel for the Activities Dashboard
# ---------------------------------------------------------------------
def _show_results(results: dict):
    for sheet, res in results.items():
        if sheet == "_scores_filled":
            st.success(f"**Support Supervision scores:** {res} filled from the competency average.")
            continue
        if sheet == "_scores_error":
            st.error(f"**Support Supervision scores:** {res}")
            continue
        label = FORM_LABEL.get(sheet, sheet)
        if "error" in res:
            st.error(f"**{label}:** {res['error']}")
        else:
            extra = f", {res['deleted_skipped']} skipped (deleted in the app)" if res["deleted_skipped"] else ""
            if res.get("empty"):
                extra += f", {res['empty']} had no recognisable answers (was the checklist changed after the form was deployed?)"
            if res.get("comp_empty"):
                extra += f", {res['comp_empty']} competency assessment(s) had no recognisable answers (checklist changed after the form was deployed?)"
            what = (f"{res['new']} new assessment(s) ({res.get('rows', 0)} rows)" if sheet == "COMP"
                    else (f"{res['new']} new visit(s) ({res.get('rows', 0)} rows in the tool tabs"
                          + (f", {res['assessments']} competency assessment(s)" if res.get("assessments") else "")
                          + (f", {res['reports']} support supervision report(s)" if res.get("reports") else "") + ")") if sheet == "TOOLS"
                    else f"{res['new']} new")
            st.success(f"**{label}:** {what}, {res['already_in_sheet']} already imported{extra} "
                       f"— {res['fetched']} in Kobo.")


def render_sync_panel():
    """Call near the top of the Activities Dashboard. Shows nothing unless Kobo is configured
    (admins get a short hint). Syncing is limited to submitter/admin roles."""
    user = st.session_state.get("user") or {}
    role = user.get("role")
    if not is_configured():
        if role == "admin":
            st.caption("🔌 Kobo isn't connected yet — add a `[kobo]` section to your secrets to import "
                       "Kobo submissions here.")
        return
    if role not in ("submitter", "admin"):
        return

    with st.container(border=True):
        c1, c2 = st.columns([4, 1], vertical_alignment="center")
        c1.markdown("**🔄 Kobo sync** — import new submissions from Kobo into this dashboard "
                    f"({', '.join(FORM_LABEL[s] for s in configured_sheets())}). Safe to run as often as you like.")
        clicked = c2.button("Sync now", type="primary", use_container_width=True, key="kobo_sync_btn")

        auto = bool(config().get("auto_sync")) and not st.session_state.get("_kobo_auto_done")
        if clicked or auto:
            st.session_state["_kobo_auto_done"] = True
            try:
                with st.spinner("Syncing from Kobo..."):
                    st.session_state["_kobo_last_result"] = sync_all()
            except RuntimeError as e:
                st.session_state["_kobo_last_result"] = {"Kobo": {"error": str(e)}}
            st.rerun()

        last = st.session_state.get("_kobo_last_result")
        if last:
            _show_results(last)