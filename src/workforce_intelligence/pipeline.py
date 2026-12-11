"""End-to-end orchestration for one research run."""
from pathlib import Path
from datetime import date
import json
import logging
import re
from urllib.parse import urlparse

from .research_modes import build_research_plan
from .discovery import discover_sources
from .collector import collect_document
from .gemini_client import GeminiExtractor
from .history import update_history
from .source_history import update_source_history, save_source_history
from .trend_analysis import analyze_weekly_trends, analyze_opportunity_changes
from .reporting import export_workbook
from .google_sheets import _opportunity, publish_to_google_sheets

logger = logging.getLogger(__name__)


def _source_credibility_assessment(source_class, platform):
    source_class = str(source_class or "").casefold()
    platform = str(platform or "").casefold()
    if platform == "linkedin":
        return "Limited — user-generated content; treated as a supporting signal only"
    if "government" in source_class or "intergovernmental" in source_class:
        return "High — official or multilateral publisher"
    if "academic" in source_class:
        return "High — academic domain"
    if "research / consulting" in source_class:
        return "Moderate to high — established research/consulting publisher"
    if "industry body" in source_class:
        return "Moderate — industry association or trade body"
    return "Unclassified — publisher type not recognised by current rules"

def _safe_error_summary(exc):
    """Report only safe status/classification metadata, never provider messages."""
    response = getattr(exc, "response", None)
    code = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if not (isinstance(code, int) or (isinstance(code, str) and code.isdigit())):
        code = getattr(exc, "code", None)
    code = int(code) if isinstance(code, (int, str)) and str(code).isdigit() else None
    status = str(getattr(exc, "status", "") or "").upper()
    allowed_statuses = {
        "INVALID_ARGUMENT", "UNAUTHENTICATED", "PERMISSION_DENIED",
        "RESOURCE_EXHAUSTED", "UNAVAILABLE", "INTERNAL",
        "DEADLINE_EXCEEDED", "NOT_FOUND", "FAILED_PRECONDITION",
    }
    if code == 401 or code == 403 or status in {"UNAUTHENTICATED", "PERMISSION_DENIED"}:
        category = "authentication_or_permission"
    elif code == 429 or status == "RESOURCE_EXHAUSTED":
        category = "rate_limited"
    elif code == 400 or status == "INVALID_ARGUMENT":
        category = "invalid_request"
    elif code == 404 or status == "NOT_FOUND":
        category = "not_found"
    elif code is not None and code >= 500 or status in {"UNAVAILABLE", "INTERNAL"}:
        category = "upstream_service"
    elif "timeout" in type(exc).__name__.casefold() or status == "DEADLINE_EXCEEDED":
        category = "timeout"
    elif "connection" in type(exc).__name__.casefold():
        category = "network_error"
    elif isinstance(exc, ValueError) or "json" in type(exc).__name__.casefold():
        category = "invalid_response"
    elif status in allowed_statuses:
        category = status.casefold()
    else:
        category = "unclassified"
    details = f"HTTP {code}; {category}" if code is not None else category
    return f"{type(exc).__name__} ({details})"



def _is_low_quality_source_title(title, url=""):
    """Flag obvious navigation, date-only and placeholder titles for source-page refresh."""
    value = re.sub(r"\s+", " ", str(title or "")).strip()
    if not value:
        return True
    lowered = value.casefold()
    generic = {
        "source", "previously collected source", "source title unavailable",
        "home", "homepage", "news", "latest news", "publications",
        "search results", "article", "linkedin", "facebook", "instagram",
        "sign in", "log in", "login", "access denied",
    }
    if lowered in generic or len(value) < 8:
        return True
    if re.fullmatch(r"[^,]{2,40},?\s+\d{1,2}[./-]\d{1,2}[./-]\d{4}", value):
        return True
    if any(term in lowered for term in ("latest news & videos", "latest news and videos", "topic - latest")):
        return True
    path = (urlparse(str(url or "")).path or "").strip("/").casefold()
    if path in {"news", "latest", "search", "publications", "category", "topics"}:
        return True
    return False


def _usable_page_title(title, url=""):
    value = re.sub(r"\s+", " ", str(title or "")).strip()
    if len(value) < 8 or len(value) > 300:
        return False
    return not _is_low_quality_source_title(value, url)


