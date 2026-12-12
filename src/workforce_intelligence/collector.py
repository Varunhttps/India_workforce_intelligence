"""Bounded source collection with URL, redirect, content-type and size safeguards."""
from __future__ import annotations
import hashlib
import json
import random
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from requests.exceptions import ProxyError as RequestsProxyError
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util import connection
from bs4 import BeautifulSoup

try:
    import trafilatura
except ImportError:
    trafilatura = None
try:
    import pymupdf as fitz
except ImportError:
    fitz = None

USER_AGENT = "GlobalWorkforceIntelligence/0.2 (+public-source research)"
MAX_BYTES = 15 * 1024 * 1024
TIMEOUT = 30
MAX_REDIRECTS = 5
REDIRECT_CODES = {301, 302, 303, 307, 308}


def _safe_name(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]


def _resolve_public_addresses(host, resolver=socket.getaddrinfo):
    """Resolve a host and reject it if any answer is not a public IP address."""
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(item[4][0])
                for item in resolver(host, None, type=socket.SOCK_STREAM)
            }
        except socket.gaierror as exc:
            raise ValueError("Could not resolve source hostname.") from exc
    if not addresses:
        raise ValueError("Source hostname did not resolve.")
    for address in addresses:
        if not address.is_global:
            raise ValueError("Private, local, reserved or non-public network addresses are not allowed.")
    return addresses


def _validate_public_url(url, resolver=socket.getaddrinfo):
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only absolute HTTP(S) URLs are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are not allowed.")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("Local hostnames are not allowed.")
    _resolve_public_addresses(host, resolver=resolver)
    return parsed


class _PinnedConnectionMixin:
    """Connect to the already-validated IP while retaining the original host for TLS."""
    def __init__(self, *args, pinned_ip, **kwargs):
        self.pinned_ip = str(ipaddress.ip_address(pinned_ip))
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        try:
            sock = connection.create_connection(
                (self.pinned_ip, self.port),
                self.timeout,
                source_address=self.source_address,
                socket_options=self.socket_options,
            )
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc
        except TimeoutError as exc:
            raise ConnectTimeoutError(
                self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})"
            ) from exc
        except OSError as exc:
            raise NewConnectionError(self, f"Failed to establish a pinned connection: {exc}") from exc
        sys.audit("http.client.connect", self, self.host, self.port)
        return sock


class _PinnedHTTPConnection(_PinnedConnectionMixin, HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnectionMixin, HTTPSConnection):
    pass


class _PinnedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _PinnedHTTPConnection


class _PinnedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


class _PinnedIPAdapter(HTTPAdapter):
    """Requests adapter that validates DNS answers and connects to one pinned IP."""
    def __init__(self, resolver=socket.getaddrinfo, *args, **kwargs):
        self._resolver = resolver
        self._pinned_pools = {}
        self._pinned_pools_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def _get_pinned_pool(self, url, proxies=None):
        if proxies and any(proxies.values()):
            raise RequestsProxyError("Proxy use is disabled for public-source collection.")
        parsed = _validate_public_url(url, resolver=self._resolver)
        host = parsed.hostname.rstrip(".").lower()
        # Resolve again for the connection choice, validating this exact answer set.
        # The chosen address is passed to the socket connection, so it cannot be
        # replaced by a later DNS answer during connect().
        addresses = _resolve_public_addresses(host, resolver=self._resolver)
        pinned_ip = sorted(addresses, key=lambda ip: (ip.version, int(ip)))[0].compressed
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        key = (scheme, host, port, pinned_ip)
        with self._pinned_pools_lock:
            pool = self._pinned_pools.get(key)
            if pool is None:
                pool_class = _PinnedHTTPSConnectionPool if scheme == "https" else _PinnedHTTPConnectionPool
                pool = pool_class(
                    host=host,
                    port=port,
                    pinned_ip=pinned_ip,
                    maxsize=self._pool_maxsize,
                    block=self._pool_block,
                )
                self._pinned_pools[key] = pool
        return pool

    # Requests 2.31 and 2.32+ call different adapter hooks; override both.
    def get_connection(self, url, proxies=None):
        return self._get_pinned_pool(url, proxies)

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        return self._get_pinned_pool(request.url, proxies)

    def close(self):
        with self._pinned_pools_lock:
            pools = list(self._pinned_pools.values())
            self._pinned_pools.clear()
        for pool in pools:
            pool.close()
        super().close()


def _extract_page_title(html_bytes):
    """Extract the article title from HTML metadata, not its URL."""
    soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "html.parser")
    for selector in ('meta[property="og:title"]', 'meta[name="twitter:title"]'):
        tag = soup.select_one(selector)
        if tag and tag.get("content"):
            title = tag["content"].strip()
            if title:
                return title
    if soup.title and soup.title.get_text(strip=True):
        return soup.title.get_text(" ", strip=True).strip()
    return None


