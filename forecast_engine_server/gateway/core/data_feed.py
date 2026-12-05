"""Multi-source market OHLCV ingestion (yfinance, ccxt, CSV, offline seed) with UTC normalization (D-01, DATA-01)."""

from __future__ import annotations

import asyncio
import io
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any

import httpx
import numpy as np
import pandas as pd

from gateway.core.config import AssetsConfig
from gateway.core.db import DuckDBStore, OHLCV_COLUMNS
from workers.common.umac_schema import TimeframeLiteral

logger = logging.getLogger(__name__)

MAX_LOOKBACK_DAYS: int = 36500
MAX_OHLCV_LIMIT: int = 50000
MAX_CCXT_FETCH_LIMIT: int = 20000

CRYPTO_QUOTE_SUFFIXES = {
    "USDT",
    "USDC",
    "BUSD",
    "FDUSD",
    "TUSD",
    "DAI",
    "BTC",
    "ETH",
    "BNB",
    "SOL",
}

YAHOO_CHART_HOSTS = (
    "https://query1.finance.yahoo.com",
    "https://query2.finance.yahoo.com",
)

YAHOO_SEARCH_URLS = (
    "https://query2.finance.yahoo.com/v1/finance/search",
    "https://query1.finance.yahoo.com/v1/finance/search",
)

YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

LOCAL_SYMBOL_DIRECTORY: tuple[dict[str, Any], ...] = (
    # US Equities & ETFs
    {"symbol": "ORCL", "display_name": "甲骨文 Oracle", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("oracle", "甲骨文", "orcl")},
    {"symbol": "NVDA", "display_name": "輝達 NVIDIA", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("nvidia", "輝達", "nvda")},
    {"symbol": "AAPL", "display_name": "蘋果 Apple", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("apple", "蘋果", "aapl")},
    {"symbol": "TSLA", "display_name": "特斯拉 Tesla", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("tesla", "特斯拉", "tsla")},
    {"symbol": "MSFT", "display_name": "微軟 Microsoft", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("microsoft", "微軟", "msft")},
    {"symbol": "GOOGL", "display_name": "Alphabet (Google A)", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("google", "alphabet", "谷歌", "googl")},
    {"symbol": "GOOG", "display_name": "Alphabet (Google C)", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("google", "alphabet", "谷歌", "goog")},
    {"symbol": "AMZN", "display_name": "亞馬遜 Amazon", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("amazon", "亞馬遜", "amzn")},
    {"symbol": "META", "display_name": "Meta Platforms", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("meta", "facebook", "臉書")},
    {"symbol": "AMD", "display_name": "超微 AMD", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("amd", "超微")},
    {"symbol": "AVGO", "display_name": "博通 Broadcom", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("broadcom", "博通", "avgo")},
    {"symbol": "TSM", "display_name": "台積電 ADR", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("tsmc", "台積電adr", "tsm")},
    {"symbol": "PLTR", "display_name": "Palantir", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("palantir", "pltr")},
    {"symbol": "INTC", "display_name": "英特爾 Intel", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("intel", "英特爾", "intc")},
    {"symbol": "MU", "display_name": "美光 Micron", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("micron", "美光", "mu")},
    {"symbol": "NFLX", "display_name": "網飛 Netflix", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("netflix", "網飛", "nflx")},
    {"symbol": "BRK-B", "display_name": "波克夏海瑟威 B", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("berkshire", "波克夏", "brk-b", "brk.b")},
    {"symbol": "SPY", "display_name": "標普500指數 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d", "aliases": ("s&p 500", "標普500", "spy")},
    {"symbol": "QQQ", "display_name": "那斯達克100 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d", "aliases": ("nasdaq", "那斯達克", "qqq")},
    {"symbol": "VOO", "display_name": "Vanguard 標普500 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d", "aliases": ("vanguard", "s&p 500", "voo")},
    {"symbol": "SOXX", "display_name": "iShares 半導體 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d", "aliases": ("semiconductor", "費城半導體", "soxx")},
    {"symbol": "SMH", "display_name": "VanEck 半導體 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d", "aliases": ("semiconductor", "半導體", "smh")},
    {"symbol": "RDDT", "display_name": "Reddit", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("reddit", "rddt")},
    {"symbol": "COIN", "display_name": "Coinbase", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("coinbase", "coin")},
    {"symbol": "MSTR", "display_name": "Strategy (MicroStrategy)", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("microstrategy", "strategy", "微策略", "mstr")},
    {"symbol": "ARM", "display_name": "Arm Holdings", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("arm", "安謀")},
    {"symbol": "SMCI", "display_name": "美超微 Supermicro", "asset_class": "美國股市", "default_timeframe": "1h", "aliases": ("supermicro", "美超微", "smci")},
    # Taiwan Equities, ETFs & Index
    {"symbol": "2330.TW", "display_name": "台積電", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("tsmc", "台積電", "2330")},
    {"symbol": "0050.TW", "display_name": "元大台灣50", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("元大台灣50", "台灣50", "0050")},
    {"symbol": "0056.TW", "display_name": "元大高股息", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("元大高股息", "高股息", "0056")},
    {"symbol": "00878.TW", "display_name": "國泰永續高股息", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("國泰永續高股息", "00878")},
    {"symbol": "00919.TW", "display_name": "群益台灣精選高息", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("群益台灣精選高息", "00919")},
    {"symbol": "00940.TW", "display_name": "元大台灣價值高息", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("元大台灣價值高息", "00940")},
    {"symbol": "2317.TW", "display_name": "鴻海", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("foxconn", "鴻海", "2317")},
    {"symbol": "2454.TW", "display_name": "聯發科", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("mediatek", "聯發科", "2454")},
    {"symbol": "2308.TW", "display_name": "台達電", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("delta", "台達電", "2308")},
    {"symbol": "2382.TW", "display_name": "廣達", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("quanta", "廣達", "2382")},
    {"symbol": "2881.TW", "display_name": "富邦金", "asset_class": "台灣股市", "default_timeframe": "1d", "aliases": ("fubon", "富邦金", "2881")},
    {"symbol": "2882.TW", "display_name": "國泰金", "asset_class": "台灣股市", "default_timeframe": "1d", "aliases": ("cathay", "國泰金", "2882")},
    {"symbol": "8069.TWO", "display_name": "元太", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("e ink", "元太", "8069")},
    {"symbol": "5274.TWO", "display_name": "信驊", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("aspeed", "信驊", "5274")},
    {"symbol": "6488.TWO", "display_name": "環球晶", "asset_class": "台灣股市", "default_timeframe": "1h", "aliases": ("globalwafers", "環球晶", "6488")},
    {"symbol": "00679B.TWO", "display_name": "元大美債20年", "asset_class": "台股 ETF", "default_timeframe": "1d", "aliases": ("元大美債20年", "美債20年", "00679b")},
    {"symbol": "^TWII", "display_name": "台灣加權指數", "asset_class": "台灣指數", "default_timeframe": "1d", "aliases": ("taiex", "加權指數", "台灣加權指數", "大盤", "^twii")},
    # Crypto Pairs
    {"symbol": "BTC-USDT", "display_name": "比特幣", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("bitcoin", "比特幣", "btc")},
    {"symbol": "ETH-USDT", "display_name": "乙太幣", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("ethereum", "乙太幣", "以太幣", "eth")},
    {"symbol": "SOL-USDT", "display_name": "Solana", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("solana", "sol")},
    {"symbol": "BNB-USDT", "display_name": "幣安幣", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("binance", "幣安幣", "bnb")},
    {"symbol": "XRP-USDT", "display_name": "瑞波幣", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("ripple", "瑞波幣", "xrp")},
    {"symbol": "DOGE-USDT", "display_name": "狗狗幣", "asset_class": "加密貨幣", "default_timeframe": "1h", "aliases": ("dogecoin", "狗狗幣", "doge")},
)


