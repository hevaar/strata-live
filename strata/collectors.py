from __future__ import annotations
import csv
import hashlib
import io
import logging
import os
import re
import html as html_lib
import xml.etree.ElementTree as ET
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .db import Article, SourceHealth, AppState

LOG = logging.getLogger("strata.collectors")
USER_AGENT = "STRATA-Live/0.1 (personal open-source geopolitical monitoring; contact: admin)"


def make_session() -> requests.Session:
    s = requests.Session()
    # Do not hammer GDELT with automatic 429 retries. A rate-limited source is
    # recorded as unavailable and retried on a later rotation instead.
    retry = Retry(total=2, connect=2, read=2, backoff_factor=1.5,
                  status_forcelist=(500, 502, 503, 504),
                  allowed_methods=frozenset(["GET", "POST"]),
                  respect_retry_after_header=True)
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    s.headers.update({"User-Agent": USER_AGENT})
    return s

HTTP = make_session()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_gdelt_date(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%d%H%M%S"):
        try:
            dt = datetime.strptime(value, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def safe_datetime(value) -> datetime | None:
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        raw = str(value).strip()
        try:
            iso = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return iso.replace(tzinfo=timezone.utc) if iso.tzinfo is None else iso.astimezone(timezone.utc)
        except ValueError:
            return parsedate_to_datetime(raw).astimezone(timezone.utc)
    except Exception:
        return None


def canonical_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        p = urlsplit(url.strip())
        if not p.scheme or not p.netloc:
            return url.strip()
        ignored = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ref", "ocid"}
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in ignored]
        path = p.path.rstrip("/") or "/"
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, urlencode(query), ""))
    except Exception:
        return url.strip()


def fingerprint_for(item: dict) -> str:
    # Provider-native IDs take precedence over generic landing-page URLs. This is
    # essential for feeds such as ACLED/FIRMS where many events share one URL.
    external_id = item.get("external_id")
    if external_id:
        base = f"external:{item.get('source_name','unknown')}:{external_id}"
    else:
        url = canonical_url(item.get("url"))
        if url:
            base = "url:" + url
        else:
            title = re.sub(r"\W+", " ", (item.get("title") or "").lower()).strip()
            day = (item.get("published_at") or utcnow()).strftime("%Y-%m-%d")
            base = f"no-url:{item.get('source_name','unknown')}:{title}:{day}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def priority_match(title: str, snippet: str, terms: list[str]) -> bool:
    haystack = f"{title} {snippet}".lower()
    return any(term.lower() in haystack for term in terms)


def store_item(session, item: dict, priority_terms: list[str]) -> tuple[Article, bool]:
    """Insert or merge an item; returns (row, inserted). Cross-posts are merged by URL fingerprint."""
    item = dict(item)
    item["url"] = canonical_url(item.get("url"))
    fp = fingerprint_for(item)
    row = session.query(Article).filter(Article.fingerprint == fp).one_or_none()
    tags = list(dict.fromkeys(item.get("theatre_tags") or []))
    if row:
        row.theatre_tags = list(dict.fromkeys((row.theatre_tags or []) + tags))
        # Provider-native records (e.g. ACLED) can be revised by the upstream
        # dataset. Refresh source facts while preserving analyst review fields.
        new_snippet = item.get("snippet") or ""
        if item.get("external_id"):
            if new_snippet:
                row.snippet = new_snippet[:5000]
            if item.get("raw") is not None:
                row.raw = item["raw"]
            if item.get("title"):
                row.title = item["title"][:1000]
            if item.get("published_at") is not None:
                row.published_at = item["published_at"]
            if item.get("latitude") is not None:
                row.latitude = item["latitude"]
            if item.get("longitude") is not None:
                row.longitude = item["longitude"]
        elif len(new_snippet) > len(row.snippet or ""):
            row.snippet = new_snippet[:5000]
        if item.get("raw"):
            merged_raw = dict(row.raw or {})
            prior_profile = merged_raw.get("source_profile")
            incoming_profile = item["raw"].get("source_profile")
            merged_raw.update(item["raw"])
            row.raw = merged_raw
            # Older articles received automatic B/C defaults before source
            # provenance existed. When the profile is first attached, reset
            # unreviewed records to U; only the analyst should assign A-D.
            if incoming_profile and not prior_profile and row.review_status == "Unreviewed":
                row.source_quality = "U"
        return row, False

    title = (item.get("title") or "Untitled source item").strip()[:1000]
    snippet = (item.get("snippet") or "").strip()[:5000]
    row = Article(
        fingerprint=fp,
        source_name=(item.get("source_name") or "Unknown source")[:200],
        source_type=(item.get("source_type") or "aggregator")[:40],
        title=title,
        url=item.get("url"),
        snippet=snippet,
        published_at=item.get("published_at"),
        collected_at=utcnow(),
        theatre_tags=tags,
        source_quality=(item.get("source_quality") or "U")[:1],
        review_status="Unreviewed",
        confidence="Unassessed",
        priority_review=priority_match(title, snippet, priority_terms),
        latitude=item.get("latitude"),
        longitude=item.get("longitude"),
        raw=item.get("raw"),
    )
    session.add(row)
    session.flush()
    return row, True


