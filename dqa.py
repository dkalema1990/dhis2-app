"""
dqa.py
------
The RDQA / data quality assessment tool (Excel template) as one Kobo form that syncs into the Sheet.

  parse_template(xlsx)      read the Excel tool -> a dict (info, data elements, systems questions, ...)
  to_library_rows(tool)     -> rows for the DQALibrary tab (the editable copy the form is built from)
  build_xlsform(library, facilities)   the Kobo form
  submission_to_tables(sub, library)   one Kobo submission -> rows for the result tabs

Parts of the Excel tool and where they go in the form:
  Information page          -> facility, date, period, assessment team and site team
  Part 1 Systems            -> five components, each question Yes completely / Partly / Not at all / N/A + comment
  Part 2 Availability       -> three questions, Yes/No for each data element
  Part 3 Data validation    -> recount vs 106A vs DHIS2 vs UGEMR vs CPHL per data element, with % deviation
  Part 2a Chart review      -> optional list of client files checked
  Part 4 Observations       -> general observations and good practices
  Part 5 Recommendations    -> action plan (also goes to the action tracker)
Not in the form: the big PAPER / EMR data-entry sheets (thousands of rows pasted from a register) and the
Site Feedback Form (a summary; the app builds that from the results).
"""
import io
import re

import pandas as pd

import competency

LIB_COLS = ["kind", "key", "group", "text", "extra", "active"]
ANSWERS = [("yes", "Yes completely"), ("partly", "Partly"), ("no", "Not at all"), ("na", "Not applicable")]
ANSWER_LABEL = dict(ANSWERS)
POINTS = {"yes": 2, "partly": 1, "no": 0}
YES_NO = [("yes", "Yes"), ("no", "No")]
DEVIATION_LIMIT = 10.0            # % - the template gives no limit; +/-10% is the usual RDQA tolerance
SOURCES = [("A", "Recount / joint count at the site (the verified value)"), ("B", "Facility HMIS 106A (primary check)"),
           ("C", "DHIS2 (cross-check)"), ("D", "UgEMR (cross-check)"), ("E", "CPHL dashboard (cross-check)")]

MAIN_TAB = "DQAVisit"
CHILD_TABS = ("DQASystems", "DQAAvailability", "DQAValidation", "DQAChart", "DQANotes", "VisitActions", "DQA")
LIB_TAB = "DQALibrary"

CHART_TYPES = {"sex": "sex", "status": "status"}
STATUS = [("active", "Active"), ("to", "Transferred out (TO)"), ("ltfu", "Lost to follow-up (LTFU)"), ("dead", "Dead")]
SEX = [("female", "Female"), ("male", "Male")]


def rating(pct):
    """Green >= 85, Amber 70-84, Red < 70 (same bands as the mentorship tools)."""
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return ""
    if p != p:
        return ""
    return "Green" if p >= 85 else ("Amber" if p >= 70 else "Red")


# ---------------------------------------------------------------------
# Reading the Excel tool
# ---------------------------------------------------------------------
def _clean(t) -> str:
    return re.sub(r"\s+", " ", str(t if t is not None else "").replace("\n", " ")).strip()


def _strip_lead(t: str) -> str:
    return re.sub(r"^[\s.…•\-]+", "", _clean(t)).strip()


def _find_sheet(wb, *needles):
    for ws in wb.worksheets:
        n = ws.title.lower().replace(" ", "")
        if all(x in n for x in needles):
            return ws
    return None


def _chart_label(h: str) -> str:
    """Tidy a chart-review column heading (the template mentions its original 2018 dates and 'use drop down')."""
    t = _clean(h)
    t = re.sub(r"\(?\s*use\s*drop\s*down\s*\)?", "", t, flags=re.I)
    t = re.sub(r"\s*DD-MM-YYYY", "", t, flags=re.I)
    t = re.sub(r"before\s+(the\s+)?1st\s+July\s+2018", "before the end of the reporting period", t, flags=re.I)
    t = re.sub(r"(by end of|as of)\s+June\s+2018", "at the end of the reporting period", t, flags=re.I)
    t = t.replace("(Famele/Male)", "").replace("(Female/Male)", "")
    t = re.sub(r"\(\s*\)", "", t)
    return re.sub(r"\s+", " ", t).strip(" ,")


