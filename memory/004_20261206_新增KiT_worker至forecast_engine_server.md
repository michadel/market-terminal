# 新增 KiT Worker 至 forecast_engine_server

## 摘要

將 `Luciferbobo/KiT`（`step_market_284M`，284M 參數的擴散 Transformer K 線基礎模型）接進 `forecast_engine_server/` 的獨立微服務 `kit_worker`（port `8010`），以 `role: "shadow"` 註冊於控制面並保持對既存冠軍模型的零干擾。已完成本機單元、設定載入、Mock HTTP 契約與真實 `kit_v1` 推論管線驗證，並已同步部署至遠端 `DGXSpark`（`/home/localadmin/CODE/forecast_engine`），完成 `.venv-kit` 安裝、GB10 CUDA 實算、直打 `:8010` 短窗／滿窗壓測與 Gateway `:8800 /api/compare` 端對端驗收。

## 檔案分工

| 檔案 | 職責 |
|---|---|
| `forecast_engine_server/workers/kit_worker/__init__.py` | 套件標記空檔 |
| `forecast_engine_server/workers/kit_worker/app.py` | 建立 `WorkerSpec`（`worker_group="kit_worker"`、`default_model_id="kit"`、port `8010`、`default_vram_mb=2800.0`），掛載 `kit_live_predictor` 與 `unload_kit_models` |
| `forecast_engine_server/workers/kit_worker/engine.py` | 封裝 `kit_v1` 匯入與 `_dense_attn_mask` 修補、權重檔案解析與 Hugging Face 自動下載、mmap 載入快取、市場與標的嵌入解析、`prepare_inference_window` + `flow_sample` + `denormalize_paths` + `paths_to_ohlcv` 管線、以及嚴格遞增分位數組裝 |
| `forecast_engine_server/envs/kit.requirements.txt` | `.venv-kit` 獨立套件清單（`cu130` PyTorch >= 2.6、`fastapi`、`uvicorn`、`pydantic`、`numpy>=2.0`、`pandas>=2.2`、`pyarrow`、`pyyaml`、`huggingface-hub`） |
| `forecast_engine_server/configs/models.registry.yaml` | 註冊 `kit` 模型（tier 1、`kline_foundation`、`worker_url: http://127.0.0.1:8010`、`estimated_vram_mb: 2800.0`、`role: "shadow"`） |
| `forecast_engine_server/gateway/core/config.py` | 於 `MODEL_PARAM_SCHEMAS["kit"]` 新增 12 個參數定義與繁體中文說明，並於 `model_profile_params` 補齊 `kit` 各週期視窗預設 |
| `forecast_engine_server/gateway/core/inprocess_fallback.py` | 於 `resolve_default_predictor` 與 `run_local_inprocess_engine` 加入 `kit` 分派分支 |
| `forecast_engine_server/scripts/setup_models.sh` | 新增 `kit` 環境至 `CANONICAL_ORDER`、`is_gpu_env`、`smoke_mods_for`，並將 `Luciferbobo/KiT.git` checkout 至驗證版本 `a9bf4a30e37076c4fb59a1461a5d5dfbd51a3294` 放進 `third_party/KiT` |
| `forecast_engine_server/start_models.sh` | 加入 `kit_worker|.venv-kit|workers.kit_worker.app:app|8010|/health`，總服務數更新為 6-model stack |

## 關鍵設計與預設參數

- **模型與來源對照**：對齊 `/Users/michael/Documents/CODE/GitHub-CODE/YSOP_Spark_CLI/doc/心法-market-terminal/KiT對標推論.py` 與遠端 `/home/localadmin/CODE/kit_eval/kit`（commit `a9bf4a30e37076c4fb59a1461a5d5dfbd51a3294`）。
- **市場、統計與標的嵌入解析**：
  - `instruments.json` 共收錄 4,830 個訓練標的（`ashare` 3,914、`us` 888、`crypto` 28）。
  - 若 `symbol` 直接命中 `instruments.json`（支援 `BTC-USDT` 轉 `BTCUSDT`、`.SS` 轉 `.SH`），使用其本身的 `market`、`sector` 與 `vocab_index`。
  - 未命中之標的（如 `TMF8`）依名稱規則推斷預設 `market`（含 `USDT`/`USDC`/`-USD` 等為 `crypto`，`.SZ`/`.SH`/`.SS` 為 `ashare`，其餘為 `us`），並預設借用 `borrow_instrument="AAPL"` 的嵌入向量；亦可設 `no_embedding=True` 歸零為 `(0, 0)`。
  - 若指定的 `borrow_instrument` 不存在於 `instruments.json`，或解析出的 `sector`/`vocab_index` 超出權重檔的 `sector_slots`/`inst_vocab` 上限，直接回傳 HTTP `422` 錯誤。
- **週期支援與防護**：
  - `kit_v1` 僅具備 `1m`、`5m`、`15m`、`30m`、`1h`、`2h`、`1d` 七種週期之 `stats.json` 與節奏設定；未支援週期（如 `4h`）直接回傳 HTTP `422`，僅當呼叫方顯式傳入 `params.timescale_override` 時才採用覆寫週期，不在背景無聲偷換。