def record_health(session, name: str, ok: bool, message: str, count: int = 0) -> None:
    row = session.query(SourceHealth).filter(SourceHealth.source_name == name).one_or_none()
    now = utcnow()
    if row is None:
        row = SourceHealth(source_name=name)
        session.add(row)
    row.last_attempt = now
    row.ok = ok
    row.message = (message or "")[:2000]
    row.items_added = int(count)
    if ok:
        row.last_success = now


def collect_gdelt(session, cfg: dict, priority_terms: list[str]) -> int:
    """Collect one rotating theatre query per cycle to respect the DOC API's rate limits."""
    total = 0
    if os.getenv("GDELT_ENABLED", "true").lower() not in {"1", "true", "yes", "on"}:
        return 0
    theatres = cfg["gdelt_theatres"] if "gdelt_theatres" in cfg else cfg.get("theatres", [])
    for theatre in theatres:
        name = f"GDELT · {theatre['name']}"
        try:
            params = {
                "query": theatre["gdelt_query"],
                "mode": "ArtList",
                "format": "json",
                "maxrecords": 50,
                # One of six theatres is searched each cycle; 4h overlap protects
                # against delayed Actions runs and the 90-minute full rotation.
                "timespan": cfg.get("app", {}).get("gdelt_timespan", "4h"),
                "sort": "DateDesc",
            }
            response = HTTP.get(
                "https://api.gdeltproject.org/api/v2/doc/doc",
                params=params,
                timeout=35,
                headers={"Accept": "application/json"},
            )
            if response.status_code == 429:
                raise RuntimeError(
                    "GDELT DOC API rate-limited this runner (HTTP 429). "
                    "No rapid retry was attempted; this theatre will be retried on its next rotation."
                )
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").lower()
            if "json" not in content_type:
                body_preview = re.sub(r"\s+", " ", response.text or "")[:180]
                raise ValueError(
                    f"GDELT returned non-JSON content (HTTP {response.status_code}, "
                    f"Content-Type={content_type or 'missing'}): {body_preview}"
                )
            try:
                payload = response.json()
            except requests.exceptions.JSONDecodeError as exc:
                raise ValueError("GDELT returned malformed JSON despite a JSON content type.") from exc
            if not isinstance(payload, dict):
                raise ValueError("GDELT returned an unexpected JSON structure.")
            articles = payload.get("articles", [])
            added = 0
            for article in articles:
                title = article.get("title") or ""
                url = article.get("url") or article.get("url_mobile")
                if not title or not url:
                    continue
                _, inserted = store_item(session, {
                    "source_name": article.get("domain") or "GDELT indexed source",
                    "source_type": "GDELT",
                    "title": title,
                    "url": url,
                    "snippet": article.get("excerpt") or article.get("description") or "",
                    "published_at": parse_gdelt_date(article.get("seendate")),
                    "theatre_tags": [theatre["id"]],
                    "source_quality": "C",
                    "raw": {
                        "seendate": article.get("seendate"),
                        "domain": article.get("domain"),
                        "sourcecountry": article.get("sourcecountry"),
                        "language": article.get("language"),
                        "source_profile": {
                            "source_class": "aggregated_publisher_index",
                            "collection_priority": "discovery",
                            "perspective_note": "Publisher indexed by GDELT; the originating publisher's ownership and editorial position should be assessed separately.",
                        },
                    },
                }, priority_terms)
                if inserted:
                    added += 1
            total += added
            record_health(
                session, name, True,
                f"Fetched {len(articles)} articles; inserted {added} new records. One theatre is queried per collection cycle.",
                added,
            )
            session.commit()
        except Exception as exc:
            session.rollback()
            LOG.exception("GDELT collection failed for %s", theatre["name"])
            record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
    return total

