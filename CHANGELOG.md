# Changelog

本檔案記錄 `market-terminal` 各版本的重要更新；完整文件站版本請參閱 [docs/changelog.md](docs/changelog.md)。

---

## [2026-12-09]

### Added
- **股價淨值比（PB）估值副圖與反推指標**：新增 `calcPBValuation` 計算引擎與獨立 PB 副圖（支援日K與週／月K），繪製歷史 PB、EMA 均線、`±1 SD / ±2 SD` 估值軌道與目標 PB 反推合理價，並支援於「參數」輸入目標 PB 與手動淨值（BVPS）覆寫；後端 `/api/fundamentals` 同步擴充 `priceToBook` 與 `bookValue` 欄位，補齊四語系字典鍵值與 `tests/test_pb_valuation.py` 測試。
- **跨系統換行符規範**：新增 `.gitattributes` 統一文字檔為 LF（`.bat`/`.cmd`/`.ps1` 維持 CRLF），消除跨環境假性差異。

### Removed
- **清理未使用之 `advisor` 模組**：移除未經主終端前端與 `server.py` 呼叫的 `forecast_engine/gateway/api/advisor.py`、`forecast_engine/gateway/core/advisor.py` 及其路由掛載。

---

## [2026-12-06]

### Added
- **四語系即時切換引擎（Zero-Dep i18n）**：新增 `site/public/i18n.js` 與四語系翻譯字典 `site/public/locales/{zh-Hant,en,ja,zh-Hans}.json`，支援透過 URL `?lang=`、`localStorage`、瀏覽器語系自動偵測，並可從左側欄地球圖示選單或「風格與 K 棒」即時切換；新增 `scripts/extract-i18n.mjs --check` 確保鍵值 100% 齊備，以及 `tests/test_i18n_server.py`、`tests/test_i18n_ui.mjs`。
- **多語系 SEO 與安全靜態端點**：`server.py` 新增嚴格白名單驗證之 `GET /locales/{lang}.json`、`GET /robots.txt` 與 `GET /sitemap.xml`（含 `hreflang` 與 JSON-LD 結構化資料）。
- **自選股重大新聞抽屜**：新增 `watchlist_news.py` 與 `site/public/watchlist-news.js`，提供 `GET /api/watchlist/news` 與 `POST /api/watchlist/news/translate`。彙整 Yahoo Finance 與 Google News RSS、跨來源 URL／48 小時窗口內標題相似度去重、主流財經媒體優先排序與多語關鍵字重大事件分類，並支援市場／個股／時間窗／重大事件篩選、免費即時翻譯、12 分鐘新鮮快取與 2 小時逾時舊資料保留；區分 `NewsSourceError` 來源失敗降級與單純無新聞回應。
- **操作短片與 Read the Docs 升級**：新增 `docs/i18n-and-interface.md`、`docs/video-walkthroughs.md`、Bloomberg 風格客製化 Read the Docs 元件（Grid Cards、多系統分頁教學與互動短片播放）及 4 部功能操作短片。

### Changed
- **日／週／月 K 線十字線連動移至左側圖示列**：頂部工具列精簡版面，`#btnCrosshairSync` 移至左側欄底部，點擊彈出「垂直連動 / 水平連動」快速開關。
- **左側欄改為浮層抽屜**：固定在 30px 圖示列，展開時以 222px 抽屜浮出覆蓋圖表（含右側邊框與陰影），不再推擠主內容寬度。
- **配色與 K 棒設定移至左側欄**：頂部工具列移除 `Bloomberg / TradingView / Binance / IBKR`、`綠漲紅跌 / 紅漲綠跌`、`實心 / 空心` 三組按鈕，改集中到左側欄「風格與 K 棒」頁籤（兩欄按鈕格），頂部僅保留狀態儲存與閃爍模式。

---

## [2026-12-03]

### Added
- **日／週／月 K 線十字線連動（垂直 & 水平獨立切換）**：頂部工具列新增 `垂直連動`（日期對齊週／月 K）與 `水平連動`（價位對齊）開關（支援 `localStorage` 與工作區狀態儲存／還原），移動任一圖表游標時同步顯示另一圖表對應日期與價格水準。
- **獨立記帳雙分頁、快照時光機與跨年度月變化熱力矩陣**：
  - 記帳工作區拆分 **`總覽 Overview`** 與 **`快照與年度 Snapshots · 時光機`** 雙分頁，保留總覽配置並集中歷史淨值與年度分析。
  - **資產快照歷史走勢圖**：支援個股獨立分色堆疊區域圖、`日 / 週 / 月` 粒度切換與 `1M / 3M / 6M / YTD / 1Y / ALL` 區間篩選，並附黃色虛線標示時光機游標位置。
  - **時光機時間軸與 A → B 雙期比較**：支援拖動歷史日期、快速跳轉（`去年底` / `YTD 起點` / `LIVE 最新`）與 **`釘選基準日 A`**，於唯讀快照卡比較 `A → B` 資產、股票／現金與各標的權重變化。
  - **跨年度月變化熱力矩陣**：單表呈現 `1月~12月` 漲跌幅熱力格及年度 `期初 / 期末 / 年變化 / 現金比`，點擊任一月份格立即將時光機定位至該月底快照。
  - **手動補登與刪除快照**：擴充快照資料模型（`totalStockTwd`、`totalCashTwd`、`totalCostBasisTwd`、`unrealizedPlTwd`、`fxRates`、`note`），支援補登歷史快照、單列刪除與 15 個月跨年度 Demo 資料。
- **價格每 10 分鐘自動整理**：於 `site/public/app.js` 與 `site/public/portfolio-ui.js` 新增 10 分鐘定時刷新，同步更新跨資產報價條、總經指標、自選股、當前標的日／週 K 線（保留縮放視角與畫線）及投資組合持股報價。
- **Read the Docs 文件站與常見問題**：新增 `.readthedocs.yaml`、`mkdocs.yml`、`docs/requirements.txt`、`docs/index.md`、`docs/faq.md`（包含資料來源、更新頻率、4 模型與 MC 輸入／輸出／GitHub Source、以及 `MU` / `SNDK` 價格與拆股說明）與 `docs/changelog.md`。
- **關閉自動啟動選項**：`server.py` 新增 `--no-models` 參數，與 `start_platform.ps1 -NoModels`、`start.sh --no-models` 一致。

### Changed
- **預測引擎自動啟動與自動串流**：`server.py` 啟動與前端開啟頁面時自動喚起 QuantGlass 4 模型服務，就緒後自動對當前標的串流預測；修正虛擬環境路徑解析優先順序（內嵌 `forecast_engine/` 優先，未安裝時自動回退至 `../price_prediction`）。
- **文件同步**：更新 `README.md` 與 `docs/data-sources-and-api.md`。

### Fixed
- **美債 10Y-2Y 利差讀取失敗**：將停用的美國財政部舊 CSV URL（HTTP 404）更換為現行官方 `par-yield-curve-rates-{year}.csv` 與 `current-month.csv` 端點，並保留 `Yahoo ^TNX/2YY=F` 備援。

---

## [2026-12-02]

### Added
- 公開版初始發布（`b15d5cb`、`5fa853e`）：零依賴 `server.py`、Lightweight Charts 雙欄看盤終端、QuantGlass 4 模型 SSE 預測與本地 GBM 蒙地卡羅備援、四市場獨立記帳與再平衡、跨平台一鍵啟動腳本（Windows / macOS / Linux）與實機畫面／導覽影片。
