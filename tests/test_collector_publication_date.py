import unittest
from workforce_intelligence.collector import _extract_publication_date, _extract_page_title, _extract_publisher_author


class PublicationDateExtractionTests(unittest.TestCase):
    def test_extracts_article_title_from_open_graph_then_html_title(self):
        og_html = b'<html><head><meta property="og:title" content="Actual workforce report title"></head></html>'
        fallback_html = b'<html><head><title>Actual HTML page title</title></head></html>'
        self.assertEqual(_extract_page_title(og_html), "Actual workforce report title")
        self.assertEqual(_extract_page_title(fallback_html), "Actual HTML page title")

    def test_extracts_author_then_publisher_fallback(self):
        author_html = b'<meta name="author" content="Jane Smith"><meta property="og:site_name" content="Example News">'
        publisher_html = b'<script type="application/ld+json">{"publisher":{"name":"Example Publisher"}}</script>'
        site_html = b'<meta property="og:site_name" content="Example Site">'
        self.assertEqual(_extract_publisher_author(author_html), "Jane Smith")
        self.assertEqual(_extract_publisher_author(publisher_html), "Example Publisher")
        self.assertEqual(_extract_publisher_author(site_html), "Example Site")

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
