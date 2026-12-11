from __future__ import annotations

import io
import json
import math
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import server


ROOT = Path(__file__).resolve().parent.parent
DATA_JS = ROOT / "site" / "public" / "data.js"


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestBackendPBFundamentals(unittest.TestCase):
    def setUp(self) -> None:
        with server._fundamentals_lock:
            self._saved_cache = dict(server._fundamentals_cache)
            server._fundamentals_cache.clear()

    def tearDown(self) -> None:
        with server._fundamentals_lock:
            server._fundamentals_cache.clear()
            server._fundamentals_cache.update(self._saved_cache)

    def test_non_analyst_symbol_returns_none_pb_fields(self) -> None:
        res = server.fetch_fundamentals("^GSPC")
        self.assertTrue(res["ok"])
        self.assertFalse(res["available"])
        self.assertIn("priceToBook", res)
        self.assertIn("bookValue", res)
        self.assertIsNone(res["priceToBook"])
        self.assertIsNone(res["bookValue"])
        self.assertEqual(res["source"], "none")

    def test_crumb_fetch_and_cache_hit_return_price_to_book_and_book_value(self) -> None:
        yahoo_payload = {
            "quoteSummary": {
                "result": [
                    {
                        "summaryDetail": {
                            "trailingPE": {"raw": 22.5},
                            "forwardPE": {"raw": 18.25},
                            "priceToBook": {"raw": 5.1},
                        },
                        "defaultKeyStatistics": {
                            "trailingEps": {"raw": 45.2},
                            "forwardEps": {"raw": 55.8},
                            "priceToBook": {"raw": 5.4321},
                            "bookValue": {"raw": 185.6789},
                        },
                    }
                ]
            }
        }
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = _FakeHTTPResponse(yahoo_payload)

        with mock.patch.object(
            server,
            "_get_yahoo_crumb_opener",
            return_value=(fake_opener, "test-crumb"),
        ) as mock_opener:
            fresh = server.fetch_fundamentals("2330.TW")
            self.assertTrue(fresh["ok"])
            self.assertTrue(fresh["available"])
            self.assertEqual(fresh["source"], "yahoo_crumb")
            self.assertAlmostEqual(fresh["trailingPE"], 22.5)
            self.assertAlmostEqual(fresh["forwardPE"], 18.25)
            self.assertAlmostEqual(fresh["trailingEps"], 45.2)
            self.assertAlmostEqual(fresh["forwardEps"], 55.8)
            self.assertAlmostEqual(fresh["priceToBook"], 5.4321)
            self.assertAlmostEqual(fresh["bookValue"], 185.6789)
            self.assertEqual(mock_opener.call_count, 1)

            # Second call should serve from cache without re-fetching
            cached = server.fetch_fundamentals("2330.TW")
            self.assertEqual(mock_opener.call_count, 1)
            self.assertTrue(cached["available"])
            self.assertAlmostEqual(cached["priceToBook"], 5.4321)
            self.assertAlmostEqual(cached["bookValue"], 185.6789)

    def test_crumb_falls_back_to_summary_detail_price_to_book(self) -> None:
        yahoo_payload = {
            "quoteSummary": {
                "result": [
                    {
                        "summaryDetail": {"priceToBook": {"raw": 2.75}},
                        "defaultKeyStatistics": {"bookValue": {"raw": 40.0}},
                    }
                ]
            }
        }
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = _FakeHTTPResponse(yahoo_payload)

        with mock.patch.object(
            server,
            "_get_yahoo_crumb_opener",
            return_value=(fake_opener, "test-crumb"),
        ):
            res = server.fetch_fundamentals("2317.TW")
            self.assertAlmostEqual(res["priceToBook"], 2.75)
            self.assertAlmostEqual(res["bookValue"], 40.0)


