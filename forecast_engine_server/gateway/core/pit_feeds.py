"""Free open-source Point-in-Time market & fundamental data adapters.

Adapters:
- ``TokenBucketRateLimiter``: thread-safe token bucket with injectable clock/sleeper.
- ``FinMindAdapter``: Taiwan monthly revenue, institutional chips & financials via FinMind v4.
- ``TwseTpexAdapter``: Official TWSE OpenAPI / RWD fallback adapter (ROC calendar aware).
- ``YFinanceDailyAdapter``: Free daily OHLCV ingestion for TW (``.TW``) and US equities/ETFs.
- ``SecEdgarCompanyFactsAdapter``: US SEC EDGAR XBRL CompanyFacts with mandatory User-Agent
  header and strict ``filed`` date extraction (never uses period ``end`` as ``filed_at``).
- ``PointInTimeSyncService``: Unified ``seed`` (zero-network) and ``live`` PIT sync orchestrator.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Literal

import httpx
import pandas as pd

from gateway.core.pit_store import (
    DEFAULT_UNIVERSE_YAML,
    PIT_FINANCIALS_COLUMNS,
    PIT_OHLCV_COLUMNS,
    PIT_TW_CHIPS_COLUMNS,
    PIT_TW_MONTHLY_REVENUE_COLUMNS,
    PointInTimeStore,
    load_universe_core_yaml,
)

logger = logging.getLogger(__name__)

DEFAULT_FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
DEFAULT_TWSE_REV_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
DEFAULT_TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"
DEFAULT_SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
DEFAULT_SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"
DEFAULT_SEC_USER_AGENT = "QuantGlass-Research/1.0 (research@quantglass.local)"

_VALID_SEC_FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "20-F/A"}


class RateLimitExceededError(RuntimeError):
    """Raised when an upstream API rejects requests even after retries/backoff."""


class TokenBucketRateLimiter:
    """Thread-safe token-bucket rate limiter with injectable clock and sleeper for deterministic tests."""

    def __init__(
        self,
        rate_per_sec: float,
        capacity: float = 1.0,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be > 0")
        if capacity < 1.0:
            raise ValueError("capacity must be >= 1.0")
        self.rate_per_sec = float(rate_per_sec)
        self.capacity = float(capacity)
        self._tokens = float(capacity)
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or time.sleep
        self._last_refill = float(self._clock())
        self._lock = threading.Lock()

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0.0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_per_sec)
            self._last_refill = now

    def try_acquire(self, tokens: float = 1.0) -> bool:
        """Attempt to consume ``tokens`` without sleeping; returns True on success."""
        if tokens <= 0 or tokens > self.capacity:
            raise ValueError(f"tokens ({tokens}) must be in (0, capacity={self.capacity}]")
        with self._lock:
            now = float(self._clock())
            self._refill_locked(now)
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def acquire(self, tokens: float = 1.0) -> float:
        """Consume ``tokens``, sleeping as needed; returns total seconds waited."""
        if tokens <= 0 or tokens > self.capacity:
            raise ValueError(f"tokens ({tokens}) must be in (0, capacity={self.capacity}]")
        waited = 0.0
        while True:
            with self._lock:
                now = float(self._clock())
                self._refill_locked(now)
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return waited
                deficit = tokens - self._tokens
                sleep_sec = max(0.0, deficit / self.rate_per_sec)
            self._sleeper(sleep_sec)
            waited += sleep_sec


def _request_with_backoff(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    rate_limiter: TokenBucketRateLimiter | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    max_retries: int = 3,
    backoff_base: float = 0.5,
    sleeper: Callable[[float], None] = time.sleep,
) -> httpx.Response:
    """Execute an HTTP request guarded by a token-bucket rate limiter and 429/5xx backoff."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        if rate_limiter is not None:
            rate_limiter.acquire(1.0)
        try:
            resp = client.request(method, url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= max_retries:
                raise
            sleeper(backoff_base * (2**attempt))
            continue

        if resp.status_code in (429, 500, 502, 503, 504):
            if attempt >= max_retries:
                if resp.status_code == 429:
                    raise RateLimitExceededError(f"HTTP 429 rate limit exhausted for {url}")
                resp.raise_for_status()
            retry_after_raw = resp.headers.get("Retry-After")
            wait_sec = backoff_base * (2**attempt)
            if retry_after_raw:
                try:
                    wait_sec = max(wait_sec, float(retry_after_raw))
                except ValueError:
                    pass
            sleeper(wait_sec)
            continue

        resp.raise_for_status()
        return resp

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Request failed unexpectedly for {url}")


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, str):
        cleaned = val.replace(",", "").replace("%", "").strip()
        if not cleaned or cleaned in ("--", "-", "N/A", "null", "None"):
            return None
        val = cleaned
    try:
        out = float(val)
        return None if pd.isna(out) else out
    except (TypeError, ValueError):
        return None


def _tw_legal_revenue_announced_at(year: int, month: int) -> datetime:
    """Return conservative Taiwan statutory monthly revenue deadline (10th of next month, 12:00 UTC)."""
    if month == 12:
        ann_year, ann_month = year + 1, 1
    else:
        ann_year, ann_month = year, month + 1
    return datetime(ann_year, ann_month, 10, 12, 0, tzinfo=timezone.utc)


