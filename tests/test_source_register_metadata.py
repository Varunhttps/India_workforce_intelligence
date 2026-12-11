import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from frontend.source_register_metadata import complete_source_register_metadata


class SourceRegisterMetadataTests(unittest.TestCase):
    def test_backfills_industry_from_source_history_with_normalized_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "source_history.jsonl"
            history.write_text(json.dumps({
                "source_url": "https://www.example.com/report/?utm_source=mail",
                "industry": "Healthcare",
                "publication_date": "2026-11-28",
                "first_found_date": "2026-12-01",
            }) + "\n", encoding="utf-8")
            sources = pd.DataFrame([{
                "Source Title": "Annual workforce report",
                "Source URL": "https://example.com/report",
                "Industry": "",
                "Publication Date": "",
            }])
            result = complete_source_register_metadata(sources, pd.DataFrame(), history)
            self.assertEqual(result.loc[0, "Industry"], "Healthcare")
            self.assertEqual(result.loc[0, "Publication Date"], "2026-11-28")

    def test_preserves_existing_values_and_never_uses_access_date_as_publication_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "source_history.jsonl"
            history.write_text(json.dumps({
                "source_url": "https://example.com/report",
                "industry": "Manufacturing",
                "publication_date": None,
                "first_found_date": "2026-12-01",
            }) + "\n", encoding="utf-8")
            sources = pd.DataFrame([{
                "Source Title": "Existing title",
                "Source URL": "https://example.com/report",
                "Industry": "Logistics",
                "Publication Date": "",
            }])
            result = complete_source_register_metadata(sources, pd.DataFrame(), history)
            self.assertEqual(result.loc[0, "Industry"], "Logistics")
            self.assertEqual(result.loc[0, "Publication Date"], "")

    def test_ambiguous_history_industry_is_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "source_history.jsonl"
            rows = [
                {"source_url": "https://example.com/story", "industry": "Healthcare"},
                {"source_url": "https://example.com/story", "industry": "Education"},
            ]
            history.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            sources = pd.DataFrame([{
                "Source Title": "General update",
                "Source URL": "https://example.com/story",
                "Industry": "",
                "Publication Date": "",
            }])
            result = complete_source_register_metadata(sources, pd.DataFrame(), history)
            self.assertEqual(result.loc[0, "Industry"], "Needs source review")

    def test_conflicting_history_does_not_fall_back_to_title_guess(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "source_history.jsonl"
            rows = [
                {"source_url": "https://example.com/manufacturing-report", "industry": "Healthcare"},
                {"source_url": "https://example.com/manufacturing-report", "industry": "Education"},
            ]
            history.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
            sources = pd.DataFrame([{
                "Source Title": "Manufacturing report",
                "Source URL": "https://example.com/manufacturing-report",
                "Industry": "",
                "Publication Date": "",
            }])
            result = complete_source_register_metadata(sources, pd.DataFrame(), history)
            self.assertEqual(result.loc[0, "Industry"], "Needs source review")


if __name__ == "__main__":
    unittest.main()