def _extract_publisher_author(html_bytes):
    """Extract an article author or publisher from explicit metadata; use site name last."""
    soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "html.parser")
    generic = {"author", "publisher", "unknown", "none", "n/a", "na", "staff", "editorial team"}

    def clean(value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("alternateName")
            if value is None:
                return None
        if isinstance(value, list):
            names = [clean(item) for item in value]
            names = [name for name in names if name]
            return ", ".join(names) if names else None
        if not isinstance(value, str):
            return None
        value = re.sub(r"\s+", " ", value).strip()
        if not value or len(value) > 250 or value.casefold() in generic:
            return None
        if value.startswith(("http://", "https://")):
            return None
        return value

    def tag_value(tag):
        value = tag.get("content") or tag.get("value")
        if value:
            return clean(value)
        name_tag = tag.find(attrs={"itemprop": "name"})
        if name_tag:
            value = clean(name_tag.get_text(" ", strip=True))
            if value:
                return value
        return clean(tag.get_text(" ", strip=True))

    author_meta = []
    for selector in ('meta[name="author"]', 'meta[property="article:author"]',
                    'meta[name="article:author"]', 'meta[property="og:author"]',
                    'meta[name="twitter:creator"]'):
        for tag in soup.select(selector):
            value = tag_value(tag)
            if value:
                author_meta.append(value)
    for selector in ('[itemprop="author"]', '[rel="author"]'):
        for tag in soup.select(selector):
            value = tag_value(tag)
            if value:
                author_meta.append(value)

    jsonld_authors, jsonld_publishers = [], []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or script.get_text())
        except (TypeError, json.JSONDecodeError):
            continue
        stack = [payload]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if item.get("author") is not None:
                    value = clean(item.get("author"))
                    if value:
                        jsonld_authors.append(value)
                if item.get("publisher") is not None:
                    value = clean(item.get("publisher"))
                    if value:
                        jsonld_publishers.append(value)
                stack.extend(reversed([v for v in item.values() if isinstance(v, (dict, list))]))
            elif isinstance(item, list):
                stack.extend(reversed(item))

    publisher_meta = []
    for selector in ('meta[property="article:publisher"]', 'meta[name="publisher"]',
                    '[itemprop="publisher"]'):
        for tag in soup.select(selector):
            value = tag_value(tag)
            if value:
                publisher_meta.append(value)

    site_names = []
    for selector in ('meta[property="og:site_name"]', 'meta[name="application-name"]',
                    'meta[name="twitter:site"]'):
        for tag in soup.select(selector):
            value = tag_value(tag)
            if value:
                site_names.append(value)

    for candidates in (author_meta, jsonld_authors, publisher_meta, jsonld_publishers, site_names):
        if candidates:
            return candidates[0]
    return None


def _extract_labeled_publication_date(text):
    """Extract only an explicitly labeled publication date from visible document text."""
    labeled = re.search(
        r"(?:published(?: on)?|publication date|posted on|posted|date published|date issued|issued|release date)\s*[:\-]?\s*"
        r"([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
        str(text or ""), re.IGNORECASE,
    )
    if not labeled:
        return None
    value = labeled.group(1).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%B %d, %Y",
                "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _extract_publication_date(html_bytes, headers=None):
    """Extract a publisher-declared publication date, preferring explicit published metadata."""
    soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "html.parser")
    values = []

    # Explicit publication metadata has priority over generic date tags or visible timestamps.
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or tag.get("itemprop") or "").strip().casefold()
        if key in {"article:published_time", "og:published_time", "datepublished",
                   "pubdate", "publishdate", "publication_date"}:
            value = tag.get("content") or tag.get("datetime")
            if value:
                values.append(value.strip())

    for tag in soup.find_all(attrs={"itemprop": "datePublished"}):
        value = tag.get("content") or tag.get("datetime") or tag.get_text(" ", strip=True)
        if value:
            values.append(value.strip())

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or script.get_text())
        except (TypeError, json.JSONDecodeError):
            continue
        stack = [payload]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for key, value in item.items():
                    if str(key).casefold() == "datepublished" and isinstance(value, str):
                        values.append(value.strip())
                    elif isinstance(value, (dict, list)):
                        stack.append(value)
            elif isinstance(item, list):
                stack.extend(item)

    labeled_date = _extract_labeled_publication_date(soup.get_text(" ", strip=True))
    if labeled_date:
        values.append(labeled_date)

    # Generic date metadata and time elements are lower-confidence fallbacks.
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or tag.get("itemprop") or "").strip().casefold()
        if key == "date":
            value = tag.get("content") or tag.get("datetime")
            if value:
                values.append(value.strip())
    for tag in soup.find_all("time"):
        if tag.get("itemprop") == "datePublished":
            value = tag.get("datetime") or tag.get_text(" ", strip=True)
            if value:
                values.append(value.strip())

    for value in values:
        text = str(value).strip()
        candidates = (text, text[:10])
        for candidate in candidates:
            for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y",
                        "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
                try:
                    return datetime.strptime(candidate, fmt).date().isoformat()
                except ValueError:
                    pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
        try:
            return parsedate_to_datetime(text).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _extract_pdf_metadata(data):
    """Read descriptive PDF title/author metadata; creation timestamps are not publication dates."""
    if fitz is None:
        return {"title": None, "author": None}
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        metadata = doc.metadata or {}
        def clean(value):
            value = re.sub(r"\s+", " ", str(value or "")).strip()
            if not value or value.casefold() in {"untitled", "document", "microsoft word", "pdf"}:
                return None
            return value[:300]
        return {"title": clean(metadata.get("title")), "author": clean(metadata.get("author"))}
    finally:
        doc.close()


