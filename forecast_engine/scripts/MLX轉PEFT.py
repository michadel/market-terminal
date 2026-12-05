#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
from safetensors.numpy import load_file, save_file

秩 = 8
層起 = 20
層迄 = 35
張量數 = 224
基座 = "Qwen/Qwen3-4B-Base"
基座版本 = "906bfd4b4dc7f14ee4320094d8b41684abff8539"
縮放 = 20.0
dropout = 0.0
模組維度 = {
    "self_attn.q_proj": (2560, 4096),
    "self_attn.k_proj": (2560, 1024),
    "self_attn.v_proj": (2560, 1024),
    "self_attn.o_proj": (4096, 2560),
    "mlp.gate_proj": (2560, 9728),
    "mlp.up_proj": (2560, 9728),
    "mlp.down_proj": (9728, 2560),
}
名稱樣式 = re.compile(r"^model\.layers\.(\d+)\.([a-z0-9_.]+)\.lora_([ab])$")
輸出樣式 = re.compile(r"^base_model\.model\.model\.layers\.(\d+)\.([a-z0-9_.]+)\.lora_([AB])\.weight$")


def 讀取來源(來源: Path) -> tuple[Path, dict[str, np.ndarray]]:
    路徑 = 來源 / "adapters.safetensors" if 來源.is_dir() else 來源
    if not 路徑.is_file():
        raise SystemExit(f"[MLX轉PEFT] 找不到 MLX 權重檔: {路徑}")
    return 路徑, load_file(str(路徑))


def 解析張量(張量群: dict[str, np.ndarray]) -> dict[tuple[int, str], dict[str, np.ndarray]]:
    轉接: dict[tuple[int, str], dict[str, np.ndarray]] = {}
    for 名稱, 矩陣 in 張量群.items():
        匹配 = 名稱樣式.match(名稱)
        if 匹配 is None:
            raise SystemExit(f"[MLX轉PEFT] 無法辨識的張量名稱: {名稱}")
        層號 = int(匹配.group(1))
        模組 = 匹配.group(2)
        端 = 匹配.group(3)
        if 模組 not in 模組維度:
            raise SystemExit(f"[MLX轉PEFT] 非預期的目標模組: {名稱}")
        項目 = 轉接.setdefault((層號, 模組), {})
        if 端 in 項目:
            raise SystemExit(f"[MLX轉PEFT] 重複的張量: {名稱}")
        項目[端] = 矩陣
    return 轉接


def 驗證來源(張量群: dict[str, np.ndarray], 轉接: dict[tuple[int, str], dict[str, np.ndarray]]) -> None:
    if len(張量群) != 張量數:
        raise SystemExit(f"[MLX轉PEFT] 張量總數應為 {張量數}，實得 {len(張量群)}")
    層號集 = sorted({層號 for 層號, _ in 轉接})
    預期層號 = list(range(層起, 層迄 + 1))
    if 層號集 != 預期層號:
        raise SystemExit(f"[MLX轉PEFT] 層號應恰好為 {層起}～{層迄}，實得 {層號集}")
    if len(轉接) != len(預期層號) * len(模組維度):
        raise SystemExit(f"[MLX轉PEFT] 層與模組組合數不正確: {len(轉接)}")
    for (層號, 模組), 項目 in sorted(轉接.items()):
        if set(項目) != {"a", "b"}:
            raise SystemExit(f"[MLX轉PEFT] 層 {層號} 模組 {模組} 缺少 A 或 B 端")
        輸入維, 輸出維 = 模組維度[模組]
        a, b = 項目["a"], 項目["b"]
        if a.dtype != np.float32 or b.dtype != np.float32:
            raise SystemExit(f"[MLX轉PEFT] 層 {層號} 模組 {模組} 的 dtype 不是 F32")
        if a.shape != (輸入維, 秩):
            raise SystemExit(f"[MLX轉PEFT] 層 {層號} 模組 {模組} 的 lora_a 形狀應為 {(輸入維, 秩)}，實得 {a.shape}")
        if b.shape != (秩, 輸出維):
            raise SystemExit(f"[MLX轉PEFT] 層 {層號} 模組 {模組} 的 lora_b 形狀應為 {(秩, 輸出維)}，實得 {b.shape}")


def 轉換(轉接: dict[tuple[int, str], dict[str, np.ndarray]]) -> dict[str, np.ndarray]:
    輸出: dict[str, np.ndarray] = {}
    for (層號, 模組), 項目 in sorted(轉接.items()):
        前綴 = f"base_model.model.model.layers.{層號}.{模組}"
        輸出[f"{前綴}.lora_A.weight"] = np.ascontiguousarray(項目["a"].T, dtype=np.float32)
        輸出[f"{前綴}.lora_B.weight"] = np.ascontiguousarray(項目["b"].T, dtype=np.float32)
    return 輸出


def 完整目標(轉接: dict[tuple[int, str], dict[str, np.ndarray]]) -> list[str]:
    return sorted(f"model.layers.{層號}.{模組}" for 層號, 模組 in 轉接)