def _backfill_legacy_source_titles(records, raw_dir, max_attempts=25):
    """Refresh source titles and recover publisher-declared dates for a bounded batch.

    Every URL is checked periodically for a better publisher page title. Missing
    publication dates are fetched from explicit page metadata or labeled document
    text; search/access dates are never substituted.
    """
    updated = False
    attempted = 0
    ordered_records = sorted(
        records or [],
        key=lambda row: (
            str(row.get("publication_date_checked_at") or ""),
            str(row.get("source_title_checked_at") or ""),
        ),
    )
    for record in ordered_records:
        title = str(record.get("source_title") or record.get("Source title") or "").strip()
        url = str(record.get("source_url") or record.get("Source URL") or "").strip()
        platform = str(record.get("source_platform") or record.get("Source platform") or "").casefold()
        publisher = str(record.get("publisher_author") or record.get("Publisher / Author") or "").strip()
        publication_date = record.get("publication_date") or record.get("Publication Date") or record.get("Publication date")
        checked_at = str(record.get("publication_date_checked_at") or "").strip()
        title_checked_at = str(record.get("source_title_checked_at") or "").strip()
        try:
            date_check_due = not checked_at or (date.today() - date.fromisoformat(checked_at)).days >= 30
        except ValueError:
            date_check_due = True
        try:
            title_check_due = not title_checked_at or (date.today() - date.fromisoformat(title_checked_at)).days >= 180
        except ValueError:
            title_check_due = True

        needs_title = title_check_due
        needs_publisher = not publisher
        needs_publication_date = not publication_date and date_check_due
        if not (needs_title or needs_publisher or needs_publication_date) or not url or platform == "linkedin" or attempted >= max_attempts:
            continue

        attempted += 1
        try:
            collected = collect_document(url, raw_dir)
            if needs_title:
                record["source_title_checked_at"] = date.today().isoformat()
                updated = True
            if needs_publication_date:
                record["publication_date_checked_at"] = date.today().isoformat()
                updated = True
            page_title = str(collected.get("page_title") or "").strip()
            publisher_author = str(collected.get("publisher_author") or "").strip()
            collected_publication_date = collected.get("publication_date")
            if needs_publication_date and collected_publication_date:
                record["publication_date"] = collected_publication_date
                record.pop("Publication Date", None)
                record.pop("Publication date", None)
                updated = True
            # Publisher-declared page metadata outranks discovery/RSS snippets.
            if needs_title and _usable_page_title(page_title, url) and page_title != title:
                record["source_title"] = page_title
                record.pop("Source title", None)
                updated = True
            if needs_publisher and publisher_author and len(publisher_author) <= 250:
                record["publisher_author"] = publisher_author
                record.pop("Publisher / Author", None)
                updated = True
        except Exception as exc:
            logger.info("Legacy source metadata backfill skipped for %s (%s)", url, type(exc).__name__)
    return records, updated

