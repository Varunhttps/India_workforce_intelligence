"""Public-source discovery using GDELT and Google News RSS."""
import os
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
RSS_MIN_INTERVAL_SECONDS = 5.0
RSS_RATE_LIMIT_BACKOFF_SECONDS = 15.0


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
            "discovery_provider": "GDELT",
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
            "discovery_provider": "Google News RSS",
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates


def _tavily_discover(client, industry, country, max_results, timeout, api_key):
    """Discover publisher URLs with Tavily; snippets are leads, not evidence."""
    if not api_key or max_results <= 0:
        return []
    query = f'"{industry}" workforce challenges skills shortages hiring {country or "global"}'
    response = client.post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key, "query": query, "topic": "news",
            "search_depth": "basic", "max_results": min(max_results, 20),
            "include_answer": False, "include_raw_content": False,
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
        published = item.get("published_date")
        candidates.append({
            "industry": industry, "country_searched": country,
            "title": item.get("title"), "url": url, "domain": parsed.netloc.lower(),
            "source_platform": source_platform(url),
            "source_class": classify_source_domain(parsed.netloc),
            "snippet": item.get("content"), "search_score": item.get("score"),
            "publication_date": _parse_rss_publication_date(published) or published,
            "search_published_date": None, "discovery_provider": "Tavily",
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates

def _status_code(exc):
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


def discover_sources(industries, country=None, max_results=8,
                   timeout=45, session=None, time_range="week", min_search_score=0.30,
                   gdelt_request_interval=GDELT_MIN_INTERVAL_SECONDS,
                   gdelt_backoff=GDELT_RATE_LIMIT_BACKOFF_SECONDS,
                   tavily_api_key=None,
                   rss_request_interval=RSS_MIN_INTERVAL_SECONDS,
                   rss_backoff=RSS_RATE_LIMIT_BACKOFF_SECONDS,
                   clock=time.monotonic, sleeper=time.sleep):
    """Discover public-source leads without API keys.

    GDELT is the primary provider, paced to respect its published request guidance.
    Google News RSS only fills the remaining slots when GDELT yields too few
    results. Both providers are paced; each gets one delayed 429 retry and is
    circuit-broken for the rest of the run after a repeated 429 or non-retryable
    client response, avoiding bursts of failed calls.
    Results are URL-deduplicated across all providers; publisher collection remains
    the verification stage before findings enter cumulative history.
    """
    if not 1 <= max_results <= 20:
        raise ValueError("max_results must be between 1 and 20.")
    if time_range not in GDELT_TIMESPANS:
        raise ValueError("time_range must be day, week, month or year.")
    if min(gdelt_request_interval, gdelt_backoff, rss_request_interval, rss_backoff) < 0:
        raise ValueError("Provider pacing and backoff values must be non-negative.")
    # Reserve roughly half the requested slots for each independent provider.
    # If one provider under-delivers or fails, the other can fill the remaining slots.
    gdelt_target = (max_results + 1) // 2
    client = session or requests.Session()
    tavily_api_key = tavily_api_key or os.getenv("TAVILY_API_KEY")
    found = {}
    search_countries = [part.strip() for part in str(country or "").split(",") if part.strip()] or [None]
    last_gdelt_request = None
    last_rss_request = None
    gdelt_disabled = False
    rss_disabled = False
    for industry in industries:
        for search_country in search_countries:
            gdelt_candidates = []
            if not gdelt_disabled:
                last_gdelt_request = _wait_for_gdelt_slot(
                    last_gdelt_request, gdelt_request_interval, clock, sleeper
                )
                try:
                    gdelt_candidates = _gdeltdiscover(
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
                            gdelt_candidates = _gdeltdiscover(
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

            # Keep a reserve from GDELT so it can fill slots if RSS under-delivers.
            country_candidates = gdelt_candidates[:gdelt_target]
            if len(country_candidates) < max_results:
                tavily_reserve = min(2, max_results) if tavily_api_key else 0
                remaining = max(0, max_results - len(country_candidates) - tavily_reserve)
                rss_candidates = []
                if not rss_disabled and remaining > 0:
                    last_rss_request = _wait_for_gdelt_slot(
                        last_rss_request, rss_request_interval, clock, sleeper
                    )
                    try:
                        rss_candidates = _google_rss_discover(
                            client, industry, search_country, remaining, timeout
                        )
                    except requests.HTTPError as exc:
                        status = _status_code(exc)
                        print(f"Google News RSS discovery unavailable for {industry} ({_provider_error(exc)}).")
                        if status == 429:
                            if rss_backoff > 0:
                                sleeper(rss_backoff)
                            last_rss_request = _wait_for_gdelt_slot(
                                last_rss_request, rss_request_interval, clock, sleeper
                            )
                            try:
                                rss_candidates = _google_rss_discover(
                                    client, industry, search_country, remaining, timeout
                                )
                            except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as retry_exc:
                                print(f"Google News RSS retry failed ({_provider_error(retry_exc)}); disabling RSS for this run.")
                                rss_disabled = True
                        elif status is not None and 400 <= status < 500:
                            rss_disabled = True
                    except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as exc:
                        print(f"Google News RSS discovery unavailable for {industry} ({_provider_error(exc)}).")
                        if isinstance(exc, ValueError):
                            rss_disabled = True
                urls = {item["url"] for item in country_candidates}
                country_candidates.extend(
                    item for item in rss_candidates if item["url"] not in urls
                )
                country_candidates = country_candidates[:max_results]
            # Reserve up to two slots for Tavily so it supplements both keyless providers.
            if tavily_api_key and len(country_candidates) < max_results:
                tavily_urls = {item["url"] for item in country_candidates}
                try:
                    tavily_candidates = _tavily_discover(
                        client, industry, search_country, max_results - len(country_candidates),
                        timeout, tavily_api_key,
                    )
                    country_candidates.extend(item for item in tavily_candidates if item["url"] not in tavily_urls)
                    country_candidates = country_candidates[:max_results]
                except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                    print(f"Tavily discovery unavailable for {industry} ({_provider_error(exc)}); continuing with existing providers.")
            if len(country_candidates) < max_results:
                selected_urls = {item["url"] for item in country_candidates}
                country_candidates.extend(
                    item for item in gdelt_candidates
                    if item["url"] not in selected_urls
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
