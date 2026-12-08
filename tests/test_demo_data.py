import ast
import json
import tempfile
import unittest
from pathlib import Path

from frontend.demo_data import load_demo_findings, build_emerging_challenge_chart_data


class OfflineDemoTests(unittest.TestCase):
    def test_loader_normalizes_fields_and_week_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text(json.dumps({
                "industry": "Manufacturing",
                "problem_type": "Skills shortage",
                "description": "Shortage of skilled workers",
                "country": "Germany",
                "source_url": "https://example.org/article",
                "weeks_seen": ["2026-11-16", "2026-11-09"],
            }) + "\n", encoding="utf-8")
            result = load_demo_findings(path)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["Industry"], "Manufacturing")
        self.assertEqual(result[0]["Identified Problem"], "Skills shortage")
        self.assertEqual(result[0]["Country"], "Germany")
        self.assertEqual(result[0]["Source URL"], "https://example.org/article")
        self.assertEqual(result[0]["Weeks Seen"], 2)
        self.assertIsInstance(result[0]["Weeks Seen"], int)
        self.assertEqual(result[0]["Observation Weeks"], "2026-11-09, 2026-11-16")

    def test_loader_exposes_verified_publication_date_in_dd_mm_yyyy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text(json.dumps({
                "industry": "Manufacturing", "publication_date": "2026-11-24",
                "problem_type": "Skills shortage",
            }) + "\n", encoding="utf-8")
            result = load_demo_findings(path)
        self.assertEqual(result[0]["Publication Date"], "24-11-2026")

    def test_demo_joins_publication_date_from_source_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings_path = Path(tmp) / "findings.jsonl"
            sources_path = Path(tmp) / "sources.jsonl"
            url = "https://example.com/legacy"
            findings_path.write_text(json.dumps({
                "industry": "Manufacturing", "source_url": url, "problem_type": "Skills gap",
            }) + "\n", encoding="utf-8")
            sources_path.write_text(json.dumps({
                "source_url": url, "publication_date": "2026-11-24",
            }) + "\n", encoding="utf-8")
            result = load_demo_findings(findings_path, sources_path)
        self.assertEqual(result[0]["Publication Date"], "24-11-2026")

    def test_accepts_string_weeks_and_skips_bad_json_non_object_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            valid = json.dumps({"industry": "Construction", "weeks_seen": "2026-11-16, 2026-11-09"})
            path.write_text("\nnot-json\n[]\n" + valid + "\n", encoding="utf-8")
            result = load_demo_findings(path)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["Industry"], "Construction")
        self.assertEqual(result[0]["Weeks Seen"], 2)
        self.assertIsInstance(result[0]["Weeks Seen"], int)
        self.assertEqual(result[0]["Observation Weeks"], "2026-11-09, 2026-11-16")

    def test_emerging_challenges_rank_by_increase_not_recent_count(self):
        records = [
            {
                "Identified Problem": "Slow growth",
                "Observation Weeks": "2026-10-05, 2026-10-12, 2026-10-19, 2026-11-02, 2026-11-09, 2026-11-16, 2026-11-23",
            },
            {
                "Identified Problem": "Fast growth",
                "Observation Weeks": "2026-10-05, 2026-11-02, 2026-11-09, 2026-11-16",
            },
        ]
        rows, caption = build_emerging_challenge_chart_data(records)
        self.assertEqual([row["Challenge"] for row in rows], ["Fast growth", "Slow growth"])
        self.assertEqual(rows[0]["Weekly observations"], 3)
        self.assertEqual(rows[0]["Change"], 2)
        self.assertEqual(rows[1]["Weekly observations"], 4)
        self.assertEqual(rows[1]["Change"], 1)
        self.assertEqual(rows[0]["Rank score"], 2)
        self.assertEqual(rows[1]["Rank score"], 1)
        self.assertIn("increase", caption)

    def test_missing_file_returns_empty(self):
        result = load_demo_findings(Path("/nonexistent/demo-history.jsonl"))
        self.assertEqual(result, [])

    def test_demo_entrypoint_is_syntactically_valid(self):
        app_path = Path(__file__).resolve().parents[1] / "frontend" / "demo.py"
        ast.parse(app_path.read_text(encoding="utf-8"), filename=str(app_path))


if __name__ == "__main__":
    unittest.main()