class PayloadTooLargeError(ValueError):
    """Raised when an uploaded CSV exceeds the configured byte cap (10 MB default)."""


class DataFeedError(RuntimeError):
    """Raised when market data ingestion, CSV filtering, or normalization produces zero valid bars."""


def normalize_utc_ohlcv(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    source: str,
) -> pd.DataFrame:
    """Normalize arbitrary OHLCV DataFrame into canonical UTC bar-open format with strict price/geometry bounds."""
    if df is None or df.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    out = out.rename(columns={c: str(c).strip().lower() for c in out.columns})

    if "timestamp" in out.columns:
        raw_ts = out["timestamp"]
    elif "date" in out.columns:
        raw_ts = out["date"]
    elif "datetime" in out.columns:
        raw_ts = out["datetime"]
    else:
        raw_ts = pd.Series(out.index, index=out.index)

    ts = pd.to_datetime(raw_ts, errors="coerce", utc=True)
    out["timestamp"] = ts

    required_price_cols = ["open", "high", "low", "close", "volume"]
    for col in required_price_cols:
        if col not in out.columns:
            raise DataFeedError(f"Missing required OHLCV column {col!r}")
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")

    out = out.dropna(subset=["timestamp", *required_price_cols])
    if out.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)

    finite_mask = np.isfinite(out[required_price_cols].to_numpy(dtype="float64")).all(axis=1)
    out = out.loc[finite_mask]
    if out.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)

    valid_geom = (
        (out["open"] > 0.0)
        & (out["high"] > 0.0)
        & (out["low"] > 0.0)
        & (out["close"] > 0.0)
        & (out["high"] >= out["low"])
        & (out["high"] >= out[["open", "close"]].max(axis=1))
        & (out["low"] <= out[["open", "close"]].min(axis=1))
        & (out["volume"] >= 0.0)
    )
    out = out.loc[valid_geom].copy()
    if out.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)

    out["symbol"] = symbol.strip().upper()
    out["timeframe"] = timeframe.strip().lower()
    out["source"] = source.strip()

    return (
        out[OHLCV_COLUMNS]
        .drop_duplicates(subset=["symbol", "timeframe", "timestamp"], keep="last")
        .sort_values("timestamp")
        .reset_index(drop=True)
    )