def _tw_statutory_financial_filed_at(year: int, quarter: int) -> datetime:
    """Return conservative Taiwan statutory financial filing deadline in UTC."""
    if quarter == 1:
        return datetime(year, 5, 15, 12, 0, tzinfo=timezone.utc)
    if quarter == 2:
        return datetime(year, 8, 14, 12, 0, tzinfo=timezone.utc)
    if quarter == 3:
        return datetime(year, 11, 14, 12, 0, tzinfo=timezone.utc)
    return datetime(year + 1, 3, 31, 12, 0, tzinfo=timezone.utc)


def _quarter_from_date(d: date) -> tuple[str, int, int]:
    q = (d.month - 1) // 3 + 1
    return f"{d.year}Q{q}", d.year, q


def parse_roc_ym(raw_ym: str) -> str:
    """Convert ROC year-month string (e.g. ``'114/05'`` or ``'11405'``) to ``'YYYY-MM'``."""
    s = str(raw_ym).strip()
    m = re.match(r"^(\d{2,3})[/-]?(\d{2})$", s)
    if not m:
        raise ValueError(f"Unrecognized ROC year-month format: {raw_ym!r}")
    roc_year = int(m.group(1))
    month = int(m.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"Invalid month in ROC year-month: {raw_ym!r}")
    return f"{roc_year + 1911:04d}-{month:02d}"


def parse_roc_date(raw_date: str) -> date:
    """Convert ROC date string (e.g. ``'114/05/12'`` or ``'1140512'``) to ``datetime.date``."""
    s = str(raw_date).strip()
    m = re.match(r"^(\d{2,3})[/-]?(\d{2})[/-]?(\d{2})$", s)
    if not m:
        raise ValueError(f"Unrecognized ROC date format: {raw_date!r}")
    return date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)))


