from datetime import date

import pandas as pd
import plotly.express as px
import streamlit as st

import auth
import gsheets
import mailer
import mentorship
import reports as rp

auth.require_login()
auth.sidebar_user_badge()

st.title("📄 Reports")
st.caption("Reports built from what is already in the Sheet - nothing new to enter. The facility visit report downloads as "
           "**Word** (open it and use *Save as PDF* if you need a PDF); the summaries download as **Excel**.")

if not gsheets.is_configured():
    st.warning("Google Sheets isn't configured, so there's nothing to report on yet.")
    st.stop()

try:
    D = rp.load(gsheets)
except RuntimeError as e:
    st.error(f"Couldn't load the data: {e}")
    st.stop()


def _style(df):
    if df is None or df.empty:
        return df
    colours = {"Green": "background-color:#C6EFCE", "Amber": "background-color:#FFEB9C", "Red": "background-color:#FFC7CE"}
    return df.style.map(lambda v: colours.get(v) or rp.vt.status_style(v))


def _show(df, **kw):
    st.dataframe(_style(df), use_container_width=True, hide_index=True, **kw)


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

t1, t2, t3, t4 = st.tabs(["Facility visit report", "Performance & visits", "Competency", "Action plan tracker"])

# ---- 1. one facility, one visit ---------------------------------------------------------
with t1:
    visits = rp.visits_for(D)
    if visits.empty:
        st.info("No visits yet. Visits appear here after the Kobo visit form is synced.")
    else:
        facs = sorted(visits["facility"].astype(str).unique())
        fsel = st.multiselect("Facilities (one or more)", facs, default=facs[:1], key="rp_facs")
        if not fsel:
            st.info("Pick at least one facility.")
        else:
            how = st.radio("Which visits?", ["Latest visit of each facility", "I'll choose the visits", "All visits in a date range"],
                           horizontal=True, key="rp_how")
            vs = visits[visits["facility"].astype(str).isin(fsel)].copy()
            vs["_d"] = pd.to_datetime(vs["visit_date"], errors="coerce")
            if how.startswith("Latest"):
                vs = vs.sort_values("_d").groupby(vs["facility"].astype(str).str.lower(), as_index=False).tail(1)
                refs = vs.sort_values(["facility"])["visit_ref"].tolist()
            elif how.startswith("I'll"):
                labels = {f"{r['facility']} - {rp.visit_label(r)}": r["visit_ref"] for _, r in vs.sort_values(["facility", "_d"], ascending=[True, False]).iterrows()}
                chosen = st.multiselect("Visits", list(labels), default=list(labels)[:1], key="rp_visits")
                refs = [labels[c] for c in chosen]
            else:
                lo, hi = vs["_d"].min().date(), vs["_d"].max().date()
                dr = st.date_input("Visits between", (lo, hi), min_value=lo, max_value=hi, key="rp_range")
                dr = dr if isinstance(dr, (tuple, list)) and len(dr) == 2 else (lo, hi)
                m_ = vs[(vs["_d"].dt.date >= dr[0]) & (vs["_d"].dt.date <= dr[1])].sort_values(["facility", "_d"])
                refs = m_["visit_ref"].tolist()
            _same_day = st.checkbox("List everyone from teams that visited a facility on the same day", value=True, key="rp_same_day",
                                    help="When two teams use the link for the same facility on the same day, each submission is its own visit. "
                                         "This lists all the people from both teams in the report.")
            # a facility visited by two teams on one day is one report, not two
            reps, seen = [], set()
            for ref in refs:
                rep = rp.facility_visit(D, ref, same_day_teams=_same_day)
                key = (rep["facility"].lower(), rep["date"]) if _same_day else ref
                if key in seen:
                    continue
                seen.add(key); reps.append(rep)
            if not reps:
                st.info("No visits match.")
            else:
                if len(reps) > 1:
                    ov = pd.DataFrame([{"Facility": x["facility"], "Date": x["date"], "Visit team": ", ".join(x["team"]["Name"]) if len(x["team"]) else "",
                                        "Competency %": x["competency_avg"],
                                        "Systems %": (x["session"]["Systems %"].mean() if not x["session"].empty else None),
                                        "Actions agreed": len(x["actions"])} for x in reps])
                    st.dataframe(ov.style.format({"Competency %": "{:.0f}", "Systems %": "{:.0f}"}, na_rep=""), use_container_width=True, hide_index=True)
                st.download_button(f"⬇️ Download Word report ({len(reps)} visit report{'s' if len(reps) > 1 else ''}, one file)",
                                   rp.docx_facility_reports(reps),
                                   file_name=("visit_report_" + (reps[0]["facility"] + "_" + reps[0]["date"] if len(reps) == 1 else f"{len(reps)}_facilities_{date.today():%Y%m%d}") + ".docx").replace(" ", "_"),
                                   mime=DOCX, type="primary", key="rp_dl_fac")
                _me = st.session_state["user"]["display_name"]
                _fname = ("visit_report_" + (reps[0]["facility"] + "_" + reps[0]["date"] if len(reps) == 1 else f"{len(reps)}_facilities_{date.today():%Y%m%d}") + ".docx").replace(" ", "_")
                _names = ", ".join(dict.fromkeys(x["facility"] for x in reps))
                _intro = (f"Please find attached the visit report for {reps[0]['facility']} ({reps[0]['date']}).\n\n{reps[0]['summary']}"
                          if len(reps) == 1 else f"Please find attached the visit reports for {len(reps)} visits: {_names}.")
                mailer.panel("rp_mail_fac", [(_fname, rp.docx_facility_reports(reps), DOCX)],
                             f"Facility visit report - {_names}" + (f" - {reps[0]['date']}" if len(reps) == 1 else ""),
                             f"Dear colleagues,\n\n{_intro}\n\nRegards,\n{_me}", "Facility visit report")
                for n, rep in enumerate(reps):
                    with st.expander(f"{rep['facility']} - {rep['date']}", expanded=len(reps) == 1):
                        st.write(rep["summary"])
                        m = st.columns(4)
                        m[0].metric("Competency", f"{rep['competency_avg']:.0f}%" if rep["competency_avg"] is not None else "-",
                                    mentorship.rating(rep["competency_avg"]) if rep["competency_avg"] is not None else None, delta_color="off")
                        sy = rep["session"]["Systems %"].mean() if not rep["session"].empty else None
                        m[1].metric("Systems readiness", f"{sy:.0f}%" if sy == sy and sy is not None else "-")
                        m[2].metric("Actions agreed", len(rep["actions"]))
                        m[3].metric("Support supervision score", f"{rep['ssm_score']:.0f}%" if rep["ssm_score"] is not None else "-")
                        for title, key in [("Visit team", "team"), ("Scores by topic", "session"), ("Health worker competency", "competency"),
                                           ("Competencies most often not yet met", "gaps"), ("Facility systems gaps", "systems_gaps"),
                                           ("Data verification", "indicators"), ("Root cause analysis", "rca"), ("Action plan agreed", "actions"),
                                           ("Follow-up of previous actions", "followup"), ("Previous action plan - status now", "previous_plan"),
                                           ("IPI milestone mapping", "ipi"), ("Routine indicators", "routine"), ("Attendance", "attendance"),
                                           ("Attachments", "evidence")]:
                            df = rep[key]
                            st.markdown(f"**{title}** ({len(df)})")
                            if key == "attendance" and rep["attendance_files"]:
                                st.caption(f"{len(rep['attendance_files'])} attendance list file(s) attached; they go into the Word report.")
                            if key == "previous_plan" and df.empty:
                                st.caption("No previous action plan for this facility.")
                            elif key in ("team", "competency", "actions") or not df.empty:
                                _show(df)
                        if not rep["evidence"].empty:
                            import preview
                            preview.viewer(rep["evidence"], f"rpv_{rep['ref']}")