def parse_template(source) -> dict:
    """Read the RDQA Excel tool. `source` is a path, bytes or file-like. Raises ValueError with a readable message."""
    from openpyxl import load_workbook
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = load_workbook(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)

    sys_ws = _find_sheet(wb, "part1") or _find_sheet(wb, "systems")
    val_ws = _find_sheet(wb, "datavalidation")
    avail_ws = _find_sheet(wb, "availability")
    info_ws = _find_sheet(wb, "information")
    chart_ws = _find_sheet(wb, "chartreview")
    if not sys_ws or not val_ws:
        raise ValueError("This doesn't look like the DQA tool: I couldn't find the 'Part 1 Systems Assessment' and "
                         "'Part 3 Data Validation' sheets.")
    tool = {"info": {}, "elements": [], "systems": [], "avail": [], "chart": []}

    # ---- data elements and their sources (Part 3 header rows)
    for c in range(4, 40):
        label = _clean(val_ws.cell(1, c).value)
        if not label:
            break
        tool["elements"].append({"label": label, "source": _clean(val_ws.cell(2, c).value)})
    if not tool["elements"] and info_ws:                                    # fall back to the information page
        for c in range(7, 40):
            label = _clean(info_ws.cell(8, c).value)
            if not label:
                break
            tool["elements"].append({"label": label, "source": ""})
    if not tool["elements"]:
        raise ValueError("No data elements were found in the Part 3 sheet (row 1 from column D).")

    if info_ws:
        tool["info"] = {"period": _clean(info_ws["G13"].value), "primary": _clean(info_ws["G10"].value),
                        "cross": _clean(info_ws["G11"].value)}

    # ---- Part 1: systems questions by component
    component, intro = "", ""
    roman = re.compile(r"^(I|II|III|IV|V|VI|VII)\s*[-–—.]\s*\S")
    for r in range(8, sys_ws.max_row + 1):
        a, b = _clean(sys_ws.cell(r, 1).value), _clean(sys_ws.cell(r, 2).value)
        if a.lower() == "total":
            break
        if a and not b and roman.match(a):
            component, intro = a, ""
            continue
        if a and not b and not re.fullmatch(r"\d+", a) and component:     # a lead-in sentence for the questions below it
            intro = a
            continue
        if b and component:
            text = _strip_lead(b)
            if b.lstrip().startswith(("…", "...", ".")) and intro:
                text = f"{intro.rstrip(' ?:')}: {text}"
            elif not (b.lstrip().startswith(("…", "..."))):
                intro = "" if re.fullmatch(r"\d+", a) else intro
            tool["systems"].append({"component": component, "text": text})
    if not tool["systems"]:
        raise ValueError("No systems-assessment questions were found in the Part 1 sheet.")

    # ---- Part 2: availability and completeness questions
    if avail_ws:
        for r in range(8, avail_ws.max_row + 1):
            a, b = _clean(avail_ws.cell(r, 1).value), _clean(avail_ws.cell(r, 2).value)
            if re.fullmatch(r"\d+", a) and b:
                tool["avail"].append(b)

    # ---- Part 2a: chart-review columns
    if chart_ws:
        for r in range(1, 20):
            if re.search(r"serial", _clean(chart_ws.cell(r, 1).value), re.I):
                for c in range(2, 14):
                    h = _clean(chart_ws.cell(r, c).value)
                    if h and not re.fullmatch(r"comments?", h, re.I):
                        tool["chart"].append(h)
                break
    return tool


# ---------------------------------------------------------------------
# Library (the editable copy kept in the Sheet)
# ---------------------------------------------------------------------
def _row(kind, key, group="", text="", extra="", active="yes"):
    return {"kind": kind, "key": key, "group": group, "text": text, "extra": extra, "active": active}


