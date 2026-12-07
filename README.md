<p align="center">
  <img src="docs/assets/hero-banner.png" alt="market-terminal 跨資產 K 線預測與艙位決策終端" width="100%" />
</p>

<h1 align="center">market-terminal / 跨資產決策終端</h1>

<p align="center">
  零依賴 Python 標準庫核心 × TradingView Lightweight Charts｜整合 AI／蒙地卡羅 K 線預測、多市場獨立記帳與全球總經監控
</p>

<p align="center">
  <a href="https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip">
    <img src="https://img.shields.io/badge/%E2%AC%87%20%E4%B8%80%E9%8D%B5%E4%B8%8B%E8%BC%89%20ZIP%EF%BC%88%E5%85%8D%E6%8C%87%E4%BB%A4%EF%BC%89-10B981?style=for-the-badge" alt="一鍵下載 ZIP（免指令）" />
  </a>
  <a href="#快速開始免指令3-步驟即開">
    <img src="https://img.shields.io/badge/%E5%BF%AB%E9%80%9F%E9%96%8B%E5%A7%8B-3%20%E6%AD%A5%E9%A9%9F%E5%8D%B3%E9%96%8B-1F2937?style=for-the-badge" alt="快速開始" />
  </a>
  <a href="#實機畫面">
    <img src="https://img.shields.io/badge/%E5%AF%A6%E6%A9%9F%E7%95%AB%E9%9D%A2-4%20%E7%B5%84%E6%88%AA%E5%9C%96-1F2937?style=for-the-badge" alt="實機畫面" />
  </a>
  <a href="https://market-terminal.readthedocs.io/zh-tw/latest/">
    <img src="https://img.shields.io/badge/%E6%8A%80%E8%A1%93%E6%96%87%E4%BB%B6-Read%20the%20Docs-1F2937?style=for-the-badge" alt="技術文件" />
  </a>
  <a href="https://market-terminal.readthedocs.io/zh-tw/latest/faq/">
    <img src="https://img.shields.io/badge/%E5%B8%B8%E8%A6%8B%E5%95%8F%E9%A1%8C-FAQ-1F2937?style=for-the-badge" alt="常見問題 FAQ" />
  </a>
  <a href="CHANGELOG.md">
    <img src="https://img.shields.io/badge/%E6%9B%B4%E6%96%B0%E6%97%A5%E8%AA%8C-Changelog-1F2937?style=for-the-badge" alt="更新日誌" />
  </a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Core-Zero%20Dependencies-0F766E" alt="Zero-Dep Core" />
  <img src="https://img.shields.io/badge/AI%20Engine-4%20Models%20(QuantGlass)-7C3AED" alt="4-Model AI Engine" />
  <img src="https://img.shields.io/badge/Markets-TW%20%7C%20TWO%20%7C%20US%20%7C%20JP-1D4ED8" alt="TW/US/JP Multi-Market" />
  <img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License" />
</p>

---

## 動態操作預覽

<p align="center">
  <img src="docs/assets/demo-preview.gif" alt="Market Terminal 實機操作預覽" width="100%" />
</p>

<p align="center">
  ▶ <a href="docs/assets/demo-walkthrough.mp4"><b>觀看高畫質示範影片（MP4）</b></a>
</p>

---

## 快速開始（免指令，3 步驟即開）

僅需系統預裝 **Python 3.10+**，不需安裝任何第三方套件即可啟動完整終端、K 線與本地蒙地卡羅預測：

1. **一鍵下載**：點擊上方綠色 **[⬇ 一鍵下載 ZIP（免指令）](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip)**（或點頁面右上角 `Code` → `Download ZIP`）並解壓縮。
2. **雙擊啟動**：
   - **Windows**：雙擊資料夾內的 **`start.bat`**
   - **macOS**：雙擊資料夾內的 **`start.command`**（首次若受系統安全阻擋，右鍵 →「打開」即可）
   - **Linux**：執行 `./start.sh`
3. **開始看盤**：瀏覽器會自動開啟 `http://localhost:4173`，即可即時查價、疊加預測區間與管理多市場艙位。

> 若電腦尚未安裝 Python，`start.bat` 會自動顯示下載連結與一鍵安裝指令提示。

<details>
<summary>開發者指令啟動（Git / CLI）</summary>

