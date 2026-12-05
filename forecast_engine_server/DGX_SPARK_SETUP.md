# DGX Spark `forecast_engine` 安裝與驗收操作手冊

本文件專為在 **DGX Spark** 本機執行的 LLM 或工程 Agent 設計。請依序執行各階段指令，每完成一個階段必須執行對應的驗證指令，並保留輸出證據。

---

## 一、任務目標、主機現況與硬性約束

- **任務目標**：在工作目錄 `/home/localadmin/CODE/forecast_engine` 建置可運行的 Python 虛擬環境、調整 CUDA 13.0 與統一記憶體設定、啟動預測微服務，並完成端對端 API 推論驗收。
- **已探查主機現況**：
  - 系統與架構：`Ubuntu 24.04.5 LTS`（`aarch64`）
  - GPU 與驅動：`NVIDIA GB10`、Driver `580.178.04`、`CUDA Version: 13.0`
  - 系統 Python：`Python 3.12.3`（`/usr/bin/python3.12`）
- **硬性約束**：
  1. **網路安全**：所有 FastAPI 服務必須綁定 `127.0.0.1`（`start_models.sh` 預設值），嚴禁修改為 `0.0.0.0`。本機與外部連線一律透過 Mac 端 SSH 埠轉發或內網通道。
  2. **不改演算法**：不得覆寫或修改 `workers/` 與 `gateway/core/` 內的核心預測演算法。只允許調整環境相依（CUDA 索引）、設定檔（顯存預算／停用未裝模型）與啟動路徑參數。
  3. **逐步驗證**：每個階段必須執行驗證指令且通過後才能進入下一階段；若遇到 `autogluon` 在 `aarch64` 缺輪子，須依階段 4 的降級程序處理，不得強行忽略錯誤。

---

## 二、階段 0：前置檢查

進入目標目錄並確認磁碟空間、記憶體、GPU 與系統工具狀態：

```bash
cd /home/localadmin/CODE/forecast_engine
pwd
df -h /home/localadmin/CODE/forecast_engine
free -h
nvidia-smi
python3 --version
command -v uv || echo "UV_NOT_INSTALLED"
```

**通過標準**：目前目錄為 `/home/localadmin/CODE/forecast_engine`，可用磁碟空間充足（建議保留 15 GB 以上供虛擬環境與模型權重快取使用），`nvidia-smi` 正常顯示 `NVIDIA GB10` 與 `CUDA Version: 13.0`。

---

## 三、階段 1：安裝 `uv`（套件管理工具）

若階段 0 回報 `UV_NOT_INSTALLED`，執行以下指令安裝 `uv` 並載入環境變數：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"
uv --version
```

**通過標準**：`uv --version` 正常印出版本號（若無網路或不想裝 `uv`，`scripts/setup_models.sh` 會在偵測不到 `uv` 時自動退回 `python3 -m venv` + `pip`）。

---

## 四、階段 2：切換 PyTorch CUDA 索引（`cu126` → `cu130`）

原版安裝清單寫死 `cu126`，不支援 Blackwell（GB10）架構與 CUDA 13.0 的 `aarch64` 預編譯套件。

### 4.1 測試可用 CUDA wheel 索引

先依序檢查 `cu130`、`cu129`、`cu128` 哪一個有對應 `aarch64` 的 `torch`：

```bash
for tag in cu130 cu129 cu128; do
  echo "=== 檢查 $tag ==="
  uv pip index versions torch --index-url "https://download.pytorch.org/whl/$tag" 2>/dev/null | head -n 5 || true
done
```

選取有成功回傳版本清單的最高版本標籤（以下預設以 `cu130` 示範；若 `cu130` 無對應版本則改用有回傳的 `cu129` 或 `cu128`）。

### 4.2 修改三個設定與安裝檔

```bash
CUDA_TAG="cu130"
sed -i "s|cu126|${CUDA_TAG}|g" \
  envs/trainable.requirements.txt \
  envs/kronos.requirements.txt \
  scripts/setup_models.sh

