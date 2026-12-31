"""
ui.py - one look for the whole app.

Call ui.apply() once in app.py (right after st.set_page_config). It styles every page: larger readable text,
card-style numbers, clear tabs and buttons, a calmer sidebar, and phone-friendly spacing. No page has to change.

Optional helpers for new or edited pages:
    ui.page_header("Competency", "Who was assessed, how they scored, and who is due next", "🎓")
    ui.legend()          # the Green / Amber / Red / Blue key used across the app
    ui.badge("Overdue", "red")
"""
import streamlit as st

PRIMARY = "#0B5CAD"
INK = "#1B2733"
MUTED = "#5B6B7B"
LINE = "#D5DEE8"
SOFT = "#EEF3F9"
GOOD, WARN, BAD, INFO = "#1E8E3E", "#B7791F", "#C62828", "#1F5FA8"
BADGE = {"green": ("#E3F4E8", "#1E6B33"), "yellow": ("#FFF4CC", "#7A5B00"), "red": ("#FDE3E1", "#9B1C1C"),
         "blue": ("#DDEBF7", "#1F4E79"), "grey": ("#E8ECF0", "#44525F")}

_CSS = f"""
<style>
/* ---------- page frame ---------- */
html, body, [class*="st-"] {{ font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif; }}
.block-container {{ padding-top: 2.2rem; padding-bottom: 4rem; max-width: 1280px; }}
[data-testid="stMarkdownContainer"] p, [data-testid="stMarkdownContainer"] li {{ font-size: 1.02rem; line-height: 1.55; }}
[data-testid="stCaptionContainer"], .stCaption {{ color: {MUTED}; font-size: .92rem; }}

/* ---------- headings ---------- */
h1 {{ font-size: 2.05rem !important; font-weight: 800 !important; color: {INK}; letter-spacing: -.01em;
      padding-bottom: .55rem; margin-bottom: 1rem !important; border-bottom: 4px solid {PRIMARY};
      display: block; }}
h2 {{ font-size: 1.5rem !important; font-weight: 700 !important; color: {INK}; margin-top: 1.6rem !important; }}
h3 {{ font-size: 1.2rem !important; font-weight: 700 !important; color: {PRIMARY}; margin-top: 1.3rem !important; }}

/* ---------- sidebar: calm, with a clear current page ---------- */
[data-testid="stSidebar"] {{ background: {SOFT}; border-right: 1px solid {LINE}; }}
[data-testid="stSidebar"] [data-testid="stSidebarNav"] a, [data-testid="stSidebarNavLink"] {{
    font-size: 1.02rem; border-radius: 10px; padding: .5rem .75rem; margin: 2px 0; color: {INK}; }}
[data-testid="stSidebar"] [data-testid="stSidebarNav"] a:hover, [data-testid="stSidebarNavLink"]:hover {{ background: #DCE7F4; }}
[data-testid="stSidebarNavLink"][aria-current="page"], [data-testid="stSidebar"] a[aria-current="page"] {{
    background: {PRIMARY}; color: #fff !important; font-weight: 700; }}
[data-testid="stSidebarNavLink"][aria-current="page"] *, [data-testid="stSidebar"] a[aria-current="page"] * {{ color: #fff !important; }}
[data-testid="stSidebarNavSeparator"] {{ margin: .8rem 0 .2rem; }}
[data-testid="stSidebar"] [data-testid="stNavSectionHeader"], [data-testid="stSidebarNav"] header {{
    text-transform: uppercase; letter-spacing: .08em; font-size: .74rem; font-weight: 800; color: {MUTED}; }}

/* ---------- numbers shown as cards ---------- */
[data-testid="stMetric"] {{ background: #fff; border: 1px solid {LINE}; border-left: 6px solid {PRIMARY};
    border-radius: 12px; padding: .9rem 1.1rem; box-shadow: 0 1px 3px rgba(20,40,70,.07); }}
[data-testid="stMetricLabel"] p {{ color: {MUTED}; font-weight: 600; font-size: .92rem; }}
[data-testid="stMetricValue"] {{ font-weight: 800; color: {INK}; font-size: 2rem; }}

/* ---------- tabs: big, obvious ---------- */
[data-baseweb="tab-list"] {{ gap: .25rem; border-bottom: 2px solid {LINE}; flex-wrap: wrap; }}
button[data-baseweb="tab"] {{ height: auto; padding: .7rem 1.1rem; border-radius: 10px 10px 0 0; }}
button[data-baseweb="tab"] p {{ font-size: 1.02rem; font-weight: 600; color: {MUTED}; }}
button[data-baseweb="tab"][aria-selected="true"] {{ background: {SOFT}; }}
button[data-baseweb="tab"][aria-selected="true"] p {{ color: {PRIMARY}; font-weight: 800; }}
[data-baseweb="tab-highlight"] {{ background-color: {PRIMARY} !important; height: 4px !important; }}

/* ---------- buttons and inputs ---------- */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button, .stLinkButton > a {{
    min-height: 2.7rem; border-radius: 10px; font-weight: 700; font-size: 1rem; border: 1px solid {LINE}; }}
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"],
.stDownloadButton > button[kind="primary"] {{ background: {PRIMARY}; border-color: {PRIMARY}; color: #fff; box-shadow: 0 2px 6px rgba(11,92,173,.30); }}
.stButton > button:hover, .stDownloadButton > button:hover {{ border-color: {PRIMARY}; transform: translateY(-1px); }}
[data-baseweb="input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] {{ border-radius: 10px !important; }}
label p, [data-testid="stWidgetLabel"] p {{ font-weight: 600; color: {INK}; font-size: .98rem; }}

/* ---------- panels ---------- */
[data-testid="stExpander"] {{ border: 1px solid {LINE}; border-radius: 12px; background: #fff; }}
[data-testid="stExpander"] summary p {{ font-weight: 700; font-size: 1.02rem; }}
[data-testid="stForm"] {{ border: 1px solid {LINE}; border-radius: 12px; background: #FBFCFE; padding: 1.1rem; }}
[data-testid="stAlert"] {{ border-radius: 12px; font-size: 1.01rem; }}
[data-testid="stDataFrame"], [data-testid="stTable"] {{ border: 1px solid {LINE}; border-radius: 10px; overflow: hidden; }}
hr {{ margin: 1.4rem 0; border-color: {LINE}; }}

/* ---------- our own helpers ---------- */
.ui-head {{ margin: 0 0 1.1rem; }}
.ui-head .t {{ font-size: 2.05rem; font-weight: 800; color: {INK}; letter-spacing: -.01em; line-height: 1.15; }}
.ui-head .s {{ color: {MUTED}; font-size: 1.05rem; margin-top: .25rem; }}
.ui-head .bar {{ height: 4px; width: 100%; background: {PRIMARY}; border-radius: 4px; margin-top: .7rem; }}
.ui-badge {{ display: inline-block; padding: .12rem .65rem; border-radius: 999px; font-weight: 700; font-size: .88rem; }}
.ui-legend {{ display: flex; gap: .5rem; flex-wrap: wrap; margin: .2rem 0 1rem; }}

/* ---------- phones and small tablets ---------- */
@media (max-width: 768px) {{
  .block-container {{ padding: 1rem .8rem 3rem; }}
  h1, .ui-head .t {{ font-size: 1.55rem !important; }}
  button[data-baseweb="tab"] {{ padding: .55rem .7rem; }}
  [data-testid="stMetric"] {{ padding: .7rem .8rem; }}
}}
</style>
"""


def apply():
    """Inject the app-wide styling. Safe to call on every run."""
    st.markdown(_CSS, unsafe_allow_html=True)


def badge(text: str, colour: str = "grey") -> str:
    """HTML for a small coloured pill. Use inside st.markdown(..., unsafe_allow_html=True)."""
    bg, fg = BADGE.get(colour, BADGE["grey"])
    return f'<span class="ui-badge" style="background:{bg};color:{fg}">{text}</span>'


def legend(items=None):
    """The colour key used throughout the app."""
    items = items or [("Green", "green", "85% and above / done"), ("Amber", "yellow", "70-84% / partly done"),
                      ("Red", "red", "below 70% / not done / overdue"), ("Blue", "blue", "not yet due")]
    html = "".join(badge(f"{n}: {d}", c) for n, c, d in items)
    st.markdown(f'<div class="ui-legend">{html}</div>', unsafe_allow_html=True)


def page_header(title: str, subtitle: str = "", icon: str = ""):
    """A page title with a one-line plain-language purpose underneath."""
    sub = f'<div class="s">{subtitle}</div>' if subtitle else ""
    st.markdown(f'<div class="ui-head"><div class="t">{icon} {title}</div>{sub}<div class="bar"></div></div>',
                unsafe_allow_html=True)
