"""Streamlit frontend for Global Workforce Intelligence."""
import os
import sys
import base64
from io import BytesIO
from PIL import Image
from pathlib import Path
from datetime import date, timedelta

import altair as alt
import gspread
import pandas as pd
import requests
import streamlit as st
from urllib.parse import urlparse
import re

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from workforce_intelligence.dashboard_filters import industry_options, filter_frames_by_industry, weekly_statuses
from workforce_intelligence.skill_trends import analyze_skill_trends
from workforce_intelligence.manager_actions import recommend_manager_actions
from frontend.source_register_metadata import complete_source_register_metadata
from frontend.private_access import (
    parse_allowed_emails,
    missing_auth_keys as missing_auth_settings,
    is_email_allowed,
)

# Load the supplied brand mark directly as a Streamlit favicon image.
_favicon_b64 = PROJECT_ROOT / "frontend" / "assets" / "favicon.png.base64"
try:
    _favicon_bytes = base64.b64decode(_favicon_b64.read_text(encoding="ascii"), validate=True)
    _page_icon = Image.open(BytesIO(_favicon_bytes)).convert("RGBA")
except Exception:
    # A branding asset must never prevent the dashboard from starting.
    _page_icon = "📊"

st.set_page_config(page_title="Global Workforce Intelligence", page_icon=_page_icon, layout="wide")

# Private-access gate: Google OIDC and an explicit email allowlist are always required.
def _allowed_emails():
    configured = st.secrets.get("ALLOWED_EMAILS", os.getenv("ALLOWED_EMAILS", ""))
    return parse_allowed_emails(configured)

def _require_auth():
    allowed = _allowed_emails()
    if not allowed:
        st.error("Private access is not configured. Add ALLOWED_EMAILS to Streamlit secrets before deploying.")
        st.stop()
    # Streamlit's st.user auth state raises KeyError when OIDC is not configured.
    # Validate the required settings first so an incomplete deployment fails safely.
    auth_config = st.secrets.get("auth", {})
    missing_auth = missing_auth_settings(auth_config)
    if missing_auth:
        st.error("Google sign-in is not configured yet. Add the required [auth] settings to Streamlit secrets using the deployment guide, then reboot the app.")
        st.caption("Missing authentication settings: " + ", ".join(missing_auth))
        st.stop()
    if not st.user.is_logged_in:
        st.title("Global Workforce Intelligence")
        st.write("Private workforce intelligence portal. Sign in with an invited account to continue.")
        st.button("Sign in with Google", on_click=st.login, type="primary")
        st.stop()
    email = str(st.user.email or "")
    if not is_email_allowed(email, allowed):
        st.error("This account is not on the approved access list.")
        st.button("Sign out", on_click=st.logout)
        st.stop()

_require_auth()

st.markdown("""
<style>
.block-container {padding-top: 1.35rem; max-width: 1540px;}
[data-testid="stMetric"] {background: #f4f7fb; padding: 16px; border: 1px solid #e3e9f2; border-radius: 14px;}
[data-testid="stMetricLabel"] {font-weight: 600;}
[data-testid="stSidebar"] {border-right: 1px solid #e6eaf0;}
h1 {letter-spacing: -0.035em;}
[data-testid="stTabs"] button {font-weight: 600;}
/* Remove developer toolbar links from public-facing dashboard. */
[data-testid="stToolbar"] {visibility: hidden; height: 0;}
</style>
""", unsafe_allow_html=True)

def latest_run_findings(frame):
    """Count distinct findings with the newest Research Date in the sheet."""
    if frame is None or frame.empty or "Research Date" not in frame.columns:
        return frame.iloc[0:0].copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    parsed = _parse_date_series(frame["Research Date"])
    valid = parsed.dropna()
    if valid.empty:
        return frame.iloc[0:0].copy()
    latest_date = valid.max()
    result = frame.loc[parsed.eq(latest_date)].copy()
    identity = next((column for column in ("Research ID", "Finding ID") if column in result.columns), None)
    if identity and result[identity].fillna("").astype(str).str.strip().ne("").any():
        result = result.drop_duplicates(subset=[identity])
    else:
        result = result.drop_duplicates()
    return result


def _parse_date_series(series):
    parsed = pd.to_datetime(series, errors="coerce", format="%Y-%m-%d")
    for fmt in ("%d-%m-%Y", "%d%m%Y", "%Y%m%d", "%d/%m/%Y", "%Y/%m/%d"):
        parsed = parsed.fillna(pd.to_datetime(series, errors="coerce", format=fmt))
    return parsed