- **視窗與目標長度處理**：
  - 預設 `fit_context_to_history=True`，當可用歷史少於該週期標準上下文長度（如 `5m=960`）時貼合實際可用棒數，避免過度補零；設為 `False` 則固定補滿 `max_context`。
  - 取樣時 `lh = max(req.horizon, std_lh)`（預設沿用該週期訓練目標長度如 `5m=96`、`1h=20`），取樣後再擷取前 `req.horizon` 步計算分位數與回傳 `sample_paths`。
- **效能與記憶體修補**：
  - 首次載入時單次修補 `kit_v1.model.attention._dense_attn_mask`：全有效遮罩直接回傳 `None`，讓 PyTorch SDPA 走 fast path。
  - 載入 `.pt` 權重時暫時設定 `torch.load(..., mmap=True)` 並在 `finally` 還原，降低載入過程峰值 RAM 佔用。
- **權重搜尋路徑與自動下載**：
  - 依序搜尋 `params.model_dir`、`KIT_MODEL_DIR`、`forecast_engine_server/models/kit/<variant>`、`KIT_REPO_DIR/ckpt/<variant>`。
  - 預設 `auto_download=False`；找不到權重時回傳 HTTP `422` 並附 `Lucifer744/KiT_model` 下載提示，設 `auto_download=True` 時透過 `huggingface_hub.snapshot_download` 下載。

## 驗證

於本機（macOS arm64，分別使用 `forecast_engine/.venv-kronos` 與 `forecast_engine/.venv-gateway`）執行全部檢查：

1. **語法與無註解檢查**：
   - `bash -n forecast_engine_server/scripts/setup_models.sh forecast_engine_server/start_models.sh` 通過（exit 0）。
   - `py_compile` 檢查 `workers/kit_worker/{__init__,app,engine}.py`、`gateway/core/config.py`、`gateway/core/inprocess_fallback.py` 全部通過。
   - `tokenize` 檢查 `workers/kit_worker/` 三支 Python 檔確認不含任何 `#` 註解（`NO_COMMENTS_IN_NEW_PY_OK`）。
2. **Registry 與 Gateway 設定驗證**：
   - 載入 `forecast_engine_server/configs/models.registry.yaml`：`models` 清單含 `['neuralforecast-nhits', 'darts-conformal', 'kronos-small', '4blora', 'kit', 'autogluon-tabular']`。
   - `MODEL_PARAM_SCHEMAS["kit"]` 12 欄位與 `model_profile_params("kit", "5m", 6)`（`max_context=960`）及 `model_profile_params("kit", "1h", 6)`（`max_context=400`）全部通過。
3. **Worker Mock 模式 HTTP 契約測試**：
   - `QUANTGLASS_WORKER_MODE=mock` 下以 FastAPI `TestClient` 測試 `GET /health`（`api_version="v1mock"`、`worker_group="kit_worker"`）、`POST /predict`（`horizon=6`，分位數單調遞增且通過 `PredictResponse.model_validate`）、`POST /reload`、`POST /unload`，全部回傳 HTTP 200。
4. **Live 推論管線端對端測試（`tiny` 測試權重、本機 CPU）**：
   - 將遠端 `kit_v1/` 程式碼唯讀複製至暫存目錄，建置含非零初始化 `ema` 權重之 `step_market_284M.pt`、`stats.json` 與 `instruments.json`（含 `AAPL`、`BTCUSDT`、`OVERFLOW`）。
   - `GET /health` 回傳 `api_version="v1"`。
   - 60 根 tz-aware UTC `5m` K 棒（`symbol="TMF8"`、`seed=20261206`）：兩次呼叫 `quantiles` 逐欄相等（`step1_q50=28158.638662`）；通過 Gateway `validate_raw_prediction_payload` 全部 6 項檢查（`width_pct=0.6844`）。
   - `no_embedding=True` 回傳與借用 `AAPL` 不同之輸出（`step1_q50=28158.8547`），驗證條件嵌入確實傳入模型。
   - `symbol="BTC-USDT"` 自動對應 `crypto` 並回傳 HTTP 200。
   - `timeframe="4h"` 未指定覆寫時回傳 HTTP 422；帶 `timescale_override="2h"` 時回傳 HTTP 200。
   - `vocab_index=9999` 越界標的正確回傳 HTTP 422（`標的嵌入索引超出權重範圍（sector=0/64, inst=9999/128）`）。
   - 缺失權重變體正確回傳 HTTP 422 並附下載提示。
   - `POST /unload` 後 `_LOADED_CACHE` 清空為 0。

### 遠端 DGXSpark CUDA 實機驗證

5. **遠端 `.venv-kit` 與 GB10 CUDA 核心驗證**：
   - 使用 `uv` 建立 `.venv-kit`（`torch==2.14.1+cu130`、`numpy==2.5.4`、`pandas==3.1.2`、`pyarrow==26.0.1`），通過 `scripts/setup_models.sh --only kit`。
   - `torch.cuda.is_available() == True`、`device: NVIDIA GB10`、64×64 CUDA 矩陣乘法通過（`-41.4137`），`kit_v1.infer` 匯入通過。