# ---- 2. performance and visits ----------------------------------------------------------
with t2:
    ach = D["ach"]
    periods = sorted(ach["period"].astype(str).unique()) if ach is not None and not ach.empty else []
    per = st.selectbox("Period", ["All published periods"] + periods, key="rp_period")
    ps = rp.performance_summary(D, "" if per.startswith("All") else per)
    tot = ps["totals"]
    if ps["table"].empty:
        st.info("Nothing to show yet. Publish an analysis on the Facility dashboard and record visits.")
    else:
        c = st.columns(4)
        c[0].metric("Facilities", tot["facilities"]); c[1].metric("Visited", tot["visited"])
        c[2].metric("Red on achievement", tot["red"]); c[3].metric("Overdue actions", tot["overdue"])
        if tot["needs_visit"]:
            st.warning(f"{tot['needs_visit']} facility(ies) are below 70% achievement and have no recorded visit: "
                       + ", ".join(ps["attention"]["Facility"].tolist()))
        _show(ps["table"])
        fig_df = ps["table"].dropna(subset=["Avg achievement %"])
        if not fig_df.empty:
            fig = px.bar(fig_df, x="Avg achievement %", y="Facility", orientation="h", color="Visits",
                         color_continuous_scale="Blues", title="Average achievement by facility (colour = visits)")
            fig.update_layout(yaxis={"categoryorder": "total ascending"}, height=max(300, 28 * len(fig_df) + 120))
            st.plotly_chart(fig, use_container_width=True)
        st.download_button("⬇️ Download Excel", rp.to_excel({"Performance and visits": ps["table"], "Needs a visit": ps["attention"]}),
                           file_name="performance_and_visits.xlsx", mime=XLSX, key="dl_perf")
        _xl_rp_mail_perf = rp.to_excel({"Performance and visits": ps["table"], "Needs a visit": ps["attention"]})
        mailer.panel("rp_mail_perf", [("performance_and_visits.xlsx", _xl_rp_mail_perf, XLSX)], "Performance and visits summary",
                     "Dear colleagues,\n\nPlease find attached the performance and visits summary.\n\nRegards,\n" + st.session_state["user"]["display_name"], "performance and visits summary")

