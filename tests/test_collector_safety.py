import unittest
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
from requests.adapters import HTTPAdapter
from urllib3.response import HTTPResponse

from workforce_intelligence.collector import (
    _PinnedHTTPConnection,
    _PinnedHTTPSConnectionPool,
    _PinnedIPAdapter,
    _validate_public_url,
    _pace_domain_request,
    _extract_html,
    collect_document,
)


class CollectorSafetyTests(unittest.TestCase):
    def test_rejects_private_ip(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://127.0.0.1/report")

    def test_rejects_localhost(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://localhost/report")

    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            _validate_public_url("file:///etc/passwd")

    def test_rejects_url_credentials(self):
        with self.assertRaises(ValueError):
            _validate_public_url("https://user:pass@example.com/report")

    def test_rejects_dns_resolving_to_private_address(self):
        def fake_resolver(host, port, type=None):
            return [(None, None, None, None, ("10.0.0.5", 0))]
        with self.assertRaises(ValueError):
            _validate_public_url("https://example.com/report", resolver=fake_resolver)

    def test_rejects_mixed_public_and_private_dns_answers(self):
        def fake_resolver(host, port, type=None):
            return [
                (None, None, None, None, ("8.8.8.8", 0)),
                (None, None, None, None, ("192.168.1.8", 0)),
            ]
        with self.assertRaises(ValueError):
            _validate_public_url("https://example.com/report", resolver=fake_resolver)

    def test_adapter_pins_validated_dns_answer(self):
        def fake_resolver(host, port, type=None):
            return [(None, None, None, None, ("8.8.8.8", 0))]
        adapter = _PinnedIPAdapter(resolver=fake_resolver)
        pool = adapter.get_connection("https://example.com/report", proxies={})
        self.assertIsInstance(pool, _PinnedHTTPSConnectionPool)
        self.assertEqual(pool.conn_kw["pinned_ip"], "8.8.8.8")
        adapter.close()

    def test_re_resolved_private_address_is_rejected_before_pool_creation(self):
        answers = iter([
            [(None, None, None, None, ("8.8.8.8", 0))],
            [(None, None, None, None, ("127.0.0.1", 0))],
        ])
        def changing_resolver(host, port, type=None):
            return next(answers)
        adapter = _PinnedIPAdapter(resolver=changing_resolver)
        with self.assertRaises(ValueError):
            adapter.get_connection("https://example.com/report", proxies={})
        adapter.close()

    def test_adapter_rejects_proxy(self):
        from requests.exceptions import ProxyError
        resolver = lambda *a, **kw: [(None, None, None, None, ("8.8.8.8", 0))]
        adapter = _PinnedIPAdapter(resolver=resolver)
        with self.assertRaises(ProxyError):
            adapter.get_connection("https://example.com/report", proxies={"https": "http://proxy.local"})
        adapter.close()

    def test_custom_session_adapter_cannot_bypass_pinning(self):
        session = requests.Session()
        session.mount("https://example.com/", HTTPAdapter())
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "bypasses DNS-pinned collection"):
                collect_document("https://example.com/report", tmp, session=session)
        session.close()

    def test_adapter_pins_real_requests_transport_without_network(self):
        def fake_resolver(host, port, type=None):
            return [(None, None, None, None, ("8.8.8.8", 0))]
        session = requests.Session()
        session.trust_env = False
        adapter = _PinnedIPAdapter(resolver=fake_resolver)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        with patch.object(
            _PinnedHTTPSConnectionPool,
            "urlopen",
            return_value=HTTPResponse(
                body=b"ok", status=200, headers={"Content-Type": "text/plain"},
                preload_content=False,
            ),
        ) as mocked_urlopen:
            response = session.get("https://example.com/", timeout=2, stream=True)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(mocked_urlopen.called)
            self.assertEqual(
                next(iter(adapter._pinned_pools.values())).conn_kw["pinned_ip"],
                "8.8.8.8",
            )
            response.close()
        session.close()

    def test_connection_uses_pinned_ip_not_hostname(self):
        connection = _PinnedHTTPConnection(
            host="example.com", port=80, pinned_ip="8.8.8.8", timeout=2,
        )
        fake_socket = object()
        with patch(
            "workforce_intelligence.collector.connection.create_connection",
            return_value=fake_socket,
        ) as connect:
            result = connection._new_conn()
        self.assertIs(result, fake_socket)
        self.assertEqual(connect.call_args.args[0], ("8.8.8.8", 80))
        self.assertEqual(connect.call_args.kwargs["source_address"], connection.source_address)
        self.assertEqual(connect.call_args.kwargs["socket_options"], connection.socket_options)


    def test_collector_returns_publisher_author_metadata_without_network(self):
        html = (
            b'<html><head><meta name="author" content="Jane Doe"></head><body><p>'
            + b"Workforce planning research demonstrates that the organization is changing hiring and training practices. " * 12
            + b"</p></body></html>"
        )
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "text/html"
        response.headers["Content-Length"] = str(len(html))
        response.url = "https://example.org/article"
        response.raw = BytesIO(html)
        response.iter_content = lambda chunk_size: iter([html])
        with TemporaryDirectory() as tmp:
            with patch("workforce_intelligence.collector.requests.Session.get", return_value=response), \
                 patch("workforce_intelligence.collector._validate_public_url", return_value=None):
                result = collect_document("https://example.org/article", tmp)
        self.assertEqual(result["publisher_author"], "Jane Doe")


    def test_retries_transient_503_and_honors_retry_after(self):
        response = requests.Response()
        response.status_code = 503
        response.headers["Retry-After"] = "2"
        error = requests.HTTPError(response=response)
        expected = {"local_path": "collected.txt"}
        sleeps = []
        with TemporaryDirectory() as tmp, patch(
            "workforce_intelligence.collector._collect_document_once",
            side_effect=[error, expected],
        ) as collect_once:
            result = collect_document(
                "https://retry-test.example/article", tmp,
                max_retries=1, backoff_factor=1, max_backoff=5,
                min_domain_interval=0, sleeper=sleeps.append,
                random_source=lambda low, high: 0,
            )
        self.assertEqual(result, expected)
        self.assertEqual(collect_once.call_count, 2)
        self.assertEqual(sleeps, [2.0])

    def test_does_not_retry_non_transient_403(self):
        response = requests.Response()
        response.status_code = 403
        error = requests.HTTPError(response=response)
        with TemporaryDirectory() as tmp, patch(
            "workforce_intelligence.collector._collect_document_once",
            side_effect=error,
        ) as collect_once:
            with self.assertRaises(requests.HTTPError):
                collect_document(
                    "https://forbidden-test.example/article", tmp,
                    max_retries=3, min_domain_interval=0,
                    sleeper=lambda delay: self.fail("403 must not be retried"),
                )
        collect_once.assert_called_once()

    def test_retries_transient_connection_error_with_jitter(self):
        expected = {"local_path": "collected.txt"}
        sleeps = []
        with TemporaryDirectory() as tmp, patch(
            "workforce_intelligence.collector._collect_document_once",
            side_effect=[requests.ConnectionError("temporary"), expected],
        ) as collect_once:
            result = collect_document(
                "https://connection-test.example/article", tmp,
                max_retries=1, backoff_factor=1, max_backoff=5,
                min_domain_interval=0, sleeper=sleeps.append,
                random_source=lambda low, high: high,
            )
        self.assertEqual(result, expected)
        self.assertEqual(collect_once.call_count, 2)
        self.assertEqual(sleeps, [1.0])

    def test_domain_pacing_waits_only_for_same_host_interval(self):
        from workforce_intelligence.collector import _DOMAIN_PACING_LAST
        host = "pacing-unit-test.example"
        _DOMAIN_PACING_LAST.pop(host, None)
        now = [0.0]
        sleeps = []

        def clock():
            return now[0]

        def sleeper(delay):
            sleeps.append(delay)
            now[0] += delay

        _pace_domain_request(host, min_interval=1.5, clock=clock, sleeper=sleeper)
        _pace_domain_request(host, min_interval=1.5, clock=clock, sleeper=sleeper)
        self.assertEqual(sleeps, [1.5])
        self.assertEqual(_DOMAIN_PACING_LAST[host], 1.5)


    def test_html_extraction_prefers_article_container_over_site_navigation(self):
        html = (
            "<html><body><nav>Navigation menu with unrelated links</nav>"
            "<main><article><h1>Manufacturing workforce report</h1>"
            + "<p>Factory employers report persistent skilled worker shortages. </p>" * 12
            + "</article></main><footer>Footer and cookie policy</footer></body></html>"
        ).encode("utf-8")
        with patch("workforce_intelligence.collector.trafilatura", None):
            extracted = _extract_html(html, "https://example.org/report")
        self.assertIn("Manufacturing workforce report", extracted)
        self.assertIn("skilled worker shortages", extracted)
        self.assertNotIn("Navigation menu", extracted)
        self.assertNotIn("cookie policy", extracted)

    def test_html_extraction_falls_back_to_body_when_no_article_container(self):
        html = ("<html><body><div>" + "A workforce skills gap affects production. " * 8 + "</div></body></html>").encode()
        with patch("workforce_intelligence.collector.trafilatura", None):
            extracted = _extract_html(html, "https://example.org/report")
        self.assertIn("workforce skills gap", extracted)

    def test_html_body_fallback_uses_real_newline_separator(self):
        html = (
            "<html><body><div>First workforce paragraph.</div>"
            "<div>Second skills paragraph.</div></body></html>"
        ).encode("utf-8")
        with patch("workforce_intelligence.collector.trafilatura", None):
            extracted = _extract_html(html, "https://example.org/plain-body")
        self.assertEqual(
            extracted,
            "First workforce paragraph.\nSecond skills paragraph.",
        )
        self.assertNotIn("\\n", extracted)

if __name__ == "__main__":
    unittest.main()
