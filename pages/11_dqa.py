import pandas as pd
import plotly.express as px
import streamlit as st

import auth
import dqa
import gsheets
import reports as rp

auth.require_login()
auth.sidebar_user_badge()
role = st.session_state["user"]["role"]
is_admin = role == "admin"

st.title("🔎 Data quality assessment (DQA)")
st.caption("The full DQA tool as one Kobo form: information page, systems assessment, availability of data sources, "
           "recount vs reported numbers, observations and an action plan. Filled in Kobo; it arrives here after **Sync now**.")

if not gsheets.is_configured():
    st.warning("Google Sheets isn't configured, so there's nothing to show yet.")
    st.stop()

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
try:
    lib = dqa.normalize_library(gsheets.get_dqa_library())
except RuntimeError as e:
    st.error(f"Couldn't load the DQA tool: {e}")
    st.stop()

tab_res, tab_tool, tab_form = st.tabs(["📊 Results", "📥 The tool (import / edit)", "⚙️ Kobo form"])


def _colour_dev(v):
    try:
        return "background-color:#FFC7CE" if abs(float(v)) > dqa.DEVIATION_LIMIT else ("background-color:#C6EFCE" if v == v else "")
    except (TypeError, ValueError):
        return ""


# =====================================================================
with tab_res:
    try:
        vis = gsheets.get_table("DQAVisit")
    except RuntimeError as e:
        st.error(f"Couldn't load the assessments: {e}")
        st.stop()
    if st.button("🔄 Refresh", key="dq_refresh"):
        gsheets.get_all.clear()
        st.rerun()
    if vis.empty:
        st.info("No assessments yet. Fill in the DQA Kobo form, then click **Sync now** on the Activities Dashboard.")
    else:
        vis = vis.copy().sort_values("visit_date", ascending=False)
        for c in ("systems_pct", "max_abs_deviation_pct", "elements_outside_limit", "elements_checked", "action_count"):
            vis[c] = pd.to_numeric(vis[c], errors="coerce")
        k = st.columns(4)
        k[0].metric("Assessments", len(vis)); k[1].metric("Facilities", vis["facility"].nunique())
        k[2].metric("Average systems score", f"{vis['systems_pct'].mean():.0f}%" if vis["systems_pct"].notna().any() else "-")
        k[3].metric("Data elements outside ±%d%%" % dqa.DEVIATION_LIMIT, int(vis["elements_outside_limit"].fillna(0).sum()))
        show = vis[["visit_date", "facility", "district", "reporting_period", "systems_pct", "systems_rating", "elements_checked",
                    "elements_outside_limit", "max_abs_deviation_pct", "action_count", "assessor"]].rename(columns={
            "visit_date": "Date", "facility": "Facility", "district": "District", "reporting_period": "Period", "systems_pct": "Systems %",
            "systems_rating": "Rating", "elements_checked": "Elements checked", "elements_outside_limit": "Outside limit",
            "max_abs_deviation_pct": "Largest deviation %", "action_count": "Actions", "assessor": "Assessor"})
        colours = {"Green": "background-color:#C6EFCE", "Amber": "background-color:#FFEB9C", "Red": "background-color:#FFC7CE"}
        st.dataframe(show.style.map(lambda v: colours.get(v, ""), subset=["Rating"]), use_container_width=True, hide_index=True)

        st.divider()
        labels = {f"{r.visit_date} · {r.facility} · {r.visit_ref}": r.visit_ref for r in vis.itertuples()}
        pick = st.selectbox("Open one assessment", list(labels), key="dq_pick")
        ref = labels[pick]
        row = vis[vis["visit_ref"].astype(str) == ref].iloc[0]

        def part(tab):
            d = gsheets.get_table(tab)
            return d[d["visit_ref"].astype(str) == ref].reset_index(drop=True) if not d.empty and "visit_ref" in d.columns else pd.DataFrame()

        sysd, avl, val, chart, notes = (part(t) for t in ("DQASystems", "DQAAvailability", "DQAValidation", "DQAChart", "DQANotes"))
        st.subheader(f"{row['facility']} - {str(row['visit_date'])[:10]}")
        st.caption(f"Period: {row['reporting_period']}  ·  Assessment team: {row['assessment_team'] or '-'}  ·  Site team: {row['site_team'] or '-'}")

        # Part 1 - components
        if not sysd.empty:
            sc = dqa.component_scores(list(zip(sysd["component"], sysd["answer"].map({v: k for k, v in dqa.ANSWER_LABEL.items()}))))
            comp_df = pd.DataFrame([{"Component": c, "Yes completely": d["yes"], "Partly": d["partly"], "Not at all": d["no"],
                                     "Not applicable": d["na"], "Score %": d["pct"], "Rating": d["rating"]} for c, d in sc.items()])
            st.markdown("**Part 1 - Systems assessment**")
            st.dataframe(comp_df.style.map(lambda v: colours.get(v, ""), subset=["Rating"]), use_container_width=True, hide_index=True)
            fig = px.bar(comp_df, x="Score %", y="Component", orientation="h", range_x=[0, 100])
            fig.add_vline(x=85, line_dash="dot"); fig.add_vline(x=70, line_dash="dot")
            fig.update_layout(height=60 * len(comp_df) + 120, yaxis={"autorange": "reversed"})
            st.plotly_chart(fig, use_container_width=True)
            gaps = sysd[sysd["answer"].isin(["Not at all", "Partly"])][["component", "question", "answer", "comment"]]
            with st.expander(f"Systems gaps - answered Partly or Not at all ({len(gaps)})"):
                st.dataframe(gaps, use_container_width=True, hide_index=True)

        # Part 3 - validation
        if not val.empty:
            st.markdown(f"**Part 3 - Data validation** (green = within ±{dqa.DEVIATION_LIMIT:.0f}% of the recount, red = outside)")
            vshow = val[["data_element", "recount_A", "hmis106a_B", "dhis2_C", "ugemr_D", "cphl_E", "dev_106a_pct", "dev_dhis2_pct",
                         "dev_ugemr_pct", "dev_cphl_pct", "comment"]].rename(columns={
                "data_element": "Data element", "recount_A": "Recount (A)", "hmis106a_B": "106A (B)", "dhis2_C": "DHIS2 (C)",
                "ugemr_D": "UgEMR (D)", "cphl_E": "CPHL (E)", "dev_106a_pct": "% dev B", "dev_dhis2_pct": "% dev C",
                "dev_ugemr_pct": "% dev D", "dev_cphl_pct": "% dev E", "comment": "Comment"})
            devcols = [c for c in vshow.columns if c.startswith("% dev")]
            for c in devcols:
                vshow[c] = pd.to_numeric(vshow[c], errors="coerce")
            st.dataframe(vshow.style.map(_colour_dev, subset=devcols).format({c: "{:.1f}" for c in devcols}, na_rep=""),
                         use_container_width=True, hide_index=True)

        if not avl.empty:
            no = avl[avl["answer"] == "No"][["question", "data_element", "comment"]]
            with st.expander(f"Part 2 - Availability and completeness: answers of No ({len(no)} of {len(avl)})"):
                st.dataframe(no, use_container_width=True, hide_index=True) if not no.empty else st.caption("All answers were Yes.")
        if not chart.empty:
            with st.expander(f"Chart review ({chart['line'].nunique()} client file(s))"):
                wide = chart.pivot_table(index="line", columns="field", values="value", aggfunc="first").reset_index()
                st.dataframe(wide, use_container_width=True, hide_index=True)
        if not notes.empty:
            with st.expander("Part 4 - Observations and good practices"):
                st.dataframe(notes[["kind", "text"]], use_container_width=True, hide_index=True)
        acts = gsheets.get_table("VisitActions")
        acts = acts[acts["visit_ref"].astype(str) == ref] if not acts.empty else acts
        if not acts.empty:
            st.markdown("**Part 5 - Action plan** (these also appear in the Action follow-up tab and the Reports page)")
            cols = [c for c in ("challenge", "corrective_action", "responsible_person", "timeline", "resources") if c in acts.columns]
            st.dataframe(acts[cols], use_container_width=True, hide_index=True)

        sheets = {"Summary": show[show["Facility"] == row["facility"]], "Systems": sysd.drop(columns=["timestamp", "kobo_id"], errors="ignore"),
                  "Availability": avl.drop(columns=["timestamp", "kobo_id"], errors="ignore"),
                  "Validation": val.drop(columns=["timestamp", "kobo_id"], errors="ignore"),
                  "Chart review": chart.drop(columns=["timestamp", "kobo_id"], errors="ignore"),
                  "Observations": notes.drop(columns=["timestamp", "kobo_id"], errors="ignore"),
                  "Actions": acts.drop(columns=["timestamp", "kobo_id", "_row"], errors="ignore")}
        st.download_button("⬇️ Download this assessment (Excel)", rp.to_excel(sheets), file_name=f"DQA_{row['facility']}_{str(row['visit_date'])[:10]}.xlsx".replace(" ", "_"),
                           mime=XLSX, key="dq_dl")

