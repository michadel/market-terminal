# 常見問題（FAQ）

[← 返回文件首頁](index.md)

---

## 1. 資料來源總覽

所有市場行情與總經資料皆由後端 `server.py` 透過 Python 標準庫即時向公開上游端點抓取並快取，無需付費 API Key 即可使用：

| 資料項目 | 主要上游來源 | 備援 / 補充機制 |
| :--- | :--- | :--- |
| **個股 / 指數 / 加密貨幣 K 線與報價** | Yahoo Finance v8 Chart API (`query1` / `query2`) | 台股自動探測 `.TW` → `.TWO`；日股支援 `.T` / `.JP` / `TYO:`；別名自動對應（如 `TXF` → `^TWII`、`SPX` → `^GSPC`） |
| **基本面與分析師目標價** | Yahoo Finance `quoteSummary`（Crumb 認證） | 若 `forecast_engine/.venv-gateway` 可用，自動以 `yfinance` 作為備援 |
| **美債 10Y-2Y 利差** | 美國財政部官方 Par Yield Curve CSV（`par-yield-curve-rates-{year}.csv` 與 `current-month.csv`） | 官方端點異常時自動切換 Yahoo Finance `^TNX` 與 `2YY=F` 計算 |
| **USD/TWD 與多幣別匯率** | Yahoo Finance (`TWD=X`、`JPY=X`、`JPYTWD=X`) | 同步供應總經面板與多市場獨立記帳換算 |
| **CNN 恐懼與貪婪指數** | CNN DataViz JSON (`production.dataviz.cnn.io`) | 含歷史序列與前收 / 1W / 1M 比較 |
| **Fed 鷹鴿指數** | `ocmacro.com` JSON | 提供 `-10`（極鴿）至 `+10`（極鷹）評分、流量與分歧度 |
| **OpenRouter 全球 AI 用量** | OpenRouter Public Rankings API | 週 Token 總量、4 週趨勢與龍頭模型市佔 |
| **台股融資餘額** | FinMind API（大盤與個股日頻） | 對齊日 K 時間軸並計算一／二階導數 |
| **美股融資餘額** | FINRA Margin Statistics（XLSX / HTML 月頻） | 對齊日 K 時間軸與歷史序列 |
| **自選股重大新聞** | Yahoo Finance `/v1/finance/search` + Google News RSS | 依市場語系抓取、跨來源去重、主流媒體優先；詳見 [自選股重大新聞](watchlist-news.md) |
| **新聞標題 / 摘要翻譯** | Google Translate 公開端點（免 API Key） | 成功結果快取 12 小時；失敗時保留原文 |

---

## 2. 更新頻率與快取策略

### 2.1 前端自動更新（瀏覽器端）

| 項目 | 自動更新頻率 | 說明 |
| :--- | :---: | :--- |
| **市場價格與總經全景** | **每 10 分鐘** | 自動刷新頂部跨資產報價條、總經指標、左側自選股、當前標的日／週 K 線（保留縮放視角與畫線，不中斷預測串流）與投資組合持股報價 |
| **系統健康狀態燈號** | **每 30 秒** | 檢查行情／總經／預測服務連線與資料新鮮度（綠色正常、琥珀過舊、紅色備援／異常） |
| **4 模型啟動輪詢** | **每 2.5 秒** | 僅在啟動 QuantGlass 期間輪詢，4 模型全數就緒後即停止輪詢並自動觸發預測串流 |

### 2.2 後端快取 TTL（`server.py`）

| 資料類別 | 成功快取 TTL | 失敗負快取 TTL |
| :--- | :---: | :---: |
| 個股 / 指數 K 線、即時報價、`USD/TWD` 匯率 | `60 秒` | 不快取（即時重試） |
| 總經 5 項指標（CNN、Fed 鷹鴿、美債 10Y-2Y、OpenRouter） | `5 分鐘` | 不快取（即時重試） |
| 基本面（PE / EPS）、分析師目標價、台美股融資餘額 | `6 小時` | `10 分鐘` |
| 自選股新聞（每個標的） | `12 分鐘` | 2 小時內舊快取可暫時沿用並標記 `stale` |
| 新聞標題 / 摘要翻譯 | 成功結果 `12 小時`（最多 2,000 筆） | 不快取失敗結果，顯示原文 |

