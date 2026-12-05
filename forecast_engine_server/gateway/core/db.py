"""Thread-safe DuckDB 2.0 analytical store for QuantGlass OHLCV, causal features, forecasts & audit trail (D-01, DATA-01)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Literal

import duckdb
import pandas as pd

OHLCV_COLUMNS = [
    "symbol",
    "timeframe",
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "source",
]

FEATURE_COLUMNS = [
    "symbol",
    "timeframe",
    "timestamp",
    "ema_9",
    "ema_21",
    "rsi_14",
    "macd",
    "macd_signal",
    "macd_hist",
    "atr_14",
    "bb_width",
    "volume_zscore",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "is_weekend",
    "feature_version",
]

FORECAST_LOG_COLUMNS = [
    "forecast_id",
    "run_id",
    "symbol",
    "timeframe",
    "model_id",
    "model_version",
    "adapter_type",
    "anchor_timestamp",
    "step",
    "target_timestamp",
    "point",
    "q10",
    "q25",
    "q50",
    "q75",
    "q90",
    "volatility",
    "latency_ms",
    "vram_peak_mb",
    "device",
]

EVALUATION_METRICS_COLUMNS = [
    "run_id",
    "symbol",
    "timeframe",
    "model_id",
    "model_version",
    "adapter_type",
    "is_baseline",
    "baseline_layer",
    "n_folds",
    "n_evaluated_points",
    "pinball_loss",
    "winkler_score_80",
    "winkler_score_50",
    "empirical_coverage_80",
    "ace_80",
    "empirical_coverage_50",
    "ace_50",
    "mpiw_pct_80",
    "directional_hit_rate",
    "mae",
    "regime_tag",
    "mean_latency_ms",
    "max_vram_mb",
]


class DuckDBStore:
    """Thread-safe DuckDB 2.0 analytical store using a write lock and per-read independent cursors."""

    def __init__(self, db_path: str | Path = "data/quantglass.duckdb") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._conn = duckdb.connect(self._db_path)
        self._conn.execute("SET TimeZone='UTC';")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ohlcv_bars (
                        symbol VARCHAR NOT NULL,
                        timeframe VARCHAR NOT NULL,
                        timestamp TIMESTAMPTZ NOT NULL,
                        open DOUBLE NOT NULL,
                        high DOUBLE NOT NULL,
                        low DOUBLE NOT NULL,
                        close DOUBLE NOT NULL,
                        volume DOUBLE NOT NULL,
                        source VARCHAR NOT NULL,
                        ingested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (symbol, timeframe, timestamp)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS feature_matrix (
                        symbol VARCHAR NOT NULL,
                        timeframe VARCHAR NOT NULL,
                        timestamp TIMESTAMPTZ NOT NULL,
                        ema_9 DOUBLE,
                        ema_21 DOUBLE,
                        rsi_14 DOUBLE,
                        macd DOUBLE,
                        macd_signal DOUBLE,
                        macd_hist DOUBLE,
                        atr_14 DOUBLE,
                        bb_width DOUBLE,
                        volume_zscore DOUBLE,
                        hour_sin DOUBLE NOT NULL,
                        hour_cos DOUBLE NOT NULL,
                        dow_sin DOUBLE NOT NULL,
                        dow_cos DOUBLE NOT NULL,
                        is_weekend BOOLEAN NOT NULL,
                        feature_version VARCHAR NOT NULL,
                        computed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (symbol, timeframe, timestamp)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS forecast_logs (
                        forecast_id VARCHAR NOT NULL,
                        run_id VARCHAR NOT NULL,
                        symbol VARCHAR NOT NULL,
                        timeframe VARCHAR NOT NULL,
                        model_id VARCHAR NOT NULL,
                        model_version VARCHAR NOT NULL,
                        adapter_type VARCHAR NOT NULL,
                        anchor_timestamp TIMESTAMPTZ NOT NULL,
                        step INTEGER NOT NULL,
                        target_timestamp TIMESTAMPTZ NOT NULL,
                        point DOUBLE NOT NULL,
                        q10 DOUBLE NOT NULL,
                        q25 DOUBLE NOT NULL,
                        q50 DOUBLE NOT NULL,
                        q75 DOUBLE NOT NULL,
                        q90 DOUBLE NOT NULL,
                        volatility DOUBLE,
                        latency_ms DOUBLE NOT NULL,
                        vram_peak_mb DOUBLE NOT NULL,
                        device VARCHAR NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (forecast_id, step)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS registry_audit (
                        audit_id VARCHAR NOT NULL,
                        model_id VARCHAR NOT NULL,
                        action VARCHAR NOT NULL,
                        from_version VARCHAR,
                        to_version VARCHAR,
                        previous_role VARCHAR,
                        new_role VARCHAR,
                        actor VARCHAR NOT NULL,
                        reason VARCHAR,
                        smoke_passed BOOLEAN,
                        metadata_json VARCHAR,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (audit_id)
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS watchlist_items (
                        symbol VARCHAR PRIMARY KEY,
                        display_name VARCHAR NOT NULL,
                        asset_class VARCHAR NOT NULL,
                        default_timeframe VARCHAR NOT NULL,
                        added_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
            finally:
                cur.close()

    def upsert_ohlcv(self, df: pd.DataFrame) -> int:
        """Pre-deduplicate and idempotently upsert OHLCV bars into DuckDB under write lock."""
        if df.empty:
            return 0
        clean = (
            df[OHLCV_COLUMNS]
            .drop_duplicates(subset=["symbol", "timeframe", "timestamp"], keep="last")
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        clean["timestamp"] = pd.to_datetime(clean["timestamp"], utc=True)
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.register("incoming_ohlcv", clean)
                cur.execute(
                    """
                    INSERT INTO ohlcv_bars (
                        symbol, timeframe, timestamp, open, high, low, close, volume, source
                    )
                    SELECT symbol, timeframe, timestamp, open, high, low, close, volume, source
                    FROM incoming_ohlcv
                    ON CONFLICT (symbol, timeframe, timestamp) DO UPDATE SET
                        open = excluded.open,
                        high = excluded.high,
                        low = excluded.low,
                        close = excluded.close,
                        volume = excluded.volume,
                        source = excluded.source,
                        ingested_at = now();
                    """
                )
            finally:
                cur.close()
        return len(clean)

    def query_ohlcv(self, symbol: str, timeframe: str, limit: int | None = 500) -> pd.DataFrame:
        """Query trailing limit OHLCV bars sorted ascending by timestamp using an independent cursor."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                if limit is None:
                    res = cur.execute(
                        """
                        SELECT symbol, timeframe, timestamp, open, high, low, close, volume, source
                        FROM ohlcv_bars
                        WHERE symbol = ? AND timeframe = ?
                        ORDER BY timestamp ASC
                        """,
                        [symbol, timeframe],
                    ).df()
                else:
                    res = cur.execute(
                        """
                        SELECT symbol, timeframe, timestamp, open, high, low, close, volume, source
                        FROM ohlcv_bars
                        WHERE symbol = ? AND timeframe = ?
                        ORDER BY timestamp DESC
                        LIMIT ?
                        """,
                        [symbol, timeframe, int(limit)],
                    ).df()
                if res.empty:
                    return pd.DataFrame(columns=OHLCV_COLUMNS)
                res["timestamp"] = pd.to_datetime(res["timestamp"], utc=True)
                return res.sort_values("timestamp").reset_index(drop=True)
            finally:
                cur.close()

    def upsert_features(self, df: pd.DataFrame) -> int:
        """Pre-deduplicate and idempotently upsert causal feature rows into feature_matrix."""
        if df.empty:
            return 0
        missing = [c for c in FEATURE_COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(f"Missing required feature_matrix columns: {missing}")
        clean = (
            df[FEATURE_COLUMNS]
            .drop_duplicates(subset=["symbol", "timeframe", "timestamp"], keep="last")
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        clean["timestamp"] = pd.to_datetime(clean["timestamp"], utc=True)
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.register("incoming_features", clean)
                cur.execute(
                    """
                    INSERT INTO feature_matrix (
                        symbol, timeframe, timestamp,
                        ema_9, ema_21, rsi_14, macd, macd_signal, macd_hist,
                        atr_14, bb_width, volume_zscore,
                        hour_sin, hour_cos, dow_sin, dow_cos, is_weekend,
                        feature_version
                    )
                    SELECT
                        symbol, timeframe, timestamp,
                        ema_9, ema_21, rsi_14, macd, macd_signal, macd_hist,
                        atr_14, bb_width, volume_zscore,
                        hour_sin, hour_cos, dow_sin, dow_cos, is_weekend,
                        feature_version
                    FROM incoming_features
                    ON CONFLICT (symbol, timeframe, timestamp) DO UPDATE SET
                        ema_9 = excluded.ema_9,
                        ema_21 = excluded.ema_21,
                        rsi_14 = excluded.rsi_14,
                        macd = excluded.macd,
                        macd_signal = excluded.macd_signal,
                        macd_hist = excluded.macd_hist,
                        atr_14 = excluded.atr_14,
                        bb_width = excluded.bb_width,
                        volume_zscore = excluded.volume_zscore,
                        hour_sin = excluded.hour_sin,
                        hour_cos = excluded.hour_cos,
                        dow_sin = excluded.dow_sin,
                        dow_cos = excluded.dow_cos,
                        is_weekend = excluded.is_weekend,
                        feature_version = excluded.feature_version,
                        computed_at = now();
                    """
                )
            finally:
                cur.close()
        return len(clean)

    def query_features(self, symbol: str, timeframe: str, limit: int | None = 500) -> pd.DataFrame:
        """Query trailing limit feature rows sorted ascending by timestamp using an independent cursor."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cols_sql = ", ".join(FEATURE_COLUMNS)
                if limit is None:
                    res = cur.execute(
                        f"""
                        SELECT {cols_sql}
                        FROM feature_matrix
                        WHERE symbol = ? AND timeframe = ?
                        ORDER BY timestamp ASC
                        """,
                        [symbol, timeframe],
                    ).df()
                else:
                    res = cur.execute(
                        f"""
                        SELECT {cols_sql}
                        FROM feature_matrix
                        WHERE symbol = ? AND timeframe = ?
                        ORDER BY timestamp DESC
                        LIMIT ?
                        """,
                        [symbol, timeframe, int(limit)],
                    ).df()
                if res.empty:
                    return pd.DataFrame(columns=FEATURE_COLUMNS)
                res["timestamp"] = pd.to_datetime(res["timestamp"], utc=True)
                return res.sort_values("timestamp").reset_index(drop=True)
            finally:
                cur.close()

    def get_table_stats(
        self,
        table: Literal["ohlcv_bars", "feature_matrix"],
        symbol: str,
        timeframe: str,
    ) -> tuple[int, pd.Timestamp | None]:
        """Return (row_count, max_timestamp_utc) for a given (symbol, timeframe) in ohlcv_bars or feature_matrix."""
        if table not in ("ohlcv_bars", "feature_matrix"):
            raise ValueError(f"Unsupported table for stats: {table!r}")
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                row = cur.execute(
                    f"SELECT COUNT(*), MAX(timestamp) FROM {table} WHERE symbol = ? AND timeframe = ?",
                    [symbol, timeframe],
                ).fetchone()
                if not row or row[0] == 0:
                    return 0, None
                max_ts = pd.to_datetime(row[1], utc=True) if row[1] is not None else None
                return int(row[0]), max_ts
            finally:
                cur.close()

    def count_ohlcv_summary(self) -> list[dict[str, Any]]:
        """Return summary counts of cached OHLCV series across (symbol, timeframe)."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                rows = cur.execute(
                    """
                    SELECT symbol, timeframe, COUNT(*) AS bar_count,
                           MIN(timestamp) AS min_ts, MAX(timestamp) AS max_ts
                    FROM ohlcv_bars
                    GROUP BY symbol, timeframe
                    ORDER BY symbol ASC, timeframe ASC
                    """
                ).fetchall()
                out: list[dict[str, Any]] = []
                for sym, tf, cnt, min_ts, max_ts in rows:
                    out.append(
                        {
                            "symbol": sym,
                            "timeframe": tf,
                            "bar_count": int(cnt),
                            "min_timestamp": pd.to_datetime(min_ts, utc=True).isoformat() if min_ts else None,
                            "max_timestamp": pd.to_datetime(max_ts, utc=True).isoformat() if max_ts else None,
                        }
                    )
                return out
            finally:
                cur.close()

    def delete_offline_seed_bars(self, symbol: str, timeframe: str) -> int:
        """Remove synthetic offline_seed bars for (symbol, timeframe) once real live market bars arrive."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cnt_row = cur.execute(
                    "SELECT COUNT(*) FROM ohlcv_bars WHERE symbol = ? AND timeframe = ? AND source = 'offline_seed'",
                    [symbol, timeframe],
                ).fetchone()
                deleted = int(cnt_row[0]) if cnt_row else 0
                if deleted > 0:
                    cur.execute(
                        "DELETE FROM ohlcv_bars WHERE symbol = ? AND timeframe = ? AND source = 'offline_seed'",
                        [symbol, timeframe],
                    )
                return deleted
            finally:
                cur.close()

    def list_watchlist(self, seed_defaults: bool = True) -> list[dict[str, Any]]:
        """Return persisted watchlist items ordered by insertion time, seeding starter markets once if empty."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                rows = cur.execute(
                    """
                    SELECT symbol, display_name, asset_class, default_timeframe, added_at
                    FROM watchlist_items
                    ORDER BY added_at ASC, symbol ASC
                    """
                ).fetchall()
            finally:
                cur.close()

            if not rows and seed_defaults:
                defaults = [
                    ("BTC-USDT", "比特幣", "加密貨幣", "1h"),
                    ("2330.TW", "台積電", "台灣股市", "1h"),
                    ("0050.TW", "元大台灣50", "台股 ETF", "1d"),
                    ("NVDA", "輝達", "美國股市", "1h"),
                ]
                for sym, name, cls, tf in defaults:
                    self.upsert_watchlist_item(sym, name, cls, tf)
                return self.list_watchlist(seed_defaults=False)

            return [
                {
                    "symbol": r[0],
                    "display_name": r[1],
                    "asset_class": r[2],
                    "default_timeframe": r[3],
                    "added_at": pd.to_datetime(r[4], utc=True).isoformat() if r[4] else None,
                }
                for r in rows
            ]

    def upsert_watchlist_item(
        self,
        symbol: str,
        display_name: str,
        asset_class: str = "市場標的",
        default_timeframe: str = "1h",
    ) -> dict[str, Any]:
        """Insert or update a watchlist ticker in DuckDB."""
        clean_sym = symbol.strip().upper()
        clean_name = display_name.strip() or clean_sym
        clean_cls = asset_class.strip() or "市場標的"
        clean_tf = default_timeframe.strip().lower() or "1h"
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO watchlist_items (symbol, display_name, asset_class, default_timeframe)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (symbol) DO UPDATE SET
                        display_name = excluded.display_name,
                        asset_class = excluded.asset_class,
                        default_timeframe = excluded.default_timeframe
                    """,
                    [clean_sym, clean_name, clean_cls, clean_tf],
                )
            finally:
                cur.close()
        return {
            "symbol": clean_sym,
            "display_name": clean_name,
            "asset_class": clean_cls,
            "default_timeframe": clean_tf,
        }

    def remove_watchlist_item(self, symbol: str) -> bool:
        """Delete a ticker from the persisted watchlist."""
        clean_sym = symbol.strip().upper()
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                row = cur.execute(
                    "SELECT COUNT(*) FROM watchlist_items WHERE symbol = ?",
                    [clean_sym],
                ).fetchone()
                existed = bool(row and row[0] > 0)
                if existed:
                    cur.execute("DELETE FROM watchlist_items WHERE symbol = ?", [clean_sym])
                return existed
            finally:
                cur.close()

    def close(self) -> None:
        with self._write_lock:
            self._conn.close()

    def upsert_forecast_logs(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert predicted quantile steps into DuckDB forecast_logs under write lock."""
        if isinstance(rows, pd.DataFrame):
            if rows.empty:
                return 0
            df = rows.copy()
        else:
            if not rows:
                return 0
            df = pd.DataFrame(rows)

        missing = [c for c in FORECAST_LOG_COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(f"Missing required forecast_logs columns: {missing}")

        clean = (
            df[FORECAST_LOG_COLUMNS]
            .drop_duplicates(subset=["forecast_id", "step"], keep="last")
            .reset_index(drop=True)
        )
        clean["anchor_timestamp"] = pd.to_datetime(clean["anchor_timestamp"], utc=True)
        clean["target_timestamp"] = pd.to_datetime(clean["target_timestamp"], utc=True)

        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.register("incoming_forecast_logs", clean)
                cur.execute(
                    """
                    INSERT INTO forecast_logs (
                        forecast_id, run_id, symbol, timeframe, model_id, model_version, adapter_type,
                        anchor_timestamp, step, target_timestamp, point, q10, q25, q50, q75, q90,
                        volatility, latency_ms, vram_peak_mb, device
                    )
                    SELECT
                        forecast_id, run_id, symbol, timeframe, model_id, model_version, adapter_type,
                        anchor_timestamp, step, target_timestamp, point, q10, q25, q50, q75, q90,
                        volatility, latency_ms, vram_peak_mb, device
                    FROM incoming_forecast_logs
                    ON CONFLICT (forecast_id, step) DO UPDATE SET
                        point = excluded.point,
                        q10 = excluded.q10,
                        q25 = excluded.q25,
                        q50 = excluded.q50,
                        q75 = excluded.q75,
                        q90 = excluded.q90,
                        volatility = excluded.volatility,
                        latency_ms = excluded.latency_ms;
                    """
                )
            finally:
                cur.close()
        return len(clean)

    def insert_registry_audit(self, row: dict[str, Any]) -> None:
        """Insert a single registry audit trail entry under write lock."""
        row_df = pd.DataFrame([row])
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.register("incoming_audit_row", row_df)
                cur.execute(
                    """
                    INSERT INTO registry_audit (
                        audit_id, model_id, action, from_version, to_version,
                        previous_role, new_role, actor, reason, smoke_passed, metadata_json
                    )
                    SELECT
                        audit_id, model_id, action, from_version, to_version,
                        previous_role, new_role, actor, reason, smoke_passed, metadata_json
                    FROM incoming_audit_row;
                    """
                )
            finally:
                cur.close()

    def query_registry_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        """Query recent registry_audit records ordered newest first."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                df = cur.execute(
                    """
                    SELECT audit_id, model_id, action, from_version, to_version,
                           previous_role, new_role, actor, reason, smoke_passed, metadata_json, created_at
                    FROM registry_audit
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    [int(limit)],
                ).df()
                if df.empty:
                    return []
                df["created_at"] = pd.to_datetime(df["created_at"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                records = df.to_dict(orient="records")
                for rec in records:
                    if pd.isna(rec.get("smoke_passed")):
                        rec["smoke_passed"] = None
                    else:
                        rec["smoke_passed"] = bool(rec["smoke_passed"])
                return records
            finally:
                cur.close()

    def ensure_evaluation_table(self) -> None:
        """Ensure the evaluation_metrics table exists in DuckDB."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS evaluation_metrics (
                        run_id VARCHAR NOT NULL,
                        symbol VARCHAR NOT NULL,
                        timeframe VARCHAR NOT NULL,
                        model_id VARCHAR NOT NULL,
                        model_version VARCHAR NOT NULL,
                        adapter_type VARCHAR NOT NULL,
                        is_baseline BOOLEAN NOT NULL,
                        baseline_layer VARCHAR NOT NULL,
                        n_folds INTEGER NOT NULL,
                        n_evaluated_points INTEGER NOT NULL,
                        pinball_loss DOUBLE NOT NULL,
                        winkler_score_80 DOUBLE NOT NULL,
                        winkler_score_50 DOUBLE NOT NULL,
                        empirical_coverage_80 DOUBLE NOT NULL,
                        ace_80 DOUBLE NOT NULL,
                        empirical_coverage_50 DOUBLE NOT NULL,
                        ace_50 DOUBLE NOT NULL,
                        mpiw_pct_80 DOUBLE NOT NULL,
                        directional_hit_rate DOUBLE NOT NULL,
                        mae DOUBLE NOT NULL,
                        regime_tag VARCHAR NOT NULL,
                        mean_latency_ms DOUBLE NOT NULL,
                        max_vram_mb DOUBLE NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (run_id, model_id)
                    );
                    """
                )
            finally:
                cur.close()

    def upsert_evaluation_metrics(self, rows: list[dict[str, Any]] | pd.DataFrame) -> int:
        """Idempotently upsert walk-forward evaluation metrics into DuckDB."""
        if isinstance(rows, pd.DataFrame):
            if rows.empty:
                return 0
            df = rows.copy()
        else:
            if not rows:
                return 0
            df = pd.DataFrame(rows)

        missing = [c for c in EVALUATION_METRICS_COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(f"Missing required evaluation_metrics columns: {missing}")

        clean = df[EVALUATION_METRICS_COLUMNS].drop_duplicates(subset=["run_id", "model_id"], keep="last").reset_index(drop=True)
        self.ensure_evaluation_table()
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                cur.register("incoming_eval_metrics", clean)
                cur.execute(
                    """
                    INSERT INTO evaluation_metrics (
                        run_id, symbol, timeframe, model_id, model_version, adapter_type,
                        is_baseline, baseline_layer, n_folds, n_evaluated_points,
                        pinball_loss, winkler_score_80, winkler_score_50,
                        empirical_coverage_80, ace_80, empirical_coverage_50, ace_50,
                        mpiw_pct_80, directional_hit_rate, mae, regime_tag,
                        mean_latency_ms, max_vram_mb
                    )
                    SELECT
                        run_id, symbol, timeframe, model_id, model_version, adapter_type,
                        is_baseline, baseline_layer, n_folds, n_evaluated_points,
                        pinball_loss, winkler_score_80, winkler_score_50,
                        empirical_coverage_80, ace_80, empirical_coverage_50, ace_50,
                        mpiw_pct_80, directional_hit_rate, mae, regime_tag,
                        mean_latency_ms, max_vram_mb
                    FROM incoming_eval_metrics
                    ON CONFLICT (run_id, model_id) DO UPDATE SET
                        pinball_loss = excluded.pinball_loss,
                        winkler_score_80 = excluded.winkler_score_80,
                        empirical_coverage_80 = excluded.empirical_coverage_80,
                        ace_80 = excluded.ace_80,
                        directional_hit_rate = excluded.directional_hit_rate;
                    """
                )
            finally:
                cur.close()
        return len(clean)

    def query_evaluation_leaderboard(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Query the latest walk-forward evaluation metrics ordered by recency and Pinball Loss."""
        self.ensure_evaluation_table()
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                if symbol:
                    df = cur.execute(
                        """
                        SELECT * FROM evaluation_metrics
                        WHERE symbol = ?
                        ORDER BY created_at DESC, pinball_loss ASC
                        LIMIT ?
                        """,
                        [symbol.strip().upper(), int(limit)],
                    ).df()
                else:
                    df = cur.execute(
                        """
                        SELECT * FROM evaluation_metrics
                        ORDER BY created_at DESC, pinball_loss ASC
                        LIMIT ?
                        """,
                        [int(limit)],
                    ).df()
                if df.empty:
                    return []
                df["created_at"] = pd.to_datetime(df["created_at"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                return df.to_dict(orient="records")
            finally:
                cur.close()

    def get_storage_diagnostics(self) -> dict[str, Any]:
        """Return DuckDB file size (MiB) and exact row counts across all core tables."""
        tables = (
            "ohlcv_bars",
            "feature_matrix",
            "forecast_logs",
            "registry_audit",
            "watchlist_items",
        )
        counts: dict[str, int] = {}
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                for tbl in tables:
                    row = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    counts[tbl] = int(row[0]) if row else 0
            finally:
                cur.close()

        file_size_mb = 0.0
        if self._db_path != ":memory:":
            p = Path(self._db_path)
            if p.is_file():
                file_size_mb = round(float(p.stat().st_size) / (1024.0 * 1024.0), 2)

        return {
            "db_path": ":memory:" if self._db_path == ":memory:" else Path(self._db_path).name,
            "file_size_mb": file_size_mb,
            "table_counts": counts,
        }

    def query_recent_forecasts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent grouped model forecast runs ordered newest first."""
        with self._write_lock:
            cur = self._conn.cursor()
            try:
                rows = cur.execute(
                    """
                    SELECT run_id, symbol, timeframe, model_id, model_version, device,
                           COUNT(*) AS horizon_steps,
                           MAX(latency_ms) AS latency_ms,
                           MAX(vram_peak_mb) AS vram_peak_mb,
                           MAX(created_at) AS created_at
                    FROM forecast_logs
                    GROUP BY run_id, symbol, timeframe, model_id, model_version, device
                    ORDER BY MAX(created_at) DESC
                    LIMIT ?
                    """,
                    [int(limit)],
                ).fetchall()
                out: list[dict[str, Any]] = []
                for (
                    run_id,
                    sym,
                    tf,
                    model_id,
                    model_ver,
                    device,
                    steps,
                    latency_ms,
                    vram_mb,
                    created_at,
                ) in rows:
                    out.append(
                        {
                            "run_id": str(run_id),
                            "symbol": str(sym),
                            "timeframe": str(tf),
                            "model_id": str(model_id),
                            "model_version": str(model_ver),
                            "device": str(device),
                            "horizon_steps": int(steps),
                            "latency_ms": round(float(latency_ms or 0.0), 2),
                            "vram_peak_mb": round(float(vram_mb or 0.0), 2),
                            "created_at": pd.to_datetime(created_at, utc=True).isoformat() if created_at else None,
                        }
                    )
                return out
            finally:
                cur.close()


def persist_forecast_responses(
    db: Any,
    run_id: str,
    symbol: str,
    timeframe: str,
    anchor_timestamp: Any,
    responses: list[Any],
) -> int:
    """Serialize UMAC PredictResponse objects into forecast_logs rows and persist via DuckDBStore."""
    if db is None or not responses:
        return 0
    rows: list[dict[str, Any]] = []
    for resp in responses:
        fc_id = f"{run_id}-{resp.model_id}"
        for idx, q in enumerate(resp.quantiles):
            vol = (
                float(resp.volatility_forecast[idx])
                if (resp.volatility_forecast and idx < len(resp.volatility_forecast))
                else None
            )
            rows.append(
                {
                    "forecast_id": fc_id,
                    "run_id": run_id,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "model_id": resp.model_id,
                    "model_version": resp.model_version,
                    "adapter_type": resp.adapter_type,
                    "anchor_timestamp": anchor_timestamp,
                    "step": q.step,
                    "target_timestamp": q.timestamp,
                    "point": float(q.point),
                    "q10": float(q.q10),
                    "q25": float(q.q25),
                    "q50": float(q.q50),
                    "q75": float(q.q75),
                    "q90": float(q.q90),
                    "volatility": vol,
                    "latency_ms": float(resp.latency_ms),
                    "vram_peak_mb": float(resp.vram_peak_mb),
                    "device": resp.device,
                }
            )
    if not rows:
        return 0
    if hasattr(db, "upsert_forecast_logs"):
        return int(db.upsert_forecast_logs(rows))
    return 0
