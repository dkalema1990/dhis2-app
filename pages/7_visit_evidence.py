import io

import pandas as pd
import streamlit as st

import auth
import gsheets
import kobo
import storage

auth.require_login()
auth.sidebar_user_badge()

st.title("📍 Visit evidence")
st.caption("Where DQAs, support supervision visits and learning visits took place, with the photos and "
           "attendance lists attached to each.")

if not gsheets.is_configured():
    st.warning("Google Sheets isn't configured, so there's nothing to show yet.")
    st.stop()

LABELS = {"DQA": "DQA", "SSM": "Support Supervision", "LV": "Learning Visit"}


@st.cache_data(ttl=900, show_spinner=False, max_entries=60)
def _fetch_private_file(url: str):
    """Files that need a token to open (Kobo attachments, files in the GitHub evidence repository)."""
    if kobo.is_kobo_link(url):
        return kobo.fetch_attachment(url)
    return storage.fetch_file(url)


def _needs_fetch(url: str):
    """Source label if this link can only be opened through the app, else None."""
    if kobo.is_kobo_link(url):
        return "Kobo"
    if storage.is_github_link(url):
        return "GitHub"
    return None


def _is_previewable_image(blob: bytes) -> bool:
    """True only if the bytes really are an image the browser can show (iPhone HEIC photos and
    damaged files are not, and would appear as a broken picture)."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(blob)) as im:
            im.verify()
        return True
    except Exception:
        return False


def _preview(blob: bytes, url: str) -> bool:
    """Show a file on the page where the browser can't open it by itself. True if something was shown."""
    ext = url.rsplit(".", 1)[-1].lower().split("?")[0] if "." in url else ""
    try:
        if ext in ("jpg", "jpeg", "png", "webp", "gif"):
            if _is_previewable_image(blob):
                st.image(blob, use_container_width=True)
                return True
            st.caption("This image can't be previewed here (for example an iPhone HEIC photo). Download it instead.")
            return False
        if ext == "pdf":
            if hasattr(st, "pdf"):
                st.pdf(blob, height=600)
                return True
            st.caption("To view PDFs on the page, add `streamlit[pdf]` to requirements.txt. Download it for now.")
            return False
        if ext == "docx":
            import docx
            d = docx.Document(io.BytesIO(blob))
            with st.container(height=500, border=True):
                for para in d.paragraphs:
                    if para.text.strip():
                        st.markdown(("### " if para.style.name.lower().startswith("heading") else "") + para.text)
                for t in d.tables:
                    st.dataframe(pd.DataFrame([[c.text for c in r.cells] for r in t.rows]), hide_index=True,
                                 use_container_width=True)
            st.caption("Text preview. Download the file to see the exact layout.")
            return True
        if ext in ("xlsx", "xls", "csv"):
            df = pd.read_csv(io.BytesIO(blob)) if ext == "csv" else pd.read_excel(io.BytesIO(blob))
            st.dataframe(df.head(200), use_container_width=True, hide_index=True)
            return True
        if ext == "doc":
            st.caption("Old .doc files can't be previewed. Download it to open it.")
    except Exception as e:
        st.caption(f"Couldn't preview this file ({e}). Download it instead.")
    return False


def _links(cell) -> list:
    return [u.strip() for u in str(cell or "").split("|") if u.strip()]


