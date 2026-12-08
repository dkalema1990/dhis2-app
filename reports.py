"""
reports.py
----------
Reports built from what is already in the Sheet. No new data entry: everything here reads the visit,
competency, action and published-performance tabs and turns them into

  1. facility_visit()       one facility, one visit      -> Word report (docx_facility_report)
  2. performance_summary()  all facilities               -> Excel
  3. competency_report()    health workers x topics      -> Excel
  4. action_tracker()       open / overdue actions       -> Excel

The functions take plain DataFrames (see `load`) so they can be tested without Streamlit.
"""
import io
import re
from datetime import date

import pandas as pd

import competency as comp
import mentorship
import visit_tools as vt

DONE = "done"
RATING_COLOURS = {"Green": "C6EFCE", "Amber": "FFEB9C", "Red": "FFC7CE"}
NOT_REVIEWED = "Not yet reviewed"


# ---------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------
def load(gsheets) -> dict:
    """Every table the reports use (each read is cached by gsheets.get_all for 30 s)."""
    g = gsheets.get_table
    d = {k: g(t) for k, t in [("tools", "VisitTools"), ("att", "VisitAttendance"), ("rca", "VisitRCA"),
                              ("actions", "VisitActions"), ("ipi", "VisitIPI"), ("routine", "VisitRoutine"),
                              ("followup", "VisitFollowUp"), ("systems", "VisitSystems"),
                              ("indicators", "VisitIndicators"), ("session", "VisitSession"),
                              ("status", "ActionStatus"), ("ssm", "SSM"), ("evidence", "VisitEvidence")]}
    d["ach"] = gsheets.get_published_achievement_data()
    d["comp"] = comp.get_assessments()
    return d


def _df(x) -> pd.DataFrame:
    return x if isinstance(x, pd.DataFrame) else pd.DataFrame()


def _key(s) -> str:
    return str(s).strip().lower()


def _num(s):
    return pd.to_numeric(s, errors="coerce")


def _fmt_pct(v) -> str:
    try:
        return "" if v is None or v != v else f"{float(v):.0f}%"
    except (TypeError, ValueError):
        return ""


def _for_visit(df, ref: str) -> pd.DataFrame:
    df = _df(df)
    if df.empty or "visit_ref" not in df.columns:
        return pd.DataFrame(columns=df.columns)
    return df[df["visit_ref"].astype(str) == str(ref)].reset_index(drop=True)


# ---------------------------------------------------------------------
# Actions (shared by the facility report and the tracker)
# ---------------------------------------------------------------------
def plans(d: dict, today: date | None = None) -> pd.DataFrame:
    """Every action of every visit with status, due date, and an overdue flag."""
    p = vt.previous_plans(_df(d.get("actions")), _df(d.get("status")), _df(d.get("followup")))
    if p.empty:
        return p.assign(due=pd.NaT, open=False, overdue=False, days_overdue=0)
    today = pd.Timestamp(today or date.today())
    p = p.copy()
    p["due"] = pd.to_datetime(p["timeline"], errors="coerce")
    p["open"] = p["status"].astype(str).str.strip().str.lower() != DONE
    p["overdue"] = p["open"] & p["due"].notna() & (p["due"] < today)
    p["days_overdue"] = ((today - p["due"]).dt.days).where(p["overdue"], 0).fillna(0).astype(int)
    return p


def action_tracker(d: dict, today: date | None = None, facilities=None) -> dict:
    """-> {'actions': detail, 'by_facility': summary, 'by_owner': summary, 'totals': dict}"""
    p = plans(d, today)
    if facilities and not p.empty:
        p = p[p["facility"].astype(str).isin([str(f) for f in facilities])]
    cols = ["Facility", "Visit date", "Challenge", "Action", "Owner", "Due", "Status", "Overdue by (days)", "Comment"]
    if p.empty:
        empty = pd.DataFrame(columns=cols)
        return {"actions": empty, "by_facility": pd.DataFrame(columns=["Facility", "Actions", "Done", "Open", "Overdue", "% done"]),
                "by_owner": pd.DataFrame(columns=["Owner", "Actions", "Done", "Open", "Overdue"]),
                "totals": {"total": 0, "done": 0, "open": 0, "overdue": 0, "pct_done": None}}
    detail = pd.DataFrame({"Facility": p["facility"], "Visit date": p["visit_date"], "Challenge": p["challenge"],
                           "Action": p["corrective_action"], "Owner": p["responsible_person"],
                           "Due": p["due"].dt.strftime("%Y-%m-%d").fillna(p["timeline"].astype(str)),
                           "Status": p["status"], "Overdue by (days)": p["days_overdue"], "Comment": p["comment"]})
    detail = detail.assign(_o=p["overdue"].values, _op=p["open"].values)
    detail = detail.sort_values(["_o", "Overdue by (days)", "Facility"], ascending=[False, False, True])

    def summarise(col, label):
        g = p.assign(_k=p[col].astype(str).str.strip().replace("", "(not set)"))
        s = g.groupby("_k").agg(Actions=("open", "size"), Open=("open", "sum"), Overdue=("overdue", "sum")).reset_index()
        s["Done"] = s["Actions"] - s["Open"]
        s["% done"] = (s["Done"] / s["Actions"] * 100).round(0)
        s = s.rename(columns={"_k": label})
        return s[[label, "Actions", "Done", "Open", "Overdue", "% done"]].sort_values(["Overdue", "Open"], ascending=False).reset_index(drop=True)

    byf = summarise("facility", "Facility")
    byo = summarise("responsible_person", "Owner").drop(columns="% done")
    total, op, ov = len(p), int(p["open"].sum()), int(p["overdue"].sum())
    return {"actions": detail.drop(columns=["_o", "_op"]).reset_index(drop=True), "by_facility": byf, "by_owner": byo,
            "totals": {"total": total, "done": total - op, "open": op, "overdue": ov,
                       "pct_done": round((total - op) / total * 100) if total else None}}


# ---------------------------------------------------------------------
# Competency report
# ---------------------------------------------------------------------
def competency_report(d: dict, facility: str = "", topic: str = "") -> dict:
    """-> {'by_topic': one row per facility x topic, 'workers': latest assessment per worker x topic,
           'weak_items': weakest competencies per topic, 'progress': baseline vs follow-up}"""
    c = _df(d.get("comp"))
    out = {"by_topic": pd.DataFrame(), "workers": pd.DataFrame(), "weak_items": pd.DataFrame(), "progress": pd.DataFrame()}
    if c.empty:
        return out
    if facility:
        c = c[c["facility_key"] == _key(facility)]
    if topic:
        c = c[c["service_area"] == topic]
    if c.empty:
        return out
    summ = comp.summarize(c)
    latest = comp.latest_per_worker_area(c)
    ls = comp.summarize(latest)
    ls["Rating"] = ls["pct_competent"].map(mentorship.rating)
    out["workers"] = pd.DataFrame({
        "Facility": ls["facility"], "Health worker": ls["mentee_name"], "Cadre": ls["cadre"], "Topic": ls["service_area"],
        "Last assessed": ls["assessment_date"].astype(str).str[:10], "Type": ls["assessment_type"],
        "Items scored": ls["scored"], "Gaps": ls["gaps"], "Score %": ls["pct_competent"], "Rating": ls["Rating"]
    }).sort_values(["Facility", "Topic", "Score %"]).reset_index(drop=True)

    g = ls.groupby(["facility", "service_area"]).agg(workers=("mentee_name", "nunique"), avg=("pct_competent", "mean"),
                                                     red=("pct_competent", lambda s: int((s < 70).sum())),
                                                     last=("assessment_date", "max")).reset_index()
    g["avg"] = g["avg"].round(1)
    out["by_topic"] = pd.DataFrame({"Facility": g["facility"], "Topic": g["service_area"], "Health workers": g["workers"],
                                    "Average score %": g["avg"], "Rating": g["avg"].map(mentorship.rating),
                                    "Workers below 70%": g["red"], "Last assessed": g["last"].astype(str).str[:10]}
                                   ).sort_values(["Facility", "Topic"]).reset_index(drop=True)

    weak = []
    for area in sorted(latest["service_area"].dropna().unique()):
        w = comp.weakest(latest, area, 5)
        for _, r in w.iterrows():
            weak.append({"Topic": area, "Competency": r["competency"], "Assessed": r["assessed"],
                         "Competent": r["competent"], "% competent": r["pct_competent"]})
    out["weak_items"] = pd.DataFrame(weak, columns=["Topic", "Competency", "Assessed", "Competent", "% competent"])

    pr = comp.progress(summ)
    pr = pr[pr["baseline_pct"].notna() & pr["followup_pct"].notna()] if not pr.empty else pr
    out["progress"] = pd.DataFrame({"Facility": pr["facility"], "Health worker": pr["mentee_name"], "Topic": pr["service_area"],
                                    "Baseline %": pr["baseline_pct"], "Follow-up %": pr["followup_pct"], "Change": pr["change"]}
                                   ) if not pr.empty else pd.DataFrame(columns=["Facility", "Health worker", "Topic", "Baseline %", "Follow-up %", "Change"])
    return out