class FinMindAdapter:
    """Free open-source Taiwan PIT market/fundamental adapter using FinMind API v4."""

    def __init__(
        self,
        token: str | None = None,
        base_url: str = DEFAULT_FINMIND_URL,
        rate_limiter: TokenBucketRateLimiter | None = None,
        client: httpx.Client | None = None,
        max_retries: int = 3,
        backoff_base: float = 0.5,
        sleeper: Callable[[float], None] = time.sleep,
        timeout: float = 15.0,
    ) -> None:
        self.token = token if token is not None else os.getenv("FINMIND_TOKEN")
        self.base_url = base_url
        # FinMind public free tier: conservative 300 req/hr default with small burst capacity
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(rate_per_sec=300.0 / 3600.0, capacity=5.0)
        self._external_client = client
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._sleeper = sleeper
        self.timeout = timeout

    @staticmethod
    def to_finmind_stock_id(symbol: str) -> str:
        s = symbol.strip().upper()
        return s[:-3] if s.endswith(".TW") else s

    @staticmethod
    def to_tw_symbol(stock_id: str, symbol: str | None = None) -> str:
        if symbol:
            return symbol.strip().upper()
        sid = stock_id.strip().upper()
        return sid if sid.endswith(".TW") else f"{sid}.TW"

    def _query_dataset(
        self,
        dataset: str,
        data_id: str,
        start_date: str,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "dataset": dataset,
            "data_id": data_id,
            "start_date": start_date,
        }
        if end_date:
            params["end_date"] = end_date
        if self.token:
            params["token"] = self.token

        def _do_req(c: httpx.Client) -> httpx.Response:
            return _request_with_backoff(
                c,
                "GET",
                self.base_url,
                rate_limiter=self.rate_limiter,
                params=params,
                max_retries=self.max_retries,
                backoff_base=self.backoff_base,
                sleeper=self._sleeper,
            )

        if self._external_client is not None:
            resp = _do_req(self._external_client)
        else:
            with httpx.Client(timeout=self.timeout) as client:
                resp = _do_req(client)

        payload = resp.json()
        if not isinstance(payload, dict):
            return []
        status = payload.get("status")
        if status not in (None, 200):
            msg = str(payload.get("msg", "FinMind error"))
            if status == 429 or "rate" in msg.lower():
                raise RateLimitExceededError(msg)
            raise RuntimeError(f"FinMind API error (status={status}): {msg}")
        data = payload.get("data")
        return list(data) if isinstance(data, list) else []

    def fetch_monthly_revenue(
        self,
        stock_id: str,
        start_date: str,
        end_date: str | None = None,
        symbol: str | None = None,
    ) -> pd.DataFrame:
        """Fetch Taiwan monthly revenue and enforce conservative Point-in-Time ``announced_at``."""
        sid = self.to_finmind_stock_id(stock_id)
        tw_sym = self.to_tw_symbol(sid, symbol)
        records = self._query_dataset("TaiwanStockMonthRevenue", sid, start_date, end_date)
        if not records:
            return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)

        parsed_rows: list[dict[str, Any]] = []
        for rec in records:
            rev = _safe_float(rec.get("revenue"))
            if rev is None:
                continue
            rev_year = rec.get("revenue_year")
            rev_month = rec.get("revenue_month")
            if rev_year is None or rev_month is None:
                continue
            y_int, m_int = int(rev_year), int(rev_month)
            period_ym = f"{y_int:04d}-{m_int:02d}"

            # FinMind's `date` field for monthly revenue is typically YYYY-MM-01 (next month).
            # Never treat the 1st-of-month placeholder as the announcement timestamp!
            legal_ann = _tw_legal_revenue_announced_at(y_int, m_int)
            explicit_ann = rec.get("announcement_date") or rec.get("announced_at")
            if explicit_ann:
                ts = pd.Timestamp(explicit_ann)
                if ts.tzinfo is None:
                    ts = ts.tz_localize("UTC")
                else:
                    ts = ts.tz_convert("UTC")
                announced_at = ts.to_pydatetime()
            else:
                raw_date_str = str(rec.get("date", "")).strip()
                announced_at = legal_ann
                if raw_date_str:
                    try:
                        d_val = date.fromisoformat(raw_date_str[:10])
                        # Only trust raw_date if it is strictly after the 1st-of-month placeholder
                        # and not earlier than the statutory 10th-of-month release.
                        if d_val.day > 1:
                            cand = datetime(d_val.year, d_val.month, d_val.day, 12, 0, tzinfo=timezone.utc)
                            if cand >= legal_ann:
                                announced_at = cand
                    except ValueError:
                        pass

            parsed_rows.append(
                {
                    "symbol": tw_sym,
                    "period_ym": period_ym,
                    "revenue": float(rev),
                    "mom_pct": _safe_float(rec.get("revenue_month_growth_rate") or rec.get("mom_pct")),
                    "yoy_pct": _safe_float(rec.get("revenue_year_growth_rate") or rec.get("yoy_pct")),
                    "announced_at": announced_at,
                    "source": "finmind",
                }
            )

        if not parsed_rows:
            return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)

        df = pd.DataFrame(parsed_rows).sort_values("period_ym").reset_index(drop=True)
        # Compute causal MoM / YoY when API omits precomputed growth rates
        rev_by_ym = dict(zip(df["period_ym"], df["revenue"]))
        for idx, row in df.iterrows():
            ym = row["period_ym"]
            y, m = int(ym[:4]), int(ym[5:7])
            prev_ym = f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"
            yoy_ym = f"{y - 1:04d}-{m:02d}"
            if pd.isna(row["mom_pct"]) and prev_ym in rev_by_ym and rev_by_ym[prev_ym] > 0:
                df.at[idx, "mom_pct"] = ((row["revenue"] / rev_by_ym[prev_ym]) - 1.0) * 100.0
            if pd.isna(row["yoy_pct"]) and yoy_ym in rev_by_ym and rev_by_ym[yoy_ym] > 0:
                df.at[idx, "yoy_pct"] = ((row["revenue"] / rev_by_ym[yoy_ym]) - 1.0) * 100.0
        return df[PIT_TW_MONTHLY_REVENUE_COLUMNS]

    def fetch_institutional_investors(
        self,
        stock_id: str,
        start_date: str,
        end_date: str | None = None,
        symbol: str | None = None,
    ) -> pd.DataFrame:
        """Fetch Taiwan 3-institutional net buy/sell + margin/short balances with post-market ``available_at``."""
        sid = self.to_finmind_stock_id(stock_id)
        tw_sym = self.to_tw_symbol(sid, symbol)
        inst_records = self._query_dataset("TaiwanStockInstitutionalInvestorsBuySell", sid, start_date, end_date)
        margin_records = self._query_dataset("TaiwanStockMarginPurchaseShortSale", sid, start_date, end_date)

        by_date: dict[date, dict[str, Any]] = {}
        for rec in inst_records:
            raw_d = str(rec.get("date", "")).strip()
            if not raw_d:
                continue
            td = date.fromisoformat(raw_d[:10])
            bucket = by_date.setdefault(
                td,
                {
                    "symbol": tw_sym,
                    "trade_date": td,
                    "foreign_net": 0.0,
                    "trust_net": 0.0,
                    "dealer_net": 0.0,
                    "margin_balance": None,
                    "short_balance": None,
                    "available_at": datetime(td.year, td.month, td.day, 8, 0, tzinfo=timezone.utc),
                    "source": "finmind",
                },
            )
            buy = _safe_float(rec.get("buy")) or 0.0
            sell = _safe_float(rec.get("sell")) or 0.0
            net = buy - sell
            name = str(rec.get("name", "")).strip()
            if name in ("Foreign_Investor", "Foreign_Dealer_Self"):
                bucket["foreign_net"] += net
            elif name == "Investment_Trust":
                bucket["trust_net"] += net
            elif name in ("Dealer_self", "Dealer_Hedging", "Dealer"):
                bucket["dealer_net"] += net

        for rec in margin_records:
            raw_d = str(rec.get("date", "")).strip()
            if not raw_d:
                continue
            td = date.fromisoformat(raw_d[:10])
            bucket = by_date.setdefault(
                td,
                {
                    "symbol": tw_sym,
                    "trade_date": td,
                    "foreign_net": 0.0,
                    "trust_net": 0.0,
                    "dealer_net": 0.0,
                    "margin_balance": None,
                    "short_balance": None,
                    "available_at": datetime(td.year, td.month, td.day, 8, 0, tzinfo=timezone.utc),
                    "source": "finmind",
                },
            )
            m_bal = _safe_float(rec.get("MarginPurchaseTodayBalance"))
            s_bal = _safe_float(rec.get("ShortSaleTodayBalance"))
            if m_bal is not None:
                bucket["margin_balance"] = m_bal
            if s_bal is not None:
                bucket["short_balance"] = s_bal

        if not by_date:
            return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)
        df = pd.DataFrame([by_date[d] for d in sorted(by_date.keys())])
        return df[PIT_TW_CHIPS_COLUMNS]

    def fetch_financial_statements(
        self,
        stock_id: str,
        start_date: str,
        end_date: str | None = None,
        symbol: str | None = None,
    ) -> pd.DataFrame:
        """Fetch quarterly TW fundamentals from FinMind with statutory filing-lag ``filed_at``."""
        sid = self.to_finmind_stock_id(stock_id)
        tw_sym = self.to_tw_symbol(sid, symbol)
        fin_records = self._query_dataset("TaiwanStockFinancialStatements", sid, start_date, end_date)
        per_records = self._query_dataset("TaiwanStockPER", sid, start_date, end_date)

        # Group statement line items by period end date
        by_period: dict[date, dict[str, Any]] = {}
        for rec in fin_records:
            raw_d = str(rec.get("date", "")).strip()
            if not raw_d:
                continue
            q_end = date.fromisoformat(raw_d[:10])
            t_name = str(rec.get("type", "")).strip()
            val = _safe_float(rec.get("value"))
            if val is None or not t_name:
                continue
            bucket = by_period.setdefault(q_end, {"_explicit_filed": rec.get("filed_at") or rec.get("announcement_date")})
            bucket[t_name] = val

        rows: list[dict[str, Any]] = []
        for q_end, items in sorted(by_period.items()):
            fp, yr, qtr = _quarter_from_date(q_end)
            filed_at = _tw_statutory_financial_filed_at(yr, qtr)
            if items.get("_explicit_filed"):
                ts = pd.Timestamp(items["_explicit_filed"])
                ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
                if ts.to_pydatetime() > filed_at:
                    filed_at = ts.to_pydatetime()

            eps = items.get("EPS") or items.get("eps")
            rev = items.get("Revenue") or items.get("revenue")
            net_inc = items.get("IncomeAfterTaxes") or items.get("NetIncome") or items.get("net_income")
            gp = items.get("GrossProfit") or items.get("gross_profit")
            roe = items.get("ROE") or items.get("roe")
            debt = items.get("DebtRatio") or items.get("debt_ratio")

            extracted: dict[str, float | None] = {
                "eps": eps,
                "revenue": rev,
                "net_income": net_inc,
                "gross_margin": (gp / rev) if (gp is not None and rev is not None and rev > 0) else items.get("GrossMargin"),
                "roe": roe,
                "debt_ratio": debt,
            }
            for m_name, m_val in extracted.items():
                if m_val is None:
                    continue
                rows.append(
                    {
                        "symbol": tw_sym,
                        "market": "TW",
                        "fiscal_period": fp,
                        "metric_name": m_name,
                        "metric_value": float(m_val),
                        "filed_at": filed_at,
                        "source": "finmind",
                    }
                )

        # Daily valuation snapshots from TaiwanStockPER (available post-market on trade_date)
        for rec in per_records:
            raw_d = str(rec.get("date", "")).strip()
            if not raw_d:
                continue
            td = date.fromisoformat(raw_d[:10])
            filed_at = datetime(td.year, td.month, td.day, 8, 0, tzinfo=timezone.utc)
            for src_key, m_name in (("PER", "pe_ratio"), ("PBR", "pb_ratio")):
                v = _safe_float(rec.get(src_key))
                if v is not None and v > 0:
                    rows.append(
                        {
                            "symbol": tw_sym,
                            "market": "TW",
                            "fiscal_period": td.isoformat(),
                            "metric_name": m_name,
                            "metric_value": float(v),
                            "filed_at": filed_at,
                            "source": "finmind",
                        }
                    )

        if not rows:
            return pd.DataFrame(columns=PIT_FINANCIALS_COLUMNS)
        return pd.DataFrame(rows)[PIT_FINANCIALS_COLUMNS]


