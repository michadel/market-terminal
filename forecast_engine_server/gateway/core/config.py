"""Declarative YAML configuration loader & validators for QuantGlass (D-01, D-03, DEPL-01)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from typing_extensions import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from workers.common.umac_schema import AdapterTypeLiteral, DeviceLiteral, TimeframeLiteral


def _validate_http_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"URL must use http or https scheme with a valid hostname: {url!r}")
    return url.strip()


class AssetEntry(BaseModel):
    """Single configured market asset in configs/assets.yaml."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1)
    source: Literal["yfinance", "ccxt", "csv"]
    asset_class: Literal["equity", "etf", "crypto"]
    exchange: str | None = None
    default_timeframe: TimeframeLiteral = "1h"
    enabled: bool = True


class AssetsConfig(BaseModel):
    """Root schema for configs/assets.yaml."""

    model_config = ConfigDict(extra="forbid")

    assets: list[AssetEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def verify_unique_symbols(self) -> Self:
        seen: set[str] = set()
        for entry in self.assets:
            key = entry.symbol.strip().upper()
            if key in seen:
                raise ValueError(f"Duplicate asset symbol in assets.yaml: {entry.symbol!r}")
            seen.add(key)
        return self


class ModelEntry(BaseModel):
    """Single registered model adapter entry in configs/models.registry.yaml."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    model_id: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    tier: Literal[1, 2, 3]
    adapter_type: AdapterTypeLiteral
    worker_group: str = Field(min_length=1)
    worker_url: str
    remote_url: str | None = None
    device_preference: DeviceLiteral
    estimated_vram_mb: float = Field(ge=0.0, allow_inf_nan=False)
    priority: int = 100
    allow_cpu_fallback: bool = True
    role: Literal["champion", "challenger", "shadow", "retired"] = "champion"
    default_params: dict[str, Any] = Field(default_factory=dict)

    def params_for(self, timeframe: TimeframeLiteral, horizon: int) -> dict[str, Any]:
        """Resolve request-local presets without mutating the shared registry."""
        params = dict(self.default_params)
        if params.get("auto_profile", False):
            params.update(
                model_profile_params(
                    self.model_id,
                    timeframe,
                    horizon,
                    model_type=params.get("model_type"),
                )
            )
        return params

    @field_validator("worker_url")
    @classmethod
    def check_worker_url(cls, value: str) -> str:
        return _validate_http_url(value)

    @field_validator("remote_url")
    @classmethod
    def check_remote_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_http_url(value)


class ModelsRegistryConfig(BaseModel):
    """Root schema for configs/models.registry.yaml."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vram_budget_mb: float = Field(default=5200.0, gt=0.0, allow_inf_nan=False)
    safety_margin_mb: float = Field(default=400.0, ge=0.0, allow_inf_nan=False)
    models: list[ModelEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def verify_unique_models_and_worker_ports(self) -> Self:
        seen_ids: set[str] = set()
        endpoint_to_group: dict[tuple[str, int], str] = {}
        for m in self.models:
            mid = m.model_id.strip()
            if mid in seen_ids:
                raise ValueError(f"Duplicate model_id in models.registry.yaml: {m.model_id!r}")
            seen_ids.add(mid)

            parsed = urlparse(m.worker_url)
            host = (parsed.hostname or "").lower()
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            key = (host, port)
            existing_group = endpoint_to_group.get(key)
            if existing_group is not None and existing_group != m.worker_group:
                raise ValueError(
                    f"Port collision on {host}:{port} between distinct worker_group "
                    f"{existing_group!r} and {m.worker_group!r}"
                )
            endpoint_to_group[key] = m.worker_group
        return self

    def gpu_dispatch_order(self) -> list[ModelEntry]:
        """Return local GPU models sorted deterministically by (estimated_vram_mb, priority, model_id)."""
        gpu_models = [
            m
            for m in self.models
            if m.device_preference == "cuda" and m.estimated_vram_mb > 0.0 and m.role != "retired"
        ]
        return sorted(gpu_models, key=lambda m: (m.estimated_vram_mb, m.priority, m.model_id))


def load_assets_config(path: str | Path = "configs/assets.yaml") -> AssetsConfig:
    """Safely load and validate assets.yaml via yaml.safe_load (empty file -> empty list)."""
    raw_text = Path(path).read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw_text)
    if loaded is None:
        return AssetsConfig()
    if not isinstance(loaded, dict):
        raise ValueError("assets.yaml root must be a YAML mapping or empty")
    return AssetsConfig.model_validate(loaded)


def load_models_registry(path: str | Path = "configs/models.registry.yaml") -> ModelsRegistryConfig:
    """Safely load and validate models.registry.yaml via yaml.safe_load (empty file -> empty list)."""
    raw_text = Path(path).read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw_text)
    if loaded is None:
        return ModelsRegistryConfig()
    if not isinstance(loaded, dict):
        raise ValueError("models.registry.yaml root must be a YAML mapping or empty")
    return ModelsRegistryConfig.model_validate(loaded)


