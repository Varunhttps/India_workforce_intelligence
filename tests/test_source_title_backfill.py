import unittest
from unittest.mock import patch
from workforce_intelligence.pipeline import _backfill_legacy_source_titles


class LegacySourceTitleBackfillTests(unittest.TestCase):
    def test_backfills_publisher_for_sources_with_existing_titles(self):
        records = [{
            "source_url": "https://example.org/article/known",
            "source_title": "Known article title", "source_platform": "Web",
        }]
        calls = []
        def fake_collect(url, raw_dir):
            calls.append(url)
            return {"page_title": "Known article title", "publisher_author": "Example Publisher",
                    "local_path": "/tmp/fake.txt"}
        with patch("workforce_intelligence.pipeline.collect_document", side_effect=fake_collect):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(calls, ["https://example.org/article/known"])
        self.assertEqual(result[0]["publisher_author"], "Example Publisher")

    def test_backfills_publication_date_for_source_with_existing_title_and_publisher(self):
        records = [{
            "source_url": "https://example.org/article/dated",
            "source_title": "Known article title", "source_platform": "Web",
            "publisher_author": "Known Publisher",
        }]
        calls = []
        def fake_collect(url, raw_dir):
            calls.append(url)
            return {"publication_date": "2026-11-24", "local_path": "/tmp/fake.txt"}
        with patch("workforce_intelligence.pipeline.collect_document", side_effect=fake_collect):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(calls, ["https://example.org/article/dated"])
        self.assertEqual(result[0]["publication_date"], "2026-11-24")

    def test_publication_date_backfill_moves_to_unchecked_sources_and_uses_cooldown(self):
        from datetime import date
        records = [
            {"source_url": "https://example.org/checked", "source_title": "Known", "source_platform": "Web",
             "publisher_author": "Publisher", "publication_date_checked_at": date.today().isoformat(),
             "source_title_checked_at": date.today().isoformat()},
            {"source_url": "https://example.org/unchecked", "source_title": "Known", "source_platform": "Web",
             "publisher_author": "Publisher", "source_title_checked_at": date.today().isoformat()},
        ]
        calls = []
        def fake_collect(url, raw_dir):
            calls.append(url)
            return {"local_path": "/tmp/fake.txt"}
        with patch("workforce_intelligence.pipeline.collect_document", side_effect=fake_collect):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(calls, ["https://example.org/unchecked"])
        self.assertEqual(result[1]["publication_date_checked_at"], date.today().isoformat())

    def test_recovers_real_titles_only_for_bounded_generic_web_sources(self):
        records = [
            {"source_url": "https://example.org/article/1", "source_title": "Previously collected source", "source_platform": "Web"},
            {"source_url": "https://example.org/article/2", "source_title": "", "source_platform": "Web"},
            {"source_url": "https://linkedin.com/posts/old-post", "source_title": "", "source_platform": "LinkedIn"},
            {"source_url": "https://example.org/article/3", "source_title": "Known title", "source_platform": "Web"},
        ]
        calls = []
        def fake_collect(url, raw_dir):
            calls.append(url)
            return {"page_title": "Recovered article title", "local_path": "/tmp/fake.txt"}
        with patch("workforce_intelligence.pipeline.collect_document", side_effect=fake_collect):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result[0]["source_title"], "Recovered article title")
        self.assertEqual(result[1]["source_title"], "")
        self.assertEqual(result[2]["source_title"], "")
        self.assertEqual(result[3]["source_title"], "Known title")


    def test_refreshes_stale_title_from_publisher_page_metadata(self):
        from datetime import date, timedelta
        old_check = (date.today() - timedelta(days=181)).isoformat()
        records = [{
            "source_url": "https://example.org/article/dated",
            "source_title": "Old discovery snippet", "source_platform": "Web",
            "publisher_author": "Known Publisher", "publication_date": "2026-11-24",
            "source_title_checked_at": old_check,
        }]
        with patch("workforce_intelligence.pipeline.collect_document", return_value={
            "page_title": "Publisher's Actual Workforce Report Title",
            "publisher_author": "Known Publisher",
            "local_path": "/tmp/fake.txt",
        }):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(result[0]["source_title"], "Publisher's Actual Workforce Report Title")
        self.assertEqual(result[0]["source_title_checked_at"], date.today().isoformat())

    def test_does_not_replace_good_title_with_navigation_title(self):
        from datetime import date, timedelta
        old_check = (date.today() - timedelta(days=181)).isoformat()
        records = [{
            "source_url": "https://example.org/article/dated",
            "source_title": "A detailed workforce report on manufacturing skills",
            "source_platform": "Web", "publisher_author": "Known Publisher",
            "publication_date": "2026-11-24", "source_title_checked_at": old_check,
        }]
        with patch("workforce_intelligence.pipeline.collect_document", return_value={
            "page_title": "Latest News & Videos", "local_path": "/tmp/fake.txt",
        }):
            result, changed = _backfill_legacy_source_titles(records, "/tmp/gwi-test", max_attempts=1)
        self.assertTrue(changed)
        self.assertEqual(result[0]["source_title"], "A detailed workforce report on manufacturing skills")

if __name__ == "__main__":
    unittest.main()
