import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workforce_intelligence.sheet_publisher import load_jsonl_records, publish_validated_history


class SheetPublisherTests(unittest.TestCase):
    def _write_jsonl(self, path, records):
        path.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )

    def test_load_jsonl_skips_blank_lines_and_reads_objects(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text('{"id": 1}\n\n{"id": 2}\n', encoding="utf-8")
            self.assertEqual(load_jsonl_records(path, "history"), [{"id": 1}, {"id": 2}])

    def test_load_jsonl_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "Missing history file"):
                load_jsonl_records(Path(tmp) / "missing.jsonl", "history")

    def test_load_jsonl_rejects_invalid_json_and_non_object_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text('{"ok": true}\nnot-json\n', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
                load_jsonl_records(path, "history")
            path.write_text('[1, 2]\n', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "JSON object"):
                load_jsonl_records(path, "history")

    def test_empty_history_refuses_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings = Path(tmp) / "findings.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            findings.write_text("", encoding="utf-8")
            self._write_jsonl(sources, [{"source_url": "https://example.com/source"}])
            with patch("workforce_intelligence.sheet_publisher.publish_to_google_sheets") as publish:
                with self.assertRaisesRegex(RuntimeError, "empty findings history"):
                    publish_validated_history(findings, sources)
                publish.assert_not_called()

    def test_empty_source_history_refuses_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings = Path(tmp) / "findings.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            self._write_jsonl(findings, [{"source_url": "https://example.com/source"}])
            sources.write_text("", encoding="utf-8")
            with patch("workforce_intelligence.sheet_publisher.publish_to_google_sheets") as publish:
                with self.assertRaisesRegex(RuntimeError, "empty source history"):
                    publish_validated_history(findings, sources)
                publish.assert_not_called()

    def test_source_history_without_url_refuses_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings = Path(tmp) / "findings.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            self._write_jsonl(findings, [{"source_url": "https://example.com/finding"}])
            self._write_jsonl(sources, [{"source_title": "Missing URL"}])
            with patch("workforce_intelligence.sheet_publisher.publish_to_google_sheets") as publish:
                with self.assertRaisesRegex(RuntimeError, "without a URL"):
                    publish_validated_history(findings, sources)
                publish.assert_not_called()

    def test_invalid_finding_identity_or_provenance_refuses_publication(self):
        invalid_records = [
            ({"source_url": "https://example.com/finding"}, "finding_key"),
            ({"finding_key": "stable-key"}, "source_url"),
            ({"finding_key": "   ", "source_url": "https://example.com/finding"}, "finding_key"),
            ({"finding_key": "stable-key", "source_url": "   "}, "source_url"),
        ]
        for record, missing_field in invalid_records:
            with self.subTest(missing_field=missing_field, record=record):
                with tempfile.TemporaryDirectory() as tmp:
                    findings = Path(tmp) / "findings.jsonl"
                    sources = Path(tmp) / "sources.jsonl"
                    self._write_jsonl(findings, [record])
                    self._write_jsonl(sources, [{"source_url": "https://example.com/source"}])
                    with patch("workforce_intelligence.sheet_publisher.publish_to_google_sheets") as publish:
                        with self.assertRaisesRegex(RuntimeError, missing_field):
                            publish_validated_history(findings, sources)
                        publish.assert_not_called()

    def test_duplicate_finding_keys_refuse_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings = Path(tmp) / "findings.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            self._write_jsonl(findings, [
                {"finding_key": "same-key", "source_url": "https://example.com/one"},
                {"finding_key": "same-key", "source_url": "https://example.com/two"},
            ])
            self._write_jsonl(sources, [{"source_url": "https://example.com/source"}])
            with patch("workforce_intelligence.sheet_publisher.publish_to_google_sheets") as publish:
                with self.assertRaisesRegex(RuntimeError, "duplicate finding_key"):
                    publish_validated_history(findings, sources)
                publish.assert_not_called()

    def test_valid_history_publishes_cumulative_records_without_mutating_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings = Path(tmp) / "findings.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            finding_records = [
                {"finding_key": "one", "source_url": "https://example.com/one"},
                {"finding_key": "two", "source_url": "https://example.com/two"},
            ]
            source_records = [
                {"source_url": "https://example.com/one", "first_found_date": "2026-11-02"},
                {"source_url": "https://example.com/two", "first_found_date": "2026-11-09"},
            ]
            self._write_jsonl(findings, finding_records)
            self._write_jsonl(sources, source_records)
            findings_before = findings.read_text(encoding="utf-8")
            sources_before = sources.read_text(encoding="utf-8")
            with patch(
                "workforce_intelligence.sheet_publisher.publish_to_google_sheets",
                return_value="https://docs.google.com/spreadsheets/d/test",
            ) as publish:
                url = publish_validated_history(findings, sources)
            self.assertEqual(url, "https://docs.google.com/spreadsheets/d/test")
            publish.assert_called_once_with(
                [],
                [],
                history_records=finding_records,
                source_history_records=source_records,
                source_history_path=None,
            )
            self.assertEqual(findings.read_text(encoding="utf-8"), findings_before)
            self.assertEqual(sources.read_text(encoding="utf-8"), sources_before)


if __name__ == "__main__":
    unittest.main()