def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _feed_entries(xml_text: str) -> list[dict]:
    """Small RSS 2.0 / Atom parser using only the Python standard library."""
    root = ET.fromstring(xml_text)
    entries = []
    for node in root.iter():
        if _xml_local_name(node.tag) not in {"item", "entry"}:
            continue
        fields = {}
        links = []
        for child in list(node):
            key = _xml_local_name(child.tag)
            if key == "link":
                href = child.attrib.get("href") or (child.text or "").strip()
                if href:
                    links.append((child.attrib.get("rel", "alternate"), href))
            elif key in {"title", "description", "summary", "content", "pubdate", "published", "updated", "id", "guid"}:
                text_value = "".join(child.itertext()).strip()
                if text_value:
                    fields[key] = text_value
        link = next((v for rel, v in links if rel == "alternate"), links[0][1] if links else None)
        if link and not str(link).startswith(("http://", "https://")):
            link = None
        entries.append({
            "title": fields.get("title", ""),
            "link": link,
            "summary": fields.get("summary") or fields.get("description") or fields.get("content", ""),
            "published": fields.get("published") or fields.get("pubdate") or fields.get("updated"),
            "id": fields.get("id") or fields.get("guid"),
        })
    return entries


def collect_rss(session, cfg: dict, priority_terms: list[str]) -> int:
    total = 0
    for feed_cfg in cfg.get("feeds", []):
        name = f"RSS · {feed_cfg.get('name', feed_cfg['url'])}"
        try:
            response = HTTP.get(feed_cfg["url"], timeout=30)
            response.raise_for_status()
            entries = _feed_entries(response.text)
            added = 0
            for e in entries[:100]:
                title = e.get("title") or ""
                if not title:
                    continue
                published = safe_datetime(e.get("published"))
                summary = html_lib.unescape(re.sub(r"<[^>]+>", " ", e.get("summary") or ""))
                theatres = feed_cfg.get("theatres", ["global"])
                _, inserted = store_item(session, {
                    "source_name": feed_cfg.get("name", "RSS publisher"),
                    "source_type": "RSS",
                    "title": title,
                    "url": e.get("link"),
                    "snippet": summary,
                    "published_at": published,
                    "theatre_tags": theatres,
                    "source_quality": feed_cfg.get("source_quality", "C"),
                    "raw": {
                        "feed_url": feed_cfg["url"],
                        "id": e.get("id"),
                        "source_profile": {
                            "source_class": feed_cfg.get("source_class", "publisher"),
                            "origin_country": feed_cfg.get("origin_country", "Unspecified"),
                            "perspective_note": feed_cfg.get("perspective_note", "Publisher perspective not yet profiled."),
                            "collection_priority": feed_cfg.get("collection_priority", "discovery"),
                        },
                    },
                }, priority_terms)
                if inserted:
                    added += 1
            total += added
            record_health(session, name, True, f"Fetched {len(entries)} entries; inserted {added} new records.", added)
            session.commit()
        except Exception as exc:
            session.rollback()
            LOG.exception("RSS collection failed for %s", name)
            record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
    return total


