"""Refresh source titles, publishers and publication dates from publisher pages only."""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .pipeline import _backfill_legacy_source_titles
from .sheet_publisher import load_jsonl_records
from .source_history import save_source_history

logger = logging.getLogger(__name__)


def backfill_source_metadata(
    source_history_path: str | Path = "data/source_history.jsonl",
    raw_dir: str | Path = "research_output/raw_documents",
    max_attempts: int = 151,
) -> tuple[int, int]:
    """Refresh source metadata directly from publisher pages; never infer dates from search providers."""
    records = load_jsonl_records(source_history_path, "source history")
    if not records:
        raise RuntimeError("Source history is empty; refusing to publish an empty Source Register.")
    updated, changed = _backfill_legacy_source_titles(records, raw_dir, max_attempts=max_attempts)
    if changed:
        save_source_history(updated, source_history_path)
    titled = sum(bool(row.get("source_title")) for row in updated)
    dated = sum(bool(row.get("publication_date")) for row in updated)
    return titled, dated


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill source titles and publication dates from publisher pages.")
    parser.add_argument("--source-history-path", default="data/source_history.jsonl")
    parser.add_argument("--raw-dir", default="research_output/raw_documents")
    parser.add_argument("--max-attempts", type=int, default=151)
    args = parser.parse_args()
    titled, dated = backfill_source_metadata(
        args.source_history_path, args.raw_dir, args.max_attempts
    )
    print(
        f"Source metadata backfill complete: {titled} titled records; "
        f"{dated} records with publication dates."
    )


if __name__ == "__main__":
    main()