def _display_dates(frame, columns):
    """Return a presentation copy with date columns rendered as DD-MM-YYYY."""
    frame = frame.copy()
    for column in columns:
        if column in frame.columns:
            parsed = _parse_date_series(frame[column])
            frame[column] = parsed.dt.strftime("%d-%m-%Y").where(parsed.notna(), frame[column])
    return frame



def _clean_source_register_titles(frame):
    """Replace placeholders, category-page labels and date-only titles with readable URL labels."""
    frame = frame.copy()
    title_col = next((c for c in frame.columns if str(c).strip().casefold() == "source title"), None)
    url_col = next((c for c in frame.columns if str(c).strip().casefold() == "source url"), None)
    if title_col:
        generic = {
            "", "source", "previously collected source", "source title unavailable",
            "home", "homepage", "news", "latest news", "publications",
            "search results", "article", "linkedin", "facebook", "instagram",
            "sign in", "log in", "login", "access denied",
        }
        def clean(row):
            title = str(row.get(title_col) or "").strip()
            url = str(row.get(url_col) or "")
            lowered = title.casefold()
            date_only = bool(re.fullmatch(r"[^,]{2,40},?\s+\d{1,2}[./-]\d{1,2}[./-]\d{4}", title))
            category_title = any(term in lowered for term in (
                "latest news & videos", "latest news and videos", "topic - latest",
            ))
            if lowered not in generic and not date_only and not category_title:
                return title
            path = (urlparse(url).path or "").strip("/")
            slug = path.split("/")[-1] if path else ""
            slug = re.sub(r"\.(html?|pdf|php|aspx?)$", "", slug, flags=re.IGNORECASE)
            slug = re.sub(r"[-_]+", " ", slug)
            slug = re.sub(r"\b\d{3,}\b", "", slug)
            slug = re.sub(r"\s+", " ", slug).strip()
            if slug and slug.casefold() not in {"post", "posts", "pulse", "article", "news", "latest", "search", "publications"}:
                return slug[:1].upper() + slug[1:]
            return "LinkedIn post" if "linkedin.com" in url else "Source title unavailable"
        frame[title_col] = frame.apply(clean, axis=1)
    return frame

SHEET_NAMES = ["Source Register", "Market Research", "Market Insights & Trends", "Product Feature Opportunities"]
LOAD_SHEET_NAMES = [*SHEET_NAMES, "Weekly Trends"]


@st.cache_data(ttl=15)
def load_sheets():
    credentials = st.secrets.get("GOOGLE_SERVICE_ACCOUNT_JSON") or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    sheet_id = st.secrets.get("GOOGLE_SHEET_ID") or os.getenv("GOOGLE_SHEET_ID")
    if not credentials or not sheet_id:
        return None
    import json
    client = gspread.service_account_from_dict(json.loads(credentials))
    book = client.open_by_key(sheet_id)
    data = {}
    for name in LOAD_SHEET_NAMES:
        try:
            values = book.worksheet(name).get_all_records()
            data[name] = pd.DataFrame(values)
        except gspread.WorksheetNotFound:
            data[name] = pd.DataFrame()
    if "Source Register" in data:
        data["Source Register"] = _clean_source_register_titles(data["Source Register"])
    return data, book.url


