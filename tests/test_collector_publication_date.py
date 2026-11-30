import unittest
from workforce_intelligence.collector import _extract_publication_date


class PublicationDateExtractionTests(unittest.TestCase):
    def test_extracts_article_meta_published_date(self):
        html = b'<html><head><meta property="article:published_time" content="2026-11-24T08:30:00Z"></head><body>Article</body></html>'
        self.assertEqual(_extract_publication_date(html), "2026-11-24")

    def test_extracts_json_ld_date_published(self):
        html = b'<script type="application/ld+json">{"datePublished":"2026-11-20"}</script>'
        self.assertEqual(_extract_publication_date(html), "2026-11-20")

    def test_extracts_explicitly_labeled_posted_date(self):
        html = b'<html><body>LinkedIn post Posted on Nov 24, 2026</body></html>'
        self.assertEqual(_extract_publication_date(html), "2026-11-24")

    def test_does_not_infer_date_from_unlabeled_year(self):
        html = b'<html><body>Workforce outlook 2026. Some text about staffing.</body></html>'
        self.assertIsNone(_extract_publication_date(html))


if __name__ == "__main__":
    unittest.main()