def extract_webpage_entries(html_text: str, base_url: str, page_cfg: dict) -> list[dict]:
    """Extract headline links from a public institutional page using narrow path rules."""
    soup = BeautifulSoup(html_text, "html.parser")
    base = urlsplit(base_url)
    allowed_prefixes = page_cfg.get("path_prefixes", [])
    seen = set()
    entries = []
    for anchor in soup.find_all("a", href=True):
        title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        if len(title) < 28 or len(title) > 350:
            continue
        href = urljoin(base_url, anchor.get("href", ""))
        parsed = urlsplit(href)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != base.netloc.lower():
            continue
        if not any(parsed.path.startswith(prefix) for prefix in allowed_prefixes):
            continue
        canonical = canonical_url(href)
        if not canonical or canonical == canonical_url(base_url) or canonical in seen:
            continue
        seen.add(canonical)

        container = anchor.find_parent(["article", "li"]) or anchor.parent
        snippet = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip() if container else ""
        if snippet.startswith(title):
            snippet = snippet[len(title):].strip(" |—-:·")
        if len(snippet) < 40 or snippet == title:
            snippet = ""

        published = None
        time_node = container.find("time") if container else None
        if time_node:
            published = safe_datetime(time_node.get("datetime") or time_node.get_text(" ", strip=True))
        entries.append({"title": title, "link": canonical, "summary": snippet[:2000], "published": published})
    return entries


