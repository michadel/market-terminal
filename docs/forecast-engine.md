# 預測引擎與開倉模型

[← 返回文件首頁](index.md)

本系統採用雙層預測架構：**可選配的 QuantGlass 4 模型分散式推理引擎**（透過 SSE 即時串流分位數預測）與**零依賴本地備援引擎**（瀏覽器端 GBM 蒙地卡羅模擬 + 後端純標準庫斐波那契開倉價推算）。

---

## 1. 系統架構與通訊流程

```mermaid
flowchart LR
    UI["瀏覽器前端<br/>(app.js / charts.js)"] -->|"GET /api/qg/forecast/stream (SSE)"| S["server.py (:4173)"]
    UI -->|"GET /api/fib-entry"| S
    S -->|"SSE Proxy (:8800)"| GW["QuantGlass Gateway (:8800)"]
    GW -->|"xLSTM / Darts"| W1["trainable_worker (:8002)"]
    GW -->|"Kronos-small"| W2["kronos_worker (:8004)"]
    GW -->|"AutoGluon"| W3["autogluon_worker (:8006)"]
    UI -.->|"離線 / 手動切換 MC"| MC["本地 GBM 蒙地卡羅<br/>(data.js)"]
    S -.->|"Gateway 離線備援"| FIB["compute_fib_entry_local()<br/>(server.py)"]
```

---

## 2. QuantGlass 4 模型規格

模型註冊表位於 `forecast_engine/configs/models.registry.yaml`，全域 VRAM 預算設定為 `vram_budget_mb: 5200.0`、`safety_margin_mb: 400.0`。各模型均設定 `allow_cpu_fallback: true`，在無 CUDA GPU 環境下可自動降級至 CPU 執行。

| 模型 ID | 前端群組 | Worker 服務 | 通訊埠 | 虛擬環境 | 預設裝置 | 預估 VRAM | 核心參數摘要 |
| :--- | :--- | :--- | :---: | :--- | :---: | :---: | :--- |
| `kronos-small` | K 棒組 | `workers.kronos_worker.app:app` | `8004` | `.venv-kronos` | `cuda` | `1200 MB` | `NeoQuasar/Kronos-small`、`max_context: 256`、`sample_count: 64`、`temperature: 1.0`、`top_p: 0.9` |
| `darts-conformal` | K 棒組 | `workers.trainable_worker.app:app` | `8002` | `.venv-trainable` | `cpu` | `0 MB` | `ConformalQRModel` + `QuantileLinear`、`context_length: 1024`、`lags: 32`、`cal_length: 96` |
| `neuralforecast-nhits` | 總經組 | `workers.trainable_worker.app:app` | `8002` | `.venv-trainable` | `cuda` | `1800 MB` | `xLSTM` (`mLSTM` 骨幹、`2` 層)、`input_size: 96`、`max_steps: 1000`、開啟 `use_conformal` 與 `use_macro_exog` |
| `autogluon-tabular` | 總經組 | `workers.autogluon_worker.app:app` | `8006` | `.venv-autogluon` | `cpu` | `0 MB` | `presets: best_quality`、`time_limit: 30`、`context_length: 512`、開啟 `use_conformal` 與 `use_macro_exog` |

Gateway 服務由 `.venv-gateway` 執行 `gateway.app:app`，監聽 `127.0.0.1:8800`；Market Terminal 的代理目標可透過環境變數 `QUANTGLASS_URL` 覆寫。

---

## 3. 安裝與啟動

### 3.1 建立虛擬環境

執行 `forecast_engine/scripts/setup_models.ps1`（Windows）或 `forecast_engine/scripts/setup_models.sh`（macOS / Linux），腳本會自動建立 `.venv-gateway`、`.venv-trainable`、`.venv-kronos`、`.venv-autogluon` 四個環境，並將 `shiyu-coder/Kronos` 複製至 `forecast_engine/third_party/Kronos`。

- 優先使用 `uv` 安裝依賴；若系統未安裝 `uv`，自動回退至 `python -m venv` + `pip`。
- Windows CPU 模式：`.\forecast_engine\scripts\setup_models.ps1 -CpuOnly`。