class TwseTpexAdapter:
    """Official TWSE / TPEx OpenAPI adapter (no API token required)."""

    def __init__(
        self,
        rev_url: str = DEFAULT_TWSE_REV_URL,
        t86_url: str = DEFAULT_TWSE_T86_URL,
        rate_limiter: TokenBucketRateLimiter | None = None,
        client: httpx.Client | None = None,
        max_retries: int = 2,
        sleeper: Callable[[float], None] = time.sleep,
        timeout: float = 15.0,
    ) -> None:
        self.rev_url = rev_url
        self.t86_url = t86_url
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(rate_per_sec=1.0, capacity=2.0)
        self._external_client = client
        self.max_retries = max_retries
        self._sleeper = sleeper
        self.timeout = timeout
        self._headers = {
            "User-Agent": "QuantGlass-Research/1.0 (research@quantglass.local)",
            "Accept": "application/json",
        }

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        def _do(c: httpx.Client) -> httpx.Response:
            return _request_with_backoff(
                c,
                "GET",
                url,
                rate_limiter=self.rate_limiter,
                params=params,
                headers=self._headers,
                max_retries=self.max_retries,
                sleeper=self._sleeper,
            )

        if self._external_client is not None:
            return _do(self._external_client).json()
        with httpx.Client(timeout=self.timeout) as client:
            return _do(client).json()

    def fetch_monthly_revenue(self, target_symbols: set[str] | None = None) -> pd.DataFrame:
        """Fetch latest TWSE OpenAPI monthly revenue summary with strict 10th-of-month PIT timestamp."""
        payload = self._get_json(self.rev_url)
        if not isinstance(payload, list):
            return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)

        rows: list[dict[str, Any]] = []
        for item in payload:
            code = str(item.get("公司代號", "")).strip()
            if not code:
                continue
            sym = f"{code}.TW"
            if target_symbols and sym not in target_symbols:
                continue
            raw_ym = str(item.get("資料年月", "")).strip()
            if not raw_ym:
                continue
            period_ym = parse_roc_ym(raw_ym)
            yr, mo = int(period_ym[:4]), int(period_ym[5:7])
            announced_at = _tw_legal_revenue_announced_at(yr, mo)
            # If report export date (出表日期) is later, conservatively use max
            raw_export = str(item.get("出表日期", "")).strip()
            if raw_export:
                try:
                    exp_d = parse_roc_date(raw_export)
                    cand = datetime(exp_d.year, exp_d.month, exp_d.day, 12, 0, tzinfo=timezone.utc)
                    if cand > announced_at:
                        announced_at = cand
                except ValueError:
                    pass

            # TWSE OpenAPI reports revenue in thousand TWD
            rev_k = _safe_float(item.get("營業收入-當月營收"))
            if rev_k is None:
                continue
            mom = _safe_float(item.get("營業收入-上月比較增減(%)"))
            yoy = _safe_float(item.get("營業收入-去年同月增減(%)"))
            rows.append(
                {
                    "symbol": sym,
                    "period_ym": period_ym,
                    "revenue": float(rev_k) * 1000.0,
                    "mom_pct": mom,
                    "yoy_pct": yoy,
                    "announced_at": announced_at,
                    "source": "twse_openapi",
                }
            )
        if not rows:
            return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)
        return pd.DataFrame(rows)[PIT_TW_MONTHLY_REVENUE_COLUMNS]

    def fetch_daily_chips(self, trade_date_str: str, target_symbols: set[str] | None = None) -> pd.DataFrame:
        """Fetch TWSE T86 3-institutional buy/sell summary for a single trade_date (``YYYY-MM-DD``)."""
        td = date.fromisoformat(trade_date_str)
        payload = self._get_json(
            self.t86_url,
            params={"response": "json", "date": td.strftime("%Y%m%d"), "selectType": "ALLBUT0999"},
        )
        if not isinstance(payload, dict) or payload.get("stat") != "OK":
            return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)
        fields = payload.get("fields") or []
        data_rows = payload.get("data") or []
        if not fields or not data_rows:
            return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)

        col_idx = {str(name).strip(): idx for idx, name in enumerate(fields)}
        code_i = col_idx.get("證券代號", 0)
        foreign_i = col_idx.get("外陸資買賣超股數(不含外資自營商)")
        trust_i = col_idx.get("投信買賣超股數")
        dealer_i = col_idx.get("自營商買賣超股數")

        available_at = datetime(td.year, td.month, td.day, 8, 0, tzinfo=timezone.utc)
        out_rows: list[dict[str, Any]] = []
        for row in data_rows:
            if len(row) <= code_i:
                continue
            code = str(row[code_i]).strip()
            if not code:
                continue
            sym = f"{code}.TW"
            if target_symbols and sym not in target_symbols:
                continue
            f_net = _safe_float(row[foreign_i]) if foreign_i is not None and foreign_i < len(row) else 0.0
            t_net = _safe_float(row[trust_i]) if trust_i is not None and trust_i < len(row) else 0.0
            d_net = _safe_float(row[dealer_i]) if dealer_i is not None and dealer_i < len(row) else 0.0
            out_rows.append(
                {
                    "symbol": sym,
                    "trade_date": td,
                    "foreign_net": float(f_net or 0.0),
                    "trust_net": float(t_net or 0.0),
                    "dealer_net": float(d_net or 0.0),
                    "margin_balance": None,
                    "short_balance": None,
                    "available_at": available_at,
                    "source": "twse_t86",
                }
            )
        if not out_rows:
            return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)
        return pd.DataFrame(out_rows)[PIT_TW_CHIPS_COLUMNS]