def _chart_kind(label: str) -> str:
    l = label.lower()
    if "dob" in l or "date" in l or "dd-mm" in l or "appointment" in l or "last clinic visit" in l:
        return "date"
    if re.search(r"\bsex\b", l):
        return "sex"
    if "status" in l:
        return "status"
    if "age" in l:
        return "integer"
    return "text"


def to_library_rows(tool: dict) -> pd.DataFrame:
    rows = [_row("info", "period", text=tool["info"].get("period", "")),
            _row("info", "primary", text=tool["info"].get("primary", "")),
            _row("info", "cross", text=tool["info"].get("cross", ""))]
    for i, e in enumerate(tool["elements"], 1):
        rows.append(_row("element", f"e{i}", text=e["label"], extra=e.get("source", "")))
    for i, s in enumerate(tool["systems"], 1):
        rows.append(_row("system", f"s{i:02d}", group=s["component"], text=s["text"]))
    for i, q in enumerate(tool["avail"], 1):
        rows.append(_row("avail", f"a{i}", text=q))
    for i, h in enumerate(tool["chart"], 1):
        rows.append(_row("chart", f"c{i:02d}", text=_chart_label(h), extra=_chart_kind(h)))
    return pd.DataFrame(rows, columns=LIB_COLS)


def normalize_library(df) -> pd.DataFrame:
    out = df.copy() if df is not None else pd.DataFrame()
    for c in LIB_COLS:
        if c not in out.columns:
            out[c] = ""
    out = out[LIB_COLS].fillna("").astype(str)
    for c in LIB_COLS:
        out[c] = out[c].str.strip()
    out["active"] = out["active"].str.lower().replace({"": "yes"})
    return out[out["kind"] != ""].reset_index(drop=True)


def components(lib: pd.DataFrame) -> list:
    s = lib[(lib["kind"] == "system") & (lib["active"] != "no")]
    return list(dict.fromkeys(s["group"]))


def validate_library(lib: pd.DataFrame) -> list:
    errs = []
    if lib[(lib["kind"] == "element") & (lib["active"] != "no")].empty:
        errs.append("There are no active data elements.")
    if lib[(lib["kind"] == "system") & (lib["active"] != "no")].empty:
        errs.append("There are no active systems-assessment questions.")
    keys = lib[lib["kind"].isin(["element", "system", "avail", "chart"])]
    dup = keys[keys.duplicated(["kind", "key"], keys=None)] if False else keys[keys.duplicated(["kind", "key"], keep=False)]
    if not dup.empty:
        errs.append("Duplicate keys: " + ", ".join(sorted(set(dup["key"]))[:5]))
    return errs


def _info(lib, key, default=""):
    m = lib[(lib["kind"] == "info") & (lib["key"] == key)]
    return m["text"].iloc[0] if not m.empty and m["text"].iloc[0] else default


def _component_key(i: int) -> str:
    return f"comp{i + 1}"


# ---------------------------------------------------------------------
# The Kobo form
# ---------------------------------------------------------------------
_SURVEY_COLS = ["type", "name", "label", "hint", "required", "relevant", "default", "appearance",
                "constraint", "constraint_message", "calculation", "read_only"]


def _r(type_, name="", label="", hint="", required="", relevant="", default="", appearance="",
       constraint="", cmsg="", calc="", ro=""):
    return [type_, name, label, hint, required, relevant, default, appearance, constraint, cmsg, calc, ro]


def _short(label: str, n: int = 90) -> str:
    return label if len(label) <= n else label[:n - 1].rstrip() + "…"


