import json
import tempfile
import unittest
from pathlib import Path

from workforce_intelligence.source_history import update_source_history, save_source_history, infer_industry_from_source
from workforce_intelligence.google_sheets import build_sheet_payloads


class SourceHistoryTests(unittest.TestCase):
    def test_first_found_date_is_preserved_and_new_source_gets_run_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            first = [{"Source title": "Old source", "Source URL": "https://example.com/old",
                      "Source platform": "Web", "Industry searched": "Manufacturing"}]
            records = update_source_history(first, path, observed_at="2026-11-23")
            second = first + [{"Source title": "New source", "Source URL": "https://example.com/new",
                              "Source platform": "Web", "Industry searched": "Logistics"}]
            records = update_source_history(second, path, observed_at="2026-11-24")
            # A source may disappear from search results but remains cumulative.
            records = update_source_history([second[1]], path, observed_at="2026-11-25")
            by_url = {row["source_url"]: row for row in records}
            self.assertEqual(by_url["https://example.com/old"]["first_found_date"], "2026-11-23")
            self.assertEqual(by_url["https://example.com/new"]["first_found_date"], "2026-11-24")

    def test_publisher_author_is_persisted_and_preserved_when_missing_on_later_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            source = {
                "Source title": "Article title", "Source URL": "https://example.com/article",
                "Source platform": "Web", "Industry searched": "Manufacturing",
                "Publisher / Author": "Jane Doe",
            }
            records = update_source_history([source], path, observed_at="2026-11-30")
            self.assertEqual(records[0]["publisher_author"], "Jane Doe")
            later = {**source, "Publisher / Author": ""}
            records = update_source_history([later], path, observed_at="2026-12-01")
            self.assertEqual(records[0]["publisher_author"], "Jane Doe")

    def test_legacy_industry_is_backfilled_from_matching_findings_and_clear_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            path.write_text(
                json.dumps({"source_url": "https://example.com/known", "source_title": "Legacy report",
                            "industry": None, "first_found_date": "2026-11-20"}) + "\n" +
                json.dumps({"source_url": "https://example.com/construction-labor-market",
                            "source_title": "Construction Labor Market Report", "industry": None}) + "\n",
                encoding="utf-8",
            )
            records = update_source_history([], path, historical_findings=[{
                "source_url": "https://example.com/known", "industry": "Logistics",
                "publication_date": "2026-11-19",
            }])
            by_url = {row["source_url"]: row for row in records}
            self.assertEqual(by_url["https://example.com/known"]["industry"], "Logistics")
            self.assertEqual(by_url["https://example.com/known"]["publication_date"], "2026-11-19")
            self.assertEqual(by_url["https://example.com/construction-labor-market"]["industry"], "Construction")

    def test_clear_cross_industry_and_chemical_sources_are_classified(self):
        self.assertEqual(infer_industry_from_source("Many Hands", "https://thriveinchaos.ai/blog/many-hands"),
                         "Cross-industry")
        self.assertEqual(infer_industry_from_source("In-depth analysis", "https://example.com/electronic-chemicals-materials"),
                         "Chemicals manufacturing")

    def test_ambiguous_legacy_source_is_explicitly_unclassified_not_guessed(self):
        self.assertEqual(infer_industry_from_source("Unclear update", "https://example.com/updates/1413773"),
                         "Unclassified")

    def test_migrated_sheet_dates_are_saved_permanently(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            migrated = [
                {"source_url": "https://example.com/old", "source_title": "Legacy source",
                 "first_found_date": "2026-11-20"},
                {"source_url": "https://example.com/blank", "source_title": "Undated source",
                 "first_found_date": ""},
            ]
            save_source_history(migrated, path)
            loaded = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            by_url = {row["source_url"]: row for row in loaded}
            self.assertEqual(by_url["https://example.com/old"]["first_found_date"], "2026-11-20")
            self.assertEqual(by_url["https://example.com/blank"]["first_found_date"], "")

    def test_source_register_uses_historical_access_dates(self):
        sources = [{"Source title": "Current source", "Source URL": "https://example.com/one",
                    "Source platform": "Web", "Industry searched": "Manufacturing"}]
        history = [{"source_url": "https://example.com/one", "source_title": "Current source",
                    "source_platform": "Web", "industry": "Manufacturing", "first_found_date": "2026-11-20"}]
        payload = build_sheet_payloads([], sources, research_date="2026-11-24", source_history_records=history)
        headers, row = payload["Source Register"][0], payload["Source Register"][1]
        self.assertEqual(dict(zip(headers, row))["Access Date"], "20-11-2026")


    def test_unverified_discovery_title_does_not_replace_existing_verified_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            path.write_text(json.dumps({
                "source_url": "https://example.com/report",
                "source_title": "Publisher's verified report title",
                "source_platform": "Web",
                "industry": "Manufacturing",
                "first_found_date": "2026-11-20",
            }) + "\n", encoding="utf-8")
            updated = update_source_history([{
                "Source title": "Search result snippet title",
                "Source URL": "https://example.com/report",
                "Source platform": "Web",
                "Industry searched": "Manufacturing",
                "_title_verified": False,
            }], path)
            self.assertEqual(updated[0]["source_title"], "Publisher's verified report title")

    def test_verified_page_title_replaces_previous_source_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            path.write_text(json.dumps({
                "source_url": "https://example.com/report",
                "source_title": "Old search title",
                "source_platform": "Web",
                "industry": "Manufacturing",
                "first_found_date": "2026-11-20",
            }) + "\n", encoding="utf-8")
            updated = update_source_history([{
                "Source title": "Publisher's actual report title",
                "Source URL": "https://example.com/report",
                "Source platform": "Web",
                "Industry searched": "Manufacturing",
                "_title_verified": True,
            }], path)
            self.assertEqual(updated[0]["source_title"], "Publisher's actual report title")


    def test_malformed_existing_jsonl_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = (
                json.dumps({"source_url": "https://example.com/valid", "source_title": "Valid"}) + "\n"
                + '{"source_url": "https://example.com/broken", "source_title": "unterminated}\n'
            )
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"sources.jsonl:2: invalid JSON"):
                update_source_history([{
                    "Source title": "New source",
                    "Source URL": "https://example.com/new",
                    "Source platform": "Web",
                }], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_non_object_existing_jsonl_record_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            path.write_text('[]\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"sources.jsonl:1: source history record must be a JSON object"):
                update_source_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), '[]\n')


    def test_existing_source_url_whitespace_is_normalized_before_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            path.write_text(json.dumps({
                "source_url": "  https://example.com/report  ",
                "source_title": "Verified report",
                "first_found_date": "2026-11-20",
            }) + "\n", encoding="utf-8")
            updated = update_source_history([{
                "Source title": "Current report",
                "Source URL": "https://example.com/report",
                "Source platform": "Web",
            }], path, observed_at="2026-12-25")
            self.assertEqual(len(updated), 1)
            self.assertEqual(updated[0]["source_url"], "https://example.com/report")
            self.assertEqual(updated[0]["first_found_date"], "2026-11-20")

    def test_missing_source_url_in_existing_jsonl_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = json.dumps({"source_title": "Record without URL"}) + "\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"sources.jsonl:1: source history record must have a non-empty string source_url"):
                update_source_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_save_source_history_rejects_missing_url_without_rewriting_existing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = json.dumps({"source_url": "https://example.com/kept"}) + "\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"input record 1 must have a non-empty string source_url"):
                save_source_history([{"source_title": "Missing URL"}], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_save_source_history_rejects_non_object_input_without_rewriting_existing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = json.dumps({"source_url": "https://example.com/kept"}) + "\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"input record 1 must be a JSON object"):
                save_source_history([None], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)



    def test_update_rejects_missing_source_url_without_rewriting_existing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = json.dumps({"source_url": "https://example.com/kept"}) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"input record 1 must have a non-empty string Source URL"):
                update_source_history([{"Source title": "Missing URL"}], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_update_rejects_non_object_source_without_rewriting_existing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.jsonl"
            original = json.dumps({"source_url": "https://example.com/kept"}) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"input record 1 must be a JSON object"):
                update_source_history([None], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