def run_research(mode="manufacturing", country_searched=None, max_sources_per_industry=5,
                 output_dir="research_output", tavily_api_key=None, gemini_api_key=None,
                 extractor=None, session=None, history_path=None,
                 publish_google_sheets=False, google_sheet_id=None,
                 google_service_account_json=None, source_history_path=None):
    plan = build_research_plan(mode)
    sources = discover_sources(plan.industries, api_key=tavily_api_key, country=country_searched,
                               max_results=max_sources_per_industry, session=session)
    raw_dir = Path(output_dir) / "raw_documents"
    findings, source_rows = [], []
    model = extractor
    if sources and model is None:
        model = GeminiExtractor(api_key=gemini_api_key)

    for source_index, source in enumerate(sources):
        source_row = {
            "Source title": source.get("title"), "Source URL": source.get("url"), "Source platform": source.get("source_platform", "Web"),
            "Publisher / Author": None, "_title_verified": False,
            "Candidate source class (domain heuristic)": source.get("source_class", "Other / unclassified"),
            "Industry searched": source.get("industry"), "Country searched": source.get("country_searched"),
            "Actual geographic scope": None, "Region": None,
            "Publication date": source.get("publication_date") or None,
            "Search result date": source.get("search_published_date"),
            "Relevance status": "Pending automated assessment",
            "Source Credibility Assessment": _source_credibility_assessment(
                source.get("source_class"), source.get("source_platform", "Web")
            ),
        }
        try:
            collected = collect_document(source["url"], raw_dir, session=session)
            source_row["Publisher / Author"] = collected.get("publisher_author")
            document_text = Path(collected["local_path"]).read_text(encoding="utf-8")
            extracted_title = str(collected.get("page_title") or "").strip()
            generic_page_titles = {"previously collected source", "source", "linkedin", "facebook",
                                  "instagram", "sign in", "log in", "login", "access denied"}
            if extracted_title and extracted_title.casefold() not in generic_page_titles and len(extracted_title) > 5:
                source["title"] = extracted_title
                source_row["Source title"] = extracted_title
                source_row["_title_verified"] = True
            source_publication_date = collected.get("publication_date") or source.get("publication_date")
            if source_publication_date:
                source["publication_date"] = source_publication_date
            rows = model.extract(document_text, source)
            for row in rows:
                if not row.get("publication_date") and source_publication_date:
                    row["publication_date"] = source_publication_date
                row["source_url"] = source.get("url")
                row["source_name"] = source.get("title")
                row["source_platform"] = source.get("source_platform", "Web")
                if row["source_platform"] == "LinkedIn" and not row["source_url"]:
                    raise ValueError("LinkedIn finding rejected: original source URL is missing")
                findings.append(row)
            source_row["Relevance status"] = "Relevant — workforce findings extracted" if rows else "Not relevant — no qualifying workforce finding extracted"
            dates = {row.get("publication_date") for row in rows if row.get("publication_date")}
            countries = {row.get("country") for row in rows if row.get("country")}
            regions = {row.get("region") for row in rows if row.get("region")}
            if len(dates) == 1:
                source_row["Publication date"] = next(iter(dates))
            elif source_publication_date:
                source_row["Publication date"] = source_publication_date
            if len(countries) == 1:
                source_row["Actual geographic scope"] = next(iter(countries))
            if len(regions) == 1:
                source_row["Region"] = next(iter(regions))
        except Exception as exc:
            source_row["Relevance status"] = "Unable to assess — extraction failed"
            try:
                host = (urlparse(str(source.get("url") or "")).hostname or "unknown").lower()[:120]
            except ValueError:
                host = "unknown"
            logger.warning(
                "Source assessment failed for source %d (%s): %s",
                source_index + 1, host, _safe_error_summary(exc),
            )
        source_rows.append(source_row)

    if not sources:
        logger.error("Research aborted: no sources discovered; cumulative history and publishing are unchanged.")
        raise RuntimeError("No sources discovered; refusing to update cumulative history or publish.")

    source_assessment_counts = {
        "with_findings": sum(row["Relevance status"].startswith("Relevant —") for row in source_rows),
        "no_findings": sum(row["Relevance status"].startswith("Not relevant —") for row in source_rows),
        "unable_to_assess": sum(row["Relevance status"].startswith("Unable to assess —") for row in source_rows),
    }

    if sources and source_assessment_counts["unable_to_assess"] == len(sources):
        logger.error(
            "Research aborted: all %d discovered sources failed assessment; "
            "cumulative history and publishing are unchanged.",
            len(sources),
        )
        raise RuntimeError(
            "All discovered sources failed assessment; refusing to update cumulative history or publish."
        )

    history_file = history_path or str(Path(output_dir) / "findings_history.jsonl")
    history = update_history(findings, history_file)
    cumulative_history = []
    history_file_path = Path(history_file)
    if history_file_path.exists():
        for line in history_file_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    cumulative_history.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    source_history_file = source_history_path or "data/source_history.jsonl"
    source_history_records = update_source_history(source_rows, source_history_file, historical_findings=cumulative_history)
    # Internal provenance flag is consumed by source_history; keep it out of exports.
    for source_row in source_rows:
        source_row.pop("_title_verified", None)
    source_history_records, metadata_backfill_changed = _backfill_legacy_source_titles(source_history_records, raw_dir)
    if metadata_backfill_changed:
        save_source_history(source_history_records, source_history_file)
    weekly_trends = analyze_weekly_trends(cumulative_history, current_week=history["week_start"])
    opportunity_changes = analyze_opportunity_changes(
        cumulative_history, current_week=history["week_start"], classifier=_opportunity
    )
    output = Path(output_dir) / "Global_Workforce_Intelligence_Report.xlsx"
    export_workbook(findings, source_rows, output, history["new"], history["recurring"], weekly_trends, opportunity_changes)

    google_sheet_url = None
    if publish_google_sheets:
        historical_records = []
        history_path_obj = Path(history_file)
        if history_path_obj.exists():
            for line in history_path_obj.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        historical_records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        google_sheet_url = publish_to_google_sheets(
            findings, source_rows, spreadsheet_id=google_sheet_id,
            service_account_json=google_service_account_json,
            new_findings=history["new"], recurring_findings=history["recurring"],
            history_records=historical_records, source_history_records=source_history_records,
            source_history_path=source_history_file,
        )

    return {
        "mode": plan.mode, "industries": list(plan.industries),
        "sources_discovered": len(sources), "findings_extracted": len(findings),
        "source_assessment_counts": source_assessment_counts,
        "new_findings": len(history["new"]), "recurring_findings": len(history["recurring"]),
        "history_records": history["history_records"], "history_path": history["history_path"],
        "weekly_trends": weekly_trends, "opportunity_changes": opportunity_changes,
        "workbook_path": str(output), "google_sheet_url": google_sheet_url,
        "findings": findings, "sources": source_rows,
    }