MODEL_PARAM_SCHEMAS: dict[str, list[dict[str, Any]]] = {
    "arch-garch": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "vol_model",
            "label": "波動率模型族",
            "type": "select",
            "options": ["GJR-GARCH", "GARCH", "EGARCH"],
            "default": "GJR-GARCH",
            "recommended": "GJR-GARCH",
            "recommended_range": "GJR-GARCH",
            "description": "GJR-GARCH 與 EGARCH 捕捉正負報酬非對稱波動衝擊",
        },
        {
            "key": "mean_model",
            "label": "均值方程式",
            "type": "select",
            "options": ["Zero", "Constant", "AR"],
            "default": "AR",
            "recommended": "AR",
            "recommended_range": "AR",
            "description": "AR 使用落後報酬估計均值；可與 Zero／Constant 進行樣本外比較",
        },
        {
            "key": "dist",
            "label": "殘差分配",
            "type": "select",
            "options": ["skewt", "t", "normal"],
            "default": "t",
            "recommended": "t",
            "recommended_range": "t",
            "description": "對稱 Student-t 分配兼顧厚尾防護與極端樣本估計穩定性（免除偏態參數過擬合）",
        },
        {
            "key": "p",
            "label": "ARCH 殘差階數 (p)",
            "type": "int",
            "min": 1,
            "max": 3,
            "step": 1,
            "default": 1,
            "recommended": 1,
            "recommended_range": "1",
            "description": "前期衝擊平方項落後期數 p",
        },
        {
            "key": "q",
            "label": "GARCH 變異階數 (q)",
            "type": "int",
            "min": 1,
            "max": 3,
            "step": 1,
            "default": 1,
            "recommended": 1,
            "recommended_range": "1",
            "description": "前期條件變異數自我回歸落後期數 q",
        },
        {
            "key": "simulations",
            "label": "蒙地卡羅路徑數",
            "type": "int",
            "min": 100,
            "max": 5000,
            "step": 100,
            "default": 5000,
            "recommended": 5000,
            "recommended_range": "5000",
            "description": "模擬路徑數；增加抽樣可降低尾部分位數的蒙地卡羅誤差",
        },
        {
            "key": "context_length",
            "label": "歷史回看 K 線數",
            "type": "int",
            "min": 40,
            "max": 5000,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "512–2048",
            "description": "依 K 線週期與預測根數選擇歷史長度",
        },
    ],
    "statsforecast-auto": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "family",
            "label": "統計模型族",
            "type": "select",
            "options": ["AutoARIMA", "AutoETS", "AutoTheta"],
            "default": "AutoETS",
            "recommended": "AutoETS",
            "recommended_range": "AutoETS",
            "description": "AutoETS 指數平滑在極端行情與常態行情皆顯著優於 AutoARIMA，且速度提升約 7 倍",
        },
        {
            "key": "seasonal",
            "label": "啟用季節性項",
            "type": "bool",
            "default": False,
            "recommended": False,
            "recommended_range": "關閉",
            "description": "金融價格多接近非季節隨機漫步，關閉可避免複製過去雜訊並維持毫秒級速度",
        },
        {
            "key": "season_length",
            "label": "季節週期長度",
            "type": "int",
            "min": 1,
            "max": 168,
            "step": 1,
            "default": 1,
            "recommended": 1,
            "recommended_range": "1",
            "description": "僅在明確存在週期性時調大（如日內 24 小時週期設為 24）",
        },
        {
            "key": "use_conformal",
            "label": "啟用滾動共形區間",
            "type": "bool",
            "default": False,
            "recommended": False,
            "recommended_range": "關閉",
            "description": "關閉時使用模型原生解析區間（Fast）；開啟時改用 ConformalIntervals 重複擬合校準",
        },
        {
            "key": "conformal_n_windows",
            "label": "共形校準視窗數",
            "type": "int",
            "min": 2,
            "max": 12,
            "step": 1,
            "default": 4,
            "recommended": 4,
            "recommended_range": "3–6",
            "description": "啟用共形區間時的滾動殘差校準視窗數量",
        },
        {
            "key": "max_p",
            "label": "AutoARIMA 最大 AR 階 (p)",
            "type": "int",
            "min": 1,
            "max": 5,
            "step": 1,
            "default": 2,
            "recommended": 2,
            "recommended_range": "1–3",
            "description": "AutoARIMA 搜尋之最大自回歸階數",
        },
        {
            "key": "max_q",
            "label": "AutoARIMA 最大 MA 階 (q)",
            "type": "int",
            "min": 1,
            "max": 5,
            "step": 1,
            "default": 2,
            "recommended": 2,
            "recommended_range": "1–3",
            "description": "AutoARIMA 搜尋之最大移動平均階數",
        },
        {
            "key": "use_log_transform",
            "label": "對數價格轉換",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "以自然對數價格建模並指數還原，可將劇烈百分比震盪轉為等方差誤差，極端行情更穩健",
        },
        {
            "key": "context_length",
            "label": "歷史回看 K 線數",
            "type": "int",
            "min": 40,
            "max": 5000,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "512–2048",
            "description": "依 K 線週期與預測根數選擇歷史長度",
        },
    ],
    "neuralforecast-nhits": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "windows_batch_size",
            "label": "每批訓練視窗數",
            "type": "int",
            "min": 1,
            "max": 128,
            "step": 1,
            "default": 32,
            "recommended": 32,
            "recommended_range": "16–32",
            "description": "減少批次大小可降低顯存用量，保持 1000 步訓練預算",
        },
        {
            "key": "model_type",
            "label": "神經網路架構",
            "type": "select",
            "options": ["xLSTM", "TimeXer", "NHITS", "TFT", "iTransformer", "RMoK", "NLinear", "DLinear"],
            "default": "xLSTM",
            "recommended": "xLSTM",
            "recommended_range": "xLSTM / TimeXer / iTransformer / RMoK",
            "description": "TimeXer/NHITS/TFT/xLSTM 原生支援 OHLC 與總經外生特徵；iTransformer 以多變量倒置注意力建模跨指標關係；RMoK 為多專家 KAN（Taylor/Jacobi/Wavelet）單變量基準；NLinear/DLinear 為線性基準",
        },
        {
            "key": "context_length",
            "label": "訓練回看視窗長度",
            "type": "int",
            "min": 64,
            "max": 5000,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "1024–4096",
            "description": "按預測根數分組，歷史不足時使用實際可用資料",
        },
        {
            "key": "input_size",
            "label": "自回歸輸入視窗",
            "type": "int",
            "min": 12,
            "max": 256,
            "step": 1,
            "default": 96,
            "recommended": 96,
            "recommended_range": "32–256",
            "description": "自動模式參考約兩倍預測根數並對齊 16 根 patch，另依週期設定下限",
        },
        {
            "key": "max_steps",
            "label": "梯度訓練步數",
            "type": "int",
            "min": 10,
            "max": 1000,
            "step": 10,
            "default": 1000,
            "recommended": 1000,
            "recommended_range": "1000",
            "description": "採用 Nixtla 深度神經網路 1000 步訓練預算（線性基準 NLinear/DLinear 建議 500 步）",
        },
        {
            "key": "learning_rate",
            "label": "學習率 (LR)",
            "type": "float",
            "min": 0.0001,
            "max": 0.02,
            "step": 0.0002,
            "default": 0.001,
            "recommended": 0.001,
            "recommended_range": "0.0005–0.002",
            "description": "Adam / AdamW 優化器學習率",
        },
        {
            "key": "optimizer",
            "label": "優化器 (Optimizer)",
            "type": "select",
            "options": ["AdamW", "Adam"],
            "default": "AdamW",
            "recommended": "AdamW",
            "recommended_range": "AdamW / Adam",
            "description": "TimeXer/iTransformer/xLSTM/TFT 建議 AdamW（解耦權重衰減抑制高維模型過擬合）；NHITS/RMoK/線性基準維持 Adam",
        },
        {
            "key": "weight_decay",
            "label": "權重衰減 (Weight Decay)",
            "type": "float",
            "min": 0.0,
            "max": 0.1,
            "step": 0.001,
            "default": 0.01,
            "recommended": 0.01,
            "recommended_range": "0.001–0.01",
            "description": "AdamW 解耦 L2 正則強度（建議 0.01；若改用 Adam 建議設為 0）",
        },
        {
            "key": "hidden_size",
            "label": "隱藏層寬度",
            "type": "int",
            "min": 32,
            "max": 512,
            "step": 32,
            "default": 128,
            "recommended": 128,
            "recommended_range": "128–256",
            "applies_to": ["TimeXer", "NHITS", "TFT", "iTransformer", "xLSTM"],
            "description": "TimeXer/iTransformer/NHITS 建議 256 維；xLSTM/TFT 在 2060 6GB 建議 128 維並自動對齊頭數或 16 倍數",
        },
        {
            "key": "dropout",
            "label": "正則化 Dropout",
            "type": "float",
            "min": 0.0,
            "max": 0.5,
            "step": 0.05,
            "default": 0.1,
            "recommended": 0.1,
            "recommended_range": "0.1–0.15",
            "description": "TimeXer/iTransformer/xLSTM/RMoK 建議 0.1；NHITS/TFT 建議 0.15",
        },
        {
            "key": "e_layers",
            "label": "編碼器層數 (e_layers)",
            "type": "int",
            "min": 1,
            "max": 4,
            "step": 1,
            "default": 2,
            "recommended": 2,
            "recommended_range": "2",
            "applies_to": ["TimeXer", "iTransformer"],
            "description": "TimeXer 與 iTransformer 編碼器堆疊層數（2 層兼顧特徵融合與 RTX 2060 延遲）",
        },
        {
            "key": "n_heads",
            "label": "多頭注意力頭數 (n_heads)",
            "type": "int",
            "min": 2,
            "max": 8,
            "step": 2,
            "default": 4,
            "recommended": 4,
            "recommended_range": "4",
            "applies_to": ["TimeXer", "TFT", "iTransformer"],
            "description": "TimeXer / TFT / iTransformer 注意力頭數，隱藏維度會自動對齊其整數倍",
        },
        {
            "key": "xlstm_backbone",
            "label": "xLSTM 記憶單元類型",
            "type": "select",
            "options": ["mLSTM", "sLSTM"],
            "default": "mLSTM",
            "recommended": "mLSTM",
            "recommended_range": "mLSTM",
            "applies_to": ["xLSTM"],
            "description": "mLSTM 支援純 PyTorch 矩陣記憶並相容 Windows CUDA；sLSTM 若無本機 C++ 編譯環境將自動退回 mLSTM",
        },
        {
            "key": "xlstm_n_blocks",
            "label": "xLSTM 堆疊區塊數",
            "type": "int",
            "min": 1,
            "max": 4,
            "step": 1,
            "default": 2,
            "recommended": 2,
            "recommended_range": "2",
            "applies_to": ["xLSTM"],
            "description": "xLSTM encoder_n_blocks 區塊數量（2 區塊在 6GB 顯存下具備穩定收斂性）",
        },
        {
            "key": "rmok_taylor_order",
            "label": "RMoK 泰勒專家階數",
            "type": "int",
            "min": 1,
            "max": 5,
            "step": 1,
            "default": 3,
            "recommended": 3,
            "recommended_range": "2–3",
            "applies_to": ["RMoK"],
            "description": "TaylorKANLayer 多項式階數，過高容易對財務雜訊過擬合",
        },
        {
            "key": "rmok_jacobi_degree",
            "label": "RMoK 雅可比專家階數",
            "type": "int",
            "min": 2,
            "max": 8,
            "step": 1,
            "default": 6,
            "recommended": 6,
            "recommended_range": "4–6",
            "applies_to": ["RMoK"],
            "description": "JacobiKANLayer 正交多項式階數，用於擬合非線性趨勢與震盪曲率",
        },
        {
            "key": "rmok_wavelet",
            "label": "RMoK 小波專家核函數",
            "type": "select",
            "options": ["mexican_hat", "morlet", "dog", "meyer", "shannon"],
            "default": "mexican_hat",
            "recommended": "mexican_hat",
            "recommended_range": "mexican_hat",
            "applies_to": ["RMoK"],
            "description": "WaveKANLayer 選用之連續小波基函數；mexican_hat 計算穩定且適合捕捉短期尖峰",
        },
        {
            "key": "scaler_type",
            "label": "視窗標準化器",
            "type": "select",
            "options": ["standard", "robust", "revin"],
            "default": "robust",
            "recommended": "robust",
            "recommended_range": "robust",
            "description": "中位數與四分位距正規化（robust）對極端崩盤離群值具備更佳抗干擾性",
        },
        {
            "key": "smooth_interpolation",
            "label": "自適應平滑降採樣",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "applies_to": ["NHITS"],
            "description": "依預測步長動態放大 NHITS 頻率降採樣率以消除鋸齒狀震盪",
        },
        {
            "key": "use_conformal",
            "label": "啟用 Split-CQR 保形校準",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "以嚴格時間順序切分樣本外殘差校正 MQLoss 區間覆蓋率",
        },
        {
            "key": "use_macro_exog",
            "label": "啟用總經與跨資產外生特徵",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "applies_to": ["TimeXer", "NHITS", "TFT", "iTransformer", "xLSTM"],
            "description": "除個股 OHLC 外，額外輸入債券利差、IG/HY 信用利差（FRED BAMLC0A0CM / BAMLH0A0HYM2）、等權標普、SP500、NASDAQ100、VIX、黃金、原油、PPI、CPI 與個股 trailing PE（TimeXer/NHITS/TFT/xLSTM 與 iTransformer 多變量面板生效）",
        },
    ],
    "darts-conformal": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "conformal_method",
            "label": "共形校準方法",
            "type": "select",
            "options": ["ConformalNaiveModel", "ConformalQRModel"],
            "default": "ConformalQRModel",
            "recommended": "ConformalQRModel",
            "recommended_range": "ConformalQRModel",
            "description": "CQR 使用分位數模型的樣本外殘差校正區間；需保留足夠校準資料",
        },
        {
            "key": "base_model",
            "label": "基礎預測模型",
            "type": "select",
            "options": ["Ridge", "QuantileLinear", "LightGBM"],
            "default": "QuantileLinear",
            "recommended": "QuantileLinear",
            "recommended_range": "QuantileLinear",
            "description": "本專案採用 QuantileLinear 作為 CQR 基礎；可與 Ridge／LightGBM 進行樣本外比較",
        },
        {
            "key": "context_length",
            "label": "訓練回看視窗長度",
            "type": "int",
            "min": 64,
            "max": 5000,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "512–2048",
            "description": "保留足夠訓練資料與尾段共形校準視窗",
        },
        {
            "key": "lags",
            "label": "回歸落後期數",
            "type": "int",
            "min": 4,
            "max": 96,
            "step": 2,
            "default": 32,
            "recommended": 32,
            "recommended_range": "16–32",
            "description": "對數報酬率自回歸使用的過去落後期數",
        },
        {
            "key": "alpha",
            "label": "正則化強度 (alpha)",
            "type": "float",
            "min": 0.01,
            "max": 200.0,
            "step": 1.0,
            "default": 25.0,
            "recommended": 25.0,
            "recommended_range": "10.0–50.0",
            "description": "Ridge L2 正則化係數（切換 QuantileLinear 時自動等比縮放為 L1 權重）",
        },
        {
            "key": "cal_length",
            "label": "共形校準樣本長",
            "type": "int",
            "min": 12,
            "max": 240,
            "step": 1,
            "default": 96,
            "recommended": 96,
            "recommended_range": "64–120",
            "description": "時間切分後段保留用於計算共形殘差的滾動視窗長度（96 根降低極端行情分位數估計雜訊）",
        },
        {
            "key": "cal_num_samples",
            "label": "分位數取樣數",
            "type": "int",
            "min": 50,
            "max": 1000,
            "step": 25,
            "default": 300,
            "recommended": 300,
            "recommended_range": "200–500",
            "description": "Conformal 包裝器模擬殘差累積路徑的抽樣數量",
        },
        {
            "key": "symmetric",
            "label": "對稱共形殘差",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "開啟可確保上下界擴張對稱，減少近期單邊行情造成的偏斜",
        },
    ],
    "timesfm-2.5": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "context_length",
            "label": "最大上下文長度",
            "type": "int",
            "min": 32,
            "max": 2048,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "512–2048",
            "description": "2060 6GB 的單序列設定；依週期與預測根數調整回看長度",
        },
        {
            "key": "use_xreg",
            "label": "啟用確定性日曆回歸 (xreg)",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "使用官方 xreg 介面加入已知未來日曆特徵，效果需依標的與週期評估",
        },
        {
            "key": "xreg_mode",
            "label": "xreg 疊加順序",
            "type": "select",
            "options": ["timesfm + xreg", "xreg + timesfm"],
            "default": "timesfm + xreg",
            "recommended": "timesfm + xreg",
            "recommended_range": "timesfm + xreg",
            "description": "timesfm + xreg 先輸出模型預測再回歸殘差；另一選項先移除回歸成分",
        },
        {
            "key": "ridge",
            "label": "xreg 嶺回歸正則強度",
            "type": "float",
            "min": 0.1,
            "max": 100.0,
            "step": 0.5,
            "default": 10.0,
            "recommended": 10.0,
            "recommended_range": "5.0–25.0",
            "description": "外生日曆協變量 L2 正則化係數",
        },
        {
            "key": "normalize_inputs",
            "label": "內建輸入正規化",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "於編譯解碼器前進行序列尺度縮放並於輸出還原",
        },
        {
            "key": "use_continuous_quantile_head",
            "label": "連續分位預測頭",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "使用 TimesFM 2.5 可選的連續分位頭輸出預測區間",
        },
        {
            "key": "force_flip_invariance",
            "label": "正負對稱翻轉不變性",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "正反符號平均解碼以抑制數值飄移",
        },
    ],
    "chronos-2": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "context_length",
            "label": "歷史上下文長度",
            "type": "int",
            "min": 32,
            "max": 2048,
            "step": 1,
            "default": 1024,
            "recommended": 1024,
            "recommended_range": "512–2048",
            "description": "2060 6GB 預設範圍；依 K 線週期與預測根數選取",
        },
        {
            "key": "covariate_mode",
            "label": "因果協變量模式",
            "type": "select",
            "options": ["past_and_calendar", "past_only", "none"],
            "default": 'none',
            "recommended": 'none',
            "recommended_range": "none / past_only / past_and_calendar",
            "description": "官方支援歷史與已知未來協變量；本專案預設純價格，協變量效果需樣本外驗證",
        },
    ],
    "kronos-small": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "sample_batch_size",
            "label": "每批採樣路徑數",
            "type": "int",
            "min": 1,
            "max": 8,
            "step": 1,
            "default": 4,
            "recommended": 4,
            "recommended_range": "1–4",
            "description": "逐批產生路徑再合併分位數，限制長視窗的顯存用量",
        },
        {
            "key": "model_variant",
            "label": "預訓練權重規格",
            "type": "select",
            "options": ["NeoQuasar/Kronos-small", "NeoQuasar/Kronos-mini", "NeoQuasar/Kronos-base"],
            "default": "NeoQuasar/Kronos-small",
            "recommended": "NeoQuasar/Kronos-small",
            "recommended_range": "NeoQuasar/Kronos-small",
            "description": "Kronos-small (24.7M, ctx<=512)、mini (4.1M, ctx<=2048) 或 base (102M, ctx<=512)",
        },
        {
            "key": "sample_count",
            "label": "自回歸採樣路徑數",
            "type": "int",
            "min": 4,
            "max": 64,
            "step": 4,
            "default": 64,
            "recommended": 64,
            "recommended_range": "64",
            "description": "本專案以 64 條路徑估計 q10–q90，分批採樣限制顯存",
        },
        {
            "key": "temperature",
            "label": "採樣溫度 (T)",
            "type": "float",
            "min": 0.2,
            "max": 2.0,
            "step": 0.05,
            "default": 1.0,
            "recommended": 1.0,
            "recommended_range": "1.0",
            "description": "採用 Kronos 官方推論示例的採樣溫度",
        },
        {
            "key": "top_p",
            "label": "核採樣門檻 (top_p)",
            "type": "float",
            "min": 0.5,
            "max": 1.0,
            "step": 0.02,
            "default": 0.9,
            "recommended": 0.9,
            "recommended_range": "0.9",
            "description": "採用 Kronos 官方推論示例的核採樣門檻",
        },
        {
            "key": "top_k",
            "label": "Top-K 截斷數",
            "type": "int",
            "min": 0,
            "max": 100,
            "step": 5,
            "default": 0,
            "recommended": 0,
            "recommended_range": "0",
            "description": "每步僅從前 K 高機率 Token 抽樣（0 代表不截斷）",
        },
        {
            "key": "max_context",
            "label": "最大上下文長度",
            "type": "int",
            "min": 32,
            "max": 2048,
            "step": 32,
            "default": 256,
            "recommended": 256,
            "recommended_range": "256–512",
            "description": "small/base 上限 512，mini 上限 2048；自動模式依預測根數切換",
        },
        {
            "key": "clip",
            "label": "輸入標準化截斷倍數",
            "type": "float",
            "min": 2.0,
            "max": 10.0,
            "step": 0.5,
            "default": 3.0,
            "recommended": 3.0,
            "recommended_range": "3.0–5.0",
            "description": "OHLCV 視窗 z-score 截斷範圍 [-3, +3]，防止極端尖峰撐爆 VQ Tokenizer 編碼區間",
        },
    ],
    "fincast-fts": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "max_context",
            "label": "最大上下文長度",
            "type": "int",
            "min": 32,
            "max": 2048,
            "step": 32,
            "default": 512,
            "recommended": 512,
            "recommended_range": "512",
            "description": "本專案 2060 6GB 推論回看上限 512 根；Transformer FP16、輸出頭 FP32",
        },
        {
            "key": "dtype",
            "label": "張量計算精度",
            "type": "select",
            "options": ["float16", "float32"],
            "default": "float16",
            "recommended": "float16",
            "recommended_range": "float16",
            "description": "float16 僅降階 Transformer 層（輸出頭維持 FP32 防階梯量化）；float32 佔用顯存較高",
        },
        {
            "key": "point_forecast_mode",
            "label": "點預測輸出模式",
            "type": "select",
            "options": ["median", "mean"],
            "default": "median",
            "recommended": "median",
            "recommended_range": "median",
            "description": "使用分位中位數或平均頭作為點預測輸出",
        },
        {
            "key": "normalize",
            "label": "外部序列再標準化",
            "type": "bool",
            "default": False,
            "recommended": False,
            "recommended_range": "關閉",
            "description": "保留模型內建正規化；外部額外標準化需依資料驗證",
        },
        {
            "key": "window_size",
            "label": "趨勢殘差分解視窗",
            "type": "int",
            "min": 0,
            "max": 64,
            "step": 4,
            "default": 0,
            "recommended": 0,
            "recommended_range": "0",
            "description": "移動平均趨勢／殘差拆分視窗（0 代表關閉；2 以上分別推論趨勢與殘差後相加）",
        },
        {
            "key": "freq_code",
            "label": "週期頻率編碼",
            "type": "select",
            "options": ["0", "1", "2"],
            "default": "0",
            "recommended": "0",
            "recommended_range": "0",
            "description": "0=高頻(1m–1d)；1=中頻(週／月)；2=低頻(季／年)",
        },
    ],
    "autogluon-tabular": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "套用 2060 6GB 預設組合，關閉後可手動調整所有參數",
        },
        {
            "key": "time_limit",
            "label": "訓練時間上限 (秒)",
            "type": "int",
            "min": 10,
            "max": 3600,
            "step": 5,
            "default": 30,
            "recommended": 30,
            "recommended_range": "30–60",
            "description": "互動模式依預測根數自動配置 30／45／60 秒訓練預算；關閉自動設定後可手動覆寫至最高 3600 秒",
        },
        {
            "key": "presets",
            "label": "集成品質預設 (Presets)",
            "type": "select",
            "options": ["best_quality", "high_quality", "medium_quality"],
            "default": "best_quality",
            "recommended": "best_quality",
            "recommended_range": "best_quality",
            "description": "best_quality 啟用時間區塊分組 Stacking/Bagging 集成；medium_quality 適合低延遲快速驗證",
        },
        {
            "key": "use_conformal",
            "label": "啟用 Split-CQR 保形校準",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "於樣本末端不重疊時間校準視窗計算有限樣本 Split-CQR 殘差分位數以穩定覆蓋率",
        },
        {
            "key": "use_macro_exog",
            "label": "啟用總經與跨資產外生特徵",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "結合個股 OHLC 幾何特徵與嚴格因果總經／跨資產外生序列，包含 IG/HY 信用利差（FRED BAMLC0A0CM / BAMLH0A0HYM2）與個股 trailing PE",
        },
        {
            "key": "context_length",
            "label": "歷史回看 K 線數",
            "type": "int",
            "min": 128,
            "max": 2048,
            "step": 1,
            "default": 512,
            "recommended": 512,
            "recommended_range": "512–1024",
            "description": "依 K 線週期與預測根數調整訓練歷史長度（互動模式上限 512／768／1024 根）",
        },
    ],
    "kit": [
        {
            "key": "auto_profile",
            "label": "依週期與預測根數自動設定",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "依 K 線週期套用對應的歷史上下文長度與取樣預設，關閉後可手動覆寫",
        },
        {
            "key": "model_variant",
            "label": "預訓練權重變體",
            "type": "select",
            "options": ["step_market_284M", "step_market_284M_train260410"],
            "default": "step_market_284M",
            "recommended": "step_market_284M",
            "recommended_range": "step_market_284M",
            "description": "step_market_284M 涵蓋 A 股、美股與加密貨幣（訓練截止 2025-12-31）；train260410 僅含 A 股（截止 2026-03-09）",
        },
        {
            "key": "market",
            "label": "市場統計與交易時段模板",
            "type": "select",
            "options": ["auto", "us", "ashare", "crypto"],
            "default": "auto",
            "recommended": "auto",
            "recommended_range": "auto",
            "description": "決定統計縮放鍵值與盤中時段模板；auto 依標的名推斷（未收錄標的預設借用 us）",
        },
        {
            "key": "borrow_instrument",
            "label": "未見標的借用嵌入代碼",
            "type": "str",
            "default": "AAPL",
            "recommended": "AAPL",
            "recommended_range": "AAPL",
            "description": "當標的未在訓練表 instruments.json 內時，借用該標的的類股與標的嵌入向量",
        },
        {
            "key": "no_embedding",
            "label": "免嵌入模式",
            "type": "bool",
            "default": False,
            "recommended": False,
            "recommended_range": "關閉",
            "description": "開啟時將類股與標的嵌入固定為 0（NULL 槽位），可對照借用嵌入的影響",
        },
        {
            "key": "sample_count",
            "label": "流匹配取樣路徑數",
            "type": "int",
            "min": 4,
            "max": 64,
            "step": 4,
            "default": 16,
            "recommended": 16,
            "recommended_range": "16–32",
            "description": "產生未來路徑樣本數以計算分位數區間",
        },
        {
            "key": "steps",
            "label": "ODE 積分步數",
            "type": "int",
            "min": 4,
            "max": 64,
            "step": 4,
            "default": 16,
            "recommended": 16,
            "recommended_range": "16–32",
            "description": "Rectified Flow 從雜訊積分至價格空間的步數，預設 16 步兼顧速度與品質",
        },
        {
            "key": "solver",
            "label": "數值積分器",
            "type": "select",
            "options": ["euler", "heun"],
            "default": "euler",
            "recommended": "euler",
            "recommended_range": "euler",
            "description": "Euler 每步計算一次速度場；Heun 為二階積分（每步計算兩次）",
        },
        {
            "key": "precision",
            "label": "張量推論精度",
            "type": "select",
            "options": ["bf16", "fp16", "fp32"],
            "default": "bf16",
            "recommended": "bf16",
            "recommended_range": "bf16",
            "description": "於 CUDA 裝置啟用自動混合精度；CPU 推論自動維持 FP32",
        },
        {
            "key": "chunk_size",
            "label": "批次切塊大小",
            "type": "int",
            "min": 1,
            "max": 256,
            "step": 8,
            "default": 32,
            "recommended": 32,
            "recommended_range": "16–32",
            "description": "單次前向傳播同時處理的路徑批次上限，可限制顯存峰值",
        },
        {
            "key": "max_context",
            "label": "最大上下文長度",
            "type": "int",
            "min": 16,
            "max": 2048,
            "step": 16,
            "default": 960,
            "recommended": 960,
            "recommended_range": "250–1200",
            "description": "歷史視窗長度上限；預設依週期對應訓練標準（5m=960、15m=800、1h=400、1d=250）",
        },
        {
            "key": "fit_context_to_history",
            "label": "依可用歷史收縮視窗",
            "type": "bool",
            "default": True,
            "recommended": True,
            "recommended_range": "開啟",
            "description": "開啟時若歷史少於最大上下文長度則直接貼合實際根數，避免過度補零",
        },
    ],
}