def 驗證目標(轉接: dict[tuple[int, str], dict[str, np.ndarray]], 目標群: list[str]) -> None:
    預期數 = (層迄 - 層起 + 1) * len(模組維度)
    if len(目標群) != 預期數:
        raise SystemExit(f"[MLX轉PEFT] target_modules 應為 {預期數} 條完整層名，實得 {len(目標群)}")
    if len(set(目標群)) != len(目標群):
        raise SystemExit("[MLX轉PEFT] target_modules 有重複條目")
    應有 = {f"model.layers.{層號}.{模組}" for 層號, 模組 in 轉接}
    if set(目標群) != 應有:
        缺 = sorted(應有 - set(目標群))[:3]
        多 = sorted(set(目標群) - 應有)[:3]
        raise SystemExit(f"[MLX轉PEFT] target_modules 與權重層名不符，缺 {缺} 多 {多}")
    for 名稱 in 目標群:
        if not 名稱.startswith("model.layers."):
            raise SystemExit(f"[MLX轉PEFT] target_modules 必須是完整層路徑: {名稱}")


def 寫設定(輸出目錄: Path, 基座名: str, 修訂: str, 目標群: list[str]) -> Path:
    設定 = {
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "base_model_name_or_path": 基座名,
        "r": 秩,
        "lora_alpha": int(縮放),
        "lora_dropout": dropout,
        "bias": "none",
        "fan_in_fan_out": False,
        "init_lora_weights": True,
        "target_modules": 目標群,
    }
    if 修訂:
        設定["revision"] = 修訂
    路徑 = 輸出目錄 / "adapter_config.json"
    路徑.write_text(json.dumps(設定, ensure_ascii=False, indent=4, sort_keys=True) + "\n", encoding="utf-8")
    return 路徑


def 驗證輸出(來源對照: dict[tuple[int, str], dict[str, np.ndarray]], 輸出: dict[str, np.ndarray], 權重檔: Path) -> float:
    if len(輸出) != 張量數:
        raise SystemExit(f"[MLX轉PEFT] 輸出張量數應為 {張量數}，實得 {len(輸出)}")
    重讀 = load_file(str(權重檔))
    if set(重讀) != set(輸出):
        raise SystemExit("[MLX轉PEFT] 寫入後的張量名稱與預期不符")
    最大誤差 = 0.0
    for 名稱, 矩陣 in 輸出.items():
        匹配 = 輸出樣式.match(名稱)
        if 匹配 is None:
            raise SystemExit(f"[MLX轉PEFT] 無法辨識的輸出張量名稱: {名稱}")
        鍵 = (int(匹配.group(1)), 匹配.group(2))
        原始 = 來源對照[鍵]["a" if 匹配.group(3) == "A" else "b"]
        預期 = 原始.T
        if 矩陣.shape != 預期.shape:
            raise SystemExit(f"[MLX轉PEFT] {名稱} 形狀應為 {預期.shape}，實得 {矩陣.shape}")
        if not np.array_equal(矩陣, 重讀[名稱]):
            raise SystemExit(f"[MLX轉PEFT] {名稱} 寫入後與記憶體內容不一致")
        最大誤差 = max(最大誤差, float(np.max(np.abs(矩陣.astype(np.float64) - 預期.astype(np.float64)))))
    if 最大誤差 != 0.0:
        raise SystemExit(f"[MLX轉PEFT] 轉置後數值有變動，最大絕對誤差 {最大誤差}")
    return 最大誤差


def main() -> int:
    解析器 = argparse.ArgumentParser()
    解析器.add_argument("來源", type=Path)
    解析器.add_argument("輸出", type=Path)
    解析器.add_argument("--基座", default=基座)
    解析器.add_argument("--修訂", default=基座版本)
    設定 = 解析器.parse_args()

    權重路徑, 張量群 = 讀取來源(設定.來源)
    轉接 = 解析張量(張量群)
    驗證來源(張量群, 轉接)
    輸出 = 轉換(轉接)
    目標群 = 完整目標(轉接)
    驗證目標(轉接, 目標群)

    設定.輸出.mkdir(parents=True, exist_ok=True)
    權重檔 = 設定.輸出 / "adapter_model.safetensors"
    save_file(輸出, str(權重檔), metadata={"format": "pt"})
    設定檔 = 寫設定(設定.輸出, 設定.基座, 設定.修訂, 目標群)
    最大誤差 = 驗證輸出(轉接, 輸出, 權重檔)

    print(json.dumps({
        "來源": str(權重路徑),
        "來源位元組": 權重路徑.stat().st_size,
        "輸出目錄": str(設定.輸出),
        "權重檔": str(權重檔),
        "權重位元組": 權重檔.stat().st_size,
        "設定檔": str(設定檔),
        "設定位元組": 設定檔.stat().st_size,
        "張量數": len(輸出),
        "層號": f"{層起}～{層迄}",
        "目標模組數": len(目標群),
        "目標模組首條": 目標群[0],
        "目標模組末條": 目標群[-1],
        "秩": 秩,
        "lora_alpha": int(縮放),
        "逐元素最大絕對誤差": 最大誤差,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
