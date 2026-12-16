"""Local Streamlit interface for the existing Competitor Watch agent."""
from __future__ import annotations

import hashlib
import html
import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pandas as pd
import httpx
import streamlit as st
from backend.app.ui_messages import rate_limit_banner


ROOT = Path(__file__).resolve().parent
BRIEFS_DIR = ROOT / "briefs"


def _backend_url() -> str:
    """Read the API endpoint from the environment or Streamlit Cloud secrets."""
    configured = os.environ.get("COMPETITOR_WATCH_API_URL")
    if not configured:
        try:
            configured = st.secrets.get("COMPETITOR_WATCH_API_URL")
        except Exception:
            # Local Streamlit runs may not have a secrets.toml file.
            configured = None
    return (configured or "http://127.0.0.1:8010").rstrip("/")


BACKEND_URL = _backend_url()

WINDOWS = {7: "last 7 days", 14: "last 14 days", 30: "last 30 days", 90: "last 90 days"}
FOCUS_AREAS = [
    "Pricing", "Hiring", "Partnerships", "Product", "Funding", "M&A",
    "Leadership", "Regulatory", "Technology", "Customer wins",
]
COMPANY_COLUMNS = ["name", "domain", "ticker", "hq", "industry"]
EXAMPLES = [
    {"name": "Stripe", "domain": "stripe.com", "ticker": "Private", "hq": "San Francisco, US", "industry": "Payments"},
    {"name": "Adyen", "domain": "adyen.com", "ticker": "ADYEN", "hq": "Amsterdam, NL", "industry": "Payments"},
    {"name": "Block", "domain": "block.xyz", "ticker": "XYZ", "hq": "Oakland, US", "industry": "Financial technology"},
    {"name": "PayPal", "domain": "paypal.com", "ticker": "PYPL", "hq": "San Jose, US", "industry": "Payments"},
    {"name": "Wise", "domain": "wise.com", "ticker": "WISE", "hq": "London, UK", "industry": "Payments"},
]

st.set_page_config(page_title="AI Competitor Watch", page_icon="🛰️", layout="wide")


def _run_via_existing_api(inputs: dict) -> dict:
    """Call the existing FastAPI endpoint and adapt its response for this UI."""
    window_by_days = {7: "7d", 30: "30d"}
    days = next((days for days, label in WINDOWS.items() if label == inputs.get("time_window")), None)
    if days not in window_by_days:
        raise ValueError("The current backend supports 7-day and 30-day windows. Choose one of those options.")

    focus_map = {
        "Pricing": "Pricing", "Hiring": "Hiring", "Partnerships": "Partnership",
        "Product": "Product", "Funding": "Funding", "M&A": "Acquisition",
        "Leadership": "Leadership", "Regulatory": "Legal/Regulatory",
        "Technology": "Technology", "Customer wins": "Customer",
    }
    payload = {
        "companies": [company["name"] for company in inputs.get("companies", [])],
        "company_profiles": {
            company["name"]: {
                "domain": company.get("domain", ""),
                "industry": company.get("industry", ""),
                "hq": company.get("hq", ""),
            }
            for company in inputs.get("companies", [])
        },
        "window": window_by_days[days],
        "focus_areas": [focus_map[item] for item in inputs.get("focus_areas", []) if item in focus_map],
    }
    request = Request(
        f"{BACKEND_URL}/api/watch",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=300) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", str(exc))
        except (ValueError, AttributeError):
            detail = str(exc)
        raise RuntimeError(f"Backend returned HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Cannot reach the backend at {BACKEND_URL}. Start both services with run_local.ps1 from the repository root.") from exc

    updates = []
    for item in result.get("updates", []):
        source_date = item.get("published_at")
        updates.append({
            "company": item.get("company", ""),
            "category": item.get("category", "Other"),
            "update": item.get("summary") or item.get("headline", ""),
            "significance": item.get("importance", "Low"),
            "significance_why": item.get("importance_reason", ""),
            "source_name": item.get("source") or "Source",
            "source_date": source_date[:10] if source_date else "Date unverified",
            "source_url": item.get("url", ""),
        })

    summary = result.get("summary") or [f"{item['company']}: {item['update']}" for item in updates]
    if not updates and not summary:
        summary = ["No material updates met the confidence threshold in this window."]
    watchlist = [
        f"{item.get('company', '')}: {item.get('headline', '')} (review: {item.get('reason', 'date or evidence needs review')})"
        for item in result.get("review_articles", [])
    ]
    stats = result.get("stats") or {}
    return {
        "report_date": datetime.now().date().isoformat(),
        "window": result.get("window", payload["window"]),
        "companies": result.get("companies", payload["companies"]),
        "summary": summary,
        "updates": updates,
        "watchlist": watchlist,
        "diagnostics": {
            "queries": stats.get("searches"),
            "zero_hit": stats.get("zero_hit", 0),
            "candidate_articles": stats.get("candidate_articles"),
            "analysis_selected": stats.get("analysis_selected", stats.get("analyzed")),
            "limit_excluded": stats.get("limit_excluded"),
            "rate_limited": stats.get("rate_limited", 0),
            "fallback_used": bool(stats.get("fallback_used", 0)),
            "provider_display_name": stats.get("provider_display_name", "Groq"),
            "requests_attempted": stats.get("requests_attempted", 0),
            "requests_succeeded": stats.get("requests_succeeded", 0),
            "requests_rate_limited": stats.get("requests_rate_limited", 0),
            "requests_failed": stats.get("requests_failed", 0),
            "last_error_status": stats.get("last_error_status"),
            "last_error_code": stats.get("last_error_code"),
            "local_analysis_count": stats.get("local_analysis_count", 0),
            "rejected": result.get("errors", []),
        },
    }


