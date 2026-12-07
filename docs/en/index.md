# market-terminal / Cross-Asset Decision Workstation

![market-terminal Cross-Asset Decision Workstation](../assets/hero-banner.png)

Zero-dependency **Python Stdlib Core × TradingView Lightweight Charts**｜Integrating **4-Model AI / Monte Carlo Forecasting**, **Multi-Market Portfolio Ledger & Rebalance**, **Watchlist Major News**, **4-Language UI**, and **Global Macro Monitoring** into a single local-first workstation.

<p>
  <span class="mt-pill teal">Python 3.10+ Stdlib Zero-Dep</span>
  <span class="mt-pill">繁中 / EN / 日本語 / 简中</span>
  <span class="mt-pill amber">4-Model QuantGlass + Local MC</span>
  <span class="mt-pill">TW / TWO / US / JP Portfolio</span>
</p>

![Latest Release Highlights: 4-Language UI, Watchlist News, Crosshair Sync & Time-Machine Heatmap](../assets/whats-new-banner.png)

!!! info "English & Multi-Language Documentation"
    You are viewing the native **English** overview. For deep-dive technical reference pages, use the **`Auto Translate`** bar at the top of any page to switch effortlessly between **English**, **日本語**, and **简体中文** while preserving code blocks and formulas.

---

## Core Capabilities

<div class="grid cards" markdown>

-   :material-chart-line:{ .lg .middle } **Dual K-Lines & Quantitative Overlays**

    ---

    Synchronized Daily and Weekly/Monthly charts with vertical/horizontal crosshair sync, drawing rail, `MA / VMA / BB / VWAP / MACD / RSI`, plus `LIQ`, `SR/VP`, `SMV`, `PE ±SD`, and TW/US `Margin` balance calculus sub-charts.

    [:octicons-arrow-right-24: Charting & Indicators](../charting-and-indicators.md)

-   :material-brain:{ .lg .middle } **AI Forecast & Fibonacci Entry**

    ---

    Streams 4 QuantGlass models (`kronos-small`, `darts-conformal`, `neuralforecast-nhits`, `autogluon-tabular`) or offline GBM Monte Carlo cones alongside automated Fibonacci entry levels directly onto K-line charts.

    [:octicons-arrow-right-24: Forecast & Entry Engine](../forecast-engine.md)

-   :material-wallet-outline:{ .lg .middle } **4-Market Ledger & Time-Machine**

    ---

    Unified TWD accounting across `TW`, `TWO`, `US`, and `JP` (100-share lot aware) with whole-share rebalance sizing, `A → B` snapshot replay, and an annual monthly heatmap (all demos recorded in Demo Mode).

    [:octicons-arrow-right-24: Portfolio & Rebalance](../portfolio-management.md)

-   :material-newspaper-variant-outline:{ .lg .middle } **Watchlist Major News & 4-Lang UI**

    ---

    Aggregates Yahoo Finance & Google News RSS with 48h deduplication, major event tags, keyless translation, and instant `繁體中文 / English / 日本語 / 简体中文` UI switching.

    [:octicons-arrow-right-24: Watchlist News](../watchlist-news.md)

</div>

---

## Quick Start (3 Steps, Zero Dependencies)

Only **Python 3.10+** is required—no `pip install` or Node build step needed:

=== "Windows"

    1. Download [market-terminal-main.zip](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip) and extract it.
    2. Double-click **`start.bat`** (or `start_models.bat` to launch QuantGlass 4-model AI workers).
    3. Your browser opens `http://localhost:4173` automatically (press ++f11++ for fullscreen).

=== "macOS"

    1. Download [market-terminal-main.zip](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip) and extract it.
    2. Double-click **`start.command`** (if blocked by Gatekeeper on first run, right-click → Open).
    3. Your browser opens `http://localhost:4173` automatically (press ++ctrl+cmd+f++ for fullscreen).

=== "Linux"

    ```bash
    git clone https://github.com/ricky5932TW/market-terminal.git
    cd market-terminal
    chmod +x start.sh
    ./start.sh
    ```

=== "CLI"

    ```bash
    python server.py --port 4173
    # Skip auto-starting 4-model AI workers if installed:
    python server.py --port 4173 --no-models
    ```

---

## Decision Workflow