class YFinanceDailyAdapter:
    """Daily OHLCV ingestion adapter using ``yfinance`` with strict price/geometry normalization."""

    def __init__(
        self,
        downloader: Callable[[str, str, str], pd.DataFrame] | None = None,
    ) -> None:
        self._downloader = downloader

    def _default_download(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        import yfinance as yf

        end_plus = (date.fromisoformat(end_date) + timedelta(days=1)).isoformat()
        df = yf.download(
            tickers=symbol,
            start=start_date,
            end=end_plus,
            interval="1d",
            auto_adjust=False,
            progress=False,
            threads=False,
        )
        return df if isinstance(df, pd.DataFrame) else pd.DataFrame()

    def fetch_daily_ohlcv(
        self,
        symbol: str,
        market: Literal["TW", "US"],
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        """Fetch and normalize daily OHLCV bars into ``PIT_OHLCV_COLUMNS``."""
        raw = (
            self._downloader(symbol, start_date, end_date)
            if self._downloader is not None
            else self._default_download(symbol, start_date, end_date)
        )
        if raw is None or raw.empty:
            return pd.DataFrame(columns=PIT_OHLCV_COLUMNS)

        df = raw.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns={c: str(c).strip().lower().replace(" ", "_") for c in df.columns})
        if "date" in df.columns:
            raw_dates = df["date"]
        elif "trade_date" in df.columns:
            raw_dates = df["trade_date"]
        else:
            raw_dates = pd.Series(df.index, index=df.index)

        df["trade_date"] = pd.to_datetime(raw_dates, errors="coerce", utc=True).dt.date
        if "adj_close" not in df.columns and "adjclose" in df.columns:
            df["adj_close"] = df["adjclose"]
        if "adj_close" not in df.columns and "close" in df.columns:
            df["adj_close"] = df["close"]

        for col in ("open", "high", "low", "close", "adj_close", "volume"):
            if col not in df.columns:
                raise ValueError(f"Missing OHLCV column {col!r} for {symbol}")
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")

        df = df.dropna(subset=["trade_date", "open", "high", "low", "close", "adj_close", "volume"])
        df = df[(df["close"] > 0) & (df["open"] > 0) & (df["low"] > 0) & (df["volume"] >= 0)].copy()
        if df.empty:
            return pd.DataFrame(columns=PIT_OHLCV_COLUMNS)

        df["high"] = df[["high", "open", "close"]].max(axis=1)
        df["low"] = df[["low", "open", "close"]].min(axis=1)
        df["symbol"] = symbol.strip().upper()
        df["market"] = market
        df["source"] = "yfinance"
        df = df.drop_duplicates(subset=["symbol", "trade_date"], keep="last").sort_values("trade_date")
        return df[PIT_OHLCV_COLUMNS].reset_index(drop=True)


class SecEdgarCompanyFactsAdapter:
    """US SEC EDGAR XBRL CompanyFacts adapter with mandatory User-Agent & strict ``filed`` date."""

    _TAG_MAP: dict[str, tuple[str, ...]] = {
        "eps": ("EarningsPerShareDiluted", "EarningsPerShareBasic"),
        "revenue": (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
        ),
        "net_income": ("NetIncomeLoss",),
        "gross_profit": ("GrossProfit",),
        "equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        "liabilities": ("Liabilities",),
        "assets": ("Assets",),
    }

    def __init__(
        self,
        user_agent: str = DEFAULT_SEC_USER_AGENT,
        rate_limiter: TokenBucketRateLimiter | None = None,
        client: httpx.Client | None = None,
        tickers_url: str = DEFAULT_SEC_TICKERS_URL,
        facts_url_template: str = DEFAULT_SEC_FACTS_URL,
        max_retries: int = 3,
        sleeper: Callable[[float], None] = time.sleep,
        timeout: float = 20.0,
    ) -> None:
        self.user_agent = self._validate_user_agent(user_agent)
        # SEC EDGAR fair access guideline: <= 10 requests/second
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(rate_per_sec=8.0, capacity=8.0)
        self._external_client = client
        self.tickers_url = tickers_url
        self.facts_url_template = facts_url_template
        self.max_retries = max_retries
        self._sleeper = sleeper
        self.timeout = timeout
        self._cik_cache: dict[str, str] = {}

    @staticmethod
    def _validate_user_agent(user_agent: str) -> str:
        ua = str(user_agent or "").strip()
        if not ua or "@" not in ua or "mozilla" in ua.lower() or "python-httpx" in ua.lower():
            raise ValueError(
                "SEC EDGAR requires a descriptive User-Agent with contact email, "
                "e.g. 'QuantGlass-Research/1.0 (research@quantglass.local)'"
            )
        return ua

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }

    def _get_json(self, url: str) -> dict[str, Any]:
        def _do(c: httpx.Client) -> httpx.Response:
            return _request_with_backoff(
                c,
                "GET",
                url,
                rate_limiter=self.rate_limiter,
                headers=self._headers(),
                max_retries=self.max_retries,
                sleeper=self._sleeper,
            )

        if self._external_client is not None:
            return dict(_do(self._external_client).json())
        with httpx.Client(timeout=self.timeout) as client:
            return dict(_do(client).json())

    def resolve_cik(self, symbol: str) -> str:
        """Resolve US equity ticker (e.g. ``'AAPL'`` or ``'BRK-B'``) to 10-digit zero-padded CIK."""
        norm = symbol.strip().upper()
        if norm in self._cik_cache:
            return self._cik_cache[norm]

        payload = self._get_json(self.tickers_url)
        for item in payload.values():
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker", "")).strip().upper()
            cik_num = item.get("cik_str")
            if ticker and cik_num is not None:
                cik10 = f"{int(cik_num):010d}"
                self._cik_cache[ticker] = cik10
                self._cik_cache[ticker.replace(".", "-")] = cik10
                self._cik_cache[ticker.replace("-", ".")] = cik10

        if norm not in self._cik_cache:
            raise KeyError(f"CIK not found in SEC company_tickers.json for symbol {symbol!r}")
        return self._cik_cache[norm]

    @staticmethod
    def _normalize_fiscal_period(item: dict[str, Any], end_date: date) -> str:
        fy = item.get("fy")
        fp = str(item.get("fp", "")).strip().upper()
        if fy is not None and fp in ("Q1", "Q2", "Q3", "Q4", "FY"):
            return f"{int(fy)}{fp}"
        q = (end_date.month - 1) // 3 + 1
        return f"{end_date.year}Q{q}"

    def fetch_company_facts(self, symbol: str, cik: str | None = None) -> pd.DataFrame:
        """Fetch SEC EDGAR XBRL CompanyFacts and strictly extract ``filed`` date as ``filed_at``."""
        norm_sym = symbol.strip().upper()
        cik10 = f"{int(cik):010d}" if cik is not None else self.resolve_cik(norm_sym)
        url = self.facts_url_template.format(cik10=cik10)
        payload = self._get_json(url)
        us_gaap = ((payload.get("facts") or {}).get("us-gaap")) or {}
        if not isinstance(us_gaap, dict):
            return pd.DataFrame(columns=PIT_FINANCIALS_COLUMNS)

        # Extract raw facts keyed by (fiscal_period, filed_at, canonical_key)
        extracted_by_fp_filed: dict[tuple[str, datetime], dict[str, float]] = {}
        rows: list[dict[str, Any]] = []

        for canonical_key, tags in self._TAG_MAP.items():
            seen_fp_filed: set[tuple[str, datetime]] = set()
            for tag in tags:
                tag_node = us_gaap.get(tag)
                if not isinstance(tag_node, dict):
                    continue
                units = tag_node.get("units") or {}
                for unit_name, items in units.items():
                    if canonical_key == "eps" and "shares" not in unit_name.lower():
                        continue
                    if canonical_key != "eps" and "usd" not in unit_name.lower():
                        continue
                    for item in items or []:
                        form = str(item.get("form", "")).strip().upper()
                        if form not in _VALID_SEC_FORMS:
                            continue
                        raw_filed = str(item.get("filed", "")).strip()
                        raw_end = str(item.get("end", "")).strip()
                        val = _safe_float(item.get("val"))
                        if not raw_filed or not raw_end or val is None:
                            continue
                        try:
                            filed_d = date.fromisoformat(raw_filed[:10])
                            end_d = date.fromisoformat(raw_end[:10])
                        except ValueError:
                            continue
                        # Strict anti-lookahead sanity: filed date cannot precede period end date
                        if filed_d < end_d:
                            continue

                        fp = self._normalize_fiscal_period(item, end_d)
                        filed_at = datetime(filed_d.year, filed_d.month, filed_d.day, 21, 0, tzinfo=timezone.utc)
                        key = (fp, filed_at)
                        if key in seen_fp_filed:
                            continue
                        seen_fp_filed.add(key)

                        bucket = extracted_by_fp_filed.setdefault(key, {})
                        bucket[canonical_key] = float(val)

                        if canonical_key in ("eps", "revenue", "net_income"):
                            rows.append(
                                {
                                    "symbol": norm_sym,
                                    "market": "US",
                                    "fiscal_period": fp,
                                    "metric_name": canonical_key,
                                    "metric_value": float(val),
                                    "filed_at": filed_at,
                                    "source": "sec_edgar",
                                }
                            )

        # Compute derived ratios only when components share (fiscal_period, filed_at) or use max(filed_at)
        by_fp_latest: dict[str, dict[str, tuple[float, datetime]]] = {}
        for (fp, filed_at), metrics in sorted(extracted_by_fp_filed.items()):
            fp_map = by_fp_latest.setdefault(fp, {})
            for m_key, m_val in metrics.items():
                fp_map[m_key] = (m_val, filed_at)

            # Prefer same-filing components when available
            if "gross_profit" in metrics and "revenue" in metrics and metrics["revenue"] > 0:
                rows.append(
                    {
                        "symbol": norm_sym,
                        "market": "US",
                        "fiscal_period": fp,
                        "metric_name": "gross_margin",
                        "metric_value": round(metrics["gross_profit"] / metrics["revenue"], 6),
                        "filed_at": filed_at,
                        "source": "sec_edgar",
                    }
                )
            if "net_income" in metrics and "equity" in metrics and metrics["equity"] > 0:
                rows.append(
                    {
                        "symbol": norm_sym,
                        "market": "US",
                        "fiscal_period": fp,
                        "metric_name": "roe",
                        "metric_value": round(metrics["net_income"] / metrics["equity"], 6),
                        "filed_at": filed_at,
                        "source": "sec_edgar",
                    }
                )
            if "liabilities" in metrics and "assets" in metrics and metrics["assets"] > 0:
                rows.append(
                    {
                        "symbol": norm_sym,
                        "market": "US",
                        "fiscal_period": fp,
                        "metric_name": "debt_ratio",
                        "metric_value": round(metrics["liabilities"] / metrics["assets"], 6),
                        "filed_at": filed_at,
                        "source": "sec_edgar",
                    }
                )

        if not rows:
            return pd.DataFrame(columns=PIT_FINANCIALS_COLUMNS)
        df = pd.DataFrame(rows).drop_duplicates(
            subset=["symbol", "fiscal_period", "metric_name", "filed_at"], keep="last"
        )
        return df[PIT_FINANCIALS_COLUMNS].sort_values(["filed_at", "fiscal_period", "metric_name"]).reset_index(drop=True)