# ---------------------------------------------------------------------
# Performance and visits summary
# ---------------------------------------------------------------------
def performance_summary(d: dict, period: str = "", today: date | None = None) -> dict:
    """One row per facility: DHIS2 achievement (published analysis) next to visits, competency and actions.
    `period` '' = every published period. Achievement uses the same bands as the tools (85 / 70)."""
    ach = _df(d.get("ach"))
    rows = {}

    def row(fac):
        return rows.setdefault(_key(fac), {"Facility": str(fac).strip()})

    if not ach.empty:
        a = ach if not period else ach[ach["period"].astype(str) == str(period)]
        a = a[a["achievement_pct"].notna()]
        for k, g in a.groupby(a["facility"].map(_key)):
            r = row(g["facility"].iloc[0])
            r["Indicators"] = int(len(g))
            r["Avg achievement %"] = round(float(g["achievement_pct"].mean()), 1)
            r["Indicators at 85%+"] = int((g["achievement_pct"] >= 85).sum())
            r["Indicators below 70%"] = int((g["achievement_pct"] < 70).sum())
            r["Weakest indicator"] = g.sort_values("achievement_pct").iloc[0]["data_element"]
    tools = _df(d.get("tools"))
    if not tools.empty:
        t = tools.assign(_d=pd.to_datetime(tools["visit_date"], errors="coerce"))
        for k, g in t.groupby(t["facility"].map(_key)):
            r = row(g["facility"].iloc[0])
            r["Visits"] = int(len(g))
            last = g.sort_values("_d").iloc[-1]
            r["Last visit"] = str(last["visit_date"])[:10]
            if "visit_source" in g.columns:
                r["Linked to DHIS2"] = int((g["visit_source"].astype(str).str.contains("DHIS2|dashboard", case=False)).sum())
    c = _df(d.get("comp"))
    if not c.empty:
        ls = comp.summarize(comp.latest_per_worker_area(c))
        for k, g in ls.groupby(ls["facility"].map(_key)):
            r = row(g["facility"].iloc[0])
            avg = g["pct_competent"].mean()
            r["Health workers assessed"] = int(g["mentee_name"].nunique())
            r["Competency %"] = round(float(avg), 1) if avg == avg else None
            r["Competency rating"] = mentorship.rating(avg)
    ses = _df(d.get("session"))
    if not ses.empty:
        s = ses.assign(_p=_num(ses["systems_pct"]))
        for k, g in s.groupby(s["facility"].map(_key)):
            r = row(g["facility"].iloc[0])
            m = g["_p"].mean()
            r["Systems readiness %"] = round(float(m), 1) if m == m else None
    p = plans(d, today)
    if not p.empty:
        for k, g in p.groupby(p["facility"].map(_key)):
            r = row(g["facility"].iloc[0])
            r["Open actions"] = int(g["open"].sum())
            r["Overdue actions"] = int(g["overdue"].sum())

    cols = ["Facility", "Indicators", "Avg achievement %", "Indicators at 85%+", "Indicators below 70%", "Weakest indicator",
            "Visits", "Linked to DHIS2", "Last visit", "Health workers assessed", "Competency %", "Competency rating",
            "Systems readiness %", "Open actions", "Overdue actions"]
    df = pd.DataFrame(list(rows.values())).reindex(columns=cols)
    if not df.empty:
        for c_ in ["Visits", "Linked to DHIS2", "Open actions", "Overdue actions", "Health workers assessed"]:
            df[c_] = df[c_].fillna(0).astype(int)
        df["Achievement rating"] = df["Avg achievement %"].map(lambda v: mentorship.rating(v) if v == v and v is not None else "")
        df.insert(3, "Achievement rating", df.pop("Achievement rating"))
        df = df.sort_values(["Avg achievement %", "Facility"], na_position="last").reset_index(drop=True)
    else:
        df.insert(3, "Achievement rating", [])
    # facilities with weak performance and no visit: where to go next
    attention = df[(df.get("Avg achievement %").fillna(100) < 70) & (df.get("Visits", 0) == 0)] if not df.empty else df
    totals = {"facilities": int(len(df)), "visited": int((df["Visits"] > 0).sum()) if not df.empty else 0,
              "red": int((df["Achievement rating"] == "Red").sum()) if not df.empty else 0,
              "overdue": int(df["Overdue actions"].sum()) if not df.empty else 0,
              "needs_visit": int(len(attention))}
    return {"table": df, "attention": attention.reset_index(drop=True), "totals": totals}


# ---------------------------------------------------------------------
# Facility visit report
# ---------------------------------------------------------------------
def visits_for(d: dict, facility: str = "") -> pd.DataFrame:
    t = _df(d.get("tools"))
    if t.empty:
        return t
    if facility:
        t = t[t["facility"].map(_key) == _key(facility)]
    return t.assign(_d=pd.to_datetime(t["visit_date"], errors="coerce")).sort_values("_d", ascending=False).drop(columns="_d").reset_index(drop=True)


def visit_label(r) -> str:
    return f"{str(r.get('visit_date', ''))[:10]} - {r.get('visit_ref', '')}"


def _split_names(v) -> list:
    return [n.strip() for n in re.split(r"[,;\n/]|\s+and\s+|\s+&\s+", str(v or "")) if n.strip() and n.strip().lower() not in ("nan", "none", "-")]


def visit_team(d: dict, visit_ref: str, same_day: bool = True) -> dict:
    """Everyone who conducted the visit. When two teams used the link for the same facility on the same day each
    submission is its own visit; with `same_day` their people are listed together.
    -> {'team': DataFrame(Name, Role, Visit ref), 'refs': [visit refs counted]}"""
    tools = _df(d.get("tools"))
    m = tools[tools["visit_ref"].astype(str) == str(visit_ref)]
    if m.empty:
        return {"team": pd.DataFrame(columns=["Name", "Role", "Visit ref"]), "refs": []}
    h = m.iloc[0]
    rows = m
    if same_day:
        same = tools[(tools["facility"].map(_key) == _key(h["facility"])) &
                     (tools["visit_date"].astype(str).str[:10] == str(h["visit_date"])[:10])]
        rows = same if not same.empty else m
    c = _df(d.get("comp"))
    people = {}                                            # lowercase name -> [name, roles, refs]

    def add(name, role, ref):
        e = people.setdefault(name.lower(), [name, [], []])
        if role not in e[1]:
            e[1].append(role)
        if ref not in e[2]:
            e[2].append(ref)
    for _, t in rows.iterrows():
        ref = str(t["visit_ref"])
        for n in _split_names(t.get("lead_mentor")):
            add(n, "Lead mentor", ref)
        for n in _split_names(t.get("co_mentor")):
            add(n, "Co-mentor", ref)
        for n in _split_names(t.get("assessor")):
            add(n, "Recorded the visit", ref)
        if not c.empty and "assessor" in c.columns:
            for n in {x for v in c[c["visit_ref"].astype(str) == ref]["assessor"] for x in _split_names(v)}:
                add(n, "Competency assessor", ref)
    # the same person typed differently ("Daniel", "D", "Daniel K") is listed once, under the longest spelling
    def _same(short, long_):
        a, b = short.lower().split(), long_.lower().split()
        return a != b and len(a) <= len(b) and all(x and y.startswith(x) for x, y in zip(a, b))
    merged = {}
    for key, (n, roles, refs) in sorted(people.items(), key=lambda kv: -len(kv[0])):
        host = next((k for k, v in merged.items() if _same(n, v[0])), None)
        e = merged.setdefault(host or key, [n, [], []])
        e[1] += [x for x in roles if x not in e[1]]
        e[2] += [x for x in refs if x not in e[2]]
    team = pd.DataFrame([{"Name": n, "Role": ", ".join(r), "Visit ref": ", ".join(f)} for n, r, f in merged.values()],
                        columns=["Name", "Role", "Visit ref"]).sort_values(["Visit ref", "Name"]).reset_index(drop=True)
    return {"team": team, "refs": [str(x) for x in rows["visit_ref"]]}


