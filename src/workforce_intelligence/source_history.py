"""Persistent, append-only source register history."""
from __future__ import annotations

import json
from pathlib import Path
from datetime import date


def infer_industry_from_source(source_title, source_url):
    """Infer only clear industries named in a source title or URL; never guess from publisher alone."""
    from urllib.parse import unquote

    text = unquote(f"{source_title or ''} {source_url or ''}").casefold().replace("-", " ").replace("_", " ")
    rules = (
        (("semiconductor", "chip manufacturing", "wafer fab"), "Semiconductor manufacturing"),
        (("electronic chemicals", "chemicals materials", "chemical materials"), "Chemicals manufacturing"),
        (("food and beverage", "food beverage", "food processing", "food manufacturing"), "Food and beverage manufacturing"),
        (("banking", "financial services", "banking annual review"), "Banking and financial services"),
        (("construction", "construction labor", "construction workforce"), "Construction"),
        (("mining", "mining workforce"), "Mining"),
        (("cyber shortage", "cybersecurity", "cyber security"), "Cybersecurity"),
        (("azure outage", "cloud computing", "information technology", " it services "), "Information technology"),
        (("manufactur", "factory", "robot adoption", "production worker"), "Manufacturing"),
        (("global workforce", "workforce of the future", "talent shortage", "many hands", "pacnews"), "Cross-industry"),
    )
    for terms, industry in rules:
        if any(term in text for term in terms):
            return industry
    return "Unclassified"


def update_source_history(sources, history_path, observed_at=None, historical_findings=None):
    path = Path(history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    today = observed_at or date.today().isoformat()
    records = {}
    if path.exists():
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: invalid JSON in existing source history") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_number}: source history record must be a JSON object")
            url = row.get("source_url")
            if not isinstance(url, str) or not url.strip():
                raise ValueError(f"{path}:{line_number}: source history record must have a non-empty string source_url")
            url = url.strip()
            row["source_url"] = url
            records[url] = row
    # Reuse explicit finding classifications/dates for the same source URL.
    finding_metadata_by_url = {}
    for finding in historical_findings or []:
        url = finding.get("source_url")
        if not url:
            continue
        current = finding_metadata_by_url.setdefault(url, {"industries": set(), "dates": set()})
        if finding.get("industry"):
            current["industries"].add(str(finding["industry"]).strip())
        if finding.get("publication_date"):
            current["dates"].add(str(finding["publication_date"]).strip())

    # Backfill legacy records from matching findings, then from explicit title/URL signals.
    for url, row in records.items():
        metadata = finding_metadata_by_url.get(url, {})
        industries = metadata.get("industries", set())
        dates = metadata.get("dates", set())
        if not row.get("industry"):
            row["industry"] = next(iter(industries)) if len(industries) == 1 else infer_industry_from_source(row.get("source_title"), url)
        if not row.get("publication_date") and len(dates) == 1:
            row["publication_date"] = next(iter(dates))

    # Bootstrap from retained finding history if this source register is new.
    for old in historical_findings or []:
        url = old.get("source_url")
        if url and url not in records:
            records[url] = {
                "source_url": url,
                "source_title": old.get("source_name") or "Previously collected source",
                "source_platform": old.get("source_platform") or "Web",
                "publisher_author": old.get("publisher_author"),
                "industry": old.get("industry"),
                "publication_date": old.get("publication_date"),
                "first_found_date": old.get("first_seen") or today,
            }
    for index, source in enumerate(sources or [], 1):
        if not isinstance(source, dict):
            raise ValueError(f"source history input record {index} must be a JSON object")
        url = source.get("Source URL")
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"source history input record {index} must have a non-empty string Source URL")
        url = url.strip()
        prior = records.get(url, {})
        records[url] = {
            **prior,
            "source_url": url,
            "source_title": (
                source.get("Source title")
                if source.get("_title_verified") or not prior.get("source_title")
                else prior.get("source_title")
            ),
            "source_platform": source.get("Source platform") or prior.get("source_platform") or "Web",
            "publisher_author": source.get("Publisher / Author") or prior.get("publisher_author"),
            "industry": source.get("Industry searched") or prior.get("industry")
                        or (next(iter(finding_metadata_by_url[url]["industries"]))
                            if len(finding_metadata_by_url.get(url, {}).get("industries", set())) == 1
                            else infer_industry_from_source(source.get("Source title") or prior.get("source_title"), url)),
            "publication_date": source.get("Publication date") or source.get("publication_date")
                                or prior.get("publication_date")
                                or (next(iter(finding_metadata_by_url[url]["dates"]))
                                    if len(finding_metadata_by_url.get(url, {}).get("dates", set())) == 1 else None),
            # Keep the original first-discovered date; never refresh it on later runs.
            "first_found_date": prior.get("first_found_date") or today,
        }
    path.write_text(
        "".join(json.dumps(records[url], ensure_ascii=False, sort_keys=True) + "\n" for url in sorted(records)),
        encoding="utf-8",
    )
    return list(records.values())


def save_source_history(records, history_path):
    """Persist merged source-history records without changing their first-found dates."""
    path = Path(history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    by_url = {}
    for index, record in enumerate(records or [], 1):
        if not isinstance(record, dict):
            raise ValueError(f"source history input record {index} must be a JSON object")
        url = record.get("source_url") or record.get("Source URL")
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"source history input record {index} must have a non-empty string source_url")
        url = url.strip()
        normalized = dict(record)
        normalized["source_url"] = url
        normalized.pop("Source URL", None)
        by_url[url] = normalized
    path.write_text(
        "".join(json.dumps(by_url[url], ensure_ascii=False, sort_keys=True) + "\n" for url in sorted(by_url)),
        encoding="utf-8",
    )
    return list(by_url.values())