class TestFrontendCalcPBValuation(unittest.TestCase):
    def _run_node_calc(self, bars: list[dict], opts: dict) -> dict:
        script = r"""
const fs = require('fs');
const vm = require('vm');
const dataJsPath = process.argv[1];
const payload = JSON.parse(process.argv[2]);
const code = fs.readFileSync(dataJsPath, 'utf8');
const sandbox = {
  console,
  Math,
  Date,
  Number,
  Array,
  Object,
  JSON,
  Infinity,
  NaN,
  isFinite,
  isNaN,
  parseFloat,
  parseInt,
  Set,
  Map,
  URLSearchParams,
  Intl,
  fetch: () => Promise.reject(new Error('offline')),
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.self = sandbox;
vm.runInNewContext(code, sandbox);
if (typeof sandbox.QuantData?.calcPBValuation !== 'function') {
  throw new Error('QuantData.calcPBValuation not exported');
}
const res = sandbox.QuantData.calcPBValuation(payload.bars, payload.opts);
process.stdout.write(JSON.stringify(res));
"""
        proc = subprocess.run(
            ["node", "-e", script, str(DATA_JS), json.dumps({"bars": bars, "opts": opts})],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        return json.loads(proc.stdout)

    def test_empty_bars_and_invalid_bvps(self) -> None:
        empty_res = self._run_node_calc([], {"bvps": 50})
        self.assertFalse(empty_res["hasData"])
        self.assertEqual(empty_res["currentPb"], [])
        self.assertIsNone(empty_res["latestPb"])
        self.assertIsNone(empty_res["impPrice"])

        sample_bars = [{"time": f"2026-01-{d:02d}", "close": 100 + d} for d in range(1, 6)]
        for bad_bvps in (None, 0, -25):
            res = self._run_node_calc(sample_bars, {"bvps": bad_bvps})
            self.assertFalse(res["hasData"])
            self.assertEqual(res["currentPb"], [None] * 5)
            self.assertEqual(res["maPb"], [None] * 5)
            self.assertIsNone(res["latestPb"])
            self.assertIsNone(res["impPrice"])

    def test_synthetic_60_bar_series_metrics_and_bands(self) -> None:
        bvps = 50.0
        ma_len = 20
        min_std_bars = 20
        target_pb = 2.5
        bars = [
            {"time": f"2026-01-{(i % 28) + 1:02d}", "close": 80.0 + i * 1.0 + (i % 5) * 2.0}
            for i in range(60)
        ]
        res = self._run_node_calc(
            bars,
            {
                "bvps": bvps,
                "maLen": ma_len,
                "minStdBars": min_std_bars,
                "sd1Mult": 1.0,
                "sd2Mult": 2.0,
                "maxPbCap": 50,
                "targetPb": target_pb,
            },
        )
        self.assertTrue(res["hasData"])
        self.assertEqual(len(res["currentPb"]), 60)
        self.assertIsNone(res["stdPb"][18])
        self.assertIsNotNone(res["stdPb"][19])

        # Independently compute expected EMA mean & unbiased weighted std
        alpha = 2.0 / (ma_len + 1.0)
        lam = 1.0 - alpha
        ema_w = 0.0
        ema_w2 = 0.0
        ema_val = None
        ema_s = 0.0
        for i, bar in enumerate(bars):
            pb = bar["close"] / bvps
            ema_w = lam * ema_w + 1.0
            ema_w2 = lam * lam * ema_w2 + 1.0
            eff_alpha = 1.0 / ema_w
            if ema_val is None:
                ema_val = pb
                ema_s = 0.0
            else:
                d1 = pb - ema_val
                ema_val = ema_val + eff_alpha * d1
                d2 = pb - ema_val
                ema_s = lam * ema_s + d1 * d2
        denom = ema_w - (ema_w2 / ema_w)
        expected_std = math.sqrt(max(0.0, ema_s / denom))
        last_close = bars[-1]["close"]
        expected_latest_pb = last_close / bvps
        expected_z = (expected_latest_pb - ema_val) / expected_std
        expected_imp_price = target_pb * bvps
        expected_imp_chg = ((expected_imp_price - last_close) / last_close) * 100.0

        self.assertAlmostEqual(res["currentPb"][0], bars[0]["close"] / bvps, places=9)
        self.assertAlmostEqual(res["latestPb"], expected_latest_pb, places=9)
        self.assertAlmostEqual(res["latestMaPb"], ema_val, places=9)
        self.assertAlmostEqual(res["latestStdPb"], expected_std, places=9)
        self.assertAlmostEqual(res["upper1"][-1], ema_val + expected_std, places=9)
        self.assertAlmostEqual(res["lower1"][-1], ema_val - expected_std, places=9)
        self.assertAlmostEqual(res["zScore"], expected_z, places=9)
        self.assertAlmostEqual(res["impPrice"], expected_imp_price, places=9)
        self.assertAlmostEqual(res["impChgPct"], expected_imp_chg, places=9)

    def test_pb_cap_and_non_positive_lower_band_omission(self) -> None:
        bars = [{"time": f"2026-01-{(i % 28) + 1:02d}", "close": 100.0 + (i % 3) * 20.0} for i in range(25)]
        bars[-1]["close"] = 5000.0
        res = self._run_node_calc(
            bars,
            {"bvps": 10.0, "maLen": 10, "minStdBars": 5, "sd1Mult": 1.0, "sd2Mult": 100.0, "maxPbCap": 50},
        )
        self.assertTrue(res["hasData"])
        self.assertEqual(res["latestPb"], 50)
        self.assertIsNone(res["lower2"][-1])


if __name__ == "__main__":
    unittest.main()