### 3.2 啟動模型服務

- **整套啟動**：執行 `start_models.bat`（呼叫 `scripts/start_models.ps1`）或 `./start_models.sh`。
- **終端內一鍵喚起**：點擊預測面板左上角狀態膠囊（`離線`），前端將呼叫 `POST /api/qg/start`，由 `server.py` 依序啟動 3 個 Worker 與 Gateway（啟動寬限期 `120` 秒，日誌寫入 `forecast_engine/data/qg_<name>.log`）。

---

## 4. SSE 串流協議與同圖整合

### 4.1 串流端點

- `GET /api/qg/forecast/stream`
  - `symbol`：標的代碼（自動透過 `resolve_yahoo()` 解析，例如 `2330` → `2330.TW`）
  - `timeframe`：允許 `1m`、`5m`、`15m`、`1h`、`4h`、`1d`（預設 `1d`）
  - `horizon`：`1` 至 `256`（前端提供 `10`、`20`、`30`、`60`、`90` 天期選項）
  - `model_ids`：逗號分隔模型清單（預設全部 4 模型）
  - `live`：`true` / `false`（預設 `true`）
- `server.py` 透過 `http.client` 連線至 QuantGlass Gateway 的 `/api/forecast/stream`，以 `text/event-stream` 逐行轉發，SSE 逾時時間為 `300` 秒。

### 4.2 K 棒同圖整合（分位數扇形區間）

`data.js` 中的 `computeGroupForecasts()` 會依啟用模型彙整 **K 棒組**、**總經組** 與 **綜合中位數**，提取每個預測步階的 `q10`、`q25`、`q50`、`q75`、`q90` 五個分位數。在預測面板開啟「上圖」（或圖表工具列開啟「預測」）後，`charts.js` 的 `setForecastOverlay()` 會自動擴展右側時間軸空間（`rightOffset`），於日／週／月 K 線右側繪製：
- `q10–q90` 外層置信區間扇形帶
- `q25–q75` 核心四分位數區間帶
- `q50` 中位數路徑與終端價格標籤

---

## 5. 本地蒙地卡羅備援（GBM）

當 QuantGlass 未啟動或手動點擊預測面板 `MC` 按鈕時，`data.js` 中的 `runMonteCarlo()` 直接於瀏覽器端以純 JS 執行幾何布朗運動（Geometric Brownian Motion）模擬：

$$S_t = S_{t-1} \cdot \exp\left(\left(\mu - \frac{\sigma^2}{2}\right)\Delta t + \sigma \sqrt{\Delta t}\, Z\right), \quad \Delta t = \frac{1}{252}$$

- **路徑數**：可選 `500`（預設）、`1000`、`2000` 條，使用 `mulberry32` 確定性亂數種子確保同參數結果可重現。
- **波動率來源**：可切換 `HV20`（20 日歷史年化波動率）或 `HV60`（60 日歷史年化波動率），並設定波動率下限 `5%`。
- **輸出格式**：與 QuantGlass 相同，計算 `P10 / P25 / P50 / P75 / P90` 路徑帶與 18 組終值分佈直方圖，無縫支援「上圖」顯示。

---

## 6. 開倉價斐波那契參考

端點 `GET /api/fib-entry?symbol=<SYM>&target_price=<OPT>&base_price=<OPT>` 優先代理 QuantGlass Gateway 的斐波那契計算，若 Gateway 離線則自動由 `server.py` 內的 `compute_fib_entry_local()` 執行純標準庫等價運算：

- **起漲基準低點（Fib `0.0`）**：未手動指定 `base_price` 時，自動搜尋距今 120 至 400 日前視窗內的最低價（若資料不足 10 根則回退至近 365 日低點）。
- **目標價（Fib `1.0`）**：優先採用手動 `target_price`，否則依序採用 Yahoo Finance 分析師目標均價（`mean`）或中位數（`median`）。
- **網格層級**：使用比例集合 `(0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618)` 推算參考開倉價位與距離現價百分比，並透過圖表「開倉價」開關直接繪製於主圖價格線。