```bash
git clone https://github.com/ricky5932TW/market-terminal.git
cd market-terminal
python server.py --port 4173
```

</details>

<details>
<summary>進階選配：啟用 4 模型 AI 預測引擎（QuantGlass）</summary>

若需啟用 `kronos-small`、`darts-conformal`、`neuralforecast-nhits`、`autogluon-tabular` 串流預測，請先建立 4 組獨立虛擬環境（有 `uv` 自動加速，無 `uv` 自動回退至 `python -m venv` + `pip`）：

- **Windows (PowerShell)**：
  ```powershell
  .\forecast_engine\scripts\setup_models.ps1
  # 若無 NVIDIA GPU 可加掛 CPU 模式：
  # .\forecast_engine\scripts\setup_models.ps1 -CpuOnly
  ```
  安裝後直接以 `start.bat` / `start.command` / `./start.sh` 或 `python server.py` 啟動時，系統會**自動於背景喚起** 4 個模型 Worker（`:8002`、`:8004`、`:8006`）與 Gateway（`:8800`），開啟頁面後自動串流預測；若需獨立啟動模型服務可執行 **`start_models.bat`**（Windows）或 **`./start_models.sh`**（macOS / Linux），若想停用自動啟動可加上 `--no-models`（PowerShell 為 `-NoModels`）。

- **macOS / Linux**：
  ```bash
  chmod +x forecast_engine/scripts/setup_models.sh start_models.sh
  ./forecast_engine/scripts/setup_models.sh
  ./start_models.sh
  ```

</details>

---

## 核心特色

1. **預測模組 × K 棒同圖整合**
   - **QuantGlass 4 模型自動啟動與 SSE 串流**：偵測到 4 模型虛擬環境齊備時，後端與前端會自動喚起 Gateway (`:8800`) 並並行串流 K 棒基礎模型（`kronos-small`、`darts-conformal`）與總經／表格模型（`neuralforecast-nhits`、`autogluon-tabular`），支援 `10D / 20D / 30D / 60D / 90D` 預測天期並直接疊加於日／週／月 K 線右側。
   - **本地蒙地卡羅備援**：AI 引擎未啟動或手動切換 `MC` 時，於瀏覽器端依 `HV20` / `HV60` 波動率執行幾何布朗運動（GBM，`500 / 1000 / 2000` 條路徑）模擬，輸出 `q10–q90` 分位數扇形區間與終值直方圖。
   - **開倉價斐波那契參考**：結合 1 年起漲低點（Fib `0.0`）與分析師目標價／自訂目標價（Fib `1.0`），計算多層級斐波那契回撤與延伸網格並標記於主圖。

2. **多市場獨立記帳與艙位管理**
   - **跨市場計價**：原生支援 `TW`（TWD）、`TWO`（TWD）、`US`（USD）、`JP`（JPY，預設最小交易單位 `100` 股），自動抓取即期匯率與收盤報價並統一換算為 TWD 總資產與未實現損益。
   - **目標權重與再平衡試算**：設定各標的與現金目標權重、偏離警示閾值，依市場最小交易股數計算整股買賣建議與金額缺口。
   - **雙分頁快照時光機與跨年度熱力矩陣**：自動記錄每日淨值與各標的／現金權重至 `portfolio_ledger.json`，並提供 `總覽`／`快照與年度` 雙分頁、`日/週/月` × `1M–ALL` 堆疊走勢圖、時光機回放（含 `A → B` 雙期基準比較）、跨年度月變化熱力矩陣，以及手動補登／刪除快照。

3. **跨資產與總經監控（每 10 分鐘自動整理）**
   - **即時總經儀表板**：整合 CNN 恐懼與貪婪指數、Fed 鷹鴿指數（ocmacro）、美國財政部 10Y-2Y 利差、USD/TWD 匯率與 OpenRouter 全球週 Token 用量，支援點擊展開歷史與一／二階導數深度檢視。
   - **10 分鐘自動刷新**：前端每 10 分鐘自動同步跨資產報價條、總經指標、自選股、當前標的日／週 K 線（保留縮放視角與畫線）及投資組合持股報價。
   - **雙欄 K 線與十字線連動**：日K 搭配週K／月K 支援 **`垂直連動`**（日期對齊）與 **`水平連動`**（價位對齊）獨立開關，內建 MA、VMA、Bollinger Bands、VWAP、MACD、RSI，以及 LIQ（流動性掃單）、SR/VP（籌碼分佈與動態支撐壓力）、SMV（異常量能）、PE 估值反推與台／美股融資餘額。

