import tempfile
import json
import unittest

import requests
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from workforce_intelligence.pipeline import run_research, _safe_error_summary

class FakeExtractor:
    def extract(self, text, source):
        return [{"problem_type": "Labour shortage", "description": "Unfilled production roles.", "country": "Germany", "region": "Bavaria", "publication_date": "2026-08", "source_name": source["title"], "source_url": source["url"]}]

class DiagnosticExtractor:
    def extract(self, text, source):
        if source["title"].startswith("Fail"):
            raise RuntimeError("sensitive error detail should not be logged")
        return []

class PipelineTests(unittest.TestCase):
    @patch("workforce_intelligence.pipeline.publish_to_google_sheets", return_value="https://docs.google.com/spreadsheets/d/test")
    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_google_sheets_publisher_receives_cumulative_history(self, discover, collect, publish):
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [{
                "title": "Current report", "url": "https://example.org/current",
                "industry": "Manufacturing", "source_platform": "Web",
            }]
            collect.return_value = {"local_path": str(document)}
            history = Path(tmp) / "history.jsonl"
            history.write_text(
                json.dumps({
                    "finding_key": "historical-payroll-gap",
                    "problem_type": "Payroll forecasting gap",
                    "description": "Historical finding",
                    "industry": "Manufacturing",
                    "source_name": "Old report",
                    "source_url": "https://example.org/old",
                    "source_platform": "Web",
                }) + "\n",
                encoding="utf-8",
            )
            result = run_research(
                output_dir=tmp, extractor=FakeExtractor(), history_path=str(history),
                publish_google_sheets=True, google_sheet_id="sheet-id",
                google_service_account_json="{}",
                source_history_path=str(Path(tmp) / "sources.jsonl"),
            )
            self.assertEqual(result["google_sheet_url"], "https://docs.google.com/spreadsheets/d/test")
            kwargs = publish.call_args.kwargs
            self.assertIn("Payroll forecasting gap", [record["problem_type"] for record in kwargs["history_records"]])
            self.assertIn("new_findings", kwargs)
            self.assertIn("recurring_findings", kwargs)
            self.assertIn("opportunity_changes", result)
            self.assertTrue(result["opportunity_changes"])

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_partial_source_failure_keeps_successful_findings(self, discover, collect):
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Verified workforce research text.", encoding="utf-8")
            discover.return_value = [
                {"title": "Unavailable publisher report", "url": "https://unavailable.example/report", "industry": "Manufacturing"},
                {"title": "Accessible publisher report", "url": "https://accessible.example/report", "industry": "Manufacturing"},
            ]
            collect.side_effect = [
                requests.HTTPError("temporary publisher failure"),
                {"local_path": str(document)},
            ]
            history = Path(tmp) / "history.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            result = run_research(
                output_dir=tmp, extractor=FakeExtractor(),
                history_path=str(history), source_history_path=str(sources),
            )
            self.assertEqual(result["sources_discovered"], 2)
            self.assertEqual(result["findings_extracted"], 1)
            self.assertEqual(result["source_assessment_counts"], {
                "with_findings": 1, "no_findings": 0, "unable_to_assess": 1,
            })
            self.assertTrue(history.exists())
            saved = [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["source_url"], "https://accessible.example/report")

    def test_safe_error_summary_includes_status_without_raw_message(self):
        class APIError(RuntimeError):
            code = 403
            status = "PERMISSION_DENIED"
        error = APIError("private token or prompt content")
        summary = _safe_error_summary(error)
        self.assertEqual(summary, "APIError (HTTP 403; authentication_or_permission)")
        self.assertNotIn("private token", summary)

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_all_sources_failed_assessment_aborts_before_history_update(self, discover, collect):
        class FailingExtractor:
            def extract(self, text, source):
                error = RuntimeError("sensitive provider response must not be logged")
                error.code = 403
                error.status = "PERMISSION_DENIED"
                raise error

        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [
                {"title": "Report one", "url": "https://one.example/report", "industry": "Manufacturing"},
                {"title": "Report two", "url": "https://two.example/report", "industry": "Manufacturing"},
            ]
            collect.return_value = {"local_path": str(document)}
            history = Path(tmp) / "history.jsonl"
            sources = Path(tmp) / "sources.jsonl"
            with self.assertLogs("workforce_intelligence.pipeline", level="WARNING") as logs:
                with self.assertRaisesRegex(RuntimeError, "refusing to update cumulative history"):
                    run_research(
                        output_dir=tmp, extractor=FailingExtractor(),
                        history_path=str(history), source_history_path=str(sources),
                    )
            self.assertIn("HTTP 403", logs.output[0])
            self.assertIn("authentication_or_permission", logs.output[0])
            self.assertNotIn("sensitive provider response", logs.output[0])
            self.assertFalse(history.exists())
            self.assertFalse(sources.exists())

    @patch("workforce_intelligence.pipeline.discover_sources", return_value=[])
    def test_empty_discovery_aborts_without_changing_existing_history(self, discover):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            original = json.dumps({"finding_key": "keep-me", "source_url": "https://example.org/old"}) + "\n"
            history.write_text(original, encoding="utf-8")
            sources = Path(tmp) / "sources.jsonl"
            with self.assertRaisesRegex(RuntimeError, "No sources discovered"):
                run_research(
                    output_dir=tmp, history_path=str(history),
                    source_history_path=str(sources), publish_google_sheets=True,
                    google_sheet_id="sheet-id", google_service_account_json="{}",
                )
            self.assertEqual(history.read_text(encoding="utf-8"), original)
            self.assertFalse(sources.exists())

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_source_assessment_counts_distinguish_empty_from_failed(self, discover, collect):
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [
                {"title": "Fail report", "url": "https://failed.example/report", "industry": "Manufacturing"},
                {"title": "Empty report", "url": "https://empty.example/report", "industry": "Manufacturing"},
            ]
            collect.return_value = {"local_path": str(document)}
            with self.assertLogs("workforce_intelligence.pipeline", level="WARNING") as logs:
                result = run_research(
                    output_dir=tmp, extractor=DiagnosticExtractor(),
                    history_path=str(Path(tmp) / "history.jsonl"),
                    source_history_path=str(Path(tmp) / "sources.jsonl"),
                )
            self.assertEqual(result["source_assessment_counts"], {
                "with_findings": 0, "no_findings": 1, "unable_to_assess": 1,
            })
            self.assertEqual(result["sources"][0]["Relevance status"], "Unable to assess — extraction failed")
            self.assertEqual(result["sources"][1]["Relevance status"], "Not relevant — no qualifying workforce finding extracted")
            self.assertIn("RuntimeError", logs.output[0])
            self.assertIn("failed.example", logs.output[0])
            self.assertNotIn("sensitive error detail", logs.output[0])

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_end_to_end_export_separates_search_date(self, discover, collect):
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [{"title": "Manufacturing workforce report", "url": "https://example.org/report", "industry": "Automotive manufacturing", "country_searched": None, "search_published_date": "2026-09-10"}]
            collect.return_value = {"local_path": str(document)}
            result = run_research(
                output_dir=tmp, extractor=FakeExtractor(),
                history_path=str(Path(tmp) / "history.jsonl"),
                source_history_path=str(Path(tmp) / "sources.jsonl"),
            )
            self.assertEqual(result["findings_extracted"], 1)
            self.assertEqual(result["source_assessment_counts"], {
                "with_findings": 1, "no_findings": 0, "unable_to_assess": 0,
            })
            self.assertIn("opportunity_changes", result)
            workbook = load_workbook(result["workbook_path"], read_only=True)
            self.assertIn("Weekly Trends", workbook.sheetnames)
            self.assertNotIn("Opportunity Changes", workbook.sheetnames)
            sheet = workbook["Source Register"]
            headers = [cell.value for cell in sheet[1]]
            row = dict(zip(headers, [cell.value for cell in sheet[2]]))
            self.assertEqual(row["Publication date"], "2026-08")
            self.assertEqual(row["Search result date"], "10-09-2026")
            self.assertEqual(row["Actual geographic scope"], "Germany")
            self.assertEqual(row["Region"], "Bavaria")
            self.assertNotIn("Verification status", row)
            self.assertNotIn("Review Notes", row)
            self.assertEqual(row["Relevance status"], "Relevant — workforce findings extracted")
            workbook.close()

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_search_seen_date_is_not_used_as_publication_date(self, discover, collect):
        class NoFindingsExtractor:
            def extract(self, text, source):
                return []
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [{
                "title": "Manufacturing workforce report", "url": "https://example.org/report",
                "industry": "Manufacturing", "source_platform": "Web",
                "search_published_date": "2026-11-24",
            }]
            collect.return_value = {"local_path": str(document)}
            result = run_research(
                output_dir=tmp, extractor=NoFindingsExtractor(),
                history_path=str(Path(tmp) / "history.jsonl"),
                source_history_path=str(Path(tmp) / "sources.jsonl"),
            )
            self.assertIsNone(result["sources"][0]["Publication date"])
            self.assertEqual(result["sources"][0]["Search result date"], "2026-11-24")

    @patch("workforce_intelligence.pipeline.collect_document")
    @patch("workforce_intelligence.pipeline.discover_sources")
    def test_publication_date_falls_back_to_collected_metadata(self, discover, collect):
        class NoDateExtractor:
            def extract(self, text, source):
                return [{"problem_type": "Labour shortage", "description": "Unfilled production roles.",
                         "country": None, "region": None, "publication_date": None}]
        with tempfile.TemporaryDirectory() as tmp:
            document = Path(tmp) / "source.txt"
            document.write_text("Source text for a test report.", encoding="utf-8")
            discover.return_value = [{
                "title": "Manufacturing workforce report", "url": "https://example.org/report",
                "industry": "Manufacturing", "source_platform": "Web",
                "search_published_date": None,
            }]
            collect.return_value = {"local_path": str(document), "publication_date": "2026-11-24"}
            result = run_research(
                output_dir=tmp, extractor=NoDateExtractor(),
                history_path=str(Path(tmp) / "history.jsonl"),
                source_history_path=str(Path(tmp) / "sources.jsonl"),
            )
            self.assertEqual(result["findings"][0]["publication_date"], "2026-11-24")
            self.assertEqual(result["sources"][0]["Publication date"], "2026-11-24")

if __name__ == "__main__":
    unittest.main()
