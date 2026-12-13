import unittest
import requests
import io
from contextlib import redirect_stdout

from workforce_intelligence.discovery import (
    discover_sources, make_query, _valid_candidate_url, _is_google_news_wrapper,
)


class FakeResponse:
    def __init__(self, index, kind, status=200, articles=None):
        self.index = index
        self.kind = kind
        self.status_code = status
        self.articles = articles if articles is not None else [{
            "url": f"https://gdelt.example/report{index}",
            "title": "Workforce report",
            "domain": "gdelt.example",
            "seendate": "20261001T000000Z",
        }]
        self.content = (
            f'<rss><channel><item><title>RSS workforce report {index}</title>'
            f'<link>https://publisher.example/rss-report{index}</link>'
            f'<pubDate>Mon, 01 Oct 2026 00:00:00 GMT</pubDate>'
            f'<source url="https://publisher.example">Publisher</source>'
            f'</item><item><title>RSS second report {index}</title>'
            f'<link>https://publisher.example/rss-report{index}-second</link>'
            f'<pubDate>Tue, 02 Oct 2026 00:00:00 GMT</pubDate>'
            f'<source url="https://publisher.example">Publisher</source>'
            f'</item></channel></rss>'
        ).encode()

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"fake upstream HTTP {self.status_code}", response=self
            )

    def json(self):
        return {"articles": self.articles}