def _signoff_inputs(key):
    """Reviewer details typed in by the person reviewing; shared by the competency and action tracker reports."""
    with st.expander("Review sign-off (reviewed by)", expanded=False):
        a, b = st.columns(2)
        nm = a.text_input("Reviewed by (name)", key=f"rv_name_{key}")
        cd = b.text_input("Cadre", key=f"rv_cadre_{key}")
        use = st.checkbox("Put a review date on the report (otherwise it is left blank to fill in by hand)", key=f"rv_use_date_{key}")
        dt = st.date_input("Review date", key=f"rv_date_{key}") if use else None
        st.caption("'Compiled by' and its date come from the visit tool: the people who conducted the visit, and the visit date.")
    return {"name": nm.strip(), "cadre": cd.strip(), "date": dt.strftime("%d %b %Y") if dt else ""}


# ---- 3. competency ----------------------------------------------------------------------
with t3:
    cdf = D["comp"]
    if cdf is None or cdf.empty:
        st.info("No competency assessments yet.")
    else:
        a, b = st.columns(2)
        f_opt = a.selectbox("Facility", ["All"] + sorted(cdf["facility"].astype(str).unique()), key="rc_fac")
        t_opt = b.selectbox("Topic", ["All"] + sorted(cdf["service_area"].astype(str).unique()), key="rc_topic")
        cr = rp.competency_report(D, "" if f_opt == "All" else f_opt, "" if t_opt == "All" else t_opt)
        st.markdown("**By facility and topic** (each health worker's latest assessment)")
        _show(cr["by_topic"])
        st.markdown("**Health workers**")
        _show(cr["workers"])
        if not cr["weak_items"].empty:
            st.markdown("**Weakest competencies**")
            _show(cr["weak_items"])
        if not cr["progress"].empty:
            st.markdown("**Baseline to follow-up**")
            _show(cr["progress"])
        st.download_button("⬇️ Download Excel", rp.to_excel({"By topic": cr["by_topic"], "Health workers": cr["workers"],
                                                          "Weakest items": cr["weak_items"], "Progress": cr["progress"]}),
                           file_name="competency_report.xlsx", mime=XLSX, key="dl_comp")
        _xl_rp_mail_comp = rp.to_excel({"By topic": cr["by_topic"], "Health workers": cr["workers"], "Weakest items": cr["weak_items"], "Progress": cr["progress"]})
        mailer.panel("rp_mail_comp", [("competency_report.xlsx", _xl_rp_mail_comp, XLSX)], "Competency report",
                     "Dear colleagues,\n\nPlease find attached the competency report.\n\nRegards,\n" + st.session_state["user"]["display_name"], "competency report")

        # ---- one report per health worker: their score on every competency question --------------
        st.divider()
        st.subheader("Report for each health worker")
        st.caption("Every competency question with the worker's score, baseline against follow-up, and the focus areas for mentorship.")
        sl = rp.staff_list(D)
        if f_opt != "All":
            sl = sl[sl["Facility"] == f_opt]
        if sl.empty:
            st.info("No health workers match the facility chosen above.")
        else:
            labels = {i: f"{r['Health worker']} ({r['Cadre']}) · {r['Facility']}" for i, r in sl.iterrows()}
            pick = st.multiselect("Health workers", list(labels), format_func=lambda i: labels[i], key="rc_staff")
            if st.checkbox("Select everyone listed", key="rc_staff_all"):
                pick = list(labels)
            if pick:
                staff = [rp.staff_competency(D, sl.loc[i, "Facility"], sl.loc[i, "Health worker"]) for i in pick]
                if t_opt != "All":
                    for s_ in staff:
                        s_["topics"] = [t for t in s_["topics"] if t["topic"] == t_opt]
                _rev = _signoff_inputs("staff")
                _word = rp.docx_staff_reports(staff, _rev); _xl = rp.staff_excel(staff, _rev)
                d1, d2 = st.columns(2)
                d1.download_button("⬇️ Download Word report", _word, key="dl_staff_w", use_container_width=True,
                                   file_name="health_worker_competency_report.docx",
                                   mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                d2.download_button("⬇️ Download Excel", _xl, key="dl_staff_x", file_name="health_worker_competency.xlsx",
                                   mime=XLSX, use_container_width=True)
                for s_ in staff:
                    with st.expander(f"{s_['name']} · {s_['facility']}"):
                        for t in s_["topics"]:
                            a = t["assessments"][-1]
                            st.markdown(f"**{t['topic']}** — latest {a['pct']:.0f}% ({a['rating']})")
                            if t.get("change_note"):
                                st.caption(t["change_note"])
                            def _c(v):
                                return {"Competent": "background-color:#C6EFCE", "Needs improvement": "background-color:#FFEB9C",
                                        "Not competent": "background-color:#FFC7CE", "Improved": "background-color:#C6EFCE",
                                        "Declined": "background-color:#FFC7CE"}.get(v, "")
                            st.dataframe(t["items"].style.map(_c, subset=list(t["items"].columns[1:])) if hasattr(t["items"].style, "map")
                                         else t["items"], hide_index=True, use_container_width=True)
                mailer.panel("rp_mail_staff", [("health_worker_competency_report.docx", _word,
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                             ("health_worker_competency.xlsx", _xl, XLSX)], "Health worker competency report",
                             "Dear colleagues,\n\nPlease find attached the health worker competency report.\n\nRegards,\n" + st.session_state["user"]["display_name"],
                             "health worker competency report")

# ---- 4. action plan tracker -------------------------------------------------------------
with t4:
    _all = rp.action_tracker(D)
    _facs = sorted(_all["actions"]["Facility"].astype(str).unique()) if not _all["actions"].empty else []
    fac_pick = st.multiselect("Facility (leave empty for all facilities)", _facs, key="ra_fac") if _facs else []
    at_ = rp.action_tracker(D, facilities=fac_pick) if fac_pick else _all
    tt = at_["totals"]
    _scope = ", ".join(fac_pick) if fac_pick else ""
    _slug = (fac_pick[0].replace(" ", "_") if len(fac_pick) == 1 else ("selected_facilities" if fac_pick else "all_facilities"))
    if not tt["total"]:
        st.info("No action plans recorded yet." if not fac_pick else "No action plans for the facility chosen.")
    else:
        c = st.columns(4)
        c[0].metric("Actions", tt["total"]); c[1].metric("Done", tt["done"], f"{tt['pct_done']}%", delta_color="off")
        c[2].metric("Open", tt["open"]); c[3].metric("Overdue", tt["overdue"])
        view = st.radio("Show", ["Overdue", "Open", "All"], horizontal=True, key="ra_view")
        det = at_["actions"]
        if view == "Overdue":
            det = det[det["Overdue by (days)"] > 0]
        elif view == "Open":
            det = det[det["Status"].astype(str).str.lower() != "done"]
        _show(det)
        x, y = st.columns(2)
        x.markdown("**By facility**"); x.dataframe(at_["by_facility"], hide_index=True, use_container_width=True)
        y.markdown("**By owner**"); y.dataframe(at_["by_owner"], hide_index=True, use_container_width=True)
        inc_done = st.checkbox("Include completed actions in the Word report", value=True, key="ra_inc_done")
        _rev = _signoff_inputs("act")
        _comp = rp.compiled_by(D, facilities=fac_pick or None)
        st.caption(f"Compiled by (from the visit tool): {_comp['name'] or '-'}  ·  {_comp['date'] or '-'}")
        _word_act = rp.docx_action_tracker(at_, include_done=inc_done, scope=_scope, compiled=_comp, reviewed=_rev)
        _xl_rp_mail_act = rp.to_excel({"Actions": at_["actions"], "By facility": at_["by_facility"], "By owner": at_["by_owner"],
                                       "Sign-off": rp.signoff_frame(_comp, _rev)})
        _w = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        b1, b2 = st.columns(2)
        b1.download_button("⬇️ Download Word report", _word_act, file_name=f"action_plan_tracker_{_slug}.docx", mime=_w,
                           key="dl_act_w", use_container_width=True)
        b2.download_button("⬇️ Download Excel", _xl_rp_mail_act, file_name=f"action_plan_tracker_{_slug}.xlsx", mime=XLSX,
                           key="dl_act", use_container_width=True)
        mailer.panel("rp_mail_act", [(f"action_plan_tracker_{_slug}.docx", _word_act, _w), (f"action_plan_tracker_{_slug}.xlsx", _xl_rp_mail_act, XLSX)],
                     "Action plan tracker",
                     "Dear colleagues,\n\nPlease find attached the action plan tracker.\n\nRegards,\n" + st.session_state["user"]["display_name"], "action plan tracker")