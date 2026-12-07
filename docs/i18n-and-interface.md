# 多語系與介面客製化

[← 返回文件首頁](index.md)

`market-terminal` 內建零外部依賴的四語系切換引擎、浮層左側欄與四套專業金融終端配色，無需重新整理頁面即可即時切換語系、K 棒極性與十字線連動模式。

---

## 1. 四語系即時切換 (`site/public/i18n.js`)

支援 **`繁體中文` (`zh-Hant`)**、**`English` (`en`)**、**`日本語` (`ja`)** 與 **`简体中文` (`zh-Hans`)** 四種語系，覆蓋看盤終端、總經面板、開倉價引擎、預測模組、自選股重大新聞與多市場記帳工作區。

### 1.1 語系偵測優先順序

啟動時 `QuantI18n.detectInitialLang()` 依下列順序決定初始語言：

1. **URL 查詢參數**：`?lang=zh-Hant` / `en` / `ja` / `zh-Hans`（支援常見標籤正規化，例如 `zh-TW` → `zh-Hant`、`zh-CN` → `zh-Hans`、`en-US` → `en`、`ja-JP` → `ja`）。
2. **瀏覽器本地儲存**：`localStorage.getItem('preferredLang')`。
3. **瀏覽器語系**：`navigator.language`（非中文／日文預設回退至 `en`）。
4. **預設語系**：`zh-Hant`。

### 1.2 安全與零依賴設計

- **純文本 DOM 更新**：透過 `data-i18n`、`data-i18n-title`、`data-i18n-placeholder`、`data-i18n-aria-label` 綁定翻譯鍵，嚴格使用 `textContent` 與 `setAttribute` 更新 DOM（絕不使用 `innerHTML` 注入翻譯字串）。
- **兩種即時切換入口**：
  - 左側欄底部地球圖示 (`#btnSidebarLang`) 開啟快速語系選單 (`#langPopover`)。
  - 左側欄 **「風格與 K 棒」** 抽屜頂部的語言格 (`#langSwitcher`)。
- **語系字典與驗證**：字典位於 `site/public/locales/{zh-Hant,en,ja,zh-Hans}.json`，可透過以下指令驗證四語系鍵值 100% 齊備且無空字串：

```bash
node scripts/extract-i18n.mjs --check
```

---

## 2. 左側圖示列與浮層抽屜

新版左側欄 (`#leftSidebar`) 採用 **30px 固定圖示列 + 222px 浮層抽屜 (`#sidebarDrawer`)**，展開頁籤時會以浮層覆蓋於主畫面上方並附帶邊框陰影，不會壓縮或重排四欄圖表寬度。

| 圖示按鈕 | 功能與抽屜分頁 |
| :--- | :--- |
| 展開 / 收合 (`#btnSidebarToggle`) | 手動展開或收合左側 222px 浮層抽屜 |
| 自選個股 (`[data-sb-tab="watchlist"]`) | 管理跨市場自選股清單，右上可開啟「重大新聞」抽屜 |
| 獨立記帳 (`#btnSidebarPortfolio`) | 切換至四市場多幣別投資組合與快照時光機工作區 |
| 預測模型 (`[data-sb-tab="models"]`) | 檢視 QuantGlass 4 Worker 狀態、切換引擎 (`QuantGlass` / `本地 MC`) 與天期 |
| 資料來源 (`[data-sb-tab="sources"]`) | 檢視行情、PE 估值、融資餘額與總經指標的來源與 TTL 快取規格 |
| 十字線連動 (`#btnCrosshairSync`) | 快速切換日 K 與週／月 K 的 **`垂直連動`**（日期）與 **`水平連動`**（價位） |
| 語言切換 (`#btnSidebarLang`) | 開啟四語系即時切換選單 (`繁體中文` / `English` / `日本語` / `简体中文`) |
| 風格與 K 棒 (`[data-sb-tab="appearance"]`) | 設定四語系、4 套金融主題、K 棒漲跌配色與實體／空心樣式 |
| 完全關閉服務 (`#btnShutdownService`) | 安全停止本機 `server.py` 與背景 QuantGlass 模型程序 |

---

## 3. 介面主題與 K 棒極性

在 **「風格與 K 棒」** 抽屜中，所有視覺設定皆以兩欄按鈕格排列並自動持久化：

- **介面風格（4 套主題）**：`Bloomberg`、`TradingView`、`Binance`、`IBKR`（切換 `<html data-theme="...">` CSS Custom Properties）。
- **K 棒漲跌配色**：`綠漲紅跌` (`intl`) 或 `紅漲綠跌` (`tw`)。語意狀態燈號（健康膠囊、來源降級警告）已與 K 棒極性解耦，不會因切換台美盤紅綠配色而反轉警示意義。
- **K 棒實體樣式**：`實心` (`solid`) 或 `空心` (`hollow`)。

---

## 4. 搜尋引擎索引與多語系 SEO 資產

針對靜態前端入口 `site/public/index.html`，倉庫同步維護多語系詮釋資料與爬蟲設定：

- `index.html` 內含 `hreflang`（`zh-Hant`、`en`、`ja`、`zh-Hans`、`x-default`）、Open Graph / Twitter 卡片與 JSON-LD `SoftwareApplication` 結構化資料。
- `server.py` 直接提供 `GET /robots.txt`、`GET /sitemap.xml` 與嚴格白名單驗證的 `GET /locales/{lang}.json`（拒絕路徑穿越與未註冊語系）。