def _render_brief_markdown(brief: dict) -> str:
    """Render the adapted brief for download; analysis remains in the backend."""
    lines = ["# AI Competitor Watch", "", f"Report date: {brief.get('report_date', 'Unknown')}",
             f"Window: {brief.get('window', 'Unknown')}", "", "## Executive Summary", ""]
    lines.extend(f"- {line}" for line in brief.get("summary", []))
    lines.extend(["", "## Updates", ""])
    for item in brief.get("updates", []):
        lines.append(f"- **{item.get('company')} — {item.get('category')} ({item.get('significance')})**: {item.get('update')} ")
        url = item.get("source_url", "")
        source = item.get("source_name", "Source")
        date = item.get("source_date", "Date unavailable")
        lines.append(f"  [{source}, {date}]({url})" if _safe_source_url(url) else f"  {source}, {date}")
    if brief.get("watchlist"):
        lines.extend(["", "## Watchlist", ""])
        lines.extend(f"- {item}" for item in brief["watchlist"])
    diagnostics = brief.get("diagnostics") or {}
    lines.extend(["", "## Search Diagnostics", "",
                  f"- Queries: {diagnostics.get('queries', 'Unavailable')}",
                  f"- Zero-hit queries: {diagnostics.get('zero_hit', 'Unavailable')}"])
    lines.extend(f"- Rejected: {item}" for item in diagnostics.get("rejected", []))
    return "\n".join(lines)


