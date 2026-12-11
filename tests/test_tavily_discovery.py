import unittest
from unittest.mock import patch

from workforce_intelligence.discovery import discover_sources


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "results": [{
                "title": "Manufacturing workforce shortage report",
                "url": "https://example.org/workforce-report",
                "content": "A report about manufacturing hiring shortages.",
                "score": 0.91,
                "published_date": "2026-12-01",
            }]
        }


class FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return FakeResponse()


class TavilyDiscoveryTests(unittest.TestCase):
    @patch("workforce_intelligence.discovery._gdeltdiscover", return_value=[])
    @patch("workforce_intelligence.discovery._google_rss_discover", return_value=[])
    def test_tavily_adds_new_sources_and_publication_metadata(self, rss, gdelt):
        session = FakeSession()
        results = discover_sources(
            ["Manufacturing"], api_key="test-key", max_results=4,
            session=session, gdelt_request_interval=0,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://example.org/workforce-report")
        self.assertEqual(results[0]["discovery_provider"], "Tavily")
        self.assertEqual(results[0]["publication_date"], "2026-12-01")
        self.assertEqual(session.posts[0][1]["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(session.posts[0][1]["json"]["topic"], "news")

    @patch("workforce_intelligence.discovery._gdeltdiscover", return_value=[])
    @patch("workforce_intelligence.discovery._google_rss_discover", return_value=[])
    def test_tavily_is_not_called_without_api_key(self, rss, gdelt):
        session = FakeSession()
        results = discover_sources(
            ["Manufacturing"], api_key=None, max_results=4,
            session=session, gdelt_request_interval=0,
        )
        self.assertEqual(results, [])
        self.assertEqual(session.posts, [])


if __name__ == "__main__":
    unittest.main()