def resample_1h_to_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Resample UTC 1h OHLCV bars to 4h without fabricating synthetic bars for closed market sessions."""
    if df_1h is None or df_1h.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)
    symbol = str(df_1h["symbol"].iloc[0])
    source = str(df_1h["source"].iloc[0])
    indexed = df_1h.copy()
    indexed["timestamp"] = pd.to_datetime(indexed["timestamp"], utc=True)
    indexed = indexed.set_index("timestamp").sort_index()
    agg = indexed.resample("4h", origin="epoch", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    # Drop empty bins (off-market sessions) so we never fabricate synthetic bars
    agg = agg.dropna(subset=["open", "high", "low", "close"]).reset_index()
    if agg.empty:
        return pd.DataFrame(columns=OHLCV_COLUMNS)
    return normalize_utc_ohlcv(agg, symbol=symbol, timeframe="4h", source=source)


def is_crypto_pair_symbol(symbol: str) -> bool:
    """Return True only for explicit crypto trading pairs (e.g., BTC-USDT, ETH/USDT), never BRK-B or BTC-USD."""
    cleaned = symbol.strip().upper()
    if "/" in cleaned:
        return True
    if "-" in cleaned:
        parts = [p.strip() for p in cleaned.split("-") if p.strip()]
        if len(parts) == 2 and parts[1] in CRYPTO_QUOTE_SUFFIXES:
            return True
    return False


def normalize_ccxt_symbol(symbol: str) -> tuple[str, str]:
    """Return (canonical_symbol 'BTC-USDT', ccxt_exchange_symbol 'BTC/USDT')."""
    cleaned = symbol.strip().upper()
    if "/" in cleaned:
        parts = [p.strip() for p in cleaned.split("/") if p.strip()]
    elif "-" in cleaned:
        parts = [p.strip() for p in cleaned.split("-") if p.strip()]
    else:
        return cleaned, cleaned
    if len(parts) == 2:
        return f"{parts[0]}-{parts[1]}", f"{parts[0]}/{parts[1]}"
    return cleaned, cleaned


def _ensure_ascii_ca_bundle() -> str | None:
    """Copy certifi CA bundle to an ASCII temp path on Windows so curl_cffi avoids error (77) on non-ASCII paths."""
    if os.name != "nt":
        return None
    try:
        import certifi

        src = Path(certifi.where())
        if not src.exists():
            return None
        src_str = str(src)
        if src_str.isascii():
            return src_str
        dst = Path(tempfile.gettempdir()) / "quantglass_cacert.pem"
        if not str(dst).isascii():
            return None
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
        dst_str = str(dst)
        os.environ.setdefault("CURL_CA_BUNDLE", dst_str)
        return dst_str
    except Exception as exc:
        logger.warning("Failed to prepare ASCII CA bundle for yfinance: %s", exc)
        return None


def _httpx_get_with_fallback(
    url: str,
    params: dict[str, Any],
    headers: dict[str, str],
    timeout: httpx.Timeout,
) -> httpx.Response:
    """Perform HTTP GET and retry with trust_env=False if proxy/connect environment breaks connection."""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            return client.get(url, params=params, headers=headers)
    except (httpx.ProxyError, httpx.ConnectError) as exc:
        logger.warning("HTTP GET failed for %s (%s); retrying with trust_env=False", url, exc)
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            return client.get(url, params=params, headers=headers)


async def _httpx_async_get_with_fallback(
    url: str,
    params: dict[str, Any],
    headers: dict[str, str],
    timeout: httpx.Timeout,
) -> httpx.Response:
    """Perform async HTTP GET and retry with trust_env=False if proxy/connect environment breaks connection."""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            return await client.get(url, params=params, headers=headers)
    except (httpx.ProxyError, httpx.ConnectError) as exc:
        logger.warning("Async HTTP GET failed for %s (%s); retrying with trust_env=False", url, exc)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, trust_env=False) as client:
            return await client.get(url, params=params, headers=headers)


def _is_coarse_daily_chart_payload(payload: dict[str, Any]) -> bool:
    """Return True when a Yahoo 1d chart payload was downgraded to weekly/monthly/quarterly cadence."""
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return False
    node = results[0]
    ts_list = node.get("timestamp") or []
    quote_list = (node.get("indicators") or {}).get("quote") or []
    if quote_list and isinstance(quote_list[0], dict):
        closes = quote_list[0].get("close") or []
        if len(closes) == len(ts_list):
            ts_list = [t for t, c in zip(ts_list, closes) if t is not None and c is not None]
    if len(ts_list) < 5:
        return False
    ts_dt = pd.to_datetime(ts_list, unit="s", utc=True, errors="coerce").dropna().sort_values()
    if len(ts_dt) < 5:
        return False
    diffs_days = ts_dt.to_series().diff().dt.total_seconds() / 86400.0
    median_days = diffs_days.median()
    return bool(pd.notna(median_days) and float(median_days) > 5.0)


def _strip_coarse_daily_prefix(df: pd.DataFrame) -> pd.DataFrame:
    """Drop any leading monthly/quarterly bars (>20d gaps) preceding continuous daily bars."""
    if len(df) < 6:
        return df
    diffs_days = df["timestamp"].diff().dt.total_seconds().to_numpy(dtype="float64") / 86400.0
    coarse_gaps = np.where(np.isfinite(diffs_days) & (diffs_days > 20.0))[0]
    if len(coarse_gaps) == 0:
        return df
    last_gap_idx = int(coarse_gaps[-1])
    if last_gap_idx >= len(df) - 4:
        return df
    prefix_diffs = diffs_days[1 : last_gap_idx + 1]
    suffix_diffs = diffs_days[last_gap_idx + 1 :]
    if (
        len(prefix_diffs) >= 1
        and float(np.nanmedian(prefix_diffs)) > 10.0
        and len(suffix_diffs) >= 4
        and float(np.nanmedian(suffix_diffs)) <= 5.0
    ):
        return df.iloc[last_gap_idx:].reset_index(drop=True)
    return df


def fetch_yahoo_chart_ohlcv(
    symbol: str,
    timeframe: TimeframeLiteral,
    lookback_days: int = MAX_LOOKBACK_DAYS,
) -> pd.DataFrame:
    """Fetch live equity/ETF OHLCV via Yahoo Finance v8 Chart JSON endpoint (bypasses curl_cffi SSL issues)."""
    req_tf = timeframe
    yf_interval = "1h" if timeframe == "4h" else timeframe
    days_int = int(lookback_days)
    if yf_interval == "1m":
        raw_ranges = [f"{min(max(3, days_int), 7)}d", "5d", "1d"]
    elif yf_interval in ("5m", "15m"):
        if days_int >= 60:
            raw_ranges = ["60d", "59d", "1mo", "5d"]
        else:
            raw_ranges = [f"{min(max(14, days_int), 59)}d", "1mo", "5d"]
    elif yf_interval == "1h":
        if days_int >= 365:
            raw_ranges = ["2y", "1y", "180d", "60d"]
        else:
            raw_ranges = [f"{min(max(60, days_int), 360)}d", "60d"]
    else:
        if days_int >= 3650:
            raw_ranges = ["max", "10y", "5y", "2y", "1y", "6mo"]
        elif days_int >= 1825:
            raw_ranges = ["10y", "5y", "2y", "1y", "6mo"]
        elif days_int > 730:
            raw_ranges = ["5y", "2y", "1y", "6mo"]
        else:
            raw_ranges = ["2y", "1y", "6mo"]

    range_candidates = list(dict.fromkeys(raw_ranges))
    clean_sym = symbol.strip()
    sym_candidates = [clean_sym]
    if clean_sym.upper().endswith(".TW"):
        sym_candidates.append(f"{clean_sym[:-3]}.TWO")

    payload: dict[str, Any] | None = None
    resolved_sym = clean_sym
    last_resp: httpx.Response | None = None
    last_exc: Exception | None = None

    for sym_candidate in sym_candidates:
        not_found = False
        for range_str in range_candidates:
            step_down = False
            for host in YAHOO_CHART_HOSTS:
                url = f"{host}/v8/finance/chart/{sym_candidate}"
                params = {
                    "range": range_str,
                    "interval": yf_interval,
                    "includePrePost": "false",
                }
                try:
                    resp = _httpx_get_with_fallback(
                        url,
                        params=params,
                        headers=YAHOO_HEADERS,
                        timeout=httpx.Timeout(12.0),
                    )
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Yahoo chart request failed for %s (%s): %s", sym_candidate, url, exc)
                    continue

                last_resp = resp
                if resp.status_code == 404:
                    not_found = True
                    break
                if resp.status_code == 422:
                    step_down = True
                    break
                if resp.status_code in (429, 500, 502, 503, 504):
                    logger.warning(
                        "Yahoo chart HTTP %s for %s (%s range=%s); trying alternate host",
                        resp.status_code,
                        sym_candidate,
                        yf_interval,
                        range_str,
                    )
                    continue
                resp.raise_for_status()
                cand_payload = resp.json()
                if yf_interval == "1d" and _is_coarse_daily_chart_payload(cand_payload):
                    logger.debug(
                        "Rejecting coarse Yahoo 1d chart response for %s (range=%s); stepping down",
                        sym_candidate,
                        range_str,
                    )
                    step_down = True
                    break
                payload = cand_payload
                resolved_sym = sym_candidate
                break

            if payload is not None or not_found:
                break
            if step_down:
                continue

        if payload is not None:
            break
        if not not_found and last_exc is not None and last_resp is None:
            break

    if payload is None:
        if last_resp is not None:
            last_resp.raise_for_status()
            raise DataFeedError(
                f"Yahoo Finance returned only coarse or empty chart data for {symbol} ({timeframe})"
            )
        if last_exc is not None:
            raise last_exc
        raise DataFeedError(f"Yahoo Finance returned empty response for {symbol} ({timeframe})")

    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        raise DataFeedError(f"Yahoo Finance returned empty chart result for {resolved_sym} ({timeframe})")

    result0 = results[0]
    timestamps = result0.get("timestamp") or []
    quote_list = (result0.get("indicators") or {}).get("quote") or []
    if not timestamps or not quote_list:
        raise DataFeedError(f"Yahoo Finance missing quote arrays for {resolved_sym} ({timeframe})")

    q0 = quote_list[0]
    raw_open = np.asarray(pd.to_numeric(q0.get("open"), errors="coerce"), dtype="float64")
    raw_high = np.asarray(pd.to_numeric(q0.get("high"), errors="coerce"), dtype="float64")
    raw_low = np.asarray(pd.to_numeric(q0.get("low"), errors="coerce"), dtype="float64")
    raw_close = np.asarray(pd.to_numeric(q0.get("close"), errors="coerce"), dtype="float64")
    raw_vol = np.nan_to_num(pd.to_numeric(q0.get("volume"), errors="coerce"), nan=0.0)

    if yf_interval == "1d":
        adj_list = (result0.get("indicators") or {}).get("adjclose") or []
        raw_adj = adj_list[0].get("adjclose") if adj_list and isinstance(adj_list[0], dict) else None
        if raw_adj is not None and len(raw_adj) == len(timestamps):
            adj_arr = np.asarray(pd.to_numeric(raw_adj, errors="coerce"), dtype="float64")
            valid_adj = (
                np.isfinite(adj_arr)
                & np.isfinite(raw_close)
                & (adj_arr > 0.0)
                & (raw_close > 0.0)
            )
            if valid_adj.any():
                ratio = np.ones_like(raw_close, dtype="float64")
                ratio[valid_adj] = adj_arr[valid_adj] / raw_close[valid_adj]
                raw_open = raw_open * ratio
                raw_high = raw_high * ratio
                raw_low = raw_low * ratio
                raw_close = np.where(valid_adj, adj_arr, raw_close)

    raw_df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(timestamps, unit="s", utc=True),
            "open": raw_open,
            "high": raw_high,
            "low": raw_low,
            "close": raw_close,
            "volume": raw_vol,
        }
    ).dropna(subset=["timestamp", "open", "high", "low", "close"])

    if raw_df.empty:
        raise DataFeedError(f"Yahoo Finance returned zero valid OHLC bars for {resolved_sym} ({timeframe})")

    # Guard against occasional Yahoo intraday rounding mismatches between high/low and open/close
    raw_df["high"] = np.maximum(raw_df["high"], np.maximum(raw_df["open"], raw_df["close"]))
    raw_df["low"] = np.minimum(raw_df["low"], np.minimum(raw_df["open"], raw_df["close"]))
    raw_df["volume"] = np.maximum(0.0, raw_df["volume"])

    norm = normalize_utc_ohlcv(raw_df, symbol=resolved_sym, timeframe=yf_interval, source="yahoo_live")
    if yf_interval == "1d":
        norm = _strip_coarse_daily_prefix(norm)
    if norm.empty:
        raise DataFeedError(f"Yahoo Finance normalization produced zero valid bars for {resolved_sym} ({timeframe})")
    if req_tf == "4h":
        norm = resample_1h_to_4h(norm)
        if norm.empty:
            raise DataFeedError(f"Yahoo Finance 4h resample produced zero bars for {resolved_sym}")
    return norm


def fetch_yfinance_ohlcv(
    symbol: str,
    timeframe: TimeframeLiteral,
    lookback_days: int = MAX_LOOKBACK_DAYS,
) -> pd.DataFrame:
    """Fetch live equity/ETF OHLCV via Yahoo v8 Chart HTTP first, falling back to yfinance."""
    try:
        return fetch_yahoo_chart_ohlcv(symbol=symbol, timeframe=timeframe, lookback_days=max(lookback_days, 60))
    except Exception as exc:
        logger.warning("Yahoo v8 chart fetch failed for %s (%s): %s; falling back to yfinance", symbol, timeframe, exc)

    _ensure_ascii_ca_bundle()
    import yfinance as yf

    req_tf = timeframe
    yf_interval = "1h" if timeframe == "4h" else timeframe
    capped_days = int(lookback_days)
    if yf_interval == "1m":
        period = f"{min(max(1, capped_days), 7)}d"
    elif yf_interval in ("5m", "15m"):
        period = f"{min(max(1, capped_days), 60)}d"
    elif yf_interval == "1h":
        period = f"{min(max(1, capped_days), 729)}d"
    elif capped_days >= 3650:
        period = "max"
    else:
        period = f"{max(1, capped_days)}d"

    raw = yf.download(
        tickers=symbol,
        period=period,
        interval=yf_interval,
        auto_adjust=True,
        multi_level_index=False,
        progress=False,
    )
    if raw is None or raw.empty:
        raise DataFeedError(f"yfinance returned empty dataset for {symbol} ({timeframe})")

    norm = normalize_utc_ohlcv(raw.reset_index(), symbol=symbol, timeframe=yf_interval, source="yfinance")
    if norm.empty:
        raise DataFeedError(f"yfinance returned zero valid bars for {symbol} ({timeframe})")
    if req_tf == "4h":
        norm = resample_1h_to_4h(norm)
    return norm


async def search_market_symbols(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Search global equities, ETFs, Taiwan stocks (.TW/.TWO), and Binance crypto pairs."""
    q = query.strip()
    if not q:
        return [
            {"symbol": "BTC-USDT", "display_name": "比特幣", "asset_class": "加密貨幣", "default_timeframe": "1h"},
            {"symbol": "2330.TW", "display_name": "台積電", "asset_class": "台灣股市", "default_timeframe": "1h"},
            {"symbol": "0050.TW", "display_name": "元大台灣50", "asset_class": "台股 ETF", "default_timeframe": "1d"},
            {"symbol": "NVDA", "display_name": "輝達 NVIDIA", "asset_class": "美國股市", "default_timeframe": "1h"},
            {"symbol": "SPY", "display_name": "標普500指數 ETF", "asset_class": "指數 ETF", "default_timeframe": "1d"},
        ][:limit]

    results: list[dict[str, str]] = []
    seen: set[str] = set()
    q_upper = q.upper()
    q_lower = q.lower()

    def _add(sym: str, name: str, cls: str, tf: str) -> None:
        key = sym.strip().upper()
        if key and key not in seen:
            seen.add(key)
            results.append(
                {
                    "symbol": key,
                    "display_name": name.strip() or key,
                    "asset_class": cls,
                    "default_timeframe": tf,
                }
            )

    # Local curated directory match (US stocks, Taiwan listed/OTC stocks, Chinese aliases)
    exact_matches: list[dict[str, Any]] = []
    prefix_matches: list[dict[str, Any]] = []
    alias_matches: list[dict[str, Any]] = []
    for entry in LOCAL_SYMBOL_DIRECTORY:
        sym_u = str(entry["symbol"]).upper()
        base_u = sym_u.split(".")[0]
        disp_l = str(entry["display_name"]).lower()
        aliases_l = [str(a).lower() for a in entry.get("aliases", ())]
        if q_upper == sym_u or q_upper == base_u or q_lower == disp_l:
            exact_matches.append(entry)
        elif sym_u.startswith(q_upper) or base_u.startswith(q_upper):
            prefix_matches.append(entry)
        elif q_lower in disp_l or any(q_lower in alias for alias in aliases_l):
            alias_matches.append(entry)

    for entry in (*exact_matches, *prefix_matches, *alias_matches):
        _add(entry["symbol"], entry["display_name"], entry["asset_class"], entry["default_timeframe"])

    # Smart Binance crypto pair shortcut (only for explicit crypto quote pairs, never BRK-B)
    if is_crypto_pair_symbol(q_upper):
        canon, _ = normalize_ccxt_symbol(q_upper)
        _add(canon, canon, "加密貨幣", "1h")

    # Live Yahoo Finance symbol lookup (skip pure non-ASCII queries that return HTTP 400)
    if re.search(r"[A-Za-z0-9]", q):
        for search_url in YAHOO_SEARCH_URLS:
            try:
                resp = await _httpx_async_get_with_fallback(
                    search_url,
                    params={"q": q, "quotesCount": max(6, limit), "newsCount": 0},
                    headers=YAHOO_HEADERS,
                    timeout=httpx.Timeout(5.0),
                )
                if resp.status_code == 200:
                    quotes = (resp.json() or {}).get("quotes") or []
                    for item in quotes:
                        sym = str(item.get("symbol") or "").strip().upper()
                        if not sym or item.get("quoteType") not in ("EQUITY", "ETF", "INDEX", "CRYPTOCURRENCY", "CURRENCY"):
                            continue
                        qtype = item.get("quoteType", "")
                        if sym.endswith(".TW") or sym.endswith(".TWO"):
                            cls = "台股 ETF" if qtype == "ETF" else "台灣股市"
                        elif qtype == "ETF":
                            cls = "指數 ETF"
                        elif qtype == "CRYPTOCURRENCY":
                            cls = "加密貨幣"
                        else:
                            cls = "全球股市"
                        name = str(item.get("shortname") or item.get("longname") or sym)
                        _add(sym, name, cls, "1h" if qtype != "ETF" else "1d")
                    break
                logger.warning("Yahoo search HTTP %s for query=%r (%s)", resp.status_code, q, search_url)
            except Exception as exc:
                logger.warning("Yahoo search failed for query=%r (%s): %s", q, search_url, exc)

    # Numeric Taiwan stock code fallback only when neither .TW nor .TWO appeared in local or Yahoo matches
    if re.fullmatch(r"\d{4,6}[A-Z]?", q_upper):
        if f"{q_upper}.TW" not in seen and f"{q_upper}.TWO" not in seen:
            cls = "台股 ETF" if q_upper.startswith("00") else "台灣股市"
            _add(f"{q_upper}.TW", f"台股 {q_upper}", cls, "1d" if cls == "台股 ETF" else "1h")

    return results[:limit]


_TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


async def fetch_ccxt_ohlcv(
    symbol: str,
    timeframe: TimeframeLiteral,
    limit: int = MAX_CCXT_FETCH_LIMIT,
    exchange_id: str = "binance",
    since_ms: int | None = None,
) -> pd.DataFrame:
    """Fetch crypto OHLCV via ccxt.async_support with pagination and canonical BTC-USDT key normalization."""
    import ccxt.async_support as ccxt_async

    canonical_sym, exchange_sym = normalize_ccxt_symbol(symbol)
    exchange_cls = getattr(ccxt_async, exchange_id, None)
    if exchange_cls is None:
        raise DataFeedError(f"Unsupported ccxt exchange: {exchange_id!r}")

    exchange = exchange_cls({"enableRateLimit": True})
    collected: list[list[Any]] = []
    remaining = max(1, min(MAX_CCXT_FETCH_LIMIT, int(limit)))
    if since_ms is None and remaining > 500:
        tf_ms = _TIMEFRAME_MS.get(timeframe, 3_600_000)
        cursor_since: int | None = int(time.time() * 1000) - (remaining + 2) * tf_ms
    else:
        cursor_since = since_ms

    try:
        max_pages = max(12, min(25, (remaining + 999) // 1000 + 2))
        for _ in range(max_pages):
            if remaining <= 0:
                break
            batch_size = min(remaining, 1000) if cursor_since is not None else min(remaining, 500)
            candles = await exchange.fetch_ohlcv(
                exchange_sym,
                timeframe=timeframe,
                since=cursor_since,
                limit=batch_size,
            )
            if not candles:
                break
            collected.extend(candles)
            remaining -= len(candles)
            last_ts = int(candles[-1][0])
            if cursor_since is not None and last_ts <= cursor_since:
                break
            cursor_since = last_ts + 1
            if len(candles) < batch_size:
                break
    finally:
        await exchange.close()

    if not collected:
        raise DataFeedError(f"ccxt ({exchange_id}) returned no candles for {symbol} ({timeframe})")

    raw_df = pd.DataFrame(
        collected,
        columns=["timestamp_ms", "open", "high", "low", "close", "volume"],
    )
    raw_df["timestamp"] = pd.to_datetime(raw_df["timestamp_ms"], unit="ms", utc=True)
    norm = normalize_utc_ohlcv(raw_df, symbol=canonical_sym, timeframe=timeframe, source=f"ccxt:{exchange_id}")
    if norm.empty:
        raise DataFeedError(f"ccxt ({exchange_id}) produced zero valid bars for {symbol}")
    return norm.tail(int(limit)).reset_index(drop=True)


def parse_csv_upload(
    raw_bytes: bytes,
    symbol: str,
    timeframe: TimeframeLiteral,
    max_bytes: int = 10 * 1024 * 1024,
) -> pd.DataFrame:
    """Parse and filter an uploaded CSV strictly for (symbol, timeframe) before normalizing UTC OHLCV bars."""
    if len(raw_bytes) > max_bytes:
        raise PayloadTooLargeError(
            f"Uploaded CSV ({len(raw_bytes)} bytes) exceeds maximum allowed {max_bytes} bytes"
        )
    if not raw_bytes.strip():
        raise DataFeedError("Uploaded CSV is empty")

    try:
        df = pd.read_csv(io.BytesIO(raw_bytes))
    except Exception as exc:
        raise DataFeedError(f"Failed to parse CSV upload: {exc}") from exc

    if df.empty:
        raise DataFeedError("Uploaded CSV contains zero data rows")

    df = df.rename(columns={c: str(c).strip().lower() for c in df.columns})
    target_sym = symbol.strip().casefold()
    target_tf = timeframe.strip().lower()

    if "symbol" in df.columns:
        df = df.loc[df["symbol"].astype(str).str.strip().str.casefold() == target_sym].copy()
        if df.empty:
            raise DataFeedError(f"Uploaded CSV contains zero rows matching symbol={symbol!r}")

    if "timeframe" in df.columns:
        df = df.loc[df["timeframe"].astype(str).str.strip().str.lower() == target_tf].copy()
        if df.empty:
            raise DataFeedError(
                f"Uploaded CSV contains zero rows matching symbol={symbol!r} and timeframe={timeframe!r}"
            )

    required_cols = {"open", "high", "low", "close", "volume"}
    missing = required_cols - set(df.columns)
    if missing or not ({"timestamp", "date", "datetime"} & set(df.columns)):
        raise DataFeedError(f"Uploaded CSV missing required OHLCV/timestamp columns: {sorted(missing)}")

    norm = normalize_utc_ohlcv(df, symbol=symbol, timeframe=timeframe, source="csv_upload")
    if norm.empty:
        raise DataFeedError(f"Uploaded CSV contained zero valid OHLCV rows for {symbol} ({timeframe})")
    return norm


def _build_deterministic_tw2330_seed(
    timeframe: TimeframeLiteral,
    n_bars: int = 160,
) -> pd.DataFrame:
    """Generate deterministic offline OHLCV bars for 2330.TW without mutating the 640-row CSV fixture."""
    freq_map = {
        "1m": "1min",
        "5m": "5min",
        "15m": "15min",
        "1h": "1h",
        "4h": "4h",
        "1d": "1D",
    }
    freq = freq_map.get(timeframe, "1h")
    timestamps = pd.date_range(end="2026-03-10T05:00:00Z", periods=n_bars, freq=freq, tz="UTC")

    rng = np.random.default_rng(2330)
    rets = rng.normal(0.0005, 0.0085, size=n_bars) + 0.0018 * np.sin(np.linspace(0.0, 4.0 * np.pi, n_bars))
    closes = 1000.0 * np.exp(np.cumsum(rets))
    opens = np.empty(n_bars, dtype="float64")
    opens[0] = 996.0
    opens[1:] = closes[:-1] * (1.0 + rng.normal(0.0, 0.0018, size=n_bars - 1))

    body_hi = np.maximum(opens, closes)
    body_lo = np.minimum(opens, closes)
    highs = body_hi * (1.0 + np.abs(rng.normal(0.0025, 0.003, size=n_bars)))
    lows = body_lo * (1.0 - np.abs(rng.normal(0.0025, 0.003, size=n_bars)))
    volumes = rng.uniform(14000.0, 46000.0, size=n_bars)

    raw_df = pd.DataFrame(
        {
            "timestamp": timestamps,
            "open": np.round(opens, 2),
            "high": np.round(highs, 2),
            "low": np.round(lows, 2),
            "close": np.round(closes, 2),
            "volume": np.round(volumes, 2),
        }
    )
    return normalize_utc_ohlcv(raw_df, symbol="2330.TW", timeframe=timeframe, source="offline_seed")


def load_offline_seed(
    symbol: str,
    timeframe: TimeframeLiteral,
    sample_csv_path: str | Path = "data/sample_ohlcv.csv",
) -> pd.DataFrame:
    """Load deterministic offline seed bars for (symbol, timeframe) from data/sample_ohlcv.csv."""
    path = Path(sample_csv_path)
    if not path.exists():
        raise DataFeedError(f"Offline seed file not found: {path}")

    df = pd.read_csv(path)
    df = df.rename(columns={c: str(c).strip().lower() for c in df.columns})
    target_sym = symbol.strip().casefold()
    sym_df = df.loc[df["symbol"].astype(str).str.strip().str.casefold() == target_sym].copy()
    if sym_df.empty:
        if target_sym == "2330.tw":
            return _build_deterministic_tw2330_seed(timeframe)
        raise DataFeedError(f"No offline seed data available for symbol={symbol!r}")

    exact_tf = sym_df.loc[sym_df["timeframe"].astype(str).str.strip().str.lower() == timeframe.lower()].copy()
    if not exact_tf.empty:
        norm = normalize_utc_ohlcv(exact_tf, symbol=symbol, timeframe=timeframe, source="offline_seed")
        if not norm.empty:
            return norm

    # Deterministic fallback resampling if 4h is requested on a 1h seed series (e.g., BTC-USDT)
    tf_1h = sym_df.loc[sym_df["timeframe"].astype(str).str.strip().str.lower() == "1h"].copy()
    if timeframe == "4h" and not tf_1h.empty:
        base_1h = normalize_utc_ohlcv(tf_1h, symbol=symbol, timeframe="1h", source="offline_seed")
        resampled = resample_1h_to_4h(base_1h)
        if not resampled.empty:
            return resampled

    # Or fallback to the ticker's available seed series relabeled to requested timeframe for offline resilience
    norm = normalize_utc_ohlcv(sym_df, symbol=symbol, timeframe=timeframe, source="offline_seed")
    if norm.empty:
        raise DataFeedError(f"Offline seed normalization failed for {symbol} ({timeframe})")
    return norm


class MarketDataService:
    """Orchestrate market OHLCV fetch, CSV upload, DuckDB cache upsert, and offline seed fallback."""

    def __init__(
        self,
        db: DuckDBStore,
        assets_config: AssetsConfig,
        sample_csv_path: str | Path = "data/sample_ohlcv.csv",
    ) -> None:
        self.db = db
        self.assets_config = assets_config
        self.sample_csv_path = Path(sample_csv_path)

    def _resolve_asset_meta(self, symbol: str) -> tuple[str, str]:
        sym_upper = symbol.strip().upper()
        for entry in self.assets_config.assets:
            if entry.symbol.strip().upper() == sym_upper:
                return entry.source, (entry.exchange or "binance")
        if is_crypto_pair_symbol(sym_upper):
            return "ccxt", "binance"
        return "yfinance", ""

    async def fetch_and_cache(
        self,
        symbol: str,
        timeframe: TimeframeLiteral = "1h",
        limit: int = MAX_CCXT_FETCH_LIMIT,
        lookback_days: int = MAX_LOOKBACK_DAYS,
        prefer_offline: bool = False,
    ) -> dict[str, Any]:
        """Fetch OHLCV from upstream (or fallback to DuckDB cache / offline seed) and persist in DuckDB."""
        canonical_sym = (
            normalize_ccxt_symbol(symbol)[0]
            if is_crypto_pair_symbol(symbol)
            else symbol.strip().upper()
        )
        source_type, exchange_id = self._resolve_asset_meta(canonical_sym)
        stale = False
        used_source = source_type
        fetch_error: str | None = None

        if prefer_offline:
            df = load_offline_seed(canonical_sym, timeframe, self.sample_csv_path)
            used_source = "offline_seed"
            rows_written = await asyncio.to_thread(self.db.upsert_ohlcv, df)
            cached = await asyncio.to_thread(self.db.query_ohlcv, canonical_sym, timeframe, limit)
            return {
                "symbol": canonical_sym,
                "timeframe": timeframe,
                "source": used_source,
                "stale": False,
                "rows_upserted": rows_written,
                "bars": cached,
            }

        try:
            if source_type == "ccxt":
                df = await fetch_ccxt_ohlcv(
                    canonical_sym,
                    timeframe=timeframe,
                    limit=limit,
                    exchange_id=exchange_id,
                )
                used_source = f"ccxt:{exchange_id}"
            else:
                df = await asyncio.to_thread(
                    fetch_yfinance_ohlcv,
                    canonical_sym,
                    timeframe,
                    lookback_days,
                )
                if not df.empty and "symbol" in df.columns:
                    resolved_sym = str(df["symbol"].iloc[-1]).strip().upper()
                    if resolved_sym and resolved_sym != canonical_sym:
                        canonical_sym = resolved_sym
                used_source = str(df["source"].iloc[-1]) if not df.empty else "yahoo_live"
            await asyncio.to_thread(self.db.delete_offline_seed_bars, canonical_sym, timeframe)
            rows_written = await asyncio.to_thread(self.db.upsert_ohlcv, df)
        except Exception as exc:
            logger.warning("Upstream OHLCV fetch failed for %s (%s): %s", canonical_sym, timeframe, exc)
            stale = True
            fetch_error = str(exc)
            cached = await asyncio.to_thread(self.db.query_ohlcv, canonical_sym, timeframe, limit)
            if not cached.empty:
                cached_sources = set(cached["source"].astype(str).unique()) if "source" in cached.columns else set()
                fallback_source = "offline_seed" if cached_sources == {"offline_seed"} else "duckdb_cache"
                return {
                    "symbol": canonical_sym,
                    "timeframe": timeframe,
                    "source": fallback_source,
                    "stale": True,
                    "rows_upserted": 0,
                    "bars": cached,
                    "fetch_error": fetch_error,
                }
            seed_df = await asyncio.to_thread(
                load_offline_seed,
                canonical_sym,
                timeframe,
                self.sample_csv_path,
            )
            rows_written = await asyncio.to_thread(self.db.upsert_ohlcv, seed_df)
            used_source = "offline_seed"

        cached = await asyncio.to_thread(self.db.query_ohlcv, canonical_sym, timeframe, limit)
        out: dict[str, Any] = {
            "symbol": canonical_sym,
            "timeframe": timeframe,
            "source": used_source,
            "stale": stale,
            "rows_upserted": rows_written,
            "bars": cached,
        }
        if fetch_error:
            out["fetch_error"] = fetch_error
        return out

    async def ingest_csv_upload(
        self,
        raw_bytes: bytes,
        symbol: str,
        timeframe: TimeframeLiteral,
    ) -> dict[str, Any]:
        """Validate, filter by (symbol, timeframe), normalize, and upsert uploaded CSV bytes into DuckDB."""
        canonical_sym = (
            normalize_ccxt_symbol(symbol)[0]
            if is_crypto_pair_symbol(symbol)
            else symbol.strip().upper()
        )
        df = await asyncio.to_thread(parse_csv_upload, raw_bytes, canonical_sym, timeframe)
        rows_written = await asyncio.to_thread(self.db.upsert_ohlcv, df)
        cached = await asyncio.to_thread(self.db.query_ohlcv, canonical_sym, timeframe, len(df))
        return {
            "symbol": canonical_sym,
            "timeframe": timeframe,
            "source": "csv_upload",
            "stale": False,
            "rows_upserted": rows_written,
            "bars": cached,
        }