def facility_visit(d: dict, visit_ref: str, today: date | None = None, same_day_teams: bool = True) -> dict:
    """Everything recorded for one visit, ready to show or write to Word."""
    tools = _df(d.get("tools"))
    m = tools[tools["visit_ref"].astype(str) == str(visit_ref)] if not tools.empty else tools
    if m.empty:
        raise ValueError(f"No visit with reference {visit_ref}.")
    h = m.iloc[0].to_dict()
    fac, vdate = str(h.get("facility", "")), str(h.get("visit_date", ""))[:10]
    rep = {"ref": str(visit_ref), "facility": fac, "date": vdate, "header": h}
    vt_ = visit_team(d, visit_ref, same_day_teams)
    rep["team"], rep["team_refs"] = vt_["team"], vt_["refs"]

    ev = _df(d.get("evidence"))
    if not ev.empty and "link" in ev.columns:
        kid = str(h.get("kobo_id", "")).strip()
        hit = (ev["kobo_id"].astype(str).str.strip() == kid) if kid and "kobo_id" in ev.columns else False
        by_ref = (ev["visit_ref"].astype(str) == str(visit_ref)) & (ev["facility"].astype(str) == fac)
        ev = ev[(hit | by_ref) & (ev["activity"].astype(str) != "RDQA")]
        ev = ev[ev["link"].astype(str).str.strip() != ""]
    rep["evidence"] = ev[["kind", "description", "link"]].reset_index(drop=True) if not ev.empty else pd.DataFrame(columns=["kind", "description", "link"])
    rep["attendance_files"] = [str(x) for x, k in zip(rep["evidence"]["link"], rep["evidence"]["kind"]) if k == "Attendance list"]

    att = _for_visit(d.get("att"), visit_ref)
    rep["attendance"] = pd.DataFrame({"Name": att.get("fullname"), "Cadre": att.get("cadre"), "Phone": att.get("phone")}) if not att.empty else pd.DataFrame(columns=["Name", "Cadre", "Phone"])

    # competency of this visit
    c = _df(d.get("comp"))
    cv = c[c["visit_ref"].astype(str) == str(visit_ref)] if not c.empty else c
    if not cv.empty:
        s = comp.summarize(cv)
        s["Rating"] = s["pct_competent"].map(mentorship.rating)
        rep["competency"] = pd.DataFrame({"Health worker": s["mentee_name"], "Cadre": s["cadre"], "Topic": s["service_area"],
                                          "Items scored": s["scored"], "Gaps": s["gaps"], "Score %": s["pct_competent"], "Rating": s["Rating"]}
                                         ).sort_values(["Topic", "Health worker"]).reset_index(drop=True)
        gaps = cv[cv["score_num"].notna() & (cv["score_num"] < comp.COMPETENT_MIN)]
        if not gaps.empty:
            g = gaps.groupby(["service_area", "competency"]).agg(n=("mentee_name", "nunique")).reset_index().sort_values("n", ascending=False)
            rep["gaps"] = pd.DataFrame({"Topic": g["service_area"], "Competency not yet met": g["competency"], "Health workers": g["n"]}).head(15).reset_index(drop=True)
        avg = s["pct_competent"].mean()
        rep["competency_avg"] = None if avg != avg else round(float(avg), 1)
    else:
        rep["competency"] = pd.DataFrame(columns=["Health worker", "Cadre", "Topic", "Items scored", "Gaps", "Score %", "Rating"])
        rep["competency_avg"] = None
    rep.setdefault("gaps", pd.DataFrame(columns=["Topic", "Competency not yet met", "Health workers"]))

    # per-topic session summary (systems %, records %, rating, who/how)
    ses = _for_visit(d.get("session"), visit_ref)
    rep["session"] = (pd.DataFrame({"Topic": ses["topic"], "Systems %": _num(ses["systems_pct"]), "Systems rating": ses["systems_rating"],
                                    "Records reviewed": ses["records_total"], "Records met %": _num(ses["records_pct"]),
                                    "Overall rating": ses["overall_rating"], "Methods": ses["methods"],
                                    "Female": ses["female"], "Male": ses["male"], "Hours": ses["hours"]})
                      if not ses.empty else pd.DataFrame(columns=["Topic", "Systems %", "Systems rating", "Records reviewed", "Records met %", "Overall rating", "Methods", "Female", "Male", "Hours"]))
    sy = _for_visit(d.get("systems"), visit_ref)
    sy_gaps = sy[sy["score"].astype(str).str.strip().isin(["0", "1"])] if not sy.empty else sy
    rep["systems_gaps"] = (pd.DataFrame({"Topic": sy_gaps["topic"], "Standard": sy_gaps["standard"],
                                         "Finding": sy_gaps["score"].astype(str).map({"0": "Not met", "1": "Partially met"}),
                                         "Evidence": sy_gaps["evidence"]}).reset_index(drop=True)
                           if not sy_gaps.empty else pd.DataFrame(columns=["Topic", "Standard", "Finding", "Evidence"]))
    ind = _for_visit(d.get("indicators"), visit_ref)
    rep["indicators"] = (pd.DataFrame({"Topic": ind["topic"], "Indicator": ind["indicator"], "Numerator": ind["numerator"],
                                       "Denominator": ind["denominator"], "% (verified)": _num(ind["pct"]), "Benchmark": ind["benchmark"],
                                       "Reported in DHIS2": ind["reported_dhis2"], "Variance %": _num(ind["variance_pct"]), "Met": ind["met"]})
                         if not ind.empty else pd.DataFrame(columns=["Topic", "Indicator", "Numerator", "Denominator", "% (verified)", "Benchmark", "Reported in DHIS2", "Variance %", "Met"]))

    rca = _for_visit(d.get("rca"), visit_ref)
    rep["rca"] = (pd.DataFrame({"Method": rca["method"], "Section": rca["section"], "Item": rca["item"], "Text": rca["text"]})
                  if not rca.empty else pd.DataFrame(columns=["Method", "Section", "Item", "Text"]))
    act = _for_visit(d.get("actions"), visit_ref)
    rep["actions"] = (pd.DataFrame({"Challenge": act["challenge"], "Action": act["corrective_action"], "Owner": act["responsible_person"],
                                    "Due": act["timeline"], "Escalate to": act.get("escalate_to", "")})
                      if not act.empty else pd.DataFrame(columns=["Challenge", "Action", "Owner", "Due", "Escalate to"]))
    ipi = _for_visit(d.get("ipi"), visit_ref)
    rep["ipi"] = (pd.DataFrame({"IPI indicator": ipi["ipi_indicator"], "Action": ipi["action"], "Evidence": ipi["evidence"]})
                  if not ipi.empty else pd.DataFrame(columns=["IPI indicator", "Action", "Evidence"]))
    rt = _for_visit(d.get("routine"), visit_ref)
    rep["routine"] = (pd.DataFrame({"Indicator": rt["indicator"], "Benchmark": rt["benchmark"], "Achieved": rt["achieved"]})
                      if not rt.empty else pd.DataFrame(columns=["Indicator", "Benchmark", "Achieved"]))

    # follow-up of the previous visit's actions, recorded during this visit
    fu = _for_visit(d.get("followup"), visit_ref)
    rep["followup"] = (pd.DataFrame({"Previous action": fu["action"], "Responsible": fu["responsible"], "Status": fu["status"], "Comment": fu["comment"]})
                       if not fu.empty else pd.DataFrame(columns=["Previous action", "Responsible", "Status", "Comment"]))
    # the plan that stood before this visit (what the supervisor started from)
    p = plans(d, today)
    prev = p[(p["facility"].map(_key) == _key(fac)) & (p["visit_ref"].astype(str) != str(visit_ref))] if not p.empty else p
    if not prev.empty:
        prev = prev[pd.to_datetime(prev["visit_date"], errors="coerce") < pd.to_datetime(vdate, errors="coerce")] if vdate else prev
    pl = vt.latest_plan(prev, fac) if not prev.empty else prev
    rep["previous_plan"] = (pd.DataFrame({"Action": pl["corrective_action"], "Owner": pl["responsible_person"], "Due": pl["timeline"], "Status now": pl["status"]}).reset_index(drop=True)
                            if not pl.empty else pd.DataFrame(columns=["Action", "Owner", "Due", "Status now"]))
    rep["previous_date"] = str(pl["visit_date"].iloc[0])[:10] if not pl.empty else ""

    # support supervision score
    ssm = _df(d.get("ssm"))
    sc = None
    if not ssm.empty and "visit_ref" in ssm.columns:
        mm = ssm[ssm["visit_ref"].astype(str) == str(visit_ref)]
        if not mm.empty:
            sc = _num(mm["score"]).mean()
    rep["ssm_score"] = None if sc is None or sc != sc else round(float(sc), 1)
    rep["ssm_rating"] = mentorship.rating(rep["ssm_score"]) if rep["ssm_score"] is not None else ""

    # headline
    parts = []
    n_att = len(rep["attendance"]) or h.get("attendee_count", "")
    if len(rep["team"]):
        nteams = len(rep["team_refs"])
        parts.append(f"The visit to {fac} on {vdate} was conducted by {', '.join(rep['team']['Name'])}"
                     + (f" ({nteams} teams)" if nteams > 1 else "") + (f" ({h.get('visit_type')})" if h.get("visit_type") else "")
                     + (f"; {len(rep['attendance']) or h.get('attendee_count', '')} attended." if str(len(rep["attendance"]) or h.get("attendee_count", "")) not in ("", "0")
                        else ("; an attendance list was attached." if rep["attendance_files"] else ".")))
    else:
        who = f"{h.get('assessor', '').strip() or 'The team'}"
        parts.append(f"{who} visited {fac} on {vdate}" + (f" ({h.get('visit_type')})" if h.get("visit_type") else "") + (f"; {n_att} attended." if str(n_att) not in ("", "0") else ("; an attendance list was attached." if rep["attendance_files"] else ".")))
    if rep["competency_avg"] is not None:
        nw = rep["competency"]["Health worker"].nunique()
        parts.append(f"{nw} health worker(s) were assessed across {rep['competency']['Topic'].nunique()} topic(s); the average competency score was "
                     f"{rep['competency_avg']:.0f}% ({mentorship.rating(rep['competency_avg'])}).")
    if not rep["session"].empty and rep["session"]["Systems %"].notna().any():
        parts.append(f"Facility systems readiness averaged {rep['session']['Systems %'].mean():.0f}%.")
    if not rep["actions"].empty:
        parts.append(f"{len(rep['actions'])} action(s) were agreed.")
    if not rep["previous_plan"].empty:
        op = int((rep["previous_plan"]["Status now"].astype(str).str.lower() != DONE).sum())
        parts.append(f"Of {len(rep['previous_plan'])} actions from the previous visit ({rep['previous_date']}), {op} are still open.")
    rep["summary"] = " ".join(parts)
    return rep