---

## 3. AI 預測模型簡介（輸入、輸出與 GitHub Source）

QuantGlass 預測引擎將 4 個異質模型分為 **K 棒組**（純價格／技術序列）與 **總經組**（價格＋總經／跨資產外生變數），並於兩者離線或手動切換時提供 **本地蒙地卡羅（GBM）** 零依賴備援。

### 3.1 `kronos-small`（K 棒組 · K 線基礎模型）

- **輸入**：歷史 OHLCV K 線（開、高、低、收、成交量，最長 `max_context: 256` 根）與對應時間戳記。
- **輸出**：透過自回歸採樣 `sample_count: 64` 條未來路徑（`temperature: 1.0`、`top_p: 0.9`），依步階彙整為 `point` 與 `q10 / q25 / q50 / q75 / q90` 分位數價格。
- **GitHub Source**：[shiyu-coder/Kronos](https://github.com/shiyu-coder/Kronos)（模型權重：[NeoQuasar/Kronos-small](https://huggingface.co/NeoQuasar/Kronos-small)）

### 3.2 `darts-conformal`（K 棒組 · 共形分位數迴歸）

- **輸入**：歷史收盤價時間序列（最長 `context_length: 1024` 根、`lags: 32`、校準視窗 `cal_length: 96` 根）。
- **輸出**：以 `ConformalQRModel` + `QuantileLinear` 進行共形校準（Conformal Prediction），輸出覆蓋率一致的 `point` 與 `q10 / q25 / q50 / q75 / q90` 區間帶。
- **GitHub Source**：[unit8co/darts](https://github.com/unit8co/darts)

### 3.3 `neuralforecast-nhits`（前端顯示 `xLSTM`，總經組 · 深度學習時序模型）

- **輸入**：歷史價格序列（`context_length: 1024`、`input_size: 96`）搭配總經／跨資產外生變數（美債利差、IG/HY OAS、VIX、S&P 500 / RSP / NDX100 / 黃金 / 原油報酬、CPI / PPI YoY、市場 PE 等）。
- **輸出**：以 2 層 `mLSTM` 骨幹（`xlstm_backbone: mLSTM`、`xlstm_n_blocks: 2`）訓練並開啟共形校準（`use_conformal: true`），輸出 `point` 與 `q10–q90` 分位數路徑。
- **GitHub Source**：[Nixtla/neuralforecast](https://github.com/Nixtla/neuralforecast)（xLSTM 架構參考：[NX-AI/xlstm](https://github.com/NX-AI/xlstm)）

### 3.4 `autogluon-tabular`（總經組 · 表格集成學習）

- **輸入**：嚴格因果（Strictly Causal）OHLC 技術特徵與 12 項總經／跨資產外生變數及其一／二階導數（`context_length: 512`），依對數間隔 Anchor-Horizon 展開訓練 LightGBM、CatBoost、XGBoost、ExtraTrees 與 RandomForest 分位數模型。
- **輸出**：經 Split-CQR 殘差校準與 PCHIP 單調平滑插值後的 `point` 與 `q10–q90` 分位數路徑。
- **GitHub Source**：[autogluon/autogluon](https://github.com/autogluon/autogluon)

### 3.5 本地蒙地卡羅備援（GBM，瀏覽器零依賴）

- **輸入**：最新現價 `spot`、歷史年化波動率（`HV20` 或 `HV60`，下限 `5%`）、估計年化漂移率與模擬路徑數（`500 / 1000 / 2000`）。
- **輸出**：純瀏覽器端計算的 `P10 / P25 / P50 / P75 / P90` 分位數扇形與 18 組終值機率分佈直方圖。

---

## 4. 常見價格與操作問答

### Q1：需要自備數據來源嗎？需要自己先下載歷史資料嗎？

**不需要。** 不必自備付費數據源或 API Key，也不需要手動下載歷史 CSV 資料。啟動 `server.py` 後，後端會透過免費公開上游（Yahoo Finance v8、美國財政部殖利率曲線、CNN、ocmacro、OpenRouter、FinMind、FINRA）即時抓取 5～10 年歷史 K 線與總經序列並快取；前端也會每 **10 分鐘**自動刷新最新報價與 K 線。

### Q2：可以用 Pine Script 嗎？可以掛載自己寫的指標嗎？

- **無法直接貼上執行原生 Pine Script 語法**：前端圖表引擎採用開源的 **TradingView Lightweight Charts**，而非 TradingView 伺服器封閉的 Pine Script 執行環境。
- **支援自寫指標且無數量上限**：系統內建的進階結構指標（如 `LIQ` 流動性掃單、`SR/VP` 籌碼分佈與支撐壓力、`SMV` 異常量能等）皆是由 Pine 風格邏輯改寫為純 JavaScript。若想掛載自己原本用 Pine Script 寫的指標，只要將計算邏輯改寫（或交由 AI 轉寫）為 JavaScript 函式並加入 `site/public/charts.js`，即可透過 Lightweight Charts API 疊加繪製。

### Q3：可以直接連接交易所或券商下單嗎？

**目前不支援直接連交易所／券商下單。** 本工具定位為本地優先的看盤、研究、AI 預測與多市場獨立記帳／再平衡試算工作站，不接入任何交易 API 或券商金鑰，以確保資金與憑證安全；若有自動下單需求，需自行於後端擴充串接各券商或交易所 API。

### Q4：開啟頁面後畫面跑版或太擠怎麼辦？

終端採用高密度多欄儀表板排版，建議瀏覽器開啟 `http://localhost:4173` 後按 **`F11` 進入全螢幕模式**（macOS 為 `Control + Command + F`），即可獲得最佳顯示比例；也可點擊各圖表右上角的**「放大／還原」**按鈕切換為單欄大圖檢視。

### Q5：雙擊 `start.bat` 顯示 `Startup failed` 怎麼辦？

這與 `F11` 全螢幕無關，也不代表壓縮檔損壞，而是黑視窗在啟動階段就遇到環境問題（`See error above`）。Windows 最常見的原因有三個：

1. **未先完整解壓縮**：請勿直接在 `.zip` 壓縮檔預覽視窗內雙擊 `start.bat`，需先對壓縮檔按右鍵選擇**「解壓縮全部」**至一般資料夾，再執行資料夾內的 `start.bat`。
2. **尚未安裝 Python 3.10+ 或未加入 PATH**：前往 [python.org](https://www.python.org/downloads/) 下載安裝 Python 3.10 以上版本，安裝畫面最下方務必勾選 **`Add python.exe to PATH`**，安裝完成後重新雙擊 `start.bat`。
3. **被 Windows Microsoft Store 假捷徑攔截**：若已安裝 Python 仍失敗，請開啟 Windows「設定 → 應用程式 → 進階應用程式設定 → 應用程式執行別名」，將 `python.exe` 與 `python3.exe` 的開關關閉後再重試。

若仍無法啟動，請查看黑視窗中 `Startup failed` **上方幾行的實際錯誤訊息**進行排查。

### Q6：為什麼 `MU` 或 `SNDK` 的價格看起來異常？

經實測 Yahoo Finance 原始報價與 `server.py` 各端點（`build_quote`、`build_chart`、`fetch_fundamentals`、`build_fib_entry`、`_fetch_portfolio_instrument_quote`），**系統抓價本身並無錯誤**，價格皆直接反映真實市場變動與股票分割：

- **`MU` (Micron Technology)**：最新收盤價為 **$719.51**（前收 **$731.58**，`-1.65%`；2026-12-02 美股收盤），反映近期劇烈波動（11 月底曾回測 `$548.13`，今年高點曾達 `$1,213.56`），所有端點報價與基本面（TTM EPS `77.46`、Fwd EPS `203.9942`）皆與 Yahoo Finance 完全一致。
- **`SNDK` (Sandisk Corporation)**：最新收盤價為 **$90.07**（前收 **$93.87**，`-4.05%`）。價格看似落差大的主因是 **`SNDK` 於 2026-11-20 執行了 `8:1` 股票分割（1 股拆 8 股）**，股價從分割前約 `$720+` 調整至 `~$90`。Yahoo Finance v8 API 已將歷史 K 線依 `8:1` 完成分割還原（`events.splits` 為 `8:1`），因此圖表與即時報價均正確。
  - 若您在「獨立記帳／投資組合」記錄的是分割前買入的持股，請手動將 **`SNDK` 持股股數 ×8**、**成本均價 ÷8**，即可與分割後市價對齊。
  - 此外，舊版未開啟 10 分鐘自動重整時，久開的分頁也可能停留在舊報價；目前已內建每 10 分鐘自動整理。

### Q7：為什麼剛開啟頁面時預測面板先顯示「本地 MC」？

若已安裝 QuantGlass 4 模型虛擬環境，啟動 `server.py` 或開啟網頁時會**自動於背景喚起** 3 個 Worker 與 Gateway（首次載入模型權重與 PyTorch 通常需要數十秒，寬限期 `120` 秒）。在背景啟動完成前，介面會先以「本地蒙地卡羅（GBM）」保持圖表可用；當 4 個服務全部就緒，頁面會自動停止輪詢並開始串流當前標的的 AI 預測。

### Q8：如果暫時不想自動啟動 4 模型，該怎麼關閉？

在啟動指令加上停用參數即可只執行零依賴終端＋本地蒙地卡羅：

- **直接啟動 Python**：`python server.py --no-models`
- **Windows PowerShell**：`.\scripts\start_platform.ps1 -NoModels`
- **macOS / Linux**：`./start.sh --no-models`

### Q9：沒有 NVIDIA GPU 也可以使用 4 模型預測嗎？

可以。`forecast_engine/configs/models.registry.yaml` 中所有模型皆已設定 `allow_cpu_fallback: true`，無 CUDA GPU 時會自動降級至 CPU 執行；安裝環境時也可直接加上 `-CpuOnly`（Windows：`.\forecast_engine\scripts\setup_models.ps1 -CpuOnly`）以節省 PyTorch GPU 套件體積。

### Q10：報價是否包含盤前／盤後？如何手動立即重新整理？

系統預設查詢正規交易時段日／週／月 K 線（`includePrePost=false`）與 Yahoo `regularMarketPrice`。除了每 **10 分鐘**自動刷新外，也可隨時點擊頂部導覽列右側的**狀態膠囊 →「重整資料」**，或於投資組合工作區點擊**「更新報價」**立即同步。

### Q11：自選股重大新聞從哪裡開啟？需要 API Key 嗎？

展開左側欄並切換到 **「自選股」** 頁籤，點擊標題列右側的 **「重大新聞」** 即可開啟抽屜。新聞彙整自 Yahoo Finance 與 Google News RSS，翻譯使用 Google Translate 公開端點，**不需要任何付費或申請 API Key**，但需要網路連線。完整操作與篩選方式請參閱 [自選股重大新聞使用指南](watchlist-news.md)。

### Q12：新聞為什麼顯示「部分來源降級」或舊資料？

代表部分上游本次未能更新。可展開狀態膠囊查看降級來源並按 **「重試失敗來源」**；若系統仍有 2 小時內的新聞快取，會暫時沿用舊資料並標記，而不是清空整個新聞牆。若完全沒有新聞，可先確認自選股非空、時間範圍是否只有 `24h`、以及「僅看重大」是否過濾掉一般消息。

### Q13：新聞翻譯會不會外傳我的持股或帳本資料？

不會。新聞查詢只會送出被查詢的**股票代碼與名稱**；翻譯只會送出需要翻譯的**新聞標題或摘要文字**。投資組合帳本內容不會送給新聞或翻譯上游。若不希望某段摘要被送出，請不要啟動該則新聞的摘要翻譯。
