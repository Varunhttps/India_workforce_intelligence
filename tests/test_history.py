import json
import tempfile
import unittest
from pathlib import Path
from workforce_intelligence.history import update_history, week_start


class HistoryTests(unittest.TestCase):
    def test_new_then_recurring_finding(self):
        finding = {"problem_type":"Skills shortage","description":"Plants report unfilled roles",
                   "country":"Germany","industry":"Manufacturing","source_url":"https://example.org/a"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            first = update_history([finding], path, observed_at="2026-11-15")
            self.assertEqual(len(first["new"]), 1)
            self.assertEqual(len(first["recurring"]), 0)
            second = update_history([finding], path, observed_at="2026-11-22")
            self.assertEqual(len(second["new"]), 0)
            self.assertEqual(len(second["recurring"]), 1)
            self.assertEqual(second["recurring"][0]["first_seen"], "2026-11-15")
            self.assertEqual(second["recurring"][0]["occurrences"], 2)
            self.assertEqual(second["history_records"], 1)
            self.assertEqual(first["week_start"], "2026-11-09")
            self.assertEqual(second["recurring"][0]["weekly_status"], "Recurring this week")
            self.assertEqual(second["recurring"][0]["weeks_seen"], ["2026-11-09", "2026-11-16"])

    def test_publication_date_is_persisted_and_backfilled_on_recurring_findings(self):
        finding = {"problem_type": "Skills shortage", "description": "Plants report unfilled roles",
                   "industry": "Manufacturing", "publication_date": "2026-11-24",
                   "source_url": "https://example.org/dated"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            update_history([finding], path, observed_at="2026-11-25")
            stored = json.loads(path.read_text(encoding="utf-8").strip())
            self.assertEqual(stored["publication_date"], "2026-11-24")
            stored.pop("publication_date")
            path.write_text(json.dumps(stored) + "\\n", encoding="utf-8")
            update_history([finding], path, observed_at="2026-12-02")
            refreshed = json.loads(path.read_text(encoding="utf-8").strip())
            self.assertEqual(refreshed["publication_date"], "2026-11-24")

    def test_week_start_is_monday(self):
        self.assertEqual(week_start("2026-11-19"), "2026-11-16")

    def test_different_source_is_separate_observation(self):
        a={"problem_type":"Skills shortage","description":"Plants report unfilled roles","industry":"Manufacturing","source_url":"https://example.org/a"}
        b={**a,"source_url":"https://example.org/b"}
        with tempfile.TemporaryDirectory() as tmp:
            result=update_history([a,b],Path(tmp)/"history.jsonl",observed_at="2026-11-15")
            self.assertEqual(len(result["new"]),2)

    def test_malformed_existing_jsonl_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = '{"finding_key":"valid","first_seen":"2026-11-15"}\\n{"finding_key":"broken"\\n'
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"history.jsonl:2: invalid JSON"):
                update_history([], path, observed_at="2026-11-22")
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_non_object_existing_record_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = '[]\\n'
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"history.jsonl:1: findings history record must be a JSON object"):
                update_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_missing_finding_key_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = json.dumps({"source_url": "https://example.org/report"}) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"history.jsonl:1: findings history record must have a non-empty string finding_key"):
                update_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_existing_date_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = json.dumps({
                "finding_key": "existing-key", "first_seen": "not-a-date",
            }) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"history.jsonl:1: findings history record has an invalid first_seen or last_seen date"):
                update_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_weeks_seen_fails_closed_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = json.dumps({
                "finding_key": "existing-key", "first_seen": "2026-11-15",
                "weeks_seen": "2026-11-09",
            }) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"history.jsonl:1: findings history record has invalid week metadata"):
                update_history([], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_incoming_finding_fails_before_history_is_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            original = json.dumps({
                "finding_key": "existing-key", "first_seen": "2026-11-15",
                "last_seen": "2026-11-15",
            }) + "\\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"finding input record 1 must have a non-empty string source_url"):
                update_history([{"problem_type": "Skills shortage"}], path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_non_object_incoming_finding_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            with self.assertRaisesRegex(ValueError, r"finding input record 1 must be a JSON object"):
                update_history([None], path)
            self.assertFalse(path.exists())


if __name__=="__main__":
    unittest.main()
