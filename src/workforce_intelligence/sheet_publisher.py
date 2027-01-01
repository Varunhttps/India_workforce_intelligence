"""Publish validated cumulative research histories to Google Sheets.

This module is intended to run as a separate, post-validation workflow step.
It deliberately does not rewrite local history files during publication.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .google_sheets import publish_to_google_sheets


def load_jsonl_records(path: str | Path, label: str) -> list[dict]:
    """Read a JSONL file and fail closed on missing, malformed, or non-object records."""
    file_path = Path(path)
    if not file_path.is_file():
        raise RuntimeError(f"Missing {label} file: {file_path}")

    records = []
    for line_number, line in enumerate(file_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{file_path}:{line_number}: invalid JSON") from exc
        if not isinstance(record, dict):
            raise RuntimeError(f"{file_path}:{line_number}: record must be a JSON object")
        records.append(record)
    return records


def validate_finding_history(records: list[dict]) -> None:
    """Reject cumulative finding records without stable identity or source provenance."""
    seen_keys = set()
    for index, record in enumerate(records, 1):
        finding_key = record.get("finding_key")
        source_url = record.get("source_url")
        if not isinstance(finding_key, str) or not finding_key.strip():
            raise RuntimeError(
                f"Findings history record {index} must have a non-empty string finding_key; "
                "spreadsheet left unchanged."
            )
        if not isinstance(source_url, str) or not source_url.strip():
            raise RuntimeError(
                f"Findings history record {index} must have a non-empty string source_url; "
                "spreadsheet left unchanged."
            )
        normalized_key = finding_key.strip()
        if normalized_key in seen_keys:
            raise RuntimeError(
                f"Findings history contains duplicate finding_key at record {index}; "
                "spreadsheet left unchanged."
            )
        seen_keys.add(normalized_key)


def publish_validated_history(history_path: str | Path, source_history_path: str | Path) -> str:
    """Publish only non-empty, structurally valid cumulative histories.

    The caller must run generated-history validation and regression tests first.
    Empty histories are rejected to avoid accidentally clearing a populated sheet.
    """
    findings = load_jsonl_records(history_path, "findings history")
    sources = load_jsonl_records(source_history_path, "source history")
    if not findings:
        raise RuntimeError("Refusing to publish empty findings history; spreadsheet left unchanged.")
    if not sources:
        raise RuntimeError("Refusing to publish empty source history; spreadsheet left unchanged.")
    if any(not (record.get("source_url") or record.get("Source URL")) for record in sources):
        raise RuntimeError("Source history contains a record without a URL; spreadsheet left unchanged.")
    validate_finding_history(findings)

    return publish_to_google_sheets(
        [],
        [],
        history_records=findings,
        source_history_records=sources,
        # The publisher merges dates from the live Source Register in-memory.
        # Avoid mutating files after the workflow's test gate.
        source_history_path=None,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish validated cumulative research histories.")
    parser.add_argument("--history-path", default="data/findings_history.jsonl")
    parser.add_argument("--source-history-path", default="data/source_history.jsonl")
    args = parser.parse_args()
    url = publish_validated_history(args.history_path, args.source_history_path)
    print(f"Google Sheet updated: {url}")


if __name__ == "__main__":
    main()
