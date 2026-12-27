"""Append-only, deduplicated finding history with week-level tracking."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def finding_key(row):
    parts = (_clean(row.get("problem_type")), _clean(row.get("description")),
             _clean(row.get("country")), _clean(row.get("industry")),
             _clean(row.get("source_url")))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def week_start(value):
    """Return ISO Monday for supported input dates (ISO, DD-MM-YYYY, compact, slash)."""
    text = str(value).strip()
    day = None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d%m%Y", "%Y%m%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            day = datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text, fmt).date()
            break
        except ValueError:
            continue
    if day is None:
        day = date.fromisoformat(text[:10])
    return (day - timedelta(days=day.weekday())).isoformat()


def update_history(findings, history_path, observed_at=None):
    path = Path(history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    observed = observed_at or datetime.now(timezone.utc).date().isoformat()
    current_week = week_start(observed)
    existing = {}
    if path.exists():
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: invalid JSON in findings history") from exc
            if not isinstance(item, dict):
                raise ValueError(f"{path}:{line_number}: findings history record must be a JSON object")
            key = item.get("finding_key")
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"{path}:{line_number}: findings history record must have a non-empty string finding_key")
            first = item.get("first_seen") or observed
            last = item.get("last_seen") or first
            try:
                first_week = week_start(first)
                last_week = week_start(last)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{line_number}: findings history record has an invalid first_seen or last_seen date") from exc

            stored_first_week = item.get("first_seen_week") or first_week
            stored_last_week = item.get("last_seen_week") or last_week
            try:
                first_week = week_start(stored_first_week)
                last_week = week_start(stored_last_week)
                weeks_seen = item.get("weeks_seen", [first_week, last_week])
                if not isinstance(weeks_seen, list) or any(not isinstance(value, str) or not value.strip() for value in weeks_seen):
                    raise ValueError("weeks_seen must be a list of non-empty date strings")
                normalized_weeks = sorted({week_start(value) for value in weeks_seen} | {first_week, last_week})
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{line_number}: findings history record has invalid week metadata") from exc

            item["finding_key"] = key.strip()
            item["first_seen"] = first
            item["last_seen"] = last
            item["first_seen_week"] = first_week
            item["last_seen_week"] = last_week
            item["weeks_seen"] = normalized_weeks
            existing[key.strip()] = item

    new_findings, recurring_findings = [], []
    seen_this_run = set()
    for index, finding in enumerate(findings or [], 1):
        if not isinstance(finding, dict):
            raise ValueError(f"finding input record {index} must be a JSON object")
        source_url = finding.get("source_url")
        if not isinstance(source_url, str) or not source_url.strip():
            raise ValueError(f"finding input record {index} must have a non-empty string source_url")
        finding = dict(finding)
        finding["source_url"] = source_url.strip()
        key = finding_key(finding)
        if key in seen_this_run:
            continue
        seen_this_run.add(key)
        prior = existing.get(key)
        if prior:
            prior["last_seen"] = observed
            prior["last_seen_week"] = current_week
            prior["occurrences"] = int(prior.get("occurrences", 1)) + 1
            prior["weeks_seen"] = sorted(set(prior.get("weeks_seen", [])) | {current_week})
            prior["latest_description"] = finding.get("description")
            prior["latest_source_name"] = finding.get("source_name")
            prior["latest_source_url"] = finding.get("source_url")
            # Preserve newly recovered metadata without erasing an existing value.
            for field in ("publication_date", "sub_industry", "publisher_author"):
                if finding.get(field):
                    prior[field] = finding[field]
            recurring_findings.append({**finding, "history_status": "Recurring",
                                       "weekly_status": "New this week" if prior["first_seen_week"] == current_week else "Recurring this week",
                                       "first_seen": prior["first_seen"], "last_seen": observed,
                                       "first_seen_week": prior["first_seen_week"],
                                       "last_seen_week": current_week,
                                       "weeks_seen": prior["weeks_seen"],
                                       "occurrences": prior["occurrences"]})
        else:
            item = {"finding_key": key, "first_seen": observed, "last_seen": observed,
                    "first_seen_week": current_week, "last_seen_week": current_week,
                    "weeks_seen": [current_week], "occurrences": 1,
                    "problem_type": finding.get("problem_type"),
                    "description": finding.get("description"), "country": finding.get("country"),
                    "region": finding.get("region"), "industry": finding.get("industry"),
                    "sub_industry": finding.get("sub_industry"),
                    "publication_date": finding.get("publication_date"),
                    "publisher_author": finding.get("publisher_author"),
                    "source_name": finding.get("source_name"), "source_url": finding.get("source_url"),
                    "source_platform": finding.get("source_platform")}
            existing[key] = item
            new_findings.append({**finding, "history_status": "New",
                                 "weekly_status": "New this week",
                                 "first_seen": observed, "last_seen": observed,
                                 "first_seen_week": current_week, "last_seen_week": current_week,
                                 "weeks_seen": [current_week], "occurrences": 1})

    # Missing from this run does not mean resolved; retain the original last_seen date.
    content = "".join(json.dumps(existing[key], ensure_ascii=False, sort_keys=True) + "\n"
                      for key in sorted(existing))
    path.write_text(content, encoding="utf-8")
    return {"new": new_findings, "recurring": recurring_findings,
            "history_records": len(existing), "history_path": str(path),
            "week_start": current_week}
