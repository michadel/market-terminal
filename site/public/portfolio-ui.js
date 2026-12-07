/**
 * Independent Portfolio Accounting Workspace UI Controller
 * Renders into #portfolioWorkspace and communicates with /api/portfolio & /api/portfolio/quotes
 * (with localStorage fallback if backend is unreachable).
 */
(function (global) {
  'use strict';

  const STORAGE_KEY = 'investment-platform:portfolio-ledger-v1';

  const state = {
    container: null,
    onReturnToTerminal: null,
    onOpenSymbol: null,
    getWatchlist: null,
    getActiveSymbol: null,
    docClickBound: false,
    autoFilledName: '',
    resolvedDraft: null,
    resolveSeq: 0,
    mode: 'local', // 'local' | 'demo'
    loading: false,
    refreshing: false,
    saving: false,
    statusMsg: '',
    statusKey: null,
    statusVars: null,
    statusKind: '', // '' | 'ok' | 'err' | 'warn'
    langSubscribed: false,
    editingKey: null, // null or `${market}:${symbol}`
    manualModalKey: null,
    comparisonSort: 'current-desc',
    activeTab: 'overview', // 'overview' | 'snapshots'
    rangeFilter: '3M', // '1M' | '3M' | '6M' | 'YTD' | '1Y' | 'ALL'
    granularity: '1d', // '1d' | '1wk' | '1mo'
    scrubDate: null,
    pinnedDate: null,
    showAddSnapForm: false,
    historyPage: 0,
    historyPageSize: 10,
    ledger: {
      version: 1,
      updatedAt: null,
      portfolio: {
        holdings: [],
        cash: { TWD: 0, USD: 0, JPY: 0 },
        targetCashWeightPct: 0,
      },
      history: [],
      quoteCache: { quotes: [], fx: null, fetchedAt: null },
      settings: {
        gapThresholdPct: 5,
        marketMinimumShares: { TW: 1, TWO: 1, US: 1, JP: 100 },
      },
    },
    demo: null,
  };

  function E() {
    return global.PortfolioEngine;
  }

  function t(key, vars, fb) {
    if (global.QuantI18n && typeof global.QuantI18n.t === 'function') {
      return global.QuantI18n.t(key, vars, fb);
    }
    let out = typeof fb === 'string' ? fb : String(key || '');
    if (vars && typeof vars === 'object') {
      out = out.replace(/\{([A-Za-z0-9_.-]+)\}/g, (m, k) =>
        Object.prototype.hasOwnProperty.call(vars, k) && vars[k] !== undefined && vars[k] !== null
          ? String(vars[k])
          : m
      );
    }
    return out;
  }

  function numLocale() {
    const lang = global.QuantI18n && typeof global.QuantI18n.getLang === 'function'
      ? global.QuantI18n.getLang()
      : 'zh-Hant';
    if (lang === 'en') return 'en-US';
    if (lang === 'ja') return 'ja-JP';
    if (lang === 'zh-Hans') return 'zh-CN';
    return 'zh-TW';
  }

  function translateSource(src) {
    if (!src) return '';
    if (src === 'K棒即時報價') return t('portfolio.sourceLiveQuote', undefined, src);
    if (src === 'K棒即時匯率') return t('portfolio.sourceLiveFx', undefined, src);
    if (src === 'K棒即時報價 (Yahoo)') return t('portfolio.sourceYahooQuote', undefined, src);
    return src;
  }

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtInt(val) {
    if (val === undefined || val === null || !Number.isFinite(val)) return '—';
    return new Intl.NumberFormat(numLocale(), { maximumFractionDigits: 0 }).format(val);
  }

  function fmtNum(val, maxFrac) {
    if (val === undefined || val === null || !Number.isFinite(val)) return '—';
    return new Intl.NumberFormat(numLocale(), {
      minimumFractionDigits: 0,
      maximumFractionDigits: maxFrac === undefined ? 2 : maxFrac,
    }).format(val);
  }

  function fmtPrice(val, currency) {
    if (val === undefined || val === null || !Number.isFinite(val)) return '—';
    const frac = currency === 'JPY' ? 1 : currency === 'TWD' ? 2 : 2;
    return new Intl.NumberFormat(numLocale(), {
      minimumFractionDigits: 0,
      maximumFractionDigits: frac,
    }).format(val);
  }

  function fmtSignedTwd(val) {
    if (val === undefined || val === null || !Number.isFinite(val)) return '—';
    const sign = val > 0 ? '+' : val < 0 ? '-' : '';
    return `${sign}NT$ ${fmtInt(Math.abs(val))}`;
  }

  function fmtSignedPct(val) {
    if (val === undefined || val === null || !Number.isFinite(val)) return '—';
    const sign = val > 0 ? '+' : val < 0 ? '-' : '';
    return `${sign}${Math.abs(val).toFixed(2)}%`;
  }

  function signClass(val) {
    if (val === undefined || val === null || !Number.isFinite(val) || Math.abs(val) < 1e-9) return 'neu';
    return val > 0 ? 'up' : 'down';
  }

  const NON_PORTFOLIO_SYMBOLS = new Set([
    'TXF', 'TAIEX', 'TWII', 'SOX', 'SPX', 'GSPC', 'NDX', 'DJI', 'N225', 'NK225',
    'NIKKEI', 'NIKKEI225', 'KOSPI', 'KS11', 'USD/TWD', 'USDTWD', 'US10Y', 'TNX',
    'VIX', 'DXY', 'WTI', 'OIL', 'CL', 'GOLD', 'XAU', 'GC', 'BTC', 'BITCOIN',
  ]);

  function foldHalfWidthUpper(raw) {
    return String(raw || '')
      .replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0))
      .replace(/\u3000/g, ' ')
      .trim()
      .toUpperCase();
  }

  function parseKbarSymbol(rawSym, fallbackName) {
    let s = foldHalfWidthUpper(rawSym).replace(/\s*:\s*/g, ':');
    if (!s || NON_PORTFOLIO_SYMBOLS.has(s)) return null;
    if (s.startsWith('^') || s.endsWith('=X') || s.endsWith('=F') || s.endsWith('-USD')) return null;

    let market = 'US';
    let symbol = s;
    let m;

    if ((m = s.match(/^(?:TW|TWSE|TPE):([0-9A-Z]+)$/))) {
      market = 'TW';
      symbol = m[1];
    } else if ((m = s.match(/^(?:TWO|TPEX|OTC):([0-9A-Z]+)$/))) {
      market = 'TWO';
      symbol = m[1];
    } else if ((m = s.match(/^(?:TYO|TSE|JP|JPX):([0-9A-Z]+)$/))) {
      market = 'JP';
      symbol = m[1];
    } else if (s.endsWith('.TWO')) {
      market = 'TWO';
      symbol = s.slice(0, -4);
    } else if (s.endsWith('.TW')) {
      market = 'TW';
      symbol = s.slice(0, -3);
    } else if ((m = s.match(/^([0-9A-Z]{4})\.(?:T|JP|TYO|TSE|JPX)$/))) {
      market = 'JP';
      symbol = m[1];
    } else if (/^\d{4,6}[A-Z]?$/.test(s)) {
      market = 'TW';
      symbol = s;
    } else if (/^\d(?=[0-9A-Z]*[A-Z])[0-9A-Z]{3}$/.test(s)) {
      market = 'JP';
      symbol = s;
    }

    const yahooSymbol = E().toYahooSymbol(market, symbol);
    const qd = global.QuantData;
    const liveAsset = qd && qd.ASSETS ? qd.ASSETS[yahooSymbol] || qd.ASSETS[s] : null;
    const uniItem = qd && Array.isArray(qd.QUICK_UNIVERSE)
      ? qd.QUICK_UNIVERSE.find((u) => u.symbol === yahooSymbol || u.symbol === s)
      : null;
    const resolvedName =
      (uniItem && uniItem.name) ||
      (liveAsset && liveAsset.name && liveAsset.name !== yahooSymbol ? liveAsset.name : '') ||
      (fallbackName && fallbackName !== rawSym ? fallbackName : '') ||
      '';

    return {
      market,
      symbol,
      yahooSymbol,
      name: resolvedName,
    };
  }

  function getCandidateStocks() {
    const eng = E();
    const qd = global.QuantData;
    const byKey = new Map();

    const addCandidate = (rawSym, rawName, tag) => {
      const parsed = parseKbarSymbol(rawSym, rawName);
      if (!parsed) return;
      const key = eng.quoteKey(parsed.market, parsed.symbol);
      const liveAsset = qd && qd.ASSETS ? qd.ASSETS[parsed.yahooSymbol] : null;
      const liveSpot =
        liveAsset && liveAsset.source === 'live' && liveAsset.stats && Number.isFinite(liveAsset.stats.spot) && liveAsset.stats.spot > 0
          ? liveAsset.stats.spot
          : null;
      const existing = byKey.get(key);
      if (existing) {
        if (!existing.name && parsed.name) existing.name = parsed.name;
        if (existing.liveSpot === null && liveSpot !== null) existing.liveSpot = liveSpot;
        return;
      }
      byKey.set(key, {
        ...parsed,
        key,
        tag,
        liveSpot,
        currency: eng.MARKET_CURRENCY_MAP[parsed.market] || 'USD',
      });
    };

    if (typeof state.getActiveSymbol === 'function') {
      const activeSym = state.getActiveSymbol();
      if (activeSym) addCandidate(activeSym, '', t('portfolio.sourceCurrentK', undefined, '目前K棒'));
    }

    if (typeof state.getWatchlist === 'function') {
      const wl = state.getWatchlist() || [];
      wl.forEach((it) => {
        if (it && it.symbol) addCandidate(it.symbol, it.name || '', t('portfolio.sourceWatchlist', undefined, '自選股'));
      });
    }

    if (qd && qd.ASSETS) {
      Object.keys(qd.ASSETS).forEach((sym) => {
        const asset = qd.ASSETS[sym];
        if (asset && asset.source === 'live') {
          addCandidate(sym, asset.name || '', t('portfolio.sourceCache', undefined, 'K棒快取'));
        }
      });
    }

    if (qd && Array.isArray(qd.QUICK_UNIVERSE)) {
      qd.QUICK_UNIVERSE.forEach((u) => {
        if (u && u.symbol) addCandidate(u.symbol, u.name || '', t('portfolio.sourcePopular', undefined, '常用標的'));
      });
    }

    return Array.from(byKey.values());
  }

  function syncQuotesFromKbarCache() {
    if (state.mode !== 'local') return false;
    const qd = global.QuantData;
    const eng = E();
    if (!qd || !qd.ASSETS) return false;

    const holdings = (state.ledger.portfolio && state.ledger.portfolio.holdings) || [];
    const today = eng.taipeiDate();
    const freshQuotes = [];

    holdings.forEach((h) => {
      const base = String(h.symbol || '').trim().toUpperCase();
      if (!base) return;
      const cands =
        h.market === 'TW'
          ? [`${base}.TW`, `${base}.TWO`]
          : h.market === 'TWO'
            ? [`${base}.TWO`, `${base}.TW`]
            : [eng.toYahooSymbol(h.market, base)];

      for (const ysym of cands) {
        const asset = qd.ASSETS[ysym];
        if (asset && asset.source === 'live' && asset.stats && Number.isFinite(asset.stats.spot) && asset.stats.spot > 0) {
          const lastBar = Array.isArray(asset.daily) && asset.daily.length ? asset.daily[asset.daily.length - 1] : null;
          const asOf = lastBar && eng.isValidIsoDate(lastBar.date) ? lastBar.date : today;
          freshQuotes.push({
            market: h.market,
            symbol: base,
            currency: eng.MARKET_CURRENCY_MAP[h.market],
            price: Number(asset.stats.spot.toFixed(4)),
            asOf,
            source: 'K棒即時報價',
          });
          break;
        }
      }
    });

    let freshFx = null;
    const usdAsset = qd.ASSETS['USD/TWD'];
    if (usdAsset && usdAsset.source === 'live' && usdAsset.stats && Number.isFinite(usdAsset.stats.spot) && usdAsset.stats.spot > 0) {
      const lastBar = Array.isArray(usdAsset.daily) && usdAsset.daily.length ? usdAsset.daily[usdAsset.daily.length - 1] : null;
      const asOf = lastBar && eng.isValidIsoDate(lastBar.date) ? lastBar.date : today;
      freshFx = {
        base: 'TWD',
        rates: { TWD: 1, USD: Number(usdAsset.stats.spot.toFixed(6)) },
        asOf,
        source: 'K棒即時匯率',
      };
    }

    if (!freshQuotes.length && !freshFx) return false;

    const merged = eng.mergeMarketSnapshot(state.ledger.quoteCache, {
      quotes: freshQuotes,
      fx: freshFx,
      errors: (state.ledger.quoteCache && state.ledger.quoteCache.errors) || [],
    });
    state.ledger.quoteCache = {
      quotes: merged.quotes,
      fx: merged.fx,
      fetchedAt: new Date().toISOString(),
      errors: merged.errors,
    };
    return true;
  }

  function setFormHint(msg, kind) {
    const el = state.container ? state.container.querySelector('#pfFormHint') : null;
    if (!el) return;
    el.textContent = msg;
    el.className = `pane-ts mono${kind ? ' ' + kind : ''}`;
  }

  async function resolveHoldingInput(rawSym, rawMarket, opts) {
    const q = foldHalfWidthUpper(rawSym);
    const mkt = foldHalfWidthUpper(rawMarket || 'AUTO') || 'AUTO';
    if (!q) {
      state.resolvedDraft = null;
      return null;
    }

    const reqKey = `${mkt}:${q}`;
    if (state.resolvedDraft && state.resolvedDraft.rawKey === reqKey && !(opts && opts.force)) {
      return state.resolvedDraft;
    }

    const seq = ++state.resolveSeq;
    const quiet = Boolean(opts && opts.quiet);
    if (!quiet) {
      const mktLabel = mkt === 'AUTO' ? t('portfolio.scanningAuto', undefined, '台股上市櫃 / 美股') : mkt;
      setFormHint(t('portfolio.scanningMarket', { market: mktLabel, query: q }, `正在掃描 ${mktLabel}：${q}…`), '');
    }

    try {
      const resp = await fetch(
        `/api/portfolio/resolve?symbol=${encodeURIComponent(q)}&market=${encodeURIComponent(mkt)}`,
        { cache: 'no-store' }
      );
      const data = await resp.json().catch(() => ({}));
      if (seq !== state.resolveSeq) return null;
      if (!resp.ok || !data || !data.ok) {
        throw new Error((data && data.error) || `HTTP ${resp.status}`);
      }

      const qd = global.QuantData;
      const uniItem =
        qd && Array.isArray(qd.QUICK_UNIVERSE)
          ? qd.QUICK_UNIVERSE.find((u) => u.symbol === data.yahooSymbol || u.symbol === data.symbol)
          : null;
      const resolvedName = (uniItem && uniItem.name) || data.name || data.symbol;

      const draft = {
        rawKey: reqKey,
        market: data.market,
        symbol: data.symbol,
        yahooSymbol: data.yahooSymbol,
        name: resolvedName,
        currency: data.currency,
        price: data.price,
        asOf: data.asOf,
        source: data.source || 'K棒即時報價 (Yahoo)',
      };
      state.resolvedDraft = draft;

      const nameInput = state.container ? state.container.querySelector('#pfHoldName') : null;
      if (nameInput && !state.editingKey) {
        const curName = nameInput.value.trim();
        if (!curName || curName === state.autoFilledName) {
          nameInput.value = resolvedName;
          state.autoFilledName = resolvedName;
        }
      }

      const eng = E();
      const merged = eng.mergeMarketSnapshot(state.ledger.quoteCache, {
        quotes: [
          {
            market: draft.market,
            symbol: draft.symbol,
            currency: draft.currency,
            price: draft.price,
            asOf: draft.asOf,
            source: draft.source,
          },
        ],
        fx: null,
        errors: (state.ledger.quoteCache && state.ledger.quoteCache.errors) || [],
      });
      state.ledger.quoteCache = {
        quotes: merged.quotes,
        fx: merged.fx,
        fetchedAt: new Date().toISOString(),
        errors: merged.errors,
      };

      setFormHint(
        t(
          'portfolio.resolvedPreview',
          {
            market: draft.market,
            symbol: draft.symbol,
            name: draft.name,
            currency: draft.currency,
            price: fmtPrice(draft.price, draft.currency),
          },
          `已辨識：${draft.market}:${draft.symbol} · ${draft.name} · 現價 ${draft.currency} ${fmtPrice(draft.price, draft.currency)}`
        ),
        'up'
      );
      return draft;
    } catch (err) {
      if (seq === state.resolveSeq) {
        state.resolvedDraft = null;
        if (!quiet) {
          setFormHint(
            t('portfolio.unresolvedHint', { query: q }, `無法自動辨識 ${q}（若為日股請將市場改為 JP）`),
            'down'
          );
        }
      }
      return null;
    }
  }

  function activeData() {
    if (state.mode === 'demo') {
      if (!state.demo) state.demo = E().createDemoData();
      return {
        portfolio: state.demo.portfolio,
        snapshot: state.demo.snapshot,
        history: state.demo.history,
        settings: state.ledger.settings,
      };
    }
    return {
      portfolio: state.ledger.portfolio,
      snapshot: state.ledger.quoteCache || { quotes: [], fx: null, errors: [] },
      history: state.ledger.history || [],
      settings: state.ledger.settings,
    };
  }

  function saveLocalBackup() {
    try {
      global.localStorage.setItem(STORAGE_KEY, JSON.stringify(state.ledger));
    } catch {
      // Ignore quota errors
    }
  }

  function loadLocalBackup() {
    try {
      const raw = global.localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' ? parsed : null;
    } catch {
      return null;
    }
  }

  function normalizeLedger(raw) {
    const eng = E();
    const def = {
      version: 1,
      updatedAt: null,
      portfolio: { holdings: [], cash: { TWD: 0, USD: 0, JPY: 0 }, targetCashWeightPct: 0 },
      history: [],
      quoteCache: { quotes: [], fx: null, fetchedAt: null },
      settings: { gapThresholdPct: 5, marketMinimumShares: { ...eng.DEFAULT_MARKET_MINIMUM_SHARES } },
    };
    if (!raw || typeof raw !== 'object') return def;

    const p = raw.portfolio && typeof raw.portfolio === 'object' ? raw.portfolio : {};
    const cash = p.cash && typeof p.cash === 'object' ? p.cash : {};
    const portfolio = {
      holdings: Array.isArray(p.holdings) ? p.holdings.map((h) => ({ ...h })) : [],
      cash: {
        TWD: Number.isFinite(Number(cash.TWD)) && Number(cash.TWD) >= 0 ? Number(cash.TWD) : 0,
        USD: Number.isFinite(Number(cash.USD)) && Number(cash.USD) >= 0 ? Number(cash.USD) : 0,
        JPY: Number.isFinite(Number(cash.JPY)) && Number(cash.JPY) >= 0 ? Number(cash.JPY) : 0,
      },
      targetCashWeightPct:
        Number.isFinite(Number(p.targetCashWeightPct)) && Number(p.targetCashWeightPct) >= 0
          ? Number(p.targetCashWeightPct)
          : 0,
    };

    const qc = raw.quoteCache && typeof raw.quoteCache === 'object' ? raw.quoteCache : {};
    const quoteCache = {
      quotes: Array.isArray(qc.quotes) ? qc.quotes : [],
      fx: qc.fx || null,
      fetchedAt: qc.fetchedAt || null,
      errors: Array.isArray(qc.errors) ? qc.errors : [],
    };

    const st = raw.settings && typeof raw.settings === 'object' ? raw.settings : {};
    const gap = Number(st.gapThresholdPct);
    const minSh = st.marketMinimumShares && typeof st.marketMinimumShares === 'object' ? st.marketMinimumShares : {};
    const settings = {
      gapThresholdPct: Number.isFinite(gap) && gap >= 0.1 && gap <= 10000 ? gap : 5,
      marketMinimumShares: {
        TW: Number.isInteger(minSh.TW) && minSh.TW >= 1 ? minSh.TW : 1,
        TWO: Number.isInteger(minSh.TWO) && minSh.TWO >= 1 ? minSh.TWO : 1,
        US: Number.isInteger(minSh.US) && minSh.US >= 1 ? minSh.US : 1,
        JP: Number.isInteger(minSh.JP) && minSh.JP >= 1 ? minSh.JP : 100,
      },
    };

    return {
      version: Number.isInteger(raw.version) ? raw.version : 1,
      updatedAt: raw.updatedAt || null,
      portfolio,
      history: eng.parseDailyHistory(raw.history),
      quoteCache,
      settings,
    };
  }

  function maybeRecordDailySnapshot(valuation) {
    if (state.mode !== 'local') return false;
    const eng = E();
    const snapData = state.ledger.quoteCache;
    const fxRates = snapData && snapData.fx ? snapData.fx.rates : undefined;
    const today = eng.taipeiDate();
    const existing = state.ledger.history.find((h) => h.date === today);
    const next = eng.buildDailySnapshot(
      valuation,
      today,
      state.ledger.portfolio.cash,
      fxRates,
      existing && existing.note ? existing.note : undefined
    );
    if (!next) return false;

    if (existing && JSON.stringify(existing) === JSON.stringify(next)) return false;
    state.ledger.history = eng.upsertDailySnapshot(state.ledger.history, next);
    return true;
  }

  async function fetchLedgerFromServer() {
    state.loading = true;
    render();
    try {
      const resp = await fetch('/api/portfolio', { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data && data.ok) {
        state.ledger = normalizeLedger(data);
        syncQuotesFromKbarCache();
        const evalRes = E().evaluatePortfolio(state.ledger.portfolio, state.ledger.quoteCache);
        if (maybeRecordDailySnapshot(evalRes)) {
          saveLocalBackup();
          void persistLedger({ silent: true });
        } else {
          saveLocalBackup();
        }
        setStatusKey('portfolio.loadedFromBackend', null, '已從本機後端載入帳本', 'ok');
        if (state.mode === 'local' && (state.ledger.portfolio.holdings || []).length > 0 && !evalRes.complete) {
          void refreshMarketQuotes();
        }
      }
    } catch {
      const backup = loadLocalBackup();
      if (backup) {
        state.ledger = normalizeLedger(backup);
        setStatusKey('portfolio.offlineCached', null, '後端離線，已載入瀏覽器暫存帳本', 'warn');
      } else {
        setStatusKey('portfolio.offlineNew', null, '後端尚未連線（可先使用示範模式或新增持股）', 'warn');
      }
    } finally {
      state.loading = false;
      render();
    }
  }

  async function persistLedger(opts) {
    const silent = Boolean(opts && opts.silent);
    if (state.mode !== 'local') return true;
    const eng = E();
    const errs = eng.validatePortfolioDocument(state.ledger.portfolio);
    if (errs.length) {
      setStatus(errs[0], 'err');
      render();
      return false;
    }

    const evalRes = eng.evaluatePortfolio(state.ledger.portfolio, state.ledger.quoteCache);
    maybeRecordDailySnapshot(evalRes);
    saveLocalBackup();

    state.saving = true;
    if (!silent) render();
    try {
      const resp = await fetch('/api/portfolio', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          portfolio: state.ledger.portfolio,
          history: state.ledger.history,
          quoteCache: state.ledger.quoteCache,
          settings: state.ledger.settings,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      state.ledger = normalizeLedger(data);
      saveLocalBackup();
      if (!silent) setStatusKey('portfolio.savedToLedger', null, '帳本已儲存至 portfolio_ledger.json', 'ok');
      return true;
    } catch (err) {
      if (!silent) {
        setStatusKey(
          'portfolio.saveFailedCached',
          { msg: err.message },
          `後端儲存失敗（已暫存瀏覽器）：${err.message}`,
          'warn'
        );
      }
      return false;
    } finally {
      state.saving = false;
      render();
    }
  }

  async function refreshMarketQuotes() {
    if (state.mode !== 'local' || state.refreshing) return;
    const eng = E();
    const instruments = (state.ledger.portfolio.holdings || []).map((h) => ({
      market: h.market,
      symbol: h.symbol,
    }));
    state.refreshing = true;
    setStatusKey('portfolio.updatingQuotes', null, '正在向 Yahoo Finance 更新最新報價與匯率…', '');
    render();

    try {
      const resp = await fetch('/api/portfolio/quotes', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ instruments }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      const merged = eng.mergeMarketSnapshot(state.ledger.quoteCache, {
        quotes: data.quotes || [],
        fx: data.fx || null,
        errors: data.errors || [],
      });
      state.ledger.quoteCache = {
        quotes: merged.quotes,
        fx: merged.fx,
        fetchedAt: data.fetchedAt || new Date().toISOString(),
        errors: data.errors || [],
      };
      const evalRes = eng.evaluatePortfolio(state.ledger.portfolio, state.ledger.quoteCache);
      if (maybeRecordDailySnapshot(evalRes)) {
        await persistLedger({ silent: true });
      } else {
        saveLocalBackup();
      }
      if (data.rateLimited) {
        setStatusKey('portfolio.rateLimited429', null, '行情來源速率受限 (HTTP 429)，已保留先前快取報價', 'warn');
      } else if (data.errors && data.errors.length) {
        setStatusKey(
          'portfolio.updatedWithErrors',
          { count: data.errors.length },
          `已更新報價，但有 ${data.errors.length} 項提醒`,
          'warn'
        );
      } else {
        setStatusKey('portfolio.quotesUpdated', null, '報價與匯率已更新', 'ok');
      }
    } catch (err) {
      setStatusKey(
        'portfolio.updateFailedCached',
        { msg: err.message },
        `更新行情失敗（已保留舊快取）：${err.message}`,
        'err'
      );
    } finally {
      state.refreshing = false;
      render();
    }
  }

  function setStatus(msg, kind) {
    state.statusMsg = msg || '';
    state.statusKey = null;
    state.statusVars = null;
    state.statusKind = kind || '';
  }

  function setStatusKey(key, vars, fb, kind) {
    state.statusKey = key;
    state.statusVars = vars || null;
    state.statusMsg = t(key, vars, fb);
    state.statusKind = kind || '';
  }

  function activeStatusMessage() {
    if (state.statusKey) {
      return t(state.statusKey, state.statusVars, state.statusMsg);
    }
    return state.statusMsg;
  }

  function buildPieGradient(slices, total) {
    if (total <= 0 || !slices.length) return 'var(--bg-hover)';
    let cur = 0;
    const stops = slices.map((s) => {
      const start = (cur / total) * 100;
      cur += s.pct;
      const end = (cur / total) * 100;
      return `${s.color} ${start.toFixed(2)}% ${end.toFixed(2)}%`;
    });
    return `conic-gradient(${stops.join(', ')})`;
  }

  function buildPieLabels(slices, total, size) {
    let start = 0;
    const candidates = [];
    slices.forEach((slice, order) => {
      const midpoint = start + slice.pct / 2;
      start += slice.pct;
      if (total <= 0 || slice.pct / total < 0.08) return;
      const angle = (midpoint / total) * Math.PI * 2 - Math.PI / 2;
      const fullLabel = slice.shortLabel || slice.name;
      const label = fullLabel.length > 5 ? `${fullLabel.slice(0, 4)}…` : fullLabel;
      const width = Math.max(label.length * 5.5, 29);
      const radius = size * (order % 2 === 0 ? 0.35 : 0.45);
      candidates.push({
        slice,
        x: Math.max(width / 2 + 2, Math.min(size - width / 2 - 2, size / 2 + Math.cos(angle) * radius)),
        y: Math.max(16, Math.min(size - 16, size / 2 + Math.sin(angle) * radius)),
        label,
        order,
        width,
      });
    });
    const placed = [];
    candidates
      .slice()
      .sort((a, b) => b.slice.pct - a.slice.pct)
      .forEach((cand) => {
        const overlaps = placed.some(
          (other) =>
            Math.abs(cand.x - other.x) < (cand.width + other.width) / 2 + 2 &&
            Math.abs(cand.y - other.y) < 20
        );
        if (!overlaps) placed.push(cand);
      });
    return placed.sort((a, b) => a.order - b.order);
  }

  function renderAllocationPreviewHtml(evaluation, settings) {
    const eng = E();
    const holdings = evaluation.holdings || [];
    const totalAssetsTwd = evaluation.totalAssetsTwd || 0;
    const totalCashTwd = evaluation.totalCashTwd;
    const complete = Boolean(evaluation.complete);
    const cashTargetWeightPct = evaluation.cashTargetWeightPct || 0;
    const gapThreshold = settings.gapThresholdPct || 5;
    const minSharesMap = settings.marketMinimumShares || eng.DEFAULT_MARKET_MINIMUM_SHARES;

    const colorMap = new Map();
    holdings.forEach((h, i) => {
      const key = eng.quoteKey(h.instrument.market, h.instrument.symbol);
      const color =
        i < eng.ALLOCATION_PALETTE.length
          ? eng.ALLOCATION_PALETTE[i]
          : `hsl(${(i * 137.5) % 360}, 65%, 52%)`;
      colorMap.set(key, color);
    });

    const targetSlices = [];
    let targetSum = 0;
    holdings.forEach((h) => {
      const pct = h.instrument.targetWeightPct || 0;
      if (pct > 0) {
        targetSum += pct;
        const key = eng.quoteKey(h.instrument.market, h.instrument.symbol);
        targetSlices.push({
          id: key,
          name: h.instrument.name || h.instrument.symbol,
          shortLabel: h.instrument.symbol,
          pct,
          color: colorMap.get(key) || '#94a3b8',
        });
      }
    });
    const cashLabel = t('portfolio.cash', undefined, '現金');
    const unallocatedLabel = t('portfolio.unallocated', undefined, '未配置');
    const unallocatedTarget = Math.max(0, 100 - targetSum - cashTargetWeightPct);
    if (cashTargetWeightPct > 0) {
      targetSlices.push({ id: '__cash__', name: cashLabel, pct: cashTargetWeightPct, color: eng.CASH_COLOR });
    }
    if (unallocatedTarget > 0) {
      targetSlices.push({ id: '__unallocated__', name: unallocatedLabel, pct: unallocatedTarget, color: eng.UNALLOCATED_COLOR });
    }

    const isCurrentValid = complete && totalAssetsTwd > 0;
    const currentSlices = [];
    if (isCurrentValid) {
      holdings.forEach((h) => {
        const pct = h.currentWeightPct ?? (h.currentValueTwd != null ? (h.currentValueTwd / totalAssetsTwd) * 100 : 0);
        if (pct > 0) {
          const key = eng.quoteKey(h.instrument.market, h.instrument.symbol);
          currentSlices.push({
            id: key,
            name: h.instrument.name || h.instrument.symbol,
            shortLabel: h.instrument.symbol,
            pct,
            color: colorMap.get(key) || '#94a3b8',
          });
        }
      });
      const cashPct = totalCashTwd != null ? (totalCashTwd / totalAssetsTwd) * 100 : 0;
      if (cashPct > 0) {
        currentSlices.push({ id: '__cash__', name: cashLabel, pct: cashPct, color: eng.CASH_COLOR });
      }
    }

    const pieSize = 136;
    const totalTargetWeight = targetSlices.reduce((s, x) => s + x.pct, 0);
    const totalCurrentWeight = currentSlices.reduce((s, x) => s + x.pct, 0);
    const targetLabels = buildPieLabels(targetSlices, totalTargetWeight, pieSize);
    const currentLabels = buildPieLabels(currentSlices, totalCurrentWeight, pieSize);
    const currentPctById = new Map(currentSlices.map((s) => [s.id, s.pct]));

    const comparisonRows = [];
    holdings.forEach((h) => {
      const id = eng.quoteKey(h.instrument.market, h.instrument.symbol);
      const currentPct = isCurrentValid ? currentPctById.get(id) ?? 0 : undefined;
      const targetPct = h.instrument.targetWeightPct || 0;
      if ((currentPct ?? 0) <= 0 && targetPct <= 0 && h.instrument.quantity <= 0) return;
      comparisonRows.push({
        id,
        name: h.instrument.name || h.instrument.symbol,
        color: colorMap.get(id) || '#94a3b8',
        currentPct,
        targetPct,
      });
    });
    const currentCashPct = isCurrentValid ? currentPctById.get('__cash__') ?? 0 : undefined;
    if (cashTargetWeightPct > 0 || (currentCashPct ?? 0) > 0) {
      comparisonRows.push({
        id: '__cash__',
        name: cashLabel,
        color: eng.CASH_COLOR,
        currentPct: currentCashPct,
        targetPct: cashTargetWeightPct,
      });
    }
    if (unallocatedTarget > 0) {
      comparisonRows.push({
        id: '__unallocated__',
        name: unallocatedLabel,
        color: eng.UNALLOCATED_COLOR,
        currentPct: undefined,
        targetPct: unallocatedTarget,
      });
    }

    const sortField = state.comparisonSort.startsWith('current') ? 'currentPct' : 'targetPct';
    const sortAsc = state.comparisonSort.endsWith('asc');
    comparisonRows.sort((a, b) => {
      if (a[sortField] === undefined) return b[sortField] === undefined ? 0 : 1;
      if (b[sortField] === undefined) return -1;
      return (a[sortField] - b[sortField]) * (sortAsc ? 1 : -1);
    });

    const legendRows = [];
    holdings.forEach((h) => {
      const id = eng.quoteKey(h.instrument.market, h.instrument.symbol);
      const pct = h.instrument.targetWeightPct || 0;
      const currentPct = isCurrentValid ? currentPctById.get(id) ?? 0 : undefined;
      if (pct <= 0 && h.instrument.quantity <= 0) return;
      const minSh = minSharesMap[h.instrument.market] || 1;
      const trade = eng.recommendWholeShareTrade(h.differenceNative, h.quote && h.quote.price, minSh);
      legendRows.push({
        id,
        name: h.instrument.name || h.instrument.symbol,
        pct,
        currentPct,
        gapPct: currentPct === undefined ? undefined : pct - currentPct,
        color: colorMap.get(id) || '#94a3b8',
        suggestedShares: trade ? trade.shares : undefined,
        side: trade ? trade.side : 'none',
        minimumShares: minSh,
        isCash: false,
      });
    });
    if (cashTargetWeightPct > 0 || (currentCashPct ?? 0) > 0) {
      legendRows.push({
        id: '__cash__',
        name: cashLabel,
        pct: cashTargetWeightPct,
        currentPct: currentCashPct,
        gapPct: currentCashPct === undefined ? undefined : cashTargetWeightPct - currentCashPct,
        color: eng.CASH_COLOR,
        isCash: true,
      });
    }

    const over = legendRows
      .filter((r) => r.gapPct !== undefined && r.gapPct < -0.05)
      .sort((a, b) => Math.abs(b.gapPct) - Math.abs(a.gapPct));
    const under = legendRows
      .filter((r) => r.gapPct !== undefined && r.gapPct > 0.05)
      .sort((a, b) => b.gapPct - a.gapPct);
    const balanced = legendRows.filter((r) => r.gapPct !== undefined && Math.abs(r.gapPct) <= 0.05);

    const renderAlertGroup = (title, items) => {
      if (!items.length) return '';
      return `
        <div class="pf-alert-group">
          <div class="pf-alert-group-h mono">${escapeHtml(title)} (${items.length})</div>
          <ul class="pf-alert-list">
            ${items
              .map((r) => {
                const rel = eng.relativeAllocationGap(r.currentPct, r.pct);
                const level = eng.rebalanceAlertLevel(
                  rel,
                  gapThreshold,
                  r.suggestedShares,
                  r.minimumShares || 1,
                  r.isCash
                );
                const gapTxt =
                  Math.abs(r.gapPct) < 0.05
                    ? t('portfolio.reachedTarget', undefined, '已達目標')
                    : r.gapPct > 0
                    ? t('portfolio.underGap', { gap: r.gapPct.toFixed(1) }, `還差 ${r.gapPct.toFixed(1)} pp`)
                    : t('portfolio.overGap', { gap: Math.abs(r.gapPct).toFixed(1) }, `超出 ${Math.abs(r.gapPct).toFixed(1)} pp`);
                const actionTxt =
                  !r.isCash && r.suggestedShares > 0
                    ? r.side === 'sell'
                      ? t('portfolio.suggestSell', { shares: fmtInt(r.suggestedShares) }, ` · 建議賣出 ${fmtInt(r.suggestedShares)} 股`)
                      : t('portfolio.suggestBuy', { shares: fmtInt(r.suggestedShares) }, ` · 建議買進 ${fmtInt(r.suggestedShares)} 股`)
                    : '';
                const curStr = r.currentPct !== undefined ? r.currentPct.toFixed(1) + '%' : '—';
                const relStr =
                  rel !== undefined && Number.isFinite(rel)
                    ? t('portfolio.relPctSuffix', { rel: `${rel > 0 ? '+' : ''}${rel.toFixed(1)}%` }, ` (相對 ${rel > 0 ? '+' : ''}${rel.toFixed(1)}%)`)
                    : '';
                return `
                  <li class="pf-alert-item level-${level}">
                    <div class="pf-alert-row">
                      <span class="pf-dot" style="background:${r.color}"></span>
                      <span class="pf-alert-name">${escapeHtml(r.name)}</span>
                      <span class="pf-alert-gap mono">${escapeHtml(gapTxt)}${escapeHtml(actionTxt)}</span>
                    </div>
                    <div class="pf-alert-sub mono">
                      ${escapeHtml(t('portfolio.curTargetRel', { cur: curStr, tgt: r.pct.toFixed(1) }, `目前 ${curStr} / 目標 ${r.pct.toFixed(1)}%`))}${escapeHtml(relStr)}
                    </div>
                  </li>
                `;
              })
              .join('')}
          </ul>
        </div>
      `;
    };

    return `
      <section class="pane pf-panel">
        <div class="pane-head">
          <div class="head-left">
            <h2 class="pane-title">${escapeHtml(t('portfolio.comparisonTitle', undefined, '配置比較與再平衡雷達'))}</h2>
          </div>
          <div class="pf-head-tools mono">
            <label class="pf-inline-label">
              ${escapeHtml(t('portfolio.sortLabel', undefined, '排序'))}
              <select id="pfComparisonSort" class="pf-select mono">
                <option value="current-desc" ${state.comparisonSort === 'current-desc' ? 'selected' : ''}>${escapeHtml(t('portfolio.sortCurDesc', undefined, '目前比例 高→低'))}</option>
                <option value="current-asc" ${state.comparisonSort === 'current-asc' ? 'selected' : ''}>${escapeHtml(t('portfolio.sortCurAsc', undefined, '目前比例 低→高'))}</option>
                <option value="target-desc" ${state.comparisonSort === 'target-desc' ? 'selected' : ''}>${escapeHtml(t('portfolio.sortTgtDesc', undefined, '目標比例 高→低'))}</option>
                <option value="target-asc" ${state.comparisonSort === 'target-asc' ? 'selected' : ''}>${escapeHtml(t('portfolio.sortTgtAsc', undefined, '目標比例 低→高'))}</option>
              </select>
            </label>
          </div>
        </div>
        <div class="pf-alloc-grid">
          <div class="pf-pies-col">
            <div class="pf-pies-row">
              <div class="pf-pie-box">
                <div class="pf-pie-title mono">${escapeHtml(t('portfolio.targetAlloc', undefined, '目標配置'))}</div>
                <div class="pf-pie" style="width:${pieSize}px;height:${pieSize}px;background:${buildPieGradient(targetSlices, totalTargetWeight)}">
                  ${targetLabels
                    .map(
                      (lb) =>
                        `<span class="pf-pie-lbl mono" style="left:${lb.x}px;top:${lb.y}px">${escapeHtml(lb.label)}</span>`
                    )
                    .join('')}
                </div>
              </div>
              <div class="pf-pie-box">
                <div class="pf-pie-title mono">${escapeHtml(t('portfolio.currentAlloc', undefined, '目前配置'))}</div>
                <div class="pf-pie" style="width:${pieSize}px;height:${pieSize}px;background:${
                  isCurrentValid ? buildPieGradient(currentSlices, totalCurrentWeight) : 'var(--bg-hover)'
                }">
                  ${
                    isCurrentValid
                      ? currentLabels
                          .map(
                            (lb) =>
                              `<span class="pf-pie-lbl mono" style="left:${lb.x}px;top:${lb.y}px">${escapeHtml(lb.label)}</span>`
                          )
                          .join('')
                      : `<span class="pf-pie-empty mono">${escapeHtml(complete ? t('portfolio.noAssets', undefined, '尚無資產') : t('portfolio.incompleteVal', undefined, '估值不完整'))}</span>`
                  }
                </div>
              </div>
            </div>

            <div class="pf-comp-table mono">
              <div class="pf-comp-head">
                <span>${escapeHtml(t('portfolio.colAsset', undefined, '資產'))}</span>
                <span>${escapeHtml(t('portfolio.colCurrent', undefined, '目前'))}</span>
                <span>${escapeHtml(t('portfolio.colTarget', undefined, '目標'))}</span>
              </div>
              ${comparisonRows
                .map(
                  (r) => `
                <div class="pf-comp-row">
                  <span class="pf-comp-name"><i class="pf-dot" style="background:${r.color}"></i>${escapeHtml(r.name)}</span>
                  <span>${r.currentPct === undefined ? '—' : r.currentPct.toFixed(1) + '%'}</span>
                  <span>${r.targetPct.toFixed(1)}%</span>
                </div>
              `
                )
                .join('')}
            </div>
          </div>

          <div class="pf-rebalance-col">
            <div class="pf-rebalance-settings mono">
              <label class="pf-setting-item">
                <span>${escapeHtml(t('portfolio.relDriftThreshold', undefined, '相對偏離門檻 (%)'))}</span>
                <input type="number" id="pfGapThresholdInput" class="pf-input mono" step="0.5" min="0.1" max="10000" value="${gapThreshold}" />
              </label>
              <div class="pf-min-shares-grid">
                ${eng.MARKETS.map(
                  (m) => `
                  <label class="pf-setting-item">
                    <span>${escapeHtml(t('portfolio.minLotShares', { market: m }, `${m} 最小股數`))}</span>
                    <input type="number" class="pf-input mono pf-min-shares-inp" data-min-market="${m}" min="1" max="1000000" step="1" value="${
                      minSharesMap[m] || 1
                    }" />
                  </label>
                `
                ).join('')}
              </div>
            </div>
            <div class="pf-alerts-wrap">
              ${
                over.length || under.length || balanced.length
                  ? `${renderAlertGroup(t('portfolio.groupOver', undefined, '超出目標（減碼候選）'), over)}${renderAlertGroup(t('portfolio.groupUnder', undefined, '低於目標（加碼候選）'), under)}${renderAlertGroup(t('portfolio.groupBalanced', undefined, '已達目標'), balanced)}`
                  : `<div class="pf-empty mono">${escapeHtml(t('portfolio.noTargetItems', undefined, '尚無目標配置項目'))}</div>`
              }
            </div>
          </div>
        </div>
      </section>
    `;
  }

  function getChartHistoryRows(snapshots) {
    const eng = E();
    const ranged = eng.filterHistoryByRange(snapshots || [], state.rangeFilter);
    return eng.aggregateHistory(ranged, state.granularity);
  }

  function formatChartDateLabel(dateStr, rows) {
    if (!rows || !rows.length) return dateStr || '';
    const multiYear = rows[0].date.slice(0, 4) !== rows[rows.length - 1].date.slice(0, 4);
    if (state.granularity === '1mo' || multiYear) return dateStr.slice(0, 7);
    return dateStr.slice(5, 10);
  }

  function getSnapshotCashTwd(snap) {
    if (!snap) return 0;
    if (Number.isFinite(snap.totalCashTwd)) return snap.totalCashTwd;
    return (snap.allocations || [])
      .filter((a) => a.kind === 'cash')
      .reduce((s, a) => s + (a.valueTwd || 0), 0);
  }

  function getSnapshotStockTwd(snap) {
    if (!snap) return 0;
    if (Number.isFinite(snap.totalStockTwd)) return snap.totalStockTwd;
    return Math.max(0, (snap.totalAssetsTwd || 0) - getSnapshotCashTwd(snap));
  }

  function buildStackedSeries(rows, x, y) {
    const eng = E();
    const keys = [];
    const seen = new Set();
    const meta = new Map();

    rows.forEach((r) => {
      (r.allocations || []).forEach((item) => {
        if (!seen.has(item.key)) {
          seen.add(item.key);
          keys.push(item.key);
          const color =
            item.kind === 'cash'
              ? eng.CASH_COLOR
              : meta.size < eng.ALLOCATION_PALETTE.length
              ? eng.ALLOCATION_PALETTE[meta.size]
              : `hsl(${(meta.size * 137.5) % 360}, 65%, 52%)`;
          meta.set(item.key, { label: item.label || item.key, color });
        }
      });
    });

    const cumulative = rows.map(() => 0);
    const areas = keys.map((key) => {
      const lower = cumulative.slice();
      rows.forEach((row, i) => {
        const match = (row.allocations || []).find((a) => a.key === key);
        cumulative[i] += match ? match.valueTwd : 0;
      });
      const upper = cumulative.slice();
      const points =
        rows.length === 1
          ? `${x(0).toFixed(1)},${y(upper[0]).toFixed(1)} ${(x(0) + 120).toFixed(1)},${y(upper[0]).toFixed(1)} ${(x(0) + 120).toFixed(1)},${y(lower[0]).toFixed(1)} ${x(0).toFixed(1)},${y(lower[0]).toFixed(1)}`
          : [
              ...upper.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`),
              ...lower.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).reverse(),
            ].join(' ');
      return { key, label: meta.get(key).label, color: meta.get(key).color, points };
    });

    return {
      areas,
      legend: keys.map((k) => ({ key: k, ...meta.get(k) })),
    };
  }

  function renderChartToolbarHtml(extraHtml) {
    const grans = [
      ['1d', t('portfolio.granDay', undefined, '日')],
      ['1wk', t('portfolio.granWeek', undefined, '週')],
      ['1mo', t('portfolio.granMonth', undefined, '月')],
    ];
    const ranges = ['1M', '3M', '6M', 'YTD', '1Y', 'ALL'];
    return `
      <div class="pf-chart-tools mono">
        <div class="pf-gran-group" role="group" aria-label="${escapeHtml(t('portfolio.granAria', undefined, '週期'))}">
          ${grans
            .map(
              ([g, lbl]) =>
                `<button type="button" class="pf-seg-btn ${state.granularity === g ? 'active' : ''}" data-pf-gran="${g}">${escapeHtml(lbl)}</button>`
            )
            .join('')}
        </div>
        <div class="pf-range-group" role="group" aria-label="${escapeHtml(t('portfolio.rangeAria', undefined, '長度'))}">
          ${ranges
            .map(
              (r) =>
                `<button type="button" class="pf-seg-btn ${state.rangeFilter === r ? 'active' : ''}" data-pf-range="${r}">${r}</button>`
            )
            .join('')}
        </div>
        ${extraHtml || ''}
      </div>
    `;
  }

  function renderSnapshotsTabHtml(portfolio, snapshots, evaluation) {
    const eng = E();
    const sortedAsc = (snapshots || []).slice().sort((a, b) => a.date.localeCompare(b.date));
    const latestDate = sortedAsc.length ? sortedAsc[sortedAsc.length - 1].date : eng.taipeiDate();
    if (!state.scrubDate || !sortedAsc.some((s) => s.date === state.scrubDate)) {
      state.scrubDate = latestDate;
    }
    const scrubIdx = Math.max(0, sortedAsc.findIndex((s) => s.date === state.scrubDate));
    const curSnap = sortedAsc.length ? sortedAsc[scrubIdx] : null;
    const isLive = !curSnap || curSnap.date === latestDate;
    const baseSnap = state.pinnedDate ? sortedAsc.find((s) => s.date === state.pinnedDate) || null : null;

    const rows = getChartHistoryRows(sortedAsc);
    const width = 880;
    const height = 210;
    const pad = { left: 70, right: 36, top: 16, bottom: 28 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;
    const maxVal = Math.max(1, ...rows.map((r) => r.totalAssetsTwd || 0)) * 1.06;
    const x = (i) => pad.left + (rows.length <= 1 ? plotW / 2 : (i / (rows.length - 1)) * plotW);
    const y = (v) => pad.top + (1 - Math.max(0, v) / maxVal) * plotH;
    const stacked = buildStackedSeries(rows, x, y);
    const line = rows.map((r, i) => `${x(i).toFixed(1)},${y(r.totalAssetsTwd).toFixed(1)}`).join(' ');
    const scrubChartIdx = curSnap ? rows.findIndex((r) => r.date === curSnap.date) : -1;
    const showDots = rows.length <= 90;

    const colorMap = new Map(stacked.legend.map((it) => [it.key, it.color]));
    const colorOf = (k) => colorMap.get(k) || '#64748b';

    const annualRows = eng.computeAnnualMatrix(sortedAsc);
    const months = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];

    const prevYearEnd = sortedAsc.filter((s) => s.date.slice(0, 4) === String(Number(latestDate.slice(0, 4)) - 1)).pop();
    const ytdStart = sortedAsc.find((s) => s.date.startsWith(`${latestDate.slice(0, 4)}-`));

    const pageSize = state.historyPageSize;
    const pages = Math.max(1, Math.ceil(sortedAsc.length / pageSize));
    const activePage = Math.min(state.historyPage, pages - 1);
    const visibleRows = sortedAsc.slice().reverse().slice(activePage * pageSize, (activePage + 1) * pageSize);

    // Dual pies for Time-Machine preview card
    const targetSlices = (portfolio.holdings || [])
      .filter((h) => h.targetWeightPct > 0)
      .map((h, idx) => ({
        name: h.name || h.symbol,
        pct: h.targetWeightPct,
        color: colorOf(`holding:${h.market}:${String(h.symbol || '').trim().toUpperCase()}`) || eng.ALLOCATION_PALETTE[idx % eng.ALLOCATION_PALETTE.length],
      }));
    const cashTarget = Number(portfolio.targetCashWeightPct) || 0;
    if (cashTarget > 0) targetSlices.push({ name: t('portfolio.cash', undefined, '現金'), pct: cashTarget, color: eng.CASH_COLOR });

    const snapSlices = curSnap
      ? (curSnap.allocations || [])
          .filter((a) => a.weightPct > 0)
          .map((a) => ({ name: a.label, pct: a.weightPct, color: colorOf(a.key) }))
      : [];

    const curStock = curSnap ? getSnapshotStockTwd(curSnap) : 0;
    const curCash = curSnap ? getSnapshotCashTwd(curSnap) : 0;
    const curCost = curSnap && Number.isFinite(curSnap.totalCostBasisTwd) ? curSnap.totalCostBasisTwd : undefined;
    const curPl =
      curSnap && Number.isFinite(curSnap.unrealizedPlTwd)
        ? curSnap.unrealizedPlTwd
        : curCost !== undefined
        ? curStock - curCost
        : undefined;

    const baseStock = baseSnap ? getSnapshotStockTwd(baseSnap) : undefined;
    const baseCash = baseSnap ? getSnapshotCashTwd(baseSnap) : undefined;

    return `
      <!-- Time-Machine Scrubber Bar -->
      <section class="pane pf-panel pf-tm-bar">
        <div class="pf-tm-top">
          <div class="pf-tm-status mono">
            <span class="pf-tm-badge ${isLive ? 'live' : 'replay'}">
              ${escapeHtml(
                isLive
                  ? t('portfolio.liveBadge', { date: latestDate }, `● LIVE ${latestDate}`)
                  : t('portfolio.tmReadonly', { date: curSnap.date }, `⏪ 時光機唯讀預覽：${curSnap.date}`)
              )}
            </span>
            ${
              baseSnap
                ? `<span class="pf-tm-pin-badge">${escapeHtml(
                    t('portfolio.compareAB', { base: baseSnap.date, cur: curSnap.date }, `📌 A→B 對比：${baseSnap.date} → ${curSnap.date}`)
                  )}</span>`
                : ''
            }
          </div>
          <div class="pf-tm-actions mono">
            ${
              prevYearEnd
                ? `<button type="button" class="t-btn" data-pf-jump="${escapeHtml(prevYearEnd.date)}">${escapeHtml(t('portfolio.prevYearEnd', undefined, '去年底'))}</button>`
                : ''
            }
            ${
              ytdStart
                ? `<button type="button" class="t-btn" data-pf-jump="${escapeHtml(ytdStart.date)}">${escapeHtml(t('portfolio.ytdStart', undefined, '今年起點'))}</button>`
                : ''
            }
            ${
              curSnap
                ? `<button type="button" class="t-btn ${baseSnap ? 'active' : ''}" id="pfTmPinBtn">${escapeHtml(
                    baseSnap
                      ? t('portfolio.clearBaseA', { date: baseSnap.date }, `取消基準 (${baseSnap.date})`)
                      : t('portfolio.pinBaseA', { date: curSnap.date }, `📌 釘選 ${curSnap.date} 為基準 A`)
                  )}</button>`
                : ''
            }
            ${
              !isLive
                ? `<button type="button" class="t-btn primary" id="pfTmBackLive">${escapeHtml(t('portfolio.backToLive', undefined, '回到最新'))}</button>`
                : ''
            }
          </div>
        </div>
        ${
          sortedAsc.length > 1
            ? `
          <div class="pf-tm-slider-row mono">
            <span>${escapeHtml(sortedAsc[0].date)}</span>
            <input type="range" id="pfTmSlider" min="0" max="${sortedAsc.length - 1}" value="${scrubIdx}" />
            <span>${escapeHtml(latestDate)}</span>
          </div>
        `
            : ''
        }
      </section>

      <!-- Snapshot Stacked Area Chart + Manual Entry Form -->
      <section class="pane pf-panel">
        <div class="pane-head">
          <div class="head-left">
            <h2 class="pane-title">${escapeHtml(t('portfolio.historyTitle', undefined, '資產快照歷史走勢'))}</h2>
            <span class="pane-tag mono">${escapeHtml(
              state.mode === 'demo' ? t('portfolio.demoDataTag', undefined, '示範資料') : t('portfolio.taipeiDailyTag', undefined, '台北時間每日快照')
            )} · ${escapeHtml(t('portfolio.totalRecords', { count: sortedAsc.length }, `共 ${sortedAsc.length} 筆`))}</span>
          </div>
          ${renderChartToolbarHtml(
            `<button type="button" class="t-btn" id="pfToggleAddSnap">${escapeHtml(
              state.showAddSnapForm ? t('portfolio.collapseAddSnap', undefined, '收合補登') : t('portfolio.addSnapBtn', undefined, '+ 手動補登快照')
            )}</button>`
          )}
        </div>
        <div class="pf-history-body">
          ${
            state.showAddSnapForm
              ? `
            <form id="pfAddSnapForm" class="pf-add-snap-form">
              <label class="pf-field">
                <span>${escapeHtml(t('portfolio.snapDate', undefined, '快照日期'))}</span>
                <input type="date" id="pfSnapDate" class="pf-input mono" value="${escapeHtml(latestDate)}" required />
              </label>
              <label class="pf-field">
                <span>${escapeHtml(t('portfolio.stockValueInput', undefined, '股票市值 (TWD)'))}</span>
                <input type="number" id="pfSnapStock" class="pf-input mono" min="0" step="any" value="${
                  evaluation.complete && evaluation.totalStockTwd !== undefined ? Math.round(evaluation.totalStockTwd) : 0
                }" required />
              </label>
              <label class="pf-field">
                <span>${escapeHtml(t('portfolio.cashValueInput', undefined, '現金水位 (TWD)'))}</span>
                <input type="number" id="pfSnapCash" class="pf-input mono" min="0" step="any" value="${
                  evaluation.complete && evaluation.totalCashTwd !== undefined ? Math.round(evaluation.totalCashTwd) : 0
                }" required />
              </label>
              <label class="pf-field">
                <span>${escapeHtml(t('portfolio.costOptional', undefined, '投入成本 (選填)'))}</span>
                <input type="number" id="pfSnapCost" class="pf-input mono" min="0" step="any" value="${
                  evaluation.totalCostBasisTwd !== undefined ? Math.round(evaluation.totalCostBasisTwd) : ''
                }" placeholder="${escapeHtml(t('portfolio.optionalPlaceholder', undefined, '選填'))}" />
              </label>
              <label class="pf-field">
                <span>${escapeHtml(t('portfolio.noteOptional', undefined, '備註 (選填)'))}</span>
                <input type="text" id="pfSnapNote" class="pf-input" maxlength="240" placeholder="${escapeHtml(t('portfolio.notePlaceholder', undefined, '例如：手動補登'))}" />
              </label>
              <div class="pf-cash-submit">
                <button type="submit" class="t-btn primary">${escapeHtml(t('portfolio.writeSnapBtn', undefined, '寫入快照'))}</button>
              </div>
            </form>
          `
              : ''
          }
          ${
            rows.length === 0
              ? `<div class="pf-empty mono">${escapeHtml(t('portfolio.emptyHistory', undefined, '尚無每日資產紀錄。當持股報價與匯率完整時，系統將自動寫入今日快照。'))}</div>`
              : `
            <svg viewBox="0 0 ${width} ${height}" class="pf-history-svg" role="img" aria-label="${escapeHtml(t('portfolio.historySvgAria', undefined, '每日總資產與個股堆疊走勢圖'))}">
              ${[0, 0.5, 1]
                .map((frac) => {
                  const val = maxVal * frac;
                  const yy = y(val).toFixed(1);
                  const unitLbl = t('portfolio.tenThousandUnit', { val: fmtInt(val / 10000) }, `${fmtInt(val / 10000)}萬`);
                  return `
                    <line x1="${pad.left}" x2="${width - pad.right}" y1="${yy}" y2="${yy}" stroke="var(--grid-line)" stroke-dasharray="3 3" />
                    <text x="${pad.left - 8}" y="${Number(yy) + 4}" text-anchor="end" font-size="11" fill="var(--text-muted)" class="mono">${escapeHtml(unitLbl)}</text>
                  `;
                })
                .join('')}
              ${stacked.areas
                .map(
                  (a) =>
                    `<polygon points="${a.points}" fill="${a.color}" fill-opacity="0.54"><title>${escapeHtml(a.label)}</title></polygon>`
                )
                .join('')}
              ${
                rows.length > 1
                  ? `<polyline points="${line}" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linejoin="round" />`
                  : ''
              }
              ${
                scrubChartIdx >= 0
                  ? `<line x1="${x(scrubChartIdx).toFixed(1)}" x2="${x(scrubChartIdx).toFixed(1)}" y1="${pad.top}" y2="${height - pad.bottom}" stroke="var(--status-amber)" stroke-width="2" stroke-dasharray="4 2" />`
                  : ''
              }
              ${rows
                .map((row, i) => {
                  const cx = x(i).toFixed(1);
                  const cy = y(row.totalAssetsTwd).toFixed(1);
                  const isScrub = curSnap && row.date === curSnap.date;
                  const isLast = i === rows.length - 1;
                  const anchor = isLast ? 'end' : i === 0 ? 'start' : 'middle';
                  const showLabel = i === 0 || isLast || i % Math.max(1, Math.floor(rows.length / 6)) === 0;
                  const tip = `${row.date}：NT$ ${fmtInt(row.totalAssetsTwd)}`;
                  return `
                    ${
                      showDots || isScrub
                        ? `<circle cx="${cx}" cy="${cy}" r="${isScrub ? '5' : '3'}" fill="${isScrub ? 'var(--status-amber)' : 'var(--accent)'}"><title>${escapeHtml(tip)}</title></circle>`
                        : ''
                    }
                    ${
                      showLabel
                        ? `<text x="${cx}" y="${height - 6}" text-anchor="${anchor}" font-size="11" fill="var(--text-muted)" class="mono">${escapeHtml(
                            formatChartDateLabel(row.date, rows)
                          )}</text>`
                        : ''
                    }
                  `;
                })
                .join('')}
            </svg>
            <div class="pf-history-legend mono">
              ${stacked.legend
                .map(
                  (it) =>
                    `<span><i class="pf-dot" style="background:${it.color}"></i>${escapeHtml(it.label)}</span>`
                )
                .join('')}
            </div>
          `
          }
        </div>
      </section>

      <!-- Unified Annual Heatmap Matrix + Cross-Year Table -->
      <section class="pane pf-panel">
        <div class="pane-head">
          <div class="head-left">
            <h2 class="pane-title">${escapeHtml(t('portfolio.annualMatrixTitle', undefined, '跨年度月變化熱力矩陣 × 年度績效總表'))}</h2>
            <span class="pane-tag mono">${escapeHtml(t('portfolio.annualMatrixSub', undefined, '純總資產變化 · 點擊月份直接定位時光機'))}</span>
          </div>
          <span class="pane-ts mono">${escapeHtml(annualRows.length ? `${annualRows[0].year} – ${annualRows[annualRows.length - 1].year}` : t('common.noData', undefined, '無資料'))}</span>
        </div>
        <div class="pf-table-wrap">
          ${
            annualRows.length === 0
              ? `<div class="pf-empty mono">${escapeHtml(t('portfolio.noMonthlyData', undefined, '尚無跨月資料可彙總'))}</div>`
              : `
            <table class="pf-heatmap-table mono">
              <thead>
                <tr>
                  <th>${escapeHtml(t('portfolio.colYear', undefined, '年度'))}</th>
                  ${months.map((m) => `<th>${escapeHtml(t('portfolio.monthCell', { month: m }, `${m}月`))}</th>`).join('')}
                  <th class="num pf-hm-sep">${escapeHtml(t('portfolio.colBegin', undefined, '期初'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colEnd', undefined, '期末'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colAnnualChg', undefined, '年變化'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colCashRatio', undefined, '現金比'))}</th>
                </tr>
              </thead>
              <tbody>
                ${annualRows
                  .map(
                    (yRow) => `
                  <tr>
                    <td class="pf-hm-yr">${escapeHtml(yRow.year)}</td>
                    ${months
                      .map((m) => {
                        const cell = yRow.months[m];
                        if (!cell) return '<td class="pf-hm-empty">—</td>';
                        const isCur = curSnap && cell.date === curSnap.date;
                        const isPin = baseSnap && cell.date === baseSnap.date;
                        const cls = cell.pctChange >= 0 ? 'up' : 'down';
                        const alpha = Math.min(0.45, Math.max(0.12, Math.abs(cell.pctChange) / 15)).toFixed(2);
                        const cellTitle = t(
                          'portfolio.clickLocateSnap',
                          { date: cell.date, val: fmtInt(cell.totalAssetsTwd) },
                          `點擊定位時光機至 ${cell.date}（總資產 NT$ ${fmtInt(cell.totalAssetsTwd)}）`
                        );
                        return `
                          <td>
                            <button type="button" class="pf-heat-cell ${cls} ${isCur ? 'is-cur' : ''} ${isPin ? 'is-pin' : ''}"
                              data-pf-mdate="${escapeHtml(cell.date)}"
                              style="--hm-alpha:${alpha}"
                              title="${escapeHtml(cellTitle)}">
                              ${cell.pctChange > 0 ? '+' : ''}${cell.pctChange.toFixed(1)}%
                            </button>
                          </td>
                        `;
                      })
                      .join('')}
                    <td class="num pf-hm-sep">${escapeHtml(t('portfolio.tenThousandUnit', { val: fmtInt(yRow.baseAssetsTwd / 10000) }, `${fmtInt(yRow.baseAssetsTwd / 10000)}萬`))}</td>
                    <td class="num">${escapeHtml(t('portfolio.tenThousandUnit', { val: fmtInt(yRow.endAssetsTwd / 10000) }, `${fmtInt(yRow.endAssetsTwd / 10000)}萬`))}</td>
                    <td class="num ${signClass(yRow.netChangeTwd)}">${fmtSignedPct(yRow.netChangePct)}</td>
                    <td class="num">${yRow.endCashPct.toFixed(1)}%</td>
                  </tr>
                `
                  )
                  .join('')}
              </tbody>
            </table>
          `
          }
        </div>
      </section>

      <!-- Time-Machine Read-Only Preview Card -->
      ${
        curSnap
          ? `
        <section class="pane pf-panel">
          <div class="pane-head">
            <div class="head-left">
              <h2 class="pane-title">${escapeHtml(t('portfolio.tmPreviewTitle', { date: curSnap.date }, `時光機快照預覽：${curSnap.date}`))}</h2>
              <span class="pane-tag mono">${escapeHtml(t('portfolio.tmReadonlyNote', undefined, '唯讀檢視（不影響真實帳本）'))}</span>
            </div>
            <span class="pane-ts mono">${escapeHtml(curSnap.note || t('portfolio.autoSnapNote', undefined, '自動紀錄快照'))}</span>
          </div>
          <div class="pf-snap-preview">
            <div class="pf-snap-kpis">
              <div class="pf-kpi-card">
                <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.tmTotalAssets', undefined, '當時總資產'))}</div>
                <div class="pf-kpi-val mono">NT$ ${fmtInt(curSnap.totalAssetsTwd)}</div>
                <div class="pf-kpi-sub mono ${baseSnap ? signClass(curSnap.totalAssetsTwd - baseSnap.totalAssetsTwd) : ''}">
                  ${escapeHtml(
                    baseSnap
                      ? t(
                          'portfolio.tmVsBase',
                          {
                            date: baseSnap.date,
                            diff: fmtSignedTwd(curSnap.totalAssetsTwd - baseSnap.totalAssetsTwd),
                            pct: fmtSignedPct(
                              baseSnap.totalAssetsTwd > 0 ? ((curSnap.totalAssetsTwd - baseSnap.totalAssetsTwd) / baseSnap.totalAssetsTwd) * 100 : 0
                            ),
                          },
                          `較 ${baseSnap.date}：${fmtSignedTwd(curSnap.totalAssetsTwd - baseSnap.totalAssetsTwd)} (${fmtSignedPct(
                            baseSnap.totalAssetsTwd > 0 ? ((curSnap.totalAssetsTwd - baseSnap.totalAssetsTwd) / baseSnap.totalAssetsTwd) * 100 : 0
                          )})`
                        )
                      : t('portfolio.tmPeriodNet', undefined, '期別快照淨值')
                  )}
                </div>
              </div>
              <div class="pf-kpi-card">
                <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.tmStockCash', undefined, '股票 / 現金'))}</div>
                <div class="pf-kpi-val mono">${fmtInt(curStock)} / ${fmtInt(curCash)}</div>
                <div class="pf-kpi-sub mono">
                  ${escapeHtml(
                    baseSnap
                      ? t(
                          'portfolio.tmStockCashDiff',
                          { stock: fmtSignedTwd(curStock - baseStock), cash: fmtSignedTwd(curCash - baseCash) },
                          `股票 ${fmtSignedTwd(curStock - baseStock)} · 現金 ${fmtSignedTwd(curCash - baseCash)}`
                        )
                      : t(
                          'portfolio.tmCashRatio',
                          { pct: curSnap.totalAssetsTwd > 0 ? ((curCash / curSnap.totalAssetsTwd) * 100).toFixed(1) : '0.0' },
                          `現金佔比 ${curSnap.totalAssetsTwd > 0 ? ((curCash / curSnap.totalAssetsTwd) * 100).toFixed(1) : '0.0'}%`
                        )
                  )}
                </div>
              </div>
              <div class="pf-kpi-card">
                <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.tmInvestedCost', undefined, '當時投入成本'))}</div>
                <div class="pf-kpi-val mono">${escapeHtml(
                  curCost !== undefined ? `NT$ ${fmtInt(curCost)}` : t('portfolio.tmLegacyCostMissing', undefined, '舊快照未紀錄')
                )}</div>
                <div class="pf-kpi-sub mono">${escapeHtml(t('portfolio.tmLegacyCompat', undefined, '向下相容舊版快照'))}</div>
              </div>
              <div class="pf-kpi-card">
                <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.tmUnrealizedPl', undefined, '當時未實現損益'))}</div>
                <div class="pf-kpi-val mono ${curPl !== undefined ? signClass(curPl) : ''}">${
                  curPl !== undefined ? fmtSignedTwd(curPl) : '—'
                }</div>
                <div class="pf-kpi-sub mono">${escapeHtml(
                  curPl !== undefined && curCost > 0
                    ? fmtSignedPct((curPl / curCost) * 100)
                    : t('portfolio.tmContainsDetail', undefined, '含當期快照明細')
                )}</div>
              </div>
            </div>

            <div class="pf-snap-body">
              <div class="pf-pies-row">
                <div class="pf-pie-box">
                  <div class="pf-pie-title mono">${escapeHtml(t('portfolio.targetAlloc', undefined, '目標配置'))}</div>
                  <div class="pf-pie" style="width:120px;height:120px;background:${buildPieGradient(
                    targetSlices,
                    targetSlices.reduce((s, x) => s + x.pct, 0)
                  )}"></div>
                </div>
                <div class="pf-pie-box">
                  <div class="pf-pie-title mono">${escapeHtml(t('portfolio.tmDateAlloc', { date: curSnap.date }, `${curSnap.date} 配置`))}</div>
                  <div class="pf-pie" style="width:120px;height:120px;background:${buildPieGradient(
                    snapSlices,
                    snapSlices.reduce((s, x) => s + x.pct, 0)
                  )}"></div>
                </div>
              </div>

              <div class="pf-table-wrap">
                <table class="term-table mono pf-table">
                  <thead>
                    <tr>
                      <th>${escapeHtml(t('portfolio.colAssetItem', undefined, '資產項目'))}</th>
                      <th class="num">${escapeHtml(t('portfolio.colSnapshotValue', undefined, '當時市值 (TWD)'))}</th>
                      ${baseSnap ? `<th class="num">${escapeHtml(t('portfolio.colDiffVsBase', { date: baseSnap.date }, `較 ${baseSnap.date} 增減`))}</th>` : ''}
                      <th class="num">${escapeHtml(t('portfolio.colSnapshotWeight', undefined, '當時佔比'))}</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${(curSnap.allocations || [])
                      .map((item) => {
                        const baseItem = baseSnap
                          ? (baseSnap.allocations || []).find((b) => b.key === item.key)
                          : null;
                        const dV = baseSnap ? item.valueTwd - (baseItem ? baseItem.valueTwd : 0) : 0;
                        const dW = baseSnap ? item.weightPct - (baseItem ? baseItem.weightPct : 0) : 0;
                        return `
                          <tr>
                            <td><span class="pf-comp-name"><i class="pf-dot" style="background:${colorOf(item.key)}"></i>${escapeHtml(
                              item.label
                            )}</span></td>
                            <td class="num">NT$ ${fmtInt(item.valueTwd)}</td>
                            ${
                              baseSnap
                                ? `<td class="num ${signClass(dV)}">${fmtSignedTwd(dV)} (${dW >= 0 ? '+' : ''}${dW.toFixed(1)}%)</td>`
                                : ''
                            }
                            <td class="num">${item.weightPct.toFixed(1)}%</td>
                          </tr>
                        `;
                      })
                      .join('')}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </section>
      `
          : ''
      }

      <!-- Paginated Snapshot Management Table -->
      <section class="pane pf-panel">
        <div class="pane-head">
          <div class="head-left">
            <h2 class="pane-title">${escapeHtml(t('portfolio.snapMgmtTitle', undefined, '快照紀錄管理'))}</h2>
            <span class="pane-tag mono">${escapeHtml(t('portfolio.totalRecords', { count: sortedAsc.length }, `共 ${sortedAsc.length} 筆`))}</span>
          </div>
          <div class="pf-history-pager mono">
            <label>${escapeHtml(t('portfolio.perPage', undefined, '每頁'))}
              <select id="pfHistoryPageSize" class="pf-select mono">
                ${[5, 10, 20, 30, 50]
                  .map(
                    (c) =>
                      `<option value="${c}" ${pageSize === c ? 'selected' : ''}>${escapeHtml(t('portfolio.recordsUnit', { count: c }, `${c} 筆`))}</option>`
                  )
                  .join('')}
              </select>
            </label>
            <button type="button" class="t-btn" id="pfHistPrev" ${activePage === 0 ? 'disabled' : ''}>${escapeHtml(t('portfolio.prevPage', undefined, '上一頁'))}</button>
            <span>${escapeHtml(t('portfolio.pageIndicator', { page: activePage + 1, pages }, `第 ${activePage + 1} / ${pages} 頁`))}</span>
            <button type="button" class="t-btn" id="pfHistNext" ${activePage >= pages - 1 ? 'disabled' : ''}>${escapeHtml(t('portfolio.nextPage', undefined, '下一頁'))}</button>
          </div>
        </div>
        <div class="pf-table-wrap">
          ${
            visibleRows.length === 0
              ? `<div class="pf-empty mono">${escapeHtml(t('portfolio.noSnapRecords', undefined, '尚無快照紀錄'))}</div>`
              : `
            <table class="term-table mono pf-table">
              <thead>
                <tr>
                  <th>${escapeHtml(t('portfolio.colDate', undefined, '日期'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.totalAssetsTwd', undefined, '總資產 (TWD)'))}</th>
                  <th>${escapeHtml(t('portfolio.colDist', undefined, '資產分佈'))}</th>
                  <th>${escapeHtml(t('portfolio.colNote', undefined, '備註'))}</th>
                  <th>${escapeHtml(t('portfolio.colActions', undefined, '操作'))}</th>
                </tr>
              </thead>
              <tbody>
                ${visibleRows
                  .map(
                    (row) => `
                  <tr class="${curSnap && row.date === curSnap.date ? 'pf-row-active' : ''}">
                    <td>${escapeHtml(row.date)}</td>
                    <td class="num">NT$ ${fmtInt(row.totalAssetsTwd)}</td>
                    <td>
                      <div class="pf-stack-track pf-stack-inline">
                        ${(row.allocations || [])
                          .filter((it) => it.weightPct > 0)
                          .map(
                            (it) =>
                              `<span style="width:${it.weightPct.toFixed(2)}%;background:${colorOf(
                                it.key
                              )}" title="${escapeHtml(it.label)} ${it.weightPct.toFixed(1)}%"></span>`
                          )
                          .join('')}
                      </div>
                    </td>
                    <td>${escapeHtml(row.note || '—')}</td>
                    <td>
                      <div class="pf-row-actions">
                        <button type="button" class="t-btn" data-pf-jump="${escapeHtml(row.date)}">${escapeHtml(t('portfolio.locateTm', undefined, '定位時光機'))}</button>
                        <button type="button" class="t-btn" data-pf-pin="${escapeHtml(row.date)}">${escapeHtml(t('portfolio.setBaseA', undefined, '設為基準 A'))}</button>
                        <button type="button" class="t-btn pf-del-btn" data-pf-del-snap="${escapeHtml(row.date)}" ${
                          state.mode === 'demo' ? 'disabled' : ''
                        }>${escapeHtml(t('common.delete', undefined, '刪除'))}</button>
                      </div>
                    </td>
                  </tr>
                `
                  )
                  .join('')}
              </tbody>
            </table>
          `
          }
        </div>
      </section>
    `;
  }

  function render() {
    const container = state.container;
    if (!container) return;
    const eng = E();
    const { portfolio, snapshot, history, settings } = activeData();
    const evaluation = eng.evaluatePortfolio(portfolio, snapshot);
    const today = eng.taipeiDate();

    const totalStockTarget = (portfolio.holdings || []).reduce((s, h) => s + (Number(h.targetWeightPct) || 0), 0);
    const cashTarget = Number(portfolio.targetCashWeightPct) || 0;
    const unallocatedTarget = Math.max(0, 100 - totalStockTarget - cashTarget);

    const editingHolding = state.editingKey
      ? (portfolio.holdings || []).find((h) => eng.quoteKey(h.market, h.symbol) === state.editingKey) || null
      : null;

    const manualHolding = state.manualModalKey
      ? (portfolio.holdings || []).find((h) => eng.quoteKey(h.market, h.symbol) === state.manualModalKey) || null
      : null;

    const fxRates = snapshot && snapshot.fx ? snapshot.fx.rates : null;
    const fxAsOf = snapshot && snapshot.fx ? snapshot.fx.asOf : '';
    const fxSource = snapshot && snapshot.fx ? snapshot.fx.source : '';
    const fetchErrors = (snapshot && Array.isArray(snapshot.errors) ? snapshot.errors : []).filter(Boolean);

    const actualStockPct =
      evaluation.complete && evaluation.totalAssetsTwd > 0 && evaluation.totalStockTwd !== undefined
        ? (evaluation.totalStockTwd / evaluation.totalAssetsTwd) * 100
        : undefined;
    const actualCashPct =
      evaluation.complete && evaluation.totalAssetsTwd > 0 && evaluation.totalCashTwd !== undefined
        ? (evaluation.totalCashTwd / evaluation.totalAssetsTwd) * 100
        : undefined;
    const totalPlPct =
      evaluation.complete && evaluation.totalCostBasisTwd > 0 && evaluation.totalUnrealizedPlTwd !== undefined
        ? (evaluation.totalUnrealizedPlTwd / evaluation.totalCostBasisTwd) * 100
        : undefined;

    const isDemo = state.mode === 'demo';
    const statusText = activeStatusMessage();
    const incompleteLbl = t('portfolio.incomplete', undefined, '不完整');
    const actualStockStr = actualStockPct !== undefined ? actualStockPct.toFixed(1) + '%' : '—';
    const actualCashStr = actualCashPct !== undefined ? actualCashPct.toFixed(1) + '%' : '—';
    const idleFormHint = `${t('portfolio.scanningAuto', undefined, '台股上市櫃 / 美股')} · ${t('portfolio.marketJpOpt', undefined, 'JP (日股)')}`;

    container.innerHTML = `
      <div class="pf-shell">
        <header class="pf-header">
          <div class="pf-title-group">
            <h1 class="pf-title">${escapeHtml(t('portfolio.dashboardTitle', undefined, '獨立記帳 · 投資組合資產儀表板'))}</h1>
            <span class="pf-mode-pill mono ${isDemo ? 'demo' : 'local'}">
              ${escapeHtml(
                isDemo
                  ? t('portfolio.demoBadge', undefined, '示範模式（不寫入真實帳本）')
                  : t('portfolio.ledgerBadge', undefined, '獨立帳本 (portfolio_ledger.json)')
              )}
            </span>
            ${
              statusText
                ? `<span class="pf-status-msg mono ${state.statusKind}">${escapeHtml(statusText)}</span>`
                : ''
            }
          </div>
          <div class="pf-actions">
            <button type="button" class="t-btn" id="pfBtnRefresh" ${isDemo || state.refreshing ? 'disabled' : ''}>
              ${escapeHtml(
                state.refreshing
                  ? t('portfolio.refreshing', undefined, '更新中…')
                  : t('portfolio.refreshQuotes', undefined, '更新市場行情')
              )}
            </button>
            <button type="button" class="t-btn ${isDemo ? 'active' : ''}" id="pfBtnToggleDemo">
              ${escapeHtml(
                isDemo
                  ? t('portfolio.switchToReal', undefined, '切回真實帳本')
                  : t('portfolio.switchToDemo', undefined, '切換示範模式')
              )}
            </button>
            <button type="button" class="t-btn" id="pfBtnExport">${escapeHtml(t('portfolio.exportJson', undefined, '匯出 JSON'))}</button>
            <button type="button" class="t-btn" id="pfBtnImport" ${isDemo ? 'disabled' : ''}>${escapeHtml(t('portfolio.importJson', undefined, '匯入 JSON'))}</button>
            <input type="file" id="pfImportFileInput" accept="application/json,.json" hidden />
            <button type="button" class="t-btn primary" id="pfBtnReturn">${escapeHtml(t('portfolio.returnToChart', undefined, '返回看盤'))}</button>
          </div>
        </header>

        <nav class="pf-tabs mono" aria-label="${escapeHtml(t('portfolio.tabsAria', undefined, '記帳視圖切換'))}">
          <button type="button" class="pf-tab-btn ${state.activeTab === 'overview' ? 'active' : ''}" data-pf-tab="overview">
            ${escapeHtml(t('portfolio.overviewTab', undefined, '總覽 Overview'))}
          </button>
          <button type="button" class="pf-tab-btn ${state.activeTab === 'snapshots' ? 'active' : ''}" data-pf-tab="snapshots">
            ${escapeHtml(t('portfolio.snapshotsTab', undefined, '快照與年度 Snapshots · 時光機'))}
          </button>
        </nav>

        ${
          !evaluation.complete || fetchErrors.length
            ? `
          <div class="pf-banner mono ${!evaluation.complete ? 'warn' : 'info'}" role="alert">
            ${
              !evaluation.complete
                ? `<div><strong>${escapeHtml(t('portfolio.incompleteBannerTitle', undefined, '估值不完整（已隱藏總資產與目標差額，不會以 0 或成本替代）：'))}</strong>${evaluation.missing
                    .map((m) => escapeHtml(m.message))
                    .join('、')}</div>`
                : ''
            }
            ${
              fetchErrors.length
                ? `<div><strong>${escapeHtml(t('portfolio.quoteNoticeTitle', undefined, '行情提醒：'))}</strong>${fetchErrors
                    .map((e) => escapeHtml(e.message || e.symbol || ''))
                    .join('；')}</div>`
                : ''
            }
          </div>
        `
            : ''
        }

        ${
          state.activeTab === 'snapshots'
            ? renderSnapshotsTabHtml(portfolio, history, evaluation)
            : `
        <!-- KPI SUMMARY -->
        <section class="pf-kpi-grid">
          <div class="pf-kpi-card">
            <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.totalAssetsTwd', undefined, '總資產 (TWD)'))}</div>
            <div class="pf-kpi-val mono">${escapeHtml(evaluation.complete ? `NT$ ${fmtInt(evaluation.totalAssetsTwd)}` : incompleteLbl)}</div>
            <div class="pf-kpi-sub mono">${escapeHtml(t('portfolio.twdBasis', undefined, '計價基準：TWD'))}</div>
          </div>
          <div class="pf-kpi-card">
            <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.stockValueTwd', undefined, '股票市值 (TWD)'))}</div>
            <div class="pf-kpi-val mono">${escapeHtml(evaluation.complete ? `NT$ ${fmtInt(evaluation.totalStockTwd)}` : incompleteLbl)}</div>
            <div class="pf-kpi-sub mono">${escapeHtml(
              t('portfolio.ratioTargetSub', { actual: actualStockStr, target: totalStockTarget.toFixed(1) }, `佔比 ${actualStockStr} / 目標 ${totalStockTarget.toFixed(1)}%`)
            )}</div>
          </div>
          <div class="pf-kpi-card">
            <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.cashTotalTwd', undefined, '現金總額 (TWD)'))}</div>
            <div class="pf-kpi-val mono">${escapeHtml(evaluation.complete ? `NT$ ${fmtInt(evaluation.totalCashTwd)}` : incompleteLbl)}</div>
            <div class="pf-kpi-sub mono">${escapeHtml(
              t('portfolio.ratioTargetSub', { actual: actualCashStr, target: cashTarget.toFixed(1) }, `佔比 ${actualCashStr} / 目標 ${cashTarget.toFixed(1)}%`)
            )}</div>
          </div>
          <div class="pf-kpi-card">
            <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.costBasisTwd', undefined, '總投入成本 (TWD)'))}</div>
            <div class="pf-kpi-val mono">${escapeHtml(
              evaluation.totalCostBasisTwd !== undefined ? `NT$ ${fmtInt(evaluation.totalCostBasisTwd)}` : incompleteLbl
            )}</div>
            <div class="pf-kpi-sub mono">${escapeHtml(t('portfolio.fxConvertedSub', undefined, '依目前匯率換算'))}</div>
          </div>
          <div class="pf-kpi-card">
            <div class="pf-kpi-lbl">${escapeHtml(t('portfolio.unrealizedPricePl', undefined, '未實現價格損益'))}</div>
            <div class="pf-kpi-val mono ${evaluation.complete ? signClass(evaluation.totalUnrealizedPlTwd) : ''}">
              ${escapeHtml(
                evaluation.complete
                  ? `${fmtSignedTwd(evaluation.totalUnrealizedPlTwd)} (${fmtSignedPct(totalPlPct)})`
                  : incompleteLbl
              )}
            </div>
            <div class="pf-kpi-sub mono">${escapeHtml(t('portfolio.pricePlSub', undefined, '價格損益（現時匯率換算，不含歷史匯兌）'))}</div>
          </div>
        </section>

        <!-- FX & CASH BAR -->
        <section class="pane pf-panel">
          <div class="pane-head">
            <div class="head-left">
              <h2 class="pane-title">${escapeHtml(t('portfolio.cashSectionTitle', undefined, '現金餘額與匯率基準'))}</h2>
              <span class="pane-tag mono">
                USD/TWD ${fxRates && fxRates.USD ? fxRates.USD.toFixed(3) : '—'} · JPY/TWD ${
                  fxRates && fxRates.JPY ? fxRates.JPY.toFixed(4) : '—'
                }
                ${fxSource ? `(${escapeHtml(translateSource(fxSource))} ${escapeHtml(fxAsOf || '')})` : ''}
              </span>
            </div>
            <span class="pane-ts mono">${escapeHtml(
              t('portfolio.unallocatedPct', { pct: unallocatedTarget.toFixed(1) }, `未配置目標比例：${unallocatedTarget.toFixed(1)}%`)
            )}</span>
          </div>
          <form class="pf-cash-form" id="pfCashForm">
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.twdCash', undefined, 'TWD 現金'))}</span>
              <input type="number" id="pfCashTwd" class="pf-input mono" min="0" step="any" value="${portfolio.cash.TWD}" ${isDemo ? 'disabled' : ''} />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.usdCash', undefined, 'USD 現金'))}</span>
              <input type="number" id="pfCashUsd" class="pf-input mono" min="0" step="any" value="${portfolio.cash.USD}" ${isDemo ? 'disabled' : ''} />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.jpyCash', undefined, 'JPY 現金'))}</span>
              <input type="number" id="pfCashJpy" class="pf-input mono" min="0" step="any" value="${portfolio.cash.JPY}" ${isDemo ? 'disabled' : ''} />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.cashTargetPct', undefined, '現金目標比例 (%)'))}</span>
              <input type="number" id="pfCashTargetPct" class="pf-input mono" min="0" max="100" step="0.1" value="${cashTarget}" ${isDemo ? 'disabled' : ''} />
            </label>
            <div class="pf-cash-submit">
              <button type="submit" class="t-btn primary" ${isDemo ? 'disabled' : ''}>${escapeHtml(t('portfolio.saveCash', undefined, '儲存現金設定'))}</button>
            </div>
          </form>
        </section>

        <!-- HOLDINGS FORM + TABLE -->
        <section class="pane pf-panel">
          <div class="pane-head">
            <div class="head-left">
              <h2 class="pane-title">${escapeHtml(t('portfolio.holdingsSectionTitle', undefined, '持股明細與再平衡試算'))}</h2>
              <span class="pane-tag mono">${escapeHtml(t('portfolio.holdingCount', { count: (portfolio.holdings || []).length }, `${(portfolio.holdings || []).length} 檔標的`))}</span>
            </div>
            <span class="pane-ts mono" id="pfFormHint">${escapeHtml(
              editingHolding
                ? t('portfolio.editingHint', { market: editingHolding.market, symbol: editingHolding.symbol }, `編輯中：${editingHolding.market}:${editingHolding.symbol}`)
                : idleFormHint
            )}</span>
          </div>

          <form class="pf-holding-form" id="pfHoldingForm">
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.market', undefined, '市場'))}</span>
              <select id="pfHoldMarket" class="pf-select mono" ${isDemo || editingHolding ? 'disabled' : ''}>
                ${
                  editingHolding
                    ? eng.MARKETS.map(
                        (m) => `<option value="${m}" ${editingHolding.market === m ? 'selected' : ''}>${m}</option>`
                      ).join('')
                    : `<option value="AUTO" selected>${escapeHtml(t('portfolio.marketAuto', undefined, '自動 (台/美)'))}</option>
                       <option value="TW">${escapeHtml(t('portfolio.marketTwOpt', undefined, 'TW (上市)'))}</option>
                       <option value="TWO">${escapeHtml(t('portfolio.marketTwoOpt', undefined, 'TWO (上櫃)'))}</option>
                       <option value="US">${escapeHtml(t('portfolio.marketUsOpt', undefined, 'US (美股)'))}</option>
                       <option value="JP">${escapeHtml(t('portfolio.marketJpOpt', undefined, 'JP (日股)'))}</option>`
                }
              </select>
            </label>
            <label class="pf-field pf-sym-field">
              <span>${escapeHtml(t('portfolio.codeLabel', undefined, '代碼'))}</span>
              <div class="pf-sym-search-wrap" id="pfSymSearchWrap">
                <input type="text" id="pfHoldSymbol" class="pf-input mono" autocomplete="off" placeholder="${escapeHtml(t('portfolio.symbolInputPlaceholder', undefined, '輸入代碼或搜尋'))}" value="${
                  editingHolding ? escapeHtml(editingHolding.symbol) : ''
                }" ${isDemo || editingHolding ? 'disabled' : ''} required />
                <div class="symbol-dropdown pf-sym-dropdown" id="pfSymDropdown" hidden></div>
              </div>
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.nameOptional', undefined, '名稱 (選填)'))}</span>
              <input type="text" id="pfHoldName" class="pf-input" placeholder="${escapeHtml(t('portfolio.nameOptionalPlaceholder', undefined, '選填，留空可不填'))}" value="${
                editingHolding ? escapeHtml(editingHolding.name || '') : ''
              }" ${isDemo ? 'disabled' : ''} />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.avgCost', undefined, '平均成本'))}</span>
              <input type="number" id="pfHoldCost" class="pf-input mono" min="0" step="any" value="${
                editingHolding ? editingHolding.averageCost : ''
              }" placeholder="0" ${isDemo ? 'disabled' : ''} required />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.heldShares', undefined, '持有股數'))}</span>
              <input type="number" id="pfHoldQty" class="pf-input mono" min="0" step="any" value="${
                editingHolding ? editingHolding.quantity : ''
              }" placeholder="0" ${isDemo ? 'disabled' : ''} required />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.targetPct', undefined, '目標比例 (%)'))}</span>
              <input type="number" id="pfHoldTargetPct" class="pf-input mono" min="0" max="100" step="0.1" value="${
                editingHolding ? editingHolding.targetWeightPct : ''
              }" placeholder="0" ${isDemo ? 'disabled' : ''} required />
            </label>
            <label class="pf-field">
              <span>${escapeHtml(t('portfolio.longTargetOptional', undefined, '長期目標價 (選填)'))}</span>
              <input type="number" id="pfHoldTargetPrice" class="pf-input mono" min="0" step="any" value="${
                editingHolding && editingHolding.longTermTargetPrice ? editingHolding.longTermTargetPrice : ''
              }" placeholder="—" ${isDemo ? 'disabled' : ''} />
            </label>
            <div class="pf-holding-btns">
              <button type="submit" class="t-btn primary" ${isDemo ? 'disabled' : ''}>
                ${escapeHtml(
                  editingHolding
                    ? t('portfolio.updateHolding', undefined, '更新持股')
                    : t('portfolio.addHoldingBtn', undefined, '新增持股')
                )}
              </button>
              ${
                editingHolding
                  ? `<button type="button" class="t-btn" id="pfBtnCancelEdit">${escapeHtml(t('portfolio.cancel', undefined, '取消'))}</button>`
                  : ''
              }
            </div>
          </form>

          <div class="pf-table-wrap">
            <table class="term-table mono pf-table">
              <thead>
                <tr>
                  <th>${escapeHtml(t('portfolio.symbol', undefined, '標的'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colSharesCost', undefined, '股數 / 均價'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colPriceSource', undefined, '現價 / 來源'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colMarketValue', undefined, '市值 (TWD)'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colWeightTarget', undefined, '現佔比 / 目標'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colGapRebalance', undefined, '目標差額 / 再平衡'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colPricePl', undefined, '價格損益'))}</th>
                  <th class="num">${escapeHtml(t('portfolio.colLongTarget', undefined, '長期目標價'))}</th>
                  <th>${escapeHtml(t('portfolio.colActions', undefined, '操作'))}</th>
                </tr>
              </thead>
              <tbody>
                ${
                  evaluation.holdings.length === 0
                    ? `<tr><td colspan="9" class="pf-empty-cell">${escapeHtml(t('portfolio.emptyTable', undefined, '尚無持股，請於上方表單新增或切換示範模式查看範例'))}</td></tr>`
                    : evaluation.holdings
                        .map((row) => {
                          const h = row.instrument;
                          const key = eng.quoteKey(h.market, h.symbol);
                          const q = row.quote;
                          const stale = q ? eng.isQuoteStale(q.asOf, today) : false;
                          const minSh = settings.marketMinimumShares[h.market] || 1;
                          const trade = eng.recommendWholeShareTrade(row.differenceNative, q && q.price, minSh);
                          const gapCur = eng.targetPriceGapPct(q && q.price, h.longTermTargetPrice);
                          const gapCost = eng.targetPriceGapFromCostPct(h.averageCost, h.longTermTargetPrice);
                          const yahooSym = eng.toYahooSymbol(h.market, h.symbol);

                          let tradeHtml = '—';
                          if (trade) {
                            if (trade.side === 'none' || trade.shares === 0) {
                              tradeHtml = `<span class="neu">${escapeHtml(t('portfolio.flat', undefined, '持平'))}</span>`;
                            } else if (trade.side === 'buy') {
                              tradeHtml = `<span class="up">${escapeHtml(t('portfolio.buyShares', { shares: fmtInt(trade.shares) }, `買進 ${fmtInt(trade.shares)} 股`))}</span>`;
                            } else {
                              tradeHtml = `<span class="down">${escapeHtml(t('portfolio.sellShares', { shares: fmtInt(trade.shares) }, `賣出 ${fmtInt(trade.shares)} 股`))}</span>`;
                            }
                          }

                          return `
                            <tr>
                              <td>
                                <div class="pf-sym-cell">
                                  <span class="pf-mkt-badge">${escapeHtml(h.market)}</span>
                                  <button type="button" class="pf-sym-link mono" data-open-sym="${escapeHtml(yahooSym)}" title="${escapeHtml(t('portfolio.openInTerminalTitle', { symbol: yahooSym }, `在主終端開啟 ${yahooSym}`))}">${escapeHtml(h.symbol)}</button>
                                </div>
                                ${h.name ? `<div class="pf-sym-name">${escapeHtml(h.name)}</div>` : ''}
                              </td>
                              <td class="num">
                                <div>${escapeHtml(t('portfolio.sharesUnit', { qty: fmtNum(h.quantity, 4) }, `${fmtNum(h.quantity, 4)} 股`))}</div>
                                <div class="pf-sub">${escapeHtml(row.currency)} ${fmtPrice(h.averageCost, row.currency)}</div>
                              </td>
                              <td class="num">
                                <div>${q ? `${escapeHtml(row.currency)} ${fmtPrice(q.price, row.currency)}` : `<span class="pf-missing">${escapeHtml(t('portfolio.missingPrice', undefined, '缺價'))}</span>`}</div>
                                ${
                                  q
                                    ? `<div class="pf-sub ${stale ? 'stale' : ''}">${escapeHtml(translateSource(q.source))} · ${escapeHtml(q.asOf)}${stale ? ` ${escapeHtml(t('portfolio.staleTag', undefined, '(過期)'))}` : ''}</div>`
                                    : ''
                                }
                              </td>
                              <td class="num">
                                ${row.currentValueTwd !== undefined ? `NT$ ${fmtInt(row.currentValueTwd)}` : '—'}
                              </td>
                              <td class="num">
                                <div>${row.currentWeightPct !== undefined ? row.currentWeightPct.toFixed(1) + '%' : '—'}</div>
                                <div class="pf-sub">${escapeHtml(t('portfolio.targetPrefix', { pct: h.targetWeightPct.toFixed(1) }, `目標 ${h.targetWeightPct.toFixed(1)}%`))}</div>
                              </td>
                              <td class="num">
                                <div>${row.differenceTwd !== undefined ? fmtSignedTwd(row.differenceTwd) : '—'}</div>
                                <div class="pf-sub">${tradeHtml}</div>
                              </td>
                              <td class="num ${signClass(row.unrealizedPlTwd)}">
                                <div>${row.unrealizedPlTwd !== undefined ? fmtSignedTwd(row.unrealizedPlTwd) : '—'}</div>
                                <div class="pf-sub">${row.unrealizedPlPct !== undefined ? fmtSignedPct(row.unrealizedPlPct) : '—'}</div>
                              </td>
                              <td class="num">
                                ${
                                  h.longTermTargetPrice
                                    ? `<div>${escapeHtml(row.currency)} ${fmtPrice(h.longTermTargetPrice, row.currency)}</div>
                                       <div class="pf-sub">${escapeHtml(
                                         t(
                                           'portfolio.gapCurCost',
                                           {
                                             cur: gapCur !== null ? fmtSignedPct(gapCur) : '—',
                                             cost: gapCost !== null ? fmtSignedPct(gapCost) : '—',
                                           },
                                           `距現價 ${gapCur !== null ? fmtSignedPct(gapCur) : '—'} / 成本 ${gapCost !== null ? fmtSignedPct(gapCost) : '—'}`
                                         )
                                       )}</div>`
                                    : '—'
                                }
                              </td>
                              <td>
                                <div class="pf-row-actions">
                                  <button type="button" class="t-btn" data-edit-key="${escapeHtml(key)}" ${isDemo ? 'disabled' : ''}>${escapeHtml(t('common.edit', undefined, '編輯'))}</button>
                                  <button type="button" class="t-btn" data-manual-key="${escapeHtml(key)}" ${isDemo ? 'disabled' : ''}>${escapeHtml(t('portfolio.manualPriceBtn', undefined, '手動價'))}</button>
                                  <button type="button" class="t-btn pf-del-btn" data-del-key="${escapeHtml(key)}" ${isDemo ? 'disabled' : ''}>${escapeHtml(t('common.delete', undefined, '刪除'))}</button>
                                </div>
                              </td>
                            </tr>
                          `;
                        })
                        .join('')
                }
              </tbody>
            </table>
          </div>
        </section>

        ${renderAllocationPreviewHtml(evaluation, settings)}
        `
        }

        ${
          manualHolding
            ? `
          <div class="shutdown-modal-backdrop" id="pfManualModal" role="dialog" aria-modal="true" aria-label="${escapeHtml(t('portfolio.manualModalAria', undefined, '設定手動市價'))}">
            <div class="shutdown-modal">
              <header class="shutdown-modal-head">
                <span class="shutdown-modal-title">${escapeHtml(
                  t('portfolio.manualModalTitle', { market: manualHolding.market, symbol: manualHolding.symbol }, `手動市價覆寫 · ${manualHolding.market}:${manualHolding.symbol}`)
                )}</span>
                <button type="button" class="shutdown-modal-close" id="pfManualClose">&times;</button>
              </header>
              <form id="pfManualForm" class="shutdown-modal-body">
                <label class="pf-field">
                  <span>${escapeHtml(
                    t('portfolio.priceCurrency', { currency: eng.MARKET_CURRENCY_MAP[manualHolding.market] }, `價格 (${eng.MARKET_CURRENCY_MAP[manualHolding.market]})`)
                  )}</span>
                  <input type="number" id="pfManualPrice" class="pf-input mono" min="0" step="any" value="${
                    manualHolding.manualPriceOverride ? manualHolding.manualPriceOverride.price : ''
                  }" required />
                </label>
                <label class="pf-field" style="margin-top:8px;">
                  <span>${escapeHtml(t('portfolio.quoteDateFmt', undefined, '報價日期 (YYYY-MM-DD)'))}</span>
                  <input type="date" id="pfManualDate" class="pf-input mono" value="${
                    manualHolding.manualPriceOverride ? manualHolding.manualPriceOverride.asOf : today
                  }" required />
                </label>
                <footer class="shutdown-modal-foot" style="margin-top:14px;padding:0;border:none;background:transparent;">
                  ${
                    manualHolding.manualPriceOverride
                      ? `<button type="button" class="sb-btn danger" id="pfManualClear">${escapeHtml(t('portfolio.clearOverride', undefined, '清除覆寫'))}</button>`
                      : ''
                  }
                  <button type="button" class="sb-btn" id="pfManualCancel">${escapeHtml(t('portfolio.cancel', undefined, '取消'))}</button>
                  <button type="submit" class="sb-btn primary">${escapeHtml(t('portfolio.applyManualPrice', undefined, '套用手動價'))}</button>
                </footer>
              </form>
            </div>
          </div>
        `
            : ''
        }
      </div>
    `;

    bindEvents();
  }

  function bindEvents() {
    const c = state.container;
    if (!c) return;
    const eng = E();

    const byId = (id) => c.querySelector(`#${id}`);

    byId('pfBtnReturn')?.addEventListener('click', () => {
      if (typeof state.onReturnToTerminal === 'function') state.onReturnToTerminal();
    });

    byId('pfBtnToggleDemo')?.addEventListener('click', () => {
      state.mode = state.mode === 'demo' ? 'local' : 'demo';
      state.editingKey = null;
      state.manualModalKey = null;
      state.historyPage = 0;
      if (state.mode === 'demo') {
        setStatusKey('portfolio.switchedToDemo', null, '已切換至示範模式（不影響真實帳本）', '');
      } else {
        setStatusKey('portfolio.switchedToReal', null, '已切回獨立真實帳本', '');
      }
      render();
    });

    byId('pfBtnRefresh')?.addEventListener('click', () => {
      void refreshMarketQuotes();
    });

    byId('pfBtnExport')?.addEventListener('click', () => {
      const payload =
        state.mode === 'demo'
          ? { exportedAt: new Date().toISOString(), mode: 'demo', ...activeData() }
          : { exportedAt: new Date().toISOString(), mode: 'local', ...state.ledger };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `portfolio-ledger-${eng.taipeiDate()}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setStatusKey('portfolio.exportedJson', null, '已匯出 JSON 備份', 'ok');
      render();
    });

    const importInput = byId('pfImportFileInput');
    byId('pfBtnImport')?.addEventListener('click', () => {
      importInput?.click();
    });
    importInput?.addEventListener('change', async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const candidate = parsed.portfolio ? parsed : { portfolio: parsed };
        const errs = eng.validatePortfolioDocument(candidate.portfolio);
        if (errs.length) {
          setStatusKey('portfolio.importFailed', { msg: errs[0] }, `匯入失敗：${errs[0]}`, 'err');
          render();
          return;
        }
        state.ledger = normalizeLedger(candidate);
        await persistLedger();
        setStatusKey('portfolio.importedJson', null, '已匯入 JSON 並儲存帳本', 'ok');
      } catch (err) {
        setStatusKey('portfolio.importInvalidJson', { msg: err.message }, `匯入 JSON 格式錯誤：${err.message}`, 'err');
      } finally {
        ev.target.value = '';
        render();
      }
    });

    byId('pfCashForm')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (state.mode !== 'local') return;
      const twd = Number(byId('pfCashTwd').value);
      const usd = Number(byId('pfCashUsd').value);
      const jpy = Number(byId('pfCashJpy').value);
      const targetCashWeightPct = Number(byId('pfCashTargetPct').value);
      const nextPortfolio = {
        ...state.ledger.portfolio,
        cash: { TWD: twd, USD: usd, JPY: jpy },
        targetCashWeightPct,
      };
      const errs = eng.validatePortfolioDocument(nextPortfolio);
      if (errs.length) {
        setStatus(errs[0], 'err');
        render();
        return;
      }
      state.ledger.portfolio = nextPortfolio;
      await persistLedger();
    });

    byId('pfHoldingForm')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (state.mode !== 'local') return;
      let market = byId('pfHoldMarket').value;
      let rawSymbol = foldHalfWidthUpper(byId('pfHoldSymbol').value);
      let symbol = rawSymbol;
      let name = byId('pfHoldName').value.trim();

      if (!state.editingKey) {
        const needResolve = market === 'AUTO' || !name;
        if (needResolve) {
          const resolved = await resolveHoldingInput(rawSymbol, market);
          if (resolved) {
            market = resolved.market;
            symbol = resolved.symbol;
            if (!name) name = resolved.name;
          } else if (market === 'AUTO') {
            setStatusKey(
              'portfolio.symbolNotFound',
              { symbol: rawSymbol },
              `找不到 ${rawSymbol}（已掃描台股上市櫃與美股，若為日股請選 JP）`,
              'err'
            );
            render();
            return;
          }
        }
      }

      const parsedSym = parseKbarSymbol(symbol);
      if (
        parsedSym &&
        (/\.(TW|TWO|T|JP|TYO|TSE|JPX)$/i.test(symbol) || /^(TW|TWSE|TPE|TWO|TPEX|OTC|TYO|TSE|JP|JPX):/i.test(symbol))
      ) {
        market = parsedSym.market;
        symbol = parsedSym.symbol;
      } else {
        symbol = symbol.replace(/\.(TW|TWO|T)$/i, '');
      }

      const averageCost = Number(byId('pfHoldCost').value);
      const quantity = Number(byId('pfHoldQty').value);
      const targetWeightPct = Number(byId('pfHoldTargetPct').value);
      const rawTp = byId('pfHoldTargetPrice').value.trim();
      const longTermTargetPrice = rawTp ? Number(rawTp) : undefined;

      const existing = state.editingKey
        ? state.ledger.portfolio.holdings.find((h) => eng.quoteKey(h.market, h.symbol) === state.editingKey)
        : null;

      const entry = {
        market,
        symbol,
        name,
        averageCost,
        quantity,
        targetWeightPct,
      };
      if (longTermTargetPrice !== undefined) entry.longTermTargetPrice = longTermTargetPrice;
      if (existing && existing.manualPriceOverride) entry.manualPriceOverride = existing.manualPriceOverride;

      const nextHoldings = state.editingKey
        ? state.ledger.portfolio.holdings.map((h) =>
            eng.quoteKey(h.market, h.symbol) === state.editingKey ? entry : h
          )
        : [...state.ledger.portfolio.holdings, entry];

      const nextPortfolio = { ...state.ledger.portfolio, holdings: nextHoldings };
      const errs = eng.validatePortfolioDocument(nextPortfolio);
      if (errs.length) {
        setStatus(errs[0], 'err');
        render();
        return;
      }
      state.ledger.portfolio = nextPortfolio;
      state.editingKey = null;
      state.autoFilledName = '';
      state.resolvedDraft = null;
      const saved = await persistLedger();
      if (saved) {
        syncQuotesFromKbarCache();
        void refreshMarketQuotes();
      }
    });

    const symInput = byId('pfHoldSymbol');
    const symDropdown = byId('pfSymDropdown');
    const mktSelect = byId('pfHoldMarket');
    const nameInput = byId('pfHoldName');

    if (symInput && symDropdown && !symInput.disabled) {
      const showSymSuggestions = (rawQuery) => {
        const q = foldHalfWidthUpper(rawQuery);
        const curMkt = mktSelect ? mktSelect.value : 'AUTO';
        const candidates = getCandidateStocks().filter((item) => {
          if (curMkt === 'JP') return item.market === 'JP';
          if (curMkt === 'AUTO' && item.market === 'JP' && !q) return false;
          return true;
        });
        const matches = candidates
          .filter(
            (item) =>
              !q ||
              item.symbol.includes(q) ||
              item.yahooSymbol.includes(q) ||
              item.name.toUpperCase().includes(q) ||
              item.market.includes(q)
          )
          .slice(0, 12);

        let html = matches
          .map((item) => {
            const priceText = item.liveSpot !== null ? `${item.currency} ${fmtPrice(item.liveSpot, item.currency)}` : item.tag;
            return `
              <button type="button" class="symbol-opt" data-pf-mkt="${escapeHtml(item.market)}" data-pf-sym="${escapeHtml(item.symbol)}" data-pf-name="${escapeHtml(item.name || '')}">
                <span class="pf-opt-left">
                  <span class="pf-opt-mkt">${escapeHtml(item.market)}</span>
                  <span>${escapeHtml(item.symbol)}</span>
                  ${item.name ? `<span class="so-name">${escapeHtml(item.name)}</span>` : ''}
                </span>
                <span class="so-name pf-opt-price">${escapeHtml(priceText)}</span>
              </button>
            `;
          })
          .join('');

        if (/^\d{4,6}[A-Z]?$/.test(q)) {
          if (!matches.some((m) => m.market === 'TW' && m.symbol === q)) {
            html += `
              <button type="button" class="symbol-opt" data-pf-mkt="TW" data-pf-sym="${escapeHtml(q)}" data-pf-name="">
                <span class="pf-opt-left"><span class="pf-opt-mkt">TW</span><span>${escapeHtml(q)}</span></span>
                <span class="so-name">${escapeHtml(t('watchlist.searchTse', undefined, '台股上市'))}</span>
              </button>
            `;
          }
          if (!matches.some((m) => m.market === 'TWO' && m.symbol === q)) {
            html += `
              <button type="button" class="symbol-opt" data-pf-mkt="TWO" data-pf-sym="${escapeHtml(q)}" data-pf-name="">
                <span class="pf-opt-left"><span class="pf-opt-mkt">TWO</span><span>${escapeHtml(q)}</span></span>
                <span class="so-name">${escapeHtml(t('watchlist.searchOtc', undefined, '台股上櫃'))}</span>
              </button>
            `;
          }
          if (curMkt === 'JP' && /^\d{4}$/.test(q) && !matches.some((m) => m.market === 'JP' && m.symbol === q)) {
            html += `
              <button type="button" class="symbol-opt" data-pf-mkt="JP" data-pf-sym="${escapeHtml(q)}" data-pf-name="">
                <span class="pf-opt-left"><span class="pf-opt-mkt">JP</span><span>${escapeHtml(q)}</span></span>
                <span class="so-name">${escapeHtml(t('watchlist.searchTyo', undefined, '日股 東證'))}</span>
              </button>
            `;
          }
        }

        symDropdown.innerHTML = html;
        symDropdown.hidden = !html;

        symDropdown.querySelectorAll('.symbol-opt').forEach((btn) => {
          btn.addEventListener('mousedown', (ev) => {
            ev.preventDefault();
            const pickedMkt = btn.dataset.pfMkt;
            const pickedSym = btn.dataset.pfSym;
            const pickedName = btn.dataset.pfName || '';
            if (mktSelect && pickedMkt) mktSelect.value = pickedMkt;
            if (symInput && pickedSym) symInput.value = pickedSym;
            if (nameInput) {
              const curName = nameInput.value.trim();
              if (!curName || curName === state.autoFilledName) {
                nameInput.value = pickedName;
                state.autoFilledName = pickedName;
              }
            }
            symDropdown.hidden = true;
            if (pickedSym) {
              void resolveHoldingInput(pickedSym, pickedMkt || 'AUTO');
            }
          });
        });
      };

      symInput.addEventListener('focus', () => {
        showSymSuggestions(symInput.value);
      });
      symInput.addEventListener('click', () => {
        if (symDropdown.hidden) showSymSuggestions(symInput.value);
      });
      symInput.addEventListener('input', () => {
        state.resolvedDraft = null;
        showSymSuggestions(symInput.value);
      });
      symInput.addEventListener('blur', () => {
        const val = symInput.value.trim();
        if (val) {
          void resolveHoldingInput(val, mktSelect ? mktSelect.value : 'AUTO');
        }
      });
      symInput.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape') {
          symDropdown.hidden = true;
          symInput.blur();
        }
      });
      mktSelect?.addEventListener('change', () => {
        state.resolvedDraft = null;
        const val = symInput.value.trim();
        if (val) {
          void resolveHoldingInput(val, mktSelect.value);
        }
      });
    }

    byId('pfBtnCancelEdit')?.addEventListener('click', () => {
      state.editingKey = null;
      render();
    });

    c.querySelectorAll('[data-open-sym]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const sym = btn.dataset.openSym;
        if (sym && typeof state.onOpenSymbol === 'function') state.onOpenSymbol(sym);
      });
    });

    c.querySelectorAll('[data-edit-key]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.editingKey = btn.dataset.editKey || null;
        render();
      });
    });

    c.querySelectorAll('[data-del-key]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (state.mode !== 'local') return;
        const key = btn.dataset.delKey;
        state.ledger.portfolio.holdings = state.ledger.portfolio.holdings.filter(
          (h) => eng.quoteKey(h.market, h.symbol) !== key
        );
        if (state.editingKey === key) state.editingKey = null;
        await persistLedger();
      });
    });

    c.querySelectorAll('[data-manual-key]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.manualModalKey = btn.dataset.manualKey || null;
        render();
      });
    });

    byId('pfManualClose')?.addEventListener('click', () => {
      state.manualModalKey = null;
      render();
    });
    byId('pfManualCancel')?.addEventListener('click', () => {
      state.manualModalKey = null;
      render();
    });
    byId('pfManualClear')?.addEventListener('click', async () => {
      if (!state.manualModalKey || state.mode !== 'local') return;
      state.ledger.portfolio.holdings = state.ledger.portfolio.holdings.map((h) => {
        if (eng.quoteKey(h.market, h.symbol) !== state.manualModalKey) return h;
        const copy = { ...h };
        delete copy.manualPriceOverride;
        return copy;
      });
      state.manualModalKey = null;
      await persistLedger();
    });
    byId('pfManualForm')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!state.manualModalKey || state.mode !== 'local') return;
      const target = state.ledger.portfolio.holdings.find(
        (h) => eng.quoteKey(h.market, h.symbol) === state.manualModalKey
      );
      if (!target) return;
      const price = Number(byId('pfManualPrice').value);
      const asOf = byId('pfManualDate').value;
      const mq = eng.createManualQuote(target.market, target.symbol, price, asOf);
      if (!mq) {
        setStatusKey('portfolio.manualPriceInvalid', null, '手動市價必須為正數且日期格式正確', 'err');
        render();
        return;
      }
      state.ledger.portfolio.holdings = state.ledger.portfolio.holdings.map((h) =>
        eng.quoteKey(h.market, h.symbol) === state.manualModalKey ? { ...h, manualPriceOverride: mq } : h
      );
      state.manualModalKey = null;
      await persistLedger();
    });

    byId('pfComparisonSort')?.addEventListener('change', (ev) => {
      state.comparisonSort = ev.target.value;
      render();
    });

    byId('pfGapThresholdInput')?.addEventListener('change', async (ev) => {
      const val = Number(ev.target.value);
      if (!Number.isFinite(val) || val < 0.1 || val > 10000) return;
      state.ledger.settings.gapThresholdPct = val;
      if (state.mode === 'local') await persistLedger({ silent: true });
      else render();
    });

    c.querySelectorAll('.pf-min-shares-inp').forEach((inp) => {
      inp.addEventListener('change', async (ev) => {
        const m = ev.target.dataset.minMarket;
        const val = Number(ev.target.value);
        if (!m || !Number.isInteger(val) || val < 1 || val > 1000000) return;
        state.ledger.settings.marketMinimumShares[m] = val;
        if (state.mode === 'local') await persistLedger({ silent: true });
        else render();
      });
    });

    byId('pfHistoryPageSize')?.addEventListener('change', (ev) => {
      state.historyPageSize = Number(ev.target.value) || 10;
      state.historyPage = 0;
      render();
    });
    byId('pfHistPrev')?.addEventListener('click', () => {
      state.historyPage = Math.max(0, state.historyPage - 1);
      render();
    });
    byId('pfHistNext')?.addEventListener('click', () => {
      state.historyPage += 1;
      render();
    });

    // 2-Tab Navigation
    c.querySelectorAll('[data-pf-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextTab = btn.dataset.pfTab;
        if (nextTab === 'overview' || nextTab === 'snapshots') {
          state.activeTab = nextTab;
          render();
        }
      });
    });

    // Range & Granularity Controls
    c.querySelectorAll('[data-pf-range]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.rangeFilter = btn.dataset.pfRange || '3M';
        render();
      });
    });
    c.querySelectorAll('[data-pf-gran]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.granularity = btn.dataset.pfGran || '1d';
        render();
      });
    });

    // Time-Machine & Heatmap Controls
    byId('pfTmSlider')?.addEventListener('input', (ev) => {
      const { history } = activeData();
      const sorted = (history || []).slice().sort((a, b) => a.date.localeCompare(b.date));
      const target = sorted[Number(ev.target.value)];
      if (target) {
        state.scrubDate = target.date;
        render();
      }
    });
    c.querySelectorAll('[data-pf-jump], [data-pf-mdate]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const d = btn.dataset.pfJump || btn.dataset.pfMdate;
        if (d) {
          state.scrubDate = d;
          render();
        }
      });
    });
    byId('pfTmPinBtn')?.addEventListener('click', () => {
      if (!state.scrubDate) return;
      state.pinnedDate = state.pinnedDate === state.scrubDate ? null : state.scrubDate;
      render();
    });
    c.querySelectorAll('[data-pf-pin]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const d = btn.dataset.pfPin;
        if (d) {
          state.pinnedDate = d;
          render();
        }
      });
    });
    byId('pfTmBackLive')?.addEventListener('click', () => {
      const { history } = activeData();
      const sorted = (history || []).slice().sort((a, b) => a.date.localeCompare(b.date));
      state.scrubDate = sorted.length ? sorted[sorted.length - 1].date : eng.taipeiDate();
      render();
    });

    // Manual Snapshot Add & Delete
    byId('pfToggleAddSnap')?.addEventListener('click', () => {
      state.showAddSnapForm = !state.showAddSnapForm;
      render();
    });
    byId('pfAddSnapForm')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const date = byId('pfSnapDate')?.value;
      const totalStockTwd = Number(byId('pfSnapStock')?.value);
      const totalCashTwd = Number(byId('pfSnapCash')?.value);
      const costRaw = byId('pfSnapCost')?.value?.trim();
      const totalCostBasisTwd = costRaw ? Number(costRaw) : undefined;
      const note = byId('pfSnapNote')?.value || '';

      const snap = eng.createManualSnapshot({
        date,
        totalStockTwd,
        totalCashTwd,
        totalCostBasisTwd,
        note,
      });
      if (!snap) {
        setStatusKey('portfolio.snapshotInvalid', null, '快照日期或金額格式錯誤', 'err');
        render();
        return;
      }
      if (state.mode === 'demo' && state.demo) {
        state.demo.history = eng.upsertDailySnapshot(state.demo.history, snap);
        state.scrubDate = snap.date;
        state.showAddSnapForm = false;
        setStatusKey('portfolio.demoSnapSaved', { date: snap.date }, `已於示範模式寫入快照 ${snap.date}`, 'ok');
        render();
        return;
      }
      state.ledger.history = eng.upsertDailySnapshot(state.ledger.history, snap);
      state.scrubDate = snap.date;
      state.showAddSnapForm = false;
      await persistLedger();
    });
    c.querySelectorAll('[data-pf-del-snap]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (state.mode !== 'local') return;
        const d = btn.dataset.pfDelSnap;
        if (!d) return;
        state.ledger.history = eng.deleteDailySnapshot(state.ledger.history, d);
        if (state.scrubDate === d) state.scrubDate = null;
        if (state.pinnedDate === d) state.pinnedDate = null;
        await persistLedger();
      });
    });
  }

  function init(opts) {
    state.container = opts && opts.container ? opts.container : document.getElementById('portfolioWorkspace');
    state.onReturnToTerminal = opts && opts.onReturnToTerminal;
    state.onOpenSymbol = opts && opts.onOpenSymbol;
    state.getWatchlist = opts && typeof opts.getWatchlist === 'function' ? opts.getWatchlist : null;
    state.getActiveSymbol = opts && typeof opts.getActiveSymbol === 'function' ? opts.getActiveSymbol : null;
    if (!state.docClickBound) {
      state.docClickBound = true;
      document.addEventListener('click', (ev) => {
        const wrap = state.container ? state.container.querySelector('#pfSymSearchWrap') : null;
        const dd = state.container ? state.container.querySelector('#pfSymDropdown') : null;
        if (wrap && dd && !wrap.contains(ev.target)) dd.hidden = true;
      });
    }
    if (!state.langSubscribed && global.QuantI18n && typeof global.QuantI18n.onChange === 'function') {
      state.langSubscribed = true;
      global.QuantI18n.onChange(() => {
        if (state.container) render();
      });
    }
    if (state.container) {
      render();
      void fetchLedgerFromServer();
    }
  }

  function onActivate() {
    syncQuotesFromKbarCache();
    render();
    if (state.mode === 'local' && !state.refreshing && (state.ledger.portfolio.holdings || []).length > 0) {
      const evalRes = E().evaluatePortfolio(state.ledger.portfolio, state.ledger.quoteCache);
      if (!evalRes.complete) {
        void refreshMarketQuotes();
      }
    }
  }

  function autoRefreshIfNeeded() {
    if (state.mode !== 'local' || state.refreshing) return;
    if ((state.ledger.portfolio.holdings || []).length > 0) {
      void refreshMarketQuotes();
    }
  }

  global.PortfolioWorkspace = {
    init,
    onActivate,
    refreshMarketQuotes,
    autoRefreshIfNeeded,
  };
})(window);
