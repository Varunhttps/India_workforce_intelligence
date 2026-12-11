"""Evidence-based completion of dashboard Source Register metadata."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pandas as pd

from workforce_intelligence.source_history import infer_industry_from_source


def _clean(value):
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _normalize_source_url(value):
    """Normalize harmless URL differences while preserving the actual displayed URL."""
    raw = _clean(value)
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").casefold()
        if not host:
            return raw.rstrip("/").casefold()
        if host.startswith("www."):
            host = host[4:]
        path = parsed.path.rstrip("/") or "/"
        ignored = {"fbclid", "gclid", "mc_cid", "mc_eid"}
        query = urlencode(sorted(
            (key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in ignored
        ))
        return urlunsplit((parsed.scheme.casefold() or "https", host, path, query, ""))
    except (TypeError, ValueError):
        return raw.rstrip("/").casefold()


def _load_source_history(path):
    """Read committed source metadata; malformed lines are skipped safely."""
    records = {}
    source_path = Path(path)
    if not source_path.exists():
        return records
    with source_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            key = _normalize_source_url(record.get("source_url") or record.get("Source URL"))
            if key:
                records.setdefault(key, []).append(record)
    return records


def complete_source_register_metadata(sources, findings, source_history_path=None):
    """Fill blank industry/date fields from matching findings and source history.

    Existing values are preserved. Publication dates are only copied from explicit
    publication_date fields; access/first-found dates are never substituted.
    Ambiguous industry matches remain flagged for human review.
    """
    frame = sources.copy()
    if frame.empty:
        return frame

    findings_by_url = {}
    if findings is not None and not findings.empty and "Source URL" in findings.columns:
        for _, row in findings.iterrows():
            key = _normalize_source_url(row.get("Source URL"))
            if not key:
                continue
            entry = findings_by_url.setdefault(key, {"industries": set(), "dates": set()})
            industry = _clean(row.get("Industry"))
            publication_date = _clean(row.get("Publication Date"))
            if industry and industry.casefold() != "unclassified":
                entry["industries"].add(industry)
            if publication_date:
                entry["dates"].add(publication_date)

    history_by_url = _load_source_history(source_history_path) if source_history_path else {}

    for index, row in frame.iterrows():
        key = _normalize_source_url(row.get("Source URL"))
        history_records = history_by_url.get(key, [])
        current_industry = _clean(row.get("Industry"))
        if not current_industry:
            history_industries = {
                _clean(item.get("industry")) for item in history_records
                if _clean(item.get("industry"))
                and _clean(item.get("industry")).casefold() not in {"unclassified", "needs source review"}
            }
            finding_industries = findings_by_url.get(key, {}).get("industries", set())
            candidates = history_industries or finding_industries
            if len(candidates) == 1:
                frame.at[index, "Industry"] = next(iter(candidates))
            elif len(candidates) > 1:
                frame.at[index, "Industry"] = "Needs source review"
            else:
                inferred = infer_industry_from_source(row.get("Source Title"), row.get("Source URL"))
                frame.at[index, "Industry"] = inferred if inferred != "Unclassified" else "Needs source review"

        if not _clean(row.get("Publication Date")):
            history_dates = {
                _clean(item.get("publication_date")) for item in history_records
                if _clean(item.get("publication_date"))
            }
            finding_dates = findings_by_url.get(key, {}).get("dates", set())
            dates = history_dates or finding_dates
            if len(dates) == 1:
                frame.at[index, "Publication Date"] = next(iter(dates))
    return frame
