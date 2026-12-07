# 系統架構與部署指南

[← 返回文件首頁](index.md)

`market-terminal` 採「零依賴核心 + 可插拔 AI 預測引擎」的雙層本地架構，確保在僅有 Python 3.10+ 的乾淨環境下即可開箱執行，同時支援透過獨立虛擬環境擴展 4 模型分散式推理。

---

## 1. 整體架構圖

```mermaid
flowchart TB
    subgraph Browser["前端 (site/public/)"]
        HTML["index.html + styles.css"]
        APP["app.js (狀態 / 總經 / SSE 接收)"]
        CHARTS["charts.js (Lightweight Charts + Pine 疊加層)"]
        DATA["data.js (指標計算 + 本地 GBM MC)"]
        PF["portfolio-engine.js + portfolio-ui.js"]
    end

    subgraph Core["零依賴核心伺服器 (server.py :4173)"]
        HTTP["DualStackServer (ThreadingHTTPServer)"]
        PROXY["Yahoo / FinMind / FINRA / 財政部 / CNN / ocmacro 代理 + TTL 快取"]
        FIB["compute_fib_entry_local()"]
        PERSIST["JSON 持久化 (watchlist / portfolio_ledger / saved_state)"]
    end

    subgraph Engine["可選 AI 引擎 (forecast_engine/)"]
        GW["Gateway (:8800, .venv-gateway)"]
        WT["trainable_worker (:8002, .venv-trainable)"]
        WK["kronos_worker (:8004, .venv-kronos)"]
        WA["autogluon_worker (:8006, .venv-autogluon)"]
    end

    Browser <-->|"REST + SSE"| HTTP
    HTTP --> PROXY
    HTTP --> FIB
    HTTP --> PERSIST
    HTTP <-->|"可選代理 (:8800)"| GW
    GW --> WT
    GW --> WK
    GW --> WA
```

---

## 2. 目錄結構

```text
market-terminal/
├── server.py                         # 零依賴主伺服器（靜態檔案 + API 代理 + 子程序管理）
├── start.bat / start.sh              # Mode A：純終端一鍵啟動腳本
├── start_models.bat / start_models.sh # Mode B：終端 + 4 模型 AI 引擎一鍵啟動腳本
├── scripts/
│   ├── start_platform.ps1            # Windows 純終端 PowerShell 啟動器
│   └── start_models.ps1              # Windows 全模型 PowerShell 啟動器
├── site/public/                      # 前端靜態資源（無需建置步驟）
│   ├── index.html
│   ├── styles.css
│   ├── app.js
│   ├── charts.js
│   ├── data.js
│   ├── portfolio-engine.js
│   ├── portfolio-ui.js
│   └── vendor/lightweight-charts.standalone.production.js
├── forecast_engine/                  # 可選 QuantGlass 4 模型引擎
│   ├── gateway/                      # FastAPI Gateway (:8800)
│   ├── workers/                      # trainable (:8002) / kronos (:8004) / autogluon (:8006)
│   ├── configs/                      # models.registry.yaml / assets.yaml
│   ├── envs/                         # 4 組獨立 requirements.txt
│   └── scripts/
│       ├── setup_models.ps1          # Windows 環境建置（支援 -CpuOnly，uv/pip 自動切換）
│       └── setup_models.sh           # macOS / Linux 環境建置
├── examples/
│   ├── portfolio_ledger.example.json # 獨立記帳合成範例檔
│   └── watchlist.example.json        # 自選股清單範例檔
└── docs/                             # 技術文件
```

---

## 3. 環境變數與路徑解析

### 3.1 預測引擎路徑解析順序

`server.py` 中的 `_resolve_forecast_engine_root()` 依下列優先順序尋找 `forecast_engine` 目錄：

1. 環境變數 `FORECAST_ENGINE_ROOT`
2. 環境變數 `PRICE_PREDICTION_ROOT`
3. 專案內嵌目錄 `ROOT / "forecast_engine"`（預設）
4. 相鄰目錄 `ROOT.parent / "price_prediction"`（向後相容外部獨立存放）

### 3.2 其他支援環境變數

| 環境變數 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `QUANTGLASS_URL` | `http://127.0.0.1:8800` | QuantGlass Gateway 代理目標位址 |
| `QUANTGLASS_WORKER_MODE` | `live` | 啟動模型子程序時自動注入 |

---

## 4. 啟動模式與程序生命週期

1. **Mode A（純終端）**：
   - `start.bat` → `scripts/start_platform.ps1`（Windows）；`./start.sh`（macOS / Linux）；或直接 `python server.py --port 4173`。
   - 若偵測到 `forecast_engine/.venv-gateway` 尚未安裝，啟動器會安靜跳過模型預熱，直接開啟 `http://localhost:4173`。
2. **Mode B（完整 AI 預測引擎）**：
   - 須先執行 `forecast_engine/scripts/setup_models.ps1` 或 `forecast_engine/scripts/setup_models.sh` 建立 4 組 `.venv-*`。
   - 執行 `start_models.bat`（呼叫 `scripts/start_models.ps1 -Hold`）或 `./start_models.sh`，依序啟動 `trainable` (`8002`)、`kronos` (`8004`)、`autogluon` (`8006`)、`gateway` (`8800`) 與 `server.py` (`4173`)。
3. **安全關閉**：
   - 前端右鍵或關閉按鈕觸發 `POST /api/shutdown`（需帶 `{"confirm": true}`），`stop_quantglass_services()` 會清理佔用 `8800 / 8002 / 8004 / 8006` 的本地子程序後再結束 `server.py`。
   - `start.sh` / `start_models.sh` 亦內建 `trap` 訊號清理機制。

---

## 5. 本地持久化檔案

以下檔案於執行期間自動產生於專案根目錄（皆已列入 `.gitignore`，不會污染版本控制）：

| 檔案名稱 | 寫入時機 | 內容 |
| :--- | :--- | :--- |
| `watchlist.json` | 新增或刪除自選股時 | 自選股代碼與顯示名稱陣列 |
| `portfolio_ledger.json` | 編輯持股、現金或刷新報價快照時 | 多市場持股、現金、報價快取、設定與每日淨值歷史 |
| `saved_state.json` | 點擊「儲存狀態」或按 `Ctrl+S` 時 | 主題、K 棒設定、指標開關、參數與手動畫線 |