# =====================================================================
with tab_tool:
    if not is_admin:
        st.info("Only admins can import or edit the DQA tool.")
    else:
        st.markdown("**1. Import the Excel tool.** Upload your DQA workbook (the one with *Part 1_Systems Assessment*, "
                    "*Part3_Data Validation* ...). I read the data elements, the systems questions and the other parts, "
                    "and keep an editable copy here. Importing again replaces the copy.")
        up = st.file_uploader("DQA Excel tool (.xlsx)", type=["xlsx"], key="dq_up")
        if up is not None:
            try:
                tool = dqa.parse_template(up.getvalue())
                new = dqa.to_library_rows(tool)
            except ValueError as e:
                st.error(str(e))
            else:
                st.success(f"Read {len(tool['elements'])} data elements, {len(tool['systems'])} systems questions in "
                           f"{new[new.kind == 'system']['group'].nunique()} components, {len(tool['avail'])} availability questions "
                           f"and {len(tool['chart'])} chart-review columns.")
                st.dataframe(new[new.kind != "info"][["kind", "group", "text"]].head(60), use_container_width=True, hide_index=True)
                if st.button("💾 Save as the DQA tool", type="primary", key="dq_save_new"):
                    try:
                        gsheets.save_dqa_library(new)
                        st.success("Saved. Now open the Kobo form tab, download the form and upload it to Kobo.")
                        st.rerun()
                    except RuntimeError as e:
                        st.error(f"Couldn't save: {e}")
        if not lib.empty:
            st.markdown("**2. Edit.** Fix wording or switch items off (set *active* to no). After changing anything, download the Kobo form again.")
            edited = st.data_editor(lib, hide_index=True, use_container_width=True, num_rows="dynamic", key="dq_lib_editor",
                                    disabled=["kind", "key"], column_config={"text": st.column_config.TextColumn(width="large")})
            if st.button("💾 Save changes", key="dq_save_edit"):
                errs = dqa.validate_library(dqa.normalize_library(edited))
                if errs:
                    st.error("; ".join(errs))
                else:
                    try:
                        gsheets.save_dqa_library(dqa.normalize_library(edited))
                        st.success("Saved.")
                    except RuntimeError as e:
                        st.error(f"Couldn't save: {e}")