def _load() -> pd.DataFrame:
    frames = []
    for key, label in LABELS.items():
        df = gsheets.get_all(key)
        if df.empty:
            continue
        df = df.copy()
        for c in gsheets.EVIDENCE_COLUMNS + ["facility", "timestamp", "submitted_by"]:
            if c not in df.columns:
                df[c] = ""
        df["activity"] = label
        df["date"] = df["timestamp"].astype(str).str[:10]
        df["lat"] = pd.to_numeric(df["latitude"], errors="coerce")
        df["lon"] = pd.to_numeric(df["longitude"], errors="coerce")
        df["n_photos"] = df["photo_links"].map(lambda v: len(_links(v)))
        df["n_attendance"] = df["attendance_links"].map(lambda v: len(_links(v)))
        for c in ("cap_links", "report_links", "other_links"):
            df[c] = ""
        frames.append(df[["activity", "facility", "date", "submitted_by", "lat", "lon", "gps_accuracy_m",
                          "photo_links", "attendance_links", "cap_links", "report_links", "other_links",
                          "n_photos", "n_attendance"]])
    # Visits and RDQA assessments captured in Kobo, plus the files an admin attached from "Edit & evidence".
    # Both appear on ONE row per visit, so everything about a visit is in one place.
    def _g(name):
        try:
            d = gsheets.get_all(name)
        except RuntimeError:
            return pd.DataFrame()
        return d.copy().fillna("") if not d.empty else d

    EMPTY = {"photo_links": [], "attendance_links": [], "cap_links": [], "report_links": [], "other_links": []}
    base = {}                                   # (label, kobo_id) -> row
    extra_rows = []

    def _add(label, r, att):
        lat = lon = float("nan"); acc = ""
        loc = str(r.get("location", "")).split()
        if len(loc) >= 2:
            try:
                lat, lon = float(loc[0]), float(loc[1]); acc = loc[3] if len(loc) > 3 else ""
            except ValueError:
                pass
        row = {"activity": label, "facility": r.get("facility", ""), "date": str(r.get("visit_date", ""))[:10],
               "submitted_by": r.get("assessor", "") or r.get("lead_mentor", ""), "lat": lat, "lon": lon,
               "gps_accuracy_m": acc, "visit_ref": str(r.get("visit_ref", "")),
               **{k: list(v) for k, v in EMPTY.items()}}
        row["attendance_links"] = _links(att)
        base[(label, str(r.get("kobo_id", "")).strip())] = row

    for name, label in (("VisitTools", "Visit (support supervision)"), ("DQAVisit", "RDQA")):
        d = _g(name)
        for _, r in d.iterrows() if not d.empty else []:
            _add(label, r, r.get("attendance_upload_links", ""))

    ev = _g("VisitEvidence")
    KIND = {"Photo": "photo_links", "Attendance list": "attendance_links",
            "Corrective Action Plan (CAP)": "cap_links", "Mentorship report": "report_links"}
    if not ev.empty:
        for c in ("activity", "visit_ref", "facility", "visit_date", "kind", "link", "uploaded_by", "kobo_id"):
            if c not in ev.columns:
                ev[c] = ""
        for _, e in ev.iterrows():
            label = "RDQA" if e["activity"] == "RDQA" else "Visit (support supervision)"
            key = (label, str(e["kobo_id"]).strip())
            if key not in base:
                _add(label, {"facility": e["facility"], "visit_date": e["visit_date"], "kobo_id": e["kobo_id"],
                             "visit_ref": e["visit_ref"], "assessor": e["uploaded_by"]}, "")
                if not key[1]:                                   # no Kobo ID: group by visit reference instead
                    key = (label, f"{e['visit_ref']}|{e['facility']}|{e['visit_date']}")
                    base[key] = base.pop((label, ""))
            if str(e["link"]).strip():
                base[key][KIND.get(e["kind"], "other_links")].append(str(e["link"]).strip())
    for row in base.values():
        if not any(row[k] for k in EMPTY) and row["activity"].startswith("Visit"):
            pass                                  # visits with nothing attached still appear (shows "None attached")
        row["n_photos"], row["n_attendance"] = len(row["photo_links"]), len(row["attendance_links"])
        for k in EMPTY:
            row[k] = "|".join(row[k])
        extra_rows.append(row)
    if extra_rows:
        frames.append(pd.DataFrame(extra_rows).drop(columns=["visit_ref"]))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


try:
    data = _load()
except RuntimeError as e:
    st.error(f"Couldn't load the activities: {e}")
    st.stop()

if st.button("🔄 Refresh", key="ev_refresh"):
    gsheets.get_all.clear()
    st.rerun()

if data.empty:
    st.info("No activities recorded yet.")
    st.stop()

f1, f2 = st.columns(2)
act_sel = f1.multiselect("Activity type", sorted(data["activity"].unique()))
fac_sel = f2.multiselect("Facility", sorted(data["facility"].astype(str).unique()))
d = data
if act_sel:
    d = d[d["activity"].isin(act_sel)]
if fac_sel:
    d = d[d["facility"].isin(fac_sel)]

total = len(d)
k1, k2, k3, k4 = st.columns(4)
k1.metric("Activities", total)
pct = lambda n: f"{n} ({n / total * 100:.0f}%)" if total else "0"
k2.metric("With a location", pct(int(d["lat"].notna().sum())))
k3.metric("With photos", pct(int((d["n_photos"] > 0).sum())))
k4.metric("With attendance list", pct(int((d["n_attendance"] > 0).sum())))

