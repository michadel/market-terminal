# market-terminal / 跨資產決策終端

![market-terminal 跨資產 K 線預測與艙位決策終端](assets/hero-banner.png)

零依賴 **Python 標準庫核心 × TradingView Lightweight Charts**｜整合 **4 模型 AI／蒙地卡羅 K 線預測**、**多市場獨立記帳與再平衡**、**自選股重大新聞**、**四語系即時切換** 及 **全球總經監控** 的本地優先個人量化工作站。

<p>
  <span class="mt-pill teal">Python 3.10+ Stdlib Zero-Dep</span>
  <span class="mt-pill">繁中 / EN / 日本語 / 简中</span>
  <span class="mt-pill amber">4-Model QuantGlass + Local MC</span>
  <span class="mt-pill">TW / TWO / US / JP Portfolio</span>
</p>

![最新版本亮點：四語系、自選股重大新聞、十字線連動與時光機熱力矩陣](assets/whats-new-banner.png)

---

!!! info "多語系文件 / English & Auto-Translate"
    已提供原生 **[English Overview](en/index.md)** 與 **[Video Walkthroughs (EN)](en/video-walkthroughs.md)**；瀏覽任何技術文件頁面時，也可點擊頁首工具列 **`Auto Translate`** 即時切換為英文、日文或簡體中文（程式碼與公式自動保留原文）。

---

## 決策流程總覽

```mermaid
flowchart LR
    A["1. 總經與跨資產掃描<br/>Macro & Cross-Asset"] --> B["2. 雙欄 K 線與量化指標<br/>MA / SR-VP / PE / 融資"]
    B --> C["3. 開倉價與機率預測<br/>Fib 買點 + AI / MC 扇形區間"]
    C --> D["4. 自選股重大新聞<br/>事件過濾 × 即時翻譯"]
    D --> E["5. 跨市場記帳與時光機<br/>再平衡建議 + A→B 快照"]
```

---

## 核心能力總覽

<div class="grid cards" markdown>

-   :material-chart-line:{ .lg .middle } **AI 預測 × K 線同圖整合**

    ---

    整合 QuantGlass 4 模型（`kronos-small`、`darts-conformal`、`neuralforecast-nhits`、`autogluon-tabular`）SSE 串流與瀏覽器端 GBM 蒙地卡羅備援，搭配斐波那契 9 階開倉價一鍵上圖。

    [:octicons-arrow-right-24: 預測引擎與開倉模型](forecast-engine.md)

-   :material-wallet-outline:{ .lg .middle } **四市場記帳與時光機**

    ---

    原生支援 `TW / TWO / US / JP`（含東證 100 股交易單位），統一台幣計價、整股再平衡試算、`A → B` 雙期快照對比與跨年度月變化熱力矩陣（附 Demo Mode 沙盒）。

    [:octicons-arrow-right-24: 多市場獨立記帳與再平衡](portfolio-management.md)

-   :material-newspaper-variant-outline:{ .lg .middle } **自選股重大新聞抽屜**

    ---

    平行彙整 Yahoo Finance 與 Google News RSS，48 小時標題相似度去重、主流媒體優先排序、重大事件分類與免金鑰即時翻譯，並具備 `NewsSourceError` 降級保護。

    [:octicons-arrow-right-24: 自選股重大新聞指南](watchlist-news.md)

-   :material-translate:{ .lg .middle } **四語系 × 浮層側欄體驗**

    ---

    內建 `繁體中文 / English / 日本語 / 简体中文` 零依賴即時切換、`Bloomberg / TradingView / Binance / IBKR` 四套配色、222px 浮層側欄與日／週月 K 十字線連動圖示。

    [:octicons-arrow-right-24: 多語系與介面客製化](i18n-and-interface.md)

</div>

---

## 快速開始（免指令，3 步驟即開）

僅需系統預裝 **Python 3.10+**，不需安裝任何第三方套件即可啟動完整終端、K 線與本地蒙地卡羅預測：

=== "Windows"

    1. 下載 [market-terminal-main.zip](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip) 並解壓縮。
    2. 雙擊資料夾內的 **`start.bat`**（若要同時啟動 QuantGlass 4 模型可改用 `start_models.bat`）。
    3. 瀏覽器自動開啟 `http://localhost:4173`，建議按 ++f11++ 全螢幕檢視。

=== "macOS"

    1. 下載 [market-terminal-main.zip](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip) 並解壓縮。
    2. 雙擊 **`start.command`**（首次若受系統安全阻擋，請於檔案上右鍵 →「打開」）。
    3. 瀏覽器自動開啟 `http://localhost:4173`，建議按 ++ctrl+cmd+f++ 全螢幕檢視。

=== "Linux"

    ```bash
    git clone https://github.com/ricky5932TW/market-terminal.git
    cd market-terminal
    chmod +x start.sh
    ./start.sh
    ```

=== "CLI（純終端 / 開發者）"

    ```bash
    python server.py --port 4173
    # 若已安裝 4 模型環境但暫時不想自動啟動背景模型：
    python server.py --port 4173 --no-models
    ```