def model_profile_params(
    model_id: str,
    timeframe: TimeframeLiteral,
    horizon: int,
    model_type: str | None = None,
) -> dict[str, Any]:
    """Project presets based on upstream APIs, sized for a single RTX 2060 6GB.

    Horizon thresholds and financial lookbacks are project heuristics. Upstream
    sources and hardware adaptations are documented in reports/model_parameter_presets.md.
    """
    band = 0 if horizon <= 12 else (1 if horizon <= 48 else 2)
    context_by_timeframe = {
        "1m": 2048, "5m": 2048, "15m": 1024, "1h": 1024, "4h": 768, "1d": 512,
    }
    input_by_timeframe = {
        "1m": 128, "5m": 128, "15m": 96, "1h": 96, "4h": 64, "1d": 32,
    }
    kronos_context_by_timeframe = {
        "1m": 512, "5m": 512, "15m": 512, "1h": 256, "4h": 256, "1d": 256,
    }
    kit_context_by_timeframe = {
        "1m": 1200, "5m": 960, "15m": 800, "1h": 400, "4h": 360, "1d": 250,
    }
    context = context_by_timeframe[timeframe]
    context = min(2048, max(context, (512, 1024, 2048)[band]))
    input_size = min(256, max(input_by_timeframe[timeframe], ((2 * horizon + 15) // 16) * 16))
    nf_context = min(4096, max(context, (1024, 2048, 4096)[band]))
    nf_arch_profiles: dict[str, dict[str, Any]] = {
        "TimeXer": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "AdamW",
            "weight_decay": 0.01,
            "hidden_size": 256,
            "dropout": 0.1,
            "windows_batch_size": (32, 32, 16)[band],
            "e_layers": 2,
            "n_heads": 4,
            "scaler_type": "robust",
            "use_macro_exog": True,
        },
        "iTransformer": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "AdamW",
            "weight_decay": 0.01,
            "hidden_size": 256,
            "dropout": 0.1,
            "windows_batch_size": (32, 32, 16)[band],
            "e_layers": 2,
            "n_heads": 4,
            "scaler_type": "robust",
            "use_macro_exog": True,
        },
        "xLSTM": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "AdamW",
            "weight_decay": 0.01,
            "hidden_size": 128,
            "dropout": 0.1,
            "windows_batch_size": (32, 16, 16)[band],
            "xlstm_backbone": "mLSTM",
            "xlstm_n_blocks": 2,
            "scaler_type": "robust",
            "use_macro_exog": True,
        },
        "RMoK": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "Adam",
            "weight_decay": 0.0,
            "dropout": 0.1,
            "windows_batch_size": (32, 32, 16)[band],
            "rmok_taylor_order": 3,
            "rmok_jacobi_degree": 6,
            "rmok_wavelet": "mexican_hat",
            "scaler_type": "robust",
        },
        "NHITS": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "Adam",
            "weight_decay": 0.0,
            "hidden_size": 256,
            "dropout": 0.15,
            "windows_batch_size": (32, 32, 16)[band],
            "smooth_interpolation": True,
            "scaler_type": "robust",
            "use_macro_exog": True,
        },
        "TFT": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 1000,
            "learning_rate": 0.001,
            "optimizer": "AdamW",
            "weight_decay": 0.01,
            "hidden_size": 128,
            "dropout": 0.15,
            "windows_batch_size": (32, 16, 16)[band],
            "n_heads": 4,
            "scaler_type": "robust",
            "use_macro_exog": True,
        },
        "NLinear": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 500,
            "learning_rate": 0.005,
            "optimizer": "Adam",
            "weight_decay": 0.0,
            "dropout": 0.0,
            "windows_batch_size": (32, 32, 32)[band],
            "scaler_type": "robust",
        },
        "DLinear": {
            "context_length": nf_context,
            "input_size": input_size,
            "max_steps": 500,
            "learning_rate": 0.005,
            "optimizer": "Adam",
            "weight_decay": 0.0,
            "dropout": 0.0,
            "windows_batch_size": (32, 32, 32)[band],
            "scaler_type": "robust",
        },
    }
    arch_key = str(model_type or "xLSTM").strip()
    nf_profile = nf_arch_profiles.get(arch_key, nf_arch_profiles["xLSTM"])
    profiles = {
        "arch-garch": {"context_length": context, "simulations": 5000},
        "statsforecast-auto": {"context_length": context},
        "neuralforecast-nhits": nf_profile,
        "darts-conformal": {
            "context_length": context,
            "cal_length": (96, 160, 240)[band],
            "lags": (32, 48, 64)[band],
        },
        "timesfm-2.5": {"context_length": context, "use_continuous_quantile_head": True},
        "chronos-2": {"context_length": context},
        "kronos-small": {
            "max_context": max(kronos_context_by_timeframe[timeframe], (256, 512, 512)[band]),
            "sample_count": 64,
            "sample_batch_size": 4,
            "temperature": 1.0,
            "top_p": 0.9,
        },
        "kit": {
            "max_context": kit_context_by_timeframe[timeframe],
            "sample_count": 16,
            "steps": 16,
            "solver": "euler",
            "precision": "bf16",
            "chunk_size": 32,
        },
        "fincast-fts": {"max_context": 512, "dtype": "float16"},
        "autogluon-tabular": {
            "context_length": min(context, (512, 768, 1024)[band]),
            "time_limit": (30, 45, 60)[band],
            "presets": "best_quality",
        },
    }
    return profiles.get(model_id, {})


