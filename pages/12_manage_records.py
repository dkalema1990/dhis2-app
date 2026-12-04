import pandas as pd
import streamlit as st

import auth
import gsheets
import storage

auth.require_login()
auth.require_role("admin")
auth.sidebar_user_badge()
user = st.session_state["user"]

st.title("🛠️ Edit visits and add evidence")
st.caption("Admin only. Correct what was captured in Kobo, or attach photos and documents to a visit or an RDQA "
           "assessment. Every change is written to the Google Sheet and listed in the *EditLog* tab.")

if not gsheets.is_configured():
    st.warning("Google Sheets isn't configured.")
    st.stop()

KINDS = {
    "Support supervision / mentorship visit": ("VisitTools", [t for t in gsheets.VISIT_TABS if t != "VisitTools"]),
    "RDQA assessment": ("DQAVisit", list(gsheets.DQA_TABS[1:]) + ["VisitActions"]),
}
KEYS = ("visit_ref", "facility", "visit_date")          # copied into every child row of a visit
LOCKED = {"_row", "kobo_id", "timestamp"}
# every kind of evidence accepts photos, PDFs and Word files (plus Excel/CSV lists)
ALLOWED = ["jpg", "jpeg", "png", "webp", "heic", "pdf", "doc", "docx", "xlsx", "xls", "csv"]


@st.cache_data(ttl=900, show_spinner=False, max_entries=40)
def _fetch(url: str):
    """Files in the private evidence repository are opened through the app's token."""
    return storage.fetch_file(url)


def _is_image(blob: bytes) -> bool:
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(blob)) as im:
            im.verify()
        return True
    except Exception:
        return False


def _pick(key_prefix):
    kind = st.radio("Record type", list(KINDS), horizontal=True, key=f"{key_prefix}_kind")
    main, children = KINDS[kind]
    try:
        df = gsheets.get_all(main)
    except RuntimeError as e:
        st.error(f"Couldn't load {main}: {e}")
        return None
    if df.empty:
        st.info("Nothing here yet. Records appear after a Kobo sync.")
        return None
    df = df.copy()
    df["_label"] = df.apply(lambda r: f"{str(r.get('visit_date', ''))[:10]} · {r.get('facility', '')} · {r.get('visit_ref', '')}", axis=1)
    df = df.sort_values("visit_date", ascending=False).reset_index(drop=True)
    i = st.selectbox("Visit", range(len(df)), format_func=lambda j: df.loc[j, "_label"], key=f"{key_prefix}_pick")
    return kind, main, children, df.loc[i]


def _diff(orig: pd.DataFrame, edited: pd.DataFrame, sheet: str):
    """Changed cells as [(sheet_row, column, new_value)]."""
    ups = []
    for idx in edited.index:
        if idx not in orig.index:
            continue
        for c in edited.columns:
            if c in LOCKED:
                continue
            a, b = str(orig.at[idx, c]), str(edited.at[idx, c])
            if a != b:
                ups.append((int(orig.at[idx, "_row"]), c, b, a))
    return ups


def _save(sheet, ups, kobo_id, ref, fac):
    gsheets.set_cells(sheet, [(r, c, v) for r, c, v, _ in ups])
    summary = "; ".join(f"row {r} {c}: '{old}' -> '{new}'" for r, c, new, old in ups)[:900]
    try:
        gsheets.append_record("EditLog", {"sheet": sheet, "kobo_id": kobo_id, "visit_ref": ref, "facility": fac,
                                          "edited_by": user.get("display_name", ""), "changes": summary})
    except RuntimeError:
        pass


tab_edit, tab_ev = st.tabs(["✏️ Edit records", "📎 Add evidence"])

# =====================================================================
with tab_edit:
    picked = _pick("ed")
    kid = str(picked[3].get("kobo_id", "")).strip() if picked else ""
    if picked and not kid:
        st.warning("This record has no Kobo ID (it was typed in by hand), so its related rows can't be found. "
                   "Edit it directly in the Google Sheet.")
    picked = picked if kid else None
    if picked:
        kind, main, children, row = picked
        st.caption("Edit the cells and click **Save** under each table. The score columns are stored values: changing an "
                   "answer does not recalculate them, so correct the score too if it should change. Kobo ID and timestamp are locked.")
        if st.button("🔄 Reload from the Sheet", key="ed_reload"):
            gsheets.get_all.clear()
            st.rerun()

        def editor(sheet, title, is_main=False):
            d = gsheets.get_all(sheet)
            if d.empty or "kobo_id" not in d.columns:
                return
            d = d[d["kobo_id"].astype(str).str.strip() == kid].copy()
            if d.empty:
                return
            d = d.fillna("").astype(str)
            d.index = range(len(d))
            with st.expander(f"{title} ({len(d)} row{'s' if len(d) != 1 else ''})", expanded=is_main):
                show = d.drop(columns=["_row"])
                ed = st.data_editor(show, key=f"ed_{sheet}_{kid}", use_container_width=True, hide_index=True,
                                    disabled=[c for c in show.columns if c in LOCKED], num_rows="fixed")
                ed = ed.fillna("").astype(str)
                ed.insert(0, "_row", d["_row"])
                ups = _diff(d, ed, sheet)
                if st.button(f"💾 Save changes to {title}", key=f"sv_{sheet}_{kid}", disabled=not ups, type="primary"):
                    try:
                        extra = []
                        if is_main:                                   # keep the visit's reference / facility / date the same everywhere
                            moved = {c: v for _, c, v, _o in ups if c in KEYS}
                            if moved:
                                for t in children:
                                    ct = gsheets.get_all(t)
                                    if ct.empty or "kobo_id" not in ct.columns:
                                        continue
                                    for _, cr in ct[ct["kobo_id"].astype(str).str.strip() == kid].iterrows():
                                        extra.append((t, int(cr["_row"]), moved))
                        _save(sheet, ups, kid, row.get("visit_ref", ""), row.get("facility", ""))
                        by_tab = {}
                        for t, r_, mv in extra:
                            by_tab.setdefault(t, []).extend((r_, c, v, "") for c, v in mv.items() if c in gsheets.SHEET_COLUMNS[t])
                        for t, u in by_tab.items():
                            gsheets.set_cells(t, [(r_, c, v) for r_, c, v, _ in u])
                        st.success(f"Saved {len(ups)} change(s)." + (f" Also updated {sum(len(u) for u in by_tab.values())} related cell(s)." if by_tab else ""))
                        st.rerun()
                    except RuntimeError as e:
                        st.error(str(e))

        editor(main, f"{'Visit' if main == 'VisitTools' else 'RDQA assessment'} details", is_main=True)
        for t in children:
            editor(t, t)
        ev = gsheets.get_all("VisitEvidence")
        st.caption("Evidence attached to this record is managed on the next tab.")

