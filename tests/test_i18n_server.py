#!/usr/bin/env python3
"""Zero-dependency unittest suite for server.py i18n, robots.txt, and sitemap.xml routes."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import server


class I18nServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        handler = partial(server.Handler, directory=str(server.STATIC_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=3)

    def _raw_get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, headers, body
        finally:
            conn.close()

    def _urllib_get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, headers, resp.read()
        except urllib.error.HTTPError as err:
            headers = {k.lower(): v for k, v in err.headers.items()}
            return err.code, headers, err.read()

    def test_locale_constants(self) -> None:
        self.assertEqual(server.VALID_LOCALES, frozenset({"zh-Hant", "en", "ja", "zh-Hans"}))
        for code in ("zh-Hant", "en", "ja", "zh-Hans", "fr", "en-US"):
            self.assertIsNotNone(server.LOCALE_CODE_RE.match(code), code)
        for bad in ("EN", "zh_Hant", "en-us-extra", "../en", "en.json", ""):
            self.assertIsNone(server.LOCALE_CODE_RE.match(bad), bad)

    def test_valid_locales_served_with_utf8_and_no_cache(self) -> None:
        for lang in ("zh-Hant", "en", "ja", "zh-Hans"):
            with self.subTest(lang=lang):
                status, headers, body = self._urllib_get(f"/locales/{lang}.json")
                self.assertEqual(status, 200)
                self.assertIn("application/json", headers.get("content-type", ""))
                self.assertIn("utf-8", headers.get("content-type", "").lower())
                self.assertEqual(headers.get("cache-control"), "no-cache")
                parsed = json.loads(body.decode("utf-8"))
                self.assertIsInstance(parsed, dict)
                self.assertGreater(len(parsed), 0)

    def test_valid_locale_with_query_param(self) -> None:
        status, _, body = self._urllib_get("/locales/en.json?v=1")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body.decode("utf-8")), dict)

    def test_rejects_traversal_and_malformed_locales(self) -> None:
        malformed_paths = [
            "/locales/../../server.py",
            "/locales/%2e%2e/server.py",
            "/locales/%2E%2E%2Fserver.py",
            "/locales/..%5cserver.py",
            "/locales/..%5C..%5Cserver.py",
            "/locales/sub/en.json",
            "/locales//en.json",
            "/locales/zh-Hant.txt",
            "/locales/EN.json",
            "/locales/",
        ]
        for path in malformed_paths:
            with self.subTest(path=path):
                status, headers, body = self._raw_get(path)
                self.assertEqual(status, 400)
                self.assertIn("application/json", headers.get("content-type", ""))
                payload = json.loads(body.decode("utf-8"))
                self.assertEqual(payload.get("source"), "error")
                self.assertNotIn(b"DualStackServer", body)

    def test_rejects_unlisted_locale_with_404(self) -> None:
        status, headers, body = self._urllib_get("/locales/fr.json")
        self.assertEqual(status, 404)
        self.assertIn("application/json", headers.get("content-type", ""))
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload.get("source"), "error")

    def test_robots_txt_served_from_root(self) -> None:
        status, headers, body = self._urllib_get("/robots.txt")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers.get("content-type", ""))
        self.assertIn("utf-8", headers.get("content-type", "").lower())
        self.assertEqual(headers.get("cache-control"), "no-cache")
        text = body.decode("utf-8")
        self.assertIn("User-agent:", text)

    def test_sitemap_xml_served_from_root(self) -> None:
        status, headers, body = self._urllib_get("/sitemap.xml")
        self.assertEqual(status, 200)
        self.assertIn("application/xml", headers.get("content-type", ""))
        self.assertIn("utf-8", headers.get("content-type", "").lower())
        self.assertEqual(headers.get("cache-control"), "no-cache")
        root = ET.fromstring(body.decode("utf-8"))
        self.assertTrue(root.tag.endswith("urlset"))

    def test_missing_root_seo_files_return_404(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(server, "ROOT", Path(tmp)):
                for path in ("/robots.txt", "/sitemap.xml"):
                    with self.subTest(path=path):
                        status, _, body = self._urllib_get(path)
                        self.assertEqual(status, 404)
                        payload = json.loads(body.decode("utf-8"))
                        self.assertEqual(payload.get("source"), "error")


if __name__ == "__main__":
    unittest.main()