st.subheader("Map")
located = d.dropna(subset=["lat", "lon"])
if located.empty:
    st.info("No activity in this selection has a location yet.")
else:
    st.map(located.rename(columns={"lat": "latitude", "lon": "longitude"})[["latitude", "longitude"]], zoom=None)
    st.caption(f"{len(located)} activity location(s) shown.")

st.subheader("Evidence coverage by facility")
cov = (d.assign(has_location=d["lat"].notna(), has_photos=d["n_photos"] > 0, has_attendance=d["n_attendance"] > 0)
         .groupby("facility").agg(activities=("activity", "size"), with_location=("has_location", "sum"),
                                  with_photos=("has_photos", "sum"), with_attendance=("has_attendance", "sum"))
         .reset_index().sort_values("activities", ascending=False))
st.dataframe(cov, hide_index=True, use_container_width=True)

st.subheader("Look at one activity")
d = d.sort_values("date", ascending=False).reset_index(drop=True)
labels = [f"{r.date} · {r.activity} · {r.facility} · {r.submitted_by}" for r in d.itertuples()]
pick = st.selectbox("Activity", range(len(d)), format_func=lambda i: labels[i], key="ev_pick")
row = d.iloc[pick]

c1, c2 = st.columns([1, 2])
with c1:
    st.markdown(f"**{row['activity']}** at **{row['facility']}**  \n{row['date']} · {row['submitted_by']}")
    if pd.notna(row["lat"]):
        acc = row["gps_accuracy_m"]
        st.markdown(f"📍 {row['lat']:.5f}, {row['lon']:.5f}" + (f" (±{acc} m)" if str(acc).strip() else ""))
    else:
        st.caption("No location recorded.")
with c2:
    if pd.notna(row["lat"]):
        st.map(pd.DataFrame({"latitude": [row["lat"]], "longitude": [row["lon"]]}), zoom=15, height=200)

for title, cell in (("Attendance lists", row["attendance_links"]),
                    ("Corrective Action Plans (CAP)", row["cap_links"]),
                    ("Mentorship reports", row["report_links"]),
                    ("Other documents", row["other_links"]),
                    ("Photos", row["photo_links"])):
    links = _links(cell)
    if not links and title in ("Corrective Action Plans (CAP)", "Mentorship reports", "Other documents"):
        if title != "Other documents":
            st.markdown(f"**{title}** (0)")
            st.caption("None attached.")
        continue                      # "Other documents" is only shown when something is there
    st.markdown(f"**{title}** ({len(links)})")
    if not links:
        st.caption("None attached.")
        continue
    for i, url in enumerate(links, 1):
        source = _needs_fetch(url)
        if source:
            # These files need a token, so the app fetches them on your behalf
            if st.button(f"Show file {i} of {title.lower()} (from {source})", key=f"ev_{title}_{i}_{pick}"):
                try:
                    blob, ctype = _fetch_private_file(url)
                    _preview(blob, url)
                    st.download_button(f"Download file {i}", blob, file_name=url.rsplit("/", 1)[-1] or f"file_{i}",
                                       key=f"evd_{title}_{i}_{pick}")
                except RuntimeError as e:
                    st.error(str(e))
        else:
            st.link_button(f"Open file {i} of {title.lower()} ↗", url)

st.download_button("⬇️ Download this list (CSV)",
                   d.drop(columns=["lat", "lon"]).to_csv(index=False).encode("utf-8"),
                   "visit_evidence.csv", "text/csv")


# ---------------------------------------------------------------------
# File storage check (admin) — see exactly why uploads from the forms do or don't work
# ---------------------------------------------------------------------
if st.session_state["user"]["role"] == "admin":
    with st.expander("🔧 File storage check (admin)"):
        if storage.is_configured():
            st.success(f"File storage is set up: {storage.describe()}.")
        else:
            st.warning("File storage isn't set up, so the forms can't attach photos or attendance lists.")
            for p in storage.problems():
                st.markdown(f"- {p}")
            st.caption("Setup steps are at the top of `storage.py`.")
        if st.button("Send a test file", key="ev_storage_test", disabled=not storage.is_configured()):
            try:
                with st.spinner("Saving a test file..."):
                    link = storage.test_upload()
                st.success("Test file saved — attachments will work.")
                st.markdown(f"[Open the test file]({link})")
            except RuntimeError as e:
                st.error(str(e))