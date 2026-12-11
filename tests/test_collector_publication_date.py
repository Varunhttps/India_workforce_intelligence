import unittest
from workforce_intelligence.collector import _extract_publication_date, _extract_page_title, _extract_publisher_author, _extract_pdf_metadata


class PublicationDateExtractionTests(unittest.TestCase):
    def test_extracts_article_title_from_open_graph_then_html_title(self):
        og_html = b'<html><head><meta property="og:title" content="Actual workforce report title"></head></html>'
        fallback_html = b'<html><head><title>Actual HTML page title</title></head></html>'
        self.assertEqual(_extract_page_title(og_html), "Actual workforce report title")
        self.assertEqual(_extract_page_title(fallback_html), "Actual HTML page title")

    def test_extracts_author_publisher_and_site_name_fallbacks(self):
        meta_author = b'<meta name="author" content="Jane Doe"><meta property="og:site_name" content="Example Media">'
        json_author = b'<script type="application/ld+json">{"@type":"NewsArticle","author":{"@type":"Person","name":"Jane Doe"},"publisher":{"name":"Example Media"}}</script>'
        json_publisher = b'<script type="application/ld+json">{"publisher":{"@type":"Organization","name":"Example Media"}}</script>'
        site_name = b'<meta property="og:site_name" content="Example Site">'
        url_author = b'<meta name="author" content="https://example.com/profile"><meta property="og:site_name" content="Example Site">'
        self.assertEqual(_extract_publisher_author(meta_author), "Jane Doe")
        self.assertEqual(_extract_publisher_author(json_author), "Jane Doe")
        self.assertEqual(_extract_publisher_author(json_publisher), "Example Media")
        self.assertEqual(_extract_publisher_author(site_name), "Example Site")
        self.assertEqual(_extract_publisher_author(url_author), "Example Site")

    def test_extracts_article_meta_published_date(self):
        html = b'<html><head><meta property="article:published_time" content="2026-11-24T08:30:00Z"></head><body>Article</body></html>'
        self.assertEqual(_extract_publication_date(html), "2026-11-24")

    def test_extracts_json_ld_date_published(self):
        html = b'<script type="application/ld+json">{"datePublished":"2026-11-20"}</script>'
        self.assertEqual(_extract_publication_date(html), "2026-11-20")

    def test_extracts_explicitly_labeled_posted_date(self):
        html = b'<html><body>LinkedIn post Posted on Nov 24, 2026</body></html>'
        self.assertEqual(_extract_publication_date(html), "2026-11-24")

    def test_extracts_explicitly_labeled_publication_date_from_pdf_text(self):
        from workforce_intelligence.collector import _extract_labeled_publication_date
        self.assertEqual(
            _extract_labeled_publication_date("Report title\nPublished: 24 November 2026\nWorkforce findings"),
            "2026-11-24",
        )
        self.assertEqual(
            _extract_labeled_publication_date("Publication Date: 24-11-2026"),
            "2026-11-24",
        )
        self.assertIsNone(_extract_labeled_publication_date("Workforce outlook 2026 without a labeled date"))

    def test_extracts_rfc822_publisher_date(self):
        html = b'<html><head><meta property="article:published_time" content="Tue, 24 Nov 2026 08:30:00 GMT"></head></html>'
        self.assertEqual(_extract_publication_date(html), "2026-11-24")

    def test_does_not_use_modified_or_access_timestamp_as_publication_date(self):
        html = b'<html><head><meta property="article:modified_time" content="2026-11-29T08:30:00Z"></head><body><time datetime="2026-11-30">Updated</time></body></html>'
        self.assertIsNone(_extract_publication_date(html))

    def test_does_not_infer_date_from_unlabeled_year(self):
        html = b'<html><body>Workforce outlook 2026. Some text about staffing.</body></html>'
        self.assertIsNone(_extract_publication_date(html))


    def test_reads_pdf_title_and_author_but_not_creation_date_as_publication_date(self):
        import pymupdf
        from workforce_intelligence.collector import _extract_labeled_publication_date
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Workforce report contents")
        doc.set_metadata({
            "title": "Actual PDF Workforce Report",
            "author": "Research Publisher",
            "creationDate": "D:20261124000000",
        })
        payload = doc.tobytes()
        doc.close()
        metadata = _extract_pdf_metadata(payload)
        self.assertEqual(metadata["title"], "Actual PDF Workforce Report")
        self.assertEqual(metadata["author"], "Research Publisher")
        self.assertIsNone(_extract_labeled_publication_date("Workforce report contents"))

if __name__ == "__main__":
    unittest.main()
