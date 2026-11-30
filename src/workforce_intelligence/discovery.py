"""Free, keyless public-source discovery using GDELT with Google News RSS fallback."""
import os
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from xml.etree import ElementTree as ET

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
TERMS = '("workforce" OR "worker" OR "employee" OR "labor shortage" OR "labour shortage" OR "skills gap" OR "skills shortage" OR hiring OR recruitment OR "talent shortage" OR retention OR attrition)'
LINKEDIN_TERMS = '"workforce shortage" OR "skills gap" OR "hiring difficulties" OR "production workers" OR "talent shortage"'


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


def _gdeltdiscover(client, industry, country, max_results, timeout):
    query = make_query(industry, country)
    response = client.get(GDELT_URL, params={
        "query": query, "mode": "artlist", "format": "json",
        "maxrecords": min(max_results, 75), "timespan": "1week", "sort": "datedesc",
    }, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    articles = data.get("articles", []) if isinstance(data, dict) else []
    candidates = []
    for item in articles:
        url = (item.get("url") or "").strip()
        if not _valid_candidate_url(url):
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


def _google_rss_discover(client, industry, country, max_results, timeout):
    query = f"{industry} workforce challenges {country or 'global'} {LINKEDIN_TERMS}"
    response = client.get(GOOGLE_NEWS_RSS_URL, params={
        "q": query, "hl": "en-US", "gl": "US", "ceid": "US:en",
    }, timeout=timeout)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    candidates = []
    for item in root.findall("./channel/item")[:max_results]:
        url = (item.findtext("link") or "").strip()
        if not _valid_candidate_url(url):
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
            "search_published_date": item.findtext("pubDate"),
            "publisher_author": source_name,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "discovery_status": "Candidate - not verified",
        })
    return candidates


def discover_sources(industries, api_key=None, country=None, max_results=8,
                   timeout=45, session=None, time_range="week", min_search_score=0.30):
    """Discover leads via free GDELT, adding Google News RSS as a fallback/coverage layer.

    Tavily is intentionally not called: it has a keyless path and avoids spending
    exhausted plan credits. The API-key argument remains for backwards compatibility.
    """
    if not 1 <= max_results <= 20:
        raise ValueError("max_results must be between 1 and 20.")
    if time_range not in {"day", "week", "month", "year"}:
        raise ValueError("time_range must be day, week, month or year.")
    client = session or requests.Session()
    found = {}
    search_countries = [part.strip() for part in str(country or "").split(",") if part.strip()] or [None]
    for industry in industries:
        for search_country in search_countries:
            # GDELT is the keyless primary provider. RSS supplements coverage and
            # is attempted even if GDELT returns no articles.
            for discoverer in (_gdeltdiscover, _google_rss_discover):
                try:
                    candidates = discoverer(client, industry, search_country, max_results, timeout)
                except (requests.RequestException, ValueError, ET.ParseError, KeyError, TypeError) as exc:
                    provider = "GDELT" if discoverer is _gdeltdiscover else "Google News RSS"
                    print(f"{provider} discovery unavailable for {industry} ({type(exc).__name__}); continuing with fallback.")
                    continue
                for candidate in candidates:
                    url = candidate["url"]
                    found.setdefault(url, candidate)
    priority = {
        "Government domain (heuristic)": 0,
        "Intergovernmental / multilateral (heuristic)": 1,
        "Academic domain (heuristic)": 2,
        "Research / consulting publisher (heuristic)": 3,
        "Possible industry body (heuristic)": 4,
        "Other / unclassified": 5,
    }
    return sorted(found.values(), key=lambda item: (
        priority.get(item.get("source_class"), 9),
        item.get("search_published_date") or "",
    ), reverse=False)
