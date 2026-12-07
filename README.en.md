[繁體中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

<p align="center">
  <img src="docs/assets/hero-banner.png" alt="market-terminal Cross-Asset Quantitative Workstation" width="100%" />
</p>

<h1 align="center">market-terminal / Cross-Asset Decision Workstation</h1>

<p align="center">
  Zero-Dependency Python Stdlib Core × TradingView Lightweight Charts｜AI / Monte Carlo Forecasting, Multi-Market Portfolio Ledger &amp; Global Macro Monitor
</p>

<p align="center">
  <a href="https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip">
    <img src="https://img.shields.io/badge/%E2%AC%87%20Download%20ZIP%20(No%20CLI)-10B981?style=for-the-badge" alt="Download ZIP" />
  </a>
  <a href="#quick-start-3-steps-zero-setup">
    <img src="https://img.shields.io/badge/Quick%20Start-3%20Steps-1F2937?style=for-the-badge" alt="Quick Start" />
  </a>
  <a href="#short-video-tours">
    <img src="https://img.shields.io/badge/Video%20Tours-4%20Live%20Clips-FF9900?style=for-the-badge&logoColor=black" alt="Video Tours" />
  </a>
  <a href="https://market-terminal.readthedocs.io/zh-tw/latest/en/">
    <img src="https://img.shields.io/badge/Docs-Read%20the%20Docs%20(EN)-1F2937?style=for-the-badge" alt="Read the Docs EN" />
  </a>
  <a href="CHANGELOG.md">
    <img src="https://img.shields.io/badge/Release%20Notes-Changelog-1F2937?style=for-the-badge" alt="Changelog" />
  </a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Core-Zero%20Dependencies-0F766E" alt="Zero-Dep Core" />
  <img src="https://img.shields.io/badge/i18n-%E7%B9%81%E4%B8%AD%20%7C%20EN%20%7C%20%E6%97%A5%E6%9C%AC%E8%AA%9E%20%7C%20%E7%AE%80%E4%B8%AD-FF9900" alt="4-Language i18n" />
  <img src="https://img.shields.io/badge/AI%20Engine-4%20Models%20(QuantGlass)-7C3AED" alt="4-Model AI Engine" />
  <img src="https://img.shields.io/badge/Markets-TW%20%7C%20TWO%20%7C%20US%20%7C%20JP-1D4ED8" alt="TW/US/JP Multi-Market" />
  <img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License" />
</p>

---

## What's New

<p align="center">
  <img src="docs/assets/whats-new-banner.png" alt="market-terminal Latest Release Highlights" width="100%" />
</p>

- **Instant 4-Language UI**: Built-in zero-dependency `繁體中文 / English / 日本語 / 简体中文` switcher in the left rail.
- **Watchlist Major News Drawer**: Multi-source aggregation, deduplication, major event tagging, and keyless translation ([Guide](docs/watchlist-news.md)).
- **Floating Sidebar & Crosshair Sync**: Non-intrusive 222px floating drawer with independent vertical/horizontal crosshair sync between Daily and Weekly/Monthly charts ([Details](docs/i18n-and-interface.md)).
- **Portfolio Time-Machine & Annual Heatmap**: `A → B` dual-period snapshot comparison and 12-month cross-year performance matrix (recorded in Demo Mode).

---

## Live Preview & Short Video Tours

<p align="center">
  <img src="docs/assets/demo-preview.gif" alt="Market Terminal Live Preview" width="100%" />
</p>

<p align="center">
  ▶ <a href="docs/assets/demo-walkthrough.mp4"><b>Watch Full Walkthrough (MP4)</b></a> ｜ <a href="https://market-terminal.readthedocs.io/zh-tw/latest/en/video-walkthroughs/"><b>Interactive Video Hub on Read the Docs →</b></a>
</p>

### Short Video Tours

| 1. 4-Language UI × Floating Sidebar × Crosshair Sync | 2. Dual-Chart Sync × MC Forecast × Macro Modal |
| :---: | :---: |
| <img src="docs/assets/demo-i18n-sidebar.gif" alt="i18n and Sidebar Theme Clip" width="100%" /><br/>▶ <a href="docs/assets/demo-i18n-sidebar.mp4">HD MP4</a> ｜ <a href="docs/i18n-and-interface.md">UI &amp; i18n Docs</a> | <img src="docs/assets/demo-chart-forecast.gif" alt="Chart Sync and Forecast Clip" width="100%" /><br/>▶ <a href="docs/assets/demo-chart-forecast.mp4">HD MP4</a> ｜ <a href="docs/forecast-engine.md">Forecast Engine</a> |
| **3. Watchlist Major News × Live Translation** | **4. Portfolio Time-Machine × Annual Heatmap (Demo Mode)** |
| <img src="docs/assets/demo-watchlist-news.gif" alt="Watchlist Major News Clip" width="100%" /><br/>▶ <a href="docs/assets/demo-watchlist-news.mp4">HD MP4</a> ｜ <a href="docs/watchlist-news.md">News Guide</a> | <img src="docs/assets/demo-portfolio-timemachine.gif" alt="Portfolio Time-Machine Clip" width="100%" /><br/>▶ <a href="docs/assets/demo-portfolio-timemachine.mp4">HD MP4</a> ｜ <a href="docs/portfolio-management.md">Portfolio Docs</a> |

---

## Quick Start (3 Steps, Zero Setup)

Only **Python 3.10+** is required—zero external packages needed for charting, indicators, portfolio tracking, and local Monte Carlo simulation:

1. **Download**: Click **[⬇ Download ZIP (No CLI)](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip)** above and extract it.
2. **Launch**: Double-click **`start.bat`** (Windows), **`start.command`** (macOS), or run `./start.sh` (Linux).
3. **Explore**: Your browser opens `http://localhost:4173` automatically (press `F11` for fullscreen).

<details>
<summary>CLI Launch (Git / Developers)</summary>

```bash
git clone https://github.com/ricky5932TW/market-terminal.git
cd market-terminal
python server.py --port 4173
# Skip auto-starting 4-model AI workers if installed:
python server.py --port 4173 --no-models
```

</details>

<details>
<summary>Optional: Enable 4-Model AI Forecast Engine (QuantGlass)</summary>

- **Windows (PowerShell)**: Run `.\forecast_engine\scripts\setup_models.ps1` (add `-CpuOnly` if no GPU), then launch with `start.bat` or `start_models.bat`.
- **macOS / Linux**: Run `chmod +x forecast_engine/scripts/setup_models.sh start_models.sh && ./forecast_engine/scripts/setup_models.sh && ./start_models.sh`.

</details>

---

## Core Highlights

1. **Dual-Pane K-Line Terminal & Quantitative Indicators**: Synchronized Daily and Weekly/Monthly charts with **vertical/horizontal crosshair sync** and drawing tools; includes `MA`, `VMA`, `BB`, `VWAP`, `MACD`, `RSI`, plus `LIQ` (Liquidity Sweep), `SR/VP` (Volume Profile + Dynamic S/R), `SMV` (Smart Money Volume), `PE` (±SD valuation bands), and TW/US `Margin` balance 3-layer calculus sub-charts across 4 terminal themes.
2. **AI Forecast × Fibonacci Entry Engine**: Streams 4 QuantGlass models or browser-side GBM Monte Carlo cones alongside automated Fibonacci entry levels directly onto K-line charts ([Forecast Docs](docs/forecast-engine.md)).
3. **Multi-Market Ledger & Time-Machine**: Unified TWD valuation across `TW`, `TWO`, `US`, and `JP` (100-share lot aware) with whole-share rebalance alerts, `A → B` snapshot replay, and an annual monthly heatmap ([Portfolio Docs](docs/portfolio-management.md)).
4. **Global Macro, Watchlist News & 4-Language UI**: Tracks CNN Fear & Greed, Fed Hawk/Dove, US 10Y-2Y spread, USD/TWD, and OpenRouter AI usage (10-minute auto-refresh), paired with the Watchlist Major News drawer and instant 4-language switching.

---

## Screenshots

| Terminal Overview: K-Lines × Forecast Cone | Daily K-Line: Indicators &amp; Fib Entry Grid |
| :---: | :---: |
| ![Terminal Overview](docs/assets/screen-terminal-forecast.png) | ![Daily K-Line Zoom](docs/assets/screen-kbar-zoom.png) |
| **4-Language Menu × Floating Left Sidebar** | **Watchlist Major News Drawer** |
| ![4-Language Menu](docs/assets/screen-i18n-sidebar.png) | ![Watchlist Major News](docs/assets/screen-watchlist-news.png) |
| **Multi-Market Portfolio &amp; Rebalance Radar** | **Time-Machine × Annual Heatmap (Demo Mode)** |
| ![Portfolio Management](docs/assets/screen-portfolio.png) | ![Time-Machine &amp; Annual Heatmap](docs/assets/screen-portfolio-timemachine.png) |

---

## Decision Workflow & Basic Usage

```mermaid
flowchart LR
    A["1. Macro & Cross-Asset Scan<br/>Sentiment, Rates, FX, AI"] --> B["2. Dual K-Lines & Indicators<br/>MA / SR-VP / PE / Margin"]
    B --> C["3. Fib Entry & Forecast Cone<br/>Entry Levels + AI / MC"]
    C --> D["4. Watchlist Major News<br/>Event Filter & Translation"]
    D --> E["5. Multi-Market Rebalance<br/>Lot-Aware + Time-Machine"]
```

1. **Load Ticker**: Enter any ticker (e.g., `2330`, `NVDA`, `7203.T`) and press `GO`, or click from your watchlist.
2. **Customize UI**: Use the left rail icons for language (`繁中/EN/日本語/简中`), theme/K-bar styling, and crosshair sync.
3. **Toggle Indicators & Drawings**: Enable technical/Pine-style overlays above each chart and annotate with trendlines, zones, or the ruler.
4. **Run Forecasts**: Select a horizon (`10D–90D`), click Run (or `MC` offline), and overlay the probability cone onto the K-lines.
5. **Manage Portfolio**: Switch to Portfolio to track `TW/TWO/US/JP` holdings, rebalance quantities, and replay historical snapshots.
6. **Monitor News**: Open **Major News** in the Watchlist drawer to filter breaking events and toggle translation.

---

## Documentation

Full documentation is hosted on **[Read the Docs](https://market-terminal.readthedocs.io/zh-tw/latest/en/)** (includes native English overview, video walkthroughs, and a built-in page auto-translate bar for all technical guides):

- [English Overview (Read the Docs)](https://market-terminal.readthedocs.io/zh-tw/latest/en/) · [Source](docs/en/index.md)
- [Video Walkthroughs (EN)](docs/en/video-walkthroughs.md) · [繁體中文首頁](README.md) · [日本語](README.ja.md)
- Technical Guides (zh-Hant, auto-translatable on Read the Docs): [UI & i18n](docs/i18n-and-interface.md) · [Forecast Engine](docs/forecast-engine.md) · [Portfolio Management](docs/portfolio-management.md) · [Watchlist News](docs/watchlist-news.md) · [Charting & Indicators](docs/charting-and-indicators.md) · [Data Sources & API](docs/data-sources-and-api.md) · [Architecture](docs/architecture.md) · [FAQ](docs/faq.md) · [Changelog](CHANGELOG.md)

---

> **Disclaimer**: For market research, technical validation, and personal portfolio tracking only. Nothing herein constitutes investment advice.

Licensed under the [MIT License](LICENSE).

---

## Subsystems in Development

1. **Two-Way Securities Lending Optimal Rate Evaluator** (Standalone Module → alpha)
2. **Financial Creator Investment Team**