!!! tip "自動整理與浮層新介面"
    - 前端每 **10 分鐘**自動刷新跨資產報價條、總經指標、自選股、當前標的日／週 K 線（保留縮放與畫線）及投資組合報價。
    - 語系選單與日／週月 K **十字線連動** 快速開關位於左側圖示列底部；配色與 K 棒實體設定集中在 **「風格與 K 棒」** 浮層抽屜。

---

## 互動式短片導覽（Short Video Tours）

點擊分頁切換 4 個高畫質功能短片（完整導覽請見 [操作影片導覽](video-walkthroughs.md)）：

=== "多語系與介面風格"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="assets/demo-i18n-sidebar.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 01</strong> · 繁中 / EN / 日本語 / 简中即時切換 × 4 套金融配色 × 十字線連動</span>
        <span><a href="video-walkthroughs/">查看全部影片 →</a></span>
      </div>
    </div>

=== "K 線連動與預測上圖"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="assets/demo-chart-forecast.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 02</strong> · 雙欄十字線連動 × 本地 MC 扇形區間上圖 × 總經深度 Modal</span>
        <span><a href="forecast-engine/">預測引擎說明 →</a></span>
      </div>
    </div>

=== "自選股重大新聞"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="assets/demo-watchlist-news.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 03</strong> · 跨來源去重 × 市場與重大事件篩選 × 免金鑰繁中翻譯</span>
        <span><a href="watchlist-news/">重大新聞指南 →</a></span>
      </div>
    </div>

=== "記帳時光機（Demo Mode）"

    <div class="mt-video-frame">
      <video controls autoplay loop muted playsinline preload="metadata">
        <source src="assets/demo-portfolio-timemachine.mp4" type="video/mp4" />
      </video>
      <div class="mt-video-caption">
        <span><strong>Clip 04</strong> · 快照堆疊面積圖 × 時光機 A→B 雙期比較 × 跨年度熱力矩陣</span>
        <span><a href="portfolio-management/">獨立記帳文件 →</a></span>
      </div>
    </div>

---

## 實機畫面

| 總覽終端：K 線 × 預測扇形區間 | 日 K 放大：多指標與開倉價網格 |
| :---: | :---: |
| ![總覽終端與預測上圖](assets/screen-terminal-forecast.png) | ![日 K 放大與指標疊加](assets/screen-kbar-zoom.png) |
| **四語系選單 × 浮層左側欄** | **自選股重大新聞抽屜** |
| ![四語系選單與浮層左側欄](assets/screen-i18n-sidebar.png) | ![自選股重大新聞抽屜](assets/screen-watchlist-news.png) |
| **多市場艙位管理與再平衡試算** | **快照時光機 × 跨年度熱力矩陣（Demo）** |
| ![多市場投資組合管理](assets/screen-portfolio.png) | ![快照時光機與跨年度熱力矩陣](assets/screen-portfolio-timemachine.png) |

---

## 文件導覽

| 章節 | 說明 |
| :--- | :--- |
| [English Overview](en/index.md) | 原生英文首頁與快速指南（另提供全站自動翻譯元件） |
| [操作影片導覽](video-walkthroughs.md) | 4 段短片拆解與完整綜合操作流程 MP4（[English](en/video-walkthroughs.md)） |
| [多語系與介面客製化](i18n-and-interface.md) | 4 語系零依賴架構、浮層左側欄、十字線圖示與 SEO 設定 |
| [預測引擎與開倉模型](forecast-engine.md) | QuantGlass Gateway / Worker 架構、4 模型規格、SSE 串流、本地 GBM 蒙地卡羅與斐波那契開倉邏輯 |
| [多市場獨立記帳與再平衡](portfolio-management.md) | 帳本 Schema、跨市場幣別換算、目標權重偏離度、整股再平衡、雙分頁快照時光機與跨年度熱力矩陣 |
| [自選股重大新聞](watchlist-news.md) | Yahoo Finance / Google News 彙整、跨來源去重、市場與重大事件篩選、繁中翻譯、快取及來源降級 |
| [圖表系統與技術指標](charting-and-indicators.md) | Lightweight Charts 雙欄與十字線連動、內建指標與 Pine 風格疊加層（LIQ / SR/VP / SMV / PE / 融資）、繪圖工具與外觀設定 |
| [資料來源與 HTTP API 規格](data-sources-and-api.md) | Yahoo Finance / Google News / 美國財政部 / FinMind / FINRA 等資料管線、TTL 快取與完整 REST / SSE API |
| [系統架構與部署指南](architecture.md) | 零依賴後端、子程序生命週期、環境變數優先順序、啟動腳本與目錄結構 |
| [常見問題（FAQ）](faq.md) | 免數據源／免下載歷史資料、Pine Script 與自寫指標、交易所連線、`F11` 全螢幕排版、4 模型來源與 `MU` / `SNDK` 拆股說明 |
| [更新日誌（Changelog）](changelog.md) | 版本演進、功能新增與問題修復紀錄 |

---

> **免責聲明**：本專案僅供市場研究、技術驗證與個人記帳用途，所有預測模型輸出與指標訊號均不構成任何投資建議。