def trigger_research(mode, country, limit):
    token = st.secrets.get("GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("Configure GITHUB_TOKEN in Streamlit secrets with Actions write permission.")
    url = "https://api.github.com/repos/Varunhttps/India_workforce_intelligence/actions/workflows/weekly-research.yml/dispatches"
    inputs = {"mode": mode, "max_sources_per_industry": str(limit)}
    if country.strip():
        inputs["country_searched"] = country.strip()
    response = requests.post(
        url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        json={"ref": "main", "inputs": inputs}, timeout=30
    )
    if response.status_code != 204:
        raise RuntimeError(f"GitHub rejected the research request ({response.status_code}): {response.text[:500]}")


def week_start(today=None):
    today = today or date.today()
    return today - timedelta(days=today.weekday())


def render_labeled_horizontal_bars(data, category, value, axis_title, height=300):
    chart_data = data.copy().sort_values(value, ascending=False)
    chart_data["Label"] = chart_data[value].astype(int).astype(str)
    sort_order = alt.EncodingSortField(field=value, order="descending")
    max_value = max(1, int(chart_data[value].max()))
    scale = alt.Scale(domain=[0, max_value * 1.25])
    bars = alt.Chart(chart_data).mark_bar().encode(
        x=alt.X(f"{value}:Q", title=axis_title, scale=scale),
        y=alt.Y(f"{category}:N", sort=sort_order, title=None),
        tooltip=[f"{category}:N", f"{value}:Q"],
    )
    labels = alt.Chart(chart_data).mark_text(align="left", dx=5).encode(
        x=alt.X(f"{value}:Q", scale=scale),
        y=alt.Y(f"{category}:N", sort=sort_order),
        text="Label:N",
    )
    st.altair_chart(
        (bars + labels).properties(height=max(height, 34 * len(chart_data))),
        use_container_width=True,
    )


st.title("Global Workforce Intelligence")

with st.sidebar:
    st.header("Research controls")
    scope = st.selectbox(
        "Research scope", ["All industries", "Manufacturing", "Other industries"], index=0
    )
    mode = {"Manufacturing": "manufacturing", "Other industries": "other_industries",
            "All industries": "all_industries"}[scope]
    country = st.text_input("Countries (optional)", placeholder="India, Germany, Japan — blank for global research")
    st.caption("Uses your selected source cap per industry across web and public, search-indexed LinkedIn; filters weak relevance and unrelated results, then prioritizes stronger publisher types. Multiple countries broaden coverage.")
    source_limit = 8
    if st.button("▶ Start Research", type="primary", use_container_width=True):
        try:
            trigger_research(mode, country, source_limit)
            st.success("Research workflow dispatched successfully.")
        except Exception as exc:
            st.error(str(exc))

st.subheader("Research overview")
try:
    loaded = load_sheets()
except Exception as exc:
    loaded = None
    st.error(f"Could not read Google Sheets: {exc}")

if not loaded:
    st.info("Connect the Google Sheet using GOOGLE_SHEET_ID and GOOGLE_SERVICE_ACCOUNT_JSON in Streamlit secrets.")
else:
    data, sheet_url = loaded
    with st.sidebar:
        st.divider()
        st.header("Dashboard filters")
        selected_industry = st.selectbox("Filter by industry", industry_options(data))
        data = filter_frames_by_industry(data, selected_industry)
        st.caption("The selected industry filter applies to tables and metrics with industry data; source-register rows without an industry remain visible.")
    findings = data["Market Research"].copy()
    sources = complete_source_register_metadata(data["Source Register"], findings, PROJECT_ROOT / "data" / "source_history.jsonl")
    insights = data["Market Insights & Trends"]
    weekly_status = weekly_statuses(findings, current_week=week_start().isoformat())

    # The New this week tab shows every distinct finding processed in the
    # latest published research run, using the same source of truth as the
    # overview metric. Legacy first-seen metadata can be blank or stale.
    new_week = latest_run_findings(findings)
    recurring_week = findings[weekly_status == "Recurring this week"].copy() if not findings.empty else findings.copy()
    not_observed = findings[weekly_status == "Last seen before this week"].copy() if not findings.empty else findings.copy()

    industries = findings["Industry"].dropna().nunique() if "Industry" in findings else 0
    countries = findings["Country"].dropna().nunique() if "Country" in findings else 0
    latest_research_date = ""
    latest_run_rows = latest_run_findings(findings)
    latest_run_count = len(latest_run_rows)
    if "Research Date" in findings.columns and not findings.empty:
        parsed_dates = _parse_date_series(findings["Research Date"])
        if parsed_dates.notna().any():
            latest_research_date = parsed_dates.max().strftime("%d-%m-%Y")
    # Market Research contains findings; Source Register contains source records.
    # Keep these measures separate and never add latest-run rows to cumulative totals.
    finding_id_col = next((col for col in ("Research ID", "Finding ID") if col in findings.columns), None)
    total_findings = (
        findings[finding_id_col].fillna("").astype(str).str.strip().replace("", pd.NA).dropna().nunique()
        if finding_id_col else len(findings.drop_duplicates())
    )
    source_id_col = next((col for col in ("Source ID", "Source URL") if col in sources.columns), None)
    total_sources = (
        sources[source_id_col].fillna("").astype(str).str.strip().replace("", pd.NA).dropna().nunique()
        if source_id_col else len(sources.drop_duplicates())
    )
    a, b, c, d, e = st.columns(5)
    a.metric("Total findings", total_findings, help="Distinct research entries in the Market Research worksheet, counted by Research ID.")
    b.metric("New this week", latest_run_count, help="Distinct findings processed on the latest Research Date. May include findings re-observed in that run.")
    c.metric("Unique sources", total_sources, help="Distinct source records in the Source Register, counted by Source ID.")
    d.metric("Industries", industries)
    e.metric("Countries", countries)
    if latest_research_date:
        st.caption(f"Latest research date recorded: **{latest_research_date}** · Data refreshes automatically after the weekly research run.")

    if not findings.empty and "Industry" in findings.columns and "Identified Problem" in findings.columns:
        industry_counts = (
            findings.dropna(subset=["Industry", "Identified Problem"])
            .groupby("Industry")["Identified Problem"]
            .nunique()
            .sort_values(ascending=False)
            .head(5)
        )
        if not industry_counts.empty:
            st.subheader("Top 5 Industries Facing Workforce Planning Challenges")
            st.bar_chart(industry_counts, height=300)

    st.subheader(f"Weekly research changes · Week of {week_start().strftime('%d-%m-%Y')}")
    st.caption("New this week lists all distinct findings with the latest Research Date in Google Sheets. Recurring and last-seen categories use first-seen and last-seen metadata. Older findings are retained; not seeing them in the latest research does not mean the problem has been resolved.")
    weekly_tabs = st.tabs(["New this week", "Recurring this week", "Last seen before this week"])
    weekly_frames = [new_week, recurring_week, not_observed]
    for tab, frame in zip(weekly_tabs, weekly_frames):
        with tab:
            if frame.empty:
                st.info("No records in this category for the current weekly period, or the sheet has not yet been refreshed with weekly metadata.")
            else:
                columns = [c for c in [
                    "Industry", "Sub-industry", "Identified Problem", "Problem Description", "Country",
                    "Region", "Publication Date", "Source URL"
                ] if c in frame.columns]
                weekly_display = _display_dates(frame[columns], ["First Seen", "Latest Week", "Last Seen", "Research Date", "Publication Date", "Access Date"])
                st.dataframe(weekly_display, use_container_width=True, hide_index=True)

    trends = data.get("Weekly Trends", pd.DataFrame()).copy()
    if not trends.empty and "Weeks Seen" in trends.columns:
        trends["Weeks Seen"] = pd.to_numeric(trends["Weeks Seen"], errors="coerce").fillna(0).astype(int)
    st.subheader("Emerging Skills & Workforce Trends")
    skill_records = []
    if not findings.empty:
        for _, finding in findings.iterrows():
            weeks_raw = str(finding.get("Observation Weeks") or "")
            skill_records.append({
                "problem_type": finding.get("Identified Problem"),
                "description": finding.get("Problem Description"),
                "industry": finding.get("Industry"),
                "country": finding.get("Country"),
                "source_url": finding.get("Source URL"),
                "first_seen": finding.get("First Seen"),
                "last_seen": finding.get("Latest Week") or finding.get("Last Seen"),
                "weeks_seen": [w.strip() for w in weeks_raw.split(",") if w.strip()],
            })
    skill_rows = analyze_skill_trends(skill_records)
    if skill_rows:
        skill_frame = pd.DataFrame(skill_rows)
        skill_metrics = st.columns(4)
        skill_metrics[0].metric("Skill clusters", len(skill_rows))
        skill_metrics[1].metric("Emerging signals", int((skill_frame["trend"] == "Emerging signal").sum()))
        skill_metrics[2].metric("Persistent signals", int((skill_frame["trend"] == "Persistent signal").sum()))
        skill_metrics[3].metric("Manufacturing-linked", int(skill_frame["manufacturing_focus"].sum()))
        display_skill_columns = ["skill", "Signal Pattern", "source_count", "industry_count", "country_count", "manufacturing_records", "industries", "countries"]
        skill_frame = skill_frame.rename(columns={"trend": "Signal Pattern"})
        skill_frame["Signal Pattern"] = skill_frame["Signal Pattern"].replace({"Cross-industry signal": "Across industries", "Older finding": "Previously reported"})
        st.dataframe(skill_frame[display_skill_columns], use_container_width=True, hide_index=True)
    else:
        st.info("Skill signals will appear when published findings match skill-cluster keywords.")

    st.subheader("Most Critical Workforce Planning Challenges")
    problem_labels = findings["Identified Problem"].dropna().astype(str).str.strip()
    problem_labels = problem_labels[problem_labels != ""]
    problem_counts = problem_labels.groupby(problem_labels.str.casefold()).size().sort_values(ascending=False).head(10)
    if not problem_counts.empty:
        canonical_labels = problem_labels.groupby(problem_labels.str.casefold()).first()
        problem_chart_data = problem_counts.rename_axis("Problem Key").reset_index(name="Finding Count")
        problem_chart_data["Workforce Problem"] = problem_chart_data["Problem Key"].map(canonical_labels)
        problem_chart_data = problem_chart_data[["Workforce Problem", "Finding Count"]]
        render_labeled_horizontal_bars(
            problem_chart_data, "Workforce Problem", "Finding Count",
            "Number of findings", height=340
        )
    else:
        st.info("Top problem rankings will appear when findings are available.")

    st.subheader("Manager Action & Opportunity Intelligence")
    st.caption("Ranked investigation suggestions from research evidence. Scores measure research coverage and recency—not verified workforce severity.")
    manager_rows = recommend_manager_actions(findings, trends if "trends" in locals() else pd.DataFrame())
    if manager_rows:
        manager_frame = pd.DataFrame(manager_rows)
        top_count = min(5, len(manager_frame))
        top_manager = manager_frame.head(top_count)
        manager_metrics = st.columns(3)
        manager_metrics[0].metric("Action candidates", len(manager_frame))
        manager_metrics[1].metric("Validate now", int((manager_frame["Priority"] == "Act / validate now").sum()))
        manager_metrics[2].metric("Investigate next", int((manager_frame["Priority"] == "Investigate next").sum()))
        st.bar_chart(top_manager.set_index("Workforce Problem")["Rank Score"], height=300)
        manager_display = _display_dates(manager_frame[["Rank Score", "Industry", "Workforce Problem", "Manager Action", "Latest Evidence", "Weekly Momentum"]], ["Latest Evidence"])
        st.dataframe(manager_display, use_container_width=True, hide_index=True)
        for _, manager_action in manager_frame.head(10).iterrows():
            with st.expander(f"{manager_action['Priority']} · {manager_action['Industry']} · {manager_action['Workforce Problem']}"):
                st.write("**Recommended next step:** " + str(manager_action["Recommended Next Step"]))
                st.write("**Scoring rationale:** " + str(manager_action["Score Rationale"]))
                st.write("**Countries:** " + ", ".join(manager_action["Countries"]) if manager_action["Countries"] else "No country attribution")
                for evidence_url in manager_action["Evidence URLs"]:
                    st.markdown(f"- [{evidence_url}]({evidence_url})")
    else:
        st.info("Manager recommendations will appear once research findings are available.")

    tabs = st.tabs(SHEET_NAMES)
    for tab, name in zip(tabs, SHEET_NAMES):
        with tab:
            frame = data[name]
            if name == "Source Register":
                hide = ["Collection Status", "Key Information", "Evidence / Supporting Information", "Review Notes"]
                frame = frame.drop(columns=[col for col in hide if col in frame.columns], errors="ignore")
            elif name == "Market Research":
                hide = ["Evidence / Supporting Information", "Supporting Evidence", "Review Notes", "Occurrences", "Weekly Status", "Research Status", "Interpretation Status", "Review Status"]
                frame = frame.drop(columns=[col for col in hide if col in frame.columns], errors="ignore")
            if name == "Product Feature Opportunities":
                frame = frame.drop(columns=["Workforce Planning Area"], errors="ignore")
            hide_display_only = ["First Seen", "Latest Week", "Observation Weeks", "Priority"]
            frame = frame.drop(columns=[col for col in hide_display_only if col in frame.columns], errors="ignore")
            date_columns = ["Publication Date", "Access Date", "Research Date", "Latest Evidence Date", "Last Updated", "First Seen", "Latest Week", "Last Seen", "Latest Evidence"]
            frame = _display_dates(frame, date_columns)
            st.dataframe(frame, use_container_width=True, hide_index=True)
    st.link_button("Open full Google Spreadsheet", sheet_url)

st.caption("Research findings and product opportunities are AI-assisted candidates and require human review.")