# ---------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------
def to_excel(sheets: dict, title: str = "") -> bytes:
    """{sheet name: DataFrame} -> .xlsx with a styled header, frozen top row, widths, and Green/Amber/Red shading."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df = df if isinstance(df, pd.DataFrame) else pd.DataFrame()
            df = df.copy()
            for c in df.columns:
                if str(df[c].dtype).startswith("datetime"):
                    df[c] = df[c].dt.strftime("%Y-%m-%d")
            df.to_excel(xw, sheet_name=name[:31], index=False)
            ws = xw.sheets[name[:31]]
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="1F4E79")
                cell.alignment = Alignment(wrap_text=True, vertical="center")
            ws.freeze_panes = "A2"
            for i, col in enumerate(df.columns, 1):
                vals = [str(col)] + [str(v) for v in df[col].head(200).tolist()]
                ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, max(len(v) for v in vals) + 2))
            for row in ws.iter_rows(min_row=2):
                for cell in row:
                    if cell.value in RATING_COLOURS:
                        cell.fill = PatternFill("solid", fgColor=RATING_COLOURS[cell.value])
                    if isinstance(cell.value, str) and len(cell.value) > 60:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
    return buf.getvalue()


# ---------------------------------------------------------------------
# Word (facility visit report)
# ---------------------------------------------------------------------
NAVY, BLUE, LIGHT_BLUE, BAND, LINE, GREY = "1F3A5F", "2F6DB5", "8FB4DE", "F3F6FA", "D5DCE8", "6B7280"
CHIP = {"Green": ("E3F1DF", "2E7D32"), "Amber": ("FFF1CC", "9A6700"), "Red": ("FBE3E3", "B42318"), "Blue": ("DDEBF7", "1F4E79")}
STATUS_CHIP = {"done": "Green", "partially done": "Amber", "not done": "Red", "not yet due": "Blue", "not yet reviewed": None,
               "competent": "Green", "needs improvement": "Amber", "not competent": "Red",
               "improved": "Green", "declined": "Red"}
PAGE_W_CM = 17.0


def _hex(rgb: str):
    from docx.shared import RGBColor
    return RGBColor.from_string(rgb)


def _shade(cell, hex_):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:shd")):
        tcPr.remove(old)
    sh = OxmlElement("w:shd")
    sh.set(qn("w:val"), "clear"); sh.set(qn("w:color"), "auto"); sh.set(qn("w:fill"), hex_)
    tcPr.append(sh)


def _table_style(table, borders="horizontal", pad=(60, 60, 90, 90), widths_cm=None):
    """Light grid, cell padding, fixed widths."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm
    tbl = table._tbl
    pr = tbl.tblPr
    for tag in ("w:tblBorders", "w:tblCellMar", "w:tblLayout"):
        for old in pr.findall(qn(tag)):
            pr.remove(old)
    b = OxmlElement("w:tblBorders")
    sides = ("top", "bottom", "insideH") if borders == "horizontal" else ("top", "left", "bottom", "right", "insideH", "insideV")
    for s in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{s}")
        if s in sides:
            e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "4"); e.set(qn("w:color"), LINE)
        else:
            e.set(qn("w:val"), "nil")
        b.append(e)
    pr.append(b)
    m = OxmlElement("w:tblCellMar")
    for side, v in zip(("top", "bottom", "left", "right"), pad):
        e = OxmlElement(f"w:{side}"); e.set(qn("w:w"), str(v)); e.set(qn("w:type"), "dxa"); m.append(e)
    pr.append(m)
    lay = OxmlElement("w:tblLayout"); lay.set(qn("w:type"), "fixed"); pr.append(lay)
    table.autofit = False
    if widths_cm:
        for col, w in zip(table.columns, widths_cm):          # the grid (LibreOffice / Google Docs) ...
            col.width = Cm(w)
        for row in table.rows:                                  # ... and the cells (Word)
            for c, w in zip(row.cells, widths_cm):
                c.width = Cm(w)


def _row_flags(row, header=False):
    from docx.oxml import OxmlElement
    trPr = row._tr.get_or_add_trPr()
    cs = OxmlElement("w:cantSplit"); trPr.append(cs)
    if header:
        th = OxmlElement("w:tblHeader"); trPr.append(th)


def _bottom_rule(paragraph, color=BLUE, sz="8"):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = paragraph._p.get_or_add_pPr()
    pb = OxmlElement("w:pBdr")
    e = OxmlElement("w:bottom"); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), sz); e.set(qn("w:space"), "2"); e.set(qn("w:color"), color)
    pb.append(e); pPr.append(pb)


def _run(p, text, size=10, bold=False, color=None, italic=False):
    from docx.shared import Pt
    r_ = p.add_run(text); r_.font.size = Pt(size); r_.bold = bold; r_.italic = italic
    if color:
        r_.font.color.rgb = _hex(color)
    return r_


def _para(doc_or_cell, before=0, after=4, keep_next=False):
    from docx.shared import Pt
    p = doc_or_cell.add_paragraph()
    p.paragraph_format.space_before = Pt(before); p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.keep_with_next = keep_next
    return p


def _heading(doc, text, level=1):
    p = _para(doc, before=16 if level == 1 else 8, after=5, keep_next=True)
    _run(p, text, size=13.5 if level == 1 else 11, bold=True, color=NAVY if level == 1 else BLUE)
    if level == 1:
        _bottom_rule(p)
    return p


def _text(doc, text, italic=False, color=None, size=10, after=4):
    p = _para(doc, after=after)
    _run(p, text, size=size, italic=italic, color=color)
    return p


def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return ""
    if isinstance(v, float):
        return f"{v:.0f}" if v.is_integer() else f"{v:.1f}"
    return str(v)


def _widths(df, total=PAGE_W_CM, min_w=1.6):
    """Column widths in cm, in proportion to how much text each column holds (long text gets the room)."""
    w = []
    for c in df.columns:
        lens = sorted([len(str(c))] + [len(_fmt(v)) for v in df[c].head(40)])
        typical = sum(lens[-5:]) / len(lens[-5:])
        w.append(max(7.0, len(str(c)) * 1.15 + 2, min(typical, 70.0)))
    s = sum(w)
    out = [max(min_w, total * x / s) for x in w]
    k = total / sum(out)
    return [x * k for x in out]