def _history_files() -> list[Path]:
    return sorted(BRIEFS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if BRIEFS_DIR.exists() else []


def _save_brief(brief: dict) -> Path:
    BRIEFS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    digest = hashlib.sha256(json.dumps(brief, sort_keys=True, default=str).encode()).hexdigest()[:8]
    path = BRIEFS_DIR / f"{stamp}-{digest}.json"
    path.write_text(json.dumps(brief, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def _load_history(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def _safe_source_url(value: str) -> bool:
    parsed = urlparse(value or "")
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _show_diagnostics(brief: dict, *, expanded: bool = False) -> None:
    diagnostics = brief.get("diagnostics") or {}
    with st.expander("Search Diagnostics", expanded=expanded):
        left, middle, candidates_col, selected_col = st.columns(4)
        queries = diagnostics.get("queries")
        zero_hit = diagnostics.get("zero_hit")
        left.metric("Queries", queries if queries is not None else "N/A")
        middle.metric("Zero-hit queries", zero_hit if zero_hit is not None else "N/A")
        candidates_col.metric("Distinct candidates", diagnostics.get("candidate_articles", "N/A"))
        selected_col.metric("Selected for analysis", diagnostics.get("analysis_selected", "N/A"))
        if diagnostics.get("limit_excluded"):
            st.caption(f"Excluded {diagnostics['limit_excluded']} duplicate or over-limit candidates before analysis.")
        if diagnostics.get("fallback_used") and not diagnostics.get("rate_limited"):
            provider = diagnostics.get("provider_display_name", "Groq")
            st.info(f"{provider} was unavailable; local evidence-based analysis was used for this run.")
        rejected = diagnostics.get("rejected") or []
        if rejected:
            st.markdown("**Rejected results**")
            for reason in rejected:
                st.markdown(f"- {reason}")
        elif not diagnostics:
            st.caption("No diagnostic details were returned.")


def _render_brief(brief: dict) -> None:
    updates = brief.get("updates") or []
    companies = brief.get("companies") or []
    diagnostics = brief.get("diagnostics") or {}
    high_count = sum(str(item.get("significance", "")).casefold() == "high" for item in updates)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Companies", len(companies))
    m2.metric("Updates", len(updates))
    m3.metric("High significance", high_count)
    zero_hit = diagnostics.get("zero_hit")
    m4.metric("Zero-hit queries", zero_hit if zero_hit is not None else "N/A")

    st.subheader("Executive Summary")
    summary = brief.get("summary") or []
    if summary:
        for line in summary:
            st.markdown(f"- {line}")
    else:
        st.caption("No executive summary was returned.")

    rejected = diagnostics.get("rejected") or []
    rate_limited = bool(diagnostics.get("rate_limited"))
    banner = rate_limit_banner(diagnostics)
    if banner:
        st.warning(banner)

    if not updates:
        if diagnostics.get("rejected") and not rate_limited:
            st.warning("No updates were produced, and the run reported provider or analysis errors. This is an incomplete run, not confirmation that there was no news.")
        else:
            st.info("No material updates were found for this run.")
        _show_diagnostics(brief, expanded=True)
        watchlist = brief.get("watchlist") or []
        if watchlist:
            st.subheader("Watchlist")
            for item in watchlist:
                st.warning(item)
        return

    categories = sorted({str(item.get("category", "Other")) for item in updates})
    significances = sorted({str(item.get("significance", "Unknown")) for item in updates})
    update_companies = sorted({str(item.get("company", "Unknown")) for item in updates})
    f1, f2, f3 = st.columns(3)
    selected_categories = f1.multiselect("Category", categories, default=categories, key="filter_categories")
    selected_significances = f2.multiselect("Significance", significances, default=significances, key="filter_significance")
    selected_companies = f3.multiselect("Company", update_companies, default=update_companies, key="filter_companies")

    filtered = [item for item in updates
                if str(item.get("category", "Other")) in selected_categories
                and str(item.get("significance", "Unknown")) in selected_significances
                and str(item.get("company", "Unknown")) in selected_companies]
    st.subheader("Competitive Updates")
    for company in update_companies:
        company_items = [item for item in filtered if str(item.get("company", "Unknown")) == company]
        if not company_items:
            continue
        st.markdown(f"### {html.escape(company)}")
        for item in company_items:
            category = html.escape(str(item.get("category", "Other")))
            significance = str(item.get("significance", "Unknown"))
            severity_class = {"high": "high", "medium": "medium", "low": "low"}.get(significance.casefold(), "low")
            update_text = html.escape(str(item.get("update", "")))
            source_name = html.escape(str(item.get("source_name", "Source")))
            source_date = html.escape(str(item.get("source_date", "Date unavailable")))
            source_url = str(item.get("source_url", ""))
            source = (f'<a href="{html.escape(source_url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                      f'{source_name}, {source_date}</a>') if _safe_source_url(source_url) else f"{source_name}, {source_date}"
            st.markdown(
                f'<div class="update-card"><span class="chip">{category}</span> '
                f'<span class="badge {severity_class}">{html.escape(significance)}</span>'
                f'<div class="update-text">{update_text}</div><div class="source">{source}</div></div>',
                unsafe_allow_html=True,
            )
            why = str(item.get("significance_why", "")).strip()
            if why:
                with st.expander("Why this matters"):
                    st.write(why)

    watchlist = brief.get("watchlist") or []
    if watchlist:
        st.subheader("Watchlist")
        for item in watchlist:
            st.warning(item)
    _show_diagnostics(brief)


st.markdown("""
<style>
.update-card { border: 1px solid #e3e8ef; border-radius: 10px; padding: 16px 18px; margin: 8px 0 14px; background: #fff; }
.chip, .badge { display: inline-block; border-radius: 999px; padding: 3px 10px; font-size: 0.78rem; font-weight: 650; }
.chip { background: #edf2f7; color: #334155; }
.badge.high { background: #fee2e2; color: #991b1b; }
.badge.medium { background: #fef3c7; color: #92400e; }
.badge.low { background: #e5e7eb; color: #374151; }
.update-text { margin: 12px 0 8px; font-size: 1.02rem; }
.source { font-size: 0.84rem; color: #64748b; }
</style>
""", unsafe_allow_html=True)

if "last_brief" not in st.session_state:
    st.session_state.last_brief = None
if "last_run_error" not in st.session_state:
    st.session_state.last_run_error = None

with st.sidebar:
    st.title("🛰️ AI Competitor Watch")
    brief = st.session_state.last_brief
    st.caption(f"Report date: {(brief or {}).get('report_date', 'Not run yet')}")
    window_days = st.selectbox(
        "Time window", list(WINDOWS), index=2,
        format_func=lambda days: f"Last {days} days", key="watch_time_window",
    )
    focus_areas = st.multiselect("Focus areas", FOCUS_AREAS, default=["Pricing", "Partnerships", "Product"])
    run_clicked = st.button("Run agent", type="primary", use_container_width=True)
    st.caption(f"Backend: {BACKEND_URL} · Article extraction has a short per-story timeout to avoid stalled runs.")
    connectivity_clicked = st.button("Test connectivity", use_container_width=True)

    st.divider()
    st.markdown("**History**")
    history = _history_files()
    history_labels = [path.name for path in history]
    selected_history = st.selectbox(
        "Saved briefs", [""] + history_labels,
        label_visibility="collapsed", key="saved_brief_selector",
    )
    if st.button("Load selected brief", disabled=not selected_history, use_container_width=True):
        try:
            selected_path = BRIEFS_DIR / selected_history
            st.session_state.last_brief = _load_history(selected_path)
            st.rerun()
        except Exception as exc:
            st.error(f"Could not load saved brief: {exc}")

    if st.session_state.last_brief:
        try:
            markdown = _render_brief_markdown(st.session_state.last_brief)
            json_data = json.dumps(st.session_state.last_brief, indent=2, ensure_ascii=False, default=str)
            st.download_button("Download Markdown", markdown, file_name="competitor-brief.md", mime="text/markdown", use_container_width=True)
            st.download_button("Download JSON", json_data, file_name="competitor-brief.json", mime="application/json", use_container_width=True)
        except Exception as exc:
            st.error(f"Download rendering unavailable: {exc}")

st.title("Competitor Intelligence Brief")
st.caption("Add companies, choose a monitoring window, and run the existing analysis agent.")
if connectivity_clicked:
    st.subheader("Network Diagnostics")
    st.write("Backend endpoint:", BACKEND_URL)
    try:
        with httpx.Client(timeout=5.0) as client:
            health = client.get(f"{BACKEND_URL}/api/health")
            st.write(f"Backend health: HTTP {health.status_code}", health.json() if health.is_success else health.text[:300])
            config = client.get(f"{BACKEND_URL}/api/config-check")
            if config.is_success:
                config_data = config.json()
                provider_name = config_data.get("provider_display_name", "AI provider")
                st.write(f"{provider_name} configured:", config_data.get("llm_ready", False))
                st.write("Local fallback ready:", config_data.get("fallback_ready", False))
                st.write("Article analysis cap:", config_data.get("max_articles_per_company", "unknown"))
                st.write("Backend proxy configured:", config_data.get("outbound_proxy_ready", False))
                st.write("Search provider:", config_data.get("search_provider", "unknown"))
    except Exception as exc:
        st.error(f"Backend connection failed: {type(exc).__name__}: {exc}")
    for host in ["api.tavily.com", "news.google.com"]:
        try:
            ips = sorted({record[4][0] for record in socket.getaddrinfo(host, 443)})
            st.write(f"{host} resolves to: {ips}")
        except Exception as exc:
            st.error(f"{host} DNS failed: {type(exc).__name__}: {exc}")

    proxy = os.getenv("HTTPS_PROXY")
    proxy_display = "not set"
    if proxy:
        try:
            parsed_proxy = urlsplit(proxy)
            proxy_display = f"{parsed_proxy.scheme}://{parsed_proxy.hostname or 'configured'}"
            if parsed_proxy.port:
                proxy_display += f":{parsed_proxy.port}"
            if parsed_proxy.username or parsed_proxy.password:
                proxy_display += " (credentials redacted)"
        except ValueError:
            proxy_display = "set (value redacted)"

    for url in [
        "https://api.tavily.com/health",
        "https://news.google.com/rss/search?q=stripe",
    ]:
        try:
            response = httpx.get(url, timeout=10, proxy=proxy or None)
            st.write(f"{url} -> HTTP {response.status_code}, {len(response.content)} bytes")
        except Exception as exc:
            st.error(f"{url} -> {type(exc).__name__}: {exc}")

    st.write("HTTPS_PROXY =", proxy_display)
    st.write("TAVILY_API_KEY set in Streamlit process =", bool(os.getenv("TAVILY_API_KEY")))
    st.caption("The agent's search key is configured on the FastAPI backend; this key check covers the Streamlit process only.")
if "companies_df" not in st.session_state:
    st.session_state.companies_df = pd.DataFrame(EXAMPLES, columns=COMPANY_COLUMNS)

company_table = st.data_editor(
    st.session_state.companies_df,
    column_config={
        "name": st.column_config.TextColumn("Company", required=True),
        "domain": st.column_config.TextColumn("Domain", required=True, help="Required for every company row"),
        "ticker": st.column_config.TextColumn("Ticker"),
        "hq": st.column_config.TextColumn("HQ"),
        "industry": st.column_config.TextColumn("Industry"),
    },
    num_rows="dynamic",
    hide_index=True,
    key="companies_editor",
    use_container_width=True,
)
st.session_state.companies_df = company_table

if run_clicked:
    st.session_state.last_run_error = None
    rows = company_table.fillna("").to_dict(orient="records")
    rows = [{key: str(row.get(key, "")).strip() for key in COMPANY_COLUMNS}
            for row in rows if any(str(row.get(key, "")).strip() for key in COMPANY_COLUMNS)]
    missing_domain = [row.get("name") or f"Row {i + 1}" for i, row in enumerate(rows) if not row.get("domain")]
    missing_name = [str(i + 1) for i, row in enumerate(rows) if not row.get("name")]
    if not rows:
        st.session_state.last_run_error = "Add at least one company before running the agent."
    elif missing_name:
        st.session_state.last_run_error = "Every populated row needs a company name."
    elif missing_domain:
        st.session_state.last_run_error = "A domain is required for every row: " + ", ".join(missing_domain)
    elif not 5 <= len(rows) <= 10:
        st.session_state.last_run_error = "The connected backend requires 5 to 10 companies per watch run."
    else:
        inputs = {"companies": rows, "time_window": WINDOWS[window_days], "focus_areas": focus_areas}
        try:
            with st.status("Searching and analyzing recent updates...", expanded=True) as status:
                status.write("Searching recent news and analyzing the strongest matching stories.")
                status.write(f"Backend endpoint: {BACKEND_URL}")
                status.write("Slow publisher pages are skipped after a short timeout; available headlines and snippets are retained.")
                elapsed = st.empty()
                started = time.monotonic()
                with ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(_run_via_existing_api, inputs)
                    while not future.done():
                        elapsed.caption(f"Agent is working... {int(time.monotonic() - started)} seconds elapsed.")
                        time.sleep(1)
                    st.session_state.last_brief = future.result()
                elapsed.empty()
                status.update(label="Competitor watch brief ready.", state="complete", expanded=False)
            _save_brief(st.session_state.last_brief)
            st.session_state.last_run_error = None
        except Exception as exc:
            st.session_state.last_run_error = f"The competitor watch run failed: {type(exc).__name__}: {exc}"

if st.session_state.last_brief:
    _render_brief(st.session_state.last_brief)
else:
    st.info("Add companies to the table above and click **Run agent** to create a brief.")
if st.session_state.last_run_error:
    st.error(st.session_state.last_run_error)


if __name__ == "__main__":
    # Streamlit executes the script as the app; this guard keeps imports side-effect safe.
    pass
