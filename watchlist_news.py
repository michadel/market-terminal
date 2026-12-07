#!/usr/bin/env python3
"""
Watchlist News Backend Module — pure domain logic, free Yahoo/RSS/translation adapters,
thread-safe in-memory TTL/stale caches.

Zero external Python dependencies (stdlib only).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

# ──────────────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────────────

NEWS_CACHE_TTL = 720.0           # 12 minutes fresh cache
NEWS_STALE_MAX_AGE = 7200.0      # 2 hours stale cache retention
TRANSLATE_CACHE_TTL = 43200.0    # 12 hours translation cache
MAX_TRANSLATION_CACHE = 2000     # bounded translation cache entries

# Tracking query params to strip from URLs
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "utm_name", "utm_creative", "utm_source_platform",
    "guccounter", "guce_referrer", "guce_referrer_sig",
    "fbclid", "gclid", "ncid", "ocid", "ref", "referrer",
}

# Mainstream financial publishers for source priority
MAINSTREAM_PUBLISHERS = frozenset({
    "reuters", "bloomberg", "cnbc", "wall street journal", "wsj",
    "financial times", "nikkei", "日経", "鉅亨網", "anue", "經濟日報",
    "工商時報", "中央社", "cna", "財訊", "yahoo finance", "yahoo奇摩股市",
    "marketwatch", "barrons", "barron's", "investing.com", "moneycontrol",
    "etf.com", "etf trends", "seeking alpha", "morningstar",
})

# ──────────────────────────────────────────────────────────────────────────────
# Thread-safe In-memory Caches
# ──────────────────────────────────────────────────────────────────────────────

class NewsSourceError(Exception):
    """Raised when a news source cannot be reached or parsed at all.

    Distinct from "the source answered but has zero articles" — that is a
    legitimate empty result, not degradation. ``_fetch_symbol_news_all_sources``
    converts this into a degradedSources entry so the UI can explain why the
    data it is showing came from cache.
    """


_symbol_news_cache: dict[str, dict] = {}
_symbol_cache_lock = threading.Lock()

_translation_cache: dict[str, tuple[float, str]] = {}
_translation_lock = threading.Lock()


def _now() -> float:
    return time.monotonic()


def _data_wall(cached: dict | None, data_mono: float, now_mono: float) -> float:
    """Wall-clock timestamp of the articles held in a cache entry.

    Falls back to estimating the wall clock from the monotonic data age, so
    cache entries written before ``data_wall`` existed still report a sane age
    (and a monotonic-clock reset can't resurrect stale "fresh" data).
    """
    if cached:
        wall = cached.get("data_wall")
        if isinstance(wall, (int, float)) and wall > 0:
            return float(wall)
    return time.time() - max(0.0, now_mono - data_mono)


# ──────────────────────────────────────────────────────────────────────────────
# Pure Domain Functions (no network calls)
# ──────────────────────────────────────────────────────────────────────────────

def infer_market(symbol: str) -> str:
    """Infer market from symbol suffix: .TWO→TWO, .TW→TW, .T→JP, else US."""
    s = (symbol or "").strip().upper()
    if s.endswith(".TWO"):
        return "TWO"
    if s.endswith(".TW"):
        return "TW"
    if s.endswith(".T"):
        return "JP"
    return "US"


def normalize_article_url(url: str) -> str:
    """
    Parse URL, allow only http/https schemes, strip tracking params,
    lowercase host, strip trailing slash and fragment.
    Returns empty string for invalid/dangerous schemes (javascript:, data:).
    """
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return ""

    if parsed.scheme.lower() not in ("http", "https"):
        return ""

    # Lowercase host
    netloc = parsed.netloc.lower()

    # Strip tracking query params
    query_params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    filtered = [(k, v) for k, v in query_params if k.lower() not in TRACKING_PARAMS]
    new_query = urllib.parse.urlencode(filtered)

    # Reconstruct without fragment
    normalized = urllib.parse.urlunparse((
        parsed.scheme.lower(),
        netloc,
        parsed.path.rstrip("/"),
        parsed.params,
        new_query,
        "",  # drop fragment
    ))
    return normalized


def _tokenize_for_similarity(text: str) -> set[str]:
    """Normalize NFKC, lowercase, strip punctuation; return word tokens + CJK bigrams."""
    if not text:
        return set()
    # NFKC normalize and lowercase
    s = unicodedata.normalize("NFKC", text).lower()
    # Split into words (alphanumeric sequences) and CJK characters
    words = re.findall(r"[a-z0-9]+", s)
    # CJK character bigrams
    cjk_chars = re.findall(r"[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff]", s)
    bigrams = set()
    for i in range(len(cjk_chars) - 1):
        bigrams.add(cjk_chars[i] + cjk_chars[i + 1])
    return set(words) | bigrams


def title_similarity(a: str, b: str) -> float:
    """Jaccard similarity on word tokens + CJK bigrams after NFKC/lowercase normalization."""
    set_a = _tokenize_for_similarity(a)
    set_b = _tokenize_for_similarity(b)
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    intersection = len(set_a & set_b)
    union = len(set_a | set_b)
    return intersection / union if union else 0.0


def source_priority_score(publisher: str) -> int:
    """
    Score mainstream financial media highest. Unknown publishers default to baseline 1.
    Never drops unknown publishers (per D-08).
    """
    if not publisher:
        return 1
    pub_lower = publisher.lower().strip()
    # Exact or partial match against mainstream list
    for mainstream in MAINSTREAM_PUBLISHERS:
        if mainstream in pub_lower:
            return 100
    # Additional heuristics for known quality sources
    if any(kw in pub_lower for kw in ("reuters", "bloomberg", "wsj", "ft.com", "nikkei")):
        return 100
    if any(kw in pub_lower for kw in ("鉅亨", "anue", "經濟日報", "工商時報", "中央社", "cna", "財訊")):
        return 90
    if any(kw in pub_lower for kw in ("yahoo", "marketwatch", "barrons", "investing")):
        return 80
    return 1  # baseline for unknown publishers


def classify_major_event(title: str, summary: str) -> tuple[bool, str | None, str | None]:
    """
    Deterministic keyword rules across zh-Hant, English, and Japanese.
    Returns (isMajor, eventLabel, eventType).
    eventType ∈ {earnings, revenue, call, ma, rating, dividend, filing, None}
    """
    text = (title or "") + " " + (summary or "")
    text_norm = unicodedata.normalize("NFKC", text).lower()

    # zh-Hant keywords
    zh_patterns = {
        "call": ["法說會", "投資人法說", "線上法說", "電話會議", "企業說明會", "法說會簡報"],
        "earnings": ["財報", "獲利", "eps", "每股盈餘", "稅後淨利", "財測"],
        "revenue": ["月營收", "營收", "合併營收", "營收成長", "營收創新高"],
        "ma": ["併購", "收購", "合併", "戰略投資", "出售資產", "分拆", "私有化"],
        "rating": ["評級", "目標價", "上調", "下調", "調升", "調降", "買入", "賣出", "增持", "減持", "覆核"],
        "dividend": ["股利", "配息", "發放股利", "現金股利", "股票股利", "庫藏股", "買回", "回購", "減資"],
        "filing": ["重大公告", "重大訊息", "說明公告", "澄清公告", "董事會決議", "股東會", "公開收購"],
    }

    # English keywords
    en_patterns = {
        "earnings": ["earnings", "eps beat", "eps miss", "profit", "net income", "quarterly results", "q1 earnings", "q2 earnings", "q3 earnings", "q4 earnings", "fiscal q"],
        "revenue": ["revenue", "sales", "top line", "revenue beat", "revenue miss", "monthly revenue", "quarterly revenue"],
        "call": ["earnings call", "investor call", "conference call", "analyst day", "investor day"],
        "ma": ["acquisition", "merger", "takeover", "buyout", "strategic investment", "divestiture", "spin-off", "spinout", "tender offer"],
        "rating": ["upgrade", "downgrade", "rating", "price target", "target price", "initiate coverage", "reiterate", "overweight", "underweight", "buy rating", "sell rating", "hold rating"],
        "dividend": ["dividend", "buyback", "share repurchase", "stock buyback", "treasury stock", "capital return", "special dividend"],
        "filing": ["8-k", "10-k", "10-q", "20-f", "6-k", "sec filing", "material event", "press release", "announces"],
    }

    # Japanese keywords
    ja_patterns = {
        "earnings": ["決算", "業績", "純利益", "eps", "営業利益", "経常利益", "四半期決算", "通期決算", "上方修正", "下方修正"],
        "revenue": ["売上高", "売上", "月次売上", "四半期売上", "増収"],
        "call": ["決算説明会", "投資家向け説明会", "アナリスト向け説明会", "電話会議"],
        "ma": ["買収", "合併", "m&a", "資本提携", "事業譲渡", "子会社化", "公開買い付け"],
        "rating": ["格付け", "レーティング", "目標株価", "投資判断", "買い推奨", "売り推奨", "中立", "格上げ", "格下げ"],
        "dividend": ["配当", "増配", "減配", "自社株買い", "自己株取得", "株式買い付け", "剰余金の配当"],
        "filing": ["適時開示", "有価証券報告書", "四半期報告書", "臨時報告書", "重要なお知らせ", "開示"],
    }

    all_patterns = {}
    # Check filing first (more specific corporate actions), then ma, then others
    for cat in ("filing", "call", "earnings", "revenue", "dividend", "rating", "ma"):
        if cat in zh_patterns:
            all_patterns.setdefault(cat, []).extend(zh_patterns[cat])
        if cat in en_patterns:
            all_patterns.setdefault(cat, []).extend(en_patterns[cat])
        if cat in ja_patterns:
            all_patterns.setdefault(cat, []).extend(ja_patterns[cat])

    # Check patterns in priority order
    for event_type, patterns in all_patterns.items():
        for pat in patterns:
            if pat.lower() in text_norm:
                # Format event label
                labels = {
                    "earnings": "財報",
                    "revenue": "營收",
                    "call": "法說會",
                    "ma": "併購",
                    "rating": "評級",
                    "dividend": "股利/庫藏股",
                    "filing": "重大公告",
                }
                return True, labels.get(event_type, event_type), event_type

    return False, None, None


def _parse_published_time(pub_str: str | float | None) -> float | None:
    """Parse various RSS/Atom date formats to unix timestamp. Returns None on failure."""
    if pub_str is None:
        return None
    # Handle numeric timestamps (Yahoo Finance uses Unix timestamps)
    if isinstance(pub_str, (int, float)):
        try:
            ts = float(pub_str)
            # Sanity check: reasonable timestamp (after 2020, before 2100)
            if 1577836800 < ts < 4102444800:
                return ts
        except (ValueError, TypeError):
            pass
        return None

    pub_str = str(pub_str).strip()
    if not pub_str:
        return None
    # Common formats
    formats = [
        "%a, %d %b %Y %H:%M:%S %z",      # RSS RFC 822
        "%a, %d %b %Y %H:%M:%S %Z",      # RSS with timezone name
        "%Y-%m-%dT%H:%M:%S%z",           # ISO 8601
        "%Y-%m-%dT%H:%M:%S.%f%z",        # ISO 8601 with microseconds
        "%Y-%m-%dT%H:%M:%SZ",            # ISO 8601 UTC
        "%Y-%m-%d %H:%M:%S",             # Simple
        "%Y-%m-%d",                       # Date only
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(pub_str, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    # Try email.utils.parsedate_to_datetime as fallback
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(pub_str)
        return dt.timestamp()
    except Exception:
        return None


def deduplicate_and_merge_articles(articles: list[dict]) -> list[dict]:
    """
    Group duplicates by identical normalized URL or title_similarity >= 0.68
    within a 48-hour publish window. Select highest source_priority_score as
    primary card (tie-break: earliest/richer summary). Merge unique symbols
    and markets across matched watchlist tickers. Collect distinct secondary
    publishers/URLs into relatedSources (max 5). Sort descending by publishedAt.
    """
    if not articles:
        return []

    # Pre-process: ensure all articles have required fields
    processed = []
    for art in articles:
        if not isinstance(art, dict):
            continue
        url = art.get("url") or art.get("link") or ""
        norm_url = normalize_article_url(url)
        title = art.get("title") or art.get("headline") or ""
        summary = art.get("summary") or art.get("description") or art.get("content") or ""
        publisher = art.get("publisher") or art.get("source") or art.get("provider") or ""
        pub_time = _parse_published_time(art.get("publishedAt") or art.get("pubDate") or art.get("published") or art.get("date"))
        symbols = art.get("symbols") or []
        if isinstance(symbols, str):
            symbols = [symbols]
        markets = art.get("markets") or []
        if isinstance(markets, str):
            markets = [markets]

        processed.append({
            "id": art.get("id") or hashlib.md5(norm_url.encode()).hexdigest()[:12] if norm_url else hashlib.md5(title.encode()).hexdigest()[:12],
            "title": title,
            "titleOriginal": art.get("titleOriginal") or title,
            "summary": summary,
            "url": url,
            "normalized_url": norm_url,
            "publisher": publisher,
            "published_at": pub_time,
            "symbols": list(dict.fromkeys([s.strip().upper() for s in symbols if s])),
            "markets": list(dict.fromkeys([m.strip().upper() for m in markets if m])),
            "source_priority": source_priority_score(publisher),
            "_titleTranslated": bool(art.get("_titleTranslated")),
        })

    # Sort by published_at desc (newest first) for deterministic grouping
    processed.sort(key=lambda x: (x["published_at"] is None, -(x["published_at"] or 0)))

    # Group duplicates
    groups: list[list[dict]] = []
    used = [False] * len(processed)

    for i, art in enumerate(processed):
        if used[i]:
            continue
        group = [art]
        used[i] = True
        for j, other in enumerate(processed):
            if used[j] or i == j:
                continue
            # Check normalized URL match
            if art["normalized_url"] and art["normalized_url"] == other["normalized_url"]:
                group.append(other)
                used[j] = True
                continue
            # Check title similarity within 48-hour window
            if art["published_at"] and other["published_at"]:
                time_diff = abs(art["published_at"] - other["published_at"])
                if time_diff <= 48 * 3600:  # 48 hours
                    sim = title_similarity(art["title"], other["title"])
                    if sim >= 0.62:
                        group.append(other)
                        used[j] = True
        groups.append(group)

    # Build merged cards
    merged = []
    for group in groups:
        # Select primary: highest source_priority, tie-break earliest pub_time, then richer summary
        primary = max(group, key=lambda x: (
            x["source_priority"],
            -(x["published_at"] or 0),
            len(x["summary"] or "")
        ))

        # Merge all unique symbols and markets
        all_symbols = []
        all_markets = []
        seen_sym = set()
        seen_mkt = set()
        for g in group:
            for s in g["symbols"]:
                if s not in seen_sym:
                    all_symbols.append(s)
                    seen_sym.add(s)
            for m in g["markets"]:
                if m not in seen_mkt:
                    all_markets.append(m)
                    seen_mkt.add(m)

        # Collect related sources (max 5, excluding primary)
        related = []
        primary_pub = primary["publisher"].lower().strip()
        primary_url = primary["normalized_url"]
        for g in group:
            if g is primary:
                continue
            pub = g["publisher"].lower().strip()
            url = g["normalized_url"]
            if pub and pub != primary_pub:
                related.append({"publisher": g["publisher"], "url": g["url"]})
            elif url and url != primary_url:
                related.append({"publisher": g["publisher"], "url": g["url"]})
        # Deduplicate related by publisher
        seen_rel_pub = set()
        unique_related = []
        for rel in related:
            rp = rel["publisher"].lower().strip()
            if rp not in seen_rel_pub:
                unique_related.append(rel)
                seen_rel_pub.add(rp)
        related_sources = unique_related[:5]

        # Event classification on primary
        is_major, event_label, event_type = classify_major_event(primary["title"], primary["summary"])

        orig_title = primary.get("titleOriginal") or primary["title"]
        is_zh_hant = _is_predominantly_zh_hant(orig_title) and (
            not primary["summary"].strip() or _is_predominantly_zh_hant(primary["summary"])
        )

        merged_card = {
            "id": primary["id"],
            "title": primary["title"],
            "titleOriginal": orig_title,
            "summary": primary["summary"],
            "url": primary["url"],
            "publisher": primary["publisher"],
            "publishedAt": primary["published_at"],
            "symbols": all_symbols,
            "markets": all_markets,
            "isMajor": is_major,
            "eventLabel": event_label,
            "eventType": event_type,
            "relatedSources": related_sources,
            "sourcePriority": primary["source_priority"],
            "isZhHant": is_zh_hant,
            "_titleTranslated": primary.get("_titleTranslated", False),
        }
        merged.append(merged_card)

    # Sort by publishedAt descending
    merged.sort(key=lambda x: (x["publishedAt"] is None, -(x["publishedAt"] or 0)))
    return merged


# ──────────────────────────────────────────────────────────────────────────────
# Outer-layer Source & Translation Adapters (injectable for testing)
# ──────────────────────────────────────────────────────────────────────────────

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

YAHOO_NEWS_HOSTS = (
    "https://query1.finance.yahoo.com",
    "https://query2.finance.yahoo.com",
)


def _http_get(url: str, timeout: float = 6.0, headers: dict[str, str] | None = None) -> str:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_json(url: str, timeout: float = 6.0, headers: dict[str, str] | None = None) -> dict:
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    return json.loads(_http_get(url, timeout=timeout, headers=hdrs))


def fetch_yahoo_symbol_news(symbol: str, timeout: float = 6.0) -> list[dict]:
    """
    Query Yahoo Finance /v1/finance/search?q={sym}&quotesCount=0&newsCount=12
    with query1/query2 failover.
    Returns list of article dicts with normalized fields.
    """
    ysym = symbol
    # Convert to Yahoo format if needed
    if re.fullmatch(r"\d{4,6}[A-Z]?", ysym):
        ysym = ysym + ".TW"
    elif ysym.endswith(".TWO") or ysym.endswith(".TW") or ysym.endswith(".T"):
        pass  # already Yahoo format
    else:
        # US symbols typically don't need suffix
        pass

    q = urllib.parse.urlencode({
        "q": ysym,
        "quotesCount": "0",
        "newsCount": "12",
    })
    path = f"/v1/finance/search?{q}"

    last_err: Exception | None = None
    for host in YAHOO_NEWS_HOSTS:
        try:
            data = _http_json(host + path, timeout=timeout)
            news_items = data.get("news") or []
            articles = []
            for item in news_items:
                if not isinstance(item, dict):
                    continue
                pub_time = item.get("providerPublishTime")
                if isinstance(pub_time, (int, float)):
                    published_at = float(pub_time)
                else:
                    published_at = _parse_published_time(str(pub_time)) if pub_time else None

                articles.append({
                    "title": item.get("title") or "",
                    "summary": item.get("summary") or "",
                    "url": item.get("link") or item.get("url") or "",
                    "publisher": item.get("publisher") or "Yahoo Finance",
                    "publishedAt": published_at,
                    "symbols": [symbol.upper()],
                    "markets": [infer_market(symbol)],
                })
            return articles
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429:
                raise
            continue
        except Exception as e:
            last_err = e
            continue
    # All hosts failed — a real degradation signal (an empty-but-successful
    # answer is NOT an error), so callers can record it in degradedSources.
    raise NewsSourceError(
        f"yahoo unreachable via {len(YAHOO_NEWS_HOSTS)} hosts"
        + (f" (last: {type(last_err).__name__})" if last_err else "")
    ) from last_err


def fetch_google_news_rss(symbol: str, name: str, market: str, timeout: float = 6.0) -> list[dict]:
    """
    Query public Google News RSS with localized params and parse <item> via xml.etree.ElementTree.
    """
    # Build search query
    query_parts = [symbol]
    if name and name != symbol:
        query_parts.append(name)
    query = " ".join(query_parts)
    encoded_query = urllib.parse.quote(query)

    # Localized params per market
    if market in ("TW", "TWO"):
        hl, gl, ceid = "zh-TW", "TW", "TW:zh-Hant"
    elif market == "JP":
        hl, gl, ceid = "ja", "JP", "JP:ja"
    else:
        hl, gl, ceid = "en-US", "US", "US:en"

    url = f"https://news.google.com/rss/search?q={encoded_query}&hl={hl}&gl={gl}&ceid={ceid}"

    try:
        xml_text = _http_get(url, timeout=timeout)
        root = ET.fromstring(xml_text)
        articles = []
        for item in root.findall(".//item"):
            title_elem = item.find("title")
            desc_elem = item.find("description")
            link_elem = item.find("link")
            pub_elem = item.find("pubDate")
            source_elem = item.find("source")

            title = title_elem.text if title_elem is not None else ""
            # Strip HTML from description
            raw_desc = desc_elem.text if desc_elem is not None else ""
            summary = re.sub(r"<[^>]+>", "", html.unescape(raw_desc)) if raw_desc else ""
            link = link_elem.text if link_elem is not None else ""
            pub_date = pub_elem.text if pub_elem is not None else None
            publisher = source_elem.text if source_elem is not None else "Google News"

            published_at = _parse_published_time(pub_date)

            articles.append({
                "title": title,
                "summary": summary,
                "url": link,
                "publisher": publisher,
                "publishedAt": published_at,
                "symbols": [symbol.upper()],
                "markets": [market],
            })
        return articles
    except Exception as e:
        raise NewsSourceError(f"rss fetch/parse failed: {type(e).__name__}") from e


def _is_predominantly_zh_hant(text: str) -> bool:
    """Check if text is predominantly Traditional Chinese."""
    if not text:
        return False
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
    total_chars = len([c for c in text if not c.isspace()])
    if total_chars == 0:
        return False
    return zh_chars / total_chars > 0.5


def _normalize_source_lang(source_lang: str) -> str:
    """Normalize target-language mistakes (e.g. zh-Hant) to 'auto'."""
    lang = (source_lang or "").strip()
    if not lang or lang.lower() in ("zh-hant", "zh-tw", "zh_tw", "zh-hant-tw"):
        return "auto"
    return lang


def translate_to_zh_hant(
    text: str,
    source_lang: str = "auto",
    timeout: float = 4.5,
    translator: Callable | None = None,
) -> dict:
    """
    Free no-key translation via translate.googleapis.com.
    If already predominantly zh-Hant, return immediately.
    Cache results in memory. On any failure, return fallback with translated=False.

    ``translator`` is an injectable callable ``(text, source_lang=..., timeout=...)
    -> dict`` used for unit testing; when provided it replaces the network call
    (the zh-Hant short-circuit and cache lookup still apply).
    """
    source_lang = _normalize_source_lang(source_lang)

    if not text or not text.strip():
        return {"translated": False, "text": text, "fallbackReason": "empty text"}

    if _is_predominantly_zh_hant(text):
        return {"translated": True, "text": text, "fallbackReason": None}

    # Cache key
    cache_key = hashlib.sha256(f"{source_lang}:{text}".encode()).hexdigest()
    now = _now()

    with _translation_lock:
        hit = _translation_cache.get(cache_key)
        if hit and now - hit[0] < TRANSLATE_CACHE_TTL:
            return {"translated": True, "text": hit[1], "fallbackReason": None}

    # Call translation backend (injectable for testing)
    try:
        if translator is not None:
            result = translator(text, source_lang=source_lang, timeout=timeout)
            if isinstance(result, dict) and result.get("translated") and result.get("text"):
                translated = result["text"]
                with _translation_lock:
                    if len(_translation_cache) >= MAX_TRANSLATION_CACHE:
                        oldest_key = min(_translation_cache.keys(), key=lambda k: _translation_cache[k][0])
                        _translation_cache.pop(oldest_key, None)
                    _translation_cache[cache_key] = (now, translated)
                return {"translated": True, "text": translated, "fallbackReason": None}
            return result if isinstance(result, dict) else {
                "translated": False, "text": text, "fallbackReason": "翻譯服務暫時受限，已顯示原文"
            }
        encoded_text = urllib.parse.quote(text)
        url = (
            f"https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl={urllib.parse.quote(source_lang)}&tl=zh-TW&dt=t&q={encoded_text}"
        )
        response = _http_get(url, timeout=timeout)
        # Response format: [[["translated","original",...],...],"source_lang",...]
        data = json.loads(response)
        if isinstance(data, list) and data and isinstance(data[0], list):
            translated_parts = [seg[0] for seg in data[0] if seg and isinstance(seg, list) and seg[0]]
            translated = "".join(translated_parts)
            if translated:
                with _translation_lock:
                    # Bounded cache
                    if len(_translation_cache) >= MAX_TRANSLATION_CACHE:
                        # Remove oldest entry
                        oldest_key = min(_translation_cache.keys(), key=lambda k: _translation_cache[k][0])
                        _translation_cache.pop(oldest_key, None)
                    _translation_cache[cache_key] = (now, translated)
                return {"translated": True, "text": translated, "fallbackReason": None}
    except Exception:
        pass

    return {
        "translated": False,
        "text": text,
        "fallbackReason": "翻譯服務暫時受限，已顯示原文"
    }


# ──────────────────────────────────────────────────────────────────────────────
# Use-case Entrypoints
# ──────────────────────────────────────────────────────────────────────────────

def _source_error_reason(e: Exception) -> str:
    """Human-readable reason for a degraded source entry."""
    if isinstance(e, NewsSourceError):
        return str(e.args[0]) if e.args and isinstance(e.args[0], str) else "unavailable"
    return type(e).__name__


def _fetch_symbol_news_all_sources(
    symbol: str,
    name: str,
    market: str,
    timeout: float = 6.0,
    yahoo_fetcher: Callable | None = None,
    rss_fetcher: Callable | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch from both Yahoo and Google News RSS, return (articles, degraded_sources)."""
    yahoo_fn = yahoo_fetcher or fetch_yahoo_symbol_news
    rss_fn = rss_fetcher or fetch_google_news_rss
    degraded = []

    articles = []

    # Yahoo Finance
    try:
        yahoo_articles = yahoo_fn(symbol, timeout=timeout)
        for art in yahoo_articles:
            art["symbols"] = [symbol.upper()]
            art["markets"] = [market]
        articles.extend(yahoo_articles)
    except Exception as e:
        degraded.append(f"yahoo:{symbol}:{_source_error_reason(e)}")

    # Google News RSS
    try:
        rss_articles = rss_fn(symbol, name, market, timeout=timeout)
        for art in rss_articles:
            art["symbols"] = [symbol.upper()]
            art["markets"] = [market]
        articles.extend(rss_articles)
    except Exception as e:
        degraded.append(f"rss:{symbol}:{_source_error_reason(e)}")

    return articles, degraded


def build_watchlist_news(
    watchlist_items: list[dict],
    *,
    force_refresh: bool = False,
    days: int = 7,
    symbol: str | None = None,
    market: str | None = None,
    major_only: bool = False,
    yahoo_fetcher: Callable | None = None,
    rss_fetcher: Callable | None = None,
    translator: Callable | None = None,
) -> dict:
    """
    Concurrently fetch per-symbol news, auto-fetch newly added symbols,
    collect degradedSources, deduplicate/merge, batch-translate non-zh-Hant titles,
    compute count24h, return structured response.
    """
    if not watchlist_items:
        return {
            "ok": True,
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "cacheTtlSec": int(NEWS_CACHE_TTL),
            "stale": False,
            "staleSymbols": [],
            "partialFailure": False,
            "degradedSources": [],
            "cacheAgeSec": 0,
            "count24h": 0,
            "totalCount": 0,
            "items": [],
        }

    # Clamp days
    days = max(1, min(7, days))
    cutoff_ts = time.time() - days * 86400

    # Filter watchlist items
    filtered_items = watchlist_items
    if symbol:
        filtered_items = [it for it in filtered_items if it.get("symbol", "").upper() == symbol.upper()]
    if market and market != "ALL":
        filtered_items = [it for it in filtered_items if infer_market(it.get("symbol", "")) == market]

    now = _now()
    all_articles = []
    all_degraded = []
    stale_any = False
    stale_symbols: list[str] = []       # symbols currently serving stale data
    served_data_walls: list[float] = []  # wall-clock fetch time of served data
    served_results: list[dict] = []      # per-symbol results for staleness checks

    # Fetch per symbol concurrently
    def fetch_one(item: dict) -> dict:
        sym = item.get("symbol", "").strip()
        name = item.get("name", sym).strip()
        mkt = infer_market(sym)

        # Check cache
        cache_key = sym.upper()
        with _symbol_cache_lock:
            cached = _symbol_news_cache.get(cache_key)

        if cached and not force_refresh and now - cached["fetched_at"] < NEWS_CACHE_TTL:
            # Fresh cache hit. Keep the degraded-source notes recorded when the
            # entry was fetched, otherwise data cached during a degraded fetch
            # would silently lose its degradation info (pill/popover went blank).
            return {
                "cache_key": cache_key,
                "articles": cached["articles"],
                "degraded": list(cached.get("degraded_sources") or []),
                "is_stale": False,
                "data_wall": _data_wall(cached, cached.get("data_at", cached["fetched_at"]), now),
            }

        # Need to fetch (either no cache, stale, or force_refresh)
        articles, degraded = _fetch_symbol_news_all_sources(
            sym, name, mkt, yahoo_fetcher=yahoo_fetcher, rss_fetcher=rss_fetcher
        )

        # Two independent clocks per cache entry:
        #   fetched_at — last *attempt* time, drives NEWS_CACHE_TTL so a dead
        #                upstream isn't hammered on every request.
        #   data_at    — when the articles we serve were actually retrieved,
        #                drives NEWS_STALE_MAX_AGE and the "how old" hint.
        # Previously a stale fallback re-stamped fetched_at with "now", which
        # permanently reset the data age: the stale pill never expired and the
        # UI could never tell the data was old.
        data_mono, data_wall = now, time.time()
        is_stale = False
        cached_articles = (cached or {}).get("articles") or []
        cached_data_at = (cached or {}).get("data_at", (cached or {}).get("fetched_at", now))
        if not articles and cached and cached_articles and (now - cached_data_at) < NEWS_STALE_MAX_AGE:
            # Live fetch failed but we still have real articles for this symbol:
            # serve the stale cache and KEEP the original data timestamp so the
            # 2-hour stale window can expire on its own.
            articles = cached["articles"]
            is_stale = True
            data_mono = cached.get("data_at", cached["fetched_at"])
            data_wall = _data_wall(cached, data_mono, now)
            degraded = list(cached.get("degraded_sources") or []) + degraded
            # Stale articles were already title-translated when first cached;
            # mark them so the batch-translate step below skips re-translation
            # (avoids an unnecessary upstream call during a degraded refresh).
            for art in articles:
                if isinstance(art, dict):
                    art["_titleTranslated"] = True

        # Update cache: fetched_at is re-stamped (TTL throttle), data_at is NOT
        # when we are serving stale data.
        with _symbol_cache_lock:
            _symbol_news_cache[cache_key] = {
                "fetched_mono": now,
                "fetched_at": now,
                "data_at": data_mono,
                "data_wall": data_wall,
                "articles": articles,
                "degraded_sources": degraded,
            }

        return {
            "cache_key": cache_key,
            "articles": articles,
            "degraded": degraded,
            "is_stale": is_stale,
            "data_wall": data_wall,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(fetch_one, item) for item in filtered_items]
        for fut in concurrent.futures.as_completed(futures):
            try:
                res = fut.result()
                all_articles.extend(res["articles"])
                all_degraded.extend(res["degraded"])
                served_data_walls.append(res["data_wall"])
                served_results.append(res)
            except Exception as e:
                all_degraded.append(f"executor:{type(e).__name__}")

    # A symbol counts as "stale" when a live fetch failed and we fell back to
    # cache, or when the data we serve is older than the fresh TTL (e.g. a TTL
    # cache hit on data fetched more than NEWS_CACHE_TTL ago).
    now_wall = time.time()
    for res in served_results:
        data_age = now_wall - res["data_wall"]
        if res["is_stale"] or data_age > NEWS_CACHE_TTL:
            stale_any = True
            stale_symbols.append(res["cache_key"])

    # Filter by time window
    all_articles = [a for a in all_articles if a.get("publishedAt") and a["publishedAt"] >= cutoff_ts]

    # Deduplicate and merge
    merged = deduplicate_and_merge_articles(all_articles)

    # Filter major only
    if major_only:
        merged = [a for a in merged if a.get("isMajor")]

    # Batch translate non-zh-Hant titles (cap to visible window, max 50)
    translate_fn = translator or translate_to_zh_hant
    to_translate = []
    for art in merged[:50]:
        title = art.get("title", "")
        if art.get("_titleTranslated"):
            continue
        if title and not _is_predominantly_zh_hant(title):
            to_translate.append(art)

    def translate_art(art: dict) -> dict:
        orig_title = art.get("titleOriginal") or art.get("title", "")
        result = translate_fn(orig_title)
        if result.get("translated") and result.get("text"):
            art["titleOriginal"] = orig_title
            art["title"] = result["text"]
        art["titleTranslated"] = bool(result.get("translated"))
        art["titleFallbackReason"] = result.get("fallbackReason")
        return art

    if to_translate:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(translate_art, to_translate))

    # Compute count24h
    day_ago = time.time() - 86400
    count24h = sum(1 for a in merged if a.get("publishedAt") and a["publishedAt"] >= day_ago)

    # Build response
    partial_failure = len(all_degraded) > 0
    updated_at = datetime.now(timezone.utc).isoformat()
    # Age of the OLDEST data actually served (0 = everything is fresh), so the
    # UI can explain "this is from N-minute-old cache" instead of a bare pill.
    cache_age_sec = int(max(0, now_wall - min(served_data_walls))) if served_data_walls else 0

    return {
        "ok": True,
        "updatedAt": updated_at,
        "cacheTtlSec": int(NEWS_CACHE_TTL),
        "stale": stale_any,
        "staleSymbols": sorted(set(stale_symbols)),
        "partialFailure": partial_failure,
        "degradedSources": list(dict.fromkeys(all_degraded))[:20],  # dedupe, cap
        "cacheAgeSec": cache_age_sec,
        "count24h": count24h,
        "totalCount": len(merged),
        "items": merged,
    }


