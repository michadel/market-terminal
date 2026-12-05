"""Li Yongnian (leon888-pangan) AI trading advisor runner via Antigravity CLI (agy) or Gemini CLI."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Literal

DEFAULT_PANGAN_SKILL_DIR = Path(
    os.getenv(
        "QUANTGLASS_PANGAN_SKILL_DIR",
        str(Path.home() / ".agents" / "skills" / "leon888-pangan"),
    )
)

AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (快速·推薦)"},
    {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (均衡)"},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (深度)"},
]

GEMINI_CLI_MODELS: list[dict[str, str]] = [
    {"id": "auto", "label": "Gemini CLI 預設"},
    {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
    {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
]

_MACRO_GROUP_IDS = ("neuralforecast-nhits", "autogluon-tabular")
_TECH_GROUP_IDS = ("kronos-small", "darts-conformal")


class AdvisorBackendUnavailableError(RuntimeError):
    """Raised when the requested CLI backend binary or skill directory is unavailable."""


class AdvisorExecutionError(RuntimeError):
    """Raised when the CLI backend returns a non-zero exit code or unusable output."""


def resolve_agy_binary() -> str | None:
    """Resolve the local Antigravity CLI (`agy`) executable path if installed."""
    override = os.getenv("QUANTGLASS_AGY_BIN", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("agy")
    if found:
        return found
    win_default = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if win_default.is_file():
        return str(win_default)
    return None


def resolve_gemini_binary() -> str | None:
    """Resolve the local Gemini CLI (`gemini`) executable path if installed."""
    override = os.getenv("QUANTGLASS_GEMINI_BIN", "").strip()
    if override and Path(override).is_file():
        return override
    return shutil.which("gemini")


def get_advisor_status(skill_dir: Path | None = None) -> dict[str, Any]:
    """Inspect available CLI backends, model presets, and leon888-pangan skill presence."""
    resolved_skill_dir = skill_dir or DEFAULT_PANGAN_SKILL_DIR
    skill_md = resolved_skill_dir / "SKILL.md"
    refs_dir = resolved_skill_dir / "references"
    ref_files = sorted(p.name for p in refs_dir.glob("*.md")) if refs_dir.is_dir() else []

    agy_bin = resolve_agy_binary()
    gemini_bin = resolve_gemini_binary()

    default_backend: Literal["agy", "gemini"] = "agy" if agy_bin else ("gemini" if gemini_bin else "agy")
    return {
        "skill": {
            "name": "leon888-pangan",
            "title": "獅公傳奇 李永年盤感決策系統",
            "path": str(resolved_skill_dir),
            "available": skill_md.is_file(),
            "references_count": len(ref_files),
            "reference_files": ref_files,
        },
        "default_backend": default_backend,
        "backends": {
            "agy": {
                "label": "Antigravity CLI (agy)",
                "available": bool(agy_bin),
                "binary": agy_bin,
                "default_model": AGY_MODELS[0]["id"],
                "models": AGY_MODELS,
            },
            "gemini": {
                "label": "Gemini CLI (gemini)",
                "available": bool(gemini_bin),
                "binary": gemini_bin,
                "default_model": GEMINI_CLI_MODELS[0]["id"],
                "models": GEMINI_CLI_MODELS,
            },
        },
    }


def _fmt_num(val: Any, digits: int = 2, suffix: str = "") -> str:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "—"
    if num != num:
        return "—"
    return f"{num:.{digits}f}{suffix}"


def build_pangan_context_markdown(
    *,
    question: str,
    symbol: str,
    asset_name: str,
    asset_class: str,
    timeframe: str,
    horizon: int,
    spot_price: float | None,
    predictions: list[dict[str, Any]],
    macro_vs_tech: dict[str, Any] | None,
    macro_snapshot: dict[str, Any],
) -> str:
    """Assemble structured quantitative model predictions + macro/credit snapshot for CLI evaluation."""
    tpe_tz = timezone(timedelta(hours=8))
    now_tpe = datetime.now(tpe_tz).strftime("%Y-%m-%d %H:%M:%S UTC+8")

    lines: list[str] = [
        "# QuantGlass 多模型預測與總經風險快照（供 leon888-pangan 盤感研判）",
        "",
        f"- **分析時點 (台北時間)**：{now_tpe}",
        f"- **標的代碼**：`{symbol}`（{asset_name or symbol}｜{asset_class or '市場標的'}）",
        f"- **K 線週期與步數**：`{timeframe}` 週期，預測未來 `{horizon}` 步",
        f"- **最新現價**：`{_fmt_num(spot_price, 4 if (spot_price or 0) < 10 else 2)}`",
        "",
        "## 一、使用者提問",
        "",
        question.strip(),
        "",
        "## 二、多模型量化預測分組比較",
        "",
    ]

    macro_preds = [p for p in predictions if p.get("model_id") in _MACRO_GROUP_IDS]
    tech_preds = [p for p in predictions if p.get("model_id") in _TECH_GROUP_IDS]
    other_preds = [
        p for p in predictions if p.get("model_id") not in _MACRO_GROUP_IDS and p.get("model_id") not in _TECH_GROUP_IDS
    ]

    def _append_group(title: str, group_rows: list[dict[str, Any]]) -> None:
        lines.append(f"### {title}")
        if not group_rows:
            lines.append("- （目前無該組模型回傳結果）")
            lines.append("")
            return
        lines.append("| 模型 ID | 名稱 | q10 | q25 | q50 (中位) | q75 | q90 | 預期變動% | 80%寬度% | 方向 |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |")
        for row in group_rows:
            lines.append(
                f"| `{row.get('model_id', '')}` | {row.get('name') or row.get('model_id', '')} | "
                f"{_fmt_num(row.get('q10'))} | {_fmt_num(row.get('q25'))} | {_fmt_num(row.get('q50'))} | "
                f"{_fmt_num(row.get('q75'))} | {_fmt_num(row.get('q90'))} | "
                f"{_fmt_num(row.get('exp_ret_pct'), 2, '%')} | {_fmt_num(row.get('width_pct'), 2, '%')} | "
                f"{row.get('direction', '—')} |"
            )
        lines.append("")

    _append_group("A. 含總經與信用利差組（xLSTM · AutoGluon）", macro_preds)
    _append_group("B. 純價量技術面組（Kronos · Darts CQR）", tech_preds)
    if other_preds:
        _append_group("C. 其他輔助／計量模型", other_preds)

    lines.append("## 三、總經驅動 vs 純技術面 走勢差異摘要")
    lines.append("")
    if macro_vs_tech:
        lines.append(f"- **總經組中位目標**：`{_fmt_num(macro_vs_tech.get('macro_q50'))}`（預期 {_fmt_num(macro_vs_tech.get('macro_ret_pct'), 2, '%')}）")
        lines.append(f"- **純技術組中位目標**：`{_fmt_num(macro_vs_tech.get('tech_q50'))}`（預期 {_fmt_num(macro_vs_tech.get('tech_ret_pct'), 2, '%')}）")
        lines.append(f"- **終點走勢差（總經 − 技術）**：`{_fmt_num(macro_vs_tech.get('end_diff_pct'), 2, '%')}`（價格差 `{_fmt_num(macro_vs_tech.get('end_diff_price'))}`）")
        lines.append(f"- **盤中最大分歧步點**：第 `{macro_vs_tech.get('max_div_step', '—')}` 步（分歧 `{_fmt_num(macro_vs_tech.get('max_div_pct'), 2, '%')}`）")
        lines.append(f"- **80% 區間重疊度**：`{_fmt_num(macro_vs_tech.get('overlap_pct'), 1, '%')}`")
        lines.append(f"- **分歧結構判定**：{macro_vs_tech.get('regime_label', '—')}")
    else:
        lines.append("- （尚未取得雙組模型完整對照數據）")
    lines.append("")

    credit = macro_snapshot.get("credit_risk") or {}
    inds = macro_snapshot.get("indicators") or {}
    lines.extend(
        [
            "## 四、FRED 信用風險因子與總經跨資產即時快照（含一階/二階導數動能，無前視偏差）",
            "",
            f"- **總體信用風險狀態 (Regime)**：**{credit.get('regime', '無即時資料')}**",
            f"- **美國投資等級公司債 OAS (FRED `BAMLC0A0CM`)**：`{_fmt_num(credit.get('ig_oas_pct'), 2, '%')}`"
            f"（資料日 {credit.get('ig_oas_as_of') or '—'}｜5日變動 {_fmt_num(credit.get('ig_oas_chg5'), 3, '%')}｜"
            f"1階 d1={_fmt_num(credit.get('ig_oas_d1'), 4)}｜2階 d2={_fmt_num(credit.get('ig_oas_d2'), 4)}｜"
            f"動能：{credit.get('ig_oas_regime') or '—'}）",
            f"- **美國高收益債 OAS (FRED `BAMLH0A0HYM2`)**：`{_fmt_num(credit.get('hy_oas_pct'), 2, '%')}`"
            f"（資料日 {credit.get('hy_oas_as_of') or '—'}｜5日變動 {_fmt_num(credit.get('hy_oas_chg5'), 3, '%')}｜"
            f"1階 d1={_fmt_num(credit.get('hy_oas_d1'), 4)}｜2階 d2={_fmt_num(credit.get('hy_oas_d2'), 4)}｜"
            f"動能：{credit.get('hy_oas_regime') or '—'}）",
            f"- **HY − IG 信用利差**：`{_fmt_num(credit.get('hy_ig_spread_pct'), 2, '%')}`",
        ]
    )

    label_map = (
        ("macro_bond_spread", "10Y-2Y 美債利差 (FRED T10Y2Y)", "%"),
        ("macro_vix_log", "CBOE VIX 恐慌指數", ""),
        ("macro_sp500_ret", "S&P 500 最新日對數報酬", ""),
        ("macro_ndx100_ret", "NASDAQ 100 最新日對數報酬", ""),
        ("macro_rsp_ret", "等權標普 RSP 最新日對數報酬", ""),
        ("macro_gold_ret", "黃金期貨最新日對數報酬", ""),
        ("macro_oil_ret", "WTI 原油最新日對數報酬", ""),
        ("macro_cpi_yoy", "美國 CPI 年增對數變動 (+45d 滯後)", ""),
        ("macro_ppi_yoy", "美國 PPI 年增對數變動 (+45d 滯後)", ""),
        ("macro_stock_pe", "個股 Trailing P/E (+45d 滯後)", "x"),
    )
    for key, label, unit in label_map:
        item = inds.get(key)
        if not item:
            continue
        val = item.get("vix_level") if key == "macro_vix_log" and item.get("vix_level") is not None else item.get("latest")
        deriv_note = ""
        if item.get("d1") is not None or item.get("d2") is not None:
            deriv_note = (
                f"｜1階 d1={_fmt_num(item.get('d1'), 4)}｜2階 d2={_fmt_num(item.get('d2'), 4)}"
                f"｜{item.get('momentum_regime') or '—'}"
            )
        lines.append(f"- **{label}**：`{_fmt_num(val, 4 if unit == '' else 2, unit)}`（as-of {item.get('as_of') or '—'}{deriv_note}）")

    lines.append("")
    return "\n".join(lines)


def _extract_cli_json_response(stdout_text: str) -> tuple[str, dict[str, Any]]:
    """Parse CLI JSON output (`response` field) or fall back cleanly to raw stdout."""
    stripped = stdout_text.strip()
    if not stripped:
        return "", {}
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict) and "response" in parsed:
            return str(parsed.get("response") or "").strip(), parsed
    except json.JSONDecodeError:
        for line in reversed(stripped.splitlines()):
            line_s = line.strip()
            if not line_s.startswith("{"):
                continue
            try:
                parsed = json.loads(line_s)
                if isinstance(parsed, dict) and "response" in parsed:
                    return str(parsed.get("response") or "").strip(), parsed
            except json.JSONDecodeError:
                continue
    return stripped, {}


def _build_agy_prompt(
    *,
    skill_dir: Path,
    brief_path: Path,
    symbol: str,
    include_web_search: bool,
    question: str,
) -> str:
    refs_dir = skill_dir / "references"
    web_clause = (
        f"2. 請執行 1–2 次精準聯網搜尋 `{symbol}` 截至今日的最新即時新聞、財報/法說會日期、除息或重要事件日曆、"
        "以及當前總經關鍵指標（10年期美債殖利率、美元/台幣或美元/日圓、法人/籌碼動向），並標註資料日期與來源。"
        if include_web_search
        else "2. 本次未開啟聯網模式，請僅依據 `pangan_brief.md` 內的量化與總經快照推演，明確標註需要即時查證的欄位。"
    )
    return (
        f"請嚴格套用李永年實戰盤感系統（`leon888-pangan`）完成操作研判：\n"
        f"1. 請僅讀取 `{brief_path}`（已完整收錄 `leon888-pangan` 的 `SKILL.md` 核心法則、Top 15 鐵律、If-Then 矩陣與本次多模型預測／FRED `BAMLC0A0CM` & `BAMLH0A0HYM2` 信用利差快照）。"
        f"為避免超時，請勿整份讀取 `{refs_dir}` 下龐大的參考檔；僅在必要時可對特定關鍵詞做簡短 grep。\n"
        f"{web_clause}\n"
        f"3. 請用繁體中文回答使用者提問：「{question.strip()}」，直接輸出以下五個段落（Markdown 標題，精簡可執行、禁止空泛口號）：\n"
        "   - **一、盤感操作定調**：明確判斷現在適合「逢低分批加碼」、「高點分批出清/減碼」或「維持現金等待訊號」，說明建議持股水位與風控原則。\n"
        "   - **二、多模型走勢差異與信用風險解讀**：拆解總經組（xLSTM · AutoGluon）與純技術組（Kronos · Darts CQR）為何一致或分歧，以及 IG/HY 信用利差對風險定價的含意。\n"
        "   - **三、聯網即時情報、籌碼與事件日曆**：條列最新即時新聞、關鍵經濟數據（FOMC/CPI/PCE/美債殖利率）與公司重要事件。\n"
        "   - **四、等待訊號與觀察天數**：明確指出「要等幾天（如 2～3 日驗收／T+2／事件後電子盤）」以及「必須等哪個具體價量訊號或事件發生後再動作」。\n"
        "   - **五、If-Then 雙軌劇本（Plan A / Plan B）**：以簡潔表格或條列給出轉強加碼觸發條件與轉弱撤退／停損界線。"
    )


async def run_pangan_advisor(
    *,
    question: str,
    symbol: str,
    asset_name: str = "",
    asset_class: str = "",
    timeframe: str = "1h",
    horizon: int = 6,
    spot_price: float | None = None,
    predictions: list[dict[str, Any]] | None = None,
    macro_vs_tech: dict[str, Any] | None = None,
    macro_snapshot: dict[str, Any] | None = None,
    backend: Literal["agy", "gemini"] = "agy",
    model: str | None = None,
    include_web_search: bool = True,
    timeout_sec: int = 240,
    skill_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute the Li Yongnian (leon888-pangan) analysis via local `agy` or `gemini` CLI."""
    resolved_skill_dir = skill_dir or DEFAULT_PANGAN_SKILL_DIR
    skill_md = resolved_skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise AdvisorBackendUnavailableError(
            f"找不到李永年盤感 skill 檔案：{skill_md}"
        )

    context_md = build_pangan_context_markdown(
        question=question,
        symbol=symbol,
        asset_name=asset_name,
        asset_class=asset_class,
        timeframe=timeframe,
        horizon=horizon,
        spot_price=spot_price,
        predictions=predictions or [],
        macro_vs_tech=macro_vs_tech,
        macro_snapshot=macro_snapshot or {},
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="qg_pangan_"))
    try:
        skill_text = skill_md.read_text(encoding="utf-8")
        context_path = tmp_dir / "pangan_context.md"
        context_path.write_text(context_md, encoding="utf-8")
        brief_path = tmp_dir / "pangan_brief.md"
        brief_path.write_text(f"{skill_text}\n\n---\n\n{context_md}", encoding="utf-8")

        t0 = asyncio.get_running_loop().time()
        if backend == "agy":
            agy_bin = resolve_agy_binary()
            if not agy_bin:
                raise AdvisorBackendUnavailableError(
                    "找不到本機 Antigravity CLI (`agy`)，請確認已安裝或設定 QUANTGLASS_AGY_BIN。"
                )
            chosen_model = (model or AGY_MODELS[0]["id"]).strip()
            prompt = _build_agy_prompt(
                skill_dir=resolved_skill_dir,
                brief_path=brief_path,
                symbol=symbol,
                include_web_search=include_web_search,
                question=question,
            )
            cmd = [
                agy_bin,
                "-p",
                prompt,
                "--model",
                chosen_model,
                "--add-dir",
                str(resolved_skill_dir),
                "--add-dir",
                str(tmp_dir),
                "--dangerously-skip-permissions",
                "--disable-slash-commands",
                "--output-format",
                "json",
                "--print-timeout",
                f"{int(timeout_sec)}s",
            ]
            stdin_bytes: bytes | None = None
        elif backend == "gemini":
            gemini_bin = resolve_gemini_binary()
            if not gemini_bin:
                raise AdvisorBackendUnavailableError(
                    "本機未安裝 `gemini` CLI（PATH 中找不到 gemini）。請改選 Antigravity CLI (`agy`)，或先安裝並登入 Gemini CLI。"
                )
            chosen_model = (model or "auto").strip()
            full_prompt = (
                f"{skill_text}\n\n---\n\n{context_md}\n\n---\n\n"
                + _build_agy_prompt(
                    skill_dir=resolved_skill_dir,
                    brief_path=brief_path,
                    symbol=symbol,
                    include_web_search=include_web_search,
                    question=question,
                )
            )
            cmd = [gemini_bin, "-p", "-", "--output-format", "json"]
            if chosen_model and chosen_model != "auto":
                cmd.extend(["-m", chosen_model])
            stdin_bytes = full_prompt.encode("utf-8")
        else:
            raise AdvisorBackendUnavailableError(f"不支援的研判後端：{backend}")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(tmp_dir),
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=stdin_bytes),
                timeout=float(timeout_sec) + 15.0,
            )
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise asyncio.TimeoutError(f"{backend} CLI 研判逾時（>{timeout_sec}s）") from exc
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise

        stdout_text = stdout_b.decode("utf-8", errors="replace")
        stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
        answer_md, meta_json = _extract_cli_json_response(stdout_text)

        if not answer_md and meta_json.get("finished_reason") == "print_timeout":
            raise asyncio.TimeoutError(
                f"{backend} CLI 研判逾時（>{timeout_sec}s），請改選快速模型（Gemini 3.8 Flash）或關閉聯網重試。"
            )

        if proc.returncode != 0 and not answer_md:
            detail = stderr_text or stdout_text.strip() or f"exit code {proc.returncode}"
            raise AdvisorExecutionError(f"{backend} CLI 執行失敗（code={proc.returncode}）：{detail[:500]}")

        if not answer_md:
            raise AdvisorExecutionError(f"{backend} CLI 未回傳有效研判內容。")

        elapsed_sec = round(
            float(meta_json.get("duration_seconds") or (asyncio.get_running_loop().time() - t0)),
            2,
        )
        return {
            "backend": backend,
            "model": chosen_model,
            "skill_name": "leon888-pangan",
            "elapsed_sec": elapsed_sec,
            "answer_markdown": answer_md,
            "conversation_id": meta_json.get("conversation_id"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