def get_model_param_schema(model_id: str) -> list[dict[str, Any]]:
    """Return UI/validation parameter schema list for a registered model_id."""
    return [dict(item) for item in MODEL_PARAM_SCHEMAS.get(model_id, [])]


def sanitize_model_params(model_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Validate and coerce incoming parameter updates against MODEL_PARAM_SCHEMAS while preserving diagnostic flags."""
    schema_by_key = {item["key"]: item for item in MODEL_PARAM_SCHEMAS.get(model_id, [])}
    cleaned: dict[str, Any] = {}
    for key, val in params.items():
        spec = schema_by_key.get(key)
        if spec is None:
            cleaned[key] = val
            continue
        ptype = spec["type"]
        if ptype == "int":
            raw_f = float(val)
            if not math.isfinite(raw_f):
                raise ValueError(f"Non-finite numeric value for parameter {key!r} on {model_id!r}")
            iv = int(round(raw_f))
            lower_bound = int(spec["min"])
            upper_bound = int(spec["max"]) if spec.get("max") is not None else iv
            cleaned[key] = max(lower_bound, min(upper_bound, iv))
        elif ptype == "float":
            fv = float(val)
            if not math.isfinite(fv):
                raise ValueError(f"Non-finite float value for parameter {key!r} on {model_id!r}")
            cleaned[key] = round(max(float(spec["min"]), min(float(spec["max"]), fv)), 6)
        elif ptype == "bool":
            if isinstance(val, str):
                cleaned[key] = val.strip().lower() in ("1", "true", "yes", "on")
            else:
                cleaned[key] = bool(val)
        elif ptype == "select":
            sv = str(val)
            options = [str(o) for o in spec["options"]]
            if sv not in options:
                raise ValueError(f"Invalid value {sv!r} for parameter {key!r} on {model_id!r}; expected one of {options}")
            cleaned[key] = sv
        else:
            cleaned[key] = val
    return cleaned
