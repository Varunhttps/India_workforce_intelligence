import unittest
from unittest.mock import Mock

from workforce_intelligence.source_metadata_backfill import (
    _parse_tavily_date,
    backfill_tavily_publication_dates,
)


class TavilyPublicationDateBackfillTests(unittest.TestCase):
    def test_uses_exact_url_tavily_result_date_and_records_provenance(self):
        record = {
            "source_url": "https://www.example.com/reports/workforce-2025?utm_source=mail",
            "source_title": "Workforce outlook report",
        }
        response = Mock()
        response.json.return_value = {
            "results": [{
                "url": "https://example.com/reports/workforce-2025",
                "title": "Workforce outlook report",
                "published_date": "2025-10-14T00:00:00Z",
                "score": 0.92,
                "raw_content": "Workforce outlook report",
            }]
        }
        session = Mock()
        session.post.return_value = response

        records, filled = backfill_tavily_publication_dates(
            [record], api_key="test-key", session=session, max_attempts=1
        )

        self.assertEqual(filled, 1)
        self.assertEqual(records[0]["publication_date"], "2025-10-14")
        self.assertEqual(records[0]["publication_date_source"],
                         "Tavily published_date (estimated publish/update)")
        self.assertEqual(records[0]["publication_date_evidence_url"],
                         "https://example.com/reports/workforce-2025")
        payload = session.post.call_args.kwargs["json"]
        self.assertTrue(payload["include_published_date"])
        self.assertEqual(payload["include_domains"], ["example.com"])

    def test_explicit_date_in_tavily_page_text_takes_priority(self):
        record = {"source_url": "https://example.com/report", "source_title": "Report"}
        response = Mock()
        response.json.return_value = {
            "results": [{
                "url": "https://example.com/report",
                "published_date": "2025-10-14",
                "score": 0.90,
                "raw_content": "Published on 12 September 2025. Updated 2025-10-14.",
            }]
        }
        session = Mock()
        session.post.return_value = response

        records, filled = backfill_tavily_publication_dates(
            [record], api_key="test-key", session=session, max_attempts=1
        )

        self.assertEqual(filled, 1)
        self.assertEqual(records[0]["publication_date"], "2025-09-12")
        self.assertEqual(records[0]["publication_date_source"],
                         "Tavily extracted page text (explicit label)")

    def test_rejects_other_pages_on_same_domain(self):
        record = {"source_url": "https://example.com/original-report", "source_title": "Report"}
        response = Mock()
        response.json.return_value = {
            "results": [{
                "url": "https://example.com/another-report",
                "published_date": "2025-10-14",
                "score": 0.99,
                "raw_content": "Published on 2025-10-14",
            }]
        }
        session = Mock()
        session.post.return_value = response

        records, filled = backfill_tavily_publication_dates(
            [record], api_key="test-key", session=session, max_attempts=1
        )

        self.assertEqual(filled, 0)
        self.assertNotIn("publication_date", records[0])

    def test_rejects_low_score_and_future_dates(self):
        low_score = {"source_url": "https://example.com/low", "source_title": "Low"}
        future = {"source_url": "https://example.com/future", "source_title": "Future"}
        responses = [
            {"results": [{"url": low_score["source_url"], "published_date": "2025-01-01",
                          "score": 0.2, "raw_content": ""}]},
            {"results": [{"url": future["source_url"], "published_date": "2999-01-01",
                          "score": 0.99, "raw_content": ""}]},
        ]
        session = Mock()
        session.post.side_effect = [
            Mock(json=Mock(return_value=payload), raise_for_status=Mock())
            for payload in responses
        ]

        records, filled = backfill_tavily_publication_dates(
            [low_score, future], api_key="test-key", session=session, max_attempts=2
        )

        self.assertEqual(filled, 0)
        self.assertFalse(any(row.get("publication_date") for row in records))

    def test_does_not_overwrite_existing_publisher_date(self):
        record = {"source_url": "https://example.com/report",
                  "publication_date": "2025-08-10"}
        session = Mock()
        records, filled = backfill_tavily_publication_dates(
            [record], api_key="test-key", session=session, max_attempts=1
        )
        self.assertEqual(filled, 0)
        session.post.assert_not_called()

    def test_parses_iso_and_rfc_dates(self):
        self.assertEqual(_parse_tavily_date("2025-10-14T00:00:00Z"), "2025-10-14")
        self.assertEqual(_parse_tavily_date("Tue, 14 Oct 2025 00:00:00 GMT"), "2025-10-14")
        self.assertIsNone(_parse_tavily_date("not a date"))


if __name__ == "__main__":
    unittest.main()