class PointInTimeSyncService:
    """Unified Point-in-Time ingestion orchestrator supporting offline ``seed`` and ``live`` adapters."""

    def __init__(
        self,
        store: PointInTimeStore,
        universe_path: str | Path = DEFAULT_UNIVERSE_YAML,
        finmind: FinMindAdapter | None = None,
        twse: TwseTpexAdapter | None = None,
        yfinance_adapter: YFinanceDailyAdapter | None = None,
        sec_edgar: SecEdgarCompanyFactsAdapter | None = None,
    ) -> None:
        self.store = store
        self.universe_path = Path(universe_path)
        self.finmind = finmind or FinMindAdapter()
        self.twse = twse or TwseTpexAdapter()
        self.yfinance_adapter = yfinance_adapter or YFinanceDailyAdapter()
        self.sec_edgar = sec_edgar or SecEdgarCompanyFactsAdapter()

    def sync(
        self,
        mode: Literal["seed", "live"] = "seed",
        market: Literal["TW", "US", "ALL"] = "ALL",
        symbols: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        n_tw: int = 12,
        n_us: int = 8,
        n_days: int = 320,
    ) -> dict[str, Any]:
        """Synchronize Point-in-Time universe, OHLCV, TW revenue/chips, and fundamentals."""
        if mode == "seed":
            summary = self.store.seed_synthetic_pit_dataset(
                n_tw=n_tw,
                n_us=n_us,
                n_days=n_days,
                yaml_path=self.universe_path,
            )
            return {"mode": "seed", "market": market, "errors": [], **summary}

        if mode != "live":
            raise ValueError(f"Unsupported sync mode: {mode!r}")

        parsed = load_universe_core_yaml(self.universe_path, include_benchmarks=True)
        self.store.load_universe_from_yaml(self.universe_path, include_benchmarks=True)

        norm_market = market.strip().upper()
        entries = parsed["all_entries"]
        if norm_market in ("TW", "US"):
            entries = [e for e in entries if str(e["market"]).upper() == norm_market]
        if symbols:
            target_set = {s.strip().upper() for s in symbols if s.strip()}
            entries = [e for e in entries if str(e["symbol"]).strip().upper() in target_set]

        end_d = end_date or date.today().isoformat()
        start_d = start_date or (date.fromisoformat(end_d) - timedelta(days=365)).isoformat()

        counts = {"ohlcv": 0, "tw_monthly_revenue": 0, "tw_chips": 0, "financials": 0}
        errors: list[dict[str, str]] = []
        tw_equity_entries = [
            e for e in entries if str(e["market"]).upper() == "TW" and "BENCHMARK" not in str(e["index_group"]).upper()
        ]
        us_equity_entries = [
            e for e in entries if str(e["market"]).upper() == "US" and "BENCHMARK" not in str(e["index_group"]).upper()
        ]

        for entry in entries:
            sym = str(entry["symbol"]).strip().upper()
            mkt = str(entry["market"]).strip().upper()
            try:
                ohlcv_df = self.yfinance_adapter.fetch_daily_ohlcv(sym, mkt, start_d, end_d)  # type: ignore[arg-type]
                if not ohlcv_df.empty:
                    counts["ohlcv"] += self.store.upsert_ohlcv_daily(ohlcv_df)
            except Exception as exc:
                logger.warning("OHLCV sync failed for %s: %s", sym, exc)
                errors.append({"symbol": sym, "stage": "ohlcv", "error": str(exc)})

        twse_rev_fallback_needed = False
        for entry in tw_equity_entries:
            sym = str(entry["symbol"]).strip().upper()
            fid = str(entry.get("finmind_id") or FinMindAdapter.to_finmind_stock_id(sym))
            try:
                rev_df = self.finmind.fetch_monthly_revenue(fid, start_d, end_d, symbol=sym)
                if not rev_df.empty:
                    counts["tw_monthly_revenue"] += self.store.upsert_tw_monthly_revenue(rev_df)
            except Exception as exc:
                twse_rev_fallback_needed = True
                errors.append({"symbol": sym, "stage": "finmind_revenue", "error": str(exc)})

            try:
                chips_df = self.finmind.fetch_institutional_investors(fid, start_d, end_d, symbol=sym)
                if not chips_df.empty:
                    counts["tw_chips"] += self.store.upsert_tw_chips(chips_df)
            except Exception as exc:
                errors.append({"symbol": sym, "stage": "finmind_chips", "error": str(exc)})

            try:
                fin_df = self.finmind.fetch_financial_statements(fid, start_d, end_d, symbol=sym)
                if not fin_df.empty:
                    counts["financials"] += self.store.upsert_financials(fin_df)
            except Exception as exc:
                errors.append({"symbol": sym, "stage": "finmind_financials", "error": str(exc)})

        if twse_rev_fallback_needed and tw_equity_entries:
            try:
                tw_syms = {str(e["symbol"]).strip().upper() for e in tw_equity_entries}
                twse_rev = self.twse.fetch_monthly_revenue(target_symbols=tw_syms)
                if not twse_rev.empty:
                    counts["tw_monthly_revenue"] += self.store.upsert_tw_monthly_revenue(twse_rev)
            except Exception as exc:
                errors.append({"symbol": "TWSE_OPENAPI", "stage": "twse_revenue_fallback", "error": str(exc)})

        for entry in us_equity_entries:
            sym = str(entry["symbol"]).strip().upper()
            try:
                sec_df = self.sec_edgar.fetch_company_facts(sym)
                if not sec_df.empty:
                    counts["financials"] += self.store.upsert_financials(sec_df)
            except Exception as exc:
                errors.append({"symbol": sym, "stage": "sec_edgar", "error": str(exc)})

        return {
            "mode": "live",
            "market": norm_market,
            "symbols_targeted": len(entries),
            "start_date": start_d,
            "end_date": end_d,
            "rows_upserted": counts,
            "errors": errors,
        }
