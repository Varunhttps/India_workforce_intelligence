"""Multi-provider public-source discovery using GDELT, Google News RSS and Tavily."""
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import requests

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
TERMS = '("workforce" OR "worker" OR "employee" OR "labor shortage" OR "labour shortage" OR "skills gap" OR "skills shortage" OR hiring OR recruitment OR "talent shortage" OR retention OR attrition)'
RSS_TERMS = '"workforce shortage" OR "skills gap" OR "hiring difficulties" OR "production workers" OR "talent shortage"'
GDELT_TIMESPANS = {"day": "24h", "week": "1w", "month": "30d", "year": "3m"}
GDELT_MIN_INTERVAL_SECONDS = 5.0
GDELT_RATE_LIMIT_BACKOFF_SECONDS = 15.0


def source_platform(url):
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    return "LinkedIn" if host == "linkedin.com" or host.endswith(".linkedin.com") else "Web"


def classify_source_domain(domain):
    host = (domain or "").lower().split(":")[0].removeprefix("www.")
    if host.endswith(".gov") or ".gov." in host or host.endswith(".gov.uk") or host.endswith(".gov.in"):
        return "Government domain (heuristic)"
    if any(token in host for token in ("oecd.org", "ilo.org", "worldbank.org", "weforum.org", "europa.eu", "un.org")):
        return "Intergovernmental / multilateral (heuristic)"
    if host.endswith(".edu") or host.endswith(".ac.uk") or host.endswith(".ac.in"):
        return "Academic domain (heuristic)"
    if any(token in host for token in ("mckinsey.com", "deloitte.com", "pwc.com", "ey.com", "kpmg.com", "bcg.com")):
        return "Research / consulting publisher (heuristic)"
    if any(token in host for token in ("manufacturers", "industry", "association", "federation", "chamber")):
        return "Possible industry body (heuristic)"
    return "Other / unclassified"


def _phrase(value):
    value = str(value or "").strip()
    return f'"{value}"' if value else ""


def make_query(industry, country=None):
    parts = [_phrase(industry), TERMS]
    if country and country.strip():
        parts.insert(1, _phrase(country.strip()))
    return " ".join(part for part in parts if part)


def _valid_candidate_url(url):
    parsed = urlparse((url or "").strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc) and not parsed.username and not parsed.password


def _is_google_news_wrapper(url):
    """Google News RSS links are aggregator wrappers, not publisher article URLs."""
    host = (urlparse((url or "").strip()).hostname or "").lower().removeprefix("www.")
    return host == "news.google.com" or host.endswith(".news.google.com")