def _add_table(doc, df: pd.DataFrame, max_rows: int = 60):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    if df is None or df.empty:
        _text(doc, "Nothing recorded.", italic=True, color=GREY)
        return
    more = len(df) - max_rows
    df = df.head(max_rows)
    widths = _widths(df)
    t = doc.add_table(rows=1, cols=len(df.columns))
    _table_style(t, widths_cm=widths)
    for i, c in enumerate(df.columns):
        cell = t.rows[0].cells[i]
        cell.text = ""
        cell.paragraphs[0].paragraph_format.space_after = Pt(0)
        _run(cell.paragraphs[0], str(c), size=8.5, bold=True, color="FFFFFF")
        _shade(cell, NAVY)
    _row_flags(t.rows[0], header=True)
    numeric = [pd.api.types.is_numeric_dtype(df[c]) or str(c).endswith("%") or str(c) in ("Gaps", "Items scored") for c in df.columns]
    for n, (_, row) in enumerate(df.iterrows()):
        cells = t.add_row().cells
        _row_flags(t.rows[-1])
        for i, v in enumerate(row):
            txt = _fmt(v)
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            chip = CHIP.get(txt) or (CHIP.get(STATUS_CHIP.get(txt.lower())) if STATUS_CHIP.get(txt.lower()) else None)
            if chip:
                _run(p, txt, size=9, bold=True, color=chip[1]); _shade(cells[i], chip[0])
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                _run(p, txt, size=9)
                if numeric[i]:
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                if n % 2:
                    _shade(cells[i], BAND)
            if chip is None and n % 2 == 0:
                pass
    _table_style(t, widths_cm=widths)                           # re-apply to the rows added above
    if more > 0:
        _text(doc, f"... and {more} more row(s) - see the app or the Excel download.", italic=True, color=GREY, size=9)
    _para(doc, after=2)


def _chart_png(rep: dict):
    """Competency and systems % by topic, drawn over green/amber/red bands. None if there is nothing to plot."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:                      # the chart is optional: the report still works without it
        return None
    comp_df, ses = rep["competency"], rep["session"]
    topics = list(dict.fromkeys(list(comp_df["Topic"]) + list(ses["Topic"])))
    if not topics:
        return None
    cv = comp_df.groupby("Topic")["Score %"].mean() if not comp_df.empty else pd.Series(dtype=float)
    sv = ses.groupby("Topic")["Systems %"].mean() if not ses.empty else pd.Series(dtype=float)
    fig, ax = plt.subplots(figsize=(7.2, max(2.0, 0.62 * len(topics) + 1.1)))
    ax.axvspan(0, 70, color="#FBE3E3", alpha=.55, lw=0); ax.axvspan(70, 85, color="#FFF1CC", alpha=.6, lw=0); ax.axvspan(85, 100, color="#E3F1DF", alpha=.7, lw=0)
    y = list(range(len(topics)))
    for off, ser, col, lab in ((-0.19, cv, "#1F3A5F", "Health worker competency"), (0.19, sv, "#6FA3D8", "Facility systems")):
        vals = [ser.get(t) for t in topics]
        ax.barh([i + off for i in y], [0 if v is None or v != v else v for v in vals], height=0.34, color=col, label=lab)
        for i, v in zip(y, vals):
            if v is not None and v == v:
                ax.text(min(v + 1.2, 97), i + off, f"{v:.0f}%", va="center", fontsize=7.5, color="#1f2937")
    ax.set_yticks(y); ax.set_yticklabels(topics, fontsize=8.5); ax.set_xlim(0, 100); ax.invert_yaxis()
    ax.set_xticks([0, 25, 50, 70, 85, 100]); ax.tick_params(axis="x", labelsize=8, length=0); ax.tick_params(axis="y", length=0)
    ax.legend(fontsize=7.5, loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2, frameon=False)
    for s in ("top", "right", "left", "bottom"):
        ax.spines[s].set_visible(False)
    buf = io.BytesIO(); fig.tight_layout(); fig.savefig(buf, format="png", dpi=200); plt.close(fig)
    buf.seek(0)
    return buf


def _field(paragraph, code, size=8.5, color=GREY):
    """A Word field (PAGE / NUMPAGES), each part in its own run so the size and colour apply to the number."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    def part(build):
        run = _run(paragraph, "", size=size, color=color)
        run._r.append(build())
    def fld(kind):
        def f():
            e = OxmlElement("w:fldChar"); e.set(qn("w:fldCharType"), kind); return e
        return f
    def instr():
        e = OxmlElement("w:instrText"); e.set(qn("xml:space"), "preserve"); e.text = f" {code} "; return e
    def txt():
        e = OxmlElement("w:t"); e.text = "1"; return e
    for b in (fld("begin"), instr, fld("separate"), txt, fld("end")):
        part(b)


def _new_doc():
    from docx import Document
    from docx.shared import Cm, Pt
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.0)
    sec.top_margin, sec.bottom_margin = Cm(2.0), Cm(1.8)
    st = doc.styles["Normal"]
    st.font.name = "Calibri"; st.font.size = Pt(10)
    st.element.rPr.rFonts.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia", "Calibri")
    return doc


def _header_footer(doc, label: str):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    sec = doc.sections[0]
    hp = sec.header.paragraphs[0]; hp.text = ""
    _run(hp, label, size=8.5, color=GREY); _bottom_rule(hp, LINE, "4")
    fp = sec.footer.paragraphs[0]; fp.text = ""; fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _run(fp, f"Generated {date.today():%d %B %Y}   ·   Page ", size=8.5, color=GREY)
    _field(fp, "PAGE")
    _run(fp, " of ", size=8.5, color=GREY)
    _field(fp, "NUMPAGES")


def docx_facility_report(rep: dict) -> bytes:
    return docx_facility_reports([rep])


def docx_facility_reports(reps: list) -> bytes:
    """One Word file with a report per facility visit, each starting on a new page."""
    doc = _new_doc()
    _header_footer(doc, "Facility mentorship / support supervision visit report" if len(reps) == 1
                   else f"Facility visit reports ({len(reps)})")
    for i, rep in enumerate(reps):
        if i:
            doc.add_page_break()
        _write_report(doc, rep)
    buf = io.BytesIO(); doc.save(buf)
    return buf.getvalue()


# ======================================================================
# Sign-off: "compiled by" is taken from the visit tool, "reviewed by" is filled in by the reviewer
# ======================================================================
def compiled_by(d: dict, facilities=None, visit_refs=None, fallback_name: str = "", fallback_date: str = "") -> dict:
    """Who compiled the information and when, as recorded in the visit tool: the people who conducted the latest
    visit of each facility (or of the given visit refs) and the date of that visit. -> {'name', 'date'}"""
    tools = _df(d.get("tools"))
    refs = list(visit_refs or [])
    if not refs and not tools.empty:
        fl = [str(f) for f in facilities] if facilities else sorted(tools["facility"].astype(str).unique())
        for f in fl:
            v = visits_for(d, f)
            if not v.empty:
                refs.append(str(v.iloc[0]["visit_ref"]))
    names, dates = [], []
    for r_ in refs:
        m = tools[tools["visit_ref"].astype(str) == str(r_)] if not tools.empty else tools
        if m.empty:
            continue
        dates.append(str(m.iloc[0]["visit_date"])[:10])
        for n in visit_team(d, r_, same_day=True)["team"]["Name"].tolist():
            if n not in names:
                names.append(n)
    if not names and fallback_name:
        names = _split_names(fallback_name)
    if not dates and fallback_date:
        dates = [str(fallback_date)[:10]]
    dates = [x for x in dates if x and x != "nan"]
    return {"name": ", ".join(names), "date": max(dates) if dates else ""}


def signoff_frame(compiled: dict, reviewed: dict | None) -> pd.DataFrame:
    rv = reviewed or {}
    return pd.DataFrame([
        {"": "Compiled by", "Name": compiled.get("name", ""), "Cadre": "", "Date": compiled.get("date", "")},
        {"": "Reviewed by", "Name": rv.get("name", ""), "Cadre": rv.get("cadre", ""), "Date": rv.get("date", "")}])


def _signoff(doc, compiled: dict, reviewed: dict | None):
    """A two-box sign-off block at the end of a report."""
    from docx.shared import Pt
    rv = reviewed or {}
    _heading(doc, "Sign-off")
    t = doc.add_table(rows=1, cols=2)
    _table_style(t, borders="all", pad=(120, 120, 160, 160), widths_cm=[PAGE_W_CM / 2] * 2)
    boxes = (("COMPILED BY", [("Name", compiled.get("name", "")), ("Date", compiled.get("date", ""))]),
             ("REVIEWED BY", [("Name", rv.get("name", "")), ("Cadre", rv.get("cadre", "")), ("Date", rv.get("date", ""))]))
    for cell, (title, rows) in zip(t.rows[0].cells, boxes):
        cell.text = ""
        p = cell.paragraphs[0]; p.paragraph_format.space_after = Pt(4)
        _run(p, title, size=8, bold=True, color=GREY)
        for label, val in rows:
            p = cell.add_paragraph(); p.paragraph_format.space_after = Pt(3)
            _run(p, f"{label}:  ", size=9.5, bold=True, color=NAVY)
            _run(p, str(val) if str(val).strip() else "_" * 28, size=10)
        p = cell.add_paragraph(); p.paragraph_format.space_before = Pt(8); p.paragraph_format.space_after = Pt(0)
        _run(p, "Signature:  ", size=9.5, bold=True, color=NAVY); _run(p, "_" * 24, size=10)
    _table_style(t, borders="all", pad=(120, 120, 160, 160), widths_cm=[PAGE_W_CM / 2] * 2)
    _para(doc, after=2)