grep -n "$CUDA_TAG" envs/trainable.requirements.txt envs/kronos.requirements.txt scripts/setup_models.sh
```

**通過標準**：三個檔案內已無 `cu126`，且均改為正確的 `${CUDA_TAG}`。

---

## 五、階段 3：安裝主力三組環境與 GB10 GPU 實算驗證

先建立並安裝主力三組服務（Gateway、xLSTM/Darts、Kronos）：

```bash
bash scripts/setup_models.sh --only gateway,trainable,kronos
```

安裝完成後，除了檢查 `import`，必須在 **NVIDIA GB10** 上實際執行一次張量矩陣乘法，確認 Blackwell（`sm_121`）CUDA 核心能正常運算，而不只是讀到裝置名稱：

```bash
.venv-kronos/bin/python -c "
import torch
print('kronos cuda available:', torch.cuda.is_available(), 'torch:', torch.__version__, 'cuda:', torch.version.cuda)
assert torch.cuda.is_available()
print('device:', torch.cuda.get_device_name(0))
a = torch.randn(64, 64, device='cuda')
b = torch.randn(64, 64, device='cuda')
c = (a @ b).sum().item()
print('kronos matmul ok:', round(c, 4))
"

.venv-trainable/bin/python -c "
import torch
print('trainable cuda available:', torch.cuda.is_available(), 'torch:', torch.__version__, 'cuda:', torch.version.cuda)
assert torch.cuda.is_available()
a = torch.randn(64, 64, device='cuda')
b = torch.randn(64, 64, device='cuda')
c = (a @ b).sum().item()
print('trainable matmul ok:', round(c, 4))
"
```

**通過標準**：兩個環境皆通過 `assert torch.cuda.is_available()`，且 `matmul ok` 正常印出數值（沒有 `no kernel image is available` 或 CUDA 錯誤）。若遇到 `no kernel image` 錯誤，請回到階段 2 換用更高 CUDA 標籤或系統／NVIDIA NGC 相容 PyTorch wheel。

---

## 六、階段 4：單獨安裝 `autogluon`（含 `aarch64` 失敗降級 SOP）

嘗試獨立安裝第四組環境 `autogluon`：

```bash
bash scripts/setup_models.sh --only autogluon
```

### 6.1 若安裝成功

執行以下匯入檢查：

```bash
.venv-autogluon/bin/python -c "import autogluon.tabular, lightgbm, catboost, xgboost; print('autogluon ok')"
```

### 6.2 若因 `aarch64` 缺預編譯 wheel 或編譯失敗（降級 SOP）

不要讓單一表格模型卡住主力三組服務。若 `autogluon` 安裝失敗，請記錄錯誤摘要，並執行以下降級設定以確保 `start_models.sh` 與 Gateway 不會呼叫失敗的環境：

1. 在 `start_models.sh` 中註解停用 `autogluon_worker` 該行（只保留 `trainable_worker`、`kronos_worker` 與 `gateway`）：
   ```bash
   python3 -c '
   from pathlib import Path
   p = Path("start_models.sh")
   lines = p.read_text(encoding="utf-8").splitlines()
   new_lines = [l if "autogluon_worker" not in l or l.lstrip().startswith("#") else "  # " + l.lstrip() for l in lines]
   p.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
   '
   ```
2. 在 `configs/models.registry.yaml` 將 `autogluon-tabular` 的 `role` 從 `"champion"` 改為 `"retired"`，讓 Gateway 預設不再分派給 `8006`：
   ```bash
   python3 -c '
   import yaml
   from pathlib import Path
   p = Path("configs/models.registry.yaml")
   data = yaml.safe_load(p.read_text(encoding="utf-8"))
   for m in data.get("models", []):
       if m.get("model_id") == "autogluon-tabular":
           m["role"] = "retired"
   p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
   '
   ```
   *(若系統 Python 未裝 `pyyaml`，改用 `.venv-gateway/bin/python` 執行上面這段。)*

**通過標準**：`autogluon` 驗證匯入成功，**或**已完成上述降級設定並記錄於最終回報。

---

## 七、階段 5：調整統一記憶體預算、檢查 `NvmlVramProbe` 與修正啟動路徑

### 7.1 調高 `vram_budget_mb`

原設定是為 6 GB 顯卡設的 `5200.0`。DGX Spark 擁有 128 GB 統一記憶體，將預算改為 `64000.0`：

```bash
sed -i 's/vram_budget_mb: 5200.0/vram_budget_mb: 64000.0/' configs/models.registry.yaml
grep -n "vram_budget_mb" configs/models.registry.yaml
```

### 7.2 檢查 `NvmlVramProbe` 在統一記憶體下的行為

檢查 `NvmlVramProbe` 在 GB10 能否正常回傳數值，或是否會自動退回 `MockVramProbe`：

```bash
.venv-gateway/bin/python -c "
from gateway.core.vram_arbiter import NvmlVramProbe
try:
    snap = NvmlVramProbe().snapshot()
    print('NVML_OK:', snap)