```mermaid
flowchart LR
    A["1. Macro & Cross-Asset Scan<br/>Sentiment, Rates, FX, AI"] --> B["2. Dual K-Lines & Indicators<br/>MA / SR-VP / PE / Margin"]
    B --> C["3. Fib Entry & Forecast Cone<br/>Entry Levels + AI / MC"]
    C --> D["4. Watchlist Major News<br/>Event Filter & Translation"]
    D --> E["5. Multi-Market Rebalance<br/>Lot-Aware + Time-Machine"]
```

---

## Interactive Short Video Tours

Click tabs to preview all 4 operational walkthroughs (open the full hub at [Video Walkthroughs](video-walkthroughs.md)):

=== "4-Language UI & Styling"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="../assets/demo-i18n-sidebar.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 01</strong> · Instant 4-Language Switcher × 4 Themes × Crosshair Sync Icon</span>
        <span><a href="video-walkthroughs/">All Videos →</a></span>
      </div>
    </div>

=== "Chart Sync & Forecast Cone"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="../assets/demo-chart-forecast.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 02</strong> · Dual-Chart Crosshair Sync × MC Forecast Overlay × Macro Modal</span>
        <span><a href="../forecast-engine/">Forecast Engine →</a></span>
      </div>
    </div>

=== "Watchlist Major News"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="../assets/demo-watchlist-news.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 03</strong> · Cross-Source Deduplication × Event Filters × Keyless Translation</span>
        <span><a href="../watchlist-news/">News Guide →</a></span>
      </div>
    </div>

=== "Time-Machine (Demo Mode)"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="../assets/demo-portfolio-timemachine.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 04</strong> · Snapshot Stacked Chart × A→B Replay × Annual Monthly Heatmap</span>
        <span><a href="../portfolio-management/">Portfolio Guide →</a></span>
      </div>
    </div>

---

## Screenshots

| Terminal Overview: K-Lines × Forecast Cone | Daily K-Line: Indicators &amp; Fib Entry Grid |
| :---: | :---: |
| ![Terminal Overview](../assets/screen-terminal-forecast.png) | ![Daily K-Line Zoom](../assets/screen-kbar-zoom.png) |
| **4-Language Menu × Floating Left Sidebar** | **Watchlist Major News Drawer** |
| ![4-Language Menu](../assets/screen-i18n-sidebar.png) | ![Watchlist Major News](../assets/screen-watchlist-news.png) |
| **Multi-Market Portfolio &amp; Rebalance Radar** | **Time-Machine × Annual Heatmap (Demo Mode)** |
| ![Portfolio Management](../assets/screen-portfolio.png) | ![Time-Machine &amp; Annual Heatmap](../assets/screen-portfolio-timemachine.png) |

---

## Documentation Index

| Page | Description |
| :--- | :--- |
| [Video Walkthroughs (EN)](video-walkthroughs.md) | 4 short feature videos + full end-to-end walkthrough MP4 |
| [UI, i18n &amp; Customization](../i18n-and-interface.md) | Zero-dep 4-language runtime, floating drawer, crosshair sync, and SEO |
| [Forecast &amp; Entry Engine](../forecast-engine.md) | QuantGlass 4-model SSE streaming, local GBM Monte Carlo, and Fibonacci entry |
| [Portfolio &amp; Rebalance](../portfolio-management.md) | Multi-market ledger schema, lot-aware sizing, and snapshots time-machine |
| [Watchlist Major News](../watchlist-news.md) | RSS aggregation, deduplication, event tags, translation, and degradation |
| [Charting &amp; Indicators](../charting-and-indicators.md) | Lightweight Charts dual-pane setup, Pine-style overlays, and drawing tools |
| [Data Sources &amp; HTTP API](../data-sources-and-api.md) | Upstream feeds, TTL caching, and full REST / SSE endpoint reference |
| [Architecture &amp; Deployment](../architecture.md) | Zero-dependency server lifecycle, env vars, and directory layout |
| [FAQ](../faq.md) | Data feeds, Pine Script porting, ticker resolution, and split adjustments |
| [Changelog](../changelog.md) | Release history and feature updates |

---

> **Disclaimer**: For market research, technical validation, and personal portfolio tracking only. Nothing in this project constitutes investment advice.