# ======================================================================
# Competency report for each health worker: their score on every competency question
# ======================================================================
def staff_list(d: dict) -> pd.DataFrame:
    c = _df(d.get("comp"))
    if c.empty:
        return pd.DataFrame(columns=["Facility", "Health worker", "Cadre", "Topics", "Assessments", "Last assessed"])
    g = c.groupby(["facility_key", "mentee_key"])
    rows = []
    for (fk, mk), x in g:
        rows.append({"Facility": x["facility"].iloc[0], "Health worker": x["mentee_name"].iloc[0], "Cadre": x["cadre"].iloc[0],
                     "Topics": ", ".join(sorted(x["service_area"].astype(str).unique())),
                     "Assessments": x["assessment_id"].nunique(),
                     "Last assessed": str(x["date_dt"].max())[:10]})
    return pd.DataFrame(rows).sort_values(["Facility", "Health worker"]).reset_index(drop=True)


def staff_competency(d: dict, facility: str, mentee: str) -> dict:
    """One health worker: for each topic, every assessment (baseline / follow-ups) and the score on each question."""
    c = _df(d.get("comp"))
    c = c[(c["facility_key"] == _key(facility)) & (c["mentee_key"] == _key(mentee))] if not c.empty else c
    out = {"facility": facility, "name": mentee, "cadre": "", "unit": "", "topics": []}
    if c.empty:
        return out
    out["name"] = c["mentee_name"].iloc[0]; out["facility"] = c["facility"].iloc[0]
    out["cadre"] = str(c["cadre"].iloc[0]); out["unit"] = str(c["unit"].iloc[0]) if "unit" in c.columns else ""
    summ = comp.summarize(c)
    last = c.sort_values("date_dt").iloc[-1]
    out["compiled"] = compiled_by(d, visit_refs=[str(last.get("visit_ref", ""))] if str(last.get("visit_ref", "")).strip() else None,
                                  fallback_name=str(last.get("assessor", "")), fallback_date=str(last.get("assessment_date", "")))
    for topic, ts in c.groupby("service_area", sort=True):
        s_t = summ[summ["service_area"] == topic].sort_values("date_dt")
        ids = list(s_t["assessment_id"])
        if len(ids) > 4:                                   # the baseline and the three most recent
            ids = ids[:1] + ids[-3:]
        cols, assess = [], []
        for aid in ids:
            a = s_t[s_t["assessment_id"] == aid].iloc[0]
            label = f"{a['assessment_type']} {str(a['assessment_date'])[:10]}"
            cols.append((aid, label))
            assess.append({"label": label, "type": a["assessment_type"], "date": str(a["assessment_date"])[:10],
                           "pct": a["pct_competent"], "rating": mentorship.rating(a["pct_competent"]),
                           "assessor": a["assessor"], "scored": int(a["scored"]), "competent": int(a["competent"])})
        key_col = "item_id" if "item_id" in ts.columns and ts["item_id"].astype(str).str.strip().ne("").any() else "competency"
        base = ts.drop_duplicates(key_col)[[key_col, "competency"]].reset_index(drop=True)
        items = base[["competency"]].rename(columns={"competency": "Competency"}).copy()
        for aid, label in cols:
            sc = ts[ts["assessment_id"] == aid].drop_duplicates(key_col).set_index(key_col)["score"]
            items[label] = base[key_col].map(sc).map(lambda v: comp.SCORE_LABEL.get(str(v).strip().upper(), "") if pd.notna(v) else "")
        latest = items.columns[-1] if len(items.columns) > 1 else None
        change_note = ""
        if len(cols) >= 2:                                  # baseline (first) against the latest assessment
            val = {v: comp.SCORE_VALUE[k] for k, v in comp.SCORE_LABEL.items() if comp.SCORE_VALUE.get(k) is not None}
            first_c, last_c = cols[0][1], cols[-1][1]

            def _cmp(a, b):
                x, y = val.get(a), val.get(b)
                if x is None or y is None:
                    return "-"
                return "Improved" if y > x else ("Declined" if y < x else "No change")
            items["Baseline vs latest"] = [_cmp(a, b) for a, b in zip(items[first_c], items[last_c])]
            n_up, n_dn = int((items["Baseline vs latest"] == "Improved").sum()), int((items["Baseline vs latest"] == "Declined").sum())
            change_note = f"{n_up} question(s) improved, {n_dn} declined, {int((items['Baseline vs latest'] == 'No change').sum())} unchanged since {first_c}."
        gaps = items[items[latest].isin(["Needs improvement", "Not competent"])]["Competency"].tolist() if latest else []
        cm = ts[ts["comments"].astype(str).str.strip() != ""]["comments"].astype(str).unique().tolist() if "comments" in ts.columns else []
        out["topics"].append({"topic": topic, "assessments": assess, "items": items, "gaps": gaps, "comments": cm, "change_note": change_note})
    return out


def staff_excel(staff: list, reviewed: dict | None = None) -> bytes:
    summ, long = [], []
    for s_ in staff:
        for t in s_["topics"]:
            for a in t["assessments"]:
                summ.append({"Facility": s_["facility"], "Health worker": s_["name"], "Cadre": s_["cadre"], "Topic": t["topic"],
                             "Assessment": a["label"], "Score %": a["pct"], "Rating": a["rating"], "Items scored": a["scored"],
                             "Items competent": a["competent"], "Assessor": a["assessor"]})
            it = t["items"].copy()
            it.insert(0, "Topic", t["topic"]); it.insert(0, "Health worker", s_["name"]); it.insert(0, "Facility", s_["facility"])
            long.append(it)
    sheets = {"Summary": pd.DataFrame(summ)}
    so = pd.concat([signoff_frame(s_.get("compiled", {}), reviewed).assign(**{"Health worker": s_["name"]}) for s_ in staff], ignore_index=True)
    sheets["Sign-off"] = so[["Health worker", "", "Name", "Cadre", "Date"]]
    for i, s_ in enumerate(staff):                              # one sheet per health worker with every question
        frames = []
        for t in s_["topics"]:
            x = t["items"].copy(); x.insert(0, "Topic", t["topic"]); frames.append(x)
        if frames:
            sheets[f"{i + 1} {s_['name']}"[:31]] = pd.concat(frames, ignore_index=True)
    return to_excel(sheets)


def docx_staff_reports(staff: list, reviewed: dict | None = None) -> bytes:
    """One Word file: a report per health worker, each starting on a new page."""
    doc = _new_doc()
    _header_footer(doc, "Health worker competency report" if len(staff) == 1 else f"Health worker competency reports ({len(staff)})")
    for i, s_ in enumerate(staff):
        if i:
            doc.add_page_break()
        _write_staff(doc, s_, reviewed)
    buf = io.BytesIO(); doc.save(buf)
    return buf.getvalue()


def _write_staff(doc, s_, reviewed=None):
    t = doc.add_table(rows=1, cols=1)
    _table_style(t, borders="none", pad=(200, 200, 260, 260), widths_cm=[PAGE_W_CM])
    c = t.rows[0].cells[0]; _shade(c, NAVY); c.text = ""
    p = c.paragraphs[0]; p.paragraph_format.space_after = 0
    _run(p, "HEALTH WORKER COMPETENCY REPORT", size=9, bold=True, color=LIGHT_BLUE)
    p = c.add_paragraph(); p.paragraph_format.space_after = 0
    _run(p, s_["name"], size=21, bold=True, color="FFFFFF")
    p = c.add_paragraph(); p.paragraph_format.space_before = 0
    _run(p, "   ·   ".join(b for b in (s_["cadre"], s_["unit"], s_["facility"]) if b), size=10, color="DCE6F5")
    _para(doc, after=6)
    if not s_["topics"]:
        _text(doc, "No competency assessments recorded for this health worker.", italic=True, color=GREY)
        return
    # overview: latest score per topic
    ov = pd.DataFrame([{"Topic": t["topic"], "Assessments": len(t["assessments"]),
                        "Latest": t["assessments"][-1]["label"], "Score %": t["assessments"][-1]["pct"],
                        "Rating": t["assessments"][-1]["rating"], "Questions below competent": len(t["gaps"])}
                       for t in s_["topics"]])
    _heading(doc, "Summary")
    _add_table(doc, ov)
    for t in s_["topics"]:
        _heading(doc, t["topic"])
        a = t["assessments"]
        trend = "  ->  ".join(f"{x['label']}: {x['pct']:.0f}% ({x['rating']})" if x["pct"] == x["pct"] else f"{x['label']}: -" for x in a)
        _text(doc, trend, size=10)
        if len(a) > 1 and a[0]["pct"] == a[0]["pct"] and a[-1]["pct"] == a[-1]["pct"]:
            ch = a[-1]["pct"] - a[0]["pct"]
            _text(doc, f"Change since {a[0]['label']}: {ch:+.0f} points.", italic=True, color=GREY, size=9)
        if t.get("change_note"):
            _text(doc, t["change_note"], size=9.5)
        _add_table(doc, t["items"], max_rows=120)
        if t["gaps"]:
            _text(doc, "Focus areas for mentorship (latest assessment, below competent):", size=10, after=2)
            for g in t["gaps"][:15]:
                p = _para(doc, after=1); _run(p, "•  " + g, size=9.5)
        if t["comments"]:
            _text(doc, "Assessor comments: " + " | ".join(t["comments"][:5]), italic=True, color=GREY, size=9)
    _signoff(doc, s_.get("compiled", {}), reviewed)