def collect_web_pages(session, cfg: dict, priority_terms: list[str]) -> int:
    """Collect headline links from configured official/institutional HTML bulletins."""
    total = 0
    for page_cfg in cfg.get("web_pages", []):
        name = f"WEB · {page_cfg.get('name', page_cfg['url'])}"
        try:
            response = HTTP.get(
                page_cfg["url"], timeout=35,
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            response.raise_for_status()
            entries = extract_webpage_entries(response.text, page_cfg["url"], page_cfg)
            added = 0
            for entry in entries[:100]:
                profile = {
                    "source_class": page_cfg.get("source_class", "official_web_page"),
                    "origin_country": page_cfg.get("origin_country", "Unspecified"),
                    "perspective_note": page_cfg.get("perspective_note", "Official source; represents the issuing institution's position."),
                    "collection_priority": page_cfg.get("collection_priority", "primary"),
                }
                _, inserted = store_item(session, {
                    "source_name": page_cfg.get("name", "Official institutional page"),
                    "source_type": "Official webpage",
                    "title": entry["title"],
                    "url": entry["link"],
                    "snippet": entry.get("summary") or "",
                    "published_at": entry.get("published"),
                    "theatre_tags": page_cfg.get("theatres", ["global"]),
                    "source_quality": page_cfg.get("source_quality", "B"),
                    "raw": {"source_page_url": page_cfg["url"], "source_profile": profile},
                }, priority_terms)
                if inserted:
                    added += 1
            total += added
            record_health(
                session, name, True,
                f"Found {len(entries)} matching headline links; inserted {added} new records.",
                added,
            )
            session.commit()
        except Exception as exc:
            session.rollback()
            LOG.exception("Institutional webpage collection failed for %s", name)
            record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
    return total


def collect_x(session, cfg: dict, priority_terms: list[str]) -> int:
    token = os.getenv("X_BEARER_TOKEN", "").strip()
    if not token:
        return 0
    total = 0
    max_pages = int(os.getenv("X_MAX_PAGES_PER_THEATRE", "2"))
    for theatre in cfg.get("theatres", []):
        name = f"X Recent Search · {theatre['name']}"
        try:
            next_token = None
            fetched = 0
            added = 0
            for _page in range(max_pages):
                params = {"query": theatre.get("x_query", ""), "max_results": 100,
                          "tweet.fields": "created_at,author_id,lang,public_metrics"}
                if next_token:
                    params["next_token"] = next_token
                r = HTTP.get("https://api.x.com/2/tweets/search/recent", params=params,
                             headers={"Authorization": f"Bearer {token}"}, timeout=30)
                r.raise_for_status()
                payload = r.json()
                posts = payload.get("data", [])
                fetched += len(posts)
                for post in posts:
                    post_id = post.get("id")
                    text = post.get("text", "")
                    _, inserted = store_item(session, {
                        "source_name": f"X user {post.get('author_id', 'unknown')}",
                        "source_type": "X API",
                        "title": text[:500] or f"X post {post_id}",
                        "url": f"https://x.com/i/web/status/{post_id}" if post_id else None,
                        "external_id": str(post_id) if post_id else None,
                        "snippet": text,
                        "published_at": datetime.fromisoformat(post["created_at"].replace("Z", "+00:00")) if post.get("created_at") else None,
                        "theatre_tags": [theatre["id"]],
                        "source_quality": "C",
                        "raw": {"post_id": post_id, "author_id": post.get("author_id"), "lang": post.get("lang"), "metrics": post.get("public_metrics")},
                    }, priority_terms)
                    if inserted:
                        added += 1
                next_token = (payload.get("meta") or {}).get("next_token")
                session.commit()
                if not next_token or not posts:
                    break
            total += added
            note = f"Fetched {fetched} posts across up to {max_pages} pages; inserted {added} new records."
            if fetched >= max_pages * 100 and next_token:
                note += " Page cap reached; increase X_MAX_PAGES_PER_THEATRE if permitted by the API plan."
            record_health(session, name, True, note, added)
            session.commit()
        except Exception as exc:
            session.rollback()
            LOG.exception("X collection failed for %s", theatre["name"])
            record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
    return total


def _acled_token() -> str:
    username = os.getenv("ACLED_USERNAME", "").strip()
    password = os.getenv("ACLED_PASSWORD", "").strip()
    if not username or not password:
        return ""
    # Current ACLED OAuth password grant as documented by ACLED; token lives 24h.
    r = HTTP.post("https://acleddata.com/oauth/token", data={
        "username": username, "password": password, "grant_type": "password",
        "client_id": "acled", "scope": "authenticated"
    }, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def collect_acled(session, cfg: dict, priority_terms: list[str]) -> int:
    username = os.getenv("ACLED_USERNAME", "").strip()
    password = os.getenv("ACLED_PASSWORD", "").strip()
    if not username or not password:
        return 0
    try:
        token = _acled_token()
    except Exception as exc:
        record_health(session, "ACLED API", False, f"Authentication failed: {exc}", 0)
        session.commit()
        return 0

    total = 0
    since = int((datetime.now(timezone.utc) - timedelta(days=7)).timestamp())
    fields = "event_id_cnty|event_date|event_type|sub_event_type|actor1|actor2|country|region|admin1|location|latitude|longitude|source|notes|fatalities|timestamp"
    name = "ACLED API · Global updates"
    try:
        cursor = 0
        fetched = 0
        added = 0
        page_cap_reached = False
        # One global updated-since query feeds all six theatre views. Country/region
        # tagging happens locally, so events are not missed just because the same
        # event belongs to multiple overlapping geopolitical theatres.
        max_pages = int(os.getenv("ACLED_MAX_PAGES", "10"))
        for page_no in range(max_pages):
            params = {"_format": "json", "timestamp": since,
                      "timestamp_where": ">", "limit": 1000, "cursor": cursor,
                      "fields": fields}
            r = HTTP.get("https://acleddata.com/api/acled/read", params=params,
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout=45)
            r.raise_for_status()
            payload = r.json()
            if payload.get("success") is False:
                raise RuntimeError(str(payload.get("messages", "ACLED API returned success=false")))
            rows = payload.get("data", [])
            fetched += len(rows)
            for ev in rows:
                country = (ev.get("country") or "").strip()
                region_name = (ev.get("region") or "").strip().lower()
                item_tags = ["global"]
                if region_name == "middle east":
                    item_tags.append("middle_east")
                if region_name in {"europe", "caucasus and central asia"}:
                    item_tags.append("russia_europe")
                if region_name in {"east asia", "north america"}:
                    item_tags.append("us_china")
                if country.lower() == "iraq":
                    item_tags += ["iraq_kurdistan", "middle_east"]
                if country.lower() in {"iran", "israel", "turkey"}:
                    item_tags += ["iran_israel_turkey", "middle_east"]
                if country.lower() in {"russia", "ukraine", "belarus"}:
                    item_tags += ["russia_europe"]
                if country.lower() in {"china", "united states", "taiwan"}:
                    item_tags += ["us_china"]
                text = " | ".join(str(ev.get(k) or "") for k in ["event_id_cnty", "event_type", "sub_event_type", "actor1", "actor2", "country", "region", "location", "source", "notes"])
                event_date = None
                try:
                    event_date = datetime.strptime(ev.get("event_date", ""), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
                event_id = str(ev.get("event_id_cnty") or "")
                _, inserted = store_item(session, {
                    "source_name": "ACLED",
                    "source_type": "ACLED",
                    "title": f"ACLED {event_id}: {ev.get('event_type', 'Conflict event')} — {country} / {ev.get('location', '')}",
                    "url": "https://acleddata.com/",
                    "external_id": event_id or text[:200],
                    "snippet": text,
                    "published_at": event_date,
                    "theatre_tags": list(dict.fromkeys(item_tags)),
                    "source_quality": "B",
                    "latitude": float(ev["latitude"]) if ev.get("latitude") else None,
                    "longitude": float(ev["longitude"]) if ev.get("longitude") else None,
                    "raw": ev,
                }, priority_terms)
                if inserted:
                    added += 1
            session.commit()
            next_cursor = payload.get("next_cursor")
            if next_cursor in (None, "", False) or not rows:
                break
            cursor = next_cursor
            if page_no == max_pages - 1:
                page_cap_reached = True
        total += added
        note = f"Fetched {fetched} global events across cursor pages; inserted {added} new records."
        if page_cap_reached:
            note += f" Page cap ({max_pages}) reached; latest query may be truncated. Increase ACLED_MAX_PAGES if needed."
        record_health(session, name, True, note, added)
        session.commit()
    except Exception as exc:
        session.rollback()
        LOG.exception("ACLED global collection failed")
        record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
        session.commit()
    return total


def collect_firms(session, cfg: dict, priority_terms: list[str]) -> int:
    key = os.getenv("FIRMS_MAP_KEY", "").strip()
    if not key:
        return 0
    min_frp = float(os.getenv("FIRMS_MIN_FRP", "10"))
    # Regional bounding boxes limit volume; FIRMS detections are thermal anomalies, not proof of attacks.
    areas = [
        ("Middle East", "middle_east|global", "25,10,65,43"),
        ("United States", "us_china|global", "-130,20,-60,55"),
        ("China and East Asia", "us_china|global", "73,5,145,55"),
        ("Europe and western Russia", "russia_europe|global", "-12,34,65,72"),
        ("Iran, Israel and Turkey", "iran_israel_turkey|middle_east|global", "25,25,65,43"),
        ("Iraq and Kurdistan", "iraq_kurdistan|middle_east|global", "38,28,49,38"),
    ]
    total = 0
    for label, tag_string, bbox in areas:
        tags = tag_string.split("|")
        name = f"NASA FIRMS · {label}"
        try:
            url = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/VIIRS_NOAA20_NRT/{bbox}/1"
            r = HTTP.get(url, timeout=45)
            r.raise_for_status()
            rows = list(csv.DictReader(io.StringIO(r.text)))
            added = 0
            for row in rows:
                try:
                    frp = float(row.get("frp") or 0)
                    lat, lon = float(row["latitude"]), float(row["longitude"])
                except (ValueError, KeyError):
                    continue
                conf = (row.get("confidence") or "").lower()
                if frp < min_frp and conf != "high":
                    continue
                acq_date = row.get("acq_date", "")
                acq_time = (row.get("acq_time", "0000") or "0000").zfill(4)
                try:
                    published = datetime.strptime(acq_date + acq_time, "%Y-%m-%d%H%M").replace(tzinfo=timezone.utc)
                except ValueError:
                    published = None
                title = f"Satellite thermal anomaly near {lat:.3f}, {lon:.3f} — {label}"
                _, inserted = store_item(session, {
                    "source_name": "NASA FIRMS VIIRS NOAA-20",
                    "source_type": "Satellite thermal anomaly",
                    "title": title,
                    "url": "https://firms.modaps.eosdis.nasa.gov/",
                    "external_id": f"{row.get('satellite','unknown')}:{acq_date}:{acq_time}:{lat:.4f}:{lon:.4f}",
                    "snippet": f"FRP={frp}; confidence={conf}; satellite={row.get('satellite')}; acquisition={acq_date} {acq_time} UTC. Thermal anomaly only; cause unconfirmed.",
                    "published_at": published,
                    "theatre_tags": tags,
                    "source_quality": "A",
                    "latitude": lat,
                    "longitude": lon,
                    "raw": row,
                }, priority_terms)
                if inserted:
                    added += 1
            total += added
            record_health(session, name, True, f"Fetched {len(rows)} detections; inserted {added} filtered anomalies.", added)
            session.commit()
        except Exception as exc:
            session.rollback()
            LOG.exception("FIRMS collection failed for %s", label)
            record_health(session, name, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
    return total


def poll_telegram_updates(session, cfg: dict, priority_terms: list[str], offset: int | None = None) -> tuple[int, int | None]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or os.getenv("TELEGRAM_INGEST_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        return 0, offset
    allowed = {x.strip() for x in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if x.strip()}
    if not allowed:
        return 0, offset
    try:
        params = {"timeout": 1, "allowed_updates": '["message","channel_post","edited_channel_post"]'}
        if offset is not None:
            params["offset"] = offset
        r = HTTP.get(f"https://api.telegram.org/bot{token}/getUpdates", params=params, timeout=10)
        r.raise_for_status()
        payload = r.json()
        if not payload.get("ok"):
            raise RuntimeError(str(payload))
        added = 0
        next_offset = offset
        for update in payload.get("result", []):
            next_offset = max(next_offset or 0, int(update["update_id"]) + 1)
            msg = update.get("message") or update.get("channel_post") or update.get("edited_channel_post")
            if not msg:
                continue
            chat = msg.get("chat", {})
            chat_id = str(chat.get("id", ""))
            if chat_id not in allowed:
                continue
            text_value = msg.get("text") or msg.get("caption") or "[Non-text Telegram post]"
            from_chat = chat.get("title") or chat.get("username") or chat.get("first_name") or chat_id
            date_value = datetime.fromtimestamp(msg.get("date", int(time.time())), tz=timezone.utc)
            url = None
            if chat.get("username") and msg.get("message_id"):
                url = f"https://t.me/{chat['username']}/{msg['message_id']}"
            elif msg.get("entities"):
                for entity in msg["entities"]:
                    if entity.get("type") == "text_link":
                        url = entity.get("url")
                        break
            _, inserted = store_item(session, {
                "source_name": f"Telegram · {from_chat}",
                "source_type": "Telegram forwarded/channel post",
                "title": text_value[:500],
                "url": url,
                "external_id": f"telegram:{chat_id}:{msg.get('message_id')}",
                "snippet": text_value,
                "published_at": date_value,
                "theatre_tags": [],
                "source_quality": "D",
                "raw": {"chat_id": chat_id, "message_id": msg.get("message_id"), "forward_origin": msg.get("forward_origin")},
            }, priority_terms)
            if inserted:
                added += 1
        session.commit()
        return added, next_offset
    except Exception as exc:
        session.rollback()
        LOG.warning("Telegram intake failed: %s", exc)
        record_health(session, "Telegram intake", False, f"{type(exc).__name__}: {exc}", 0)
        session.commit()
        return 0, offset
