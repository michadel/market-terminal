"""Thread-safe Point-in-Time DuckDB analytical store for multi-market equity & factor backtesting.

All time-varying tables strictly enforce Point-in-Time availability timestamps
(``announced_at``, ``filed_at``, ``available_at``, ``trade_date``) so historical
snapshots never leak future fundamentals, monthly revenues, or institutional flows.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
import threading
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_UNIVERSE_YAML = REPO_ROOT / "configs" / "universe_core.yaml"

ALLOWED_MARKETS: tuple[str, ...] = ("TW", "US")
ALLOWED_FINANCIAL_METRICS: tuple[str, ...] = (
    "eps",
    "roe",
    "revenue",
    "net_income",
    "gross_margin",
    "debt_ratio",
    "pe_ratio",
    "pb_ratio",
)

PIT_UNIVERSE_COLUMNS: list[str] = [
    "symbol",
    "market",
    "name",
    "sector",
    "index_group",
    "is_active",
    "updated_at",
]

PIT_OHLCV_COLUMNS: list[str] = [
    "symbol",
    "market",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "adj_close",
    "volume",
    "source",
]

PIT_TW_MONTHLY_REVENUE_COLUMNS: list[str] = [
    "symbol",
    "period_ym",
    "revenue",
    "mom_pct",
    "yoy_pct",
    "announced_at",
    "source",
]

PIT_FINANCIALS_COLUMNS: list[str] = [
    "symbol",
    "market",
    "fiscal_period",
    "metric_name",
    "metric_value",
    "filed_at",
    "source",
]

PIT_TW_CHIPS_COLUMNS: list[str] = [
    "symbol",
    "trade_date",
    "foreign_net",
    "trust_net",
    "dealer_net",
    "margin_balance",
    "short_balance",
    "available_at",
    "source",
]

PIT_SNAPSHOT_COLUMNS: list[str] = [
    "as_of_date",
    "symbol",
    "market",
    "name",
    "sector",
    "index_group",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "adj_close",
    "volume",
    "rev_period_ym",
    "monthly_revenue",
    "rev_mom_pct",
    "rev_yoy_pct",
    "rev_announced_at",
    "eps",
    "roe",
    "revenue",
    "net_income",
    "gross_margin",
    "debt_ratio",
    "pe_ratio",
    "pb_ratio",
    "financials_filed_at",
    "chips_trade_date",
    "foreign_net",
    "trust_net",
    "dealer_net",
    "institutional_net",
    "margin_balance",
    "short_balance",
    "chips_available_at",
]

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_utc_timestamp(value: Any) -> datetime:
    """Parse an arbitrary date/datetime/ISO string into a UTC-aware datetime."""
    ts = pd.Timestamp(value)
    if pd.isna(ts):
        raise ValueError(f"Invalid timestamp value: {value!r}")
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    return ts.to_pydatetime()


def _parse_date(value: Any) -> date:
    """Parse a date-like value into a calendar date."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _DATE_ONLY_RE.match(value.strip()):
        return date.fromisoformat(value.strip())
    ts = pd.Timestamp(value)
    if pd.isna(ts):
        raise ValueError(f"Invalid date value: {value!r}")
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC")
    return ts.date()


