"""Show an attachment (photo, PDF, Word, Excel/CSV) on a Streamlit page. Files in the private evidence
repository are fetched with the app's token."""
import io

import pandas as pd
import streamlit as st

import storage


@st.cache_data(ttl=900, show_spinner=False, max_entries=40)
def fetch(url: str) -> bytes:
    return storage.fetch_file(url)[0]


def show(blob: bytes, name: str, key: str = "pv") -> None:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        if ext in ("jpg", "jpeg", "png", "webp", "gif"):
            st.image(blob, use_container_width=True)
        elif ext == "pdf":
            if hasattr(st, "pdf"):
                st.pdf(blob, height=600)
            else:
                st.caption("Add `streamlit[pdf]` to requirements.txt to view PDFs on the page.")
        elif ext == "docx":
            import docx
            d = docx.Document(io.BytesIO(blob))
            with st.container(height=450, border=True):
                for p in d.paragraphs:
                    if p.text.strip():
                        st.markdown(("### " if p.style.name.lower().startswith("heading") else "") + p.text)
                for t in d.tables:
                    st.dataframe(pd.DataFrame([[c.text for c in r.cells] for r in t.rows]), hide_index=True, use_container_width=True)
        elif ext in ("xlsx", "xls", "csv"):
            df = pd.read_csv(io.BytesIO(blob)) if ext == "csv" else pd.read_excel(io.BytesIO(blob))
            st.dataframe(df.head(200), use_container_width=True, hide_index=True)
        else:
            st.caption("This file type can't be previewed. Download it to open it.")
    except Exception as e:
        st.caption(f"Couldn't preview this file ({e}). Download it instead.")
    st.download_button("⬇️ Download " + name, blob, file_name=name, key=f"{key}_dl")


def viewer(evidence: pd.DataFrame, key: str) -> None:
    """A picker + preview for the rows of rep['evidence'] (kind, description, link)."""
    labels = [f"{r.kind} · {r.description or str(r.link).rsplit('/', 1)[-1]}" for r in evidence.itertuples()]
    i = st.selectbox("View an attachment", range(len(labels)), format_func=lambda j: labels[j], key=f"{key}_pick")
    url = str(evidence.iloc[i]["link"])
    if st.button("👁️ View", key=f"{key}_go"):
        try:
            show(fetch(url), url.rsplit("/", 1)[-1] or "file", key)
        except RuntimeError as e:
            st.error(f"Couldn't open it here: {e}")