def build_xlsform(lib_df: pd.DataFrame, facilities_df=None, form_title: str = "Data Quality Assessment (RDQA)",
                  form_id: str = "dqa_rdqa") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    import visit_tools as vt

    lib = normalize_library(lib_df)
    lib = lib[lib["active"] != "no"]
    errs = validate_library(lib)
    if errs:
        raise ValueError("; ".join(errs))
    els = lib[lib["kind"] == "element"].reset_index(drop=True)
    sysq = lib[lib["kind"] == "system"].reset_index(drop=True)
    avail = lib[lib["kind"] == "avail"].reset_index(drop=True)
    chart = lib[lib["kind"] == "chart"].reset_index(drop=True)
    comps = components(lib)
    comp_idx = {c: i for i, c in enumerate(comps)}

    fac = vt.facility_choices(facilities_df)
    s = []
    # facility is outside the group so the dashboard's DQA button can pre-fill it (Enketo pre-fills top-level questions)
    if fac:
        s += [_r("select_one facilities", "facility", "Name of site (facility)", "Start typing to search. Filled in automatically when opened from the dashboard.", "yes", appearance="autocomplete"),
              _r("text", "facility_other", "Facility name (not in the list)", required="yes", relevant="${facility} = '__other__'")]
    else:
        s += [_r("text", "facility", "Name of site (facility)", "Filled in automatically when opened from the dashboard.", "yes")]
    s += [_r("text", "data_element", "Data element that prompted this assessment (optional)", "Filled in automatically when opened from the dashboard.")]
    s.append(_r("begin_group", "g_info", "Information page", appearance="field-list"))
    s += [_r("text", "district", "District"),
          _r("text", "partner", "Partner at site"),
          _r("date", "visit_date", "Date of review", required="yes", default="today()"),
          _r("text", "reporting_period", "Reporting period verified", required="yes", default="'" + _info(lib, "period").replace("'", "") + "'"),
          _r("text", "assessor", "Lead assessor (your name)"),
          _r("text", "visit_ref", "Reference", "Made automatically - leave as it is.",
             default="concat('Q', format-date(today(), '%Y%m%d'), '-', substr(uuid(), 1, 6))", ro="yes"),
          _r("geopoint", "location", "Location of the site", "Optional - tap to capture the GPS position.")]
    if _info(lib, "primary"):
        s.append(_r("note", "n_primary", "Primary validation: " + _info(lib, "primary")))
    if _info(lib, "cross"):
        s.append(_r("note", "n_cross", "Cross-check: " + _info(lib, "cross")))
    s.append(_r("end_group"))

    for key, title, pre in (("rep_team", "Assessment team", "tm"), ("rep_site", "Site team", "st")):
        s += [_r("begin_repeat", key, title, appearance=""),
              _r("text", f"{pre}_name", "Name", required="yes"),
              _r("text", f"{pre}_role", "Designation / organisation"),
              _r("text", f"{pre}_email", "Email"),
              _r("text", f"{pre}_phone", "Cell phone"),
              _r("end_repeat")]

    # ---- Part 1 systems assessment
    s.append(_r("begin_group", "g_sys", "Part 1 - Systems assessment"))
    pts_names, app_names = {c: [] for c in comps}, {c: [] for c in comps}
    for c in comps:
        ci = comp_idx[c]
        s.append(_r("begin_group", f"g_{_component_key(ci)}", c, appearance="field-list"))
        for _, q in sysq[sysq["group"] == c].iterrows():
            k = q["key"]
            s.append(_r("select_one answers", k, q["text"], required="yes", appearance="horizontal-compact" if False else ""))
            s.append(_r("text", f"{k}_c", "Comment (explain the answer)", "Detailed answers help guide strengthening measures.",
                        required=f"${{{k}}} = 'no'", relevant=f"${{{k}}} != ''", appearance="multiline"))
            pts_names[c].append(f"{k}_pts")
            app_names[c].append(f"{k}_app")
        s.append(_r("end_group"))
    s.append(_r("end_group"))

    # ---- Part 2 availability and completeness
    if avail.empty:
        avail_note = []
    s.append(_r("begin_group", "g_avail", "Part 2 - Availability and completeness of data sources"))
    for _, q in avail.iterrows():
        k = q["key"]
        s.append(_r("begin_group", f"g_{k}", _short(q["text"], 200), appearance="field-list"))
        s.append(_r("begin_group", f"t_{k}", "Data elements", appearance="table-list"))
        for i, e in els.iterrows():
            s.append(_r("select_one yes_no", f"{k}_{e['key']}", f"{e['key'][1:]}. {_short(e['text'], 100)}", required="yes"))
        s.append(_r("end_group"))
        s.append(_r("text", f"{k}_c", "If any answer is No: how might this have affected the reported numbers?",
                    relevant="(" + " or ".join(f"${{{k}_{e['key']}}} = 'no'" for _, e in els.iterrows()) + ")", appearance="multiline"))
        s.append(_r("end_group"))
    s.append(_r("end_group"))

    # ---- Part 3 data verification
    s.append(_r("begin_group", "g_val", "Part 3 - Data validation (recount against reports)"))
    s.append(_r("note", "n_val", "For each data element enter the recount at the site (A), then what was reported. "
                                 "Leave a source blank if it doesn't apply. The % deviation is worked out for you: (reported - A) / A."))
    for i, e in els.iterrows():
        k = e["key"]
        s.append(_r("begin_group", f"g_{k}", f"{k[1:]}. {_short(e['text'], 150)}", appearance="field-list"))
        if e["extra"]:
            s.append(_r("note", f"n_{k}", "Data source: " + e["extra"]))
        s.append(_r("integer", f"{k}_a", "A - Recount at the site (joint count)", required="yes", constraint=". >= 0", cmsg="Enter 0 or more."))
        for code, label in SOURCES[1:]:
            req = "yes" if code in ("B", "C") else ""
            s.append(_r("integer", f"{k}_{code.lower()}", f"{code} - {label}", required=req, constraint=". >= 0", cmsg="Enter 0 or more."))
            s.append(_r("calculate", f"{k}_dev_{code.lower()}", calc=f"if(${{{k}_{code.lower()}}} != '' and ${{{k}_a}} > 0, round((${{{k}_{code.lower()}}} - ${{{k}_a}}) div ${{{k}_a}} * 100, 1), '')"))
            s.append(_r("note", f"{k}_nd_{code.lower()}", f"% deviation vs {code}: ${{{k}_dev_{code.lower()}}}", relevant=f"${{{k}_dev_{code.lower()}}} != ''"))
        s.append(_r("text", f"{k}_cm", "Comments on this data element", appearance="multiline"))
        s.append(_r("end_group"))
    s.append(_r("end_group"))

    # ---- Part 2a chart review (optional)
    if not chart.empty:
        s.append(_r("begin_group", "g_chart", "Chart review (optional)"))
        s.append(_r("select_one yes_no", "do_chart", "Review client files / ART cards now?", required="yes"))
        s.append(_r("begin_repeat", "rep_chart", "Client file", relevant="${do_chart} = 'yes'"))
        for _, c in chart.iterrows():
            t, k = c["extra"], c["key"]
            typ = {"date": "date", "integer": "integer", "sex": "select_one sex", "status": "select_one chart_status"}.get(t, "text")
            s.append(_r(typ, k, c["text"]))
        s.append(_r("text", "ch_comment", "Comments (discrepancies between card, register and EMR)", appearance="multiline"))
        s.append(_r("end_repeat"))
        s.append(_r("end_group"))

    # ---- Part 4 observations
    s.append(_r("begin_group", "g_obs", "Part 4 - General observations about the site"))
    s += [_r("begin_repeat", "rep_general", "General observation"), _r("text", "gen_text", "General observation (e.g. staff are hardworking, heavy workload)", appearance="multiline"), _r("end_repeat"),
          _r("begin_repeat", "rep_good", "Notable good M&E practice"), _r("text", "good_text", "Notable good M&E practice (e.g. evidence of data use)", appearance="multiline"), _r("end_repeat"),
          _r("end_group")]

    # ---- Part 5 recommendations
    s.append(_r("begin_group", "g_rec", "Part 5 - Site recommendations / action points"))
    s.append(_r("note", "n_rec", "Describe the key data-quality weaknesses found and agree an action for each with the site team."))
    s += [_r("begin_repeat", "rep_actions", "Action point"),
          _r("text", "act_challenge", "Identified weakness", required="yes", appearance="multiline"),
          _r("text", "act_action", "Action point (specific activities)", required="yes", appearance="multiline"),
          _r("date", "act_timeline", "Timeline - when to achieve this"),
          _r("text", "act_responsible", "Responsible person(s) / organisation"),
          _r("text", "act_resources", "Resources required", appearance="multiline"),
          _r("end_repeat"), _r("end_group")]

    # ---- scores (hidden calculations, then a summary the assessor sees)
    for c in comps:
        for q_key in [q for q in sysq[sysq["group"] == c]["key"]]:
            s.append(_r("calculate", f"{q_key}_pts", calc=f"if(${{{q_key}}} = 'yes', 2, if(${{{q_key}}} = 'partly', 1, 0))"))
            s.append(_r("calculate", f"{q_key}_app", calc=f"if(${{{q_key}}} = '' or ${{{q_key}}} = 'na', 0, 2)"))
    s.append(_r("begin_group", "g_summary", "Summary"))
    for c in comps:
        ci = comp_idx[c]
        pts = " + ".join(f"${{{n}}}" for n in pts_names[c]) or "0"
        app = " + ".join(f"${{{n}}}" for n in app_names[c]) or "0"
        s.append(_r("calculate", f"{_component_key(ci)}_pct", calc=f"if(({app}) = 0, '', round(({pts}) * 100 div ({app}), 1))"))
        s.append(_r("note", f"n_{_component_key(ci)}", f"{_short(c, 90)}: ${{{_component_key(ci)}_pct}}%", relevant=f"${{{_component_key(ci)}_pct}} != ''"))
    all_pts = " + ".join(f"${{{n}}}" for c in comps for n in pts_names[c]) or "0"
    all_app = " + ".join(f"${{{n}}}" for c in comps for n in app_names[c]) or "0"
    s.append(_r("calculate", "sys_pct", calc=f"if(({all_app}) = 0, '', round(({all_pts}) * 100 div ({all_app}), 1))"))
    s.append(_r("note", "n_sys", "Overall systems score: ${sys_pct}%  (Green 85+, Amber 70-84, Red below 70)", relevant="${sys_pct} != ''"))
    s.append(_r("text", "comments", "Anything else to record", appearance="multiline"))
    s.append(_r("end_group"))

    ch = []
    if fac:
        ch += [("facilities", c, l) for c, l in fac] + [("facilities", "__other__", "Other (not in the list)")]
    ch += [("answers", c, l) for c, l in ANSWERS] + [("yes_no", c, l) for c, l in YES_NO]
    ch += [("sex", c, l) for c, l in SEX] + [("chart_status", c, l) for c, l in STATUS]

    wb = Workbook()
    sv = wb.active
    sv.title = "survey"
    sv.append(_SURVEY_COLS)
    for row in s:
        sv.append(row)
    cs = wb.create_sheet("choices")
    cs.append(["list_name", "name", "label"])
    for row in ch:
        cs.append(list(row))
    st_ = wb.create_sheet("settings")
    st_.append(["form_title", "form_id"])
    st_.append([form_title, form_id])
    for ws, widths in ((sv, [26, 24, 60, 40, 10, 34, 12, 20, 24, 24, 40]), (cs, [20, 30, 46]), (st_, [34, 20])):
        for cell in ws[1]:
            cell.font = Font(name="Arial", bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E79")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.font = Font(name="Arial")
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------
# One Kobo submission -> rows for the Sheet tabs
# ---------------------------------------------------------------------
def _txt(v) -> str:
    return "" if v is None else str(v).strip()


def _flat(sub: dict) -> dict:
    out = {}
    for k, v in sub.items():
        if isinstance(k, str) and not k.startswith("_") and not isinstance(v, (list, dict)):
            out[k.split("/")[-1]] = v
    return out


def _repeat(sub: dict, name: str) -> list:
    for k, v in sub.items():
        if isinstance(k, str) and k.split("/")[-1] == name and isinstance(v, list):
            return [{kk.split("/")[-1]: vv for kk, vv in e.items()} if isinstance(e, dict) else {} for e in v]
    return []


def _num(x):
    try:
        v = float(str(x).strip())
        return None if v != v else v
    except (TypeError, ValueError):
        return None


def deviation(reported, recount):
    """(reported - recount) / recount x 100, or None."""
    r, a = _num(reported), _num(recount)
    if r is None or a is None or a <= 0:
        return None
    return round((r - a) / a * 100, 1)


def component_scores(answers: list) -> dict:
    """answers: [(component, code)] -> {component: {yes, partly, no, na, pct, rating}}"""
    out = {}
    for comp_, code in answers:
        d = out.setdefault(comp_, {"yes": 0, "partly": 0, "no": 0, "na": 0})
        if code in d:
            d[code] += 1
    for d in out.values():
        applicable = d["yes"] + d["partly"] + d["no"]
        d["pct"] = round((2 * d["yes"] + d["partly"]) / (2 * applicable) * 100, 1) if applicable else None
        d["rating"] = rating(d["pct"])
    return out


def submission_to_tables(sub: dict, lib_df: pd.DataFrame) -> dict:
    """-> {tab: [row dict, ...]} for the DQA result tabs. `lib_df` is the DQALibrary the form was built from."""
    lib = normalize_library(lib_df)
    flat = _flat(sub)
    kid = str(sub.get("_uuid") or sub.get("_id") or "").strip()
    fac = _txt(flat.get("facility"))
    if fac == "__other__":
        fac = _txt(flat.get("facility_other"))
    vdate = _txt(flat.get("visit_date"))[:10] or str(sub.get("_submission_time", ""))[:10]
    base = {"visit_ref": _txt(flat.get("visit_ref")), "facility": fac, "visit_date": vdate,
            "timestamp": str(sub.get("_submission_time", "")), "kobo_id": kid}
    els = lib[lib["kind"] == "element"]
    sysq = lib[lib["kind"] == "system"]
    avail = lib[lib["kind"] == "avail"]
    chart = lib[lib["kind"] == "chart"]

    systems, answers = [], []
    for _, q in sysq.iterrows():
        code = _txt(flat.get(q["key"]))
        if not code:
            continue
        answers.append((q["group"], code))
        systems.append({**base, "component": q["group"], "item": q["key"], "question": q["text"],
                        "answer": ANSWER_LABEL.get(code, code), "comment": _txt(flat.get(q["key"] + "_c"))})
    scores = component_scores(answers)
    all_yes = sum(d["yes"] for d in scores.values()); all_partly = sum(d["partly"] for d in scores.values())
    all_no = sum(d["no"] for d in scores.values())
    applicable = all_yes + all_partly + all_no
    sys_pct = round((2 * all_yes + all_partly) / (2 * applicable) * 100, 1) if applicable else None

    availability = []
    for _, q in avail.iterrows():
        for _, e in els.iterrows():
            code = _txt(flat.get(f"{q['key']}_{e['key']}"))
            if code:
                availability.append({**base, "question": q["text"], "data_element": e["text"],
                                     "answer": dict(YES_NO).get(code, code), "comment": _txt(flat.get(q["key"] + "_c"))})

    validation, dqa_rows = [], []
    worst = None
    for _, e in els.iterrows():
        k = e["key"]
        vals = {c: _txt(flat.get(f"{k}_{c.lower()}")) for c, _ in SOURCES}
        if not any(vals.values()):
            continue
        devs = {c: deviation(vals[c], vals["A"]) for c, _ in SOURCES[1:]}
        for d in devs.values():
            if d is not None and (worst is None or abs(d) > worst):
                worst = abs(d)
        validation.append({**base, "data_element": e["text"], "recount_A": vals["A"], "hmis106a_B": vals["B"], "dhis2_C": vals["C"],
                           "ugemr_D": vals["D"], "cphl_E": vals["E"],
                           "dev_106a_pct": devs["B"], "dev_dhis2_pct": devs["C"], "dev_ugemr_pct": devs["D"], "dev_cphl_pct": devs["E"],
                           "within_limit": ("" if devs["B"] is None and devs["C"] is None else
                                            "Yes" if all(abs(d) <= DEVIATION_LIMIT for d in (devs["B"], devs["C"]) if d is not None) else "No"),
                           "comment": _txt(flat.get(k + "_cm"))})
        # the existing DQA tab (reported vs verified) so the DQA dashboard and reports see this too
        reported = vals["C"] or vals["B"]
        if reported and vals["A"]:
            dqa_rows.append({"facility": fac, "data_element": e["text"], "period": _txt(flat.get("reporting_period")),
                             "reported_value": _num(reported), "verified_value": _num(vals["A"]),
                             "discrepancy_reason": _txt(flat.get(k + "_cm")),
                             "submitted_by": _txt(flat.get("assessor")) or str(sub.get("_submitted_by") or ""),
                             "timestamp": base["timestamp"], "kobo_id": kid})

    chart_rows = []
    n_lines = 0
    for i, e in enumerate(_repeat(sub, "rep_chart"), 1):
        n_lines += 1
        for _, c in chart.iterrows():
            v = _txt(e.get(c["key"]))
            if c["extra"] == "sex":
                v = dict(SEX).get(v, v)
            elif c["extra"] == "status":
                v = dict(STATUS).get(v, v)
            if v:
                chart_rows.append({**base, "line": i, "field": c["text"], "value": v})
        if _txt(e.get("ch_comment")):
            chart_rows.append({**base, "line": i, "field": "Comments", "value": _txt(e.get("ch_comment"))})

    notes = [{**base, "kind": "General observation", "text": _txt(e.get("gen_text"))} for e in _repeat(sub, "rep_general") if _txt(e.get("gen_text"))]
    notes += [{**base, "kind": "Good M&E practice", "text": _txt(e.get("good_text"))} for e in _repeat(sub, "rep_good") if _txt(e.get("good_text"))]

    actions = []
    for e in _repeat(sub, "rep_actions"):
        if _txt(e.get("act_challenge")) or _txt(e.get("act_action")):
            actions.append({**base, "challenge": _txt(e.get("act_challenge")), "corrective_action": _txt(e.get("act_action")),
                            "responsible_person": _txt(e.get("act_responsible")), "timeline": _txt(e.get("act_timeline"))[:10],
                            "resources": _txt(e.get("act_resources")), "escalate_to": ""})

    team = lambda rep, pre: "; ".join(
        " - ".join(x for x in (_txt(e.get(f"{pre}_name")), _txt(e.get(f"{pre}_role")), _txt(e.get(f"{pre}_phone"))) if x)
        for e in _repeat(sub, rep) if _txt(e.get(f"{pre}_name")))
    main = {**base, "district": _txt(flat.get("district")), "partner": _txt(flat.get("partner")),
            "reporting_period": _txt(flat.get("reporting_period")),
            "assessor": _txt(flat.get("assessor")) or str(sub.get("_submitted_by") or ""),
            "assessment_team": team("rep_team", "tm"), "site_team": team("rep_site", "st"),
            "systems_pct": sys_pct, "systems_rating": rating(sys_pct),
            "elements_checked": len(validation), "max_abs_deviation_pct": worst,
            "elements_outside_limit": sum(1 for v in validation if v["within_limit"] == "No"),
            "action_count": len(actions), "chart_lines": n_lines, "comments": _txt(flat.get("comments"))}
    for c, d in scores.items():
        pass
    main["component_scores"] = " | ".join(f"{c}: {d['pct']:.0f}%" for c, d in scores.items() if d["pct"] is not None)
    main["location"] = _txt(flat.get("location"))
    return {MAIN_TAB: [main], "DQASystems": systems, "DQAAvailability": availability, "DQAValidation": validation,
            "DQAChart": chart_rows, "DQANotes": notes, "VisitActions": actions, "DQA": dqa_rows}