def _parse_as_of_bounds(as_of_date: str | date | datetime | pd.Timestamp) -> tuple[date, datetime, str]:
    """Convert ``as_of_date`` into ``(as_of_d, as_of_ts_utc, canonical_label)``.

    Date-only strings (``YYYY-MM-DD``) represent end-of-day UTC
    (``23:59:59.999999+00:00``) so same-day EOD filings/announcements are included
    consistently with ``trade_date <= as_of_d``. Explicit timestamp strings retain
    sub-day precision.
    """
    if isinstance(as_of_date, str) and _DATE_ONLY_RE.match(as_of_date.strip()):
        d = date.fromisoformat(as_of_date.strip())
        ts = datetime(d.year, d.month, d.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
        return d, ts, d.isoformat()
    if isinstance(as_of_date, date) and not isinstance(as_of_date, datetime):
        d = as_of_date
        ts = datetime(d.year, d.month, d.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
        return d, ts, d.isoformat()
    ts = _parse_utc_timestamp(as_of_date)
    return ts.date(), ts, ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_dataframe(rows: list[dict[str, Any]] | pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    if isinstance(rows, pd.DataFrame):
        df = rows.copy()
    else:
        if not rows:
            return pd.DataFrame(columns=columns)
        df = pd.DataFrame(rows)
    missing = [col for col in columns if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns {missing}; expected {columns}")
    return df[columns].copy()


def load_universe_core_yaml(
    yaml_path: str | Path = DEFAULT_UNIVERSE_YAML,
    include_benchmarks: bool = True,
) -> dict[str, Any]:
    """Load and validate ``configs/universe_core.yaml`` into normalized records."""
    path = Path(yaml_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Universe YAML root must be a mapping: {path}")

    tw_entries = list(raw.get("tw_universe") or [])
    us_entries = list(raw.get("us_universe") or [])
    benchmarks_map = dict(raw.get("benchmarks") or {})
    bench_entries = [benchmarks_map[k] for k in sorted(benchmarks_map.keys()) if isinstance(benchmarks_map[k], dict)]

    all_entries = tw_entries + us_entries + (bench_entries if include_benchmarks else [])
    seen: set[str] = set()
    for entry in all_entries:
        sym = str(entry.get("symbol", "")).strip()
        if not sym:
            raise ValueError(f"Universe entry missing symbol: {entry!r}")
        if sym in seen:
            raise ValueError(f"Duplicate symbol in {path}: {sym!r}")
        seen.add(sym)
        mkt = str(entry.get("market", "")).strip().upper()
        if mkt not in ALLOWED_MARKETS:
            raise ValueError(f"Invalid market {mkt!r} for symbol {sym!r}")

    return {
        "version": str(raw.get("version", "1.0.0")),
        "tw_universe": tw_entries,
        "us_universe": us_entries,
        "benchmarks": bench_entries,
        "all_entries": all_entries,
    }


class PointInTimeStore:
    """Thread-safe DuckDB Point-in-Time store for TW/US multi-asset factor research."""

    def __init__(self, db_path: str | Path = "data/quantglass_pit.duckdb") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: duckdb.DuckDBPyConnection | None = duckdb.connect(self._db_path)
        self._conn.execute("SET TimeZone='UTC';")
        self._closed = False
        self._init_schema()

    def __enter__(self) -> PointInTimeStore:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Idempotently close the underlying DuckDB connection (critical on Windows)."""
        with self._lock:
            if not self._closed and self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None
                    self._closed = True

    def _ensure_open(self) -> duckdb.DuckDBPyConnection:
        if self._closed or self._conn is None:
            raise RuntimeError("PointInTimeStore connection is closed")
        return self._conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pit_universe (
                        symbol VARCHAR PRIMARY KEY,
                        market VARCHAR NOT NULL CHECK (market IN ('TW', 'US')),
                        name VARCHAR NOT NULL,
                        sector VARCHAR NOT NULL,
                        index_group VARCHAR NOT NULL,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        updated_at TIMESTAMPTZ NOT NULL
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pit_ohlcv_daily (
                        symbol VARCHAR NOT NULL,
                        market VARCHAR NOT NULL CHECK (market IN ('TW', 'US')),
                        trade_date DATE NOT NULL,
                        open DOUBLE NOT NULL,
                        high DOUBLE NOT NULL,
                        low DOUBLE NOT NULL,
                        close DOUBLE NOT NULL,
                        adj_close DOUBLE NOT NULL,
                        volume DOUBLE NOT NULL,
                        source VARCHAR NOT NULL,
                        PRIMARY KEY (symbol, trade_date)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pit_tw_monthly_revenue (
                        symbol VARCHAR NOT NULL,
                        period_ym VARCHAR NOT NULL,
                        revenue DOUBLE NOT NULL,
                        mom_pct DOUBLE,
                        yoy_pct DOUBLE,
                        announced_at TIMESTAMPTZ NOT NULL,
                        source VARCHAR NOT NULL,
                        PRIMARY KEY (symbol, period_ym, announced_at)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pit_financials (
                        symbol VARCHAR NOT NULL,
                        market VARCHAR NOT NULL CHECK (market IN ('TW', 'US')),
                        fiscal_period VARCHAR NOT NULL,
                        metric_name VARCHAR NOT NULL CHECK (
                            metric_name IN (
                                'eps', 'roe', 'revenue', 'net_income',
                                'gross_margin', 'debt_ratio', 'pe_ratio', 'pb_ratio'
                            )
                        ),
                        metric_value DOUBLE NOT NULL,
                        filed_at TIMESTAMPTZ NOT NULL,
                        source VARCHAR NOT NULL,
                        PRIMARY KEY (symbol, fiscal_period, metric_name, filed_at)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pit_tw_chips (
                        symbol VARCHAR NOT NULL,
                        trade_date DATE NOT NULL,
                        foreign_net DOUBLE NOT NULL,
                        trust_net DOUBLE NOT NULL,
                        dealer_net DOUBLE NOT NULL,
                        margin_balance DOUBLE,
                        short_balance DOUBLE,
                        available_at TIMESTAMPTZ NOT NULL,
                        source VARCHAR NOT NULL,
                        PRIMARY KEY (symbol, trade_date)
                    );
                    """
                )
            finally:
                cur.close()

    # ------------------------------------------------------------------
    # Upserts
    # ------------------------------------------------------------------

    def upsert_universe(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert universe entries into ``pit_universe``."""
        df = _to_dataframe(rows, PIT_UNIVERSE_COLUMNS)
        if df.empty:
            return 0
        df["symbol"] = df["symbol"].astype(str).str.strip()
        df["market"] = df["market"].astype(str).str.strip().str.upper()
        invalid_mkts = sorted(set(df["market"]) - set(ALLOWED_MARKETS))
        if invalid_mkts:
            raise ValueError(f"Invalid market values: {invalid_mkts}")
        df["is_active"] = df["is_active"].astype(bool)
        df["updated_at"] = pd.to_datetime(df["updated_at"], utc=True)
        df = df.drop_duplicates(subset=["symbol"], keep="last").sort_values("symbol").reset_index(drop=True)

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.register("incoming_pit_universe", df)
                cur.execute(
                    """
                    INSERT INTO pit_universe (
                        symbol, market, name, sector, index_group, is_active, updated_at
                    )
                    SELECT symbol, market, name, sector, index_group, is_active, updated_at
                    FROM incoming_pit_universe
                    ON CONFLICT (symbol) DO UPDATE SET
                        market = excluded.market,
                        name = excluded.name,
                        sector = excluded.sector,
                        index_group = excluded.index_group,
                        is_active = excluded.is_active,
                        updated_at = excluded.updated_at;
                    """
                )
            finally:
                cur.close()
        return len(df)

    def upsert_ohlcv_daily(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert daily OHLCV bars into ``pit_ohlcv_daily``."""
        df = _to_dataframe(rows, PIT_OHLCV_COLUMNS)
        if df.empty:
            return 0
        df["symbol"] = df["symbol"].astype(str).str.strip()
        df["market"] = df["market"].astype(str).str.strip().str.upper()
        df["trade_date"] = [_parse_date(v) for v in df["trade_date"]]
        for col in ("open", "high", "low", "close", "adj_close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="raise").astype("float64")
        df["source"] = df["source"].astype(str)
        df = (
            df.drop_duplicates(subset=["symbol", "trade_date"], keep="last")
            .sort_values(["symbol", "trade_date"])
            .reset_index(drop=True)
        )

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.register("incoming_pit_ohlcv", df)
                cur.execute(
                    """
                    INSERT INTO pit_ohlcv_daily (
                        symbol, market, trade_date, open, high, low, close, adj_close, volume, source
                    )
                    SELECT symbol, market, trade_date, open, high, low, close, adj_close, volume, source
                    FROM incoming_pit_ohlcv
                    ON CONFLICT (symbol, trade_date) DO UPDATE SET
                        market = excluded.market,
                        open = excluded.open,
                        high = excluded.high,
                        low = excluded.low,
                        close = excluded.close,
                        adj_close = excluded.adj_close,
                        volume = excluded.volume,
                        source = excluded.source;
                    """
                )
            finally:
                cur.close()
        return len(df)

    def upsert_tw_monthly_revenue(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert Point-in-Time TW monthly revenue announcements."""
        df = _to_dataframe(rows, PIT_TW_MONTHLY_REVENUE_COLUMNS)
        if df.empty:
            return 0
        df["symbol"] = df["symbol"].astype(str).str.strip()
        df["period_ym"] = df["period_ym"].astype(str).str.strip()
        df["revenue"] = pd.to_numeric(df["revenue"], errors="raise").astype("float64")
        df["mom_pct"] = pd.to_numeric(df["mom_pct"], errors="coerce").astype("float64")
        df["yoy_pct"] = pd.to_numeric(df["yoy_pct"], errors="coerce").astype("float64")
        df["announced_at"] = pd.to_datetime(df["announced_at"], utc=True)
        df["source"] = df["source"].astype(str)
        df = (
            df.drop_duplicates(subset=["symbol", "period_ym", "announced_at"], keep="last")
            .sort_values(["symbol", "announced_at", "period_ym"])
            .reset_index(drop=True)
        )

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.register("incoming_pit_tw_rev", df)
                cur.execute(
                    """
                    INSERT INTO pit_tw_monthly_revenue (
                        symbol, period_ym, revenue, mom_pct, yoy_pct, announced_at, source
                    )
                    SELECT symbol, period_ym, revenue, mom_pct, yoy_pct, announced_at, source
                    FROM incoming_pit_tw_rev
                    ON CONFLICT (symbol, period_ym, announced_at) DO UPDATE SET
                        revenue = excluded.revenue,
                        mom_pct = excluded.mom_pct,
                        yoy_pct = excluded.yoy_pct,
                        source = excluded.source;
                    """
                )
            finally:
                cur.close()
        return len(df)

    def upsert_financials(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert Point-in-Time quarterly/annual fundamental metrics."""
        df = _to_dataframe(rows, PIT_FINANCIALS_COLUMNS)
        if df.empty:
            return 0
        df["symbol"] = df["symbol"].astype(str).str.strip()
        df["market"] = df["market"].astype(str).str.strip().str.upper()
        df["fiscal_period"] = df["fiscal_period"].astype(str).str.strip()
        df["metric_name"] = df["metric_name"].astype(str).str.strip().str.lower()
        invalid_metrics = sorted(set(df["metric_name"]) - set(ALLOWED_FINANCIAL_METRICS))
        if invalid_metrics:
            raise ValueError(f"Unsupported metric_name values: {invalid_metrics}")
        df["metric_value"] = pd.to_numeric(df["metric_value"], errors="raise").astype("float64")
        df["filed_at"] = pd.to_datetime(df["filed_at"], utc=True)
        df["source"] = df["source"].astype(str)
        df = (
            df.drop_duplicates(subset=["symbol", "fiscal_period", "metric_name", "filed_at"], keep="last")
            .sort_values(["symbol", "filed_at", "fiscal_period", "metric_name"])
            .reset_index(drop=True)
        )

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.register("incoming_pit_financials", df)
                cur.execute(
                    """
                    INSERT INTO pit_financials (
                        symbol, market, fiscal_period, metric_name, metric_value, filed_at, source
                    )
                    SELECT symbol, market, fiscal_period, metric_name, metric_value, filed_at, source
                    FROM incoming_pit_financials
                    ON CONFLICT (symbol, fiscal_period, metric_name, filed_at) DO UPDATE SET
                        market = excluded.market,
                        metric_value = excluded.metric_value,
                        source = excluded.source;
                    """
                )
            finally:
                cur.close()
        return len(df)

    def upsert_tw_chips(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert Taiwan 3-institutional net-buy and margin/short chips."""
        df = _to_dataframe(rows, PIT_TW_CHIPS_COLUMNS)
        if df.empty:
            return 0
        df["symbol"] = df["symbol"].astype(str).str.strip()
        df["trade_date"] = [_parse_date(v) for v in df["trade_date"]]
        for col in ("foreign_net", "trust_net", "dealer_net"):
            df[col] = pd.to_numeric(df[col], errors="raise").astype("float64")
        for col in ("margin_balance", "short_balance"):
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
        df["available_at"] = pd.to_datetime(df["available_at"], utc=True)
        df["source"] = df["source"].astype(str)
        df = (
            df.drop_duplicates(subset=["symbol", "trade_date"], keep="last")
            .sort_values(["symbol", "trade_date"])
            .reset_index(drop=True)
        )

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                cur.register("incoming_pit_tw_chips", df)
                cur.execute(
                    """
                    INSERT INTO pit_tw_chips (
                        symbol, trade_date, foreign_net, trust_net, dealer_net,
                        margin_balance, short_balance, available_at, source
                    )
                    SELECT symbol, trade_date, foreign_net, trust_net, dealer_net,
                           margin_balance, short_balance, available_at, source
                    FROM incoming_pit_tw_chips
                    ON CONFLICT (symbol, trade_date) DO UPDATE SET
                        foreign_net = excluded.foreign_net,
                        trust_net = excluded.trust_net,
                        dealer_net = excluded.dealer_net,
                        margin_balance = excluded.margin_balance,
                        short_balance = excluded.short_balance,
                        available_at = excluded.available_at,
                        source = excluded.source;
                    """
                )
            finally:
                cur.close()
        return len(df)

    def load_universe_from_yaml(
        self,
        yaml_path: str | Path = DEFAULT_UNIVERSE_YAML,
        include_benchmarks: bool = True,
        updated_at: datetime | str | None = None,
    ) -> int:
        """Load universe symbols from YAML into ``pit_universe``."""
        parsed = load_universe_core_yaml(yaml_path, include_benchmarks=include_benchmarks)
        ts = _parse_utc_timestamp(updated_at) if updated_at is not None else datetime.now(timezone.utc)
        rows = [
            {
                "symbol": str(entry["symbol"]).strip(),
                "market": str(entry["market"]).strip().upper(),
                "name": str(entry["name"]),
                "sector": str(entry["sector"]),
                "index_group": str(entry["index_group"]),
                "is_active": bool(entry.get("is_active", True)),
                "updated_at": ts,
            }
            for entry in parsed["all_entries"]
        ]
        return self.upsert_universe(rows)

    # ------------------------------------------------------------------
    # Required Point-in-Time Query Methods
    # ------------------------------------------------------------------

    def get_universe(self, market: str | None = None) -> pd.DataFrame:
        """Return active and inactive symbols from ``pit_universe``."""
        norm_market: str | None = None
        if market is not None and str(market).strip():
            norm_market = str(market).strip().upper()
            if norm_market == "ALL":
                norm_market = None
            elif norm_market not in ALLOWED_MARKETS:
                raise ValueError(f"Unsupported market filter: {market!r}")

        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                if norm_market is None:
                    df = cur.execute(
                        """
                        SELECT symbol, market, name, sector, index_group, is_active, updated_at
                        FROM pit_universe
                        ORDER BY market ASC, index_group ASC, symbol ASC
                        """
                    ).df()
                else:
                    df = cur.execute(
                        """
                        SELECT symbol, market, name, sector, index_group, is_active, updated_at
                        FROM pit_universe
                        WHERE market = ?
                        ORDER BY market ASC, index_group ASC, symbol ASC
                        """,
                        [norm_market],
                    ).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_UNIVERSE_COLUMNS)
        df["updated_at"] = pd.to_datetime(df["updated_at"], utc=True)
        return df.reset_index(drop=True)

    def get_ohlcv_panel(self, symbols: list[str], start_date: str, end_date: str) -> pd.DataFrame:
        """Query daily OHLCV panel for ``symbols`` within ``[start_date, end_date]`` inclusive."""
        clean_symbols = sorted({str(s).strip() for s in symbols if str(s).strip()})
        if not clean_symbols:
            return pd.DataFrame(columns=PIT_OHLCV_COLUMNS)
        start_d = _parse_date(start_date)
        end_d = _parse_date(end_date)
        if end_d < start_d:
            raise ValueError(f"end_date ({end_d}) must be >= start_date ({start_d})")

        placeholders = ", ".join(["?"] * len(clean_symbols))
        params: list[Any] = [*clean_symbols, start_d, end_d]
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                df = cur.execute(
                    f"""
                    SELECT symbol, market, trade_date, open, high, low, close, adj_close, volume, source
                    FROM pit_ohlcv_daily
                    WHERE symbol IN ({placeholders})
                      AND trade_date >= ?
                      AND trade_date <= ?
                    ORDER BY symbol ASC, trade_date ASC
                    """,
                    params,
                ).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_OHLCV_COLUMNS)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        return df.reset_index(drop=True)

    def get_point_in_time_snapshot(
        self,
        as_of_date: str,
        symbols: list[str] | None = None,
        market: str | None = None,
    ) -> pd.DataFrame:
        """Return a strictly Point-in-Time cross-sectional snapshot as of ``as_of_date``.

        Every time-varying table is filtered BEFORE windowing:
        - ``pit_ohlcv_daily.trade_date <= as_of_d``
        - ``pit_tw_monthly_revenue.announced_at <= as_of_ts``
        - ``pit_financials.filed_at <= as_of_ts``
        - ``pit_tw_chips.available_at <= as_of_ts AND pit_tw_chips.trade_date <= as_of_d``
        """
        as_of_d, as_of_ts, canonical_as_of = _parse_as_of_bounds(as_of_date)

        norm_market: str | None = None
        if market is not None and str(market).strip():
            norm_market = str(market).strip().upper()
            if norm_market == "ALL":
                norm_market = None
            elif norm_market not in ALLOWED_MARKETS:
                raise ValueError(f"Unsupported market filter: {market!r}")

        if symbols is not None:
            clean_symbols = sorted({str(s).strip() for s in symbols if str(s).strip()})
            if not clean_symbols:
                return pd.DataFrame(columns=PIT_SNAPSHOT_COLUMNS)
        else:
            clean_symbols = None

        universe_clauses: list[str] = ["u.is_active = TRUE"]
        universe_params: list[Any] = []
        if norm_market is not None:
            universe_clauses.append("u.market = ?")
            universe_params.append(norm_market)
        if clean_symbols is not None:
            placeholders = ", ".join(["?"] * len(clean_symbols))
            universe_clauses.append(f"u.symbol IN ({placeholders})")
            universe_params.extend(clean_symbols)

        where_universe = " AND ".join(universe_clauses)

        sql = f"""
        WITH target_universe AS (
            SELECT u.symbol, u.market, u.name, u.sector, u.index_group
            FROM pit_universe u
            WHERE {where_universe}
        ),
        latest_ohlcv AS (
            SELECT symbol, trade_date, open, high, low, close, adj_close, volume
            FROM (
                SELECT symbol, trade_date, open, high, low, close, adj_close, volume,
                       ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn
                FROM pit_ohlcv_daily
                WHERE trade_date <= ?
            ) t
            WHERE rn = 1
        ),
        latest_rev AS (
            SELECT symbol,
                   period_ym AS rev_period_ym,
                   revenue AS monthly_revenue,
                   mom_pct AS rev_mom_pct,
                   yoy_pct AS rev_yoy_pct,
                   announced_at AS rev_announced_at
            FROM (
                SELECT symbol, period_ym, revenue, mom_pct, yoy_pct, announced_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY symbol
                           ORDER BY announced_at DESC, period_ym DESC
                       ) AS rn
                FROM pit_tw_monthly_revenue
                WHERE announced_at <= ?
            ) t
            WHERE rn = 1
        ),
        ranked_fin AS (
            SELECT symbol, metric_name, metric_value, filed_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY symbol, metric_name
                       ORDER BY filed_at DESC, fiscal_period DESC
                   ) AS rn
            FROM pit_financials
            WHERE filed_at <= ?
        ),
        latest_fin AS (
            SELECT symbol,
                   MAX(CASE WHEN metric_name = 'eps' THEN metric_value END) AS eps,
                   MAX(CASE WHEN metric_name = 'roe' THEN metric_value END) AS roe,
                   MAX(CASE WHEN metric_name = 'revenue' THEN metric_value END) AS revenue,
                   MAX(CASE WHEN metric_name = 'net_income' THEN metric_value END) AS net_income,
                   MAX(CASE WHEN metric_name = 'gross_margin' THEN metric_value END) AS gross_margin,
                   MAX(CASE WHEN metric_name = 'debt_ratio' THEN metric_value END) AS debt_ratio,
                   MAX(CASE WHEN metric_name = 'pe_ratio' THEN metric_value END) AS pe_ratio,
                   MAX(CASE WHEN metric_name = 'pb_ratio' THEN metric_value END) AS pb_ratio,
                   MAX(filed_at) AS financials_filed_at
            FROM ranked_fin
            WHERE rn = 1
            GROUP BY symbol
        ),
        latest_chips AS (
            SELECT symbol,
                   trade_date AS chips_trade_date,
                   foreign_net,
                   trust_net,
                   dealer_net,
                   (foreign_net + trust_net + dealer_net) AS institutional_net,
                   margin_balance,
                   short_balance,
                   available_at AS chips_available_at
            FROM (
                SELECT symbol, trade_date, foreign_net, trust_net, dealer_net,
                       margin_balance, short_balance, available_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY symbol
                           ORDER BY trade_date DESC, available_at DESC
                       ) AS rn
                FROM pit_tw_chips
                WHERE available_at <= ?
                  AND trade_date <= ?
            ) t
            WHERE rn = 1
        )
        SELECT ? AS as_of_date,
               u.symbol,
               u.market,
               u.name,
               u.sector,
               u.index_group,
               o.trade_date,
               o.open,
               o.high,
               o.low,
               o.close,
               o.adj_close,
               o.volume,
               r.rev_period_ym,
               r.monthly_revenue,
               r.rev_mom_pct,
               r.rev_yoy_pct,
               r.rev_announced_at,
               f.eps,
               f.roe,
               f.revenue,
               f.net_income,
               f.gross_margin,
               f.debt_ratio,
               f.pe_ratio,
               f.pb_ratio,
               f.financials_filed_at,
               c.chips_trade_date,
               c.foreign_net,
               c.trust_net,
               c.dealer_net,
               c.institutional_net,
               c.margin_balance,
               c.short_balance,
               c.chips_available_at
        FROM target_universe u
        LEFT JOIN latest_ohlcv o ON u.symbol = o.symbol
        LEFT JOIN latest_rev r ON u.symbol = r.symbol
        LEFT JOIN latest_fin f ON u.symbol = f.symbol
        LEFT JOIN latest_chips c ON u.symbol = c.symbol
        ORDER BY u.symbol ASC
        """
        params: list[Any] = [
            *universe_params,
            as_of_d,
            as_of_ts,
            as_of_ts,
            as_of_ts,
            as_of_d,
            canonical_as_of,
        ]
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                df = cur.execute(sql, params).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_SNAPSHOT_COLUMNS)
        for col in ("rev_announced_at", "financials_filed_at", "chips_available_at"):
            df[col] = pd.to_datetime(df[col], utc=True)
        for col in ("trade_date", "chips_trade_date"):
            df[col] = pd.to_datetime(df[col])
        return df[PIT_SNAPSHOT_COLUMNS].reset_index(drop=True)

    def get_tw_monthly_revenue(
        self,
        symbols: list[str] | None = None,
        as_of_date: str | None = None,
    ) -> pd.DataFrame:
        """Query Taiwan monthly revenue rows optionally filtered by ``announced_at <= as_of_date``."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbols is not None:
            clean = sorted({str(s).strip() for s in symbols if str(s).strip()})
            if not clean:
                return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)
            placeholders = ", ".join(["?"] * len(clean))
            clauses.append(f"symbol IN ({placeholders})")
            params.extend(clean)
        if as_of_date is not None:
            _, as_of_ts, _ = _parse_as_of_bounds(as_of_date)
            clauses.append("announced_at <= ?")
            params.append(as_of_ts)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                df = cur.execute(
                    f"""
                    SELECT symbol, period_ym, revenue, mom_pct, yoy_pct, announced_at, source
                    FROM pit_tw_monthly_revenue
                    {where_sql}
                    ORDER BY symbol ASC, period_ym ASC, announced_at ASC
                    """,
                    params,
                ).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_TW_MONTHLY_REVENUE_COLUMNS)
        df["announced_at"] = pd.to_datetime(df["announced_at"], utc=True)
        return df.reset_index(drop=True)

    def get_financials(
        self,
        symbols: list[str] | None = None,
        as_of_date: str | None = None,
    ) -> pd.DataFrame:
        """Query fundamental metric rows optionally filtered by ``filed_at <= as_of_date``."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbols is not None:
            clean = sorted({str(s).strip() for s in symbols if str(s).strip()})
            if not clean:
                return pd.DataFrame(columns=PIT_FINANCIALS_COLUMNS)
            placeholders = ", ".join(["?"] * len(clean))
            clauses.append(f"symbol IN ({placeholders})")
            params.extend(clean)
        if as_of_date is not None:
            _, as_of_ts, _ = _parse_as_of_bounds(as_of_date)
            clauses.append("filed_at <= ?")
            params.append(as_of_ts)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                df = cur.execute(
                    f"""
                    SELECT symbol, market, fiscal_period, metric_name, metric_value, filed_at, source
                    FROM pit_financials
                    {where_sql}
                    ORDER BY symbol ASC, filed_at ASC, fiscal_period ASC, metric_name ASC
                    """,
                    params,
                ).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_FINANCIALS_COLUMNS)
        df["filed_at"] = pd.to_datetime(df["filed_at"], utc=True)
        return df.reset_index(drop=True)

    def get_tw_chips(
        self,
        symbols: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        as_of_date: str | None = None,
    ) -> pd.DataFrame:
        """Query Taiwan institutional/margin chips with strict ``available_at`` PIT enforcement."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbols is not None:
            clean = sorted({str(s).strip() for s in symbols if str(s).strip()})
            if not clean:
                return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)
            placeholders = ", ".join(["?"] * len(clean))
            clauses.append(f"symbol IN ({placeholders})")
            params.extend(clean)
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(_parse_date(start_date))
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(_parse_date(end_date))
        if as_of_date is not None:
            as_of_d, as_of_ts, _ = _parse_as_of_bounds(as_of_date)
            clauses.append("available_at <= ?")
            params.append(as_of_ts)
            clauses.append("trade_date <= ?")
            params.append(as_of_d)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                df = cur.execute(
                    f"""
                    SELECT symbol, trade_date, foreign_net, trust_net, dealer_net,
                           margin_balance, short_balance, available_at, source
                    FROM pit_tw_chips
                    {where_sql}
                    ORDER BY symbol ASC, trade_date ASC
                    """,
                    params,
                ).df()
            finally:
                cur.close()
        if df.empty:
            return pd.DataFrame(columns=PIT_TW_CHIPS_COLUMNS)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df["available_at"] = pd.to_datetime(df["available_at"], utc=True)
        return df.reset_index(drop=True)

    def get_table_counts(self) -> dict[str, int]:
        """Return exact row counts for all five Point-in-Time DuckDB tables."""
        tables = (
            "pit_universe",
            "pit_ohlcv_daily",
            "pit_tw_monthly_revenue",
            "pit_financials",
            "pit_tw_chips",
        )
        counts: dict[str, int] = {}
        with self._lock:
            conn = self._ensure_open()
            cur = conn.cursor()
            try:
                for tbl in tables:
                    row = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    counts[tbl] = int(row[0]) if row else 0
            finally:
                cur.close()
        return counts

    # ------------------------------------------------------------------
    # Deterministic Offline Synthetic Seeder
    # ------------------------------------------------------------------

    def seed_synthetic_pit_dataset(
        self,
        n_tw: int = 12,
        n_us: int = 8,
        n_days: int = 320,
        seed: int = 42,
        yaml_path: str | Path = DEFAULT_UNIVERSE_YAML,
    ) -> dict[str, Any]:
        """Populate a deterministic, zero-network Point-in-Time dataset for offline tests/smoke runs.

        Includes explicit statutory reporting delays:
        - TW monthly revenue: announced on the 10th of the following month (12:00 UTC)
        - Quarterly financials: filed ~45 days after Q1/Q2/Q3 end and ~90 days after Q4/FY end
        - TW chips: available same trade_date at 08:00 UTC (after TWSE 13:30 TST close)
        - Benchmarks ``0050.TW`` and ``SPY`` always included alongside equities
        """
        if n_tw < 0 or n_us < 0 or n_days < 20:
            raise ValueError("n_tw >= 0, n_us >= 0, and n_days >= 20 are required")

        rng = np.random.default_rng(seed)
        parsed = load_universe_core_yaml(yaml_path, include_benchmarks=True)
        tw_selected = parsed["tw_universe"][:n_tw]
        us_selected = parsed["us_universe"][:n_us]
        bench_selected = parsed["benchmarks"]

        fixed_updated_at = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
        all_entries = tw_selected + us_selected + bench_selected
        universe_rows = [
            {
                "symbol": str(e["symbol"]).strip(),
                "market": str(e["market"]).strip().upper(),
                "name": str(e["name"]),
                "sector": str(e["sector"]),
                "index_group": str(e["index_group"]),
                "is_active": bool(e.get("is_active", True)),
                "updated_at": fixed_updated_at,
            }
            for e in all_entries
        ]
        self.upsert_universe(universe_rows)

        # Deterministic business-day calendar ending 2026-06-30
        bdays = pd.bdate_range(end="2026-06-30", periods=n_days)
        trade_dates = [ts.date() for ts in bdays]

        # Common market factors for TW and US so benchmarks correlate with equities
        tw_mkt_factor = rng.normal(loc=0.0004, scale=0.011, size=n_days)
        us_mkt_factor = rng.normal(loc=0.0005, scale=0.010, size=n_days)

        ohlcv_rows: list[dict[str, Any]] = []
        chips_rows: list[dict[str, Any]] = []
        close_series_map: dict[str, np.ndarray] = {}

        for idx, entry in enumerate(all_entries):
            sym = str(entry["symbol"]).strip()
            mkt = str(entry["market"]).strip().upper()
            is_bench = "BENCHMARK" in str(entry["index_group"]).upper()
            base_price = 140.0 if sym == "0050.TW" else (510.0 if sym == "SPY" else float(rng.uniform(45.0, 650.0)))
            beta = 1.0 if is_bench else float(rng.uniform(0.65, 1.45))
            alpha = 0.0 if is_bench else float(rng.uniform(-0.0003, 0.0006))
            idio_vol = 0.002 if is_bench else float(rng.uniform(0.010, 0.022))

            factor = tw_mkt_factor if mkt == "TW" else us_mkt_factor
            daily_ret = alpha + beta * factor + rng.normal(0.0, idio_vol, size=n_days)
            closes = base_price * np.cumprod(1.0 + np.clip(daily_ret, -0.095, 0.095))
            close_series_map[sym] = closes

            opens = np.empty(n_days, dtype=np.float64)
            opens[0] = base_price
            opens[1:] = closes[:-1] * (1.0 + rng.normal(0.0, 0.002, size=n_days - 1))
            intraday_spread = np.abs(rng.normal(0.006, 0.004, size=n_days)) + 0.002
            highs = np.maximum(opens, closes) * (1.0 + intraday_spread)
            lows = np.minimum(opens, closes) * (1.0 - intraday_spread)
            lows = np.maximum(lows, 0.01)
            base_vol = 15_000_000.0 if is_bench else float(rng.uniform(1_200_000.0, 22_000_000.0))
            volumes = base_vol * np.exp(rng.normal(0.0, 0.35, size=n_days))

            for i, td in enumerate(trade_dates):
                c_val = round(float(closes[i]), 4)
                o_val = round(float(opens[i]), 4)
                h_val = round(float(max(highs[i], o_val, c_val)), 4)
                l_val = round(float(min(lows[i], o_val, c_val)), 4)
                ohlcv_rows.append(
                    {
                        "symbol": sym,
                        "market": mkt,
                        "trade_date": td,
                        "open": o_val,
                        "high": h_val,
                        "low": l_val,
                        "close": c_val,
                        "adj_close": c_val,
                        "volume": round(float(volumes[i]), 2),
                        "source": "synthetic_seed",
                    }
                )

                if mkt == "TW" and not is_bench:
                    # Institutional flows (lots/shares) + margin/short balances released post-market 08:00 UTC
                    f_net = round(float(rng.normal(120.0 + (idx % 5 - 2) * 35.0, 950.0)), 2)
                    t_net = round(float(rng.normal(40.0 + (idx % 3 - 1) * 20.0, 320.0)), 2)
                    d_net = round(float(rng.normal(0.0, 210.0)), 2)
                    m_bal = round(float(12_000.0 + idx * 500.0 + rng.normal(0.0, 400.0)), 2)
                    s_bal = round(float(800.0 + idx * 30.0 + abs(rng.normal(0.0, 120.0))), 2)
                    chips_rows.append(
                        {
                            "symbol": sym,
                            "trade_date": td,
                            "foreign_net": f_net,
                            "trust_net": t_net,
                            "dealer_net": d_net,
                            "margin_balance": max(0.0, m_bal),
                            "short_balance": max(0.0, s_bal),
                            "available_at": datetime(td.year, td.month, td.day, 8, 0, tzinfo=timezone.utc),
                            "source": "synthetic_seed",
                        }
                    )

        # Monthly revenue for TW equities (exclude ETF benchmark)
        # Span 18 months ending 2026-06 so yoy_pct can be derived cleanly
        rev_months = pd.period_range(start="2024-06", end="2026-06", freq="M")
        rev_rows: list[dict[str, Any]] = []
        for idx, entry in enumerate(tw_selected):
            sym = str(entry["symbol"]).strip()
            base_rev = float(rng.uniform(1.5e9, 8.0e10))
            growth_trend = float(rng.uniform(-0.005, 0.018))
            monthly_vals: list[float] = []
            for m_i, p in enumerate(rev_months):
                seasonal = 1.0 + 0.08 * np.sin(2.0 * np.pi * (p.month - 1) / 12.0)
                val = base_rev * ((1.0 + growth_trend) ** m_i) * seasonal * float(np.exp(rng.normal(0.0, 0.04)))
                monthly_vals.append(val)

                # Taiwan statutory announcement deadline: 10th of the following calendar month
                if p.month == 12:
                    ann_year, ann_month = p.year + 1, 1
                else:
                    ann_year, ann_month = p.year, p.month + 1
                announced_at = datetime(ann_year, ann_month, 10, 12, 0, tzinfo=timezone.utc)

                mom_pct = ((val / monthly_vals[m_i - 1]) - 1.0) * 100.0 if m_i >= 1 else 0.0
                yoy_pct = ((val / monthly_vals[m_i - 12]) - 1.0) * 100.0 if m_i >= 12 else growth_trend * 1200.0

                # Emit from 2025-01 onward so calendar covers full backtest window + future tail
                if p >= pd.Period("2025-01", freq="M"):
                    rev_rows.append(
                        {
                            "symbol": sym,
                            "period_ym": p.strftime("%Y-%m"),
                            "revenue": round(val, 2),
                            "mom_pct": round(float(mom_pct), 4),
                            "yoy_pct": round(float(yoy_pct), 4),
                            "announced_at": announced_at,
                            "source": "synthetic_seed",
                        }
                    )

        # Quarterly financials with realistic statutory filing lags
        quarter_schedule = [
            ("2024Q4", date(2024, 12, 31), datetime(2025, 3, 31, 21, 0, tzinfo=timezone.utc)),
            ("2025Q1", date(2025, 3, 31), datetime(2025, 5, 15, 21, 0, tzinfo=timezone.utc)),
            ("2025Q2", date(2025, 6, 30), datetime(2025, 8, 14, 21, 0, tzinfo=timezone.utc)),
            ("2025Q3", date(2025, 9, 30), datetime(2025, 11, 14, 21, 0, tzinfo=timezone.utc)),
            ("2025Q4", date(2025, 12, 31), datetime(2026, 3, 31, 21, 0, tzinfo=timezone.utc)),
            ("2026Q1", date(2026, 3, 31), datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)),
            ("2026Q2", date(2026, 6, 30), datetime(2026, 8, 14, 21, 0, tzinfo=timezone.utc)),
        ]
        fin_rows: list[dict[str, Any]] = []
        equity_entries = tw_selected + us_selected
        for entry in equity_entries:
            sym = str(entry["symbol"]).strip()
            mkt = str(entry["market"]).strip().upper()
            base_eps = float(rng.uniform(1.2, 12.0))
            base_roe = float(rng.uniform(0.08, 0.34))
            base_q_rev = float(rng.uniform(5e9, 1.5e11))
            base_gm = float(rng.uniform(0.22, 0.62))
            base_debt = float(rng.uniform(0.20, 0.65))
            base_pe = float(rng.uniform(10.0, 32.0))
            base_pb = float(rng.uniform(1.2, 6.5))

            for q_idx, (fp, _q_end, filed_at) in enumerate(quarter_schedule):
                drift = 1.0 + 0.02 * q_idx + float(rng.normal(0.0, 0.04))
                q_rev = max(1e6, base_q_rev * drift)
                gm = float(np.clip(base_gm + rng.normal(0.0, 0.015), 0.08, 0.85))
                net_inc = q_rev * gm * float(rng.uniform(0.35, 0.65))
                eps = round(base_eps * drift, 4)
                roe = round(float(np.clip(base_roe + rng.normal(0.0, 0.02), 0.01, 0.65)), 4)
                debt = round(float(np.clip(base_debt + rng.normal(0.0, 0.02), 0.05, 0.90)), 4)
                pe = round(float(max(4.0, base_pe / max(0.5, drift))), 4)
                pb = round(float(max(0.4, base_pb * (0.95 + 0.02 * q_idx))), 4)

                metric_map = {
                    "eps": eps,
                    "roe": roe,
                    "revenue": round(q_rev, 2),
                    "net_income": round(net_inc, 2),
                    "gross_margin": round(gm, 4),
                    "debt_ratio": debt,
                    "pe_ratio": pe,
                    "pb_ratio": pb,
                }
                for m_name, m_val in metric_map.items():
                    fin_rows.append(
                        {
                            "symbol": sym,
                            "market": mkt,
                            "fiscal_period": fp,
                            "metric_name": m_name,
                            "metric_value": float(m_val),
                            "filed_at": filed_at + timedelta(hours=0),
                            "source": "synthetic_seed",
                        }
                    )

        n_ohlcv = self.upsert_ohlcv_daily(ohlcv_rows)
        n_rev = self.upsert_tw_monthly_revenue(rev_rows)
        n_fin = self.upsert_financials(fin_rows)
        n_chips = self.upsert_tw_chips(chips_rows)

        return {
            "universe_count": len(universe_rows),
            "tw_count": len(tw_selected),
            "us_count": len(us_selected),
            "benchmark_count": len(bench_selected),
            "ohlcv_rows": n_ohlcv,
            "tw_monthly_revenue_rows": n_rev,
            "financials_rows": n_fin,
            "tw_chips_rows": n_chips,
            "start_date": trade_dates[0].isoformat(),
            "end_date": trade_dates[-1].isoformat(),
        }