6. **直打 `http://127.0.0.1:8010/predict`（正式 `step_market_284M.pt`、`sample_count=16`、`steps=16`）**：
   - `GET /health`：`status="ok"`、`worker_group="kit_worker"`、`mode="live"`、`device_available="cuda"`、`api_version="v1"`。
   - **60 根短窗（`5m`、`TMF8`、`seed=20261206`）**：`device="cuda"`、`vram_peak_mb=1444.38`、首次載入推論 `latency_ms=28113.955`、重複呼叫 `latency_ms=9344.081` 且 `quantiles` 逐位一致；`step1.q50=28118.281002`（`q10=28098.963152`～`q90=28149.512714`）。
   - **免嵌入對照（`no_embedding=True`）**：`step1.q50=28120.203539`，與借用 `AAPL` 不同；`timeframe="4h"` 正確回傳 HTTP `422`。
   - **960 根滿窗（`5m`、`fit_context_to_history=False`）**：`device="cuda"`、`vram_peak_mb=2432.34`、`latency_ms=58123.101`、`step1.q50=28117.237262`。`GET /health` 顯示 `loaded_models=["kit"]`、`vram_allocated_mb=2432.34`。
7. **Gateway `POST http://127.0.0.1:8800/api/compare` 實測**：
   - 請求 `{"symbol": "TMF8", "timeframe": "5m", "horizon": 6, "model_ids": ["kit"], "live": false}`（200 根快取棒）：回傳 HTTP `200`、`device="cuda"`、`is_mock=False`、`latency_ms=16508.349`、`vram_peak_mb=1599.02`、`step1.q50=40651.818558`。
   - 全體在線服務健康檢查：`8002`（`315.5 MB`）、`8004`（`210.24 MB`）、`8008`（`8243.95 MB`）、`8010`（`1599.02 MB`）、`8800`（`models_registered=6`）全數為 `status="ok"`。

## 踩過的坑

- **測試腳本內建 `tiny` 預設詞彙表上限為 128**：第一次跑 live E2E 測試時，`instruments.json` 照抄正式權重的 `vocab_index=4100`，引發 `torch.embedding` 的 `IndexError`。後續已在 `engine.py` 加上 `inst_id` 與 `sector_id` 邊界檢查，超出權重設定上限時直接回傳 HTTP `422`。
- **`KlineDiT` 的 `out_proj` 預設為全零初始化（adaLN-Zero）**：未經訓練的隨機初始權重下，有無嵌入向量對輸出沒有差異；將測試權重改為非零擾動後，成功驗證 `borrow_instrument="AAPL"` 與 `no_embedding=True` 產生不同預測路徑。
- **`pyarrow 26.0.1` 與 `numpy<2.0` 衝突**：遠端安裝 `.venv-kit` 時 `pyarrow 26.0.1` 要求 `numpy>=2.0`（`kit_eval/.venv` 實測即為 `numpy 2.5.5` + `pandas 3.1.2` + `pyarrow 26.0.1`）。已將 `envs/kit.requirements.txt` 放寬為 `numpy>=2.0` 與 `pandas>=2.2` 後 `--force` 重裝通過。
- **使用 `pgrep -f` 停止遠端 Gateway 的誤殺**：透過 `ssh host '...'` 下 `pgrep -f "uvicorn gateway.app:app"` 時，遠端外層 `bash -c` 指令字串自身也含相同文字導致 SSH 子殼層提前中斷。實務上應改以 `ss -tlnp` 查詢監聽 PID 或先檢查 `/health` 再重啟。

## 可重跑指令（DGXSpark 同步與上線步驟）

待遠端 `KiT全量跑批.sh` 釋放 GPU 後，將 `forecast_engine_server/` 變更同步至遠端 `/home/localadmin/CODE/forecast_engine/` 並執行：

```bash
cd /home/localadmin/CODE/forecast_engine
bash scripts/setup_models.sh --only kit
.venv-kit/bin/python -c "
from huggingface_hub import snapshot_download
snapshot_download('Lucifer744/KiT_model', allow_patterns=['step_market_284M/*', 'config.json'], local_dir='models/kit')
"
.venv-kit/bin/python -c "
import sys
sys.path.insert(0, 'third_party/KiT')
from kit_v1.infer import load_model_and_config
m, cfg = load_model_and_config('models/kit/step_market_284M/step_market_284M.pt', 'tiny', 20261206)
print('KiT CUDA ready:', next(m.parameters()).device, cfg.model.d_model)
"
```

啟動與端對端驗證（可單獨啟動 `8010` 或透過 `start_models.sh` 啟動全套服務）：

```bash
curl -fsS http://127.0.0.1:8010/health && echo ""
```

## 未完成

- `estimated_vram_mb` 目前保留 `2800.0`（涵蓋 `5m` 滿窗實測 `2432.34 MB` 與 `1m` 1200 根緩衝餘裕）；若未來於無人搶佔 GPU 下實測 `1m` 1200 根滿窗峰值，可視需要再微調。