# =====================================================================
with tab_ev:
    picked2 = _pick("ev")
    if picked2 is None:
        st.stop()
    kind2, main2, _children2, row2 = picked2
    kid2 = str(row2.get("kobo_id", "")).strip()
    ref2, fac2, date2 = str(row2.get("visit_ref", "")), str(row2.get("facility", "")), str(row2.get("visit_date", ""))[:10]
    if not storage.is_configured():
        st.warning("File storage isn't set up, so files can't be uploaded. Add the `[storage]` section to your secrets "
                   "(GitHub or Google Shared Drive; the instructions are at the top of `storage.py`).")
    else:
        st.caption(f"Files are saved to {storage.describe()}, under {('VISIT' if main2 == 'VisitTools' else 'RDQA')} / {fac2} / {date2}.")
        c1, c2 = st.columns(2)
        ekind = c1.selectbox("What is it?", ["Photo", "Attendance list", "Corrective Action Plan (CAP)", "Mentorship report", "Supporting document", "Other"], key="ev_type")
        desc = c2.text_input("Description (optional)", key="ev_desc")
        files = st.file_uploader("Choose files", accept_multiple_files=True, key="ev_files",
                                 type=ALLOWED)
        if st.button("⬆️ Upload and attach", type="primary", disabled=not files, key="ev_go"):
            ok, bad = 0, []
            with st.spinner("Uploading..."):
                for f in files:
                    try:
                        data = f.getvalue()
                        storage.check_file(f.name, len(data), ALLOWED)
                        name = f.name
                        data, name = storage.prepare_image(data, name)        # shrinks jpg/png photos; other files unchanged
                        link = storage.save_file(data, name, ["VISIT" if main2 == "VisitTools" else "RDQA", fac2, date2])
                        gsheets.append_record("VisitEvidence", {"visit_ref": ref2, "facility": fac2, "visit_date": date2,
                                                                "activity": "Visit" if main2 == "VisitTools" else "RDQA",
                                                                "kind": ekind, "description": desc, "link": link,
                                                                "uploaded_by": user.get("display_name", ""), "kobo_id": kid2})
                        ok += 1
                    except (ValueError, RuntimeError) as e:
                        bad.append(f"{f.name}: {e}")
            if ok:
                st.success(f"Attached {ok} file(s).")
            for b in bad:
                st.error(b)
            if ok and not bad:
                st.rerun()

    evd = gsheets.get_all("VisitEvidence")
    st.markdown("**Evidence already attached to this record**")
    if evd.empty or "kobo_id" not in evd.columns:
        st.caption("Nothing attached yet.")
    else:
        mine = evd[(evd["kobo_id"].astype(str) == kid2) | ((evd["visit_ref"].astype(str) == ref2) & (evd["facility"].astype(str) == fac2))]
        if mine.empty:
            st.caption("Nothing attached yet.")
        else:
            st.dataframe(mine[["kind", "description", "link", "uploaded_by", "timestamp"]], use_container_width=True, hide_index=True,
                         column_config={"link": st.column_config.LinkColumn("Link")})
            st.caption("Links to a private GitHub repository open only for people with access to it.")
            lab = {int(r["_row"]): f"{r['kind']} · {r['description'] or str(r['link'])[-40:]} · {str(r['timestamp'])[:10]}" for _, r in mine.iterrows()}
            st.markdown("**Open an attachment**")
            sel = st.selectbox("Attachment", list(lab), format_func=lambda k: lab[k], key="ev_open_pick")
            link = str(mine[mine["_row"] == sel].iloc[0]["link"])
            if st.button("👁️ Open here", key="ev_open"):
                try:
                    blob, mime = _fetch(link)
                    fname = link.rsplit("/", 1)[-1] or "evidence"
                    if mime.startswith("image/") and _is_image(blob):
                        st.image(blob, caption=fname)
                    else:
                        st.info("This type of file can't be shown on the page. Download it to open it.")
                    st.download_button("⬇️ Download " + fname, blob, file_name=fname, mime=mime, key="ev_dl_open")
                except RuntimeError as e:
                    st.error(f"Couldn't open it here: {e}")
                    st.markdown(f"You can try the direct link: {link}")
            with st.expander("Remove an attachment (the file itself stays in storage)"):
                pick = st.selectbox("Attachment", list(lab), format_func=lambda k: lab[k], key="ev_del_pick")
                if st.button("🗑️ Remove from this record", key="ev_del"):
                    try:
                        gsheets.delete_record("VisitEvidence", pick)
                        st.rerun()
                    except RuntimeError as e:
                        st.error(str(e))