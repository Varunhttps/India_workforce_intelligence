"""Explore existing source pages and backfill publisher titles and publication dates."""
from __future__ import annotations

import argparse
import logging
import os
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .collector import _extract_labeled_publication_date
from .pipeline import _backfill_legacy_source_titles
from .sheet_publisher import load_jsonl_records
from .source_history import save_source_history

logger = logging.getLogger(__name__)
TAVILY_SEARCH_URL = "https://api.tavily.com/search"


def _canonical_url(value: str) -> tuple[str, str, str]:
    parsed = urlsplit(str(value or "").strip())
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    path = (parsed.path.rstrip("/") or "/").casefold()
    return parsed.scheme.casefold(), host, path


def _parse_tavily_date(value):
    """Parse Tavily's ISO/RFC date formats without guessing from retrieval timestamps."""
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        result = parsed.date()
    except ValueError:
        try:
            result = parsedate_to_datetime(text).date()
        except (TypeError, ValueError, OverflowError):
            for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y",
                        "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
                try:
                    result = datetime.strptime(text, fmt).date()
                    break
                except ValueError:
                    result = None
            if result is None:
                return None
    if result > date.today():
        return None
    return result.isoformat()


def backfill_tavily_publication_dates(
    records,
    api_key: str | None = None,
    max_attempts: int = 151,
    session=None,
    timeout: int = 30,
) -> tuple[list[dict], int]:
    """Use Tavily to revisit undated URLs; only accept dates for the exact same page.

    Tavily's published_date is an estimated publish-or-update date. It is stored
    with provenance and only used when the publisher-page collector found no
    explicit publication date. A date from another page on the same domain is
    never copied.
    """
    key = (api_key or os.getenv("TAVILY_API_KEY") or "").strip()
    if not key:
        logger.warning("Tavily backfill skipped: TAVILY_API_KEY is not configured.")
        return records, 0

    client = session or requests.Session()
    attempts = 0
    filled = 0
    for record in records or []:
        if filled + attempts >= max_attempts:
            break
        if record.get("publication_date") or record.get("Publication Date"):
            continue
        url = str(record.get("source_url") or record.get("Source URL") or "").strip()
        scheme, host, _ = _canonical_url(url)
        if scheme not in {"http", "https"} or not host:
            continue
        title = str(record.get("source_title") or record.get("Source title") or "").strip()
        query = f'"{url}"' + (f' "{title}"' if title else "")
        try:
            response = client.post(
                TAVILY_SEARCH_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "query": query,
                    "search_depth": "basic",
                    "topic": "general",
                    "max_results": 5,
                    "include_domains": [host],
                    "include_published_date": True,
                    "include_raw_content": True,
                },
                timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json()
            results = payload.get("results", []) if isinstance(payload, dict) else []
            attempts += 1
            for result in results:
                if not isinstance(result, dict):
                    continue
                result_url = str(result.get("url") or "").strip()
                if _canonical_url(result_url) != (scheme, host, _canonical_url(url)[2]):
                    continue
                # Prefer an explicit date label from Tavily's extracted page text.
                raw_content = str(result.get("raw_content") or result.get("content") or "")
                explicit_date = _extract_labeled_publication_date(raw_content)
                tavily_date = explicit_date or _parse_tavily_date(result.get("published_date"))
                if not tavily_date:
                    continue
                score = result.get("score")
                try:
                    if score is not None and float(score) < 0.70:
                        continue
                except (TypeError, ValueError):
                    continue
                record["publication_date"] = tavily_date
                record["publication_date_source"] = (
                    "Tavily extracted page text (explicit label)"
                    if explicit_date else "Tavily published_date (estimated publish/update)"
                )
                record["publication_date_evidence_url"] = result_url
                record["publication_date_checked_at"] = date.today().isoformat()
                filled += 1
                break
        except Exception as exc:
            attempts += 1
            logger.warning("Tavily date lookup skipped for %s (%s)", url, type(exc).__name__)
    return records, filled


def backfill_source_metadata(
    source_history_path: str | Path = "data/source_history.jsonl",
    raw_dir: str | Path = "research_output/raw_documents",
    max_attempts: int = 151,
    tavily_api_key: str | None = None,
) -> tuple[int, int, int]:
    """Refresh source metadata and use Tavily for dates the publisher collector missed."""
    records = load_jsonl_records(source_history_path, "source history")
    if not records:
        raise RuntimeError("Source history is empty; refusing to publish an empty Source Register.")
    updated, changed = _backfill_legacy_source_titles(records, raw_dir, max_attempts=max_attempts)
    updated, tavily_filled = backfill_tavily_publication_dates(
        updated, api_key=tavily_api_key, max_attempts=max_attempts
    )
    if changed or tavily_filled:
        save_source_history(updated, source_history_path)
    titled = sum(bool(row.get("source_title")) for row in updated)
    dated = sum(bool(row.get("publication_date")) for row in updated)
    return titled, dated, tavily_filled


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill source titles and publication dates from publisher pages and Tavily.")
    parser.add_argument("--source-history-path", default="data/source_history.jsonl")
    parser.add_argument("--raw-dir", default="research_output/raw_documents")
    parser.add_argument("--max-attempts", type=int, default=151)
    parser.add_argument("--tavily-api-key", default=os.getenv("TAVILY_API_KEY"))
    args = parser.parse_args()
    titled, dated, tavily_filled = backfill_source_metadata(
        args.source_history_path, args.raw_dir, args.max_attempts, args.tavily_api_key
    )
    print(
        f"Source metadata backfill complete: {titled} titled records; "
        f"{dated} records with publication dates; {tavily_filled} dates recovered via Tavily."
    )


if __name__ == "__main__":
    main()