def translate_article_summary(
    article_id: str,
    text: str,
    source_lang: str = "auto",
    translator: Callable | None = None,
) -> dict:
    """
    On-demand summary translation with cache lookup and graceful fallback.
    """
    source_lang = _normalize_source_lang(source_lang)
    if not text or not text.strip():
        return {
            "ok": True,
            "articleId": article_id,
            "translated": False,
            "text": text,
            "fallbackReason": "empty text",
        }

    translate_fn = translator or translate_to_zh_hant

    # Already Traditional Chinese — no translation needed.
    if _is_predominantly_zh_hant(text):
        return {
            "ok": True,
            "articleId": article_id,
            "translated": True,
            "text": text,
            "fallbackReason": None,
        }

    # On-demand summary translation cache lookup (shared with title cache).
    cache_key = hashlib.sha256(f"{source_lang}:{text}".encode()).hexdigest()
    now = _now()
    with _translation_lock:
        hit = _translation_cache.get(cache_key)
        if hit and now - hit[0] < TRANSLATE_CACHE_TTL:
            return {
                "ok": True,
                "articleId": article_id,
                "translated": True,
                "text": hit[1],
                "fallbackReason": None,
            }

    try:
        result = translate_fn(text, source_lang=source_lang)
    except Exception:
        result = {
            "translated": False,
            "text": text,
            "fallbackReason": "翻譯服務暫時受限，已顯示原文"
        }

    # Persist successful translations into the shared bounded cache.
    if result.get("translated") and result.get("text"):
        with _translation_lock:
            if len(_translation_cache) >= MAX_TRANSLATION_CACHE:
                oldest_key = min(_translation_cache.keys(), key=lambda k: _translation_cache[k][0])
                _translation_cache.pop(oldest_key, None)
            _translation_cache[cache_key] = (now, result["text"])

    return {
        "ok": True,
        "articleId": article_id,
        "translated": result["translated"],
        "text": result["text"],
        "fallbackReason": result.get("fallbackReason"),
    }


def clear_news_caches() -> None:
    """Clear all in-memory caches (for testing)."""
    with _symbol_cache_lock:
        _symbol_news_cache.clear()
    with _translation_lock:
        _translation_cache.clear()