except Exception as exc:
    print('NVML_FALLBACK_TO_MOCK:', exc)
"
```

- 若印出 `NVML_FALLBACK_TO_MOCK`，代表 Gateway 會自動使用 `MockVramProbe`（預設邏輯已內建安全回退）；因註冊表四模型預估顯存加總為 `3000 MB`（小於預設模擬上限 `6144 MB`），服務仍可正常運作，只要將偵測結果如實寫入回報即可。

### 7.3 啟動路徑說明

因為 `start_models.sh` 放在 `/home/localadmin/CODE/forecast_engine/` 目錄內（原版原本在上一層根目錄），啟動時**必須明確傳入** `FORECAST_ENGINE_ROOT="/home/localadmin/CODE/forecast_engine"`。建議可直接檢查或建立一個一鍵啟動設定，確保指令不依賴相對上層目錄：

```bash
head -n 20 start_models.sh
```

---

## 八、階段 6：預載 `Kronos-small` 權重、啟動服務與端對端 API 驗收

### 8.1 預載 `Kronos-small` 與分詞器權重

避免第一次收到 API 請求時才下載權重導致 120 秒逾時：

```bash
.venv-kronos/bin/python -c "
import sys
sys.path.insert(0, 'third_party/Kronos')
from model import Kronos, KronosTokenizer
KronosTokenizer.from_pretrained('NeoQuasar/Kronos-Tokenizer-base')
Kronos.from_pretrained('NeoQuasar/Kronos-small')
print('Kronos weights cached successfully')
"
```

### 8.2 啟動微服務並檢查 `/health`

於背景或獨立終端啟動（或先測試啟動確認全綠）：

```bash
cd /home/localadmin/CODE/forecast_engine
FORECAST_ENGINE_ROOT="/home/localadmin/CODE/forecast_engine" \
  nohup bash start_models.sh > data/start_models.log 2>&1 &
sleep 8
```

檢查各服務健康端點（若階段 4 已停用 `autogluon`，則略過 `8006`）：

```bash
curl -fsS http://127.0.0.1:8800/api/health && echo ""
curl -fsS http://127.0.0.1:8002/health && echo ""
curl -fsS http://127.0.0.1:8004/health && echo ""
curl -fsS http://127.0.0.1:8006/health 2>/dev/null || echo "8006 skipped or offline"
```

### 8.3 端對端合成 K 棒 API 驗收（60 根 K 棒）

執行以下最小 Python 腳本，實際發送 `POST /predict` 到已啟動的 Worker，驗證 `kronos-small`（`8004`）、`darts-conformal`（`8002`）與 `neuralforecast-nhits`／`xLSTM`（`8002`，驗收用 `max_steps=50` 快速確認訓練＋推論路徑）：

```bash
.venv-gateway/bin/python -c "
import datetime, math, httpx

base = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.timezone.utc)
bars = []
price = 41000.0
for i in range(60):
    delta = 15.0 * math.sin(i / 5.0)
    o = price
    c = max(100.0, price + delta)
    h = max(o, c) + 20.0
    l = min(o, c) - 20.0
    bars.append({
        'timestamp': (base + datetime.timedelta(minutes=5 * i)).isoformat(),
        'open': round(o, 2),
        'high': round(h, 2),
        'low': round(l, 2),
        'close': round(c, 2),
        'volume': 1000.0 + i * 10.0,
    })
    price = c

tests = [
    ('kronos-small', 'http://127.0.0.1:8004/predict', {'sample_count': 8, 'max_context': 60}),
    ('darts-conformal', 'http://127.0.0.1:8002/predict', {'lags': 8, 'cal_length': 16}),
    ('neuralforecast-nhits', 'http://127.0.0.1:8002/predict', {'model_type': 'xLSTM', 'max_steps': 50, 'use_macro_exog': False}),
]

