"""Offline demo data loader for the Global Workforce Intelligence dashboard."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from workforce_intelligence.source_history import infer_industry_from_source

ROOT = Path(__file__).resolve().parents[1]
HISTORY_PATH = ROOT / "data" / "findings_history.jsonl"
SOURCE_HISTORY_PATH = ROOT / "data" / "source_history.jsonl"


def _display_date(value):
    """Format a verified publication date for the offline dashboard; leave unknown dates blank."""
    if not value:
        return ""
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y%m%d", "%d%m%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return ""


def _observation_weeks(value, fallback_dates=None):
    """Return distinct ISO Monday dates for internal trend calculations."""
    if value is None:
        values = []
    elif isinstance(value, str):
        values = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        values = [str(part).strip() for part in value if str(part).strip()]
    else:
        values = [str(value).strip()]

    weeks = set()
    for item in values:
        try:
            day = date.fromisoformat(str(item)[:10])
            weeks.add((day - timedelta(days=day.weekday())).isoformat())
        except (TypeError, ValueError):
            continue
    if not weeks:
        for item in fallback_dates or []:
            if not item:
                continue
            try:
                day = date.fromisoformat(str(item)[:10])
                weeks.add((day - timedelta(days=day.weekday())).isoformat())
            except (TypeError, ValueError):
                continue
    return sorted(weeks)

def load_demo_findings(path=HISTORY_PATH, source_history_path=SOURCE_HISTORY_PATH):
    """Load committed findings and source metadata as a read-only demo snapshot."""
    records = []
    source_metadata = {}
    source_path = Path(source_history_path)
    if source_path.exists():
        with source_path.open("r", encoding="utf-8") as source_stream:
            for line in source_stream:
                if not line.strip():
                    continue
                try:
                    source = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(source, dict) and source.get("source_url"):
                    source_metadata[source["source_url"]] = source
    path = Path(path)
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            weeks = _observation_weeks(
                item.get("weeks_seen"),
                fallback_dates=[item.get("first_seen_week"), item.get("last_seen_week"), item.get("first_seen"), item.get("last_seen")],
            )
            source = source_metadata.get(item.get("source_url") or "", {})
            industry = item.get("industry") or source.get("industry")
            if not industry or industry == "Unclassified":
                inferred = infer_industry_from_source(item.get("source_name") or source.get("source_title"), item.get("source_url"))
                industry = inferred if inferred != "Unclassified" else "Needs source review"
            records.append({
                "Industry": industry,
                "Sub-industry": item.get("sub_industry") or "",
                "Identified Problem": item.get("problem_type") or "Unclassified",
                "Problem Description": item.get("description") or "",
                "Country": item.get("country") or "Not specified",
                "Region": item.get("region") or "Not specified",
                "Source Name": item.get("source_name") or "",
                "Source URL": item.get("source_url") or "",
                "Source Platform": item.get("source_platform") or "Web",
                "Publication Date": _display_date(item.get("publication_date") or source.get("publication_date")),
                "First Seen": item.get("first_seen") or "",
                "Last Seen": item.get("last_seen") or "",
                "Observation Weeks": ", ".join(weeks),
                "Weeks Seen": len(weeks),
                "Occurrences": item.get("occurrences") or 1,
            })
    return records


def build_emerging_challenge_chart_data(records, top_n=10):
    """Return ranked challenge counts and a truthful trend caption from dated observations."""
    from collections import Counter, defaultdict

    overall_counts = Counter()
    monthly_counts = defaultdict(Counter)
    for record in records or []:
        if not isinstance(record, dict):
            continue
        problem = str(record.get("Identified Problem") or "Unclassified").strip() or "Unclassified"
        overall_counts[problem] += 1
        weeks = _observation_weeks(record.get("Observation Weeks"))
        if not weeks:
            fallback_date = record.get("Last Seen") or record.get("First Seen")
            weeks = _observation_weeks(None, fallback_dates=[fallback_date])
        for week in weeks:
            monthly_counts[week[:7]][problem] += 1

    months = sorted(monthly_counts)
    has_comparison = False
    rank_by_change = False

    def month_number(month):
        year, month_value = month.split("-")
        return int(year) * 12 + int(month_value)

    last_four = months[-4:]
    last_two = months[-2:]
    if len(last_four) == 4 and all(
        month_number(next_month) - month_number(previous_month) == 1
        for previous_month, next_month in zip(last_four, last_four[1:])
    ):
        recent = Counter()
        prior = Counter()
        for month in last_four[-2:]:
            recent.update(monthly_counts[month])
        for month in last_four[:2]:
            prior.update(monthly_counts[month])
        changes = {problem: recent.get(problem, 0) - prior.get(problem, 0)
                   for problem in set(recent) | set(prior)}
        has_comparison = True
        period = "increase across the latest two months versus the preceding two months"
    elif len(last_two) == 2 and month_number(last_two[-1]) - month_number(last_two[-2]) == 1:
        recent = monthly_counts[months[-1]]
        prior = monthly_counts[months[-2]]
        changes = {problem: recent.get(problem, 0) - prior.get(problem, 0)
                   for problem in set(recent) | set(prior)}
        has_comparison = True
        period = "increase in the latest month versus the previous month"
    elif months:
        recent = monthly_counts[months[-1]]
        changes = {}
        period = (
            "calendar month gaps prevent comparison; ranked by latest month counts"
            if len(months) >= 2
            else "only one month of observations; ranked by counts (no trend inferred)"
        )
    else:
        recent = overall_counts
        changes = {}
        period = "no observation dates available; ranked by overall counts"

    if has_comparison:
        increasing = [problem for problem, delta in changes.items() if delta > 0]
        if increasing:
            increasing.sort(key=lambda problem: (-changes[problem], -recent.get(problem, 0), problem.lower()))
            chosen = increasing[:max(1, int(top_n))]
            rank_by_change = True
            caption = "Ranked by " + period
        else:
            chosen = sorted(recent, key=lambda problem: (-recent[problem], problem.lower()))[:max(1, int(top_n))]
            caption = "No challenges increased in the comparison period; ranked by recent counts"
    else:
        chosen = sorted(recent, key=lambda problem: (-recent[problem], problem.lower()))[:max(1, int(top_n))]
        caption = period

    rows = []
    for problem in chosen:
        count = int(recent.get(problem, 0))
        delta = int(changes[problem]) if has_comparison else None
        label = f"{count} (Δ {delta:+d})" if delta is not None else str(count)
        rows.append({
            "Challenge": problem,
            "Weekly observations": count,
            "Change": delta,
            "Rank score": int(changes[problem]) if rank_by_change else count,
            "Label": label,
        })
    # Preserve the selected ranking: rising challenges are ordered by delta; fallbacks by counts.
    return rows, caption