# ======================================================================
# Action plan tracker as a Word report
# ======================================================================
def _tiles(doc, tiles):
    """Summary tiles: [(label, value, colour_key)] where colour_key is a CHIP key or ''."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    t = doc.add_table(rows=1, cols=len(tiles))
    _table_style(t, borders="none", pad=(110, 110, 120, 120), widths_cm=[PAGE_W_CM / len(tiles)] * len(tiles))
    for cell, (label, val, key) in zip(t.rows[0].cells, tiles):
        bg, fg = CHIP.get(key, (BAND, NAVY))
        _shade(cell, bg); cell.text = ""
        p = cell.paragraphs[0]; p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = 0
        _run(p, label.upper(), size=7, bold=True, color=GREY)
        p = cell.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = 0
        _run(p, str(val), size=22, bold=True, color=fg)
        tcPr = cell._tc.get_or_add_tcPr(); b = OxmlElement("w:tcBorders")
        for side in ("left", "right"):
            e = OxmlElement(f"w:{side}"); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "24"); e.set(qn("w:color"), "FFFFFF"); b.append(e)
        tcPr.append(b)
    _para(doc, after=2)


def docx_action_tracker(at_: dict, include_done: bool = True, today=None, scope: str = "",
                        compiled: dict | None = None, reviewed: dict | None = None) -> bytes:
    tt = at_["totals"]
    today = today or date.today()
    doc = _new_doc()
    _header_footer(doc, "Action plan tracker")
    t = doc.add_table(rows=1, cols=1)
    _table_style(t, borders="none", pad=(200, 200, 260, 260), widths_cm=[PAGE_W_CM])
    c = t.rows[0].cells[0]; _shade(c, NAVY); c.text = ""
    p = c.paragraphs[0]; p.paragraph_format.space_after = 0
    _run(p, "CORRECTIVE ACTION PLAN TRACKER", size=9, bold=True, color=LIGHT_BLUE)
    p = c.add_paragraph(); p.paragraph_format.space_after = 0
    _run(p, scope or "Action plan progress", size=21 if len(scope) < 40 else 15, bold=True, color="FFFFFF")
    p = c.add_paragraph(); p.paragraph_format.space_before = 0
    _run(p, f"As at {today.strftime('%d %B %Y')}   ·   {tt['total']} actions" + ("" if not scope else "   ·   Action plan progress"), size=10, color="DCE6F5")
    _para(doc, after=6)
    if not tt["total"]:
        _text(doc, "No action plans recorded yet.", italic=True, color=GREY)
        buf = io.BytesIO(); doc.save(buf); return buf.getvalue()

    pct = tt["pct_done"] or 0
    _tiles(doc, [("Actions", tt["total"], ""), ("Done", f"{tt['done']}  ({pct}%)", "Green"),
                 ("Open", tt["open"], "Amber" if tt["open"] else ""), ("Overdue", tt["overdue"], "Red" if tt["overdue"] else "Green")])
    det = at_["actions"].copy()
    det["Overdue by (days)"] = pd.to_numeric(det["Overdue by (days)"], errors="coerce").fillna(0).astype(int)
    is_done = det["Status"].astype(str).str.lower() == "done"
    cols = [c_ for c_ in ("Facility", "Challenge", "Action", "Owner", "Due", "Status", "Overdue by (days)", "Comment") if c_ in det.columns]
    if "Comment" in cols and not det["Comment"].astype(str).str.strip().ne("").any():
        cols.remove("Comment")

    over = det[(det["Overdue by (days)"] > 0) & ~is_done]
    openn = det[(det["Overdue by (days)"] <= 0) & ~is_done]
    _heading(doc, f"Overdue actions ({len(over)})")
    if over.empty:
        _text(doc, "No overdue actions.", italic=True, color=GREY)
    else:
        _add_table(doc, over[cols].rename(columns={"Overdue by (days)": "Days overdue"}), max_rows=80)
    _heading(doc, f"Open actions, not yet due ({len(openn)})")
    if openn.empty:
        _text(doc, "None.", italic=True, color=GREY)
    else:
        _add_table(doc, openn[[c_ for c_ in cols if c_ != "Overdue by (days)"]], max_rows=80)
    _heading(doc, "By facility")
    _add_table(doc, at_["by_facility"])
    _heading(doc, "By person responsible")
    _add_table(doc, at_["by_owner"])
    if include_done:
        dn = det[is_done]
        _heading(doc, f"Completed actions ({len(dn)})")
        if dn.empty:
            _text(doc, "None completed yet.", italic=True, color=GREY)
        else:
            _add_table(doc, dn[[c_ for c_ in cols if c_ not in ("Overdue by (days)",)]], max_rows=80)
    _signoff(doc, compiled or {}, reviewed)
    buf = io.BytesIO(); doc.save(buf)
    return buf.getvalue()


def _banner(doc, rep):
    t = doc.add_table(rows=1, cols=1)
    _table_style(t, borders="none", pad=(200, 200, 260, 260), widths_cm=[PAGE_W_CM])
    c = t.rows[0].cells[0]; _shade(c, NAVY); c.text = ""
    p = c.paragraphs[0]; p.paragraph_format.space_after = 0
    _run(p, "FACILITY VISIT REPORT", size=9, bold=True, color=LIGHT_BLUE)
    p = c.add_paragraph(); p.paragraph_format.space_after = 0
    _run(p, rep["facility"], size=21, bold=True, color="FFFFFF")
    p = c.add_paragraph(); p.paragraph_format.space_before = 0
    bits = [rep["date"], rep["header"].get("visit_type", ""), "Ref " + rep["ref"]]
    _run(p, "   ·   ".join(b for b in bits if b), size=10, color="DCE6F5")
    _para(doc, after=6)


def _kpis(doc, rep):
    sy = rep["session"]["Systems %"].mean() if not rep["session"].empty and rep["session"]["Systems %"].notna().any() else None
    tiles = [("Health worker competency", rep["competency_avg"], "%", True),
             ("Facility systems readiness", sy, "%", True),
             ("Support supervision score", rep["ssm_score"], "%", True),
             ("Actions agreed", len(rep["actions"]), "", False)]
    t = doc.add_table(rows=1, cols=4)
    _table_style(t, borders="none", pad=(110, 110, 120, 120), widths_cm=[PAGE_W_CM / 4] * 4)
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    for cell, (label, val, unit, rated) in zip(t.rows[0].cells, tiles):
        has = val is not None and val == val
        rt = mentorship.rating(val) if (rated and has) else ""
        bg, fg = CHIP.get(rt, (BAND, NAVY))
        _shade(cell, bg); cell.text = ""
        p = cell.paragraphs[0]; p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = 0
        _run(p, label.upper(), size=7, bold=True, color=GREY)
        p = cell.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = 0
        _run(p, (f"{val:.0f}{unit}" if has else "-"), size=22, bold=True, color=fg)
        p = cell.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = 0
        _run(p, rt or " ", size=8.5, bold=True, color=fg)
    # white gaps between tiles
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    for cell in t.rows[0].cells:
        tcPr = cell._tc.get_or_add_tcPr(); b = OxmlElement("w:tcBorders")
        for s in ("left", "right"):
            e = OxmlElement(f"w:{s}"); e.set(qn("w:val"), "single"); e.set(qn("w:sz"), "24"); e.set(qn("w:color"), "FFFFFF"); b.append(e)
        tcPr.append(b)
    _para(doc, after=2)


def _key_findings(rep) -> list:
    out = []
    c = rep["competency"]
    if not c.empty and c["Score %"].notna().any():
        by_topic = c.groupby("Topic")["Score %"].mean().sort_values()
        low = int((c["Score %"] < 70).sum())
        out.append(f"Lowest competency: {by_topic.index[0]} ({by_topic.iloc[0]:.0f}%)"
                   + (f"; {low} of {len(c)} health worker assessment(s) are Red (below 70%)." if low else "; no health worker is Red."))
    s = rep["session"]
    if not s.empty and s["Systems %"].notna().any():
        w = s.sort_values("Systems %").iloc[0]
        out.append(f"Weakest facility systems: {w['Topic']} ({w['Systems %']:.0f}%); {len(rep['systems_gaps'])} standard(s) not or only partly met.")
    ind = rep["indicators"]
    if not ind.empty and "Met" in ind.columns:
        miss = ind[ind["Met"].astype(str).str.lower() == "no"]
        if len(miss):
            out.append(f"{len(miss)} of {len(ind)} data-verification indicator(s) did not meet the benchmark.")
    if len(rep["actions"]):
        out.append(f"{len(rep['actions'])} action(s) were agreed with the facility.")
    pp = rep["previous_plan"]
    if not pp.empty:
        op = int((pp["Status now"].astype(str).str.lower() != DONE).sum())
        out.append(f"{op} of {len(pp)} action(s) from the previous visit ({rep['previous_date']}) are still open.")
    return out


def _write_report(doc, rep: dict):
    h = rep["header"]
    _banner(doc, rep)
    _kpis(doc, rep)

    _heading(doc, "Summary")
    _text(doc, rep["summary"])
    kf = _key_findings(rep)
    if kf:
        _text(doc, "Key findings", color=NAVY, size=10, after=2).runs[0].bold = True
        for line in kf:
            p = doc.add_paragraph(style="List Bullet"); p.paragraph_format.space_after = 0
            _run(p, line, size=10)
        _para(doc, after=2)

    _heading(doc, "Visit details")
    info = [("Visit date", rep["date"]), ("Visit reference", rep["ref"]), ("Visit type", h.get("visit_type", "")),
            ("Mode", h.get("visit_mode", "")), ("Facility level", h.get("facility_level", "")), ("Division", h.get("kcca_division", "")),
            ("Facility in-charge", h.get("facility_in_charge", "")), ("Units visited", h.get("units_visited", "")),
            ("Visit source", h.get("visit_source", ""))]
    info = [(k, v) for k, v in info if str(v).strip()]
    if info:
        t = doc.add_table(rows=0, cols=4)
        for i in range(0, len(info), 2):
            cells = t.add_row().cells
            _row_flags(t.rows[-1])
            for j in range(2):
                k, v = info[i + j] if i + j < len(info) else ("", "")
                cells[j * 2].text = ""; cells[j * 2 + 1].text = ""
                _run(cells[j * 2].paragraphs[0], k, size=8.5, bold=True, color=GREY)
                _run(cells[j * 2 + 1].paragraphs[0], str(v), size=9.5)
                for c in (cells[j * 2], cells[j * 2 + 1]):
                    c.paragraphs[0].paragraph_format.space_after = 0
        _table_style(t, widths_cm=[3.0, 5.5, 3.0, 5.5])
        _para(doc, after=2)

    _heading(doc, "Visit team")
    if len(rep["team_refs"]) > 1:
        _text(doc, f"{len(rep['team_refs'])} teams visited this facility on {rep['date']}; everyone is listed.", color=GREY, size=9)
    _add_table(doc, rep["team"])

    _heading(doc, "Scores by topic")
    png = _chart_png(rep)
    if png:
        doc.add_picture(png, width=_cm(PAGE_W_CM))
    _add_table(doc, rep["session"][["Topic", "Systems %", "Systems rating", "Records met %", "Overall rating"]] if not rep["session"].empty else rep["session"])

    _heading(doc, "Health worker competency")
    _add_table(doc, rep["competency"])
    if not rep["gaps"].empty:
        _heading(doc, "Competencies most often not yet met", 2)
        _add_table(doc, rep["gaps"])

    _heading(doc, "Facility systems and service readiness - gaps")
    _add_table(doc, rep["systems_gaps"])
    if not rep["indicators"].empty:
        _heading(doc, "Data verification")
        _add_table(doc, rep["indicators"])

    _heading(doc, "Root cause analysis")
    if not rep["rca"].empty:
        _text(doc, f"Method: {rep['rca']['Method'].iloc[0]}", color=GREY, size=9)
    _add_table(doc, rep["rca"][["Section", "Item", "Text"]] if not rep["rca"].empty else rep["rca"])

    _heading(doc, "Action plan agreed")
    _add_table(doc, rep["actions"])

    _heading(doc, "Follow-up of the previous action plan")
    if not rep["followup"].empty:
        _add_table(doc, rep["followup"])
    elif not rep["previous_plan"].empty:
        _text(doc, f"Actions agreed at the visit of {rep['previous_date']} and their status now:", color=GREY, size=9)
        _add_table(doc, rep["previous_plan"])
    else:
        _text(doc, "No previous action plan for this facility.", italic=True, color=GREY)

    if not rep["ipi"].empty:
        _heading(doc, "IPI milestone mapping"); _add_table(doc, rep["ipi"])
    if not rep["routine"].empty:
        _heading(doc, "Routine indicators"); _add_table(doc, rep["routine"])
    if not rep["attendance"].empty or rep["attendance_files"]:
        _heading(doc, "Attendance")
        if not rep["attendance"].empty:
            _add_table(doc, rep["attendance"])
        if rep["attendance_files"]:
            _text(doc, f"Attendance list attached: {len(rep['attendance_files'])} file(s).", italic=True, color=GREY)
            for url in rep["attendance_files"]:
                _embed_file(doc, url)
    other = rep["evidence"][rep["evidence"]["kind"] != "Attendance list"] if not rep["evidence"].empty else rep["evidence"]
    if not other.empty:
        _heading(doc, "Attachments")
        # CAP and Mentorship report first, then other documents, then photos
        order = {"Corrective Action Plan (CAP)": 0, "Mentorship report": 1, "Photo": 3}
        for _, e in sorted(other.iterrows(), key=lambda kv: order.get(kv[1]["kind"], 2)):
            _embed_file(doc, str(e["link"]), f"{e['kind']}" + (f" - {e['description']}" if str(e["description"]).strip() else ""))


_FILE_CACHE: dict = {}


def _fetch_attachment(url: str) -> bytes:
    if url not in _FILE_CACHE:
        import storage
        _FILE_CACHE[url] = storage.fetch_file(url)[0]
    return _FILE_CACHE[url]


def _pil_to_bytes(im) -> bytes:
    import io as _io
    out = _io.BytesIO(); im.convert("RGB").save(out, "JPEG", quality=80); return out.getvalue()


def _embed_picture(doc, blob: bytes, width_cm: float):
    import io as _io
    try:                                              # shrink big photos so the Word file stays small
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(_io.BytesIO(blob)))
        im.thumbnail((1600, 1600))
        blob = _pil_to_bytes(im)
    except Exception:
        pass
    doc.add_picture(_io.BytesIO(blob), width=_cm(width_cm))


def _embed_file(doc, url: str, label: str = ""):
    """Put an attachment INTO the report: photos as pictures, PDFs as page images (first 4 pages),
    Word files as their text, Excel/CSV as a table. Anything that can't be shown is listed by name."""
    import io as _io
    name = str(url).rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if label:
        _text(doc, label, italic=True, color=GREY, after=2)
    try:
        blob = _fetch_attachment(url)
        if ext in ("jpg", "jpeg", "png", "webp"):
            _embed_picture(doc, blob, PAGE_W_CM * 0.75)
            return
        if ext == "pdf":
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(blob)
            for i in range(min(len(pdf), 4)):
                _embed_picture(doc, _pil_to_bytes(pdf[i].render(scale=1.4).to_pil()), PAGE_W_CM * 0.85)
            if len(pdf) > 4:
                _text(doc, f"({len(pdf) - 4} more page(s) in {name}; open it from the Visit evidence page.)", italic=True, color=GREY)
            return
        if ext == "docx":
            import docx as _docx
            d = _docx.Document(_io.BytesIO(blob))
            n = 0
            for para in d.paragraphs:
                if para.text.strip():
                    _text(doc, para.text, size=9); n += 1
                if n >= 60:
                    _text(doc, "(shortened - open the file for the rest)", italic=True, color=GREY); break
            for t in d.tables[:3]:
                if len(t.rows) > 1:
                    _add_table(doc, pd.DataFrame([[c.text for c in r.cells] for r in t.rows[1:41]],
                                                 columns=[c.text or f"Col {i + 1}" for i, c in enumerate(t.rows[0].cells)]))
            return
        if ext in ("xlsx", "xls", "csv"):
            df = pd.read_csv(_io.BytesIO(blob)) if ext == "csv" else pd.read_excel(_io.BytesIO(blob))
            _add_table(doc, df.head(40).astype(str).replace("nan", ""))
            return
    except Exception:
        pass
    _text(doc, f"File: {name} (open it from the Visit evidence page)", color=GREY)


def _cm(x):
    from docx.shared import Cm
    return Cm(x)