#!/usr/bin/env python3
"""
Zero-dependency unittest suite for watchlist_news.py
Covers normalization, dedup, major-event rules, stale/partial fallback, translation fallback.
"""

import json
import threading
import time
import unittest
from unittest.mock import patch, MagicMock

import watchlist_news


class WatchlistNewsTests(unittest.TestCase):

    # ── infer_market ──────────────────────────────────────────────────────
    def test_infer_market(self):
        self.assertEqual(watchlist_news.infer_market("2330.TW"), "TW")
        self.assertEqual(watchlist_news.infer_market("6488.TWO"), "TWO")
        self.assertEqual(watchlist_news.infer_market("7203.T"), "JP")
        self.assertEqual(watchlist_news.infer_market("NVDA"), "US")
        self.assertEqual(watchlist_news.infer_market("AAPL"), "US")
        self.assertEqual(watchlist_news.infer_market("0050.TW"), "TW")

    # ── normalize_article_url ─────────────────────────────────────────────
    def test_normalize_article_url_strips_tracking(self):
        url = "https://example.com/article?utm_source=google&utm_medium=cpc&id=123"
        norm = watchlist_news.normalize_article_url(url)
        self.assertIn("id=123", norm)
        self.assertNotIn("utm_source", norm)
        self.assertNotIn("utm_medium", norm)

    def test_normalize_article_url_rejects_javascript(self):
        self.assertEqual(watchlist_news.normalize_article_url("javascript:alert(1)"), "")
        self.assertEqual(watchlist_news.normalize_article_url("data:text/html,<script>"), "")
        self.assertEqual(watchlist_news.normalize_article_url(""), "")

    def test_normalize_article_url_lowercases_host(self):
        url = "HTTPS://EXAMPLE.COM/Path"
        norm = watchlist_news.normalize_article_url(url)
        self.assertTrue(norm.startswith("https://example.com/"))

    def test_normalize_article_url_strips_fragment_and_trailing_slash(self):
        url = "https://example.com/article/#section"
        norm = watchlist_news.normalize_article_url(url)
        self.assertNotIn("#section", norm)
        self.assertFalse(norm.endswith("/"))

    # ── title_similarity ──────────────────────────────────────────────────
    def test_title_similarity_identical(self):
        self.assertAlmostEqual(watchlist_news.title_similarity("台積電財報超預期", "台積電財報超預期"), 1.0)

    def test_title_similarity_different(self):
        sim = watchlist_news.title_similarity("台積電財報超預期", "蘋果發布新產品")
        self.assertLess(sim, 0.3)

    def test_title_similarity_cjk_bigrams(self):
        # Similar Chinese titles with different word order
        sim = watchlist_news.title_similarity("台積電法說會重點", "法說會台積電重點")
        self.assertGreater(sim, 0.5)

    def test_title_similarity_empty(self):
        self.assertEqual(watchlist_news.title_similarity("", ""), 1.0)
        self.assertEqual(watchlist_news.title_similarity("abc", ""), 0.0)

    # ── source_priority_score ─────────────────────────────────────────────
    def test_source_priority_mainstream(self):
        self.assertGreaterEqual(watchlist_news.source_priority_score("Reuters"), 90)
        self.assertGreaterEqual(watchlist_news.source_priority_score("Bloomberg"), 90)
        self.assertGreaterEqual(watchlist_news.source_priority_score("鉅亨網"), 90)
        self.assertGreaterEqual(watchlist_news.source_priority_score("經濟日報"), 90)
        self.assertGreaterEqual(watchlist_news.source_priority_score("中央社"), 90)

    def test_source_priority_unknown_defaults_to_one(self):
        self.assertEqual(watchlist_news.source_priority_score("Random Blog"), 1)
        self.assertEqual(watchlist_news.source_priority_score(""), 1)

    # ── classify_major_event ──────────────────────────────────────────────
    def test_classify_major_event_zh_earnings(self):
        is_major, label, etype = watchlist_news.classify_major_event("台積電財報超預期", "Q3 EPS beats estimates")
        self.assertTrue(is_major)
        self.assertEqual(etype, "earnings")
        self.assertEqual(label, "財報")

    def test_classify_major_event_zh_revenue(self):
        is_major, label, etype = watchlist_news.classify_major_event("月營收創新高", "合併營收年增 30%")
        self.assertTrue(is_major)
        self.assertEqual(etype, "revenue")

    def test_classify_major_event_zh_call(self):
        is_major, label, etype = watchlist_news.classify_major_event("法說會簡報重點", "投資人法說會今日舉行")
        self.assertTrue(is_major)
        self.assertEqual(etype, "call")

    def test_classify_major_event_zh_ma(self):
        is_major, label, etype = watchlist_news.classify_major_event("併購案達成", "策略性收購完成")
        self.assertTrue(is_major)
        self.assertEqual(etype, "ma")

    def test_classify_major_event_zh_rating(self):
        is_major, label, etype = watchlist_news.classify_major_event("評級上調", "目標價調升至 1000 元")
        self.assertTrue(is_major)
        self.assertEqual(etype, "rating")

    def test_classify_major_event_zh_dividend(self):
        is_major, label, etype = watchlist_news.classify_major_event("庫藏股買回", "董事會通過現金股利發放")
        self.assertTrue(is_major)
        self.assertEqual(etype, "dividend")

    def test_classify_major_event_zh_filing(self):
        is_major, label, etype = watchlist_news.classify_major_event("重大公告", "董事會決議公開收購")
        self.assertTrue(is_major)
        self.assertEqual(etype, "filing")

    def test_classify_major_event_en_earnings(self):
        is_major, label, etype = watchlist_news.classify_major_event("Q3 earnings beat", "EPS exceeds expectations")
        self.assertTrue(is_major)
        self.assertEqual(etype, "earnings")

    def test_classify_major_event_en_ma(self):
        is_major, label, etype = watchlist_news.classify_major_event("Acquisition announced", "Company acquires startup")
        self.assertTrue(is_major)
        self.assertEqual(etype, "ma")

    def test_classify_major_event_en_rating(self):
        is_major, label, etype = watchlist_news.classify_major_event("Analyst downgrade", "Price target lowered")
        self.assertTrue(is_major)
        self.assertEqual(etype, "rating")

    def test_classify_major_event_ja_earnings(self):
        is_major, label, etype = watchlist_news.classify_major_event("決算発表", "純利益が上方修正")
        self.assertTrue(is_major)
        self.assertEqual(etype, "earnings")

    def test_classify_major_event_ja_revenue(self):
        is_major, label, etype = watchlist_news.classify_major_event("売上高増加", "月次売上が過去最高")
        self.assertTrue(is_major)
        self.assertEqual(etype, "revenue")

    def test_classify_major_event_ja_dividend(self):
        is_major, label, etype = watchlist_news.classify_major_event("自社株買い", "自己株取得を発表")
        self.assertTrue(is_major)
        self.assertEqual(etype, "dividend")

    def test_classify_major_event_non_major(self):
        is_major, label, etype = watchlist_news.classify_major_event("市場盤後整理", "大盤收盤小漲")
        self.assertFalse(is_major)
        self.assertIsNone(label)
        self.assertIsNone(etype)

    # ── deduplicate_and_merge_articles ────────────────────────────────────
    def test_dedup_by_normalized_url(self):
        articles = [
            {"title": "News A", "url": "https://ex.com/a?utm=1", "publisher": "Reuters", "publishedAt": time.time(),
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary A"},
            {"title": "News A", "url": "https://ex.com/a?fbclid=2", "publisher": "Bloomberg", "publishedAt": time.time(),
             "symbols": ["NVDA"], "markets": ["US"], "summary": "Summary B"},
        ]
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(len(merged), 1)
        self.assertEqual(set(merged[0]["symbols"]), {"2330.TW", "NVDA"})
        self.assertEqual(set(merged[0]["markets"]), {"TW", "US"})
        # Primary should be higher priority (Reuters)
        self.assertEqual(merged[0]["publisher"], "Reuters")
        self.assertEqual(len(merged[0]["relatedSources"]), 1)

    def test_dedup_by_title_similarity(self):
        now = time.time()
        articles = [
            {"title": "台積電法說會重點整理", "url": "https://a.com/1", "publisher": "鉅亨網", "publishedAt": now,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary 1"},
            {"title": "法說會台積電重點整理", "url": "https://b.com/2", "publisher": "經濟日報", "publishedAt": now + 100,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary 2"},
        ]
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(len(merged), 1)
        # Higher priority publisher wins (鉅亨網)
        self.assertEqual(merged[0]["publisher"], "鉅亨網")

    def test_dedup_preserves_unique_niche_coverage(self):
        now = time.time()
        articles = [
            {"title": "Major news for 2330", "url": "https://a.com/1", "publisher": "Reuters", "publishedAt": now,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary"},
            {"title": "Obscure ticker news", "url": "https://b.com/2", "publisher": "Small Blog", "publishedAt": now,
             "symbols": ["1234.TWO"], "markets": ["TWO"], "summary": "Summary"},
        ]
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(len(merged), 2)  # Should not merge unrelated articles

    def test_dedup_48_hour_window(self):
        now = time.time()
        articles = [
            {"title": "Similar title", "url": "https://a.com/1", "publisher": "Reuters", "publishedAt": now,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary 1"},
            {"title": "Similar title", "url": "https://b.com/2", "publisher": "Bloomberg", "publishedAt": now + 50 * 3600,  # 50 hours later
             "symbols": ["NVDA"], "markets": ["US"], "summary": "Summary 2"},
        ]
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(len(merged), 2)  # Outside 48-hour window, should not merge

    def test_dedup_related_sources_max_five(self):
        now = time.time()
        articles = []
        for i in range(10):
            articles.append({
                "title": "Same News",
                "url": f"https://ex.com/{i}",
                "publisher": f"Publisher {i}",
                "publishedAt": now,
                "symbols": ["2330.TW"],
                "markets": ["TW"],
                "summary": f"Summary {i}",
            })
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(len(merged), 1)
        self.assertLessEqual(len(merged[0]["relatedSources"]), 5)

    def test_dedup_sort_by_published_at_desc(self):
        now = time.time()
        articles = [
            {"title": "Older", "url": "https://a.com/1", "publisher": "Reuters", "publishedAt": now - 86400,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary"},
            {"title": "Newer", "url": "https://b.com/2", "publisher": "Bloomberg", "publishedAt": now,
             "symbols": ["2330.TW"], "markets": ["TW"], "summary": "Summary"},
        ]
        merged = watchlist_news.deduplicate_and_merge_articles(articles)
        self.assertEqual(merged[0]["title"], "Newer")

    # ── build_watchlist_news caching & degradation ────────────────────────
    def test_build_watchlist_news_fresh_cache_hit(self):
        """Verify fresh TTL cache hit avoids re-fetch."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]

        # Mock fetcher that tracks call count
        call_count = {"yahoo": 0, "rss": 0}

        def mock_yahoo(sym, timeout=6.0):
            call_count["yahoo"] += 1
            return [{
                "title": "Test News", "summary": "Summary", "url": "https://ex.com/1",
                "publisher": "Reuters", "publishedAt": time.time(),
                "symbols": [sym], "markets": ["TW"],
            }]

        def mock_rss(sym, name, market, timeout=6.0):
            call_count["rss"] += 1
            return []

        # First call - populates cache
        result1 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )
        self.assertEqual(call_count["yahoo"], 1)
        self.assertEqual(call_count["rss"], 1)

        # Second call - should hit cache
        result2 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )
        self.assertEqual(call_count["yahoo"], 1)  # No additional calls
        self.assertEqual(call_count["rss"], 1)

    def test_build_watchlist_news_stale_cache_on_timeout(self):
        """Simulated upstream timeout preserves stale cache + partialFailure."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]

        # Pre-populate with stale cache
        now = time.monotonic()
        stale_articles = [{
            "title": "Stale News", "summary": "Old", "url": "https://ex.com/stale",
            "publisher": "Reuters", "publishedAt": time.time() - 3600,
            "symbols": ["2330.TW"], "markets": ["TW"],
        }]
        with watchlist_news._symbol_cache_lock:
            watchlist_news._symbol_news_cache["2330.TW"] = {
                "fetched_mono": now - 5000,
                "fetched_at": now - 5000,
                "articles": stale_articles,
                "degraded_sources": [],
            }

        # Mock fetcher that raises timeout
        def mock_yahoo_fail(sym, timeout=6.0):
            raise TimeoutError("upstream timeout")

        def mock_rss_fail(sym, name, market, timeout=6.0):
            raise TimeoutError("upstream timeout")

        result = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo_fail, rss_fetcher=mock_rss_fail
        )
        self.assertTrue(result["stale"])
        self.assertTrue(result["partialFailure"])
        self.assertGreater(len(result["degradedSources"]), 0)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["title"], "Stale News")

    def test_build_watchlist_news_no_news_is_not_stale(self):
        """A symbol whose sources legitimately return zero articles must NOT
        be flagged stale/degraded (the permanent-pill bug, e.g. 00687B.TWO)."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "00687B.TWO", "name": "00687B"}]

        def yahoo_empty(sym, timeout=6.0):
            return []

        def rss_empty(sym, name, market, timeout=6.0):
            return []

        result = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=yahoo_empty, rss_fetcher=rss_empty
        )
        self.assertFalse(result["stale"])
        self.assertFalse(result["partialFailure"])
        self.assertEqual(result["degradedSources"], [])
        self.assertEqual(result["staleSymbols"], [])
        self.assertEqual(result["cacheAgeSec"], 0)

    def test_build_watchlist_news_stale_fallback_keeps_data_age(self):
        """Stale fallback must keep the ORIGINAL data timestamp so the 2-hour
        stale window expires (previously fetched_at was re-stamped = forever)."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]
        original_mono = time.monotonic() - 5000  # ~83 min old data
        stale_articles = [{
            "title": "Stale News", "summary": "Old", "url": "https://ex.com/stale",
            "publisher": "Reuters", "publishedAt": time.time() - 3600,
            "symbols": ["2330.TW"], "markets": ["TW"],
        }]
        with watchlist_news._symbol_cache_lock:
            watchlist_news._symbol_news_cache["2330.TW"] = {
                "fetched_mono": original_mono,
                "fetched_at": original_mono,
                "articles": stale_articles,
                "degraded_sources": [],
            }

        def mock_fail(sym, timeout=6.0):
            raise TimeoutError("upstream timeout")

        def mock_rss_fail(sym, name, market, timeout=6.0):
            raise TimeoutError("upstream timeout")

        result = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_fail, rss_fetcher=mock_rss_fail
        )
        self.assertTrue(result["stale"])
        self.assertEqual(result["staleSymbols"], ["2330.TW"])
        self.assertIn("2330.TW", result["degradedSources"][0])
        self.assertGreaterEqual(result["cacheAgeSec"], 4900)

        # Cache entry keeps the real data age (data_at ≈ original) while
        # fetched_at is re-stamped for TTL throttling.
        with watchlist_news._symbol_cache_lock:
            entry = watchlist_news._symbol_news_cache["2330.TW"]
        self.assertLess(abs(entry["data_at"] - original_mono), 5)
        self.assertAlmostEqual(entry["fetched_at"] - entry["data_at"], 5000, delta=30)

        # A second request (within TTL) still reports stale because the data is
        # older than NEWS_CACHE_TTL, and degradation info survives.
        result2 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_fail, rss_fetcher=mock_rss_fail
        )
        self.assertTrue(result2["stale"])
        self.assertTrue(result2["partialFailure"])
        self.assertGreaterEqual(result2["cacheAgeSec"], 4900)

    def test_build_watchlist_news_cache_hit_keeps_degraded(self):
        """A fresh TTL cache hit must not drop the degraded-source notes that
        were recorded when the entry was fetched."""
        watchlist_news.clear_news_caches()
        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]

        def mock_yahoo_ok(sym, timeout=6.0):
            return [{
                "title": "Fresh", "summary": "S", "url": "https://ex.com/f",
                "publisher": "Reuters", "publishedAt": time.time(),
                "symbols": [sym], "markets": ["TW"],
            }]

        def mock_rss_down(sym, name, market, timeout=6.0):
            raise watchlist_news.NewsSourceError("rss fetch/parse failed: timeout")

        result1 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo_ok, rss_fetcher=mock_rss_down
        )
        result2 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo_ok, rss_fetcher=mock_rss_down
        )
        self.assertTrue(result1["partialFailure"])
        self.assertTrue(result2["partialFailure"], "cache hit dropped degraded info")
        self.assertEqual(result1["degradedSources"], result2["degradedSources"])
        self.assertFalse(result2["stale"])  # data is fresh, only RSS degraded

    def test_fetch_symbol_news_all_sources_records_unreachable_sources(self):
        """Production fetchers now raise NewsSourceError when a source is
        unreachable, so both failures show up in degradedSources."""
        with patch.object(watchlist_news, "_http_json", side_effect=OSError("no route")):
            with patch.object(watchlist_news, "_http_get", side_effect=OSError("no route")):
                articles, degraded = watchlist_news._fetch_symbol_news_all_sources(
                    "2330.TW", "台積電", "TW", timeout=1.0
                )
        self.assertEqual(articles, [])
        self.assertEqual(len(degraded), 2)
        self.assertTrue(all(d.startswith(("yahoo:2330.TW:", "rss:2330.TW:")) for d in degraded))

    def test_build_watchlist_news_new_symbol_triggers_fetch(self):
        """Adding a new symbol to watchlist_items triggers immediate fetch."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]

        call_count = {"fetch": 0}

        def mock_yahoo(sym, timeout=6.0):
            call_count["fetch"] += 1
            return [{
                "title": f"News for {sym}", "summary": "Summary", "url": f"https://ex.com/{sym}",
                "publisher": "Reuters", "publishedAt": time.time(),
                "symbols": [sym], "markets": ["TW"],
            }]

        def mock_rss(sym, name, market, timeout=6.0):
            return []

        # First symbol
        result1 = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )
        first_fetch_count = call_count["fetch"]

        # Add new symbol
        watchlist2 = watchlist + [{"symbol": "NVDA", "name": "NVIDIA"}]
        result2 = watchlist_news.build_watchlist_news(
            watchlist2, force_refresh=False, days=7,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )

        # Should have fetched for the new symbol
        self.assertGreater(call_count["fetch"], first_fetch_count)
        self.assertEqual(result2["totalCount"], 2)

    def test_build_watchlist_news_major_only_filter(self):
        """major_only=True filters to major events only."""
        watchlist_news.clear_news_caches()

        watchlist = [{"symbol": "2330.TW", "name": "台積電"}]

        def mock_yahoo(sym, timeout=6.0):
            now = time.time()
            return [
                {"title": "台積電財報超預期", "summary": "EPS beat", "url": "https://ex.com/1",
                 "publisher": "Reuters", "publishedAt": now, "symbols": [sym], "markets": ["TW"]},
                {"title": "市場盤後整理", "summary": "Market wrap", "url": "https://ex.com/2",
                 "publisher": "Bloomberg", "publishedAt": now, "symbols": [sym], "markets": ["TW"]},
            ]

        def mock_rss(sym, name, market, timeout=6.0):
            return []

        result_all = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=True, days=7, major_only=False,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )
        result_major = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=True, days=7, major_only=True,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss
        )
        self.assertEqual(result_all["totalCount"], 2)
        self.assertEqual(result_major["totalCount"], 1)
        self.assertTrue(result_major["items"][0]["isMajor"])

    # ── translate_article_summary ─────────────────────────────────────────
    def test_translate_article_summary_cache(self):
        """Repeated calls use cache."""
        watchlist_news.clear_news_caches()

        call_count = {"translate": 0}

        original_translate = watchlist_news.translate_to_zh_hant

        def mock_translate_to_zh_hant(text, source_lang="auto", timeout=4.5):
            call_count["translate"] += 1
            return {"translated": True, "text": f"Translated: {text}", "fallbackReason": None}

        watchlist_news.translate_to_zh_hant = mock_translate_to_zh_hant

        try:
            # First call
            result1 = watchlist_news.translate_article_summary(
                "art1", "Hello world"
            )
            self.assertEqual(call_count["translate"], 1)

            # Second call with same text - should use cache
            result2 = watchlist_news.translate_article_summary(
                "art1", "Hello world"
            )
            self.assertEqual(call_count["translate"], 1)  # Cached
            self.assertEqual(result1["text"], result2["text"])
        finally:
            watchlist_news.translate_to_zh_hant = original_translate

    def test_translate_article_summary_fallback_on_error(self):
        """Graceful fallback to original text when translator raises error."""
        watchlist_news.clear_news_caches()

        original_translate = watchlist_news.translate_to_zh_hant

        def mock_translate_fail(text, source_lang="auto", timeout=4.5):
            raise ConnectionError("translation service unavailable")

        watchlist_news.translate_to_zh_hant = mock_translate_fail

        try:
            result = watchlist_news.translate_article_summary(
                "art1", "Hello world"
            )
            self.assertFalse(result["translated"])
            self.assertEqual(result["text"], "Hello world")
            self.assertIn("受限", result["fallbackReason"])
        finally:
            watchlist_news.translate_to_zh_hant = original_translate

    def test_translate_article_summary_empty_text(self):
        """Empty text returns fallback immediately."""
        result = watchlist_news.translate_article_summary("art1", "")
        self.assertFalse(result["translated"])
        self.assertEqual(result["fallbackReason"], "empty text")

    def test_translate_article_summary_already_zh_hant(self):
        """Already Traditional Chinese text returns without translation."""
        watchlist_news.clear_news_caches()

        call_count = {"translate": 0}

        # We need to test the actual translate_to_zh_hant function's zh-Hant check
        # by mocking only the HTTP call inside it
        original_http_get = watchlist_news._http_get

        def mock_http_get(url, timeout=4.5, headers=None):
            call_count["translate"] += 1
            # Return fake translation API response
            return '[[["Translated text", "Original text", null, null, 3]]]'

        watchlist_news._http_get = mock_http_get

        try:
            # Test the actual translate_to_zh_hant function
            result = watchlist_news.translate_to_zh_hant("台積電法說會重點")
            self.assertEqual(call_count["translate"], 0)  # No network call due to zh-Hant check
            self.assertTrue(result["translated"])
            self.assertEqual(result["text"], "台積電法說會重點")

            # Non-zh-Hant text should trigger translation
            call_count["translate"] = 0
            result2 = watchlist_news.translate_to_zh_hant("Hello world")
            self.assertEqual(call_count["translate"], 1)  # Network call made
        finally:
            watchlist_news._http_get = original_http_get

    def test_build_watchlist_news_preserves_title_original_and_is_zh_hant(self):
        """build_watchlist_news preserves titleOriginal for translated items and sets isZhHant accurately."""
        watchlist_news.clear_news_caches()
        now = time.time()
        watchlist = [{"symbol": "NVDA", "name": "NVIDIA"}, {"symbol": "2330.TW", "name": "台積電"}]

        def mock_yahoo(sym, timeout=6.0):
            if sym == "NVDA":
                return [{
                    "title": "NVIDIA surges on AI demand",
                    "summary": "",
                    "url": "https://ex.com/nvda",
                    "publisher": "Reuters",
                    "publishedAt": now,
                    "symbols": ["NVDA"],
                    "markets": ["US"],
                }]
            return [{
                "title": "台積電營收創新高",
                "summary": "晶圓代工龍頭台積電公布最新月營收數據亮眼",
                "url": "https://ex.com/tsmc",
                "publisher": "經濟日報",
                "publishedAt": now,
                "symbols": ["2330.TW"],
                "markets": ["TW"],
            }]

        def mock_rss(sym, name, market, timeout=6.0):
            return []

        def mock_translator(text, source_lang="auto", timeout=4.5):
            return {"translated": True, "text": f"譯:{text}", "fallbackReason": None}

        res = watchlist_news.build_watchlist_news(
            watchlist, force_refresh=True, days=7,
            yahoo_fetcher=mock_yahoo, rss_fetcher=mock_rss,
            translator=mock_translator,
        )
        items_by_sym = {it["symbols"][0]: it for it in res["items"]}

        nvda = items_by_sym["NVDA"]
        self.assertEqual(nvda["title"], "譯:NVIDIA surges on AI demand")
        self.assertEqual(nvda["titleOriginal"], "NVIDIA surges on AI demand")
        self.assertFalse(nvda["isZhHant"])

        tsmc = items_by_sym["2330.TW"]
        self.assertEqual(tsmc["title"], "台積電營收創新高")
        self.assertEqual(tsmc["titleOriginal"], "台積電營收創新高")
        self.assertTrue(tsmc["isZhHant"])

    def test_translate_article_summary_normalizes_target_lang_to_auto(self):
        """Passing target lang like 'zh-Hant' as source_lang normalizes to 'auto'."""
        watchlist_news.clear_news_caches()
        captured = {}

        def mock_translator(text, source_lang="auto", timeout=4.5):
            captured["source_lang"] = source_lang
            return {"translated": True, "text": "輝達大漲", "fallbackReason": None}

        res = watchlist_news.translate_article_summary(
            "art-norm", "NVIDIA rallies", source_lang="zh-Hant", translator=mock_translator
        )
        self.assertTrue(res["translated"])
        self.assertEqual(res["text"], "輝達大漲")
        self.assertEqual(captured["source_lang"], "auto")


if __name__ == "__main__":
    unittest.main(verbosity=2)