---

## 實機畫面

| 總覽終端：K 線 × 預測扇形區間 | 日 K 放大：多指標與開倉價網格 |
| :---: | :---: |
| ![總覽終端與預測上圖](docs/assets/screen-terminal-forecast.png) | ![日 K 放大與指標疊加](docs/assets/screen-kbar-zoom.png) |
| **多市場艙位管理與再平衡試算** | **TradingView 配色 × 總經深度檢視** |
| ![多市場投資組合管理](docs/assets/screen-portfolio.png) | ![總經指標深度檢視](docs/assets/screen-theme-macro.png) |

---

## 基本用法

1. **查詢標的與自選股**：於頂部搜尋列輸入代碼（例如 `2330`、`NVDA`、`7203.T`、`^TWII`）並按 `GO`，或從左側自選股清單（範例見 `examples/watchlist.example.json`）點擊切換。
2. **切換技術指標與畫線**：於日K／週K／月K 上方工具列開關 `MA`、`BB`、`VWAP`、`開倉價`、`預測`、`MACD`、`RSI`、`LIQ`、`SR/VP`、`SMV`、`PE`、`融資`，並使用左側繪圖列進行趨勢線、水平線、區間框與量測尺標註。
3. **執行價格預測並上圖**：於右下預測面板選擇天期（`10D–90D`），點擊「執行」串流 QuantGlass 4 模型結果（離線時點擊 `MC` 切換本地 GBM 模擬），再開啟「上圖」即可於 K 線右側檢視分位數扇形區間。
4. **管理多市場投資組合**：點擊左側欄「獨立記帳 / 投資組合」切換至記帳工作區（資料結構範例見 `examples/portfolio_ledger.example.json`），新增 `TW / TWO / US / JP` 持股與現金餘額、更新報價並檢視再平衡建議。

---

## 詳細文件

本專案文件已託管於 **[Read the Docs 線上文件站](https://market-terminal.readthedocs.io/zh-tw/latest/)**（MkDocs Material，設定檔見 `.readthedocs.yaml` 與 `mkdocs.yml`），亦可直接於 GitHub 瀏覽：

| 文件 | 說明 |
| :--- | :--- |
| [文件站首頁](https://market-terminal.readthedocs.io/zh-tw/latest/) | Read the Docs 線上文件站總覽與快速導覽（GitHub 原始檔：[docs/index.md](docs/index.md)） |
| [常見問題（FAQ）](https://market-terminal.readthedocs.io/zh-tw/latest/faq/) | 免數據源／免下載歷史資料、Pine Script 與自寫指標、交易所連線、`F11` 全螢幕排版、4 模型來源與 `MU` / `SNDK` 拆股說明 |
| [更新日誌（CHANGELOG）](CHANGELOG.md) | 版本演進、功能新增與問題修復紀錄（文件站版：[docs/changelog.md](docs/changelog.md)） |
| [預測引擎與開倉模型](docs/forecast-engine.md) | QuantGlass Gateway / Worker 架構、4 模型規格、SSE 串流協議、本地 GBM 蒙地卡羅與斐波那契開倉邏輯 |
| [多市場獨立記帳與再平衡](docs/portfolio-management.md) | 帳本 Schema、跨市場幣別換算、目標權重偏離度、整股再平衡演算法與每日淨值快照 |
| [圖表系統與技術指標](docs/charting-and-indicators.md) | Lightweight Charts 雙欄聯動、內建指標與 Pine 風格疊加層（LIQ / SR/VP / SMV / PE / 融資）、繪圖工具與配色 |
| [資料來源與 HTTP API 規格](docs/data-sources-and-api.md) | Yahoo Finance / 美國財政部 / FinMind / FINRA 等資料管線、TTL 快取與完整 REST / SSE API 參考 |
| [系統架構與部署指南](docs/architecture.md) | 零依賴後端、子程序生命週期、環境變數優先順序、啟動腳本與目錄結構 |

---

> **免責聲明**：本專案僅供市場研究、技術驗證與個人記帳用途，所有預測模型輸出與指標訊號均不構成任何投資建議。

採用 [MIT License](LICENSE) 授權。