# =====================================================================
with tab_form:
    if not is_admin:
        st.info("Only admins can download the Kobo form.")
    elif lib.empty:
        st.info("Import the DQA tool first (previous tab).")
    else:
        try:
            fac = gsheets.get_facilities()
        except RuntimeError:
            fac = pd.DataFrame()
        try:
            xls = dqa.build_xlsform(lib, fac)
        except ValueError as e:
            st.error(str(e))
        else:
            st.download_button("⬇️ Download the Kobo form (.xlsx)", xls, file_name="dqa_rdqa_form.xlsx", mime=XLSX, type="primary", key="dq_xls")
            st.markdown(
                "1. In Kobo, **New → Upload an XLSForm** and choose this file. **Deploy** it.\n"
                "2. Open the form's **Share** page and copy its **Online-Offline (multiple submission)** web-form link, so drafts can be saved. "
                "Use it as `form_url` if you want a link on the dashboard.\n"
                "3. Add to your Streamlit secrets: `[kobo.forms.RDQA]` with the form's `asset_uid` (the code in its Kobo address).\n"
                "4. After the field work click **Sync now** on the Activities Dashboard. The results appear on the Results tab; the action "
                "plan also goes to the Action follow-up tracker, and the recount vs reported values also feed the existing DQA records.")
            st.caption(f"The form has {len(lib[(lib.kind == 'system') & (lib.active != 'no')])} systems questions, "
                       f"{len(lib[(lib.kind == 'element') & (lib.active != 'no')])} data elements and the chart review. "
                       f"The deviation limit is ±{dqa.DEVIATION_LIMIT:.0f}% (change `DEVIATION_LIMIT` in dqa.py).")
