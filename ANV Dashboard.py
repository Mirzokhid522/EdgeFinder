import hide_te
import one_chrome
import base64
import io

import streamlit as st

_LOGO_B64 = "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"


def _brand_image(tile=False):
  """The fox logo: transparent for the sidebar (tile=False), on a dark rounded square for the browser tab (tile=True)."""
  try:
    from PIL import Image, ImageDraw
    logo = Image.open(io.BytesIO(base64.b64decode(_LOGO_B64))).convert("RGBA")
    if not tile:
      return logo
    S = 256
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=(28, 27, 30, 255))
    logo = logo.copy()
    logo.thumbnail((int(S * 0.78), int(S * 0.78)), Image.LANCZOS)
    img.paste(logo, ((S - logo.width) // 2, (S - logo.height) // 2), logo)
    return img
  except Exception as e:
    st.session_state["logo_error"] = f"{type(e).__name__}: {e}"
    return None


st.set_page_config(
    page_title="Forex Fundamentals Hub",
    page_icon=_brand_image(tile=True) or "📈",
    layout="wide",
    initial_sidebar_state="expanded"
)

# the fox at the top of the sidebar; the tile shows when the sidebar is collapsed
_logo = _brand_image()
if _logo is not None:
  st.logo(_logo, size="large", icon_image=_brand_image(tile=True))
elif st.session_state.get("logo_error"):
  st.sidebar.caption("Logo not loaded: " + st.session_state["logo_error"])

# --- Menu structure used by both the styling and the collapsible menu script below -------------------------------
_GROUPS = ["Macroeconomics", "Economic Data", "Institutions", "2 Year Bond Yield"]
_COLLAPSIBLE = [
    {"parent": "economic-growth-data", "heading": True, "kids": ["real-gdp-growth", "manufacturing-pmi", "services-pmi", "consumer-confidence", "retail-sales", "core-retail-sales", "retail-sales-mom", "core-retail-sales-mom"]},
    {"parent": "inflation-data", "heading": True, "kids": ["cpi-yoy", "core-cpi-yoy", "ppi-yoy", "pce-yoy", "core-pce-yoy", "cpi-mom", "core-cpi-mom", "pce-mom", "core-pce-mom"]},
    {"parent": "cross-country-inflation", "heading": True, "kids": ["cc-cpi", "cc-core-cpi", "cc-ppi", "cc-gdp-qoq", "cc-unemployment", "cc-retail-sales", "cc-interest-rate"]},
    {"parent": "labor-market-data", "heading": True, "kids": ["unemployment-rate", "wage-growth", "employment-change", "initial-unemployment-claims", "nonfarm-payrolls", "adp-nonfarm-employment", "jolts"]},
    {"parent": "interest-rate-data", "heading": True, "kids": ["policy-rate"]},
    {"parent": "institutional-cot", "heading": True, "kids": ["cot-data-history", "cot-net-positioning", "cot-percentile-rank", "cot-legacy-net-positions", "cot-tff-net-positions"]},
    {"parent": "retail-sentiment", "heading": True, "kids": ["retail-position", "retail-data-history"]},
]
# every sub-page of a group gets the same indented look, so the list is built from the menu structure above
_SUB = ",\n    ".join(f'[data-testid="stSidebarNavLink"][href$="/{k}"]' for g in _COLLAPSIBLE for k in g["kids"])

_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
:root {
    --bg: #101010;  --panel: #101010;  --card: #101010;  --line: #2b2b2e;
    --text: #ececf0;  --muted: #8b8f98;  --accent: #a86bf5;  --accent-soft: #2a0752;
}
html, body, .stApp, .stApp button, .stApp input, .stApp textarea, .stApp select {
    font-family: Inter, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}
.stApp { background-color: var(--bg); color: var(--text); }
[data-testid="stHeader"] { background: transparent; }
[data-testid="stAppDeployButton"], [data-testid="stMainMenu"], [data-testid="stDecoration"] { display: none !important; }
.block-container { padding-top: 1.2rem !important; padding-bottom: 1rem !important; }

h1 { font-size: 1.6rem !important; font-weight: 650 !important; color: #fff !important; letter-spacing: -0.02em; }
h2, h3 { color: #fff !important; font-weight: 600 !important; letter-spacing: -0.01em; }

/* thin, quiet scrollbars everywhere */
* { scrollbar-width: thin; scrollbar-color: #33353b transparent; }
::-webkit-scrollbar { width: 9px; height: 9px; }
::-webkit-scrollbar-thumb { background: #33353b; border-radius: 6px; border: 2px solid transparent; background-clip: content-box; }
::-webkit-scrollbar-track, ::-webkit-scrollbar-corner { background: transparent; }

/* ---------- Sidebar ---------- */
[data-testid="stSidebar"] { background-color: #101010; border-right: 1px solid var(--line); }
[data-testid="stSidebar"] > div:first-child { background-color: #101010; }
[data-testid="stSidebarHeader"] { padding: 14px 16px !important; margin-bottom: 8px; border-bottom: 1px solid var(--line); }
[data-testid="stSidebarHeader"] img, [data-testid="stSidebarHeader"] [data-testid="stLogo"] { height: 2.6rem !important; width: auto !important; }

/* menu rows */
[data-testid="stSidebarNav"] a, [data-testid="stSidebarNavLink"] {
    color: #e4e5e9 !important;
    border-radius: 4px !important;
    padding: 0.5rem 0.9rem !important;
    margin: 1px 10px !important;
    border: 1px solid transparent !important;
    font-size: 14px !important;
    font-weight: 400 !important;
    line-height: 1.35 !important;
    gap: 0.7rem !important;
    transition: background-color .15s ease, color .15s ease;
}
[data-testid="stSidebarNav"] a:hover, [data-testid="stSidebarNavLink"]:hover {
    background-color: rgba(255, 255, 255, 0.05) !important;
    color: #fff !important;
}
[data-testid="stSidebarNav"] a span, [data-testid="stSidebarNavLink"] span { color: inherit !important; }
[data-testid="stSidebarNav"] span[data-testid="stIcon"], [data-testid="stSidebarNav"] svg, [data-testid="stSidebarNavLink"] svg {
    fill: currentColor !important; color: currentColor !important;
}
/* the open page: soft tint, accent bar on the left */
[data-testid="stSidebarNav"] a[aria-current="page"], [data-testid="stSidebarNavLink"][aria-current="page"] {
    background-color: var(--accent-soft) !important;
    color: #fff !important;
    font-weight: 500 !important;
}

/* group titles: small muted capitals (the dividers are added by the script at the bottom of this file) */
[data-testid="stNavSectionHeader"], [data-testid="stSidebarNav"] header, [data-testid="stSidebarNav"] [data-testid="stHeader"],
[data-testid="stNavSectionHeader"] *, [data-testid="stSidebarNav"] header * {
    color: #7d818b !important;
    font-family: Inter, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif !important;
    font-style: normal !important;
    font-size: 13px !important;
    font-weight: 400 !important;
    letter-spacing: .03em !important;
    text-transform: uppercase !important;
}
[data-testid="stNavSectionHeader"], [data-testid="stSidebarNav"] header {
    padding: 22px 16px 6px 16px !important;
    margin: 8px 8px 0 8px !important;
}
[data-testid="stNavSectionHeader"]:empty { display: none !important; }
[data-testid="stNavSectionHeader"] [data-testid="stIconMaterial"], [data-testid="stSidebarNav"] header [data-testid="stIconMaterial"] { display: none !important; }

/* sub-pages: indented under their parent with a thin guide line */
__SUB__ {
    margin-left: 30px !important;
    padding-top: 0.36rem !important;
    padding-bottom: 0.36rem !important;
    font-size: 13px !important;
    font-weight: 400 !important;
    border-left: 1px solid #2a2a30 !important;
    border-radius: 0 4px 4px 0 !important;
}
__SUB_ACTIVE__ { border-left-color: var(--accent) !important; box-shadow: none !important; }

/* ---------- Collapse to an icon-only rail (button at the bottom of the panel) ---------- */
[data-testid="stSidebarCollapseButton"], [data-testid="stSidebarCollapsedControl"] { display: none !important; }
[data-testid="stSidebar"] { transition: width .2s ease, min-width .2s ease; }
[data-testid="stSidebarContent"] { height: calc(100% - 56px) !important; }
.nav-toggle { position: absolute; bottom: 14px; left: 50%; transform: translateX(-50%); z-index: 10; background: #1f1f22;
    color: #cfd2d8; border: 1px solid #2a2a2e; border-radius: 4px; padding: 5px 14px; font-size: 13px; line-height: 1;
    cursor: pointer; white-space: nowrap; }
.nav-toggle:hover { background: #2a2a2e; color: #fff; }
[data-testid="stSidebar"].nav-rail { width: 76px !important; min-width: 76px !important; max-width: 76px !important; }
.nav-rail [data-testid="stSidebarHeader"] { padding: 18px 0 8px 0 !important; justify-content: center !important; }
.nav-rail [data-testid="stSidebarHeader"] img, .nav-rail [data-testid="stSidebarHeader"] [data-testid="stLogo"] { height: 2.4rem !important; }
.nav-rail [data-testid="stSidebarNavLink"] { display: flex !important; box-sizing: border-box !important;
    width: 40px !important; min-width: 40px !important; max-width: 40px !important;
    height: 40px !important; min-height: 40px !important; max-height: 40px !important; margin: 4px auto !important;
    padding: 0 !important; gap: 0 !important; justify-content: center; align-items: center; border-radius: 4px !important; }
.nav-rail [data-testid="stSidebarNavLink"], .nav-rail [data-testid="stSidebarNavLink"][aria-current="page"] {
    border: 0 !important; outline: 0 !important; box-shadow: none !important; background: transparent !important; }
.nav-rail [data-testid="stNavSectionHeader"], .nav-rail [data-testid="stSidebarNav"] header { height: 0 !important; padding: 0 !important;
    margin: 12px 16px !important; border-top: 1px solid #2a2a2e !important; overflow: hidden; }
.nav-rail [data-testid="stNavSectionHeader"] *, .nav-rail [data-testid="stSidebarNav"] header * { display: none !important; }
.nav-rail .nav-label, .nav-rail .nav-chev, .nav-rail .nav-noicon { display: none !important; }

/* ---------- Content widgets ---------- */
.stButton > button, .stDownloadButton > button {
    background: #101010; color: var(--text); border: 1px solid #2a2a30; border-radius: 4px; font-weight: 500;
    transition: border-color .15s ease, background-color .15s ease;
}
.stButton > button:hover, .stDownloadButton > button:hover { border-color: var(--accent); color: #fff; background: #1c1c20; }
[data-baseweb="select"] > div, [data-baseweb="input"], .stTextInput input, .stNumberInput input, .stDateInput input {
    background-color: #101010 !important; border-color: #2a2a30 !important; border-radius: 4px !important;
}
[data-testid="stMetric"] { background: var(--card); border: 1px solid var(--line); border-radius: 4px; padding: 14px 16px; }
[data-testid="stMetricLabel"] { color: var(--muted); }
[data-testid="stDataFrame"], [data-testid="stTable"] { border: 1px solid var(--line); border-radius: 4px; overflow: hidden; }
[data-testid="stAlert"] { border-radius: 4px; }
[data-testid="stExpander"] { border: 1px solid var(--line); border-radius: 4px; background: var(--card); }
.stTabs [data-baseweb="tab-list"] { gap: 6px; border-bottom: 1px solid var(--line); }
.stTabs [data-baseweb="tab"] { color: var(--muted); border-radius: 8px 8px 0 0; }
.stTabs [aria-selected="true"] { color: #fff; }
.stTabs [data-baseweb="tab-highlight"] { background-color: var(--accent); }
hr { border-color: var(--line) !important; }

[data-testid="stElementContainer"][height="0px"]:has(iframe) { display: none !important; }
/* ================= Sidebar: Render layout ================= */
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono&display=swap');
[data-testid="stSidebar"]:not(.nav-rail) { width: 298px !important; min-width: 298px !important; max-width: 298px !important; }
[data-testid="stSidebar"] { background: #101010 !important; }
[data-testid="stSidebarContent"] { padding: 0 !important; }
[data-testid="stSidebarHeader"] { margin: 0 0 12px 0 !important; padding: 0 !important; height: 62px !important; width: 100% !important;
    justify-content: flex-start !important; align-items: stretch !important; border-bottom: 1px solid #3a3a3d; }
/* logo cell, then a divider, then the app name (like "My Workspace") */
[data-testid="stSidebarHeader"] > div:first-child { width: 60px !important; flex: none !important; display: flex; align-items: center;
    justify-content: center; border-right: 1px solid #3a3a3d; }
[data-testid="stSidebarHeader"] > div:first-child > * { display: flex; justify-content: center; }
[data-testid="stSidebarHeader"] img, [data-testid="stSidebarHeader"] [data-testid="stLogo"] { height: 30px !important; margin: 0 !important; }
.nav-brand { display: flex; align-items: center; gap: 10px; padding-left: 16px; font-size: 16px; color: #e4e4e7; white-space: nowrap; }
.nav-brand i { width: 26px; height: 26px; border-radius: 50%; background: #c6ecff; color: #0b3b57; font: 600 12px/26px Inter, sans-serif; text-align: center; }
.nav-rail [data-testid="stSidebarHeader"] > div:first-child { border-right: 0; width: 100% !important; }
.nav-rail .nav-brand { display: none; }
.nav-rail [data-testid="stSidebarNavLinkContainer"] { display: flex; justify-content: center; }
.nav-rail [data-testid="stSidebarNavLink"] > span:not(:first-child) { display: none !important; }
[data-testid="stSidebarNavLink"] .nav-chev { padding: 0 !important; }

[data-testid="stSidebarNav"], [data-testid="stSidebarNavItems"] { padding: 0 !important; margin: 0 !important; max-height: none !important; }
[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stSidebarNavLink"] { margin: 0 11px !important; padding: 0 11px !important;
    height: 36px !important; min-height: 36px !important; gap: 10px !important; border: 0 !important; border-radius: 0 !important; }
[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stSidebarNavLink"] p { font-size: 16px !important; font-weight: 400 !important; color: inherit !important; }
[data-testid="stSidebarNavLink"], [data-testid="stSidebarNavLink"] [data-testid="stIconMaterial"] { color: #d4d4d8 !important; }
[data-testid="stSidebarNavLink"][aria-current="page"], [data-testid="stSidebarNavLink"][aria-current="page"] [data-testid="stIconMaterial"] { color: #fff !important; }
[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stSidebarNavLink"][aria-current="page"] { background: #2a0050 !important; }
/* sub-pages sit under the parent's text */
__SUBSEL__ { padding-left: 37px !important; height: 32px !important; min-height: 32px !important; border-left: 0 !important; }
__SUBSEL_P__ { font-size: 14px !important; }

/* section titles: spaced monospace capitals */
[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stNavSectionHeader"] { margin: 0 !important; padding: 12px 22px 8px 22px !important;
    height: auto !important; min-height: 0 !important; }
[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stNavSectionHeader"] p { font-family: "IBM Plex Mono", ui-monospace, Consolas, monospace !important;
    font-size: 13px !important; letter-spacing: .07em !important; color: #8e8e93 !important; }
[data-testid="stSidebarContent"] { scrollbar-width: auto; scrollbar-color: #4a4a4e transparent; }

/* footer with the Collapse row */
.nav-toggle { left: 0; right: 0; bottom: 0; transform: none; height: 55px; display: flex; align-items: center; gap: 10px; padding: 0 22px;
    background: #101010; border: 0; border-top: 1px solid #3a3a3d; border-radius: 0; font-size: 14px; color: #c4c4c8; }
.nav-toggle:hover { background: #1c1c1f; }
.nav-rail .nav-toggle { justify-content: center; padding: 0; }
.nav-rail .nav-toggle span { display: none; }
</style>
"""
_SUB_ACTIVE = ",\n".join(f'[data-testid="stSidebarNavLink"][href$="/{k}"][aria-current="page"]' for g in _COLLAPSIBLE for k in g["kids"])
_SIDE = '[data-testid="stSidebar"]:not(.nav-rail) [data-testid="stSidebarNavLink"][href$="/'
_CSS = _CSS.replace("__SUBSEL_P__", ", ".join(f'{_SIDE}{k}"] p' for g in _COLLAPSIBLE for k in g["kids"]))
_CSS = _CSS.replace("__SUBSEL__", ", ".join(f'{_SIDE}{k}"]' for g in _COLLAPSIBLE for k in g["kids"]))
st.markdown(_CSS.replace("__SUB_ACTIVE__", _SUB_ACTIVE).replace("__SUB__", _SUB), unsafe_allow_html=True)

# Define native multi-page navigation pointing to your actual page files
pages = st.navigation({
    "": [                                   # top block, no title (like Dashboard / Calendar in the reference)
        st.Page("pages/2_Top_Setups.py", title="Top Setups", icon=":material/target:", default=True),
        st.Page("pages/4_Economic_Heatmap.py", title="Economic Heatmap", icon=":material/grid_view:"),
        st.Page("pages/7_Economic_Surprise.py", title="Economic Surprise", icon=":material/query_stats:", url_path="economic-surprise"),
    ],
    "Macroeconomics": [
        st.Page("pages/49_Economic_Context.py", title="Economic Context", icon=":material/menu_book:", url_path="economic-context"),
        st.Page("pages/63_Other_Economies.py", title="Other Economies", icon=":material/language:", url_path="other-economies"),
        st.Page("pages/62_US_Economy.py", title="US Economy", icon=":material/flag:", url_path="us-economy"),
        st.Page("pages/64_US_GDP.py", title="GDP", url_path="us-gdp"),
    ],
    "Economic Data": [
        st.Page("pages/13_Economic_Growth_Data.py", title="Economic Growth Data", icon=":material/show_chart:", url_path="economic-growth-data"),
        st.Page("pages/27_Real_GDP_Growth_Rate.py", title="Real GDP Growth Rate", url_path="real-gdp-growth"),
        st.Page("pages/28_Manufacturing_PMI.py", title="Manufacturing PMI", url_path="manufacturing-pmi"),
        st.Page("pages/29_Services_PMI.py", title="Services PMI", url_path="services-pmi"),
        st.Page("pages/30_Consumer_Confidence.py", title="Consumer Confidence", url_path="consumer-confidence"),
        st.Page("pages/31_Retail_Sales.py", title="Retail Sales", url_path="retail-sales"),
        st.Page("pages/32_Core_Retail_Sales.py", title="Core Retail Sales", url_path="core-retail-sales"),
        st.Page("pages/50_retail_mom.py", title="Retail Sales MoM", url_path="retail-sales-mom"),
        st.Page("pages/51_core_retail_mom.py", title="Core Retail Sales MoM", url_path="core-retail-sales-mom"),
        st.Page("pages/14_Inflation_Data.py", title="Inflation Data", icon=":material/local_fire_department:", url_path="inflation-data"),
        st.Page("pages/15_CPI_YoY.py", title="CPI YoY", url_path="cpi-yoy"),
        st.Page("pages/16_Core_CPI_YoY.py", title="Core CPI YoY", url_path="core-cpi-yoy"),
        st.Page("pages/17_PPI_YoY.py", title="PPI YoY", url_path="ppi-yoy"),
        st.Page("pages/18_PCE_YoY.py", title="PCE YoY", url_path="pce-yoy"),
        st.Page("pages/19_Core_PCE_YoY.py", title="Core PCE YoY", url_path="core-pce-yoy"),
        st.Page("pages/52_cpi_mom.py", title="CPI MoM", url_path="cpi-mom"),
        st.Page("pages/53_core_cpi_mom.py", title="Core CPI MoM", url_path="core-cpi-mom"),
        st.Page("pages/54_pce_mom.py", title="PCE MoM", url_path="pce-mom"),
        st.Page("pages/55_core_pce_mom.py", title="Core PCE MoM", url_path="core-pce-mom"),
        st.Page("pages/23_Cross_Country_Inflation.py", title="Cross-Country Comparison", icon=":material/public:", url_path="cross-country-inflation"),
        st.Page("pages/24_CC_CPI.py", title="CPI", url_path="cc-cpi"),
        st.Page("pages/25_CC_Core_CPI.py", title="Core CPI", url_path="cc-core-cpi"),
        st.Page("pages/26_CC_PPI.py", title="PPI", url_path="cc-ppi"),
        st.Page("pages/56_CC_gdp_qoq.py", title="GDP Growth QoQ", url_path="cc-gdp-qoq"),
        st.Page("pages/57_CC_unemployment.py", title="Unemployment", url_path="cc-unemployment"),
        st.Page("pages/58_CC_retail_yoy.py", title="Retail Sales YoY", url_path="cc-retail-sales"),
        st.Page("pages/59_CC_interest_rate.py", title="Interest Rates", url_path="cc-interest-rate"),
        st.Page("pages/20_Labor_Market_Data.py", title="Labor Market Data", icon=":material/groups:", url_path="labor-market-data"),
        st.Page("pages/34_Unemployment_Rate.py", title="Unemployment Rate", url_path="unemployment-rate"),
        st.Page("pages/35_Wage_Growth.py", title="Wage Growth", url_path="wage-growth"),
        st.Page("pages/36_Employment_Change.py", title="Employment Change", url_path="employment-change"),
        st.Page("pages/37_Initial_Unemployment_Claims.py", title="Initial Unemployment Claims", url_path="initial-unemployment-claims"),
        st.Page("pages/38_Nonfarm_Payrolls.py", title="Nonfarm Payrolls", url_path="nonfarm-payrolls"),
        st.Page("pages/39_ADP_Nonfarm_Employment.py", title="ADP Nonfarm Employment", url_path="adp-nonfarm-employment"),
        st.Page("pages/40_JOLTS.py", title="JOLTS", url_path="jolts"),
        st.Page("pages/21_Interest_Rate_Data.py", title="Interest Rate Data", icon=":material/account_balance:", url_path="interest-rate-data"),
        st.Page("pages/33_Policy_Rate.py", title="Policy Rate", url_path="policy-rate"),
        st.Page("pages/22_Risk_Data.py", title="Risk Data", icon=":material/warning:", url_path="risk-data"),
    ],
    "Institutions": [
        st.Page("pages/6_Commitment_of_Traders.py", title="Institutional COT Reports", icon=":material/assignment:", url_path="institutional-cot"),
        st.Page("pages/42_COT_Data_History.py", title="COT Data History", url_path="cot-data-history"),
        st.Page("pages/43_COT_Net_Positioning.py", title="COT Net Positioning", url_path="cot-net-positioning"),
        st.Page("pages/44_COT_Percentile_Rank.py", title="COT Percentile Rank", url_path="cot-percentile-rank"),
        st.Page("pages/45_COT_Legacy_Net_Positions.py", title="COT Legacy Net Positions", url_path="cot-legacy-net-positions"),
        st.Page("pages/46_COT_TFF_Net_Positions.py", title="COT TFF Net Positions", url_path="cot-tff-net-positions"),
        st.Page("pages/41_Retail_Sentiment.py", title="Retail Sentiment", icon=":material/sentiment_satisfied:", url_path="retail-sentiment"),
        st.Page("pages/47_Retail_Position.py", title="Retail Position", url_path="retail-position"),
    ],
    "2 Year Bond Yield": [
        st.Page("pages/9_Yield_Spread_Analysis.py", title="Yield Spread Analysis", icon=":material/trending_up:"),
    ],
})

# Divider lines between the menu groups (like the Library / General dividers in the reference design).
# Streamlit's own menu markup differs between versions, so the lines are added to whichever element holds each group title.
import json
import streamlit.components.v1 as _components

_components.html("""
<script>
(function () {
  var win = window.parent, doc = win.document;
  var titles = %s, groups = %s;
  if (win.__navObserver) { win.__navObserver.disconnect(); win.__navObserver = null; }
  doc.querySelectorAll('.nav-toggle, .nav-chev').forEach(function (el) { el.remove(); });
  win.__navOpen = win.__navOpen || {};
  win.__navWasCur = win.__navWasCur || {};
  if (win.__navRail === undefined) {
    try { win.__navRail = win.localStorage.getItem('navRail') === '1'; } catch (e) { win.__navRail = false; }
  }

  function link(path) {
    return doc.querySelector('[data-testid="stSidebarNavLink"][href$="/' + path + '"]');
  }

  function rail() {
    var side = doc.querySelector('[data-testid="stSidebar"]');
    if (!side) return;
    var on = !!win.__navRail;
    side.classList.toggle('nav-rail', on);
    side.querySelectorAll('[data-testid="stSidebarNavLink"]').forEach(function (a) {
      var icon = a.querySelector('[data-testid="stIconMaterial"], [data-testid="stIcon"], img');
      a.classList.toggle('nav-noicon', !icon);
      a.querySelectorAll('span, p, div').forEach(function (n) {
        if (n.children.length || n === icon || n.classList.contains('nav-chev') || (icon && icon.contains(n))) return;
        var t = (n.textContent || '').trim();
        if (t) { n.classList.add('nav-label'); if (!a.title) a.title = t; }
      });
    });
    var b = side.querySelector('.nav-toggle');
    if (!b) {
      b = doc.createElement('button'); b.className = 'nav-toggle'; b.type = 'button';
      b.addEventListener('click', function () {
        win.__navRail = !win.__navRail;
        try { win.localStorage.setItem('navRail', win.__navRail ? '1' : '0'); } catch (e) {}
        apply();
      });
      side.appendChild(b);
    }
    if (b.dataset.on !== String(on)) {
      b.dataset.on = String(on);
      b.innerHTML = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3">' +
        '<rect x="1.5" y="2.5" width="13" height="11"/><path d="M5.5 2.5v11M12 8H8M9.5 6L7.5 8l2 2"/></svg><span>Collapse</span>';
    }
    var head = side.querySelector('[data-testid="stSidebarHeader"]');
    if (head && !head.querySelector('.nav-brand')) {
      var brand = doc.createElement('div'); brand.className = 'nav-brand';
      brand.innerHTML = '<i>F</i>Forex Hub';
      head.appendChild(brand);
    }
    b.title = on ? 'Expand menu' : 'Collapse menu';
  }

  function dividers() {
    var side = doc.querySelector('[data-testid="stSidebar"]');
    if (!side) return;
    var found = [];
    side.querySelectorAll('*').forEach(function (el) {
      if (el.children.length === 0 && titles.indexOf((el.textContent || '').trim()) !== -1) found.push(el);
    });
    found.forEach(function (el, i) {
      var box = el.closest('[data-testid="stNavSectionHeader"], header') ||
                (el.parentElement && (el.parentElement.textContent || '').trim() === (el.textContent || '').trim() ? el.parentElement : el);
      box.style.borderTop = '0';
    });
  }

  function collapsibles() {
    groups.forEach(function (g) {
      var p = link(g.parent);
      if (!p) return;
      var kids = g.kids.map(link).filter(Boolean);
      var isCur = p.getAttribute('aria-current') === 'page' ||
                  kids.some(function (k) { return k.getAttribute('aria-current') === 'page'; });

      if (isCur && !win.__navWasCur[g.parent]) win.__navOpen[g.parent] = true;
      win.__navWasCur[g.parent] = isCur;

      var want = !!win.__navOpen[g.parent], open = want && !win.__navRail;
      kids.forEach(function (k) { (k.closest('li') || k).style.display = open ? '' : 'none'; });

      // heading-only: a click opens or closes the list and never opens the heading's own page
      if (g.heading && !p.dataset.headingOnly) {
        p.dataset.headingOnly = '1';
        p.style.cursor = 'pointer';
        p.addEventListener('click', function (e) {
          e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
          win.__navOpen[g.parent] = !win.__navOpen[g.parent];
          collapsibles();
        }, true);
      }
      p.onclick = function (e) {
        e.preventDefault();
        e.stopPropagation();
        win.__navUserToggled[g.parent] = true;
        if (win.__navRail) {
          win.__navRail = false;
          win.__navOpen[g.parent] = true;
          try { win.localStorage.setItem('navRail', '0'); } catch (err) {}
        } else {
          win.__navOpen[g.parent] = !win.__navOpen[g.parent];
        }
        apply();
      };

      var c = p.querySelector('.nav-chev');
      if (!c) {
        c = doc.createElement('span');
        c.className = 'nav-chev';
        c.style.cssText = 'margin-left:auto;padding:2px 8px;cursor:pointer;font-size:13px;opacity:.75;user-select:none';
        c.addEventListener('click', function (e) {
          e.preventDefault(); e.stopPropagation();
          win.__navOpen[g.parent] = !win.__navOpen[g.parent];
          collapsibles();
        });
        p.appendChild(c);
      }
      var arrow = want ? '\\u25BE' : '\\u25B8'; if (c.textContent !== arrow) c.textContent = arrow;
    });
  }

  function apply() { rail(); dividers(); collapsibles(); }
  if (win.__navDivTimer) win.clearInterval(win.__navDivTimer);
  win.__navDivTimer = win.setInterval(apply, 400);
  apply();
})();
</script>
""" % (json.dumps(_GROUPS), json.dumps(_COLLAPSIBLE)), height=0)
st.markdown("<style>[data-testid='stElementContainer']:has(iframe[height='0']){display:none}</style>", unsafe_allow_html=True)

import hub_theme
hub_theme.apply()
st.html("<style>.one-second,.ringspin,.dotspin,.spokes,.cot-loader,.ec-load,[data-testid=stSpinner],[data-testid=stStatusWidget],[data-testid=stSkeleton]{display:none !important}[data-stale=true]{opacity:1 !important}.stApp[data-test-script-state=running]::after{content:'';position:fixed;top:calc(50% - 20px);left:calc(50% - 20px);width:40px;height:40px;z-index:999999;pointer-events:none;border-radius:50%;box-sizing:border-box;border:4px solid rgba(255,255,255,.18);border-top-color:#fff;border-right-color:#fff;animation:pagering .8s linear infinite}@keyframes pagering{to{transform:rotate(360deg)}}</style>")  # hide loading symbols
# brand bar: every page starts like Top Setups, with your logo beside the page name
def _brand_bar():
  import html
  import brand
  st.html(
      "<style>"
      "html body #root [data-testid='stHeader']{height:0 !important;min-height:0 !important}"
      "html body #root [data-testid='stMainBlockContainer']{padding-top:.5rem !important}"
      "[data-testid='stElementContainer']:has([data-testid='stMarkdownContainer']>style:only-child){display:none}"
      "</style>")
  # these pages already have a heading of their own with the logo in it
  if pages.title in ("Top Setups", "Economic Heatmap", "Economic Surprise", "Institutional COT Reports"):
    return
  st.html("<div style=\"display:flex;align-items:center;gap:10px;padding:2px 0;font:700 19px Inter,'Segoe UI',"
          "sans-serif;color:#ececf0\">" + brand.img(40) + html.escape(pages.title) + "</div>")


_brand_bar()
pages.run()