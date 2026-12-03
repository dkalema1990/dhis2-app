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
    import dqa_view
    dqa_view.render("dq")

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