with httpx.Client(timeout=120.0) as client:
    for mid, url, params in tests:
        payload = {
            'model_id': mid,
            'symbol': 'TMF8_SMOKE',
            'timeframe': '5m',
            'horizon': 4,
            'history': bars,
            'execution_mode': 'auto',
            'params': params,
        }
        r = client.post(url, json=payload)
        r.raise_for_status()
        d = r.json()
        q0 = d['quantiles'][0]
        assert q0['q10'] <= q0['q25'] <= q0['q50'] <= q0['q75'] <= q0['q90']
        assert all(math.isfinite(q0[k]) for k in ('q10', 'q25', 'q50', 'q75', 'q90'))
        print(f'{mid}: OK | device={d[\"device\"]} | latency_ms={d[\"latency_ms\"]} | step1_q50={q0[\"q50\"]}')
"
```

**通過標準**：
1. `kronos-small`、`darts-conformal`、`neuralforecast-nhits`（`xLSTM`）全部回傳 `OK`，無 NaN、分位數單調遞增。
2. `kronos-small` 與 `neuralforecast-nhits` 的 `device` 欄位必須為 **`cuda`**（確認實際跑在 GB10 GPU，而非退回 CPU）。
3. 若未在階段 4 停用 `autogluon`，請比照對 `http://127.0.0.1:8006/predict`（`model_id: 'autogluon-tabular'`, `params: {'presets': 'medium_quality', 'time_limit': 15, 'use_macro_exog': False}`）補跑一筆確認。

---

## 九、階段 7：背景常駐建議、Mac 端連線與完成回報格式

### 9.1 建議背景常駐方式

若需長期提供 Mac 端連線，建議使用 `tmux` 視窗常駐執行（重連容易且方便看 log）：

```bash
tmux new-session -d -s forecast_engine \
  'cd /home/localadmin/CODE/forecast_engine && FORECAST_ENGINE_ROOT="/home/localadmin/CODE/forecast_engine" bash start_models.sh'
```

### 9.2 重開機後手動啟動

目前採用 `tmux` 常駐，**尚未設定 systemd 開機自動啟動**。DGX Spark 重開機後，請重新執行：

```bash
cd /home/localadmin/CODE/forecast_engine
tmux new-session -d -s forecast_engine \
  'cd /home/localadmin/CODE/forecast_engine && FORECAST_ENGINE_ROOT="/home/localadmin/CODE/forecast_engine" bash start_models.sh'
sleep 8
```

確認服務健康狀態：

```bash
curl -fsS http://127.0.0.1:8800/api/health && echo ""
curl -fsS http://127.0.0.1:8002/health && echo ""
curl -fsS http://127.0.0.1:8004/health && echo ""
curl -fsS http://127.0.0.1:8006/health && echo ""
tmux ls
```

查看啟動輸出或停止服務：

```bash
tmux attach -t forecast_engine
tmux kill-session -t forecast_engine
```

目前 `start_models.sh` 已依部署需求將服務綁定至 `0.0.0.0`；這會接受所有可達介面，若未設定防火牆限制，請勿將主機暴露至不可信網路。

### 9.3 Mac 端 SSH 埠轉發連線指令（供使用者參考）

服務就緒後，Mac 端透過以下指令轉發埠號到本地 `127.0.0.1`：

```bash
ssh -N \
  -L 8800:127.0.0.1:8800 \
  -L 8002:127.0.0.1:8002 \
  -L 8004:127.0.0.1:8004 \
  -L 8006:127.0.0.1:8006 \
  DGXSpark
```

### 9.4 遠端 LLM Agent 完成回報格式

完成安裝與驗收後，請依下列格式向使用者回報：
1. **環境與 CUDA 後端**：實際採用的 PyTorch 標籤（`cu130`／`cu129`／`cu128`）、PyTorch 版本與 `GB10` 矩陣乘法驗證結果。
2. **四組環境狀態**：`gateway`、`trainable`、`kronos`、`autogluon` 各別安裝結果（若 `autogluon` 降級停用，明確列出原因與已調整檔案）。
3. **VRAM 探針狀態**：`NvmlVramProbe` 實際輸出（正常或退回 `MockVramProbe`）。
4. **端對端 API 驗收表**：各模型 `/health` 狀態與合成 60 根 K 棒 `/predict` 實測的 `device`、`latency_ms` 與 `step1_q50`。
5. **常駐方式與 PID / tmux session**：目前服務是否在背景運行中及 log 路徑。

---

*本文件為純安裝與操作說明文件，未變更 YSOP_Spark_CLI 任何程式碼或設定，對 CLI 與 WEB 執行負載無影響。*