def _extract_pdf(data):
    if fitz is None:
        raise RuntimeError("Install PyMuPDF to extract PDF documents.")
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        return "\n".join(f"[Page {i + 1}]\n{page.get_text()}" for i, page in enumerate(doc))
    finally:
        doc.close()


def _extract_html(data, url):
    """Extract article text with layered fallbacks for publisher-specific HTML."""
    html = data.decode("utf-8", errors="replace")
    if trafilatura:
        try:
            extracted = trafilatura.extract(html, url=url, include_comments=False, include_tables=True)
            if extracted and extracted.strip():
                return extracted.strip()
        except Exception:
            # Publisher markup can break an extractor; continue with deterministic fallbacks.
            pass
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "form", "aside", "svg"]):
        tag.decompose()
    selectors = (
        "article", "main", '[role="main"]',
        ".article-body", ".article-content", ".story-body", ".post-content",
        ".entry-content", ".content__article-body", "#article-body",
    )
    candidates = []
    for selector in selectors:
        for node in soup.select(selector):
            text = node.get_text("\\n", strip=True)
            if len(text) >= 160:
                candidates.append(text)
    if candidates:
        return max(candidates, key=len)
    body = soup.body or soup
    return body.get_text("\\n", strip=True)

def _collect_document_once(url, output_dir, session=None, timeout=TIMEOUT, max_bytes=MAX_BYTES, max_redirects=MAX_REDIRECTS, min_domain_interval=1.0, clock=time.monotonic, sleeper=time.sleep):
    current_url = url
    owns_client = session is None
    client = session or requests.Session()
    if not isinstance(client, requests.Session):
        raise TypeError("Custom collector sessions must be requests.Session instances so IP pinning can be enforced.")
    client.trust_env = False
    pinned_adapter = getattr(client, "_gwi_pinned_ip_adapter", None)
    if not isinstance(pinned_adapter, _PinnedIPAdapter):
        pinned_adapter = _PinnedIPAdapter()
        client._gwi_pinned_ip_adapter = pinned_adapter
        client.mount("http://", pinned_adapter)
        client.mount("https://", pinned_adapter)
    response = None
    try:
        for hop in range(max_redirects + 1):
            if client.get_adapter(current_url) is not pinned_adapter:
                raise ValueError("Custom session adapter bypasses DNS-pinned collection.")
            _pace_domain_request(urlparse(current_url).hostname or "", min_domain_interval, clock, sleeper)
            response = client.get(
                current_url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf;q=0.9,*/*;q=0.1"},
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
            if response.status_code not in REDIRECT_CODES:
                break
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Redirect response did not include a Location header.")
            if hop >= max_redirects:
                raise ValueError("Source exceeded the maximum redirect count.")
            current_url = urljoin(current_url, location)
        if response is None:
            raise RuntimeError("Source request did not return a response.")

        with response:
            response.raise_for_status()
            final_url = response.url or current_url
            _validate_public_url(final_url)
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            declared = response.headers.get("Content-Length")
            if declared:
                try:
                    if int(declared) > max_bytes:
                        raise ValueError("Document exceeds configured size limit.")
                except ValueError as exc:
                    if "exceeds" in str(exc):
                        raise
            chunks, total = [], 0
            for chunk in response.iter_content(65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Document exceeds configured size limit.")
                chunks.append(chunk)
            data = b"".join(chunks)
            is_pdf = content_type == "application/pdf" or urlparse(final_url).path.lower().endswith(".pdf") or data[:5] == b"%PDF-"
            if not is_pdf and content_type not in {"text/html", "application/xhtml+xml", ""}:
                raise ValueError(f"Unsupported source content type: {content_type or 'unknown'}")
            pdf_metadata = _extract_pdf_metadata(data) if is_pdf else {}
            publication_date = None if is_pdf else _extract_publication_date(data, response.headers)
            page_title = pdf_metadata.get("title") if is_pdf else _extract_page_title(data)
            publisher_author = pdf_metadata.get("author") if is_pdf else _extract_publisher_author(data)
            text = _extract_pdf(data) if is_pdf else _extract_html(data, final_url)
            if is_pdf:
                publication_date = _extract_labeled_publication_date(text)
            if len(text.strip()) < 200:
                raise ValueError("Extracted text is too short to review reliably.")
            path = Path(output_dir)
            path.mkdir(parents=True, exist_ok=True)
            target = path / (_safe_name(url) + (".pdf.txt" if is_pdf else ".html.txt"))
            target.write_text(text, encoding="utf-8")
            return {
                "source_url": url, "final_url": final_url, "local_path": str(target),
                "content_type": content_type, "bytes_downloaded": total,
                "publication_date": publication_date, "page_title": page_title,
                "publisher_author": publisher_author,
                "extracted_characters": len(text), "collection_status": "Collected",
            }
    finally:
        if owns_client:
            client.close()


# Keep pacing state per publisher host. Locks are separate per host so a slow
# publisher does not delay requests to unrelated domains.
_DOMAIN_PACING_LAST = {}
_DOMAIN_PACING_LOCKS = {}
_DOMAIN_PACING_GUARD = threading.Lock()
RETRYABLE_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_RETRY_AFTER_SECONDS = 60.0


def _pace_domain_request(host, min_interval=1.0, clock=time.monotonic, sleeper=time.sleep):
    """Ensure requests to one publisher host are spaced without serializing other hosts."""
    host = str(host or "").casefold().rstrip(".")
    if not host or min_interval <= 0:
        return
    with _DOMAIN_PACING_GUARD:
        lock = _DOMAIN_PACING_LOCKS.setdefault(host, threading.Lock())
    with lock:
        previous = _DOMAIN_PACING_LAST.get(host)
        if previous is not None:
            remaining = min_interval - (clock() - previous)
            if remaining > 0:
                sleeper(remaining)
        _DOMAIN_PACING_LAST[host] = clock()


def _retry_after_seconds(response, now=None):
    """Read Retry-After as seconds or an HTTP date, with a strict upper bound."""
    if response is None:
        return 0.0
    headers = getattr(response, "headers", {}) or {}
    value = headers.get("Retry-After")
    if not value:
        return 0.0
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(value))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            current = now or datetime.now(timezone.utc)
            if current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            delay = (retry_at - current).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0.0
    return max(0.0, min(float(delay), MAX_RETRY_AFTER_SECONDS))


def collect_document(
    url, output_dir, session=None, timeout=TIMEOUT, max_bytes=MAX_BYTES,
    max_redirects=MAX_REDIRECTS, max_retries=2, backoff_factor=1.0,
    max_backoff=30.0, min_domain_interval=1.0, sleeper=time.sleep,
    random_source=random.uniform, clock=time.monotonic,
):
    """Collect one public document with bounded retries and per-domain pacing.

    Only transient network errors and HTTP 408/429/5xx responses are retried.
    Retry-After is honored when supplied; otherwise exponential backoff uses
    full jitter. Authentication, permission, validation, content and URL-safety
    errors fail immediately. Existing DNS pinning remains enforced by the
    underlying single-attempt collector.
    """
    if max_retries < 0:
        raise ValueError("max_retries must be non-negative.")
    if backoff_factor < 0 or max_backoff < 0 or min_domain_interval < 0:
        raise ValueError("Retry and pacing values must be non-negative.")

    owns_client = session is None
    client = session or requests.Session()
    try:
        for attempt in range(max_retries + 1):
            try:
                return _collect_document_once(
                    url, output_dir, session=client, timeout=timeout,
                    max_bytes=max_bytes, max_redirects=max_redirects,
                    min_domain_interval=min_domain_interval, clock=clock,
                    sleeper=sleeper,
                )
            except requests.HTTPError as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status not in RETRYABLE_HTTP_STATUSES or attempt >= max_retries:
                    raise
                retry_after = _retry_after_seconds(getattr(exc, "response", None))
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                if (
                    isinstance(exc, (requests.exceptions.ProxyError, requests.exceptions.SSLError))
                    or attempt >= max_retries
                ):
                    raise
                retry_after = 0.0

            ceiling = min(max_backoff, backoff_factor * (2 ** attempt))
            jitter = random_source(0.0, ceiling) if ceiling > 0 else 0.0
            delay = max(retry_after, max(0.0, min(float(jitter), max_backoff)))
            if delay > 0:
                sleeper(delay)
        raise RuntimeError("Document collection exhausted retries without a result.")
    finally:
        if owns_client:
            client.close()
