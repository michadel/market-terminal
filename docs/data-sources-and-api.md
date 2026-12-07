# 資料來源與 HTTP API 規格

[← 返回文件首頁](index.md)

後端伺服器 `server.py` 預設監聽 `http://localhost:4173`（支援 IPv4/IPv6 Dual-Stack），全數採用 Python 標準函式庫實作市場資料代理、TTL 記憶體快取與本地 JSON 持久化；前端另設每 **10 分鐘**自動刷新機制，定時同步跨資產報價條、總經指標、自選股、當前標的 K 線與投資組合報價。

---

## 1. 上游資料來源與快取策略

| 資料類別 | 上游來源 | 快取 TTL | 失敗重試 / 備援機制 |
| :--- | :--- | :---: | :--- |
| 個股 / 指數 K 線與報價 | Yahoo Finance v8 Chart API (`query1` / `query2`) | `60 秒` | 台股自動探測 `.TW` 與 `.TWO`；日股支援 `.T` / `.JP` / `TYO:`；別名如 `TXF` → `^TWII`、`SPX` → `^GSPC` |
| 基本面與分析師目標價 | Yahoo Finance `quoteSummary` (Crumb 認證) | `6 小時` | 失敗快取 `10 分鐘`；若可用則透過 `forecast_engine/.venv-gateway` 呼叫 `yfinance` 備援 |
| 台股融資餘額 | FinMind API（大盤與個股日頻） | `6 小時` | 失敗快取 `10 分鐘` |
| 美股融資餘額 | FINRA Margin Statistics (XLSX / HTML 月頻) | `6 小時` | 失敗快取 `10 分鐘`；對齊日K時間軸 |
| CNN 恐懼與貪婪指數 | CNN DataViz JSON | `5 分鐘` | 含歷史序列與前收 / 1W / 1M 比較 |
| Fed 鷹鴿指數 | `ocmacro.com` JSON | `5 分鐘` | 包含 `-10`（鴿）至 `+10`（鷹）評分、流量與分歧度 |
| 美債 10Y-2Y 利差 | 美國財政部 Par Yield Curve CSV (`par-yield-curve-rates-{year}.csv` + `current-month.csv`) | `5 分鐘` | 備援 Yahoo Finance `^TNX` 與 `2YY=F` |
| USD/TWD 匯率 | Yahoo Finance `TWD=X` | `60 秒` | 同步供應總經面板與獨立記帳匯率換算 |
| OpenRouter 用量 | OpenRouter 全球週 Token 排名 API | `5 分鐘` | 週流量、4 週趨勢與龍頭模型 |

---

## 2. HTTP API 端點一覽

### 2.1 市場行情與指標

| 方法 | 路徑 | 查詢參數 | 說明 |
| :---: | :--- | :--- | :--- |
| `GET` | `/api/health` | — | 回傳 `{ ok, cacheEntries, ttl }` 健康狀態 |
| `GET` | `/api/chart` | `symbol`、`interval` (`1d` \| `1wk` \| `1mo`)、`range` (`1mo` \| `3mo` \| `6mo` \| `1y` \| `2y` \| `5y` \| `10y` \| `ytd` \| `max`) | 取得正規化 OHLCV K 線資料 |
| `GET` | `/api/quotes` | `symbols`（逗號分隔，最多 `40` 檔） | 平行批次查詢即時報價（`ThreadPoolExecutor(8)`） |
| `GET` | `/api/fundamentals` | `symbol` | 取得 Trailing PE、Forward PE、TTM/Fwd EPS 與分析師目標價 |
| `GET` | `/api/margin` | `symbol` | 取得台股（FinMind）或美股（FINRA）融資餘額序列與一／二階導數 |
| `GET` | `/api/macro` | — | 平行彙整 5 項總經指標快照 |
| `GET` | `/api/fib-entry` | `symbol`、`target_price`（選填）、`base_price`（選填） | 優先代理 QuantGlass 計算斐波那契參考開倉價；離線時使用本地純標準庫運算 |

### 2.2 QuantGlass AI 預測引擎

| 方法 | 路徑 | 參數 / Body | 說明 |
| :---: | :--- | :--- | :--- |
| `GET` | `/api/qg/health` | — | 探測 Gateway (`:8800`) 與 3 個 Worker (`:8002`、`:8004`、`:8006`) 在線狀態、啟動進度與虛擬環境就緒旗標 (`venvReady`) |
| `POST` | `/api/qg/start` | — | 依序啟動缺失的 QuantGlass Worker 與 Gateway 子程序 |
| `GET` | `/api/qg/forecast/stream` | `symbol`、`timeframe` (`1m` \| `5m` \| `15m` \| `1h` \| `4h` \| `1d`)、`horizon` (`1–256`)、`model_ids`、`live` (`true` \| `false`) | SSE 串流轉發 Gateway `/api/forecast/stream`（`text/event-stream`） |

### 2.3 獨立記帳與工作區持久化

| 方法 | 路徑 | 參數 / Body | 說明 |
| :---: | :--- | :--- | :--- |
| `GET` | `/api/portfolio` | — | 讀取 `portfolio_ledger.json`（檔案不存在時回傳預設空帳本） |
| `POST` | `/api/portfolio` | JSON Ledger Body | 驗證並寫入 `portfolio_ledger.json`（含擴充每日快照欄位 `totalStockTwd`、`totalCashTwd`、`totalCostBasisTwd`、`unrealizedPlTwd`、`fxRates`、`note`） |
| `GET` | `/api/portfolio/resolve` | `symbol`、`market` (`AUTO` \| `TW` \| `TWO` \| `US` \| `JP`) | 自動解析標的市場別與最新參考價 |
| `POST` | `/api/portfolio/quotes` | JSON 持股／幣別清單 | 批次抓取記帳標的報價與 `USD/TWD`、`JPY/TWD` 匯率 |
| `GET` | `/api/watchlist` | — | 讀取 `watchlist.json`（範例見 `examples/watchlist.example.json`） |
| `POST` | `/api/watchlist` | `{ symbol, name? }` | 新增自選股至 `watchlist.json` |
| `DELETE` | `/api/watchlist` | `?symbol=<SYM>` 或 JSON Body | 自 `watchlist.json` 移除指定標的 |
| `GET` | `/api/state` | — | 讀取 `saved_state.json`（圖表佈局、十字線連動設定、畫線、主題與指標參數） |
| `POST` | `/api/state` | JSON State Body | 儲存工作區狀態至 `saved_state.json` |
| `DELETE` | `/api/state` | — | 清除 `saved_state.json` |
| `POST` | `/api/shutdown` | `{ "confirm": true }` | 安全關閉所有由終端啟動的 QuantGlass 子程序並終止 `server.py` |
