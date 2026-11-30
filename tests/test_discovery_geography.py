import unittest
from workforce_intelligence.discovery import discover_sources, make_query, _valid_candidate_url


class FakeResponse:
    def __init__(self, index, kind):
        self.index = index
        self.kind = kind
        self.status_code = 200
        self.content = (
            f'<rss><channel><item><title>Workforce report</title>'
            f'<link>https://publisher.example/report{index}</link>'
            f'<pubDate>Mon, 01 Oct 2026 00:00:00 GMT</pubDate>'
            f'<source url="https://publisher.example">Publisher</source>'
            f'</item></channel></rss>'
        ).encode()

    def raise_for_status(self):
        return None

    def json(self):
        return {"articles": [{
            "url": f"https://gdelt.example/report{self.index}",
            "title": "Workforce report",
            "domain": "gdelt.example",
            "seendate": "20261001T000000Z",
        }]}


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, params))
        index = len(self.calls)
        return FakeResponse(index, "rss" if "news.google.com" in url else "gdelt")


class MultiCountryDiscoveryTests(unittest.TestCase):
    def test_comma_separated_countries_create_targeted_keyless_searches(self):
        session = FakeSession()
        results = discover_sources(
            ["Manufacturing"], country="India, Germany",
            max_results=1, session=session,
        )
        self.assertEqual(len(session.calls), 4)  # GDELT + RSS per geography
        self.assertEqual({row["country_searched"] for row in results}, {"India", "Germany"})
        gdelt_calls = [params for url, params in session.calls if "gdeltproject" in url]
        self.assertEqual(len(gdelt_calls), 2)
        self.assertTrue(all("India" in params["query"] or "Germany" in params["query"] for params in gdelt_calls))

    def test_discovery_runs_without_api_key(self):
        session = FakeSession()
        results = discover_sources(["Manufacturing"], max_results=1, session=session)
        self.assertTrue(results)
        self.assertEqual(len(session.calls), 2)

    def test_query_contains_industry_and_geography(self):
        self.assertIn('"Manufacturing"', make_query("Manufacturing", "India"))
        self.assertIn('"India"', make_query("Manufacturing", "India"))

    def test_candidate_urls_reject_non_http_and_credentials(self):
        self.assertTrue(_valid_candidate_url("https://example.com/article"))
        self.assertFalse(_valid_candidate_url("javascript:alert(1)"))
        self.assertFalse(_valid_candidate_url("https://user:pass@example.com/article"))


if __name__ == "__main__":
    unittest.main()