class FakeSession:
    def __init__(self, gdelt_status=200, gdelt_articles=None, clock=None, rss_statuses=None):
        self.calls = []
        self.gdelt_status = gdelt_status
        self.gdelt_articles = gdelt_articles
        self.rss_statuses = list(rss_statuses or [])
        self.rss_call_count = 0
        self.clock = clock or (lambda: 0)

    def get(self, url, params, timeout):
        self.calls.append((url, params, self.clock()))
        index = len(self.calls)
        if "gdeltproject" in url:
            return FakeResponse(index, "gdelt", self.gdelt_status, self.gdelt_articles)
        status = self.rss_statuses[min(self.rss_call_count, len(self.rss_statuses) - 1)] if self.rss_statuses else 200
        self.rss_call_count += 1
        return FakeResponse(index, "rss", status=status)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class MultiCountryDiscoveryTests(unittest.TestCase):
    def test_comma_separated_countries_create_targeted_keyless_searches(self):
        clock = FakeClock()
        session = FakeSession(clock=clock.monotonic)
        results = discover_sources(
            ["Manufacturing"], country="India, Germany",
            max_results=1, session=session, gdelt_request_interval=0,
            clock=clock.monotonic, sleeper=clock.sleep,
        )
        self.assertEqual(len(session.calls), 2)  # one GDELT call per geography; no RSS needed
        self.assertEqual({row["country_searched"] for row in results}, {"India", "Germany"})
        gdelt_calls = [params for url, params, _ in session.calls if "gdeltproject" in url]
        self.assertEqual(len(gdelt_calls), 2)
        self.assertTrue(all('"India"' in params["query"] or '"Germany"' in params["query"] for params in gdelt_calls))

    def test_discovery_runs_without_api_key_and_uses_correct_week_timespan(self):
        session = FakeSession()
        results = discover_sources(["Manufacturing"], max_results=1, session=session, gdelt_request_interval=0)
        self.assertTrue(results)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][1]["timespan"], "1w")

    def test_gdelt_timespans_are_mapped_to_supported_values(self):
        expected = {"day": "24h", "week": "1w", "month": "30d", "year": "3m"}
        for requested, timespan in expected.items():
            with self.subTest(requested=requested):
                session = FakeSession()
                discover_sources(
                    ["Manufacturing"], max_results=1, session=session,
                    time_range=requested, gdelt_request_interval=0,
                )
                self.assertEqual(session.calls[0][1]["timespan"], timespan)

    def test_gdelt_seen_timestamp_is_not_labeled_as_publication_date(self):
        session = FakeSession()
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session, gdelt_request_interval=0,
        )
        self.assertEqual(results[0].get("publication_date"), None)
        self.assertEqual(results[0].get("search_published_date"), "20261001T000000Z")

    def test_google_rss_pubdate_is_normalized_as_publication_date(self):
        session = FakeSession(gdelt_articles=[])
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session, gdelt_request_interval=0,
        )
        self.assertEqual(results[0]["publication_date"], "2026-10-01")
        self.assertIsNone(results[0]["search_published_date"])

    def test_google_rss_only_fills_remaining_slots(self):
        session = FakeSession(gdelt_articles=[{
            "url": "https://gdelt.example/one", "title": "GDELT article",
            "domain": "gdelt.example", "seendate": "20261001T000000Z",
        }])
        results = discover_sources(
            ["Manufacturing"], max_results=2, session=session, gdelt_request_interval=0,
        )
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(results), 2)
        self.assertEqual({row["url"] for row in results}, {
            "https://gdelt.example/one", "https://publisher.example/rss-report2",
        })
        self.assertEqual(
            {row["discovery_provider"] for row in results},
            {"GDELT", "Google News RSS"},
        )
        gdelt_params = next(params for url, params, _ in session.calls if "gdeltproject" in url)
        self.assertEqual(gdelt_params["maxrecords"], 2)

    def test_gdelt_429_retries_once_then_circuits_and_falls_back(self):
        clock = FakeClock()
        session = FakeSession(gdelt_status=429, clock=clock.monotonic)
        output = io.StringIO()
        with redirect_stdout(output):
            results = discover_sources(
                ["Manufacturing", "Healthcare"], max_results=1, session=session,
                gdelt_request_interval=0, gdelt_backoff=15, rss_request_interval=0,
                clock=clock.monotonic, sleeper=clock.sleep,
            )
        gdelt_calls = [call for call in session.calls if "gdeltproject" in call[0]]
        rss_calls = [call for call in session.calls if "news.google.com" in call[0]]
        self.assertEqual(len(gdelt_calls), 2)  # initial request and one retry
        self.assertEqual(len(rss_calls), 2)  # RSS fallback for both industries
        self.assertEqual(clock.sleeps, [15])
        self.assertTrue(results)
        self.assertIn("HTTP 429", output.getvalue())

    def test_gdelt_requests_are_paced(self):
        clock = FakeClock()
        session = FakeSession(clock=clock.monotonic)
        discover_sources(
            ["Manufacturing", "Healthcare"], max_results=1, session=session,
            gdelt_request_interval=5, clock=clock.monotonic, sleeper=clock.sleep,
        )
        times = [call[2] for call in session.calls if "gdeltproject" in call[0]]
        self.assertEqual(times, [0.0, 5.0])
        self.assertEqual(clock.sleeps, [5.0])


    def test_google_rss_429_retries_once_after_backoff(self):
        clock = FakeClock()
        session = FakeSession(gdelt_articles=[], clock=clock.monotonic, rss_statuses=[429, 200])
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session,
            gdelt_request_interval=0, rss_request_interval=0, rss_backoff=15,
            clock=clock.monotonic, sleeper=clock.sleep,
        )
        self.assertTrue(results)
        self.assertEqual(session.rss_call_count, 2)
        self.assertEqual(clock.sleeps, [15])


    def test_google_rss_retry_respects_request_interval_when_backoff_is_short(self):
        clock = FakeClock()
        session = FakeSession(gdelt_articles=[], clock=clock.monotonic, rss_statuses=[429, 200])
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session,
            gdelt_request_interval=0, rss_request_interval=5, rss_backoff=0,
            clock=clock.monotonic, sleeper=clock.sleep,
        )
        self.assertTrue(results)
        self.assertEqual(session.rss_call_count, 2)
        self.assertEqual(clock.sleeps, [5])

    def test_google_rss_repeated_429_circuits_for_rest_of_run(self):
        clock = FakeClock()
        session = FakeSession(
            gdelt_articles=[], clock=clock.monotonic, rss_statuses=[429, 429]
        )
        output = io.StringIO()
        with redirect_stdout(output):
            results = discover_sources(
                ["Manufacturing", "Healthcare"], max_results=1, session=session,
                gdelt_request_interval=0, rss_request_interval=0, rss_backoff=15,
                clock=clock.monotonic, sleeper=clock.sleep,
            )
        self.assertEqual(results, [])
        self.assertEqual(session.rss_call_count, 2)
        self.assertEqual(clock.sleeps, [15])
        self.assertIn("disabling RSS for this run", output.getvalue())

    def test_query_contains_industry_and_geography(self):
        self.assertIn('"Manufacturing"', make_query("Manufacturing", "India"))
        self.assertIn('"India"', make_query("Manufacturing", "India"))

    def test_google_news_wrapper_urls_are_rejected(self):
        self.assertTrue(_is_google_news_wrapper("https://news.google.com/rss/articles/example"))
        self.assertTrue(_is_google_news_wrapper("https://www.news.google.com/rss/articles/example"))
        self.assertFalse(_is_google_news_wrapper("https://publisher.example/article"))

    def test_gdelt_google_news_wrappers_are_rejected_and_rss_fills_slot(self):
        wrapper_url = "https://news.google.com/rss/articles/wrapped-story"
        session = FakeSession(gdelt_articles=[{
            "url": wrapper_url, "title": "Wrapped article",
            "domain": "news.google.com", "seendate": "20261001T000000Z",
        }])
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session, gdelt_request_interval=0,
        )
        self.assertEqual(len(session.calls), 2)  # GDELT wrapper rejected, RSS fallback used
        self.assertTrue(results)
        self.assertNotIn(wrapper_url, {row["url"] for row in results})
        self.assertEqual(results[0]["url"], "https://publisher.example/rss-report2")

    def test_candidate_urls_reject_non_http_and_credentials(self):
        self.assertTrue(_valid_candidate_url("https://example.com/article"))
        self.assertTrue(_valid_candidate_url("http://example.com/article"))
        self.assertFalse(_valid_candidate_url("javascript:alert(1)"))
        self.assertFalse(_valid_candidate_url("https://user:pass@example.com/article"))



class FakeTavilyResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {"results": [{
            "title": "Tavily workforce report",
            "url": "https://tavily-publisher.example/report",
            "content": "A publisher snippet about manufacturing workforce skills shortages.",
            "score": 0.91,
            "published_date": "2026-12-01",
        }]}


class TavilyDiscoveryTests(unittest.TestCase):
    def test_tavily_supplements_gdelt_and_rss_and_keeps_provider_metadata(self):
        session = FakeSession(gdelt_articles=[{
            "url": "https://gdelt.example/one", "title": "GDELT report",
            "domain": "gdelt.example", "seendate": "20261201T000000Z",
        }])
        post_calls = []
        session.post = lambda url, json, timeout: (
            post_calls.append((url, json, timeout)) or FakeTavilyResponse()
        )
        results = discover_sources(
            ["Manufacturing"], max_results=4, session=session,
            tavily_api_key="test-key", gdelt_request_interval=0,
        )
        providers = {row["discovery_provider"] for row in results}
        self.assertEqual(providers, {"GDELT", "Google News RSS", "Tavily"})
        tavily = next(row for row in results if row["discovery_provider"] == "Tavily")
        self.assertEqual(tavily["publication_date"], "2026-12-01")
        self.assertEqual(tavily["search_score"], 0.91)
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0][1]["api_key"], "test-key")
        self.assertFalse(post_calls[0][1]["include_raw_content"])

    def test_tavily_is_not_called_without_key(self):
        session = FakeSession(gdelt_articles=[{
            "url": "https://gdelt.example/one", "title": "GDELT report",
            "domain": "gdelt.example", "seendate": "20261201T000000Z",
        }])
        session.post = lambda *args, **kwargs: self.fail("Tavily should be opt-in")
        results = discover_sources(
            ["Manufacturing"], max_results=1, session=session,
            tavily_api_key="", gdelt_request_interval=0,
        )
        self.assertEqual(results[0]["discovery_provider"], "GDELT")

if __name__ == "__main__":
    unittest.main()