def _gdeltdiscover(client, industry, country, max_results, timeout, time_range="week"):
    query = make_query(industry, country)
    timespan = GDELT_TIMESPANS.get(time_range, "1w")
    response = client.get(GDELT_URL, params={
        "query": query, "mode": "ArtList", "format": "json",
        "maxrecords": min(max_results, 75), "timespan": timespan, "sort": "DateDesc",
    }, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("GDELT returned a non-object JSON response.")
    articles = data.get("articles", [])
    if not isinstance(articles, list):
        raise ValueError("GDELT article list is malformed.")
    candidates = []
    for item in articles:
        if not isinstance(item, dict):
            continue
        url = (item.get("url") or "").strip()
        if not _valid_candidate_url(url) or _is_google_news_wrapper(url):
            continue
        parsed = urlparse(url)
        candidates.append({
            "industry": industry, "country_searched": country,
            "title": item.get("title"), "url": url,
            "domain": (item.get("domain") or parsed.netloc).lower(),
            "source_platform": source_platform(url),
            "source_class": classify_source_domain(item.get("domain") or parsed.netloc),
            "snippet": None, "search_score": None,
            "search_published_date": item.get("seendate"),
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates


def _parse_rss_publication_date(value):
    """Normalize the publisher-supplied RSS publication timestamp to an ISO date."""
    if not value:
        return None
    try:
        return parsedate_to_datetime(str(value)).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _google_rss_discover(client, industry, country, max_results, timeout):
    query = f"{industry} workforce challenges {country or 'global'} {RSS_TERMS}"
    response = client.get(GOOGLE_NEWS_RSS_URL, params={
        "q": query, "hl": "en-US", "gl": "US", "ceid": "US:en",
    }, timeout=timeout)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    candidates = []
    for item in root.findall("./channel/item")[:max_results]:
        url = (item.findtext("link") or "").strip()
        if not _valid_candidate_url(url) or _is_google_news_wrapper(url):
            continue
        parsed = urlparse(url)
        title = (item.findtext("title") or "").strip()
        source = item.find("source")
        source_name = source.text.strip() if source is not None and source.text else None
        candidates.append({
            "industry": industry, "country_searched": country,
            "title": title, "url": url, "domain": parsed.netloc.lower(),
            "source_platform": source_platform(url),
            "source_class": classify_source_domain(parsed.netloc),
            "snippet": None, "search_score": None,
            "publication_date": _parse_rss_publication_date(item.findtext("pubDate")),
            "search_published_date": None,
            "publisher_author": source_name,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates



TAVILY_SEARCH_URL = "https://api.tavily.com/search"


def _tavily_discover(client, industry, country, api_key, max_results, timeout, time_range="week"):
    """Retrieve additional workforce sources from Tavily; preserve source-level dates."""
    if not api_key:
        return []
    query = f'{industry} workforce challenges labor shortage skills gap hiring recruitment {country or "global"}'
    response = client.post(
        TAVILY_SEARCH_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "query": query,
            "topic": "news",
            "search_depth": "advanced",
            "max_results": min(max_results, 20),
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
            "time_range": time_range,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("results", []), list):
        raise ValueError("Tavily returned a malformed search response.")
    candidates = []
    for item in payload.get("results", []):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not _valid_candidate_url(url) or _is_google_news_wrapper(url):
            continue
        parsed = urlparse(url)
        score = item.get("score")
        try:
            score = float(score) if score is not None else None
        except (TypeError, ValueError):
            score = None
        if score is not None and score < 0.30:
            continue
        candidates.append({
            "industry": industry, "country_searched": country,
            "title": str(item.get("title") or "").strip() or None,
            "url": url, "domain": (parsed.hostname or "").lower(),
            "source_platform": source_platform(url),
            "source_class": classify_source_domain(parsed.hostname or ""),
            "snippet": item.get("content"),
            "search_score": score,
            "publication_date": item.get("published_date"),
            "search_published_date": item.get("published_date"),
            "publisher_author": None,
            "discovery_provider": "Tavily",
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates

\ndef _status_code(exc):
    return getattr(getattr(exc, "response", None), "status_code", None)


def _provider_error(exc):
    status = _status_code(exc)
    return f"HTTP {status}" if status else type(exc).__name__


def _wait_for_gdelt_slot(last_request, interval, clock, sleeper):
    if last_request is None or interval <= 0:
        return clock()
    elapsed = clock() - last_request
    if elapsed < interval:
        sleeper(interval - elapsed)
    return clock()


def discover_sources(industries, api_key=None, country=None, max_results=8,
                   timeout=45, session=None, time_range="week", min_search_score=0.30,
                   gdelt_request_interval=GDELT_MIN_INTERVAL_SECONDS,
                   gdelt_backoff=GDELT_RATE_LIMIT_BACKOFF_SECONDS,
                   clock=time.monotonic, sleeper=time.sleep):
    """Discover public-source leads without API keys.

    GDELT is the primary provider, paced to respect its published request guidance.
    Google News RSS only fills the remaining slots when GDELT yields too few
    results. GDELT is circuit-broken for the rest of the run after a repeated
    429 or a non-retryable client response, avoiding a burst of failed calls.
    Tavily adds a second discovery stream when TAVILY_API_KEY is configured.\n    Results are URL-deduplicated across all providers; publisher collection remains\n    the verification stage before findings enter cumulative history.
    """
    if not 1 <= max_results <= 20:
        raise ValueError("max_results must be between 1 and 20.")
    if time_range not in GDELT_TIMESPANS:
        raise ValueError("time_range must be day, week, month or year.")
    if gdelt_request_interval < 0 or gdelt_backoff < 0:
        raise ValueError("GDELT pacing and backoff must be non-negative.")
    client = session or requests.Session()
    found = {}
    search_countries = [part.strip() for part in str(country or "").split(",") if part.strip()] or [None]
    last_gdelt_request = None
    gdelt_disabled = False
    for industry in industries:
        for search_country in search_countries:
            country_candidates = []
            if not gdelt_disabled:
                last_gdelt_request = _wait_for_gdelt_slot(
                    last_gdelt_request, gdelt_request_interval, clock, sleeper
                )
                try:
                    country_candidates = _gdeltdiscover(
                        client, industry, search_country, max_results, timeout, time_range
                    )
                except requests.HTTPError as exc:
                    status = _status_code(exc)
                    print(f"GDELT discovery unavailable for {industry} ({_provider_error(exc)}); continuing with RSS fallback.")
                    if status == 429:
                        # A single delayed retry; if still blocked, stop querying GDELT
                        # for this run and rely on the RSS fallback instead.
                        last_gdelt_request = _wait_for_gdelt_slot(
                            last_gdelt_request, gdelt_request_interval, clock, sleeper
                        )
                        if gdelt_backoff > 0:
                            sleeper(gdelt_backoff)
                        last_gdelt_request = clock()
                        try:
                            country_candidates = _gdeltdiscover(
                                client, industry, search_country, max_results, timeout, time_range
                            )
                        except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as retry_exc:
                            print(f"GDELT retry failed ({_provider_error(retry_exc)}); disabling GDELT for this run.")
                            gdelt_disabled = True
                    elif status is not None and 400 <= status < 500:
                        gdelt_disabled = True
                except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as exc:
                    print(f"GDELT discovery unavailable for {industry} ({_provider_error(exc)}); continuing with RSS fallback.")
                    if isinstance(exc, ValueError):
                        gdelt_disabled = True

            country_candidates = country_candidates[:max_results]
            if len(country_candidates) < max_results:
                remaining = max_results - len(country_candidates)
                try:
                    rss_candidates = _google_rss_discover(
                        client, industry, search_country, remaining, timeout
                    )
                except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as exc:
                    print(f"Google News RSS discovery unavailable for {industry} ({_provider_error(exc)}).")
                    rss_candidates = []
                urls = {item["url"] for item in country_candidates}
                country_candidates.extend(
                    item for item in rss_candidates if item["url"] not in urls
                )
                country_candidates = country_candidates[:max_results]
            for candidate in country_candidates:
                found.setdefault(candidate["url"], candidate)
    priority = {
        "Government domain (heuristic)": 0,
        "Intergovernmental / multilateral (heuristic)": 1,
        "Academic domain (heuristic)": 2,
        "Research / consulting publisher (heuristic)": 3,
        "Possible industry body (heuristic)": 4,
        "Other / unclassified": 5,
    }
    # Provider order is already newest-first; preserve it within each priority.
    return sorted(found.values(), key=lambda item: priority.get(item.get("source_class"), 9))
