[繁體中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

<p align="center">
  <img src="docs/assets/hero-banner.png" alt="market-terminal クロスアセット投資意思決定ワークステーション" width="100%" />
</p>

<h1 align="center">market-terminal / クロスアセット意思決定端末</h1>

<p align="center">
  依存ゼロの Python 標準ライブラリコア × TradingView Lightweight Charts｜AI／モンテカルロ予測・4 市場ポートフォリオ管理・グローバルマクロ監視
</p>

<p align="center">
  <a href="https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip">
    <img src="https://img.shields.io/badge/%E2%AC%87%20ZIP%20%E4%B8%80%E6%8B%AC%E3%83%80%E3%82%A6%E3%83%B3%E3%83%AD%E3%83%BC%E3%83%89-10B981?style=for-the-badge" alt="ZIP ダウンロード" />
  </a>
  <a href="#クイックスタートコマンド不要3-ステップ">
    <img src="https://img.shields.io/badge/%E3%82%AF%E3%82%A4%E3%83%83%E3%82%AF%E3%82%B9%E3%82%BF%E3%83%BC%E3%83%88-3%20%E3%82%B9%E3%83%86%E3%83%83%E3%83%97-1F2937?style=for-the-badge" alt="クイックスタート" />
  </a>
  <a href="#ショート動画ガイドshort-video-tours">
    <img src="https://img.shields.io/badge/%E6%93%8D%E4%BD%9C%E3%83%87%E3%83%A2-4%20%E6%9C%AC%E3%81%AE%E7%9F%AD%E7%B8%AE%E5%8B%95%E7%94%BB-FF9900?style=for-the-badge&logoColor=black" alt="操作デモ動画" />
  </a>
  <a href="https://market-terminal.readthedocs.io/zh-tw/latest/en/">
    <img src="https://img.shields.io/badge/%E3%83%89%E3%82%AD%E3%83%A5%E3%83%A1%E3%83%B3%E3%83%88-Read%20the%20Docs-1F2937?style=for-the-badge" alt="Read the Docs" />
  </a>
  <a href="CHANGELOG.md">
    <img src="https://img.shields.io/badge/%E6%9B%B4%E6%96%B0%E5%B1%A5%E6%AD%B4-Changelog-1F2937?style=for-the-badge" alt="Changelog" />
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

## 最新アップデート（What's New）

<p align="center">
  <img src="docs/assets/whats-new-banner.png" alt="market-terminal 最新機能ハイライト" width="100%" />
</p>

- **4 言語リアルタイム切替**：`繁體中文 / English / 日本語 / 简体中文` を左サイドバーから即座に切替可能。
- **ウォッチリスト重要ニュース**：複数ニュースソースを集約・重複排除・重要イベント分類し、API キー不要の翻訳に対応（[ガイド](docs/watchlist-news.md)）。
- **フローティングサイドバー × クロスヘア連動**：チャート幅を圧迫しない浮層ドロワーと、日足・週/月足の垂直/水平クロスヘア連動（[詳細](docs/i18n-and-interface.md)）。
- **スナップショット・タイムマシン × 年次ヒートマップ**：`A → B` 2 時点比較と 1〜12 月の月次パフォーマンスマトリクスを搭載（デモはすべて Demo Mode で録画）。

---

## 操作プレビュー・ショート動画ガイド

<p align="center">
  <img src="docs/assets/demo-preview.gif" alt="Market Terminal 操作プレビュー" width="100%" />
</p>

<p align="center">
  ▶ <a href="docs/assets/demo-walkthrough.mp4"><b>フルデモ動画を視聴（MP4）</b></a> ｜ <a href="https://market-terminal.readthedocs.io/zh-tw/latest/en/video-walkthroughs/"><b>Read the Docs 動画ギャラリー →</b></a>
</p>

### ショート動画ガイド（Short Video Tours）

| 1. 4 言語切替 × スタイル設定 × クロスヘア連動 | 2. デュアルチャート連動 × MC 予測 × マクロ詳細 |
| :---: | :---: |
| <img src="docs/assets/demo-i18n-sidebar.gif" alt="多言語切替とUIスタイル動画" width="100%" /><br/>▶ <a href="docs/assets/demo-i18n-sidebar.mp4">高画質 MP4</a> ｜ <a href="docs/i18n-and-interface.md">UI・多言語ドキュメント</a> | <img src="docs/assets/demo-chart-forecast.gif" alt="チャート連動と予測オーバーレイ動画" width="100%" /><br/>▶ <a href="docs/assets/demo-chart-forecast.mp4">高画質 MP4</a> ｜ <a href="docs/forecast-engine.md">予測・エントリーモデル</a> |
| **3. ウォッチリスト重要ニュース × 翻訳** | **4. タイムマシン × 年次ヒートマップ（Demo Mode）** |
| <img src="docs/assets/demo-watchlist-news.gif" alt="重要ニュースドロワー動画" width="100%" /><br/>▶ <a href="docs/assets/demo-watchlist-news.mp4">高画質 MP4</a> ｜ <a href="docs/watchlist-news.md">ニュースガイド</a> | <img src="docs/assets/demo-portfolio-timemachine.gif" alt="タイムマシンと年次ヒートマップ動画" width="100%" /><br/>▶ <a href="docs/assets/demo-portfolio-timemachine.mp4">高画質 MP4</a> ｜ <a href="docs/portfolio-management.md">ポートフォリオ管理</a> |

---

## クイックスタート（コマンド不要・3 ステップ）

**Python 3.10+** がインストールされていれば、追加パッケージなしで全チャート・指標・ローカルモンテカルロ予測を起動できます：

1. **ZIP ダウンロード**：上部の **[⬇ ZIP 一括ダウンロード](https://github.com/ricky5932TW/market-terminal/archive/refs/heads/main.zip)** をクリックして解凍します。
2. **ダブルクリック起動**：Windows は **`start.bat`**、macOS は **`start.command`**、Linux は `./start.sh` を実行します。
3. **端末を開く**：ブラウザで `http://localhost:4173` が自動的に開きます（`F11` 全画面推奨）。

<details>
<summary>開発者向け CLI 起動</summary>

```bash
git clone https://github.com/ricky5932TW/market-terminal.git
cd market-terminal
python server.py --port 4173
# AI モデルワーカーの自動起動をスキップする場合：
python server.py --port 4173 --no-models
```

</details>

<details>
<summary>オプション：4 モデル AI 予測エンジン（QuantGlass）を有効化</summary>

- **Windows (PowerShell)**：`.\forecast_engine\scripts\setup_models.ps1`（GPU なしは `-CpuOnly`）を実行後、`start.bat` または `start_models.bat` で起動します。
- **macOS / Linux**：`chmod +x forecast_engine/scripts/setup_models.sh start_models.sh && ./forecast_engine/scripts/setup_models.sh && ./start_models.sh`

</details>

---

## 主な特徴

1. **プロ向けデュアルチャート＆定量インジケーター**：日足＋週/月足の**垂直・水平クロスヘア連動**と描画ツールを搭載。`MA`、`VMA`、`BB`、`VWAP`、`MACD`、`RSI` に加え、`LIQ`（流動性スイープ）、`SR/VP`（出来高プロファイル＋動的サポート/レジスタンス）、`SMV`（異常出来高）、`PE`（±SD バリュエーション帯）、台湾・米国`信用残` 3 層微積分サブチャートと 4 テーマに対応。
2. **AI 予測 × フィボナッチ・エントリー価格**：QuantGlass 4 モデル予測またはローカル GBM モンテカルロの確率コーン、およびフィボナッチ押し目参考価格をチャート上へワンクリック描画（[詳細](docs/forecast-engine.md)）。
3. **4 市場独立ポートフォリオ＆タイムマシン**：`TW / TWO / US / JP`（日本株単元株 100 株対応）と多通貨現金を TWD 基準で統合評価し、単元株単位のリバランス提案、`A → B` 比較、年次月次ヒートマップを提供（[詳細](docs/portfolio-management.md)）。
4. **マクロ指標・重要ニュース・4 言語 UI**：CNN Fear & Greed、Fed タカ・ハト指数、米国債 10Y-2Y スプレッド、USD/TWD、OpenRouter 利用量を 10 分ごとに自動更新し、重要ニュースドロワーと 4 言語切替を統合。

---

## スクリーンショット

| ターミナル全体：K 線 × 予測コーン | 日足ズーム：複合指標＆エントリーグリッド |
| :---: | :---: |
| ![ターミナル全体](docs/assets/screen-terminal-forecast.png) | ![日足ズーム](docs/assets/screen-kbar-zoom.png) |
| **4 言語メニュー × 浮層サイドバー** | **ウォッチリスト重要ニュースドロワー** |
| ![4言語メニュー](docs/assets/screen-i18n-sidebar.png) | ![重要ニュースドロワー](docs/assets/screen-watchlist-news.png) |
| **多市場ポートフォリオ＆リバランス** | **タイムマシン × 年次ヒートマップ（Demo Mode）** |
| ![ポートフォリオ管理](docs/assets/screen-portfolio.png) | ![タイムマシンと年次ヒートマップ](docs/assets/screen-portfolio-timemachine.png) |

---

## 意思決定フローと基本操作

```mermaid
flowchart LR
    A["1. マクロ・クロスアセット確認<br/>心理・金利・為替・AI需給"] --> B["2. デュアルチャート分析<br/>MA / SR-VP / PE / 信用残"]
    B --> C["3. エントリー価格＆予測<br/>Fib 目標 + AI / MC コーン"]
    C --> D["4. 銘柄別重要ニュース<br/>イベント抽出・即時翻訳"]
    D --> E["5. 4市場リバランス管理<br/>単元株試算・A→B比較"]
```

1. **銘柄検索**：上部検索バーにコード（例：`2330`、`NVDA`、`7203.T`）を入力して `GO`、またはウォッチリストから選択。
2. **言語・外観切替**：左サイドバー下部の地球アイコンで言語切替、パレットでテーマ・ローソク足設定、照準アイコンで連動切替。
3. **指標・描画**：チャート上部で各種指標をオン/オフし、左レールでトレンドライン・水平線・レンジ・定規を描画。
4. **予測実行**：右下の予測パネルで期間（`10D–90D`）を選び実行（または `MC`）し、「チャート表示」で確率コーンを重ね合わせ。
5. **資産管理**：左サイドバーからポートフォリオへ移動し、4 市場の保有株・リバランス・タイムマシンを確認。
6. **ニュース確認**：ウォッチリスト内の「重要ニュース」を開き、市場・重要イベント別のフィルタリングと翻訳を実行。

---

## ドキュメント

オンラインドキュメントは **[Read the Docs](https://market-terminal.readthedocs.io/zh-tw/latest/)** にて公開中です（[English ページ](https://market-terminal.readthedocs.io/zh-tw/latest/en/) および画面上部の**自動翻訳バー**で日本語を含む多言語翻訳に対応）：

- [English Overview](docs/en/index.md) · [Video Walkthroughs (EN)](docs/en/video-walkthroughs.md) · [繁體中文 README](README.md) · [English README](README.en.md)
- 詳細ガイド（自動翻訳バー対応）：[UI・多言語](docs/i18n-and-interface.md) · [予測エンジン](docs/forecast-engine.md) · [ポートフォリオ管理](docs/portfolio-management.md) · [重要ニュース](docs/watchlist-news.md) · [チャート＆指標](docs/charting-and-indicators.md) · [データソース＆API](docs/data-sources-and-api.md) · [アーキテクチャ](docs/architecture.md) · [FAQ](docs/faq.md) · [Changelog](CHANGELOG.md)

---

> **免責事項**：本プロジェクトは市場調査・技術検証・個人の記録管理のみを目的としており、すべての予測結果および指標シグナルは投資助言ではありません。

[MIT License](LICENSE) の下で公開されています。

---

## 開発中のサブシステム

1. **双方向貸株最適金利評価**（独立モジュール → alpha）
2. **金融クリエイター投資チーム**
