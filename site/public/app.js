/**
 * Institutional Terminal State & Component Controller
 * - TradingView Lightweight Charts v5.3 (Price + Volume w/ Fast/Slow VMA + optional RSI sub-pane)
 * - Full adjustable parameters across all panels
 * - Cross-asset Weekly Sparklines + Week% + Month%
 * - Per-pane Last Updated Timestamps
 */
(function (global) {
  'use strict';

  const {
    QUICK_UNIVERSE,
    ASSET_CONFIGS,
    ASSETS,
    MACRO_SNAPSHOT,
    QG_MODELS,
    QG_GROUPS,
    calcSMA,
    calcVolSMA,
    calcBollinger,
    calcRSI,
    calcMACD,
    calcRollingVWAP,
    calcLiquidityHunter,
    calcVolumeProfileAndSR,
    calcSmartMoneyVolume,
    calcPEValuation,
    calcPBValuation,
    calcMarginSeries,
    computeQuantStats,
    normalizeSymbolInput,
    fetchLiveChartAsset,
    fetchLiveQuotes,
    fetchLiveMacro,
    fetchCrossAssetHistory,
    applyLiveQuotePatch,
    resolveSymbol,
    runMonteCarlo,
    computeFibEntryLocal,
    fetchFibEntry,
    fetchSavedState,
    persistSavedState,
    clearSavedState,
    fetchWatchlist,
    addWatchlistSymbol,
    removeWatchlistSymbol,
    fetchFundamentals,
    fetchMarginBalance,
    fetchQuantGlassHealth,
    startQuantGlassServices,
    streamQuantGlassForecast,
    computeGroupForecasts,
    formatPrice,
    formatVolume,
    assetDisplayName
  } = global.QuantData;

  const {
    TVCandlestickChart,
    MonteCarloChart,
    MacroLineChart,
    renderMiniWeeklySparkline
  } = global.QuantCharts;

  function t(key, vars, fb) {
    if (global.QuantI18n && typeof global.QuantI18n.t === 'function') {
      return global.QuantI18n.t(key, vars, fb);
    }
    if (typeof vars === 'string' && fb === undefined) return vars;
    return typeof fb === 'string' ? fb : String(key || '');
  }

  function getModelDisplayLabel(m) {
    if (!m) return '';
    if (m.id === 'kronos-small') return t('models.kronosLabel', null, m.label || 'Kronos K線');
    if (m.id === 'darts-conformal') return t('models.dartsLabel', null, m.label || 'Darts 保形');
    if (m.id === 'neuralforecast-nhits') return t('models.xlstmLabel', null, m.label || 'xLSTM 總經');
    if (m.id === 'autogluon-tabular') return t('models.autogluonLabel', null, m.label || 'AutoGluon 表格');
    return m.label || m.shortName || m.id;
  }

  function getGroupDisplayLabel(gid, fallbackLabel) {
    if (gid === 'composite') return t('models.compositeGroup', null, fallbackLabel || '綜合');
    if (gid === 'tech') return t('models.techGroup', null, fallbackLabel || 'K棒');
    if (gid === 'macro') return t('models.macroGroup', null, fallbackLabel || '總經');
    return fallbackLabel || gid;
  }

  function syncDocumentSeoMeta() {
    const titleVal = t('app.title', null, '跨資產決策終端');
    if (typeof document !== 'undefined') {
      document.title = titleVal;
      const metaDesc = document.querySelector('meta[name="description"]');
      if (metaDesc) {
        const descVal = t('app.seoDescription', null, '');
        if (descVal) metaDesc.setAttribute('content', descVal);
      }
    }
  }

  const FORECAST_MODELS = Array.isArray(QG_MODELS) && QG_MODELS.length
    ? QG_MODELS
    : [
        { id: 'kronos-small', shortName: 'Kronos', label: 'Kronos K線', group: 'tech', color: '#38bdf8' },
        { id: 'darts-conformal', shortName: 'Darts', label: 'Darts 保形', group: 'tech', color: '#22d3ee' },
        { id: 'neuralforecast-nhits', shortName: 'xLSTM', label: 'xLSTM 總經', group: 'macro', color: '#c084fc' },
        { id: 'autogluon-tabular', shortName: 'AutoGluon', label: 'AutoGluon 表格', group: 'macro', color: '#f472b6' }
      ];

  const FORECAST_GROUPS = [
    { id: 'composite', label: (QG_GROUPS && QG_GROUPS.composite && QG_GROUPS.composite.label) || '綜合', color: 'var(--accent)' },
    { id: 'tech', label: (QG_GROUPS && QG_GROUPS.tech && QG_GROUPS.tech.label) || 'K棒', color: '#38bdf8' },
    { id: 'macro', label: (QG_GROUPS && QG_GROUPS.macro && QG_GROUPS.macro.label) || '總經', color: '#c084fc' }
  ];

  const state = {
    theme: localStorage.getItem('qt_theme') || 'bloomberg',
    kdir: localStorage.getItem('qt_kdir') || 'intl',
    kfill: localStorage.getItem('qt_kfill') || 'solid',
    crosshairSync: {
      vertical: localStorage.getItem('qt_sync_crosshair_v') !== '0',
      horizontal: localStorage.getItem('qt_sync_crosshair_h') !== '0'
    },
    symbol: '',
    activeView: 'terminal',
    sidebar: {
      expanded: false,
      tab: 'watchlist'
    },
    watchlist: [],
    descSample: 120,
    mcHorizon: 30,
    mcPaths: 500,
    mcVolMode: 'hv20',
    forecast: {
      useMcFallback: false,
      activeGroup: 'composite',
      visibleGroups: { composite: true, tech: true, macro: true },
      enabledModels: new Set(FORECAST_MODELS.map((m) => m.id)),
      qgOnline: false,
      qgStarting: false,
      qgReadyCount: 0,
      qgTotalCount: 4,
      qgWorkers: {},
      qgError: null,
      isStreaming: false,
      progressText: ''
    },
    expandedChart: null,
    secondaryTf: 'weekly',
    offlineMode: false,
    hasLoadedOnce: false,
    bossMode: false,
    macroData: null,
    healthMeta: {
      quotesOk: null,
      quotesFetchedAtMs: 0,
      macroOk: null,
      macroFetchedAtMs: 0,
      assetFetchedAtMs: 0,
      qgCheckedOnce: false,
      fundamentalsMeta: null,
      fibMeta: null
    },
    daily: {
      showMA: true,
      showVMA: true,
      showBB: false,
      showVWAP: true,
      showMACD: true,
      showRSI: false,
      showOrders: true,
      showForecast: false,
      showLIQ: true,
      showSR: true,
      showSMV: false,
      showPE: false,
      showPB: false,
      showMargin: true,
      maFast: 5,
      maSlow: 20,
      vmaFast: 5,
      vmaSlow: 20,
      bbPeriod: 20,
      bbMult: 2.0,
      rsiPeriod: 14,
      vwapPeriod: 20,
      macdFast: 12,
      macdSlow: 26,
      macdSignal: 9,
      swingLen: 5,
      smvZ: 2.0,
      targetPe: 20,
      manualEps: 0,
      targetPb: 2.0,
      manualBvps: 0
    },
    weekly: {
      showMA: true,
      showVMA: true,
      showBB: false,
      showMACD: true,
      showRSI: false,
      showOrders: true,
      showForecast: false,
      showLIQ: true,
      showSR: true,
      showSMV: false,
      showPE: false,
      showPB: false,
      maFast: 10,
      maMid: 30,
      maSlow: 60,
      vmaFast: 5,
      vmaSlow: 20,
      bbPeriod: 20,
      bbMult: 2.0,
      rsiPeriod: 14,
      macdFast: 12,
      macdSlow: 26,
      macdSignal: 9,
      swingLen: 5,
      smvZ: 2.0,
      targetPe: 20,
      manualEps: 0,
      targetPb: 2.0,
      manualBvps: 0
    }
  };

  let activeLoadSeq = 0;

  // Per-symbol Fibonacci entry overrides, cache, & latest forecast payload
  const fibOverrides = new Map();
  const fibCache = new Map();
  let fibReqSeq = 0;
  let activeFibData = null;
  let latestForecastPayload = null;

  // Workspace snapshot save/restore state
  const STORAGE_STATE_KEY = 'qt_saved_state_v1';
  let pendingChartRestore = null;
  let saveFeedbackTimer = null;

  // Per-(symbol|horizon) QuantGlass forecast cache & active SSE handles
  const forecastCache = new Map();
  const fundamentalsCache = new Map();
  let fundamentalsReqSeq = 0;
  const marginCache = new Map();
  let marginReqSeq = 0;
  let activeMainStream = null;
  const activeSingleStreams = new Map();
  let qgHealthPollTimer = null;
  let qgHealthPollAttempts = 0;
  let qgAutoStartAttempted = false;
  const PRICE_AUTO_REFRESH_MS = 10 * 60 * 1000;
  let priceAutoRefreshTimer = null;
  let priceAutoRefreshInFlight = false;

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function getWeekMondayKey(isoDate) {
    if (!isoDate || typeof isoDate !== 'string') return '';
    const parts = isoDate.split('-');
    if (parts.length !== 3) return isoDate;
    const d = new Date(Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2])));
    if (Number.isNaN(d.getTime())) return isoDate;
    const dow = d.getUTCDay() || 7;
    d.setUTCDate(d.getUTCDate() - (dow - 1));
    return d.toISOString().slice(0, 10);
  }

  function getMonthKey(isoDate) {
    return typeof isoDate === 'string' ? isoDate.slice(0, 7) : '';
  }

  function mapDailyToSecondaryTime(dailyDate, secondaryBars, secondaryTf) {
    if (!dailyDate || !Array.isArray(secondaryBars) || !secondaryBars.length) return null;
    const isMonthly = secondaryTf === 'monthly';
    const targetKey = isMonthly ? getMonthKey(dailyDate) : getWeekMondayKey(dailyDate);
    for (let i = secondaryBars.length - 1; i >= 0; i--) {
      const bDate = secondaryBars[i].date;
      const bKey = isMonthly ? getMonthKey(bDate) : getWeekMondayKey(bDate);
      if (bKey === targetKey) return bDate;
    }
    if (dailyDate >= secondaryBars[0].date) {
      for (let i = secondaryBars.length - 1; i >= 0; i--) {
        if (secondaryBars[i].date <= dailyDate) return secondaryBars[i].date;
      }
    }
    return null;
  }

  function mapSecondaryToDailyTime(secDate, dailyBars, secondaryTf) {
    if (!secDate || !Array.isArray(dailyBars) || !dailyBars.length) return null;
    const isMonthly = secondaryTf === 'monthly';
    const targetKey = isMonthly ? getMonthKey(secDate) : getWeekMondayKey(secDate);
    for (let i = dailyBars.length - 1; i >= 0; i--) {
      const bDate = dailyBars[i].date;
      const bKey = isMonthly ? getMonthKey(bDate) : getWeekMondayKey(bDate);
      if (bKey === targetKey) return bDate;
    }
    return null;
  }

  function syncCrosshairBetweenCharts(sourceKind, payload) {
    const targetChart = sourceKind === 'daily' ? weeklyChart : dailyChart;
    const showVert = Boolean(state.crosshairSync && state.crosshairSync.vertical);
    const showHorz = Boolean(state.crosshairSync && state.crosshairSync.horizontal);
    if (!payload || (!showVert && !showHorz)) {
      targetChart.clearSyncedCrosshair();
      return;
    }
    let mappedTime = null;
    if (showVert && payload.time) {
      mappedTime = sourceKind === 'daily'
        ? mapDailyToSecondaryTime(payload.time, weeklyChart.bars, state.secondaryTf)
        : mapSecondaryToDailyTime(payload.time, dailyChart.bars, state.secondaryTf);
    }
    targetChart.setSyncedCrosshair({
      time: mappedTime,
      price: payload.price,
      showVert,
      showHorz
    });
  }

  const dailyChart = new TVCandlestickChart(
    document.getElementById('dailyChartContainer'),
    document.getElementById('dailyDrawOverlay'),
    {
      indicatorSvg: document.getElementById('dailyIndOverlay'),
      paneLegendsEl: document.getElementById('dailyPaneLegends'),
      defaultVisibleBars: 66,
      onHover: (entry) => {
        state.dailyHovering = Boolean(entry);
        const asset = ASSETS[state.symbol];
        if (asset) updateOhlcv('daily', entry, asset);
      },
      onCrosshairMove: (payload) => syncCrosshairBetweenCharts('daily', payload)
    }
  );

  const weeklyChart = new TVCandlestickChart(
    document.getElementById('weeklyChartContainer'),
    document.getElementById('weeklyDrawOverlay'),
    {
      indicatorSvg: document.getElementById('weeklyIndOverlay'),
      paneLegendsEl: document.getElementById('weeklyPaneLegends'),
      defaultVisibleBars: 140,
      onHover: (entry) => {
        const asset = ASSETS[state.symbol];
        if (asset) updateOhlcv('weekly', entry, asset);
      },
      onCrosshairMove: (payload) => syncCrosshairBetweenCharts('weekly', payload)
    }
  );

  const mcChart = new MonteCarloChart(document.getElementById('mcChartCanvas'));

  const fgChart = new MacroLineChart(document.getElementById('fgChartCanvas'), {
    key: 'fg',
    title: t('macro.cnnFearGreed', null, 'CNN 恐懼貪婪'),
    colorKey: 'accent',
    minFloor: 0,
    maxCeil: 100,
    includeRefInDomain: false,
    refLines: [{ value: 75 }, { value: 50 }, { value: 25 }],
    formatValue: (v) => Number(v).toFixed(1),
    onExpand: (key) => openMacroInspector(key)
  });

  const hdChart = new MacroLineChart(document.getElementById('hdChartCanvas'), {
    key: 'hd',
    title: t('macro.fedHawkDove', null, 'Fed 鷹鴿指數'),
    colorKey: 'accent',
    zeroFill: true,
    includeRefInDomain: false,
    refLines: [{ value: 0 }],
    formatValue: (v) => `${v >= 0 ? '+' : ''}${Number(v).toFixed(2)}`,
    onExpand: (key) => openMacroInspector(key)
  });

  const spreadChart = new MacroLineChart(document.getElementById('spreadChartCanvas'), {
    key: 'spread',
    title: 'US 10Y-2Y',
    colorKey: 'accent',
    zeroFill: true,
    includeRefInDomain: false,
    refLines: [{ value: 0 }],
    formatValue: (v) => `${v >= 0 ? '+' : ''}${Number(v).toFixed(1)}bp`,
    onExpand: (key) => openMacroInspector(key)
  });

  const fxChart = new MacroLineChart(document.getElementById('fxChartCanvas'), {
    key: 'fx',
    title: 'USD/TWD',
    colorKey: 'accent2',
    allowLogScale: true,
    formatValue: (v) => Number(v).toFixed(3),
    onExpand: (key) => openMacroInspector(key)
  });

  const tokenChart = new MacroLineChart(document.getElementById('tokenChartCanvas'), {
    key: 'token',
    title: t('macro.openRouterUsage', null, 'OpenRouter 用量'),
    colorKey: 'accent2',
    minFloor: 0,
    allowLogScale: true,
    formatValue: (v) => (v >= 100 ? `${Number(v).toFixed(0)}T` : `${Number(v).toFixed(1)}T`),
    onExpand: (key) => openMacroInspector(key)
  });

  const MACRO_CHARTS = {
    fg: fgChart,
    hd: hdChart,
    spread: spreadChart,
    fx: fxChart,
    token: tokenChart
  };

  const macroModalEl = document.getElementById('macroInspectorModal');
  const macroModalCanvas = document.getElementById('macroModalCanvas');
  const macroModalWrap = document.getElementById('macroModalCanvasWrap');
  const macroModalChart = macroModalCanvas ? new MacroLineChart(macroModalCanvas, { expanded: true }) : null;
  let activeMacroModalKey = null;
  const macroModalLogByKey = {};

  function formatMacroDeriv(v) {
    if (!Number.isFinite(v)) return '--';
    const prefix = v >= 0 ? '+' : '';
    const abs = Math.abs(v);
    if (abs >= 100) return `${prefix}${v.toFixed(0)}`;
    if (abs >= 10) return `${prefix}${v.toFixed(1)}`;
    if (abs >= 1) return `${prefix}${v.toFixed(2)}`;
    if (abs >= 0.01) return `${prefix}${v.toFixed(3)}`;
    return `${prefix}${v.toFixed(4)}`;
  }

  function getMacroLiveHeader(key) {
    const macro = state.macroData || MACRO_SNAPSHOT;
    if (key === 'fg') {
      const fg = macro.fearGreed || {};
      const val = fg.ok && Number.isFinite(Number(fg.value)) ? Number(fg.value).toFixed(1) : '--';
      const hasD = fg.ok && Number.isFinite(Number(fg.delta1d));
      const d = hasD ? Number(fg.delta1d) : null;
      return {
        val,
        delta: hasD ? `${d >= 0 ? '+' : ''}${d.toFixed(1)}` : '--',
        cls: hasD ? (d >= 0 ? 'up' : 'down') : 'neu'
      };
    }
    if (key === 'hd') {
      const hd = macro.hawkDove || {};
      const val = hd.ok && Number.isFinite(Number(hd.value))
        ? `${Number(hd.value) >= 0 ? '+' : ''}${Number(hd.value).toFixed(2)}`
        : '--';
      const hasD = hd.ok && Number.isFinite(Number(hd.changeSinceLastMeeting));
      const d = hasD ? Number(hd.changeSinceLastMeeting) : null;
      return {
        val,
        delta: hasD ? t('macro.vsLastMeeting', { val: `${d >= 0 ? '+' : ''}${d.toFixed(2)}` }, `較上會 ${d >= 0 ? '+' : ''}${d.toFixed(2)}`) : '--',
        cls: hasD ? (d >= 0 ? 'up' : 'down') : 'neu'
      };
    }
    if (key === 'spread') {
      const sp = macro.spread10y2y || {};
      const val = sp.ok && Number.isFinite(Number(sp.valueBps))
        ? `${Number(sp.valueBps) >= 0 ? '+' : ''}${Number(sp.valueBps).toFixed(1)} bp`
        : '--';
      const hasD = sp.ok && Number.isFinite(Number(sp.deltaBps));
      const d = hasD ? Number(sp.deltaBps) : null;
      return {
        val,
        delta: hasD ? `${d >= 0 ? '+' : ''}${d.toFixed(1)} bp` : '--',
        cls: hasD ? (d >= 0 ? 'up' : 'down') : 'neu'
      };
    }
    if (key === 'fx') {
      const fx = macro.usdtwd || {};
      const val = fx.ok && Number.isFinite(Number(fx.spot)) ? Number(fx.spot).toFixed(3) : '--';
      const hasD = fx.ok && Number.isFinite(Number(fx.chgPct));
      const d = hasD ? Number(fx.chgPct) : null;
      return {
        val,
        delta: hasD ? `${d >= 0 ? '+' : ''}${d.toFixed(2)}%` : '--',
        cls: hasD ? (d >= 0 ? 'up' : 'down') : 'neu'
      };
    }
    if (key === 'token') {
      const tok = macro.openrouterTokens || {};
      const val = tok.ok && Number.isFinite(Number(tok.totalTrillions))
        ? t('macro.weeklyTokens', { val: Number(tok.totalTrillions).toFixed(1) }, `${Number(tok.totalTrillions).toFixed(1)}T/週`)
        : '--';
      const hasD = tok.ok && Number.isFinite(Number(tok.wowPct));
      const d = hasD ? Number(tok.wowPct) : null;
      return {
        val,
        delta: hasD ? t('macro.weeklyWow', { val: `${d >= 0 ? '+' : ''}${d.toFixed(1)}` }, `週變 ${d >= 0 ? '+' : ''}${d.toFixed(1)}%`) : '--',
        cls: hasD ? (d >= 0 ? 'up' : 'down') : 'neu'
      };
    }
    return { val: '--', delta: '--', cls: 'neu' };
  }

  function syncMacroInspectorContent(key) {
    if (!macroModalEl || !macroModalChart) return;
    const src = MACRO_CHARTS[key];
    if (!src) return;

    document.querySelectorAll('#macroModalTabs .macro-tab-btn').forEach((btn) => {
      const active = btn.dataset.macroKey === key;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });

    const live = getMacroLiveHeader(key);
    const valEl = document.getElementById('macroModalVal');
    const deltaEl = document.getElementById('macroModalDelta');
    if (valEl) valEl.textContent = live.val;
    if (deltaEl) {
      deltaEl.textContent = live.delta;
      deltaEl.className = live.cls;
    }

    const canLog = src.canLogScale();
    const useLog = canLog && Boolean(macroModalLogByKey[key]);
    const scaleBtn = document.getElementById('macroModalScaleBtn');
    if (scaleBtn) {
      scaleBtn.hidden = !canLog;
      scaleBtn.textContent = useLog ? 'Log' : 'Lin';
      scaleBtn.classList.toggle('active', useLog);
    }

    const extraOpts = {
      key: src.opts.key,
      title: src.opts.title,
      colorKey: src.opts.colorKey,
      refLines: src.opts.refLines,
      yDomain: src.opts.yDomain,
      minFloor: src.opts.minFloor,
      maxCeil: src.opts.maxCeil,
      includeRefInDomain: src.opts.includeRefInDomain,
      zeroFill: src.opts.zeroFill,
      showDerivatives: src.opts.showDerivatives,
      expanded: true,
      logScale: useLog,
      allowLogScale: src.opts.allowLogScale,
      formatValue: src.opts.formatValue,
      formatDate: src.opts.formatDate
    };

    if (src.points.length) {
      macroModalChart.setData(src.points, extraOpts);
    } else {
      Object.assign(macroModalChart.opts, extraOpts);
      macroModalChart.setStatus(src.statusText || t('charts.noDataShort', null, '暫無資料'));
    }

    const sumEl = document.getElementById('macroModalSummary');
    if (sumEl) {
      const st = macroModalChart.getSummary();
      if (!st) {
        sumEl.innerHTML = `<span class="ms-item">${escapeHtml(t('charts.noHistorySeries', null, '暫無歷史序列資料'))}</span>`;
      } else {
        const fmt = src.opts.formatValue;
        const d1Cls = st.latestD1 === null ? '' : st.latestD1 >= 0 ? 'up' : 'down';
        const rgCls = st.regime.tone === 'up' ? 'up' : st.regime.tone === 'down' ? 'down' : '';
        const d1Pr = st.d1PctRank !== null ? `P${st.d1PctRank}` : '--';
        const d2Pr = st.d2PctRank !== null ? `P${st.d2PctRank}` : '--';
        sumEl.innerHTML = [
          `<span class="ms-item">${escapeHtml(t('macro.curVal', null, '現值'))} <b>${fmt(st.lastVal)}</b></span>`,
          `<span class="ms-item">${escapeHtml(t('macro.rangeHigh', null, '區間高'))} <b>${fmt(st.dataMax)}</b> (${st.maxDate || '--'})</span>`,
          `<span class="ms-item">${escapeHtml(t('macro.rangeLow', null, '區間低'))} <b>${fmt(st.dataMin)}</b> (${st.minDate || '--'})</span>`,
          `<span class="ms-item">${escapeHtml(t('macro.rangePos', null, '區間位階'))} <b>${st.valPosPct}%</b></span>`,
          `<span class="ms-item">d1 <b class="${d1Cls}">${formatMacroDeriv(st.latestD1)} / ${d1Pr}</b></span>`,
          `<span class="ms-item">d2 <b class="d2-col">${formatMacroDeriv(st.latestD2)} / ${d2Pr}</b></span>`,
          `<span class="ms-item">${escapeHtml(t('macro.momentum', null, '動能'))} <b class="${rgCls}">${escapeHtml(st.regime.text)}</b></span>`
        ].join('');
      }
    }
  }

  function openMacroInspector(key) {
    if (!macroModalEl || !MACRO_CHARTS[key]) return;
    activeMacroModalKey = key;
    macroModalEl.hidden = false;
    syncMacroInspectorContent(key);
    requestAnimationFrame(() => {
      if (macroModalChart && !macroModalEl.hidden) macroModalChart.render();
    });
  }

  function closeMacroInspector() {
    if (!macroModalEl) return;
    macroModalEl.hidden = true;
    activeMacroModalKey = null;
  }

  function refreshMacroInspector(reSyncData) {
    if (!macroModalEl || macroModalEl.hidden || !activeMacroModalKey) return;
    if (reSyncData) {
      syncMacroInspectorContent(activeMacroModalKey);
    } else if (macroModalChart) {
      macroModalChart.render();
    }
  }

  if (macroModalEl) {
    const closeBtn = document.getElementById('btnMacroModalClose');
    const tabsEl = document.getElementById('macroModalTabs');
    const scaleBtn = document.getElementById('macroModalScaleBtn');

    if (closeBtn) closeBtn.addEventListener('click', closeMacroInspector);
    macroModalEl.addEventListener('click', (e) => {
      if (e.target === macroModalEl) closeMacroInspector();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !macroModalEl.hidden) {
        closeMacroInspector();
      }
    });
    if (tabsEl) {
      tabsEl.addEventListener('click', (e) => {
        const btn = e.target.closest('.macro-tab-btn');
        if (!btn || !btn.dataset.macroKey) return;
        openMacroInspector(btn.dataset.macroKey);
      });
    }
    if (scaleBtn) {
      scaleBtn.addEventListener('click', () => {
        if (!activeMacroModalKey || !macroModalChart || !macroModalChart.canLogScale()) return;
        const nextLog = !macroModalLogByKey[activeMacroModalKey];
        macroModalLogByKey[activeMacroModalKey] = nextLog;
        scaleBtn.textContent = nextLog ? 'Log' : 'Lin';
        scaleBtn.classList.toggle('active', nextLog);
        macroModalChart.setLogScale(nextLog);
      });
    }
    if (typeof ResizeObserver === 'function' && macroModalWrap) {
      const ro = new ResizeObserver(() => {
        if (!macroModalEl.hidden && macroModalChart) {
          macroModalChart.render();
        }
      });
      ro.observe(macroModalWrap);
    }
  }

  function nowHMS() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function syncCrosshairButtonsFromState() {
    const vBtn = document.getElementById('btnSyncCrosshairV');
    const hBtn = document.getElementById('btnSyncCrosshairH');
    const vOn = Boolean(state.crosshairSync && state.crosshairSync.vertical);
    const hOn = Boolean(state.crosshairSync && state.crosshairSync.horizontal);
    if (vBtn) {
      vBtn.classList.toggle('active', vOn);
      vBtn.setAttribute('aria-pressed', vOn ? 'true' : 'false');
    }
    if (hBtn) {
      hBtn.classList.toggle('active', hOn);
      hBtn.setAttribute('aria-pressed', hOn ? 'true' : 'false');
    }
  }

  function applyThemeAttrs() {
    const root = document.documentElement;
    root.setAttribute('data-theme', state.theme);
    root.setAttribute('data-kdir', state.kdir);
    root.setAttribute('data-kfill', state.kfill);

    document.querySelectorAll('#themeSwitcher .t-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.themeVal === state.theme);
    });
    document.querySelectorAll('#kdirSwitcher .t-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.kdirVal === state.kdir);
    });
    document.querySelectorAll('#kfillSwitcher .t-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.kfillVal === state.kfill);
    });
    syncCrosshairButtonsFromState();
  }

  function renderTimestamps(asset) {
    const tNow = nowHMS();
    document.getElementById('tsCrossAsset').textContent = tNow;
    if (!state.macroData) {
      document.getElementById('tsFearGreed').textContent = MACRO_SNAPSHOT.fearGreed.updatedAt;
      document.getElementById('tsHawkDove').textContent = MACRO_SNAPSHOT.hawkDove.updatedAt;
      document.getElementById('tsSpread').textContent = MACRO_SNAPSHOT.spread10y2y.updatedAt;
      document.getElementById('tsToken').textContent = MACRO_SNAPSHOT.openrouterTokens.updatedAt;
    }
    document.getElementById('tsDailyK').textContent = asset.updatedAt;
    document.getElementById('tsPriceDesc').textContent = asset.updatedAt;
    document.getElementById('tsWeeklyK').textContent = asset.updatedAt;
    document.getElementById('tsEntry').textContent = tNow;
    document.getElementById('tsForecast').textContent = tNow;
  }

  function parseTimestampMs(val) {
    if (val === null || val === undefined || val === '') return NaN;
    if (typeof val === 'number' && Number.isFinite(val)) {
      return val > 1e12 ? val : val * 1000;
    }
    const s = String(val).trim();
    if (!s || s === '…' || s === '--' || s === '--:--:--') return NaN;
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      const ms = Date.parse(`${s}T00:00:00Z`);
      return Number.isFinite(ms) ? ms : NaN;
    }
    const ms = Date.parse(s);
    return Number.isFinite(ms) ? ms : NaN;
  }

  function formatAgeZh(ms) {
    if (!Number.isFinite(ms) || ms < 0) return '';
    const mins = Math.floor(ms / 60000);
    if (mins < 60) return t('health.minsUnit', { n: Math.max(1, mins) }, `${Math.max(1, mins)} 分鐘`);
    const hours = Math.floor(mins / 60);
    if (hours < 48) return t('health.hoursUnit', { n: hours }, `${hours} 小時`);
    const days = Math.floor(hours / 24);
    return t('health.daysUnit', { n: days }, `${days} 天`);
  }

  function setTsHealth(id, level, title) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.remove('is-stale', 'is-fallback');
    if (level === 'stale') el.classList.add('is-stale');
    else if (level === 'fallback') el.classList.add('is-fallback');
    if (title) el.title = title;
    else el.removeAttribute('title');
  }

  function evaluateAndRenderHealth() {
    const now = Date.now();
    const hm = state.healthMeta;
    const fc = state.forecast;
    const macro = state.macroData;
    const asset = state.symbol ? ASSETS[state.symbol] : null;

    const criticalIssues = [];
    const warnIssues = [];

    const MIN = 60 * 1000;
    const HOUR = 60 * MIN;
    const DAY = 24 * HOUR;

    // 1. SIM / Backend offline fallback
    const isSimAsset = Boolean(state.hasLoadedOnce && asset && asset.source !== 'live');
    if (state.offlineMode || isSimAsset) {
      criticalIssues.push({
        id: 'sim',
        name: t('health.quoteKLineName', null, '報價與K線'),
        short: t('health.quoteSimShort', null, '報價(SIM備援)'),
        detail: t('health.quoteSimDetail', null, '後端無法連線，已切換本地模擬資料')
      });
      const simFb = t('health.simFallbackLabel', null, '本地模擬備援資料 (SIM)');
      setTsHealth('tsDailyK', 'fallback', simFb);
      setTsHealth('tsWeeklyK', 'fallback', simFb);
      setTsHealth('tsPriceDesc', 'fallback', simFb);
      setTsHealth('tsCrossAsset', 'fallback', t('health.crossSimDetail', null, '跨資產使用模擬資料'));
    } else {
      // Cross-asset quotes health
      if (hm.quotesOk === false) {
        warnIssues.push({
          id: 'quotes_fail',
          name: t('health.crossAssetName', null, '跨資產報價'),
          short: t('health.crossFailShort', null, '跨資產(擷取失敗)'),
          detail: t('health.crossFailDetail', null, '無法取得跨資產即時報價')
        });
        setTsHealth('tsCrossAsset', 'stale', t('health.crossFailDetail', null, '無法取得跨資產即時報價'));
      } else if (hm.quotesFetchedAtMs > 0 && now - hm.quotesFetchedAtMs > 15 * MIN) {
        const ageTxt = formatAgeZh(now - hm.quotesFetchedAtMs);
        const crossStaleDetail = t('health.crossStaleDetail', { age: ageTxt }, `跨資產報價已 ${ageTxt} 未更新`);
        warnIssues.push({
          id: 'quotes_stale',
          name: t('health.crossAssetName', null, '跨資產報價'),
          short: t('health.crossStaleShort', { age: ageTxt }, `跨資產(${ageTxt}未更新)`),
          detail: crossStaleDetail
        });
        setTsHealth('tsCrossAsset', 'stale', crossStaleDetail);
      } else {
        setTsHealth('tsCrossAsset', 'ok', '');
      }

      // Active symbol K-bar staleness
      if (state.hasLoadedOnce && asset && asset.source === 'live') {
        const lastBar = Array.isArray(asset.daily) && asset.daily.length ? asset.daily[asset.daily.length - 1] : null;
        const mktMs = parseTimestampMs(asset.regularMarketTime) || parseTimestampMs(lastBar && lastBar.date);
        const isCrypto = asset.market === 'CRYPTO' || /-USD$/i.test(asset.symbol);
        const maxAge = isCrypto ? 24 * HOUR : 5 * DAY;
        let kLevel = 'ok';
        let kMsg = '';
        if (Number.isFinite(mktMs) && now - mktMs > maxAge) {
          const ageTxt = formatAgeZh(now - mktMs);
          kMsg = t('health.klineStaleApi', { symbol: asset.symbol, age: ageTxt }, `${asset.symbol} 行情資料已 ${ageTxt} 未更新`);
          kLevel = 'stale';
        } else if (hm.assetFetchedAtMs > 0 && now - hm.assetFetchedAtMs > 30 * MIN) {
          const ageTxt = formatAgeZh(now - hm.assetFetchedAtMs);
          kMsg = t('health.klineStaleCache', { symbol: asset.symbol, age: ageTxt }, `${asset.symbol} 前端快取已 ${ageTxt} 未重整`);
          kLevel = 'stale';
        }
        if (kLevel === 'stale') {
          warnIssues.push({
            id: 'asset_stale',
            name: t('health.klineName', { symbol: asset.symbol }, `${asset.symbol} K線`),
            short: t('health.klineStaleShort', { symbol: asset.symbol }, `${asset.symbol}(過舊)`),
            detail: kMsg
          });
        }
        setTsHealth('tsDailyK', kLevel, kMsg);
        setTsHealth('tsWeeklyK', kLevel, kMsg);
        setTsHealth('tsPriceDesc', kLevel, kMsg);
      } else {
        setTsHealth('tsDailyK', 'ok', '');
        setTsHealth('tsWeeklyK', 'ok', '');
        setTsHealth('tsPriceDesc', 'ok', '');
      }
    }

    // 2. Macro panels health
    if (hm.macroOk === false) {
      const mFailDetail = t('health.macroFailDetail', null, '總經面板資料擷取失敗');
      warnIssues.push({
        id: 'macro_fail',
        name: t('health.macroPanelName', null, '總經面板'),
        short: t('health.macroFailShort', null, '總經(擷取失敗)'),
        detail: mFailDetail
      });
      setTsHealth('tsFearGreed', 'stale', mFailDetail);
      setTsHealth('tsHawkDove', 'stale', mFailDetail);
      setTsHealth('tsSpread', 'stale', mFailDetail);
      setTsHealth('tsToken', 'stale', mFailDetail);
    } else if (macro) {
      const macroClientStale = hm.macroFetchedAtMs > 0 && now - hm.macroFetchedAtMs > 30 * MIN;
      const macroClientAge = macroClientStale ? formatAgeZh(now - hm.macroFetchedAtMs) : '';

      const checkMacroEntry = (entry, label, maxAgeMs) => {
        if (!entry || !entry.ok) {
          return { level: 'stale', detail: t('health.macroEntryFail', { label }, `${label} 讀取失敗`) };
        }
        if (entry.isFallback) {
          return {
            level: 'fallback',
            detail: t(
              'health.macroFallbackDetail',
              {
                label,
                source: entry.sourceName || t('health.macroBackupDefault', null, '備援來源'),
                from: entry.fallbackFrom || t('health.macroPrimaryDefault', null, '主來源')
              },
              `${label} 改用 ${entry.sourceName || '備援來源'}`
            )
          };
        }
        const tsMs = parseTimestampMs(entry.updatedAtIso || entry.asOf || entry.weekDate);
        if (Number.isFinite(tsMs) && now - tsMs > maxAgeMs) {
          const ageTxt = formatAgeZh(now - tsMs);
          return { level: 'stale', detail: t('health.macroEntryStale', { label, age: ageTxt }, `${label} 資料已 ${ageTxt} 未更新`) };
        }
        if (macroClientStale) {
          return { level: 'stale', detail: t('health.macroEntryCacheStale', { label, age: macroClientAge }, `${label} 已 ${macroClientAge} 未重整`) };
        }
        return { level: 'ok', detail: '' };
      };

      const fgLabel = t('macro.cnnFearGreed', null, '恐懼貪婪');
      const fgRes = checkMacroEntry(macro.fearGreed, fgLabel, 5 * DAY);
      setTsHealth('tsFearGreed', fgRes.level, fgRes.detail);
      if (fgRes.level === 'stale') {
        warnIssues.push({
          id: 'fg_stale',
          name: fgLabel,
          short: t('health.staleSuffix', { label: fgLabel }, `${fgLabel}(過舊)`),
          detail: fgRes.detail
        });
      }

      const hdLabel = t('macro.fedHawkDove', null, 'Fed 鷹鴿');
      const hdRes = checkMacroEntry(macro.hawkDove, hdLabel, 21 * DAY);
      setTsHealth('tsHawkDove', hdRes.level, hdRes.detail);
      if (hdRes.level === 'stale') {
        warnIssues.push({
          id: 'hd_stale',
          name: hdLabel,
          short: t('health.staleSuffix', { label: hdLabel }, `${hdLabel}(過舊)`),
          detail: hdRes.detail
        });
      }

      const spLabel = t('macro.yieldCurve', null, '美債 10Y-2Y');
      const fxLabel = t('macro.usdTwd', null, 'USD/TWD');
      const spRes = checkMacroEntry(macro.spread10y2y, spLabel, 5 * DAY);
      const fxRes = checkMacroEntry(macro.usdtwd, fxLabel, 5 * DAY);
      if (spRes.level === 'fallback') {
        criticalIssues.push({
          id: 'spread_fb',
          name: spLabel,
          short: t('health.fbSuffix', { label: spLabel }, `${spLabel}(備援)`),
          detail: spRes.detail
        });
      } else if (spRes.level === 'stale') {
        warnIssues.push({
          id: 'spread_stale',
          name: spLabel,
          short: t('health.staleSuffix', { label: spLabel }, `${spLabel}(過舊)`),
          detail: spRes.detail
        });
      }
      if (fxRes.level === 'stale') {
        warnIssues.push({
          id: 'fx_stale',
          name: fxLabel,
          short: t('health.staleSuffix', { label: fxLabel }, `${fxLabel}(過舊)`),
          detail: fxRes.detail
        });
      }
      const spreadPaneLevel = (spRes.level === 'fallback' || fxRes.level === 'fallback')
        ? 'fallback'
        : (spRes.level === 'stale' || fxRes.level === 'stale') ? 'stale' : 'ok';
      const spreadPaneTitle = [spRes.detail, fxRes.detail].filter(Boolean).join('；');
      setTsHealth('tsSpread', spreadPaneLevel, spreadPaneTitle);

      const tokLabel = t('macro.openRouterUsage', null, 'OpenRouter 用量');
      const tokRes = checkMacroEntry(macro.openrouterTokens, tokLabel, 16 * DAY);
      setTsHealth('tsToken', tokRes.level, tokRes.detail);
      if (tokRes.level === 'stale') {
        warnIssues.push({
          id: 'tok_stale',
          name: 'OpenRouter',
          short: t('health.staleSuffix', { label: 'OpenRouter' }, 'OpenRouter(過舊)'),
          detail: tokRes.detail
        });
      }
    }

    // 3. QuantGlass AI forecast service health
    if (fc.qgStarting) {
      warnIssues.push({
        id: 'qg_starting',
        name: t('health.qgModelName', null, 'QuantGlass 模型'),
        short: t('health.qgStartingShort', { ready: fc.qgReadyCount, total: fc.qgTotalCount }, `模型啟動中(${fc.qgReadyCount}/${fc.qgTotalCount})`),
        detail: t('health.qgStartingDetail', { ready: fc.qgReadyCount, total: fc.qgTotalCount }, `QuantGlass 模型服務啟動中 (${fc.qgReadyCount}/${fc.qgTotalCount} 就緒)`)
      });
    } else if (hm.qgCheckedOnce && !fc.qgOnline) {
      criticalIssues.push({
        id: 'qg_offline',
        name: t('health.qgModelName', null, 'QuantGlass 模型'),
        short: t('health.qgOfflineShort', null, '模型離線(MC備援)'),
        detail: fc.qgError && fc.qgError !== 'QuantGlass gateway offline'
          ? t('health.qgOfflineDetail', { err: fc.qgError }, `模型離線：${fc.qgError}（暫顯本地 MC 備援）`)
          : t('health.qgOfflineDefault', null, 'QuantGlass 模型服務離線，暫以本地 MC 備援')
      });
    } else if (fc.qgOnline && fc.qgWorkers) {
      const downWorkers = Object.entries(fc.qgWorkers)
        .filter(([, up]) => !up)
        .map(([k]) => k);
      if (downWorkers.length) {
        warnIssues.push({
          id: 'qg_partial',
          name: t('health.qgWorkerName', null, 'QuantGlass 子模型'),
          short: t('health.qgWorkerShort', { workers: downWorkers.join(',') }, `子模型異常(${downWorkers.join(',')})`),
          detail: t('health.qgWorkerDetail', { workers: downWorkers.join(', ') }, `部分模型離線：${downWorkers.join(', ')}`)
        });
      }
    }

    // 4. Fundamentals & Analyst target fallback / stale cache
    if (hm.fundamentalsMeta && (!asset || hm.fundamentalsMeta.symbol === asset.symbol)) {
      if (hm.fundamentalsMeta.isFallback) {
        criticalIssues.push({
          id: 'fund_fb',
          name: t('health.peValName', null, 'PE 估值'),
          short: t('health.peFbShort', null, 'PE估值(yfinance備援)'),
          detail: t('health.peFbDetail', null, 'Yahoo quoteSummary 失敗，已啟用 yfinance 備援')
        });
      } else if (hm.fundamentalsMeta.isStaleCache) {
        warnIssues.push({
          id: 'fund_stale',
          name: t('health.peValName', null, 'PE 估值'),
          short: t('health.peStaleShort', null, 'PE估值(舊快取)'),
          detail: t('health.peStaleDetail', null, 'PE 估值目前使用過期快取資料')
        });
      }
    }

    if (hm.fibMeta && (!asset || hm.fibMeta.symbol === asset.symbol)) {
      if (hm.fibMeta.analystFallback) {
        criticalIssues.push({
          id: 'fib_fb',
          name: t('health.targetPriceName', null, '分析師目標價'),
          short: t('health.targetFbShort', null, '目標價(yfinance備援)'),
          detail: t('health.targetFbDetail', null, '分析師目標價已啟用 yfinance 備援')
        });
      } else if (hm.fibMeta.analystStaleCache) {
        warnIssues.push({
          id: 'fib_stale',
          name: t('health.targetPriceName', null, '分析師目標價'),
          short: t('health.targetStaleShort', null, '目標價(舊快取)'),
          detail: t('health.targetStaleDetail', null, '分析師目標價目前使用過期快取資料')
        });
      }
    }

    // 5. Render Navbar overall health indicator
    const wrap = document.getElementById('navHealthWrap');
    const pill = document.getElementById('navHealthPill');
    const textEl = document.getElementById('navHealthText');
    const popover = document.getElementById('navHealthPopover');
    if (!wrap || !pill || !textEl || !popover) return;

    const allIssues = [
      ...criticalIssues.map((it) => ({ ...it, severity: 'critical' })),
      ...warnIssues.map((it) => ({ ...it, severity: 'warn' }))
    ];

    if (!allIssues.length) {
      wrap.hidden = true;
      popover.hidden = true;
      pill.setAttribute('aria-expanded', 'false');
      pill.classList.remove('is-warn', 'is-critical');
      return;
    }

    const isCritical = criticalIssues.length > 0;
    wrap.hidden = false;
    pill.classList.toggle('is-critical', isCritical);
    pill.classList.toggle('is-warn', !isCritical);

    const shown = allIssues.slice(0, 2).map((it) => it.short);
    const extra = allIssues.length - shown.length;
    textEl.textContent = extra > 0 ? `${shown.join(' · ')} +${extra}` : shown.join(' · ');
    pill.title = allIssues.map((it) => `• ${it.name}: ${it.detail}`).join('\n');

    const canStartQg = hm.qgCheckedOnce && !fc.qgOnline && !fc.qgStarting;
    popover.innerHTML = `
      <div class="nh-pop-head">
        <span>${escapeHtml(t('health.issuesTitle', { count: allIssues.length }, `系統與資料狀態 (${allIssues.length})`))}</span>
        <span>${escapeHtml(isCritical ? t('health.statusCritical', null, '異常/備援中') : t('health.statusStale', null, '資料偏舊'))}</span>
      </div>
      <div class="nh-pop-list">
        ${allIssues.map((it) => `
          <div class="nh-pop-item">
            <span class="nh-pop-dot ${it.severity === 'critical' ? 'is-critical' : 'is-warn'}"></span>
            <div class="nh-pop-body">
              <span class="nh-pop-name">${escapeHtml(it.name)}</span>
              <span class="nh-pop-detail">${escapeHtml(it.detail)}</span>
            </div>
          </div>
        `).join('')}
      </div>
      <div class="nh-pop-actions">
        ${canStartQg ? `<button type="button" class="nh-pop-btn" data-nh-action="start-qg">${escapeHtml(t('health.startModelBtn', null, '啟動模型'))}</button>` : ''}
        <button type="button" class="nh-pop-btn" data-nh-action="refresh">${escapeHtml(t('health.refreshDataBtn', null, '重整資料'))}</button>
      </div>
    `;
  }

  function renderActiveQuoteBar(asset) {
    const cls = asset.chg >= 0 ? 'up' : 'down';
    const sign = asset.chg >= 0 ? '+' : '';
    document.getElementById('activeQuoteBar').innerHTML = `
      <span class="aq-sym">${escapeHtml(asset.symbol)}</span>
      <span class="aq-name">${escapeHtml(assetDisplayName(asset))}</span>
      <b>${formatPrice(asset.stats.spot, asset.decimals, asset.tick)}</b>
      <span class="${cls}">${sign}${asset.chgPct.toFixed(2)}%</span>
    `;
  }

  function renderQuoteLoading(sym) {
    document.getElementById('activeQuoteBar').innerHTML = `
      <span class="aq-sym">${escapeHtml(sym)}</span>
      <span class="neu">…</span>
    `;
    document.getElementById('tsDailyK').textContent = '…';
    document.getElementById('tsWeeklyK').textContent = '…';
    document.getElementById('tsPriceDesc').textContent = '…';
  }

  function renderQuoteNotFound(sym) {
    document.getElementById('activeQuoteBar').innerHTML = `
      <span class="down">${escapeHtml(t('watchlist.notFound', { symbol: sym }, `查無標的 ${sym}`))}</span>
    `;
  }

  function updateWatchlistAddCurrentBtn() {
    const btn = document.getElementById('btnWatchlistAddCurrent');
    if (!btn) return;
    if (!state.symbol) {
      btn.disabled = true;
      btn.textContent = t('watchlist.addCurrent', null, '加入當前標的');
      return;
    }
    const exists = state.watchlist.some((it) => it.symbol === state.symbol);
    btn.disabled = false;
    btn.textContent = exists
      ? t('watchlist.inWatchlist', { symbol: state.symbol }, `${state.symbol} 已在自選`)
      : t('watchlist.addCurrentWithSymbol', { symbol: state.symbol }, `加入 ${state.symbol}`);
  }

  function renderEmptyWorkspace() {
    const grid = document.getElementById('workstationGrid');
    if (grid) grid.classList.add('is-empty');

    const input = document.getElementById('symbolInput');
    if (input) input.value = '';
    const aq = document.getElementById('activeQuoteBar');
    if (aq) aq.innerHTML = `<span class="neu">${escapeHtml(t('watchlist.emptyQuoteHint', null, '未選擇標的 · 請輸入代碼或從左側自選股選取'))}</span>`;

    ['dailySymbolTag', 'weeklySymbolTag', 'descSub'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = '--';
    });
    ['tsDailyK', 'tsWeeklyK', 'tsPriceDesc'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = '--';
    });
    const tsEntry = document.getElementById('tsEntry');
    if (tsEntry) tsEntry.textContent = '--:--:--';
    const tsFc = document.getElementById('tsForecast');
    if (tsFc) tsFc.textContent = '--:--:--';

    const dTag = document.getElementById('dailySimTag');
    const wTag = document.getElementById('weeklySimTag');
    if (dTag) dTag.hidden = true;
    if (wTag) wTag.hidden = true;

    const dOhlcv = document.getElementById('dailyOhlcv');
    const wOhlcv = document.getElementById('weeklyOhlcv');
    const noSymHtml = `<div class="ohlcv-row"><span class="neu">${escapeHtml(t('watchlist.noLoadedSymbol', null, '尚未載入標的'))}</span></div>`;
    if (dOhlcv) dOhlcv.innerHTML = noSymHtml;
    if (wOhlcv) wOhlcv.innerHTML = noSymHtml;

    const zStrip = document.getElementById('zscoreStrip');
    if (zStrip) zStrip.innerHTML = '';
    const pdNarr = document.getElementById('priceDescNarrative');
    if (pdNarr) {
      pdNarr.innerHTML = `<div class="pd-empty">${escapeHtml(t('watchlist.emptyDescGuide', null, '請於上方輸入標的或從左側自選股點選，載入後將自動產生現價、估值分位、日週 MACD 與預測情境摘要。'))}</div>`;
    }

    const fibBadge = document.getElementById('fibStatusBadge');
    if (fibBadge) {
      fibBadge.textContent = '--';
      fibBadge.className = 'fib-status-pill mono neutral';
    }
    const setTxt = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    setTxt('fibRecEntry', '--');
    setTxt('fibDistSpot', '');
    setTxt('fibRecMeta', '--');
    setTxt('fibAnchorRange', '--');
    setTxt('fibRangeMeta', '--');
    const stripEl = document.getElementById('fibLevelsStrip');
    if (stripEl) {
      stripEl.hidden = true;
      stripEl.innerHTML = '';
    }

    latestForecastPayload = null;
    updateForecastHeaderUI();
    const mcCanvas = document.getElementById('mcChartCanvas');
    if (mcCanvas) {
      const ctx = mcCanvas.getContext('2d');
      if (ctx) ctx.clearRect(0, 0, mcCanvas.width, mcCanvas.height);
    }

    updateWatchlistAddCurrentBtn();
    renderWatchlist();
    renderSidebarModelsPanel();
  }

  function updateSimTags(asset) {
    const isSim = !asset || asset.source !== 'live';
    const dTag = document.getElementById('dailySimTag');
    const wTag = document.getElementById('weeklySimTag');
    if (dTag) dTag.hidden = !isSim;
    if (wTag) wTag.hidden = !isSim;
  }

  const CNN_RATING_KEYS = {
    'extreme fear': ['macro.extremeFear', '極度恐懼'],
    fear: ['macro.fear', '恐懼'],
    neutral: ['macro.neutral', '中性'],
    greed: ['macro.greed', '貪婪'],
    'extreme greed': ['macro.extremeGreed', '極度貪婪']
  };

  const HD_STANCE_KEYS = {
    鹰: ['macro.hawk', '鷹'],
    偏鹰: ['macro.leanHawk', '偏鷹'],
    中性: ['macro.neutral', '中性'],
    偏鸽: ['macro.leanDove', '偏鴿'],
    鸽: ['macro.dove', '鴿']
  };

  function renderAllMacroCharts() {
    fgChart.render();
    hdChart.render();
    spreadChart.render();
    fxChart.render();
    tokenChart.render();
    refreshMacroInspector(false);
  }

  function renderMacroWidgets() {
    const macro = state.macroData || MACRO_SNAPSHOT;
    const loaded = Boolean(state.macroData);
    const emptyMsg = loaded ? t('charts.noDataShort', null, '暫無資料') : t('common.loading', null, '載入中…');

    // 1. CNN Fear & Greed
    const fg = macro.fearGreed || {};
    const fgValEl = document.getElementById('fgValue');
    const fgLabelEl = document.getElementById('fgLabel');
    const fgDeltaEl = document.getElementById('fgDelta');
    const tsFgEl = document.getElementById('tsFearGreed');
    const decileBar = document.getElementById('fgDecileBar');
    if (fg.ok && Number.isFinite(Number(fg.value))) {
      const val = Number(fg.value);
      const ratingKey = String(fg.rating || '').toLowerCase();
      const ratingEntry = CNN_RATING_KEYS[ratingKey];
      const ratingLoc = ratingEntry ? t(ratingEntry[0], null, ratingEntry[1]) : (fg.rating || '');
      if (fgValEl) fgValEl.textContent = val.toFixed(0);
      if (fgLabelEl) fgLabelEl.textContent = ratingLoc ? `${ratingLoc} · ${val.toFixed(1)}` : `${val.toFixed(1)} / 100`;
      if (fgDeltaEl) {
        if (Number.isFinite(Number(fg.delta1d))) {
          const d = Number(fg.delta1d);
          fgDeltaEl.textContent = `${d >= 0 ? '+' : ''}${d.toFixed(1)}`;
          fgDeltaEl.className = `pane-tag mono ${d >= 0 ? 'up' : 'down'}`;
        } else {
          fgDeltaEl.textContent = '--';
          fgDeltaEl.className = 'pane-tag mono';
        }
      }
      if (tsFgEl && fg.updatedAt) tsFgEl.textContent = fg.updatedAt;
      const fgPrev = document.getElementById('fgPrev');
      const fg1w = document.getElementById('fg1w');
      const fg1m = document.getElementById('fg1m');
      if (fgPrev) fgPrev.textContent = Number.isFinite(Number(fg.previousClose)) ? Number(fg.previousClose).toFixed(1) : '--';
      if (fg1w) fg1w.textContent = Number.isFinite(Number(fg.previous1w)) ? Number(fg.previous1w).toFixed(1) : '--';
      if (fg1m) fg1m.textContent = Number.isFinite(Number(fg.previous1m)) ? Number(fg.previous1m).toFixed(1) : '--';

      const activeCells = Math.round(val / 10);
      if (decileBar) {
        decileBar.innerHTML = Array.from({ length: 10 }, (_, i) => {
          let bg = '';
          if (i < activeCells) {
            bg = i < 3 ? 'var(--down)' : i < 6 ? 'var(--text-muted)' : 'var(--up)';
          }
          return `<div class="decile-cell" style="${bg ? `background:${bg};border-color:${bg};` : ''}"></div>`;
        }).join('');
      }
      if (Array.isArray(fg.series) && fg.series.length) {
        fgChart.setData(fg.series);
      } else {
        fgChart.setStatus(emptyMsg);
      }
    } else {
      if (fgValEl) fgValEl.textContent = '--';
      if (fgLabelEl) fgLabelEl.textContent = loaded ? t('macro.loadFail', null, '讀取失敗') : t('charts.loading', null, '載入中');
      if (fgDeltaEl) {
        fgDeltaEl.textContent = '--';
        fgDeltaEl.className = 'pane-tag mono';
      }
      if (decileBar) {
        decileBar.innerHTML = Array.from({ length: 10 }, () => '<div class="decile-cell"></div>').join('');
      }
      fgChart.setStatus(emptyMsg);
    }

    // 2. OCMacro Fed Hawk-Dove (-10 to +10)
    const hd = macro.hawkDove || {};
    const hdScoreEl = document.getElementById('hdScore');
    const hdBarEl = document.getElementById('hdBar');
    const hdMarkerEl = document.getElementById('hdMarker');
    const tsHdEl = document.getElementById('tsHawkDove');
    if (hd.ok && Number.isFinite(Number(hd.value))) {
      const val = Number(hd.value);
      const rawStance = String(hd.stance || '').trim();
      const stanceEntry = HD_STANCE_KEYS[rawStance];
      const stanceText = stanceEntry ? t(stanceEntry[0], null, stanceEntry[1]) : rawStance;
      const stance = stanceText ? ` ${stanceText}` : '';
      if (hdScoreEl) hdScoreEl.textContent = `${val >= 0 ? '+' : ''}${val.toFixed(2)}${stance}`;
      if (tsHdEl && hd.updatedAt) tsHdEl.textContent = hd.updatedAt;
      const clamped = Math.max(-10, Math.min(10, val));
      const pct = 50 + clamped * 5;
      if (hdBarEl) {
        if (clamped >= 0) {
          hdBarEl.style.left = '50%';
          hdBarEl.style.width = `${(clamped * 5).toFixed(1)}%`;
        } else {
          hdBarEl.style.left = `${(50 + clamped * 5).toFixed(1)}%`;
          hdBarEl.style.width = `${(Math.abs(clamped) * 5).toFixed(1)}%`;
        }
      }
      if (hdMarkerEl) hdMarkerEl.style.left = `${pct.toFixed(1)}%`;

      const hdFlowEl = document.getElementById('hdFlow');
      const hdDispEl = document.getElementById('hdDisp');
      const hdChgEl = document.getElementById('hdChg');
      if (hdFlowEl) hdFlowEl.textContent = Number.isFinite(Number(hd.flow)) ? `${Number(hd.flow) >= 0 ? '+' : ''}${Number(hd.flow).toFixed(2)}` : '--';
      if (hdDispEl) hdDispEl.textContent = Number.isFinite(Number(hd.dispersion)) ? Number(hd.dispersion).toFixed(2) : '--';
      if (hdChgEl) {
        if (Number.isFinite(Number(hd.changeSinceLastMeeting))) {
          const chg = Number(hd.changeSinceLastMeeting);
          hdChgEl.textContent = `${chg >= 0 ? '+' : ''}${chg.toFixed(2)}`;
          hdChgEl.className = chg >= 0 ? 'up' : 'down';
        } else {
          hdChgEl.textContent = '--';
          hdChgEl.className = '';
        }
      }
      if (Array.isArray(hd.series) && hd.series.length) {
        hdChart.setData(hd.series);
      } else {
        hdChart.setStatus(emptyMsg);
      }
    } else {
      if (hdScoreEl) hdScoreEl.textContent = '--';
      if (hdBarEl) {
        hdBarEl.style.left = '50%';
        hdBarEl.style.width = '0%';
      }
      if (hdMarkerEl) hdMarkerEl.style.left = '50%';
      hdChart.setStatus(emptyMsg);
    }

    // 3. US 10Y-2Y Spread + USD/TWD
    const sp = macro.spread10y2y || {};
    const fx = macro.usdtwd || {};
    const tsSpEl = document.getElementById('tsSpread');
    if (tsSpEl && (sp.updatedAt || fx.updatedAt)) {
      tsSpEl.textContent = sp.updatedAt || fx.updatedAt;
    }

    const spValEl = document.getElementById('spreadVal');
    const spDeltaEl = document.getElementById('spreadDelta');
    const spNoteEl = document.getElementById('spreadYieldNote');
    if (sp.ok && Number.isFinite(Number(sp.valueBps))) {
      const bps = Number(sp.valueBps);
      if (spValEl) spValEl.textContent = `${bps >= 0 ? '+' : ''}${bps.toFixed(1)} bp`;
      if (spDeltaEl) {
        if (Number.isFinite(Number(sp.deltaBps))) {
          const d = Number(sp.deltaBps);
          spDeltaEl.textContent = `${d >= 0 ? '+' : ''}${d.toFixed(1)}`;
          spDeltaEl.className = d >= 0 ? 'up' : 'down';
        } else {
          spDeltaEl.textContent = '--';
          spDeltaEl.className = 'neu';
        }
      }
      if (spNoteEl && Number.isFinite(Number(sp.y10)) && Number.isFinite(Number(sp.y2))) {
        spNoteEl.textContent = `10Y ${Number(sp.y10).toFixed(2)}% · 2Y ${Number(sp.y2).toFixed(2)}%`;
      }
      if (Array.isArray(sp.series) && sp.series.length) {
        spreadChart.setData(sp.series);
      } else {
        spreadChart.setStatus(emptyMsg);
      }
    } else {
      if (spValEl) spValEl.textContent = '--';
      if (spDeltaEl) {
        spDeltaEl.textContent = '--';
        spDeltaEl.className = 'neu';
      }
      if (spNoteEl) spNoteEl.textContent = '10Y -- · 2Y --';
      spreadChart.setStatus(emptyMsg);
    }

    const fxValEl = document.getElementById('fxVal');
    const fxDeltaEl = document.getElementById('fxDelta');
    if (fx.ok && Number.isFinite(Number(fx.spot))) {
      if (fxValEl) fxValEl.textContent = Number(fx.spot).toFixed(3);
      if (fxDeltaEl) {
        if (Number.isFinite(Number(fx.chgPct))) {
          const pct = Number(fx.chgPct);
          fxDeltaEl.textContent = `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`;
          fxDeltaEl.className = pct >= 0 ? 'up' : 'down';
        } else {
          fxDeltaEl.textContent = '--';
          fxDeltaEl.className = 'neu';
        }
      }
      if (Array.isArray(fx.series) && fx.series.length) {
        fxChart.setData(fx.series);
      } else {
        fxChart.setStatus(emptyMsg);
      }
    } else {
      if (fxValEl) fxValEl.textContent = '--';
      if (fxDeltaEl) {
        fxDeltaEl.textContent = '--';
        fxDeltaEl.className = 'neu';
      }
      fxChart.setStatus(emptyMsg);
    }

    // 4. OpenRouter Global Token Usage
    const tok = macro.openrouterTokens || {};
    const tokWeeklyEl = document.getElementById('tokWeekly');
    const tokWowEl = document.getElementById('tokWow');
    const tok4wEl = document.getElementById('tok4w');
    const tokTopEl = document.getElementById('tokTop');
    const tsTokEl = document.getElementById('tsToken');
    if (tok.ok && Number.isFinite(Number(tok.totalTrillions))) {
      if (tokWeeklyEl) tokWeeklyEl.textContent = t('macro.weeklyTokens', { val: Number(tok.totalTrillions).toFixed(1) }, `${Number(tok.totalTrillions).toFixed(1)}T/週`);
      if (tsTokEl && tok.updatedAt) tsTokEl.textContent = tok.updatedAt;
      if (tokWowEl) {
        if (Number.isFinite(Number(tok.wowPct))) {
          const w = Number(tok.wowPct);
          tokWowEl.textContent = t('macro.weeklyWow', { val: `${w >= 0 ? '+' : ''}${w.toFixed(1)}` }, `週變 ${w >= 0 ? '+' : ''}${w.toFixed(1)}%`);
          tokWowEl.className = `tok-wow ${w >= 0 ? 'up' : 'down'}`;
        } else {
          tokWowEl.textContent = '--';
          tokWowEl.className = 'tok-wow neu';
        }
      }
      if (tok4wEl) {
        if (Number.isFinite(Number(tok.fourWeekPct))) {
          const fw = Number(tok.fourWeekPct);
          tok4wEl.textContent = `${fw >= 0 ? '+' : ''}${fw.toFixed(1)}%`;
          tok4wEl.className = fw >= 0 ? 'up' : 'down';
        } else {
          tok4wEl.textContent = '--';
          tok4wEl.className = '';
        }
      }
      if (tokTopEl) {
        tokTopEl.textContent = tok.topAuthor && tok.topSharePct !== null
          ? `${tok.topAuthor} ${Number(tok.topSharePct).toFixed(0)}%`
          : '--';
      }
      if (Array.isArray(tok.series) && tok.series.length) {
        tokenChart.setData(tok.series);
      } else {
        tokenChart.setStatus(emptyMsg);
      }
    } else {
      if (tokWeeklyEl) tokWeeklyEl.textContent = '--';
      if (tokWowEl) {
        tokWowEl.textContent = '--';
        tokWowEl.className = 'tok-wow neu';
      }
      if (tok4wEl) tok4wEl.textContent = '--';
      if (tokTopEl) tokTopEl.textContent = '--';
      tokenChart.setStatus(emptyMsg);
    }

    refreshMacroInspector(true);
  }

  function renderTickerStrip() {
    const strip = document.getElementById('tickerStrip');
    strip.innerHTML = ASSET_CONFIGS.map((cfg) => {
      const a = ASSETS[cfg.symbol];
      const showPrice = a && (a.source === 'live' || state.offlineMode);
      const showSpark = a && (a.hasLiveSpark || state.offlineMode);
      const wCls = a && a.weekChgPct >= 0 ? 'up' : 'down';
      const mCls = a && a.monthChgPct >= 0 ? 'up' : 'down';
      const wSign = a && a.weekChgPct >= 0 ? '+' : '';
      const mSign = a && a.monthChgPct >= 0 ? '+' : '';
      const activeCls = cfg.symbol === state.symbol ? 'active' : '';
      const priceText = showPrice ? formatPrice(a.stats.spot, a.decimals, a.tick) : '…';
      const wLbl = escapeHtml(t('crossAsset.weekShort', null, '週'));
      const mLbl = escapeHtml(t('crossAsset.monthShort', null, '月'));
      const wmHtml = showSpark
        ? `<span class="${wCls}"><i>${wLbl}</i>${wSign}${a.weekChgPct.toFixed(1)}%</span>
           <span class="${mCls}"><i>${mLbl}</i>${mSign}${a.monthChgPct.toFixed(1)}%</span>`
        : `<span class="neu"><i>${wLbl}</i>--</span><span class="neu"><i>${mLbl}</i>--</span>`;
      return `
        <button type="button" class="ticker-cell ${activeCls}" data-sym="${cfg.symbol}">
          <div class="tk-row-top">
            <span class="tk-left">
              <span class="tk-code">${cfg.symbol}</span>
              <span class="tk-name">${escapeHtml(assetDisplayName(cfg))}</span>
            </span>
            <span class="tk-price">${priceText}</span>
          </div>
          <div class="tk-row-bot">
            <canvas class="tk-spark" data-spark-sym="${cfg.symbol}"></canvas>
            <span class="tk-wm">${wmHtml}</span>
          </div>
        </button>
      `;
    }).join('');

    strip.querySelectorAll('.ticker-cell').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectSymbol(btn.dataset.sym);
      });
    });

    renderAllMiniSparklines();
  }

  function renderAllMiniSparklines() {
    document.querySelectorAll('.tk-spark').forEach((canvas) => {
      const sym = canvas.dataset.sparkSym;
      const a = ASSETS[sym];
      if (!a || (!a.hasLiveSpark && !state.offlineMode)) return;
      renderMiniWeeklySparkline(canvas, a.weekly, a.weekChgPct >= 0);
    });
  }

  let resetBossTransientState = null;

  async function selectSymbol(rawInput, opts = {}) {
    if (state.activeView === 'portfolio') {
      setActiveView('terminal');
    }
    const norm = normalizeSymbolInput(rawInput);
    if (!norm) return;
    document.getElementById('symbolDropdown').hidden = true;
    const seq = ++activeLoadSeq;
    const prevSymbol = state.symbol;
    const keepPendingCharts = Boolean(opts.keepPendingCharts && pendingChartRestore);
    renderQuoteLoading(norm);

    const finishLoad = () => {
      state.dailyHovering = false;
      const grid = document.getElementById('workstationGrid');
      if (grid) grid.classList.remove('is-empty');
      if (typeof resetBossTransientState === 'function') {
        resetBossTransientState();
      }
      renderAll();
      updateWatchlistAddCurrentBtn();
      renderWatchlist();
      renderSidebarModelsPanel();
      if (pendingChartRestore) {
        const snapCharts = pendingChartRestore;
        pendingChartRestore = null;
        if (snapCharts.daily && typeof dailyChart.importState === 'function') {
          dailyChart.importState(snapCharts.daily);
        }
        if (snapCharts.weekly && typeof weeklyChart.importState === 'function') {
          weeklyChart.importState(snapCharts.weekly);
        }
        syncChartUiButtonsFromCharts();
      }
      const loaded = ASSETS[state.symbol];
      if (loaded) {
        loadFundamentals(loaded);
        loadMarginBalance(loaded);
      }
      evaluateAndRenderHealth();
      if (window.WatchlistNews && typeof window.WatchlistNews.onActiveSymbolChanged === 'function') {
        window.WatchlistNews.onActiveSymbolChanged(state.symbol);
      }
    };

    const res = await fetchLiveChartAsset(norm);
    if (seq !== activeLoadSeq) return;

    if (res.ok) {
      state.offlineMode = false;
      state.hasLoadedOnce = true;
      state.healthMeta.assetFetchedAtMs = Date.now();
      state.healthMeta.fundamentalsMeta = null;
      state.healthMeta.fibMeta = null;
      const changed = prevSymbol !== res.symbol;
      state.symbol = res.symbol;
      localStorage.setItem('qt_symbol', res.symbol);
      const input = document.getElementById('symbolInput');
      if (input) {
        input.value = res.symbol;
        input.blur();
      }
      if (changed && !keepPendingCharts) {
        dailyChart.clearDrawings();
        weeklyChart.clearDrawings();
        closeAllForecastStreams();
      } else if (changed) {
        closeAllForecastStreams();
      }
      finishLoad();
      const loadedAsset = ASSETS[state.symbol];
      if (loadedAsset) {
        maybeAutoStreamForecast(loadedAsset);
      }
      return;
    }

    if (res.notFound) {
      state.offlineMode = false;
      renderQuoteNotFound(res.symbol || norm);
      const existing = ASSETS[state.symbol];
      if (existing && state.hasLoadedOnce) {
        document.getElementById('tsDailyK').textContent = existing.updatedAt;
        document.getElementById('tsWeeklyK').textContent = existing.updatedAt;
        document.getElementById('tsPriceDesc').textContent = existing.updatedAt;
      }
      return;
    }

    // Server unreachable: fallback to local synthetic data, clearly marked with SIM tag
    state.offlineMode = true;
    state.hasLoadedOnce = true;
    const fallbackSym = resolveSymbol(norm) || '2330.TW';
    const changed = prevSymbol !== fallbackSym;
    state.symbol = fallbackSym;
    localStorage.setItem('qt_symbol', fallbackSym);
    const input = document.getElementById('symbolInput');
    if (input) {
      input.value = fallbackSym;
      input.blur();
    }
    if (changed && !keepPendingCharts) {
      dailyChart.clearDrawings();
      weeklyChart.clearDrawings();
      closeAllForecastStreams();
    } else if (changed) {
      closeAllForecastStreams();
    }
    finishLoad();
  }

  async function hydrateCrossAssetsAndMacro() {
    const stripSyms = ASSET_CONFIGS.map((c) => c.symbol);
    const [quoteRes, macroRes] = await Promise.all([
      fetchLiveQuotes(stripSyms),
      fetchLiveMacro()
    ]);

    if (macroRes.ok) {
      state.macroData = macroRes.data;
      state.healthMeta.macroOk = true;
      state.healthMeta.macroFetchedAtMs = Date.now();
      renderMacroWidgets();
    } else {
      state.healthMeta.macroOk = false;
      state.macroData = {
        fearGreed: { ok: false },
        hawkDove: { ok: false },
        spread10y2y: { ok: false },
        usdtwd: { ok: false },
        openrouterTokens: { ok: false }
      };
      renderMacroWidgets();
    }

    if (quoteRes.ok) {
      state.offlineMode = false;
      state.healthMeta.quotesOk = true;
      state.healthMeta.quotesFetchedAtMs = Date.now();
      quoteRes.quotes.forEach((q) => {
        applyLiveQuotePatch(q.symbol, q);
      });
      document.getElementById('tsCrossAsset').textContent = nowHMS();
      renderTickerStrip();
      evaluateAndRenderHealth();

      await Promise.all(
        stripSyms.map(async (sym) => {
          const cur = ASSETS[sym];
          if (cur && cur.hasFullHistory && cur.source === 'live') return;
          await fetchCrossAssetHistory(sym);
        })
      );
      document.getElementById('tsCrossAsset').textContent = nowHMS();
      renderTickerStrip();
      evaluateAndRenderHealth();
    } else {
      state.healthMeta.quotesOk = false;
      if (state.offlineMode) {
        renderTickerStrip();
      }
      evaluateAndRenderHealth();
    }
  }

  function updateOhlcv(kind, entry, asset) {
    const el = document.getElementById(kind === 'daily' ? 'dailyOhlcv' : 'weeklyOhlcv');
    const cfg = state[kind];
    const list = kind === 'daily'
      ? asset.daily
      : (state.secondaryTf === 'monthly' ? asset.monthly : asset.weekly);
    if (!list || !list.length) return;
    const idx = list.length - 1;
    const b = entry ? entry.bar : list[idx];
    const p = entry ? entry.prev : list[Math.max(0, idx - 1)];

    const vmaF = entry
      ? entry.vmaFast
      : calcVolSMA(list, cfg.vmaFast)[idx];
    const vmaS = entry
      ? entry.vmaSlow
      : calcVolSMA(list, cfg.vmaSlow)[idx];
    const rsiVal = entry
      ? entry.rsi
      : calcRSI(list, cfg.rsiPeriod)[idx];

    let difVal = entry ? entry.dif : null;
    let deaVal = entry ? entry.dea : null;
    let histVal = entry ? entry.hist : null;
    if (!entry && cfg.showMACD) {
      const m = calcMACD(list, cfg.macdFast, cfg.macdSlow, cfg.macdSignal);
      difVal = m.dif[idx];
      deaVal = m.dea[idx];
      histVal = m.hist[idx];
    }

    const diffPct = p && p.close ? ((b.close - p.close) / p.close) * 100 : 0;
    const barCls = b.close >= b.open ? 'up' : 'down';
    const chgCls = diffPct >= 0 ? 'up' : 'down';
    const sign = diffPct >= 0 ? '+' : '';
    const d = asset.decimals;
    const tk = asset.tick;
    const rsiHtml = cfg.showRSI
      ? `<span><i class="vma-dot" style="background:var(--ma3)"></i>RSI${cfg.rsiPeriod} <b>${rsiVal !== null && rsiVal !== undefined ? rsiVal.toFixed(1) : '--'}</b></span>`
      : '';
    const macdHtml = cfg.showMACD
      ? `<span>MACD <b>${difVal !== null && difVal !== undefined ? difVal.toFixed(2) : '--'}/${deaVal !== null && deaVal !== undefined ? deaVal.toFixed(2) : '--'}</b> <b class="${histVal >= 0 ? 'up' : 'down'}">${histVal !== null && histVal !== undefined ? (histVal >= 0 ? '+' : '') + histVal.toFixed(2) : ''}</b></span>`
      : '';

    el.innerHTML = `
      <div class="ohlcv-row">
        <span>${b.date}</span>
        <span>O <b>${formatPrice(b.open, d, tk)}</b></span>
        <span>H <b>${formatPrice(b.high, d, tk)}</b></span>
        <span>L <b>${formatPrice(b.low, d, tk)}</b></span>
        <span>C <b class="${barCls}" data-ohlcv="c">${formatPrice(b.close, d, tk)}</b></span>
        <span class="${chgCls}" data-ohlcv="chg">${sign}${diffPct.toFixed(2)}%</span>
      </div>
      <div class="ohlcv-row">
        <span>V <b data-ohlcv="v">${formatVolume(b.volume)}</b></span>
        <span><i class="vma-dot" style="background:var(--ma1)"></i>VMA${cfg.vmaFast} <b>${vmaF ? formatVolume(vmaF) : '--'}</b></span>
        <span><i class="vma-dot" style="background:var(--ma2)"></i>VMA${cfg.vmaSlow} <b>${vmaS ? formatVolume(vmaS) : '--'}</b></span>
        ${macdHtml}
        ${rsiHtml}
      </div>
    `;
  }

  function _describeMacdState(bars, cfg) {
    if (!Array.isArray(bars) || bars.length < 28) return escapeHtml(t('narrative.macdInsufficient', null, '資料不足'));
    const m = calcMACD(bars, cfg.macdFast || 12, cfg.macdSlow || 26, cfg.macdSignal || 9);
    const i = bars.length - 1;
    const dif = m.dif[i];
    const dea = m.dea[i];
    const hist = m.hist[i];
    const prevHist = m.hist[i - 1];
    if (!Number.isFinite(dif) || !Number.isFinite(dea) || !Number.isFinite(hist)) return escapeHtml(t('narrative.macdInsufficient', null, '資料不足'));

    const axis = dif >= 0 && dea >= 0
      ? t('narrative.axisAbove', null, '零軸上')
      : dif < 0 && dea < 0
        ? t('narrative.axisBelow', null, '零軸下')
        : t('narrative.axisNear', null, '零軸附近');
    let momentum = '';
    if (Number.isFinite(prevHist)) {
      if (prevHist <= 0 && hist > 0) momentum = t('narrative.goldenCross', null, '金叉翻多');
      else if (prevHist >= 0 && hist < 0) momentum = t('narrative.deathCross', null, '死叉轉空');
      else if (hist >= 0) momentum = hist >= prevHist ? t('narrative.bullExpand', null, '多頭增強') : t('narrative.bullFade', null, '多頭收斂');
      else momentum = hist <= prevHist ? t('narrative.bearExpand', null, '空頭擴大') : t('narrative.bearFade', null, '空頭收斂');
    } else {
      momentum = hist >= 0 ? t('narrative.biasBull', null, '偏多') : t('narrative.biasBear', null, '偏空');
    }
    const cls = hist >= 0 ? 'up' : 'down';
    const sign = hist >= 0 ? '+' : '';
    const detail = escapeHtml(
      t('narrative.macdDetail', { axis: '__AXIS__', momentum: '__MOM__', hist: '__HIST__' }, '{axis}{momentum}（柱 {hist}）')
    )
      .replace('__AXIS__', escapeHtml(axis))
      .replace('__MOM__', `<span class="${cls}">${escapeHtml(momentum)}</span>`)
      .replace('__HIST__', `<span class="pd-hl ${cls}">${sign}${hist.toFixed(2)}</span>`);
    return detail;
  }

  function _computePeSummary(asset, spot) {
    const manualEps = Number(state.daily && state.daily.manualEps) || 0;
    const ttmEps = manualEps > 0
      ? manualEps
      : (Number.isFinite(Number(asset.ttmEps)) && Number(asset.ttmEps) > 0
        ? Number(asset.ttmEps)
        : (Number.isFinite(Number(asset.liveTrailingPe)) && Number(asset.liveTrailingPe) > 0
          ? spot / Number(asset.liveTrailingPe)
          : null));
    const fwdEps = manualEps > 0
      ? manualEps
      : (Number.isFinite(Number(asset.fwdEps)) && Number(asset.fwdEps) > 0 ? Number(asset.fwdEps) : null);

    const curPe = Number.isFinite(Number(asset.liveTrailingPe)) && Number(asset.liveTrailingPe) > 0
      ? Number(asset.liveTrailingPe)
      : (ttmEps ? spot / ttmEps : null);
    const fwdPe = Number.isFinite(Number(asset.liveForwardPe)) && Number(asset.liveForwardPe) > 0
      ? Number(asset.liveForwardPe)
      : (fwdEps ? spot / fwdEps : null);

    if (!curPe || !ttmEps || !Array.isArray(asset.daily) || !asset.daily.length) {
      return { hasPe: false, curPe: null, fwdPe: null, avgPe: null, pctRank: null };
    }

    const peHist = [];
    for (let i = 0; i < asset.daily.length; i++) {
      const c = Number(asset.daily[i].close);
      if (Number.isFinite(c) && c > 0) {
        peHist.push(c / ttmEps);
      }
    }
    if (!peHist.length) {
      return { hasPe: false, curPe, fwdPe, avgPe: null, pctRank: null };
    }
    const avgPe = peHist.reduce((a, b) => a + b, 0) / peHist.length;
    const leCount = peHist.filter((v) => v <= curPe).length;
    const pctRank = (leCount / peHist.length) * 100;
    return { hasPe: true, curPe, fwdPe, avgPe, pctRank };
  }

  function _peZoneLabel(pctRank) {
    if (!Number.isFinite(pctRank)) return '';
    if (pctRank < 20) return t('narrative.zoneUndervalued', null, '低估區');
    if (pctRank < 40) return t('narrative.zoneModLow', null, '合理偏低');
    if (pctRank <= 60) return t('narrative.zoneFair', null, '合理中樞');
    if (pctRank <= 80) return t('narrative.zoneModHigh', null, '偏高區間');
    return t('narrative.zoneOvervalued', null, '高估區');
  }

  function _fmtSignedPctHtml(pct) {
    if (!Number.isFinite(pct)) return '<span class="pd-hl neu">--</span>';
    const cls = pct >= 0 ? 'up' : 'down';
    const sign = pct >= 0 ? '+' : '';
    return `<span class="pd-hl ${cls}">${sign}${pct.toFixed(2)}%</span>`;
  }

  function _describeForecastSentence(asset, d, tk) {
    const fc = state.forecast;
    const horizon = state.mcHorizon || 30;
    const fmtP = (p) => (Number.isFinite(Number(p)) ? formatPrice(Number(p), d, tk) : '--');
    const getRow = (sum, key) => (Array.isArray(sum) ? sum.find((r) => r.key === key) : null);

    if (!fc.useMcFallback && latestForecastPayload && latestForecastPayload.mode === 'qg' && latestForecastPayload.groups) {
      const groups = latestForecastPayload.groups;
      const focusKey = groups[fc.activeGroup] && groups[fc.activeGroup].activeCount > 0 ? fc.activeGroup : 'composite';
      const focusGrp = groups[focusKey];
      if (focusGrp && focusGrp.activeCount > 0 && Array.isArray(focusGrp.summary) && focusGrp.summary.length) {
        const p50 = getRow(focusGrp.summary, 'P50');
        const p90 = getRow(focusGrp.summary, 'P90');
        const p10 = getRow(focusGrp.summary, 'P10');
        const grpName = getGroupDisplayLabel(focusKey, focusGrp.label || '綜合');

        let compareHtml = '';
        const techGrp = groups.tech;
        const macroGrp = groups.macro;
        if (techGrp && techGrp.activeCount > 0 && macroGrp && macroGrp.activeCount > 0) {
          const t50 = getRow(techGrp.summary, 'P50');
          const m50 = getRow(macroGrp.summary, 'P50');
          if (t50 && m50) {
            compareHtml = escapeHtml(
              t('narrative.fcGroupCompare', { t50: '__T50__', t50Pct: '__T50PCT__', m50: '__M50__', m50Pct: '__M50PCT__' }, '；分組對比方面，K棒組 P50 為 {t50}（{t50Pct}），總經組 P50 為 {m50}（{m50Pct}）')
            )
              .replace('__T50__', `<span class="pd-hl">${escapeHtml(fmtP(t50.price))}</span>`)
              .replace('__T50PCT__', _fmtSignedPctHtml(t50.pct))
              .replace('__M50__', `<span class="pd-hl">${escapeHtml(fmtP(m50.price))}</span>`)
              .replace('__M50PCT__', _fmtSignedPctHtml(m50.pct));
          }
        }

        return escapeHtml(
          t(
            'narrative.fcQuantGlass',
            {
              horizon: '__HOR__',
              group: '__GRP__',
              count: String(focusGrp.activeCount),
              p50: '__P50__',
              p50Pct: '__P50PCT__',
              p90: '__P90__',
              p90Pct: '__P90PCT__',
              p10: '__P10__',
              p10Pct: '__P10PCT__',
              compare: '__CMP__'
            },
            '未來 {horizon} 日（QuantGlass {group}，{count} 模）：中性情境 P50 看 {p50}（{p50Pct}），樂觀 P90 上看 {p90}（{p90Pct}），保守 P10 下看 {p10}（{p10Pct}）{compare}。'
          )
        )
          .replace('__HOR__', `<span class="pd-hl">${escapeHtml(String(horizon))}</span>`)
          .replace('__GRP__', escapeHtml(grpName))
          .replace('__P50__', `<span class="pd-hl">${escapeHtml(fmtP(p50 && p50.price))}</span>`)
          .replace('__P50PCT__', _fmtSignedPctHtml(p50 && p50.pct))
          .replace('__P90__', `<span class="pd-hl">${escapeHtml(fmtP(p90 && p90.price))}</span>`)
          .replace('__P90PCT__', _fmtSignedPctHtml(p90 && p90.pct))
          .replace('__P10__', `<span class="pd-hl">${escapeHtml(fmtP(p10 && p10.price))}</span>`)
          .replace('__P10PCT__', _fmtSignedPctHtml(p10 && p10.pct))
          .replace('__CMP__', compareHtml);
      }
    }

    if (latestForecastPayload && Array.isArray(latestForecastPayload.summary) && latestForecastPayload.summary.length) {
      const p50 = getRow(latestForecastPayload.summary, 'P50');
      const p90 = getRow(latestForecastPayload.summary, 'P90');
      const p10 = getRow(latestForecastPayload.summary, 'P10');
      const volLbl = (state.mcVolMode || 'hv20').toUpperCase();
      return escapeHtml(
        t(
          'narrative.fcLocalMc',
          {
            horizon: '__HOR__',
            vol: '__VOL__',
            p50: '__P50__',
            p50Pct: '__P50PCT__',
            p90: '__P90__',
            p90Pct: '__P90PCT__',
            p10: '__P10__',
            p10Pct: '__P10PCT__'
          },
          '未來 {horizon} 日（本地 MC・{vol}）：中性情境 P50 預估 {p50}（{p50Pct}），樂觀 P90 上看 {p90}（{p90Pct}），保守 P10 下看 {p10}（{p10Pct}）。'
        )
      )
        .replace('__HOR__', `<span class="pd-hl">${escapeHtml(String(horizon))}</span>`)
        .replace('__VOL__', escapeHtml(volLbl))
        .replace('__P50__', `<span class="pd-hl">${escapeHtml(fmtP(p50 && p50.price))}</span>`)
        .replace('__P50PCT__', _fmtSignedPctHtml(p50 && p50.pct))
        .replace('__P90__', `<span class="pd-hl">${escapeHtml(fmtP(p90 && p90.price))}</span>`)
        .replace('__P90PCT__', _fmtSignedPctHtml(p90 && p90.pct))
        .replace('__P10__', `<span class="pd-hl">${escapeHtml(fmtP(p10 && p10.price))}</span>`)
        .replace('__P10PCT__', _fmtSignedPctHtml(p10 && p10.pct));
    }

    return escapeHtml(
      t('narrative.fcCalculating', { horizon: '__HOR__' }, '未來 {horizon} 日預測情境計算中…')
    ).replace('__HOR__', `<span class="pd-hl">${escapeHtml(String(horizon))}</span>`);
  }

  async function loadFundamentals(asset) {
    if (!asset || typeof fetchFundamentals !== 'function') return;
    if (fundamentalsCache.has(asset.symbol)) {
      const cached = fundamentalsCache.get(asset.symbol);
      state.healthMeta.fundamentalsMeta = cached
        ? { symbol: asset.symbol, isFallback: Boolean(cached.isFallback), isStaleCache: Boolean(cached.isStaleCache) }
        : null;
      if (cached && cached.available) {
        asset.liveTrailingPe = cached.trailingPE;
        asset.liveForwardPe = cached.forwardPE;
        asset.livePriceToBook = cached.priceToBook;
        if (!asset.ttmEps && cached.trailingEps) asset.ttmEps = cached.trailingEps;
        if (!asset.fwdEps && cached.forwardEps) asset.fwdEps = cached.forwardEps;
        if (!asset.bvps && cached.bookValue) asset.bvps = cached.bookValue;
        if (state.symbol === asset.symbol) {
          renderPriceDesc(asset);
          if (state.daily.showPE || state.daily.showPB) renderDailyChart(asset, true);
          if (state.weekly.showPE || state.weekly.showPB) renderWeeklyChart(asset, true);
        }
      }
      evaluateAndRenderHealth();
      return;
    }

    const seq = ++fundamentalsReqSeq;
    const res = await fetchFundamentals(asset.symbol);
    if (!res || !res.ok) return;
    fundamentalsCache.set(asset.symbol, res);
    if (seq !== fundamentalsReqSeq || state.symbol !== asset.symbol) return;
    state.healthMeta.fundamentalsMeta = {
      symbol: asset.symbol,
      isFallback: Boolean(res.isFallback),
      isStaleCache: Boolean(res.isStaleCache)
    };
    if (res.available) {
      asset.liveTrailingPe = res.trailingPE;
      asset.liveForwardPe = res.forwardPE;
      asset.livePriceToBook = res.priceToBook;
      if (!asset.ttmEps && res.trailingEps) asset.ttmEps = res.trailingEps;
      if (!asset.fwdEps && res.forwardEps) asset.fwdEps = res.forwardEps;
      if (!asset.bvps && res.bookValue) asset.bvps = res.bookValue;
      renderPriceDesc(asset);
      if (state.daily.showPE || state.daily.showPB) renderDailyChart(asset, true);
      if (state.weekly.showPE || state.weekly.showPB) renderWeeklyChart(asset, true);
    }
    evaluateAndRenderHealth();
  }

  async function loadMarginBalance(asset) {
    if (!asset || typeof fetchMarginBalance !== 'function') return;
    if (marginCache.has(asset.symbol)) {
      asset.marginPayload = marginCache.get(asset.symbol);
      if (state.symbol === asset.symbol && state.daily.showMargin) {
        renderDailyChart(asset, true);
      }
      return;
    }

    asset.marginPayload = { loading: true };
    if (state.symbol === asset.symbol && state.daily.showMargin) {
      renderDailyChart(asset, true);
    }

    const seq = ++marginReqSeq;
    const res = await fetchMarginBalance(asset.symbol);
    if (!res || typeof res !== 'object') return;
    marginCache.set(asset.symbol, res);
    asset.marginPayload = res;
    if (seq !== marginReqSeq || state.symbol !== asset.symbol) return;
    if (state.daily.showMargin) {
      renderDailyChart(asset, true);
    }
  }

  function renderPriceDesc(asset) {
    if (!asset || !Array.isArray(asset.daily) || !asset.daily.length) return;
    const s = computeQuantStats(asset.daily, state.descSample);
    const d = asset.decimals;
    const tk = asset.tick;
    const subEl = document.getElementById('descSub');
    if (subEl) subEl.textContent = asset.symbol;

    const zCls = Math.abs(s.vwapZ) >= 1.5 ? 'accent-val' : '';
    const zStrip = document.getElementById('zscoreStrip');
    if (zStrip) {
      zStrip.innerHTML = `
        <div class="z-item">
          <span class="z-k">HV 20D</span>
          <span class="z-v">${s.hv20.toFixed(1)}%</span>
          <span class="z-m">60D ${s.hv60.toFixed(1)}%</span>
        </div>
        <div class="z-item">
          <span class="z-k">ATR 14D</span>
          <span class="z-v">${formatPrice(s.atr14, d, tk)}</span>
          <span class="z-m">${s.atrPct.toFixed(2)}%</span>
        </div>
        <div class="z-item" data-spot-sensitive="1">
          <span class="z-k">VWAP(20) σ</span>
          <span class="z-v ${zCls}">${s.vwapZ >= 0 ? '+' : ''}${s.vwapZ.toFixed(2)}σ</span>
          <span class="z-m">${formatPrice(s.vwap20, d, tk)}</span>
        </div>
        <div class="z-item" data-spot-sensitive="1">
          <span class="z-k">${escapeHtml(t('narrative.sampleRank', { n: s.sampleSize }, `${s.sampleSize}D 分位`))}</span>
          <span class="z-v">${s.rangePct.toFixed(1)}%</span>
          <span class="z-m">${formatPrice(s.lo120, d, tk)}–${formatPrice(s.hi120, d, tk)}</span>
        </div>
      `;
    }

    const spotStr = formatPrice(s.spot, d, tk);
    const dayPctHtml = _fmtSignedPctHtml(asset.chgPct);
    const weekPctHtml = _fmtSignedPctHtml(asset.weekChgPct);
    const monthPctHtml = _fmtSignedPctHtml(asset.monthChgPct);

    // Entry distance clause
    let entryClauseHtml = escapeHtml(t('narrative.entryPending', null, '參考開倉價尚待計算'));
    if (activeFibData && activeFibData.symbol === asset.symbol) {
      if (activeFibData.status === 'ok' && Number.isFinite(Number(activeFibData.recommended_entry_price))) {
        const recP = Number(activeFibData.recommended_entry_price);
        const dist = Number(activeFibData.distance_to_spot_pct);
        const diffAbs = s.spot - recP;
        const diffStr = formatPrice(Math.abs(diffAbs), d, tk);
        const distStr = Math.abs(dist).toFixed(2);
        const relHtml = diffAbs >= 0
          ? escapeHtml(t('narrative.aboveEntry', { diff: '__DIFF__', dist: '__DIST__' }, '現價高於開倉價 {diff}（距開倉 {dist}%）'))
              .replace('__DIFF__', `<span class="pd-hl up">+${escapeHtml(diffStr)}</span>`)
              .replace('__DIST__', `<span class="pd-hl">${escapeHtml(distStr)}</span>`)
          : escapeHtml(t('narrative.belowEntry', { diff: '__DIFF__', dist: '__DIST__' }, '現價低於開倉價 {diff}（距開倉 {dist}%）'))
              .replace('__DIFF__', `<span class="pd-hl down">-${escapeHtml(diffStr)}</span>`)
              .replace('__DIST__', `<span class="pd-hl">${escapeHtml(distStr)}</span>`);
        entryClauseHtml = escapeHtml(t('narrative.entrySummary', { price: '__PRICE__', rel: '__REL__' }, '參考開倉價 {price}，{rel}'))
          .replace('__PRICE__', `<span class="pd-hl">${escapeHtml(formatPrice(recP, d, tk))}</span>`)
          .replace('__REL__', relHtml);
      } else if (activeFibData.status === 'needs_target') {
        entryClauseHtml = escapeHtml(t('narrative.noAnalystTarget', null, '尚無分析師目標價（可於上方手動填入以推算開倉價）'));
      } else if (activeFibData.status === 'invalid_range') {
        entryClauseHtml = escapeHtml(t('narrative.targetMustExceedBase', null, '目標價須高於起漲價位方可計算開倉價'));
      }
    }

    // PE & percentile clause
    const peInfo = _computePeSummary(asset, s.spot);
    let peClauseHtml = '';
    if (peInfo.hasPe) {
      const avgStr = Number.isFinite(peInfo.avgPe) ? `${peInfo.avgPe.toFixed(1)}x` : '--';
      const curStr = Number.isFinite(peInfo.curPe) ? `${peInfo.curPe.toFixed(1)}x` : '--';
      const fwdStr = Number.isFinite(peInfo.fwdPe) ? `${peInfo.fwdPe.toFixed(1)}x` : '--';
      const prHtml = Number.isFinite(peInfo.pctRank)
        ? escapeHtml(t('narrative.prPart', { pct: '__PCT__', zone: '__ZONE__' }, 'PR {pct}%（{zone}）'))
            .replace('__PCT__', `<span class="pd-hl accent-val">${escapeHtml(peInfo.pctRank.toFixed(0))}</span>`)
            .replace('__ZONE__', escapeHtml(_peZoneLabel(peInfo.pctRank)))
        : '--';
      peClauseHtml = escapeHtml(
        t('narrative.peSummary', { avg: '__AVG__', cur: '__CUR__', fwd: '__FWD__', pr: '__PR__', n: String(s.sampleSize), rangePct: '__RP__' }, '長期平均 PE 約 {avg}，現在 PE {cur}，Forward PE {fwd}，位於近 5 年歷史 {pr}；近 {n} 日價格區間位於 {rangePct}% 分位。')
      )
        .replace('__AVG__', `<span class="pd-hl">${escapeHtml(avgStr)}</span>`)
        .replace('__CUR__', `<span class="pd-hl">${escapeHtml(curStr)}</span>`)
        .replace('__FWD__', `<span class="pd-hl">${escapeHtml(fwdStr)}</span>`)
        .replace('__PR__', prHtml)
        .replace('__RP__', `<span class="pd-hl">${escapeHtml(s.rangePct.toFixed(0))}</span>`);
    } else {
      peClauseHtml = escapeHtml(
        t('narrative.noPeSummary', { n: String(s.sampleSize), rangePct: '__RP__', lo: escapeHtml(formatPrice(s.lo120, d, tk)), hi: escapeHtml(formatPrice(s.hi120, d, tk)) }, '此標的無適用 PE（指數/匯率/商品/ETF），近 {n} 日價格位於區間 {rangePct}% 分位（{lo}–{hi}）。')
      ).replace('__RP__', `<span class="pd-hl accent-val">${escapeHtml(s.rangePct.toFixed(0))}</span>`);
    }

    // Daily & Weekly MACD
    const dMacdTxt = _describeMacdState(asset.daily, state.daily);
    const wMacdTxt = _describeMacdState(asset.weekly, state.weekly);

    // Forecast scenarios
    const fcTxt = _describeForecastSentence(asset, d, tk);

    const quoteSentenceHtml = escapeHtml(
      t('narrative.quoteSentence', { symbol: '__SYM__', name: '__NAME__', spot: '__SPOT__', dayPct: '__DAY__', weekPct: '__WEEK__', monthPct: '__MONTH__', entryClause: '__ENTRY__' }, '{symbol}（{name}）現價 {spot}（日 {dayPct}），本週變動 {weekPct}、本月變動 {monthPct}；{entryClause}。')
    )
      .replace('__SYM__', `<b>${escapeHtml(asset.symbol)}</b>`)
      .replace('__NAME__', escapeHtml(asset.name || asset.symbol))
      .replace('__SPOT__', `<span class="pd-hl">${escapeHtml(spotStr)}</span>`)
      .replace('__DAY__', dayPctHtml)
      .replace('__WEEK__', weekPctHtml)
      .replace('__MONTH__', monthPctHtml)
      .replace('__ENTRY__', entryClauseHtml);

    const macdSentenceHtml = escapeHtml(
      t('narrative.macdSentence', { daily: '__D__', weekly: '__W__' }, '日線 MACD {daily}；週線 MACD {weekly}。')
    )
      .replace('__D__', dMacdTxt)
      .replace('__W__', wMacdTxt);

    const narrEl = document.getElementById('priceDescNarrative');
    if (narrEl) {
      narrEl.innerHTML = `
        <div class="pd-para" data-spot-sensitive="1">
          <span class="pd-lbl">${escapeHtml(t('narrative.secQuoteEntry', null, '報價與開倉'))}</span>
          ${quoteSentenceHtml}
        </div>
        <div class="pd-para" data-spot-sensitive="1">
          <span class="pd-lbl">${escapeHtml(t('narrative.secValuation', null, '估值與分位'))}</span>
          ${peClauseHtml}
        </div>
        <div class="pd-para">
          <span class="pd-lbl">${escapeHtml(t('narrative.secMacd', null, 'MACD 動能'))}</span>
          ${macdSentenceHtml}
        </div>
        <div class="pd-para">
          <span class="pd-lbl">${escapeHtml(t('narrative.secForecast', null, '預測情境'))}</span>
          ${fcTxt}
        </div>
      `;
    }
  }

  function snapToTick(rawPrice, tick, decimals) {
    if (tick && tick > 0) {
      return Math.max(tick, Math.round(rawPrice / tick) * tick);
    }
    const minStep = Math.pow(10, -(decimals ?? 2));
    return Math.max(minStep, rawPrice);
  }

  function unwrapHealthResponse(res) {
    if (!res || typeof res !== 'object') return { online: false, starting: false, workers: {}, error: 'unreachable' };
    if (res.data && typeof res.data === 'object') return res.data;
    return res;
  }

  function formatEditablePrice(val, decimals) {
    const num = Number(val);
    if (!Number.isFinite(num) || num <= 0) return '';
    const d = Math.max(0, Math.min(4, Number.isFinite(decimals) ? decimals : 2));
    return d === 0 ? String(Math.round(num)) : String(Number(num.toFixed(d)));
  }

  function fibCacheKey(symbol, targetPrice, basePrice) {
    const t = Number.isFinite(targetPrice) && targetPrice > 0 ? String(targetPrice) : '';
    const b = Number.isFinite(basePrice) && basePrice > 0 ? String(basePrice) : '';
    return `${symbol}|${t}|${b}`;
  }

  function _shortFibBand(label) {
    const s = String(label || '').trim();
    if (!s) return '--';
    return s.replace(/\s*\([^)]*\)/g, '').trim();
  }

  function _shortTargetSource(src) {
    if (src === 'user') return t('fib.srcUser', null, '手動');
    if (src === 'analyst_mean') return t('fib.srcAnalystMean', null, '分析師均');
    if (src === 'analyst_median') return t('fib.srcAnalystMedian', null, '分析師中');
    return t('fib.srcNoTarget', null, '無目標價');
  }

  const FIB_LINE_PALETTE = {
    '0': '#64748b',
    '0.236': '#ef4444',
    '0.382': '#f59e0b',
    '0.5': '#10b981',
    '0.618': '#06b6d4',
    '0.786': '#3b82f6',
    '1': '#6366f1',
    '1.618': '#8b5cf6',
    '2.618': '#a855f7'
  };

  function syncFibOrderLines(asset, fibData) {
    let lines = [];
    if (fibData && fibData.status === 'ok') {
      const spot = Number((asset && asset.stats && asset.stats.spot) || fibData.spot || 0);
      const targetP = Number(fibData.target_price) || 0;
      const maxCap = Math.max(spot, targetP) * 1.35;
      const levels = Array.isArray(fibData.fib_levels) ? fibData.fib_levels : [];

      levels.forEach((lv) => {
        if (!lv) return;
        const lbl = String(lv.label || lv.ratio);
        const price = Number(lv.price);
        if (!Number.isFinite(price) || price <= 0) return;
        if ((lbl === '1.618' || lbl === '2.618') && maxCap > 0 && price > maxCap) return;
        const isSolid = lbl === '0.5' || lbl === '0.618' || lbl === '0.786' || lbl === '1';
        lines.push({
          title: `Fib ${lbl}`,
          price,
          kind: 'fib',
          color: FIB_LINE_PALETTE[lbl] || undefined,
          lineWidth: 1,
          lineStyle: isSolid ? 'solid' : 'dotted'
        });
      });

      const recPrice = Number(fibData.recommended_entry_price);
      if (Number.isFinite(recPrice) && recPrice > 0) {
        lines.push({
          title: t('fib.entryPill', null, '開倉'),
          price: recPrice,
          kind: 'fib',
          color: '#0284c7',
          lineWidth: 2,
          lineStyle: 'dashed'
        });
      }
    }
    dailyChart.setOrderLines(lines, state.daily.showOrders);
    weeklyChart.setOrderLines(lines, state.weekly.showOrders);
    const fibOnBtn = document.getElementById('btnFibOnChart');
    if (fibOnBtn) {
      fibOnBtn.classList.toggle('active', Boolean(state.daily.showOrders || state.weekly.showOrders));
    }
  }

  function syncFibInputAutoState(fibData) {
    const targetInput = document.getElementById('fibTargetInput');
    if (targetInput) {
      const targetWrap = targetInput.closest('.fib-input-pair');
      if (targetWrap) {
        const isAutoTarget =
          targetInput.value.trim() === '' &&
          Boolean(
            fibData &&
              Number.isFinite(Number(fibData.target_price)) &&
              Number(fibData.target_price) > 0 &&
              fibData.target_source !== 'user'
          );
        targetWrap.classList.toggle('is-auto', isAutoTarget);
      }
    }

    const baseInput = document.getElementById('fibBaseInput');
    if (baseInput) {
      const baseWrap = baseInput.closest('.fib-input-pair');
      if (baseWrap) {
        const isAutoBase =
          baseInput.value.trim() === '' &&
          Boolean(
            fibData &&
              Number.isFinite(Number(fibData.base_price)) &&
              Number(fibData.base_price) > 0 &&
              fibData.base_source !== 'user'
          );
        baseWrap.classList.toggle('is-auto', isAutoBase);
      }
    }
  }

  function renderFibEntryView(asset, fibData, opts = {}) {
    if (!asset) return;
    const d = Number.isFinite(asset.decimals) ? asset.decimals : 2;
    const ov = fibOverrides.get(asset.symbol) || {};

    const tsEl = document.getElementById('tsEntry');
    if (tsEl) tsEl.textContent = nowHMS();

    const targetInput = document.getElementById('fibTargetInput');
    if (targetInput) {
      targetInput.placeholder =
        fibData && Number.isFinite(Number(fibData.target_price)) && Number(fibData.target_price) > 0
          ? t('fib.autoPrefix', { val: formatEditablePrice(fibData.target_price, d) }, `自動 ${formatEditablePrice(fibData.target_price, d)}`)
          : t('fib.targetPlaceholder', null, '目標(1)');
      if (opts.forceInputs || document.activeElement !== targetInput) {
        targetInput.value =
          ov.targetPrice && Number.isFinite(ov.targetPrice)
            ? formatEditablePrice(ov.targetPrice, d)
            : '';
      }
    }

    const baseInput = document.getElementById('fibBaseInput');
    if (baseInput) {
      baseInput.placeholder =
        fibData && Number.isFinite(Number(fibData.base_price)) && Number(fibData.base_price) > 0
          ? t('fib.autoPrefix', { val: formatEditablePrice(fibData.base_price, d) }, `自動 ${formatEditablePrice(fibData.base_price, d)}`)
          : t('fib.basePlaceholder', null, '起漲(0)');
      if (opts.forceInputs || document.activeElement !== baseInput) {
        baseInput.value =
          ov.basePrice && Number.isFinite(ov.basePrice)
            ? formatEditablePrice(ov.basePrice, d)
            : '';
      }
    }

    syncFibInputAutoState(fibData);

    const badge = document.getElementById('fibStatusBadge');
    const recEl = document.getElementById('fibRecEntry');
    const distEl = document.getElementById('fibDistSpot');
    const recMetaEl = document.getElementById('fibRecMeta');
    const rangeEl = document.getElementById('fibAnchorRange');
    const rangeMetaEl = document.getElementById('fibRangeMeta');
    const stripEl = document.getElementById('fibLevelsStrip');

    const status = opts.loading ? 'loading' : (fibData && fibData.status) || 'no_data';

    if (badge) {
      badge.className = 'fib-status-pill mono';
      if (status === 'loading') {
        badge.textContent = t('fib.calculating', null, '計算中');
        badge.classList.add('neutral');
      } else if (status === 'ok') {
        if (fibData.is_above_target_regime) {
          badge.textContent = t('fib.cap786', null, '0.786封頂');
          badge.classList.add('cap');
        } else {
          badge.textContent = t('fib.normalZone', null, '正常區間');
          badge.classList.add('ok');
        }
      } else if (status === 'needs_target') {
        badge.textContent = t('fib.needsTarget', null, '缺目標價');
        badge.classList.add('warn');
      } else if (status === 'invalid_range') {
        badge.textContent = t('fib.invalidRange', null, '範圍異常');
        badge.classList.add('warn');
      } else {
        badge.textContent = t('fib.noData', null, '無資料');
        badge.classList.add('neutral');
      }
    }

    if (status === 'ok' && fibData) {
      const recPrice = Number(fibData.recommended_entry_price);
      const rawPrice = Number(fibData.raw_entry_price);
      const entryRatio = Number(fibData.entry_ratio);
      const distPct = Number(fibData.distance_to_spot_pct);
      const baseP = Number(fibData.base_price);
      const targetP = Number(fibData.target_price);
      const swingG = Number(fibData.swing_grids);

      if (recEl) {
        recEl.textContent = Number.isFinite(recPrice) ? formatPrice(recPrice, d, asset.tick) : '--';
      }
      if (distEl) {
        if (Number.isFinite(distPct)) {
          distEl.textContent = `${distPct >= 0 ? '+' : ''}${distPct.toFixed(2)}%`;
          distEl.className = `fib-dist ${distPct >= 0 ? 'up' : 'down'}`;
        } else {
          distEl.textContent = '';
          distEl.className = 'fib-dist neu';
        }
      }
      if (recMetaEl) {
        const rawTxt = Number.isFinite(rawPrice) ? formatPrice(rawPrice, d, asset.tick) : '--';
        const ratioTxt = Number.isFinite(entryRatio) ? entryRatio.toFixed(3) : '--';
        recMetaEl.textContent = t('fib.precisionMeta', { raw: rawTxt, ratio: ratioTxt }, `精算 ${rawTxt} · Fib ${ratioTxt}`);
      }
      if (rangeEl) {
        const bTxt = Number.isFinite(baseP) ? formatPrice(baseP, d, asset.tick) : '--';
        const tTxt = Number.isFinite(targetP) ? formatPrice(targetP, d, asset.tick) : '--';
        rangeEl.textContent = `${bTxt} → ${tTxt}`;
      }
      if (rangeMetaEl) {
        const srcTxt = _shortTargetSource(fibData.target_source);
        const bandTxt = _shortFibBand(fibData.mean_band_label);
        const swingTxt = Number.isFinite(swingG) ? swingG.toFixed(1) : '--';
        rangeMetaEl.textContent = t('fib.rangeMeta', { src: srcTxt, band: bandTxt, swing: swingTxt }, `${srcTxt} · 均 ${bandTxt} · 震 ${swingTxt}格`);
      }

      if (stripEl) {
        stripEl.innerHTML = '';
        const levels = Array.isArray(fibData.fib_levels) ? fibData.fib_levels : [];
        const addPill = (lbl, price, isEntry) => {
          const pill = document.createElement('span');
          pill.className = isEntry ? 'fib-lv-pill is-entry' : 'fib-lv-pill';
          const s = document.createElement('span');
          s.textContent = lbl;
          const b = document.createElement('b');
          b.textContent = Number.isFinite(Number(price)) ? formatPrice(Number(price), d, asset.tick) : '--';
          pill.appendChild(s);
          pill.appendChild(b);
          stripEl.appendChild(pill);
        };
        if (Number.isFinite(recPrice) && recPrice > 0) {
          addPill(t('fib.entryPill', null, '開倉'), recPrice, true);
        }
        levels.forEach((lv) => {
          if (lv && Number.isFinite(Number(lv.price))) {
            addPill(String(lv.label || lv.ratio), lv.price, false);
          }
        });
        stripEl.hidden = stripEl.childElementCount === 0;
      }
      syncFibOrderLines(asset, fibData);
      if (state.symbol === asset.symbol) renderPriceDesc(asset);
      return;
    }

    if (status !== 'loading') {
      if (recEl) recEl.textContent = '--';
      if (distEl) {
        distEl.textContent = '';
        distEl.className = 'fib-dist neu';
      }
      if (recMetaEl) {
        recMetaEl.textContent =
          status === 'needs_target'
            ? t('fib.fillTargetHint', null, '請填目標價')
            : status === 'invalid_range'
              ? t('fib.targetMustExceedBase', null, '目標須 > 起漲')
              : t('fib.noData', null, '無資料');
      }
      if (rangeEl) {
        const baseP = fibData && Number(fibData.base_price);
        const targetP = fibData && Number(fibData.target_price);
        if (Number.isFinite(baseP) && baseP > 0) {
          const bTxt = formatPrice(baseP, d, asset.tick);
          const tTxt = Number.isFinite(targetP) && targetP > 0 ? formatPrice(targetP, d, asset.tick) : '--';
          rangeEl.textContent = `${bTxt} → ${tTxt}`;
        } else {
          rangeEl.textContent = '--';
        }
      }
      if (rangeMetaEl) {
        rangeMetaEl.textContent = fibData && fibData.base_date
          ? t('fib.baseDateLabel', { date: fibData.base_date }, `起漲日 ${fibData.base_date}`)
          : '--';
      }
      if (stripEl) {
        stripEl.hidden = true;
        stripEl.innerHTML = '';
      }
      syncFibOrderLines(asset, null);
      if (state.symbol === asset.symbol) renderPriceDesc(asset);
    }
  }

  async function loadFibEntry(asset, opts = {}) {
    if (!asset) return;
    const ov = fibOverrides.get(asset.symbol) || {};
    const targetPrice =
      opts.targetPrice !== undefined ? opts.targetPrice : (ov.targetPrice || null);
    const basePrice =
      opts.basePrice !== undefined ? opts.basePrice : (ov.basePrice || null);

    const key = fibCacheKey(asset.symbol, targetPrice, basePrice);
    if (!opts.force && fibCache.has(key)) {
      const cached = fibCache.get(key);
      activeFibData = cached;
      state.healthMeta.fibMeta = cached
        ? { symbol: asset.symbol, analystFallback: Boolean(cached.analystFallback), analystStaleCache: Boolean(cached.analystStaleCache) }
        : null;
      renderFibEntryView(asset, cached, opts);
      evaluateAndRenderHealth();
      return;
    }

    const seq = ++fibReqSeq;
    renderFibEntryView(asset, activeFibData, { loading: true, forceInputs: opts.forceInputs });

    let result = null;
    if (typeof fetchFibEntry === 'function') {
      const res = await fetchFibEntry(asset.symbol, { targetPrice, basePrice });
      if (res && res.ok && res.status && res.status !== 'error') {
        result = res.data || res;
      }
    }
    if (!result && typeof computeFibEntryLocal === 'function') {
      result = computeFibEntryLocal(
        asset.daily,
        asset.stats && asset.stats.spot,
        targetPrice,
        basePrice
      );
    }

    if (seq !== fibReqSeq || state.symbol !== asset.symbol) return;

    if (result) {
      fibCache.set(key, result);
      activeFibData = result;
      state.healthMeta.fibMeta = {
        symbol: asset.symbol,
        analystFallback: Boolean(result.analystFallback),
        analystStaleCache: Boolean(result.analystStaleCache)
      };
    }
    renderFibEntryView(asset, result, { forceInputs: opts.forceInputs });
    evaluateAndRenderHealth();
  }

  // ---------------------------------------------------------------- Forecast (QuantGlass 4-Model / 3-Group + MC Fallback)
  function forecastCacheKey(symbol, horizon) {
    return `${symbol}|${horizon}`;
  }

  function getForecastBucket(symbol, horizon) {
    const key = forecastCacheKey(symbol, horizon);
    let bucket = forecastCache.get(key);
    if (!bucket) {
      const statuses = {};
      FORECAST_MODELS.forEach((m) => {
        statuses[m.id] = 'idle';
      });
      bucket = {
        predictions: {},
        statuses,
        errors: {},
        updatedAt: ''
      };
      forecastCache.set(key, bucket);
    }
    return bucket;
  }

  function updateStreamingFlag() {
    state.forecast.isStreaming = Boolean(activeMainStream || activeSingleStreams.size > 0);
  }

  function closeAllForecastStreams() {
    if (activeMainStream) {
      try { activeMainStream.close(); } catch (_) {}
      activeMainStream = null;
    }
    activeSingleStreams.forEach((handle) => {
      try { handle.close(); } catch (_) {}
    });
    activeSingleStreams.clear();

    const curAsset = ASSETS[state.symbol];
    if (curAsset) {
      const bucket = getForecastBucket(curAsset.symbol, state.mcHorizon);
      FORECAST_MODELS.forEach((m) => {
        if (bucket.statuses[m.id] === 'running') {
          bucket.statuses[m.id] = bucket.predictions[m.id]
            ? (bucket.predictions[m.id].is_mock ? 'mock' : 'ok')
            : 'idle';
        }
      });
    }
    state.forecast.isStreaming = false;
    state.forecast.progressText = '';
  }

  function updateForecastHeaderUI() {
    const fc = state.forecast;
    const pill = document.getElementById('qgStatusPill');
    if (pill) {
      pill.classList.remove('online', 'running', 'starting', 'offline');
      if (fc.qgStarting) {
        pill.textContent = t('models.starting', null, '啟動中');
        pill.classList.add('starting');
        pill.title = t('models.qgStartingTitle', null, '正在啟動 QuantGlass 4 模型服務…');
      } else if (fc.isStreaming) {
        pill.textContent = t('models.running', null, '運算中');
        pill.classList.add('running');
        pill.title = t('models.qgRunningTitle', null, '模型串流推論中');
      } else if (fc.qgOnline) {
        pill.textContent = t('models.onlinePill', null, '連線');
        pill.classList.add('online');
        pill.title = t('models.qgOnlineTitle', null, 'QuantGlass 4 模型服務已連線');
      } else {
        pill.textContent = t('models.offline', null, '離線');
        pill.classList.add('offline');
        pill.title = t('models.qgOfflineTitle', null, '點擊啟動 QuantGlass 4 模型服務');
      }
    }

    const runBtn = document.getElementById('btnRunForecast');
    if (runBtn) {
      runBtn.textContent = fc.isStreaming ? t('models.stop', null, '停止') : t('models.run', null, '執行');
      runBtn.classList.toggle('running', fc.isStreaming);
    }

    const fcPane = document.getElementById('paneForecast');
    if (fcPane) {
      fcPane.classList.toggle('is-streaming', Boolean(fc.isStreaming));
    }

    const mcBtn = document.getElementById('btnForecastMcToggle');
    if (mcBtn) mcBtn.classList.toggle('active', fc.useMcFallback);

    const mcBar = document.getElementById('mcFallbackBar');
    const grpBar = document.getElementById('forecastGroupsBar');
    const modBar = document.getElementById('forecastModelsBar');
    const metaBar = document.getElementById('forecastMetaStrip');
    if (mcBar) mcBar.hidden = !fc.useMcFallback;
    if (grpBar) grpBar.hidden = fc.useMcFallback;
    if (modBar) modBar.hidden = fc.useMcFallback;
    if (metaBar) metaBar.hidden = fc.useMcFallback;

    if (typeof renderSidebarModelsPanel === 'function') {
      renderSidebarModelsPanel();
    }
    evaluateAndRenderHealth();
  }

  function syncForecastOverlaysToCharts() {
    dailyChart.setForecastOverlay(latestForecastPayload, state.daily.showForecast, { daysPerBar: 1 });
    weeklyChart.setForecastOverlay(latestForecastPayload, state.weekly.showForecast, {
      daysPerBar: state.secondaryTf === 'monthly' ? 21 : 5
    });
    const btn = document.getElementById('btnForecastOnChart');
    if (btn) {
      btn.classList.toggle('active', Boolean(state.daily.showForecast || state.weekly.showForecast));
    }
  }

  function renderLocalMcFallback(asset) {
    const vol = state.mcVolMode === 'hv60' ? asset.stats.hv60 : asset.stats.hv20;
    const mc = runMonteCarlo(asset.stats.spot, vol, asset.annualDrift, state.mcHorizon, asset.seed, state.mcPaths);
    mcChart.setData(mc, asset.decimals, asset.tick);
    latestForecastPayload = {
      mode: 'mc',
      spot: asset.stats.spot,
      horizonDays: state.mcHorizon,
      bands: mc.bands,
      summary: mc.summary
    };
    syncForecastOverlaysToCharts();
    if (state.symbol === asset.symbol) renderPriceDesc(asset);
  }

  function renderForecastPanel(asset) {
    if (!asset) return;
    const fc = state.forecast;
    updateForecastHeaderUI();
    document.getElementById('tsForecast').textContent = nowHMS();

    if (fc.useMcFallback || typeof computeGroupForecasts !== 'function') {
      renderLocalMcFallback(asset);
      return;
    }

    const bucket = getForecastBucket(asset.symbol, state.mcHorizon);
    if (bucket.updatedAt) {
      document.getElementById('tsForecast').textContent = bucket.updatedAt;
    }

    const agg = computeGroupForecasts(bucket.predictions, fc.enabledModels, asset.stats.spot, state.mcHorizon);
    const groups = (agg && agg.groups) || {};
    const compGrp = groups.composite || { activeCount: 0, summary: [] };
    const totalActive = compGrp.activeCount || 0;

    // 1. Render 3-group pills (綜合 / K棒 / 總經) with independent visibility toggles
    const grpBar = document.getElementById('forecastGroupsBar');
    if (grpBar) {
      grpBar.innerHTML = FORECAST_GROUPS.map((g) => {
        const gLabel = getGroupDisplayLabel(g.id, g.label);
        const gd = groups[g.id];
        const focused = fc.activeGroup === g.id;
        const vis = fc.visibleGroups[g.id] !== false;
        const p50Row = gd && gd.activeCount > 0 && Array.isArray(gd.summary)
          ? gd.summary.find((r) => r.key === 'P50')
          : null;
        let retHtml = '<span class="fg-ret neu">--</span>';
        if (p50Row && Number.isFinite(Number(p50Row.pct))) {
          const pct = Number(p50Row.pct);
          const sign = pct >= 0 ? '+' : '';
          retHtml = `<span class="fg-ret ${pct >= 0 ? 'up' : 'down'}">${sign}${pct.toFixed(1)}%</span>`;
        }
        return `
          <div class="fg-pill ${focused ? 'focused' : ''}" data-group-focus="${g.id}" style="--grp-col:${g.color}" title="${escapeHtml(t('models.groupPillTitle', { label: gLabel }, `點擊切換「${gLabel}」分位數與區間扇形`))}">
            <span class="fg-pill-left">
              <button type="button" class="fg-vis-btn ${vis ? '' : 'is-off'}" data-group-vis="${g.id}" aria-label="${escapeHtml(t('models.groupVisAria', { label: gLabel }, `顯示或隱藏${gLabel}曲線`))}" title="${escapeHtml(t('models.groupVisTitle', { label: gLabel }, `獨立開關「${gLabel}」曲線`))}"></button>
              <span class="fg-label">${escapeHtml(gLabel)}</span>
            </span>
            ${retHtml}
          </div>
        `;
      }).join('');

      grpBar.querySelectorAll('[data-group-vis]').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const gid = btn.dataset.groupVis;
          fc.visibleGroups[gid] = !(fc.visibleGroups[gid] !== false);
          renderForecastPanel(ASSETS[state.symbol]);
        });
      });

      grpBar.querySelectorAll('[data-group-focus]').forEach((pill) => {
        pill.addEventListener('click', () => {
          const gid = pill.dataset.groupFocus;
          fc.activeGroup = gid;
          if (fc.visibleGroups[gid] === false) {
            fc.visibleGroups[gid] = true;
          }
          renderForecastPanel(ASSETS[state.symbol]);
        });
      });
    }

    // 2. Render 4 individual model toggles
    const modBar = document.getElementById('forecastModelsBar');
    if (modBar) {
      modBar.innerHTML = FORECAST_MODELS.map((m) => {
        const enabled = fc.enabledModels.has(m.id);
        const st = !enabled ? 'off' : (bucket.statuses[m.id] || 'idle');
        const pm = agg && agg.perModel ? agg.perModel[m.id] : null;
        const grpTag = m.group === 'tech' ? t('models.techShort', null, 'K') : t('models.macroShort', null, '總');
        let stText = t('models.waitShort', null, '待');
        let stCls = 'neu';
        if (st === 'off') {
          stText = t('models.offShort', null, '關');
          stCls = 'neu';
        } else if (st === 'running') {
          stText = t('models.runningShort', null, '算…');
          stCls = 'accent-val';
        } else if (st === 'err') {
          stText = '!';
          stCls = 'down';
        } else if (st === 'mock') {
          if (pm && Number.isFinite(Number(pm.pct))) {
            const p = Number(pm.pct);
            stText = t('models.simPctShort', { pct: `${p >= 0 ? '+' : ''}${p.toFixed(1)}%` }, `${p >= 0 ? '+' : ''}${p.toFixed(1)}% 模`);
            stCls = p >= 0 ? 'up' : 'down';
          } else {
            stText = t('models.simShort', null, '模擬');
            stCls = 'accent-val';
          }
        } else if (st === 'ok') {
          if (pm && Number.isFinite(Number(pm.pct))) {
            const p = Number(pm.pct);
            stText = `${p >= 0 ? '+' : ''}${p.toFixed(1)}%`;
            stCls = p >= 0 ? 'up' : 'down';
          } else {
            stText = '✓';
            stCls = 'up';
          }
        }
        const mLabel = getModelDisplayLabel(m);
        const grpFull = m.group === 'tech' ? t('models.techGroupFull', null, 'K棒組') : t('models.macroGroupFull', null, '總經組');
        const errTitle = st === 'err' && bucket.errors[m.id] ? ` — ${bucket.errors[m.id]}` : '';
        return `
          <button type="button" class="fm-chip ${!enabled ? 'is-off' : ''} ${st === 'running' ? 'is-running' : ''} ${st === 'err' ? 'is-err' : ''}" data-model-toggle="${m.id}" style="--m-col:${m.color}" title="${escapeHtml(mLabel)} (${escapeHtml(grpFull)})${escapeHtml(errTitle)}">
            <span class="fm-left">
              <i class="fm-dot"></i>
              <span class="fm-name">${escapeHtml(m.shortName)}</span>
              <span class="fm-grp">${escapeHtml(grpTag)}</span>
            </span>
            <span class="fm-state ${stCls}">${escapeHtml(stText)}</span>
          </button>
        `;
      }).join('');

      modBar.querySelectorAll('[data-model-toggle]').forEach((btn) => {
        btn.addEventListener('click', () => {
          toggleForecastModel(btn.dataset.modelToggle);
        });
      });
    }

    // 3. Render status / Macro-Tech divergence / offline starter strip
    const metaStrip = document.getElementById('forecastMetaStrip');
    if (metaStrip) {
      const activeGrp = groups[fc.activeGroup];
      const activeMeta = FORECAST_GROUPS.find((g) => g.id === fc.activeGroup) || FORECAST_GROUPS[0];
      const activeLbl = getGroupDisplayLabel(activeMeta.id, activeMeta.label);
      let leftText = '';
      if (fc.qgStarting) {
        const rc = Number.isFinite(fc.qgReadyCount) ? fc.qgReadyCount : 0;
        const tc = Number.isFinite(fc.qgTotalCount) && fc.qgTotalCount > 0 ? fc.qgTotalCount : 4;
        leftText = t('models.starting4Models', { ready: rc, total: tc }, `啟動 4 模型服務 (${rc}/${tc} 就緒)…`);
      } else if (fc.isStreaming) {
        leftText = fc.progressText || t('models.streamingProgress', { active: totalActive, total: fc.enabledModels.size }, `推論串流中 (${totalActive}/${fc.enabledModels.size})…`);
      } else if (!fc.qgOnline && totalActive === 0) {
        leftText = fc.qgError && fc.qgError !== 'QuantGlass gateway offline'
          ? fc.qgError
          : t('models.localMcOffline', null, '模型離線 · 暫顯本地MC');
      } else if (fc.enabledModels.size === 0) {
        leftText = t('models.enableOneModel', null, '請開啟至少一個模型');
      } else if (activeGrp && activeGrp.activeCount > 0) {
        const p50Row = Array.isArray(activeGrp.summary) ? activeGrp.summary.find((r) => r.key === 'P50') : null;
        const p50Str = p50Row ? formatPrice(p50Row.price, asset.decimals, asset.tick) : '--';
        leftText = t('models.groupP50', { label: activeLbl, price: p50Str, count: activeGrp.activeCount }, `${activeLbl} P50 ${p50Str} (${activeGrp.activeCount}模)`);
      } else if (totalActive > 0) {
        leftText = t('models.groupNoModel', { label: activeLbl }, `${activeLbl}組無啟用模型`);
      } else {
        leftText = t('models.clickRunToStart', null, '點擊「執行」啟動 4 模型預測');
      }

      const rightParts = [];
      if (agg && agg.macroTechDiff && Number.isFinite(Number(agg.macroTechDiff.spreadPct))) {
        const diff = agg.macroTechDiff;
        const sp = Number(diff.spreadPct);
        const sign = sp >= 0 ? '+' : '';
        const dCls = sp > 0.35 ? 'up' : sp < -0.35 ? 'down' : 'neu';
        const regLbl = sp > 0.35
          ? t('models.divergentBull', null, diff.regimeLabel || '總經偏多')
          : sp < -0.35
            ? t('models.divergentBear', null, diff.regimeLabel || '總經偏空')
            : t('models.convergent', null, diff.regimeLabel || '收斂');
        rightParts.push(
          `<span class="fm-div-badge ${dCls}" title="${escapeHtml(t('models.divBadgeTitle', null, '總經 vs K棒 終值差距'))}">Δ ${sign}${sp.toFixed(1)}% ${escapeHtml(regLbl)}</span>`
        );
      }
      if (!fc.qgOnline && !fc.qgStarting) {
        rightParts.push(`<button type="button" class="qg-start-inline" id="btnStartModelsInline">${escapeHtml(t('models.startModelsInline', null, '啟動模型'))}</button>`);
      }

      metaStrip.innerHTML = `
        <span class="fm-meta-left">${escapeHtml(leftText)}</span>
        <span class="fm-meta-right">${rightParts.join('')}</span>
      `;

      const startInline = document.getElementById('btnStartModelsInline');
      if (startInline) {
        startInline.addEventListener('click', () => handleStartQuantGlass());
      }
    }

    // 4. Render Forecast Chart & Quantile Table
    if (totalActive > 0 && typeof mcChart.setForecastData === 'function') {
      mcChart.setForecastData(
        {
          spot: asset.stats.spot,
          horizonDays: state.mcHorizon,
          activeGroup: fc.activeGroup,
          visibleGroups: { ...fc.visibleGroups },
          groups: agg.groups,
          perModel: agg.perModel,
          samplePaths: agg.samplePaths || [],
          macroTechDiff: agg.macroTechDiff || null
        },
        asset.decimals,
        asset.tick
      );
      latestForecastPayload = {
        mode: 'qg',
        spot: asset.stats.spot,
        horizonDays: state.mcHorizon,
        activeGroup: fc.activeGroup,
        visibleGroups: { ...fc.visibleGroups },
        groups: agg.groups
      };
      syncForecastOverlaysToCharts();
      if (state.symbol === asset.symbol) renderPriceDesc(asset);
    } else {
      // Never leave chart blank when offline or waiting for first model response
      renderLocalMcFallback(asset);
    }
  }

  function renderMonteCarlo(asset) {
    renderForecastPanel(asset);
  }

  function handleForecastSseEvent(cacheKey, symbol, horizon, evType, evData, requestedIds) {
    const bucket = getForecastBucket(symbol, horizon);
    const isCurrent = forecastCacheKey(state.symbol, state.mcHorizon) === cacheKey;

    if (evType === 'stream_init') {
      const ids = Array.isArray(evData && evData.models) ? evData.models : requestedIds;
      ids.forEach((mid) => {
        if (bucket.statuses[mid] !== undefined) bucket.statuses[mid] = 'running';
      });
      if (isCurrent) {
        state.forecast.progressText = t('models.initModels', { count: ids.length }, `初始化 ${ids.length} 模型…`);
        renderForecastPanel(ASSETS[state.symbol]);
      }
      return;
    }

    if (evType === 'gpu_queue_progress') {
      if (isCurrent && evData) {
        const mid = evData.model_id || evData.current_model || '';
        const mMeta = FORECAST_MODELS.find((m) => m.id === mid);
        const name = mMeta ? mMeta.shortName : mid;
        state.forecast.progressText = name
          ? t('models.gpuComputing', { name }, `GPU 運算 ${name}…`)
          : t('models.gpuQueued', null, 'GPU 佇列運算中…');
        renderForecastPanel(ASSETS[state.symbol]);
      }
      return;
    }

    if (evType === 'model_forecast' && evData) {
      const pred = evData.prediction && typeof evData.prediction === 'object' ? evData.prediction : evData;
      const mid = evData.model_id || (pred && pred.model_id);
      if (mid && pred) {
        bucket.predictions[mid] = pred;
        bucket.statuses[mid] = pred.is_mock ? 'mock' : 'ok';
        delete bucket.errors[mid];
        bucket.updatedAt = nowHMS();
      }
      if (isCurrent) {
        renderForecastPanel(ASSETS[state.symbol]);
      }
      return;
    }

    if (evType === 'model_error' && evData) {
      const mid = evData.model_id;
      if (mid) {
        bucket.statuses[mid] = 'err';
        bucket.errors[mid] = evData.error || evData.message || t('models.inferFailed', null, '推論失敗');
      }
      if (isCurrent) {
        renderForecastPanel(ASSETS[state.symbol]);
      }
      return;
    }

    if (evType === 'stream_complete') {
      requestedIds.forEach((mid) => {
        if (bucket.statuses[mid] === 'running') {
          bucket.statuses[mid] = bucket.predictions[mid]
            ? (bucket.predictions[mid].is_mock ? 'mock' : 'ok')
            : 'idle';
        }
      });
      if (isCurrent) {
        state.forecast.progressText = '';
        renderForecastPanel(ASSETS[state.symbol]);
      }
    }
  }

  function launchForecastStream(asset, modelIds, isSingle) {
    if (!asset || !Array.isArray(modelIds) || !modelIds.length) return;
    if (typeof streamQuantGlassForecast !== 'function') return;

    const symbol = asset.symbol;
    const horizon = state.mcHorizon;
    const cacheKey = forecastCacheKey(symbol, horizon);
    const bucket = getForecastBucket(symbol, horizon);

    if (isSingle) {
      const mid = modelIds[0];
      const existing = activeSingleStreams.get(mid);
      if (existing) {
        try { existing.close(); } catch (_) {}
        activeSingleStreams.delete(mid);
      }
    } else {
      closeAllForecastStreams();
    }

    modelIds.forEach((mid) => {
      bucket.statuses[mid] = 'running';
      delete bucket.errors[mid];
    });

    let streamHandle = null;
    const cleanup = () => {
      if (isSingle) {
        const mid = modelIds[0];
        if (activeSingleStreams.get(mid) === streamHandle) {
          activeSingleStreams.delete(mid);
        }
      } else if (activeMainStream === streamHandle) {
        activeMainStream = null;
      }
      modelIds.forEach((mid) => {
        if (bucket.statuses[mid] === 'running') {
          bucket.statuses[mid] = bucket.predictions[mid]
            ? (bucket.predictions[mid].is_mock ? 'mock' : 'ok')
            : 'idle';
        }
      });
      updateStreamingFlag();
      if (forecastCacheKey(state.symbol, state.mcHorizon) === cacheKey) {
        state.forecast.progressText = '';
        renderForecastPanel(ASSETS[state.symbol]);
      }
    };

    streamHandle = streamQuantGlassForecast({
      symbol,
      horizon,
      modelIds,
      onEvent: (arg1, arg2) => {
        let evType = '';
        let evData = null;
        if (typeof arg1 === 'string') {
          evType = arg1;
          evData = arg2;
        } else if (arg1 && typeof arg1 === 'object') {
          evType = arg1.type || arg1.event || '';
          evData = arg1.data !== undefined ? arg1.data : (arg1.payload !== undefined ? arg1.payload : arg1);
        }
        handleForecastSseEvent(cacheKey, symbol, horizon, evType, evData, modelIds);
        if (evType === 'stream_complete') {
          try { streamHandle.close(); } catch (_) {}
          cleanup();
        }
      },
      onError: () => {
        try { streamHandle.close(); } catch (_) {}
        cleanup();
        probeQuantGlassHealth(false);
      },
      onClose: () => {
        cleanup();
      }
    });

    if (isSingle) {
      activeSingleStreams.set(modelIds[0], streamHandle);
    } else {
      activeMainStream = streamHandle;
    }
    updateStreamingFlag();
    state.forecast.progressText = isSingle
      ? t('models.loadingModel', { model: modelIds[0] }, `載入 ${modelIds[0]}…`)
      : t('models.connectingStream', { count: modelIds.length }, `連線串流 (${modelIds.length}模)…`);
    renderForecastPanel(asset);
  }

  function maybeAutoStreamForecast(asset) {
    if (!asset) return;
    if (state.forecast.useMcFallback || !state.forecast.qgOnline) {
      renderForecastPanel(asset);
      return;
    }
    const bucket = getForecastBucket(asset.symbol, state.mcHorizon);
    const missing = Array.from(state.forecast.enabledModels).filter((mid) => !bucket.predictions[mid]);
    if (!missing.length) {
      renderForecastPanel(asset);
      return;
    }
    launchForecastStream(asset, missing, false);
  }

  function toggleForecastModel(modelId) {
    const asset = ASSETS[state.symbol];
    if (!asset) return;
    const fc = state.forecast;
    const bucket = getForecastBucket(asset.symbol, state.mcHorizon);

    if (fc.enabledModels.has(modelId)) {
      fc.enabledModels.delete(modelId);
      const single = activeSingleStreams.get(modelId);
      if (single) {
        try { single.close(); } catch (_) {}
        activeSingleStreams.delete(modelId);
        updateStreamingFlag();
      }
      renderForecastPanel(asset);
    } else {
      fc.enabledModels.add(modelId);
      if (bucket.predictions[modelId]) {
        renderForecastPanel(asset);
      } else if (fc.qgOnline && !fc.useMcFallback) {
        launchForecastStream(asset, [modelId], true);
      } else {
        renderForecastPanel(asset);
      }
    }
  }

  function stopQgHealthPolling() {
    if (qgHealthPollTimer) {
      clearInterval(qgHealthPollTimer);
      qgHealthPollTimer = null;
    }
  }

  function ensureQgHealthPolling() {
    if (qgHealthPollTimer) return;
    const fc = state.forecast;
    qgHealthPollAttempts = 0;
    qgHealthPollTimer = setInterval(async () => {
      qgHealthPollAttempts++;
      const online = await probeQuantGlassHealth(false);
      if (online) {
        stopQgHealthPolling();
        fc.qgStarting = false;
        const a = ASSETS[state.symbol];
        if (a && !fc.useMcFallback) maybeAutoStreamForecast(a);
      } else if (!fc.qgStarting || qgHealthPollAttempts >= 52) {
        stopQgHealthPolling();
        fc.qgStarting = false;
        const a = ASSETS[state.symbol];
        if (a) renderForecastPanel(a);
        else updateForecastHeaderUI();
      }
    }, 2500);
  }

  async function probeQuantGlassHealth(autoRunIfOnline) {
    if (typeof fetchQuantGlassHealth !== 'function') return false;
    try {
      const raw = await fetchQuantGlassHealth();
      const h = unwrapHealthResponse(raw);
      const wasOnline = state.forecast.qgOnline;
      const workers = h.workers || {};
      const readyFallback = (h.gatewayOnline || h.online ? 1 : 0) + Object.values(workers).filter(Boolean).length;
      state.forecast.qgOnline = Boolean(h.online);
      state.forecast.qgStarting = Boolean(h.starting && !h.online);
      state.forecast.qgVenvReady = Boolean(h.venvReady);
      state.forecast.qgReadyCount = Number.isFinite(Number(h.readyCount)) ? Number(h.readyCount) : readyFallback;
      state.forecast.qgTotalCount = Number.isFinite(Number(h.totalCount)) ? Number(h.totalCount) : 4;
      state.forecast.qgWorkers = workers;
      state.forecast.qgError = h.error || null;
      state.healthMeta.qgCheckedOnce = true;

      if (state.forecast.qgOnline) {
        stopQgHealthPolling();
      } else if (state.forecast.qgStarting) {
        ensureQgHealthPolling();
      } else if (
        h.venvReady &&
        !qgAutoStartAttempted &&
        typeof startQuantGlassServices === 'function'
      ) {
        qgAutoStartAttempted = true;
        handleStartQuantGlass();
        return false;
      }

      const asset = ASSETS[state.symbol];
      if (state.forecast.qgOnline && autoRunIfOnline && !wasOnline && asset && !state.forecast.useMcFallback) {
        maybeAutoStreamForecast(asset);
      } else if (asset) {
        renderForecastPanel(asset);
      } else {
        updateForecastHeaderUI();
      }
      return state.forecast.qgOnline;
    } catch (_) {
      state.forecast.qgOnline = false;
      state.healthMeta.qgCheckedOnce = true;
      updateForecastHeaderUI();
      return false;
    }
  }

  async function handleStartQuantGlass() {
    const fc = state.forecast;
    if (fc.qgOnline || fc.qgStarting) return;
    if (typeof startQuantGlassServices !== 'function') return;

    fc.useMcFallback = false;
    fc.qgStarting = true;
    const curAsset = ASSETS[state.symbol];
    if (curAsset) renderForecastPanel(curAsset);
    else updateForecastHeaderUI();

    try {
      await startQuantGlassServices();
    } catch (_) {
      // Still poll health in case startup was already triggered
    }

    stopQgHealthPolling();
    ensureQgHealthPolling();
  }

  function buildPineDatasets(bars, cfg, asset, peMaLen) {
    const ttmEps = cfg.manualEps > 0 ? cfg.manualEps : asset.ttmEps;
    const fwdEps = cfg.manualEps > 0 ? cfg.manualEps : asset.fwdEps;
    const bvps = cfg.manualBvps > 0
      ? cfg.manualBvps
      : (asset.bvps || (asset.livePriceToBook > 0 && bars.length ? bars[bars.length - 1].close / asset.livePriceToBook : null));
    const macd = calcMACD(bars, cfg.macdFast, cfg.macdSlow, cfg.macdSignal);
    const liqSignals = cfg.showLIQ ? calcLiquidityHunter(bars, cfg.swingLen) : [];
    const vpSr = cfg.showSR ? calcVolumeProfileAndSR(bars, { swingLen: cfg.swingLen, tick: asset.tick }) : null;
    const smv = calcSmartMoneyVolume(bars, { zLen: 50, thAbs: cfg.smvZ });
    const pe = cfg.showPE ? calcPEValuation(bars, { ttmEps, fwdEps, maLen: peMaLen, targetPe: cfg.targetPe }) : null;
    const pb = cfg.showPB ? calcPBValuation(bars, { bvps, maLen: peMaLen, targetPb: cfg.targetPb }) : null;
    return { macd, liqSignals, vpSr, smv, pe, pb };
  }

  function renderDailyChart(asset, preserveRange) {
    const dc = state.daily;
    document.getElementById('dailySymbolTag').textContent = asset.symbol;
    const bb = calcBollinger(asset.daily, dc.bbPeriod, dc.bbMult);
    const rsi = calcRSI(asset.daily, dc.rsiPeriod);
    const vmaFast = calcVolSMA(asset.daily, dc.vmaFast);
    const vmaSlow = calcVolSMA(asset.daily, dc.vmaSlow);
    const { macd, liqSignals, vpSr, smv, pe, pb } = buildPineDatasets(asset.daily, dc, asset, 252);
    const margin = dc.showMargin ? calcMarginSeries(asset.daily, asset.marginPayload) : null;

    dailyChart.setSubPaneToggles({
      showMACD: dc.showMACD,
      showRSI: dc.showRSI,
      showPE: dc.showPE,
      showPB: dc.showPB,
      showMargin: dc.showMargin
    });
    dailyChart.setPineToggles({ showLIQ: dc.showLIQ, showSR: dc.showSR, showSMV: dc.showSMV });
    dailyChart.setData(asset.daily, {
      decimals: asset.decimals,
      tick: asset.tick,
      preserveRange,
      vmaFast,
      vmaSlow,
      vmaFastPeriod: dc.vmaFast,
      vmaSlowPeriod: dc.vmaSlow,
      macd,
      macdParams: { fast: dc.macdFast, slow: dc.macdSlow, signal: dc.macdSignal },
      rsi,
      rsiPeriod: dc.rsiPeriod,
      liqSignals,
      vpSr,
      smv,
      smvZ: dc.smvZ,
      pe,
      pb,
      margin,
      overlays: [
        { label: `MA${dc.maFast}`, data: calcSMA(asset.daily, dc.maFast), colorKey: 'ma1', visible: dc.showMA },
        { label: `MA${dc.maSlow}`, data: calcSMA(asset.daily, dc.maSlow), colorKey: 'ma2', visible: dc.showMA },
        { label: 'VWAP', data: calcRollingVWAP(asset.daily, dc.vwapPeriod), colorKey: 'vwap', dashed: true, visible: dc.showVWAP },
        { label: 'BB+', data: bb.upper, colorKey: 'accent2', thin: true, dashed: true, visible: dc.showBB },
        { label: 'BB-', data: bb.lower, colorKey: 'accent2', thin: true, dashed: true, visible: dc.showBB }
      ]
    });
    dailyChart.setVolumeMAVisible(dc.showVMA);
    updateOhlcv('daily', null, asset);
  }

  function renderWeeklyChart(asset, preserveRange) {
    const wc = state.weekly;
    const isMonthly = state.secondaryTf === 'monthly';
    const bars = isMonthly ? asset.monthly : asset.weekly;
    document.getElementById('weeklySymbolTag').textContent = asset.symbol;
    const bb = calcBollinger(bars, wc.bbPeriod, wc.bbMult);
    const rsi = calcRSI(bars, wc.rsiPeriod);
    const vmaFast = calcVolSMA(bars, wc.vmaFast);
    const vmaSlow = calcVolSMA(bars, wc.vmaSlow);
    const { macd, liqSignals, vpSr, smv, pe, pb } = buildPineDatasets(bars, wc, asset, isMonthly ? 24 : 52);

    weeklyChart.setSubPaneToggles({ showMACD: wc.showMACD, showRSI: wc.showRSI, showPE: wc.showPE, showPB: wc.showPB });
    weeklyChart.setPineToggles({ showLIQ: wc.showLIQ, showSR: wc.showSR, showSMV: wc.showSMV });
    weeklyChart.setData(bars, {
      decimals: asset.decimals,
      tick: asset.tick,
      preserveRange,
      vmaFast,
      vmaSlow,
      vmaFastPeriod: wc.vmaFast,
      vmaSlowPeriod: wc.vmaSlow,
      macd,
      macdParams: { fast: wc.macdFast, slow: wc.macdSlow, signal: wc.macdSignal },
      rsi,
      rsiPeriod: wc.rsiPeriod,
      liqSignals,
      vpSr,
      smv,
      smvZ: wc.smvZ,
      pe,
      pb,
      overlays: [
        { label: `MA${wc.maFast}`, data: calcSMA(bars, wc.maFast), colorKey: 'ma1', visible: wc.showMA },
        { label: `MA${wc.maMid}`, data: calcSMA(bars, wc.maMid), colorKey: 'ma2', visible: wc.showMA },
        { label: `MA${wc.maSlow}`, data: calcSMA(bars, wc.maSlow), colorKey: 'ma3', visible: wc.showMA },
        { label: 'BB+', data: bb.upper, colorKey: 'accent2', thin: true, dashed: true, visible: wc.showBB },
        { label: 'BB-', data: bb.lower, colorKey: 'accent2', thin: true, dashed: true, visible: wc.showBB }
      ]
    });
    weeklyChart.setVolumeMAVisible(wc.showVMA);
    updateOhlcv('weekly', null, asset);
    syncForecastOverlaysToCharts();
  }

  function renderCharts(asset) {
    renderDailyChart(asset, false);
    renderWeeklyChart(asset, false);
  }

  function buildToolRail(railEl, chartObj) {
    const tools = [
      { id: 'crosshair', titleKey: 'charts.toolCrosshair', fallback: '十字準星', svg: '<path d="M10 2v16M2 10h16" stroke="currentColor" stroke-width="1.4"/>' },
      { id: 'trendline', titleKey: 'charts.toolTrendline', fallback: '趨勢線', svg: '<line x1="3" y1="16" x2="17" y2="4" stroke="currentColor" stroke-width="1.5"/><circle cx="3" cy="16" r="1.7" fill="currentColor"/><circle cx="17" cy="4" r="1.7" fill="currentColor"/>' },
      { id: 'hline', titleKey: 'charts.toolHline', fallback: '水平支撐阻力線', svg: '<line x1="2" y1="10" x2="18" y2="10" stroke="currentColor" stroke-width="1.5"/><circle cx="10" cy="10" r="1.8" fill="currentColor"/>' },
      { id: 'rect', titleKey: 'charts.toolRect', fallback: '價格區間框', svg: '<rect x="3" y="5" width="14" height="10" fill="none" stroke="currentColor" stroke-width="1.4"/>' },
      { id: 'ruler', titleKey: 'charts.toolRuler', fallback: '量測尺', svg: '<path d="M3 14L14 3l3 3L6 17z" fill="none" stroke="currentColor" stroke-width="1.3"/>' }
    ];

    const html = tools
      .map(
        (tl, idx) =>
          `<button type="button" class="tv-rail-btn ${idx === 0 ? 'active' : ''}" data-tool="${tl.id}" data-i18n-title="${tl.titleKey}" title="${escapeHtml(t(tl.titleKey, null, tl.fallback))}">
            <svg width="14" height="14" viewBox="0 0 20 20">${tl.svg}</svg>
          </button>`
      )
      .join('') +
      `<div class="tv-rail-sep"></div>
      <button type="button" class="tv-rail-btn" data-magnet="toggle" data-i18n-title="charts.toolMagnet" title="${escapeHtml(t('charts.toolMagnet', null, '磁鐵吸附 OHLC'))}">
        <svg width="14" height="14" viewBox="0 0 20 20"><path d="M5 4v6a5 5 0 0010 0V4" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M5 4h2v2H5zM13 4h2v2h-2z" fill="currentColor"/></svg>
      </button>
      <button type="button" class="tv-rail-btn" data-clear="drawings" data-i18n-title="charts.toolClearDrawings" title="${escapeHtml(t('charts.toolClearDrawings', null, '清除畫線'))}">
        <svg width="14" height="14" viewBox="0 0 20 20"><path d="M4 6h12M7 6V4h6v2M6 6l1 10h6l1-10" fill="none" stroke="currentColor" stroke-width="1.4"/></svg>
      </button>`;

    railEl.innerHTML = html;

    railEl.querySelectorAll('[data-tool]').forEach((btn) => {
      btn.addEventListener('click', () => {
        railEl.querySelectorAll('[data-tool]').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        chartObj.setTool(btn.dataset.tool);
      });
    });

    const magBtn = railEl.querySelector('[data-magnet]');
    magBtn.addEventListener('click', () => {
      magBtn.classList.toggle('active');
      chartObj.setMagnet(magBtn.classList.contains('active'));
    });

    railEl.querySelector('[data-clear]').addEventListener('click', () => {
      chartObj.clearDrawings();
    });
  }

  function renderAll() {
    const asset = ASSETS[state.symbol];
    if (!asset) return;
    applyThemeAttrs();
    updateSimTags(asset);
    renderTimestamps(asset);
    renderActiveQuoteBar(asset);
    renderMacroWidgets();
    renderTickerStrip();
    renderCharts(asset);
    renderPriceDesc(asset);
    loadFibEntry(asset);
    renderMonteCarlo(asset);
    renderAllMacroCharts();
  }

  function refreshAllThemesAndCharts() {
    applyThemeAttrs();
    dailyChart.applyTheme();
    weeklyChart.applyTheme();
    mcChart.render();
    renderAllMacroCharts();
    renderAllMiniSparklines();
  }

  function bindSymbolSearch() {
    const input = document.getElementById('symbolInput');
    const goBtn = document.getElementById('symbolSubmitBtn');
    const dropdown = document.getElementById('symbolDropdown');
    const wrap = document.getElementById('symbolSearchWrap');

    input.value = state.symbol;

    const showSuggestions = (query) => {
      const q = String(query || '')
        .replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0))
        .replace(/\u3000/g, ' ')
        .trim()
        .toUpperCase();
      const matches = QUICK_UNIVERSE.filter(
        (item) => !q || item.symbol.includes(q) || item.name.toUpperCase().includes(q)
      ).slice(0, 12);

      let html = matches
        .map(
          (m) => `
          <button type="button" class="symbol-opt" data-pick="${escapeHtml(m.symbol)}">
            <span>${escapeHtml(m.symbol)}</span>
            <span class="so-name">${escapeHtml(m.name)}</span>
          </button>`
        )
        .join('');

      const tyoName = escapeHtml(t('watchlist.searchTyo', null, '日股 東證'));
      if (/^\d{4}$/.test(q) && !matches.some((m) => m.symbol === `${q}.T`)) {
        html += `
          <button type="button" class="symbol-opt" data-pick="${escapeHtml(q)}.T">
            <span>${escapeHtml(q)}.T</span>
            <span class="so-name">${tyoName}</span>
          </button>`;
      } else if (/^\d(?=[0-9A-Z]*[A-Z])[0-9A-Z]{3}$/.test(q) && !matches.some((m) => m.symbol === `${q}.T`)) {
        html += `
          <button type="button" class="symbol-opt" data-pick="${escapeHtml(q)}.T">
            <span>${escapeHtml(q)}.T</span>
            <span class="so-name">${tyoName}</span>
          </button>`;
      }

      if (q && !matches.some((m) => m.symbol === q)) {
        const hint = /^\d{4}$/.test(q)
          ? t('watchlist.loadCodeAuto', null, '載入代碼（自動偵測）')
          : t('watchlist.loadCode', null, '載入代碼');
        html += `
          <button type="button" class="symbol-opt" data-pick="${escapeHtml(q)}">
            <span>${escapeHtml(q)}</span>
            <span class="so-name">${escapeHtml(hint)}</span>
          </button>`;
      }

      dropdown.innerHTML = html;
      dropdown.hidden = !html;

      dropdown.querySelectorAll('.symbol-opt').forEach((btn) => {
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          selectSymbol(btn.dataset.pick);
        });
      });
    };

    input.addEventListener('focus', () => {
      input.select();
      showSuggestions('');
    });
    input.addEventListener('click', () => {
      if (dropdown.hidden) showSuggestions('');
    });
    input.addEventListener('input', () => showSuggestions(input.value));
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        selectSymbol(input.value);
      } else if (e.key === 'Escape') {
        dropdown.hidden = true;
        input.blur();
      }
    });
    goBtn.addEventListener('click', () => selectSymbol(input.value));
    document.addEventListener('click', (e) => {
      if (!wrap.contains(e.target)) dropdown.hidden = true;
    });
  }

  const CHART_PARAM_SPECS = [
    ['dMaFast', 'daily', 'maFast', false],
    ['dMaSlow', 'daily', 'maSlow', false],
    ['dVmaFast', 'daily', 'vmaFast', false],
    ['dVmaSlow', 'daily', 'vmaSlow', false],
    ['dBbPeriod', 'daily', 'bbPeriod', false],
    ['dBbMult', 'daily', 'bbMult', true],
    ['dRsiPeriod', 'daily', 'rsiPeriod', false],
    ['dVwapPeriod', 'daily', 'vwapPeriod', false],
    ['dMacdFast', 'daily', 'macdFast', false],
    ['dMacdSlow', 'daily', 'macdSlow', false],
    ['dMacdSignal', 'daily', 'macdSignal', false],
    ['dSwingLen', 'daily', 'swingLen', false],
    ['dSmvZ', 'daily', 'smvZ', true],
    ['dTargetPe', 'daily', 'targetPe', true],
    ['dManualEps', 'daily', 'manualEps', true],
    ['dTargetPb', 'daily', 'targetPb', true],
    ['dManualBvps', 'daily', 'manualBvps', true],
    ['wMaFast', 'weekly', 'maFast', false],
    ['wMaMid', 'weekly', 'maMid', false],
    ['wMaSlow', 'weekly', 'maSlow', false],
    ['wVmaFast', 'weekly', 'vmaFast', false],
    ['wVmaSlow', 'weekly', 'vmaSlow', false],
    ['wBbPeriod', 'weekly', 'bbPeriod', false],
    ['wRsiPeriod', 'weekly', 'rsiPeriod', false],
    ['wMacdFast', 'weekly', 'macdFast', false],
    ['wMacdSlow', 'weekly', 'macdSlow', false],
    ['wMacdSignal', 'weekly', 'macdSignal', false],
    ['wSwingLen', 'weekly', 'swingLen', false],
    ['wSmvZ', 'weekly', 'smvZ', true],
    ['wTargetPe', 'weekly', 'targetPe', true],
    ['wManualEps', 'weekly', 'manualEps', true],
    ['wTargetPb', 'weekly', 'targetPb', true],
    ['wManualBvps', 'weekly', 'manualBvps', true]
  ];

  const IND_STATE_MAP = {
    ma: 'showMA',
    vma: 'showVMA',
    bb: 'showBB',
    vwap: 'showVWAP',
    macd: 'showMACD',
    rsi: 'showRSI',
    liq: 'showLIQ',
    sr: 'showSR',
    smv: 'showSMV',
    pe: 'showPE',
    pb: 'showPB',
    margin: 'showMargin',
    orders: 'showOrders',
    forecast: 'showForecast'
  };

  function updateSecondaryRangeBtns() {
    const wrap = document.getElementById('weeklyRangeBtns');
    if (!wrap) return;
    if (state.secondaryTf === 'monthly') {
      wrap.innerHTML = `
        <button type="button" class="tv-b-btn" data-range="12">1Y</button>
        <button type="button" class="tv-b-btn" data-range="36">3Y</button>
        <button type="button" class="tv-b-btn active" data-range="60">5Y</button>
        <button type="button" class="tv-b-btn" data-range="9999">ALL</button>
      `;
      weeklyChart.visibleBars = 60;
    } else {
      wrap.innerHTML = `
        <button type="button" class="tv-b-btn" data-range="26">6M</button>
        <button type="button" class="tv-b-btn" data-range="52">1Y</button>
        <button type="button" class="tv-b-btn active" data-range="140">3Y</button>
        <button type="button" class="tv-b-btn" data-range="9999">ALL</button>
      `;
      weeklyChart.visibleBars = 140;
    }
  }

  function syncChartUiButtonsFromCharts() {
    [
      ['daily', dailyChart],
      ['weekly', weeklyChart]
    ].forEach(([kind, chartObj]) => {
      const bar = document.querySelector(`.tv-bottom-bar[data-chart="${kind}"]`);
      if (bar) {
        const gridBtn = bar.querySelector('[data-grid="toggle"]');
        const pctBtn = bar.querySelector('[data-scale="pct"]');
        const logBtn = bar.querySelector('[data-scale="log"]');
        const autoBtn = bar.querySelector('[data-scale="auto"]');
        if (gridBtn) gridBtn.classList.toggle('active', Boolean(chartObj.gridVisible));
        if (pctBtn) pctBtn.classList.toggle('active', chartObj.scaleMode === 'pct');
        if (logBtn) logBtn.classList.toggle('active', chartObj.scaleMode === 'log');
        if (autoBtn) autoBtn.classList.toggle('active', Boolean(chartObj.autoScale));
        bar.querySelectorAll('.tv-ranges [data-range]').forEach((b) => {
          b.classList.toggle('active', parseInt(b.dataset.range, 10) === chartObj.visibleBars);
        });
      }
      const rail = document.getElementById(kind === 'daily' ? 'dailyToolRail' : 'weeklyToolRail');
      if (rail) {
        const magBtn = rail.querySelector('[data-magnet="toggle"]');
        if (magBtn) magBtn.classList.toggle('active', Boolean(chartObj.magnet));
      }
    });
  }

  function collectPageState() {
    const dailyParamBar = document.getElementById('dailyParamBar');
    const weeklyParamBar = document.getElementById('weeklyParamBar');
    const fibOvObj = {};
    fibOverrides.forEach((ov, sym) => {
      if (!ov || typeof ov !== 'object') return;
      const tp = Number(ov.targetPrice);
      const bp = Number(ov.basePrice);
      const entry = {};
      if (Number.isFinite(tp) && tp > 0) entry.targetPrice = tp;
      if (Number.isFinite(bp) && bp > 0) entry.basePrice = bp;
      if (entry.targetPrice !== undefined || entry.basePrice !== undefined) {
        fibOvObj[sym] = entry;
      }
    });
    return {
      version: 2,
      savedAt: new Date().toISOString(),
      symbol: state.symbol,
      theme: state.theme,
      kdir: state.kdir,
      kfill: state.kfill,
      descSample: state.descSample,
      fibOverrides: fibOvObj,
      mcHorizon: state.mcHorizon,
      mcPaths: state.mcPaths,
      mcVolMode: state.mcVolMode,
      forecast: {
        useMcFallback: Boolean(state.forecast.useMcFallback),
        activeGroup: state.forecast.activeGroup,
        visibleGroups: { ...state.forecast.visibleGroups },
        enabledModels: Array.from(state.forecast.enabledModels)
      },
      expandedChart: state.expandedChart,
      secondaryTf: state.secondaryTf,
      crosshairSync: {
        vertical: Boolean(state.crosshairSync && state.crosshairSync.vertical),
        horizontal: Boolean(state.crosshairSync && state.crosshairSync.horizontal)
      },
      daily: { ...state.daily },
      weekly: { ...state.weekly },
      paramBars: {
        daily: Boolean(dailyParamBar && !dailyParamBar.hidden),
        weekly: Boolean(weeklyParamBar && !weeklyParamBar.hidden)
      },
      charts: {
        daily: typeof dailyChart.exportState === 'function' ? dailyChart.exportState() : null,
        weekly: typeof weeklyChart.exportState === 'function' ? weeklyChart.exportState() : null
      }
    };
  }

  function syncAllControlsFromState() {
    CHART_PARAM_SPECS.forEach(([id, groupKey, field]) => {
      const el = document.getElementById(id);
      if (el && state[groupKey] && state[groupKey][field] !== undefined) {
        el.value = state[groupKey][field];
      }
    });

    document.querySelectorAll('[data-ind]').forEach((btn) => {
      const cfg = state[btn.dataset.chart];
      const key = IND_STATE_MAP[btn.dataset.ind];
      if (cfg && key && cfg[key] !== undefined) {
        btn.classList.toggle('active', Boolean(cfg[key]));
      }
    });

    const descSel = document.getElementById('descSampleSelect');
    if (descSel) descSel.value = String(state.descSample);

    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && v !== undefined && v !== null) el.value = v;
    };
    setVal('symbolInput', state.symbol);
    setVal('mcHorizonSelect', String(state.mcHorizon));
    setVal('mcPathsSelect', String(state.mcPaths));
    setVal('mcVolModeSelect', state.mcVolMode);

    const fcOnBtn = document.getElementById('btnForecastOnChart');
    if (fcOnBtn) {
      fcOnBtn.classList.toggle('active', Boolean(state.daily.showForecast || state.weekly.showForecast));
    }

    const fibOnBtn = document.getElementById('btnFibOnChart');
    if (fibOnBtn) {
      fibOnBtn.classList.toggle('active', Boolean(state.daily.showOrders || state.weekly.showOrders));
    }

    const tfSwitch = document.getElementById('secondaryTfSwitch');
    if (tfSwitch) {
      tfSwitch.querySelectorAll('.tf-btn').forEach((b) => {
        b.classList.toggle('active', b.dataset.tf === state.secondaryTf);
      });
    }
    updateSecondaryRangeBtns();

    const grid = document.getElementById('workstationGrid');
    if (grid) {
      grid.classList.remove('expand-daily', 'expand-weekly');
      if (state.expandedChart === 'daily' || state.expandedChart === 'weekly') {
        grid.classList.add(state.expandedChart === 'daily' ? 'expand-daily' : 'expand-weekly');
      }
      document.querySelectorAll('[data-expand]').forEach((b) => {
        b.classList.toggle('active', b.dataset.expand === state.expandedChart);
      });
    }

    syncCrosshairButtonsFromState();
    syncChartUiButtonsFromCharts();
  }

  function applySavedSnapshot(snap, opts = {}) {
    if (!snap || typeof snap !== 'object') return false;
    if (typeof snap.theme === 'string' && snap.theme) state.theme = snap.theme;
    if (typeof snap.kdir === 'string' && snap.kdir) state.kdir = snap.kdir;
    if (typeof snap.kfill === 'string' && snap.kfill) state.kfill = snap.kfill;
    if (opts.restoreSymbol && typeof snap.symbol === 'string' && snap.symbol.trim()) {
      state.symbol = snap.symbol.trim().toUpperCase();
    }
    if (Number.isFinite(Number(snap.descSample))) state.descSample = Number(snap.descSample);
    if (Number.isFinite(Number(snap.mcHorizon)) && Number(snap.mcHorizon) > 0) state.mcHorizon = Number(snap.mcHorizon);
    if (Number.isFinite(Number(snap.mcPaths)) && Number(snap.mcPaths) > 0) state.mcPaths = Number(snap.mcPaths);
    if (snap.mcVolMode === 'hv20' || snap.mcVolMode === 'hv60') state.mcVolMode = snap.mcVolMode;
    state.expandedChart = snap.expandedChart === 'daily' || snap.expandedChart === 'weekly' ? snap.expandedChart : null;
    state.secondaryTf = snap.secondaryTf === 'monthly' ? 'monthly' : 'weekly';
    if (snap.crosshairSync && typeof snap.crosshairSync === 'object') {
      if (typeof snap.crosshairSync.vertical === 'boolean') {
        state.crosshairSync.vertical = snap.crosshairSync.vertical;
        localStorage.setItem('qt_sync_crosshair_v', snap.crosshairSync.vertical ? '1' : '0');
      }
      if (typeof snap.crosshairSync.horizontal === 'boolean') {
        state.crosshairSync.horizontal = snap.crosshairSync.horizontal;
        localStorage.setItem('qt_sync_crosshair_h', snap.crosshairSync.horizontal ? '1' : '0');
      }
    }

    if (snap.daily && typeof snap.daily === 'object') Object.assign(state.daily, snap.daily);
    if (snap.weekly && typeof snap.weekly === 'object') Object.assign(state.weekly, snap.weekly);

    if (snap.forecast && typeof snap.forecast === 'object') {
      if (typeof snap.forecast.useMcFallback === 'boolean') state.forecast.useMcFallback = snap.forecast.useMcFallback;
      if (typeof snap.forecast.activeGroup === 'string') state.forecast.activeGroup = snap.forecast.activeGroup;
      if (snap.forecast.visibleGroups && typeof snap.forecast.visibleGroups === 'object') {
        Object.assign(state.forecast.visibleGroups, snap.forecast.visibleGroups);
      }
      if (Array.isArray(snap.forecast.enabledModels)) {
        const validIds = new Set(FORECAST_MODELS.map((m) => m.id));
        const picked = snap.forecast.enabledModels.filter((id) => validIds.has(id));
        state.forecast.enabledModels = new Set(picked);
      }
    }

    fibOverrides.clear();
    if (snap.fibOverrides && typeof snap.fibOverrides === 'object') {
      Object.entries(snap.fibOverrides).forEach(([sym, ov]) => {
        if (!ov || typeof ov !== 'object') return;
        const tp = Number(ov.targetPrice);
        const bp = Number(ov.basePrice);
        const parsed = {};
        if (Number.isFinite(tp) && tp > 0) parsed.targetPrice = tp;
        if (Number.isFinite(bp) && bp > 0) parsed.basePrice = bp;
        if (parsed.targetPrice !== undefined || parsed.basePrice !== undefined) {
          fibOverrides.set(sym, parsed);
        }
      });
    }

    if (snap.paramBars && typeof snap.paramBars === 'object') {
      [
        ['daily', 'dailyParamBar'],
        ['weekly', 'weeklyParamBar']
      ].forEach(([kind, barId]) => {
        const show = Boolean(snap.paramBars[kind]);
        const bar = document.getElementById(barId);
        const toggleBtn = document.querySelector(`[data-param-toggle="${kind}"]`);
        if (bar) bar.hidden = !show;
        if (toggleBtn) toggleBtn.classList.toggle('active', show);
      });
    }

    pendingChartRestore = snap.charts && typeof snap.charts === 'object' ? snap.charts : null;

    localStorage.setItem('qt_theme', state.theme);
    localStorage.setItem('qt_kdir', state.kdir);
    localStorage.setItem('qt_kfill', state.kfill);
    localStorage.setItem('qt_symbol', state.symbol);

    applyThemeAttrs();
    syncAllControlsFromState();

    if (opts.triggerSymbolLoad && state.symbol) {
      selectSymbol(state.symbol, { keepPendingCharts: Boolean(pendingChartRestore) });
    }
    return true;
  }

  function flashSaveFeedback(label) {
    const btn = document.getElementById('btnSaveState');
    if (!btn) return;
    btn.textContent = label || t('topbar.savedToast', null, '已儲存 ✓');
    btn.classList.add('saved');
    btn.title = t('topbar.saveStateTitleAt', { time: nowHMS() }, `一鍵儲存當前頁面狀態 (Ctrl+S) · 上次儲存 ${nowHMS()}`);
    if (saveFeedbackTimer) clearTimeout(saveFeedbackTimer);
    saveFeedbackTimer = setTimeout(() => {
      btn.textContent = t('topbar.saveState', null, '儲存狀態');
      btn.classList.remove('saved');
    }, 2200);
  }

  async function saveCurrentPageState() {
    const snap = collectPageState();
    try {
      localStorage.setItem(STORAGE_STATE_KEY, JSON.stringify(snap));
      localStorage.setItem('qt_theme', state.theme);
      localStorage.setItem('qt_kdir', state.kdir);
      localStorage.setItem('qt_kfill', state.kfill);
      localStorage.setItem('qt_symbol', state.symbol);
    } catch (_) {}

    if (typeof persistSavedState === 'function') {
      await persistSavedState(snap);
    }
    flashSaveFeedback(t('topbar.savedToast', null, '已儲存 ✓'));
    return snap;
  }

  function bindChartParamInputs() {
    const bindNum = (id, targetObj, key, isFloat, chartKind) => {
      const el = document.getElementById(id);
      if (!el) return;
      const minVal = parseFloat(el.min) || (isFloat ? 0.5 : 2);
      const maxVal = parseFloat(el.max) || 250;
      const applyVal = (clamp) => {
        let val = isFloat ? parseFloat(el.value) : parseInt(el.value, 10);
        if (!Number.isFinite(val)) {
          if (clamp) el.value = targetObj[key];
          return;
        }
        if (clamp) {
          val = Math.max(minVal, Math.min(maxVal, val));
          el.value = val;
        } else if (val < minVal || val > maxVal) {
          return;
        }
        targetObj[key] = val;
        const asset = ASSETS[state.symbol];
        if (!asset) return;
        if (chartKind === 'daily') {
          renderDailyChart(asset, true);
          syncFibOrderLines(asset, activeFibData);
        } else {
          renderWeeklyChart(asset, true);
        }
      };
      el.addEventListener('input', () => applyVal(false));
      el.addEventListener('change', () => applyVal(true));
    };

    CHART_PARAM_SPECS.forEach(([id, groupKey, field, isFloat]) => {
      bindNum(id, state[groupKey], field, isFloat, groupKey);
    });
  }

  // ---------------------------------------------------------------- Left Sidebar (Watchlist / Models / Sources)
  function setActiveView(view) {
    const nextView = view === 'portfolio' ? 'portfolio' : 'terminal';
    state.activeView = nextView;
    const grid = document.getElementById('workstationGrid');
    const pf = document.getElementById('portfolioWorkspace');
    const pfBtn = document.getElementById('btnSidebarPortfolio');
    if (grid) grid.hidden = nextView !== 'terminal';
    if (pf) pf.hidden = nextView !== 'portfolio';
    if (pfBtn) {
      pfBtn.classList.toggle('active', nextView === 'portfolio');
      pfBtn.setAttribute('aria-pressed', nextView === 'portfolio' ? 'true' : 'false');
    }
    if (nextView === 'portfolio') {
      setSidebarState(false);
      if (window.WatchlistNews && typeof window.WatchlistNews.close === 'function') {
        window.WatchlistNews.close();
      }
      if (window.PortfolioWorkspace && typeof window.PortfolioWorkspace.onActivate === 'function') {
        window.PortfolioWorkspace.onActivate();
      }
    } else {
      requestAnimationFrame(() => {
        dailyChart.resize();
        weeklyChart.resize();
        mcChart.render();
      });
    }
  }

  function setSidebarState(expanded, tab) {
    const sb = document.getElementById('leftSidebar');
    const toggleBtn = document.getElementById('btnSidebarToggle');
    if (typeof expanded === 'boolean') state.sidebar.expanded = expanded;
    if (tab) state.sidebar.tab = tab;

    if (sb) sb.classList.toggle('collapsed', !state.sidebar.expanded);
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', state.sidebar.expanded ? 'true' : 'false');

    document.querySelectorAll('[data-sb-tab]').forEach((btn) => {
      btn.classList.toggle('active', state.sidebar.expanded && btn.dataset.sbTab === state.sidebar.tab);
    });
    document.querySelectorAll('[data-sb-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.sbPanel !== state.sidebar.tab;
    });

    requestAnimationFrame(() => {
      dailyChart.resize();
      weeklyChart.resize();
      mcChart.render();
    });
  }

  function setWatchlistStatus(msg, kind) {
    const el = document.getElementById('watchlistStatus');
    if (!el) return;
    el.textContent = msg || '';
    el.className = `sb-status mono${kind ? ' ' + kind : ''}`;
  }

  function renderWatchlist() {
    const listEl = document.getElementById('watchlistList');
    const cntEl = document.getElementById('watchlistCount');
    if (cntEl) cntEl.textContent = String(state.watchlist.length);
    updateWatchlistAddCurrentBtn();
    if (!listEl) return;

    if (!state.watchlist.length) {
      const guideHtml = escapeHtml(t('watchlist.emptyGuide', null, '尚無儲存個股\n輸入代碼或點「加入當前標的」\n將即時同步至後端')).replace(/\n/g, '<br/>');
      listEl.innerHTML = `<div class="sb-wl-empty">${guideHtml}</div>`;
      return;
    }

    listEl.innerHTML = state.watchlist
      .map((item) => {
        const sym = item.symbol;
        const a = ASSETS[sym];
        const hasLive = a && a.source === 'live' && a.stats && Number.isFinite(a.stats.spot);
        const priceTxt = hasLive ? formatPrice(a.stats.spot, a.decimals, a.tick) : '--';
        const pct = hasLive && Number.isFinite(a.chgPct) ? a.chgPct : null;
        const pctCls = pct === null ? 'neu' : pct >= 0 ? 'up' : 'down';
        const pctTxt = pct === null ? '--' : `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`;
        const activeCls = sym === state.symbol ? 'active' : '';
        return `
          <div class="sb-wl-item ${activeCls}" data-wl-sym="${escapeHtml(sym)}" title="${escapeHtml(t('watchlist.loadItemTitle', { symbol: sym }, `點擊載入 ${sym}`))}">
            <div class="sb-wl-main">
              <div class="sb-wl-top">
                <span class="sb-wl-sym mono">${escapeHtml(sym)}</span>
                <span class="sb-wl-price mono">${priceTxt}</span>
              </div>
              <div class="sb-wl-bot">
                <span class="sb-wl-name">${escapeHtml(item.name || sym)}</span>
                <span class="mono ${pctCls}">${pctTxt}</span>
              </div>
            </div>
            <button type="button" class="sb-wl-del" data-wl-del="${escapeHtml(sym)}" title="${escapeHtml(t('watchlist.removeItemTitle', { symbol: sym }, `從後端移除 ${sym}`))}" aria-label="${escapeHtml(t('watchlist.removeItemAria', { symbol: sym }, `移除 ${sym}`))}">×</button>
          </div>
        `;
      })
      .join('');

    listEl.querySelectorAll('.sb-wl-item').forEach((row) => {
      row.addEventListener('click', (e) => {
        if (e.target.closest('[data-wl-del]')) return;
        const sym = row.dataset.wlSym;
        if (sym) selectSymbol(sym);
      });
    });

    listEl.querySelectorAll('[data-wl-del]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const sym = btn.dataset.wlDel;
        if (sym) handleRemoveWatchlist(sym);
      });
    });
  }

  async function refreshWatchlistQuotes() {
    if (!state.watchlist.length || typeof fetchLiveQuotes !== 'function') return;
    const syms = state.watchlist.map((it) => it.symbol);
    const res = await fetchLiveQuotes(syms);
    if (!res || !res.ok || !Array.isArray(res.quotes)) return;
    res.quotes.forEach((q) => {
      if (!q || !q.symbol || q.source !== 'live' || !Number.isFinite(Number(q.spot))) return;
      if (ASSETS[q.symbol]) {
        applyLiveQuotePatch(q.symbol, q);
      } else {
        resolveSymbol(q.symbol);
        applyLiveQuotePatch(q.symbol, q);
      }
      if (q.name && ASSETS[q.symbol]) ASSETS[q.symbol].name = q.name;
    });
    renderWatchlist();
  }

  async function loadWatchlist() {
    if (typeof fetchWatchlist !== 'function') return;
    const res = await fetchWatchlist();
    if (res && res.ok && Array.isArray(res.items)) {
      state.watchlist = res.items;
      renderWatchlist();
      refreshWatchlistQuotes();
      if (window.WatchlistNews && typeof window.WatchlistNews.onWatchlistChanged === 'function') {
        window.WatchlistNews.onWatchlistChanged(state.watchlist);
      }
    }
  }

  async function handleAddWatchlist(rawSym, rawName) {
    const norm = normalizeSymbolInput(rawSym);
    if (!norm) {
      setWatchlistStatus(t('watchlist.invalidCode', null, '請輸入有效代碼'), 'err');
      return;
    }
    setWatchlistStatus(t('watchlist.adding', { symbol: norm }, `新增 ${norm} 中…`), '');
    const asset = ASSETS[norm];
    const name = rawName || (asset && asset.name) || '';
    const res = await addWatchlistSymbol(norm, name);
    if (!res || !res.ok) {
      setWatchlistStatus((res && res.error) || t('watchlist.addFail', { reason: '' }, '新增失敗'), 'err');
      return;
    }
    state.watchlist = Array.isArray(res.items) ? res.items : state.watchlist;
    const input = document.getElementById('watchlistAddInput');
    if (input) input.value = '';
    setWatchlistStatus(
      res.duplicate
        ? t('watchlist.exists', { symbol: res.item.symbol }, `${res.item.symbol} 已存在`)
        : t('watchlist.addSuccess', { symbol: res.item.symbol }, `已加入 ${res.item.symbol}`),
      'ok'
    );
    renderWatchlist();
    refreshWatchlistQuotes();
    if (window.WatchlistNews && typeof window.WatchlistNews.onWatchlistChanged === 'function') {
      window.WatchlistNews.onWatchlistChanged(state.watchlist, { addedSymbol: norm });
    }
  }

  async function handleRemoveWatchlist(sym) {
    if (!sym) return;
    setWatchlistStatus(t('watchlist.removing', { symbol: sym }, `移除 ${sym} 中…`), '');
    const res = await removeWatchlistSymbol(sym);
    if (!res || !res.ok) {
      setWatchlistStatus((res && res.error) || t('watchlist.removeFail', { reason: '' }, '移除失敗'), 'err');
      return;
    }
    state.watchlist = Array.isArray(res.items) ? res.items : state.watchlist.filter((it) => it.symbol !== sym);
    setWatchlistStatus(t('watchlist.removeSuccess', { symbol: sym }, `已移除 ${sym}`), 'ok');
    renderWatchlist();
    if (window.WatchlistNews && typeof window.WatchlistNews.onWatchlistChanged === 'function') {
      window.WatchlistNews.onWatchlistChanged(state.watchlist);
    }
  }

  function renderSidebarModelsPanel() {
    const fc = state.forecast;
    const badge = document.getElementById('sbQgStateBadge');
    if (badge) {
      badge.textContent = fc.qgStarting
        ? t('models.starting', null, '啟動中')
        : fc.qgOnline
          ? t('models.onlinePill', null, '連線')
          : t('models.offline', null, '離線');
      badge.className = `sb-badge mono ${fc.qgOnline ? 'up' : fc.qgStarting ? 'accent-val' : 'is-offline'}`;
    }

    const wkGrid = document.getElementById('sbWorkerGrid');
    if (wkGrid) {
      const wks = fc.qgWorkers || {};
      const map = {
        gateway: fc.qgOnline || Object.values(wks).some(Boolean),
        trainable: Boolean(wks.trainable),
        kronos: Boolean(wks.kronos),
        autogluon: Boolean(wks.autogluon)
      };
      wkGrid.querySelectorAll('[data-wk]').forEach((el) => {
        const up = Boolean(map[el.dataset.wk]);
        el.classList.toggle('up', up);
        el.classList.toggle('is-offline', !up && !fc.qgStarting);
      });
    }

    const startBtn = document.getElementById('sbBtnStartQg');
    if (startBtn) {
      startBtn.disabled = Boolean(fc.qgOnline || fc.qgStarting);
      startBtn.textContent = fc.qgOnline
        ? t('models.alreadyOnline', null, '已上線')
        : fc.qgStarting
          ? t('models.startingEllipsis', null, '啟動中…')
          : t('models.start', null, '啟動服務');
    }

    document.querySelectorAll('#sbEngineSwitch .sb-seg-btn').forEach((btn) => {
      const isMc = btn.dataset.engine === 'mc';
      btn.classList.toggle('active', isMc ? fc.useMcFallback : !fc.useMcFallback);
    });

    const hSel = document.getElementById('sbHorizonSelect');
    if (hSel) hSel.value = String(state.mcHorizon);
    const pSel = document.getElementById('sbMcPathsSelect');
    if (pSel) pSel.value = String(state.mcPaths);
    const vSel = document.getElementById('sbMcVolSelect');
    if (vSel) vSel.value = state.mcVolMode;

    const dChk = document.getElementById('sbDailyForecastChk');
    if (dChk) dChk.checked = Boolean(state.daily.showForecast);
    const wChk = document.getElementById('sbWeeklyForecastChk');
    if (wChk) wChk.checked = Boolean(state.weekly.showForecast);

    const modList = document.getElementById('sbModelList');
    if (modList) {
      modList.innerHTML = FORECAST_MODELS.map((m) => {
        const checked = fc.enabledModels.has(m.id) ? 'checked' : '';
        const grpTxt = m.group === 'tech' ? t('models.techGroup', null, 'K棒') : t('models.macroGroup', null, '總經');
        return `
          <label class="sb-check">
            <span class="sb-check-left">
              <input type="checkbox" data-sb-model="${m.id}" ${checked} />
              <i class="sb-m-dot" style="background:${m.color}"></i>
              <span>${escapeHtml(getModelDisplayLabel(m))}</span>
            </span>
            <span class="sb-tag">${escapeHtml(grpTxt)}</span>
          </label>
        `;
      }).join('');
      modList.querySelectorAll('[data-sb-model]').forEach((chk) => {
        chk.addEventListener('change', () => {
          const mid = chk.dataset.sbModel;
          const asset = ASSETS[state.symbol];
          if (asset) {
            if (chk.checked !== fc.enabledModels.has(mid)) toggleForecastModel(mid);
          } else {
            if (chk.checked) fc.enabledModels.add(mid);
            else fc.enabledModels.delete(mid);
            renderSidebarModelsPanel();
          }
        });
      });
    }

    const grpList = document.getElementById('sbGroupList');
    if (grpList) {
      grpList.innerHTML = FORECAST_GROUPS.map((g) => {
        const vis = fc.visibleGroups[g.id] !== false;
        const focused = fc.activeGroup === g.id;
        const gLabel = getGroupDisplayLabel(g.id, g.label);
        return `
          <div class="sb-check">
            <label class="sb-check-left">
              <input type="checkbox" data-sb-grp-vis="${g.id}" ${vis ? 'checked' : ''} />
              <span>${escapeHtml(t('models.curveSuffix', { label: gLabel }, `${gLabel}曲線`))}</span>
            </label>
            <button type="button" class="chip-btn ${focused ? 'active' : ''}" data-sb-grp-focus="${g.id}">${escapeHtml(t('models.focus', null, '焦點'))}</button>
          </div>
        `;
      }).join('');
      grpList.querySelectorAll('[data-sb-grp-vis]').forEach((chk) => {
        chk.addEventListener('change', () => {
          fc.visibleGroups[chk.dataset.sbGrpVis] = chk.checked;
          const asset = ASSETS[state.symbol];
          if (asset) renderForecastPanel(asset);
        });
      });
      grpList.querySelectorAll('[data-sb-grp-focus]').forEach((btn) => {
        btn.addEventListener('click', () => {
          fc.activeGroup = btn.dataset.sbGrpFocus;
          fc.visibleGroups[fc.activeGroup] = true;
          const asset = ASSETS[state.symbol];
          if (asset) renderForecastPanel(asset);
          else renderSidebarModelsPanel();
        });
      });
    }
  }

  function bindSidebarControls() {
    const toggleBtn = document.getElementById('btnSidebarToggle');
    if (toggleBtn) {
      toggleBtn.addEventListener('click', () => {
        setSidebarState(!state.sidebar.expanded, state.sidebar.tab);
      });
    }

    const pfBtn = document.getElementById('btnSidebarPortfolio');
    if (pfBtn) {
      pfBtn.addEventListener('click', () => {
        setActiveView(state.activeView === 'portfolio' ? 'terminal' : 'portfolio');
      });
    }

    document.querySelectorAll('[data-sb-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const tab = btn.dataset.sbTab;
        if (state.sidebar.expanded && state.sidebar.tab === tab) {
          setSidebarState(false, tab);
        } else {
          setSidebarState(true, tab);
        }
      });
    });

    const wlInput = document.getElementById('watchlistAddInput');
    const wlAddBtn = document.getElementById('btnWatchlistAdd');
    const wlCurBtn = document.getElementById('btnWatchlistAddCurrent');
    if (wlAddBtn && wlInput) {
      wlAddBtn.addEventListener('click', () => handleAddWatchlist(wlInput.value));
      wlInput.addEventListener('keydown', (e) => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter') {
          e.preventDefault();
          handleAddWatchlist(wlInput.value);
        }
      });
    }
    if (wlCurBtn) {
      wlCurBtn.addEventListener('click', () => {
        if (!state.symbol) return;
        const asset = ASSETS[state.symbol];
        handleAddWatchlist(state.symbol, asset ? asset.name : '');
      });
    }

    const sbStart = document.getElementById('sbBtnStartQg');
    if (sbStart) sbStart.addEventListener('click', () => handleStartQuantGlass());
    const sbRefresh = document.getElementById('sbBtnRefreshQg');
    if (sbRefresh) sbRefresh.addEventListener('click', () => probeQuantGlassHealth(false));

    document.querySelectorAll('#sbEngineSwitch .sb-seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextMc = btn.dataset.engine === 'mc';
        if (state.forecast.useMcFallback === nextMc) return;
        state.forecast.useMcFallback = nextMc;
        const asset = ASSETS[state.symbol];
        if (nextMc) {
          closeAllForecastStreams();
          if (asset) renderForecastPanel(asset);
          else updateForecastHeaderUI();
        } else if (asset) {
          maybeAutoStreamForecast(asset);
        } else {
          updateForecastHeaderUI();
        }
      });
    });

    const sbHor = document.getElementById('sbHorizonSelect');
    if (sbHor) {
      sbHor.addEventListener('change', (e) => {
        const mainHor = document.getElementById('mcHorizonSelect');
        if (mainHor) {
          mainHor.value = e.target.value;
          mainHor.dispatchEvent(new Event('change'));
        } else {
          state.mcHorizon = parseInt(e.target.value, 10) || 30;
        }
      });
    }

    const sbPaths = document.getElementById('sbMcPathsSelect');
    if (sbPaths) {
      sbPaths.addEventListener('change', (e) => {
        state.mcPaths = parseInt(e.target.value, 10) || 500;
        const mainP = document.getElementById('mcPathsSelect');
        if (mainP) mainP.value = String(state.mcPaths);
        if (ASSETS[state.symbol]) renderForecastPanel(ASSETS[state.symbol]);
      });
    }

    const sbVol = document.getElementById('sbMcVolSelect');
    if (sbVol) {
      sbVol.addEventListener('change', (e) => {
        state.mcVolMode = e.target.value;
        const mainV = document.getElementById('mcVolModeSelect');
        if (mainV) mainV.value = state.mcVolMode;
        if (ASSETS[state.symbol]) renderForecastPanel(ASSETS[state.symbol]);
      });
    }

    const syncForecastOverlay = (kind, on) => {
      state[kind].showForecast = on;
      document.querySelectorAll(`[data-chart="${kind}"][data-ind="forecast"]`).forEach((b) => {
        b.classList.toggle('active', on);
      });
      syncForecastOverlaysToCharts();
    };
    const sbDFc = document.getElementById('sbDailyForecastChk');
    if (sbDFc) sbDFc.addEventListener('change', () => syncForecastOverlay('daily', sbDFc.checked));
    const sbWFc = document.getElementById('sbWeeklyForecastChk');
    if (sbWFc) sbWFc.addEventListener('change', () => syncForecastOverlay('weekly', sbWFc.checked));

    setSidebarState(false, 'watchlist');
    bindShutdownControls();
  }

  let healthRenderTimer = null;

  function bindShutdownControls() {
    const openBtn = document.getElementById('btnShutdownService');
    const modal = document.getElementById('shutdownModal');
    const closeBtn = document.getElementById('btnShutdownClose');
    const cancelBtn = document.getElementById('btnShutdownCancel');
    const confirmBtn = document.getElementById('btnShutdownConfirm');
    const confirmChk = document.getElementById('shutdownConfirmCheck');
    const statusEl = document.getElementById('shutdownModalStatus');
    const bodyEl = document.getElementById('shutdownModalBody');
    const footEl = document.getElementById('shutdownModalFoot');
    const titleEl = document.getElementById('shutdownModalTitle');
    if (!openBtn || !modal || !confirmBtn || !confirmChk) return;

    let shuttingDown = false;
    let shutDownDone = false;

    const resetModal = () => {
      confirmChk.checked = false;
      confirmChk.disabled = false;
      confirmBtn.disabled = true;
      if (cancelBtn) cancelBtn.disabled = false;
      if (closeBtn) closeBtn.disabled = false;
      if (statusEl) {
        statusEl.hidden = true;
        statusEl.textContent = '';
        statusEl.classList.remove('error', 'done');
      }
    };

    const closeModal = () => {
      if (shuttingDown || shutDownDone) return;
      modal.hidden = true;
    };

    const openModal = () => {
      if (shutDownDone) return;
      resetModal();
      modal.hidden = false;
      if (cancelBtn) cancelBtn.focus();
    };

    openBtn.addEventListener('click', openModal);
    if (closeBtn) closeBtn.addEventListener('click', closeModal);
    if (cancelBtn) cancelBtn.addEventListener('click', closeModal);

    modal.addEventListener('click', (e) => {
      if (e.target === modal) closeModal();
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !modal.hidden) {
        closeModal();
      }
    });

    confirmChk.addEventListener('change', () => {
      if (!shuttingDown && !shutDownDone) {
        confirmBtn.disabled = !confirmChk.checked;
      }
    });

    confirmBtn.addEventListener('click', async () => {
      if (!confirmChk.checked || shuttingDown || shutDownDone) return;
      shuttingDown = true;
      confirmBtn.disabled = true;
      confirmChk.disabled = true;
      if (cancelBtn) cancelBtn.disabled = true;
      if (closeBtn) closeBtn.disabled = true;

      if (statusEl) {
        statusEl.hidden = false;
        statusEl.classList.remove('error', 'done');
        statusEl.textContent = t('shutdown.stoppingStatus', null, '正在停止主伺服器與 QuantGlass 模型服務...');
      }

      if (typeof closeAllForecastStreams === 'function') closeAllForecastStreams();
      if (qgHealthPollTimer) {
        clearInterval(qgHealthPollTimer);
        qgHealthPollTimer = null;
      }
      if (healthRenderTimer) {
        clearInterval(healthRenderTimer);
        healthRenderTimer = null;
      }

      const markCompleted = () => {
        shuttingDown = false;
        shutDownDone = true;
        if (titleEl) titleEl.textContent = t('shutdown.doneTitle', null, '服務已完全關閉');
        if (closeBtn) closeBtn.hidden = true;
        if (footEl) footEl.hidden = true;
        if (bodyEl) {
          bodyEl.innerHTML =
            `<p class="shutdown-modal-desc">${escapeHtml(t('shutdown.doneDesc', null, '所有背景服務（終端主伺服器與 QuantGlass 模型引擎）已停止。'))}</p>` +
            `<div class="shutdown-modal-status mono done">${escapeHtml(t('shutdown.doneHint', null, '可關閉此分頁；下次欲使用時請執行 start_platform.bat 一鍵開啟。'))}</div>`;
        }
      };

      try {
        const res = await fetch('/api/shutdown', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirm: true }),
        });
        if (!res.ok) {
          let errMsg = `HTTP ${res.status}`;
          try {
            const data = await res.json();
            if (data && data.error) errMsg = data.error;
          } catch (_) {}
          throw new Error(errMsg);
        }
        markCompleted();
      } catch (err) {
        // Server exiting immediately can drop the connection cleanly; verify if it's an explicit API error vs network drop
        if (err && err.message && err.message.startsWith('HTTP ')) {
          shuttingDown = false;
          confirmChk.disabled = false;
          confirmBtn.disabled = !confirmChk.checked;
          if (cancelBtn) cancelBtn.disabled = false;
          if (closeBtn) closeBtn.disabled = false;
          if (statusEl) {
            statusEl.hidden = false;
            statusEl.classList.add('error');
            statusEl.textContent = t('shutdown.failStatus', { msg: err.message }, `關閉失敗：${err.message}`);
          }
          return;
        }
        markCompleted();
      }
    });
  }

  function bindControls() {
    bindSymbolSearch();
    bindChartParamInputs();
    bindSidebarControls();

    buildToolRail(document.getElementById('dailyToolRail'), dailyChart);
    buildToolRail(document.getElementById('weeklyToolRail'), weeklyChart);

    document.getElementById('themeSwitcher').addEventListener('click', (e) => {
      const btn = e.target.closest('.t-btn');
      if (!btn) return;
      state.theme = btn.dataset.themeVal;
      localStorage.setItem('qt_theme', state.theme);
      requestAnimationFrame(refreshAllThemesAndCharts);
    });

    document.getElementById('kdirSwitcher').addEventListener('click', (e) => {
      const btn = e.target.closest('.t-btn');
      if (!btn) return;
      state.kdir = btn.dataset.kdirVal;
      localStorage.setItem('qt_kdir', state.kdir);
      requestAnimationFrame(refreshAllThemesAndCharts);
    });

    document.getElementById('kfillSwitcher').addEventListener('click', (e) => {
      const btn = e.target.closest('.t-btn');
      if (!btn) return;
      state.kfill = btn.dataset.kfillVal;
      localStorage.setItem('qt_kfill', state.kfill);
      requestAnimationFrame(refreshAllThemesAndCharts);
    });

    const crosshairSyncSwitcher = document.getElementById('crosshairSyncSwitcher');
    if (crosshairSyncSwitcher) {
      crosshairSyncSwitcher.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-sync-axis]');
        if (!btn) return;
        const axis = btn.dataset.syncAxis;
        if (axis !== 'vertical' && axis !== 'horizontal') return;
        const next = !state.crosshairSync[axis];
        state.crosshairSync[axis] = next;
        localStorage.setItem(axis === 'vertical' ? 'qt_sync_crosshair_v' : 'qt_sync_crosshair_h', next ? '1' : '0');
        syncCrosshairButtonsFromState();
        dailyChart.clearSyncedCrosshair();
        weeklyChart.clearSyncedCrosshair();
      });
    }

    // Crosshair-sync sidebar icon → popover toggle
    const btnCrosshairSync = document.getElementById('btnCrosshairSync');
    const crosshairSyncPopover = document.getElementById('crosshairSyncPopover');
    if (btnCrosshairSync && crosshairSyncPopover) {
      const setCrosshairPopoverOpen = (open) => {
        crosshairSyncPopover.hidden = !open;
        btnCrosshairSync.setAttribute('aria-expanded', open ? 'true' : 'false');
        btnCrosshairSync.classList.toggle('is-open', Boolean(open));
      };
      btnCrosshairSync.addEventListener('click', (e) => {
        e.stopPropagation();
        setCrosshairPopoverOpen(crosshairSyncPopover.hidden);
      });
      document.addEventListener('click', (e) => {
        const target = e.target && typeof e.target.closest === 'function' ? e.target : null;
        if (!crosshairSyncPopover.hidden && target &&
            !crosshairSyncPopover.contains(target) && !btnCrosshairSync.contains(target)) {
          setCrosshairPopoverOpen(false);
        }
      });
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !crosshairSyncPopover.hidden) {
          setCrosshairPopoverOpen(false);
          if (typeof btnCrosshairSync.focus === 'function') btnCrosshairSync.focus();
        }
      });
    }

    // Secondary timeframe switch (週k / 月k)
    const tfSwitch = document.getElementById('secondaryTfSwitch');
    if (tfSwitch) {
      tfSwitch.addEventListener('click', (e) => {
        const btn = e.target.closest('.tf-btn');
        if (!btn) return;
        const tf = btn.dataset.tf;
        if (!tf || tf === state.secondaryTf) return;
        state.secondaryTf = tf;
        tfSwitch.querySelectorAll('.tf-btn').forEach((b) => b.classList.toggle('active', b === btn));
        updateSecondaryRangeBtns();
        dailyChart.clearSyncedCrosshair();
        weeklyChart.clearSyncedCrosshair();
        const asset = ASSETS[state.symbol];
        if (asset) renderWeeklyChart(asset, false);
      });
    }

    // Indicator chips
    document.querySelectorAll('[data-ind]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const chartKind = btn.dataset.chart;
        const ind = btn.dataset.ind;
        btn.classList.toggle('active');
        const on = btn.classList.contains('active');
        const cfg = state[chartKind];
        const asset = ASSETS[state.symbol];

        if (ind === 'ma') cfg.showMA = on;
        if (ind === 'vma') cfg.showVMA = on;
        if (ind === 'bb') cfg.showBB = on;
        if (ind === 'vwap') cfg.showVWAP = on;
        if (ind === 'macd') cfg.showMACD = on;
        if (ind === 'rsi') cfg.showRSI = on;
        if (ind === 'liq') cfg.showLIQ = on;
        if (ind === 'sr') cfg.showSR = on;
        if (ind === 'smv') cfg.showSMV = on;
        if (ind === 'pe') cfg.showPE = on;
        if (ind === 'pb') cfg.showPB = on;
        if (ind === 'margin') {
          cfg.showMargin = on;
          if (on && asset && !marginCache.has(asset.symbol)) {
            loadMarginBalance(asset);
          }
        }
        if (ind === 'orders') {
          cfg.showOrders = on;
          syncFibOrderLines(asset, activeFibData);
          return;
        }
        if (ind === 'forecast') {
          cfg.showForecast = on;
          syncForecastOverlaysToCharts();
          renderSidebarModelsPanel();
          return;
        }

        if (!asset) return;
        if (chartKind === 'daily') {
          renderDailyChart(asset, true);
          syncFibOrderLines(asset, activeFibData);
        } else {
          renderWeeklyChart(asset, true);
        }
      });
    });

    // Parameter drawer toggle
    document.querySelectorAll('[data-param-toggle]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.paramToggle;
        btn.classList.toggle('active');
        const bar = document.getElementById(kind === 'daily' ? 'dailyParamBar' : 'weeklyParamBar');
        bar.hidden = !bar.hidden;
        requestAnimationFrame(() => {
          dailyChart.resize();
          weeklyChart.resize();
        });
      });
    });

    // Screenshot button
    document.querySelectorAll('[data-shot]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.shot;
        const c = kind === 'daily' ? dailyChart : weeklyChart;
        c.takeScreenshot(`${state.symbol}_${kind}.png`);
      });
    });

    // Expand / Restore panel
    document.querySelectorAll('[data-expand]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.expand;
        const grid = document.getElementById('workstationGrid');
        if (state.expandedChart === kind) {
          state.expandedChart = null;
          grid.classList.remove('expand-daily', 'expand-weekly');
          btn.classList.remove('active');
        } else {
          state.expandedChart = kind;
          grid.classList.remove('expand-daily', 'expand-weekly');
          grid.classList.add(kind === 'daily' ? 'expand-daily' : 'expand-weekly');
          document.querySelectorAll('[data-expand]').forEach((b) => b.classList.toggle('active', b === btn));
        }
        requestAnimationFrame(() => {
          dailyChart.resize();
          weeklyChart.resize();
        });
      });
    });

    // Bottom bar ranges, Grid toggle, and %, log, auto scales
    document.querySelectorAll('.tv-bottom-bar').forEach((bar) => {
      const kind = bar.dataset.chart;
      const chartObj = kind === 'daily' ? dailyChart : weeklyChart;

      const rangesWrap = bar.querySelector('.tv-ranges');
      if (rangesWrap) {
        rangesWrap.addEventListener('click', (e) => {
          const btn = e.target.closest('[data-range]');
          if (!btn) return;
          rangesWrap.querySelectorAll('[data-range]').forEach((b) => b.classList.remove('active'));
          btn.classList.add('active');
          chartObj.setVisibleBars(parseInt(btn.dataset.range, 10));
        });
      }

      bar.querySelector('[data-grid="toggle"]').addEventListener('click', (e) => {
        const btn = e.currentTarget;
        btn.classList.toggle('active');
        chartObj.setGridVisible(btn.classList.contains('active'));
      });

      const pctBtn = bar.querySelector('[data-scale="pct"]');
      const logBtn = bar.querySelector('[data-scale="log"]');
      const autoBtn = bar.querySelector('[data-scale="auto"]');

      pctBtn.addEventListener('click', () => {
        const next = !pctBtn.classList.contains('active');
        pctBtn.classList.toggle('active', next);
        if (next) logBtn.classList.remove('active');
        chartObj.setScaleMode(next ? 'pct' : 'normal');
      });

      logBtn.addEventListener('click', () => {
        const next = !logBtn.classList.contains('active');
        logBtn.classList.toggle('active', next);
        if (next) pctBtn.classList.remove('active');
        chartObj.setScaleMode(next ? 'log' : 'normal');
      });

      autoBtn.addEventListener('click', () => {
        const next = !autoBtn.classList.contains('active');
        autoBtn.classList.toggle('active', next);
        chartObj.setAutoScale(next);
      });
    });

    // Desc sample size & copy button
    document.getElementById('descSampleSelect').addEventListener('change', (e) => {
      state.descSample = parseInt(e.target.value, 10) || 120;
      const asset = ASSETS[state.symbol];
      if (asset) renderPriceDesc(asset);
    });

    const copyDescBtn = document.getElementById('btnCopyPriceDesc');
    if (copyDescBtn) {
      copyDescBtn.addEventListener('click', async () => {
        const narr = document.getElementById('priceDescNarrative');
        const text = narr ? narr.innerText.trim() : '';
        if (!text) return;
        try {
          await navigator.clipboard.writeText(text);
          copyDescBtn.textContent = t('common.copied', null, '已複製');
          setTimeout(() => { copyDescBtn.textContent = t('common.copy', null, '複製'); }, 1500);
        } catch (_) {}
      });
    }

    // Fibonacci reference entry price controls
    const fibTargetEl = document.getElementById('fibTargetInput');
    const fibBaseEl = document.getElementById('fibBaseInput');
    const fibCalcBtn = document.getElementById('btnFibCalc');
    const fibResetBtn = document.getElementById('btnFibReset');

    const parsePosInput = (el) => {
      if (!el) return null;
      const raw = el.value.trim();
      if (!raw) return null;
      const v = parseFloat(raw);
      return Number.isFinite(v) && v > 0 ? v : null;
    };

    const applyFibInputsAndCalc = () => {
      const asset = ASSETS[state.symbol];
      if (!asset) return;
      const targetPrice = parsePosInput(fibTargetEl);
      const basePrice = parsePosInput(fibBaseEl);
      if (targetPrice === null && fibTargetEl && fibTargetEl.value.trim()) fibTargetEl.value = '';
      if (basePrice === null && fibBaseEl && fibBaseEl.value.trim()) fibBaseEl.value = '';
      if (targetPrice !== null || basePrice !== null) {
        fibOverrides.set(asset.symbol, { targetPrice, basePrice });
      } else {
        fibOverrides.delete(asset.symbol);
      }
      loadFibEntry(asset, { force: true, targetPrice, basePrice });
    };

    if (fibCalcBtn) {
      fibCalcBtn.addEventListener('click', applyFibInputsAndCalc);
    }

    [fibTargetEl, fibBaseEl].forEach((el) => {
      if (!el) return;
      el.addEventListener('input', () => {
        syncFibInputAutoState(activeFibData);
      });
      el.addEventListener('keydown', (e) => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter') applyFibInputsAndCalc();
      });
    });

    if (fibResetBtn) {
      fibResetBtn.addEventListener('click', () => {
        const asset = ASSETS[state.symbol];
        if (!asset) return;
        fibOverrides.delete(asset.symbol);
        if (fibTargetEl) fibTargetEl.value = '';
        if (fibBaseEl) fibBaseEl.value = '';
        loadFibEntry(asset, { force: true, targetPrice: null, basePrice: null, forceInputs: true });
      });
    }

    // Forecast parameters & QuantGlass controls
    const statusPill = document.getElementById('qgStatusPill');
    if (statusPill) {
      statusPill.addEventListener('click', () => {
        if (!state.forecast.qgOnline && !state.forecast.qgStarting) {
          handleStartQuantGlass();
        }
      });
    }

    const runBtn = document.getElementById('btnRunForecast');
    if (runBtn) {
      runBtn.addEventListener('click', async () => {
        const asset = ASSETS[state.symbol];
        if (!asset) return;
        if (state.forecast.isStreaming) {
          closeAllForecastStreams();
          renderForecastPanel(asset);
          return;
        }
        state.forecast.useMcFallback = false;
        const enabledIds = Array.from(state.forecast.enabledModels);
        if (!enabledIds.length) {
          renderForecastPanel(asset);
          return;
        }
        if (!state.forecast.qgOnline) {
          const online = await probeQuantGlassHealth(false);
          if (!online) {
            handleStartQuantGlass();
            return;
          }
        }
        launchForecastStream(asset, enabledIds, false);
      });
    }

    const mcToggleBtn = document.getElementById('btnForecastMcToggle');
    if (mcToggleBtn) {
      mcToggleBtn.addEventListener('click', () => {
        const asset = ASSETS[state.symbol];
        state.forecast.useMcFallback = !state.forecast.useMcFallback;
        if (state.forecast.useMcFallback) {
          closeAllForecastStreams();
          if (asset) renderForecastPanel(asset);
        } else if (asset) {
          maybeAutoStreamForecast(asset);
        }
      });
    }

    const fibOnChartBtn = document.getElementById('btnFibOnChart');
    if (fibOnChartBtn) {
      fibOnChartBtn.addEventListener('click', () => {
        const nextOn = !(state.daily.showOrders || state.weekly.showOrders);
        state.daily.showOrders = nextOn;
        state.weekly.showOrders = nextOn;
        document.querySelectorAll('[data-ind="orders"]').forEach((b) => {
          b.classList.toggle('active', nextOn);
        });
        fibOnChartBtn.classList.toggle('active', nextOn);
        syncFibOrderLines(ASSETS[state.symbol], activeFibData);
      });
    }

    const fcOnChartBtn = document.getElementById('btnForecastOnChart');
    if (fcOnChartBtn) {
      fcOnChartBtn.addEventListener('click', () => {
        const nextOn = !(state.daily.showForecast || state.weekly.showForecast);
        state.daily.showForecast = nextOn;
        state.weekly.showForecast = nextOn;
        document.querySelectorAll('[data-ind="forecast"]').forEach((b) => {
          b.classList.toggle('active', nextOn);
        });
        syncForecastOverlaysToCharts();
      });
    }

    document.getElementById('mcHorizonSelect').addEventListener('change', (e) => {
      state.mcHorizon = parseInt(e.target.value, 10) || 30;
      closeAllForecastStreams();
      const asset = ASSETS[state.symbol];
      if (asset) {
        renderForecastPanel(asset);
        maybeAutoStreamForecast(asset);
      }
    });

    document.getElementById('mcPathsSelect').addEventListener('change', (e) => {
      state.mcPaths = parseInt(e.target.value, 10) || 500;
      renderForecastPanel(ASSETS[state.symbol]);
    });

    document.getElementById('mcVolModeSelect').addEventListener('change', (e) => {
      state.mcVolMode = e.target.value;
      renderForecastPanel(ASSETS[state.symbol]);
    });

    // One-click page state Save / Export / Import
    const saveStateBtn = document.getElementById('btnSaveState');
    if (saveStateBtn) {
      saveStateBtn.addEventListener('click', () => {
        saveCurrentPageState();
      });
    }

    const exportStateBtn = document.getElementById('btnExportState');
    if (exportStateBtn) {
      exportStateBtn.addEventListener('click', () => {
        const snap = collectPageState();
        const blob = new Blob([JSON.stringify(snap, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');
        a.href = url;
        a.download = `terminal_state_${state.symbol}_${stamp}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      });
    }

    const importStateBtn = document.getElementById('btnImportState');
    const stateFileInput = document.getElementById('stateFileInput');
    if (importStateBtn && stateFileInput) {
      importStateBtn.addEventListener('click', () => {
        stateFileInput.value = '';
        stateFileInput.click();
      });
      stateFileInput.addEventListener('change', async () => {
        const file = stateFileInput.files && stateFileInput.files[0];
        if (!file) return;
        try {
          const text = await file.text();
          const snap = JSON.parse(text);
          if (applySavedSnapshot(snap, { triggerSymbolLoad: Boolean(snap.symbol), restoreSymbol: true })) {
            await saveCurrentPageState();
            flashSaveFeedback(t('topbar.loadedToast', null, '已載入 ✓'));
          }
        } catch (_) {}
      });
    }

    // Terminal Live Pulse Mode (Bloomberg-grade domain-accurate cadence engine)
    const BOSS_FLASH_CLASSES = [
      'boss-tick-up', 'boss-tick-down',
      'boss-price-up', 'boss-price-down',
      'boss-cell-hit-up', 'boss-cell-hit-down',
      'boss-row-refresh', 'boss-ts-tick',
      'boss-led-ack',
      'boss-head-hairline-up', 'boss-head-hairline-down', 'boss-head-hairline-accent'
    ];
    const SYMBOL_CADENCE_MS = {
      TXF: [1800, 4000],
      NVDA: [2200, 4800],
      '2330.TW': [3000, 6500],
      SPX: [3800, 7500],
      SOX: [3800, 7500],
      'USD/TWD': [4500, 9500],
      US10Y: [7500, 15000]
    };
    const bossTimers = new Set();
    const bossWalkTicks = new Map(); // sym -> bounded integer offset in [-2, +2]
    let bossSpreadWalk = 0; // bounded offset in [-2, +2] (0.1 bp steps)
    let bossActiveTickCount = 0;
    let bossNextDerivedAt = 3;
    let bossFxTickCount = 0;
    let bossNextFxSyncAt = 2;
    let bossLastStripTickAt = 0;
    let bossConcurrentFlashes = 0;

    function bossSchedule(fn, delayMs) {
      const id = setTimeout(() => {
        bossTimers.delete(id);
        if (state.bossMode) fn();
      }, delayMs);
      bossTimers.add(id);
      return id;
    }

    function randBetween(min, max) {
      return Math.floor(min + Math.random() * (max - min + 1));
    }

    function organicDelay(minMs, maxMs, lullChance = 0.1) {
      let delay = minMs + (maxMs - minMs) * Math.pow(Math.random(), 0.72);
      if (Math.random() < lullChance) {
        delay += randBetween(1500, 3800);
      }
      return Math.round(delay);
    }

    function pickRandom(list) {
      return list && list.length ? list[Math.floor(Math.random() * list.length)] : null;
    }

    function findTickerCell(sym) {
      if (!sym) return null;
      const cells = document.querySelectorAll('#tickerStrip .ticker-cell');
      for (let i = 0; i < cells.length; i++) {
        if (cells[i].dataset.sym === sym) return cells[i];
      }
      return null;
    }

    function saveRealText(el) {
      if (!el || el.dataset.realText !== undefined) return true;
      const txt = (el.textContent || '').trim();
      if (!txt || txt === '…' || txt === '--') return false;
      el.dataset.realText = txt;
      return true;
    }

    function triggerBossFlash(el, className, durationMs, countConcurrency = false) {
      if (!el || !state.bossMode) return;
      el.classList.remove(...BOSS_FLASH_CLASSES);
      void el.offsetWidth;
      el.classList.add(className);
      if (countConcurrency) bossConcurrentFlashes++;
      bossSchedule(() => {
        el.classList.remove(className);
        if (countConcurrency) bossConcurrentFlashes = Math.max(0, bossConcurrentFlashes - 1);
      }, durationMs);
    }

    function stepBoundedWalk(sym, asset) {
      if (!asset || !asset.stats || !Number.isFinite(asset.stats.spot)) return null;
      const cur = bossWalkTicks.get(sym) || 0;
      let step;
      if (cur >= 2) {
        step = -1;
      } else if (cur <= -2) {
        step = 1;
      } else if (cur > 0) {
        step = Math.random() < 0.65 ? -1 : 1;
      } else if (cur < 0) {
        step = Math.random() < 0.65 ? 1 : -1;
      } else {
        step = Math.random() < 0.5 ? 1 : -1;
      }
      const next = cur + step;
      bossWalkTicks.set(sym, next);
      const tick = asset.tick && asset.tick > 0
        ? asset.tick
        : Math.max(asset.stats.spot * 0.0005, 0.01);
      const price = Math.max(tick, asset.stats.spot + next * tick);
      const formatted = formatPrice(price, asset.decimals, asset.tick);
      const prevClose = Number.isFinite(asset.chg) ? asset.stats.spot - asset.chg : null;
      const chgPct = prevClose && prevClose > 0
        ? ((price - prevClose) / prevClose) * 100
        : asset.chgPct;
      return { price, formatted, chgPct, isUp: step > 0 };
    }

    function updateTimestampTick(el, setNow = false) {
      if (!el || !state.bossMode) return;
      if (setNow) el.textContent = nowHMS();
      triggerBossFlash(el, 'boss-ts-tick', 500, false);
    }

    function triggerDerivedCascade() {
      if (!state.bossMode) return;
      const descPane = document.getElementById('panePriceDesc');
      if (descPane && descPane.offsetParent !== null) {
        const spotCells = Array.from(
          descPane.querySelectorAll('[data-spot-sensitive="1"]')
        ).filter((el) => el.offsetParent !== null);
        if (spotCells.length) {
          const first = pickRandom(spotCells);
          if (first) triggerBossFlash(first, 'boss-row-refresh', 1050, false);
          if (spotCells.length > 1) {
            const others = spotCells.filter((el) => el !== first);
            const second = pickRandom(others);
            if (second) {
              bossSchedule(() => {
                triggerBossFlash(second, 'boss-row-refresh', 1050, false);
              }, 120);
            }
          }
          triggerBossFlash(descPane, 'boss-head-hairline-accent', 920, false);
          bossSchedule(() => triggerBossFlash(descPane, 'boss-led-ack', 750, false), 40);
        }
      }
      const entryPane = document.getElementById('paneEntry');
      const fibDistEl = document.getElementById('fibDistSpot');
      if (entryPane && entryPane.offsetParent !== null && fibDistEl && fibDistEl.textContent.trim()) {
        triggerBossFlash(fibDistEl, 'boss-row-refresh', 1050, false);
        triggerBossFlash(entryPane, 'boss-head-hairline-accent', 920, false);
      }
    }

    function runActiveQuoteClock() {
      if (!state.bossMode) return;
      const sym = state.symbol;
      const asset = ASSETS[sym];
      const bar = document.getElementById('activeQuoteBar');
      const priceEl = bar ? bar.querySelector('b') : null;
      const pctEl = bar ? bar.querySelector('span.up, span.down') : null;

      if (asset && priceEl && saveRealText(priceEl)) {
        const tickData = stepBoundedWalk(sym, asset);
        if (tickData) {
          const { formatted, chgPct, isUp } = tickData;
          const b1Cls = isUp ? 'boss-tick-up' : 'boss-tick-down';
          const b2Cls = isUp ? 'boss-price-up' : 'boss-price-down';
          const cellCls = isUp ? 'boss-cell-hit-up' : 'boss-cell-hit-down';

          // 1. Primary active quote bar (Tier B1)
          priceEl.textContent = formatted;
          triggerBossFlash(priceEl, b1Cls, 780, false);
          if (pctEl && saveRealText(pctEl) && Number.isFinite(chgPct)) {
            const sign = chgPct >= 0 ? '+' : '';
            pctEl.textContent = `${sign}${chgPct.toFixed(2)}%`;
            pctEl.classList.toggle('up', chgPct >= 0);
            pctEl.classList.toggle('down', chgPct < 0);
            triggerBossFlash(pctEl, b1Cls, 780, false);
          }

          // 2. Synced cascade -> matching cross-asset ticker strip cell (Tier B2)
          const stripCell = findTickerCell(sym);
          const stripPriceEl = stripCell ? stripCell.querySelector('.tk-price') : null;
          if (stripPriceEl && saveRealText(stripPriceEl)) {
            stripPriceEl.textContent = formatted;
            triggerBossFlash(stripPriceEl, b2Cls, 820, false);
            triggerBossFlash(stripCell, cellCls, 820, false);
            updateTimestampTick(document.getElementById('tsCrossAsset'), true);
          }

          // If active symbol is USD/TWD, also drive #fxVal sync from master clock
          if (sym === 'USD/TWD') {
            bossFxTickCount++;
            if (bossFxTickCount >= bossNextFxSyncAt) {
              bossFxTickCount = 0;
              bossNextFxSyncAt = randBetween(2, 3);
              syncFxSubValue(tickData.price, isUp);
            }
          }

          // 3. Synced cascade -> Daily K OHLCV (C, %, occasionally V only; skip when hovering)
          if (!state.dailyHovering) {
            const dailyC = document.querySelector('#dailyOhlcv [data-ohlcv="c"]');
            const dailyChg = document.querySelector('#dailyOhlcv [data-ohlcv="chg"]');
            const dailyV = document.querySelector('#dailyOhlcv [data-ohlcv="v"]');
            if (dailyC && saveRealText(dailyC)) {
              dailyC.textContent = formatted;
              triggerBossFlash(dailyC, b1Cls, 780, false);
            }
            if (dailyChg && saveRealText(dailyChg) && Number.isFinite(chgPct)) {
              const sign = chgPct >= 0 ? '+' : '';
              dailyChg.textContent = `${sign}${chgPct.toFixed(2)}%`;
              dailyChg.classList.toggle('up', chgPct >= 0);
              dailyChg.classList.toggle('down', chgPct < 0);
              triggerBossFlash(dailyChg, b2Cls, 820, false);
            }
            if (dailyV && Math.random() < 0.35) {
              triggerBossFlash(dailyV, b2Cls, 820, false);
            }
            const dailyPane = document.getElementById('paneDailyK');
            if (dailyPane) {
              triggerBossFlash(
                dailyPane,
                isUp ? 'boss-head-hairline-up' : 'boss-head-hairline-down',
                880,
                false
              );
            }
          }

          // 4. Throttled derived cascade (every 3rd-4th active quote tick, ~8-15s)
          bossActiveTickCount++;
          if (bossActiveTickCount >= bossNextDerivedAt) {
            bossActiveTickCount = 0;
            bossNextDerivedAt = randBetween(3, 4);
            triggerDerivedCascade();
          }
        }
      }

      // Master clock cadence: slower for rates (US10Y), Poisson-clustered 1.4-3.8s otherwise
      const isRates = sym === 'US10Y';
      let nextDelay;
      if (isRates) {
        nextDelay = organicDelay(5000, 9500, 0.1);
      } else if (Math.random() < 0.15) {
        nextDelay = randBetween(900, 1400); // short institutional order-flow burst
      } else {
        nextDelay = organicDelay(1400, 3800, 0.1);
      }
      bossSchedule(runActiveQuoteClock, nextDelay);
    }

    function syncFxSubValue(price, isUp) {
      const fxEl = document.getElementById('fxVal');
      const spreadPane = document.querySelector('.pane-spread');
      if (!fxEl || !saveRealText(fxEl)) return;
      fxEl.textContent = Number(price).toFixed(3);
      triggerBossFlash(fxEl, isUp ? 'boss-tick-up' : 'boss-tick-down', 780, false);
      if (spreadPane) {
        triggerBossFlash(spreadPane, isUp ? 'boss-head-hairline-up' : 'boss-head-hairline-down', 880, false);
      }
      updateTimestampTick(document.getElementById('tsSpread'), false);
    }

    function runSymbolStripLoop(sym) {
      if (!state.bossMode) return;
      const [minMs, maxMs] = SYMBOL_CADENCE_MS[sym] || [3500, 7500];

      // Active symbol is owned by Master Active Quote Clock; never run a conflicting timer
      if (sym === state.symbol) {
        bossSchedule(() => runSymbolStripLoop(sym), organicDelay(minMs, maxMs, 0.08));
        return;
      }

      // Global concurrency & cooldown guard (<= 3 simultaneous, >= 280ms spacing)
      const now = Date.now();
      if (now - bossLastStripTickAt < 280 || bossConcurrentFlashes >= 3) {
        bossSchedule(() => runSymbolStripLoop(sym), randBetween(320, 620));
        return;
      }

      const cell = findTickerCell(sym);
      const priceEl = cell ? cell.querySelector('.tk-price') : null;
      const asset = ASSETS[sym];
      if (priceEl && asset && saveRealText(priceEl)) {
        const tickData = stepBoundedWalk(sym, asset);
        if (tickData) {
          bossLastStripTickAt = now;
          priceEl.textContent = tickData.formatted;
          triggerBossFlash(
            priceEl,
            tickData.isUp ? 'boss-price-up' : 'boss-price-down',
            820,
            true
          );
          triggerBossFlash(
            cell,
            tickData.isUp ? 'boss-cell-hit-up' : 'boss-cell-hit-down',
            820,
            false
          );
          updateTimestampTick(document.getElementById('tsCrossAsset'), true);

          // Split macro pane: sync #fxVal every 2nd-3rd USD/TWD strip tick (10-20s)
          if (sym === 'USD/TWD') {
            bossFxTickCount++;
            if (bossFxTickCount >= bossNextFxSyncAt) {
              bossFxTickCount = 0;
              bossNextFxSyncAt = randBetween(2, 3);
              syncFxSubValue(tickData.price, tickData.isUp);
            }
          }
        }
      }

      bossSchedule(() => runSymbolStripLoop(sym), organicDelay(minMs, maxMs, 0.08));
    }

    function runSpreadSubValueLoop() {
      if (!state.bossMode) return;
      const spEl = document.getElementById('spreadVal');
      const spreadPane = document.querySelector('.pane-spread');
      const baseBps = state.macroData && state.macroData.spread10y2y && Number.isFinite(Number(state.macroData.spread10y2y.valueBps))
        ? Number(state.macroData.spread10y2y.valueBps)
        : null;

      if (spEl && baseBps !== null && saveRealText(spEl)) {
        let step;
        if (bossSpreadWalk >= 2) step = -1;
        else if (bossSpreadWalk <= -2) step = 1;
        else step = Math.random() < 0.5 ? 1 : -1;
        bossSpreadWalk += step;
        const bps = baseBps + bossSpreadWalk * 0.1;
        spEl.textContent = `${bps >= 0 ? '+' : ''}${bps.toFixed(1)} bp`;
        triggerBossFlash(spEl, step > 0 ? 'boss-tick-up' : 'boss-tick-down', 780, false);
        if (spreadPane) {
          triggerBossFlash(spreadPane, step > 0 ? 'boss-head-hairline-up' : 'boss-head-hairline-down', 880, false);
        }
        updateTimestampTick(document.getElementById('tsSpread'), false);
      }

      bossSchedule(runSpreadSubValueLoop, organicDelay(15000, 30000, 0.06));
    }

    resetBossTransientState = function () {
      bossWalkTicks.clear();
      bossSpreadWalk = 0;
      bossActiveTickCount = 0;
      bossNextDerivedAt = randBetween(3, 4);
      bossFxTickCount = 0;
      bossNextFxSyncAt = randBetween(2, 3);
      bossLastStripTickAt = 0;
      bossConcurrentFlashes = 0;
      document.querySelectorAll(BOSS_FLASH_CLASSES.map((c) => `.${c}`).join(',')).forEach((el) => {
        el.classList.remove(...BOSS_FLASH_CLASSES);
      });
      document.querySelectorAll('[data-real-text]').forEach((el) => {
        el.textContent = el.dataset.realText;
        delete el.dataset.realText;
      });
    }

    function setBossMode(enabled) {
      state.bossMode = Boolean(enabled);
      const btn = document.getElementById('btnBossMode');
      if (btn) {
        btn.classList.toggle('active', state.bossMode);
        btn.setAttribute('aria-pressed', state.bossMode ? 'true' : 'false');
      }
      bossTimers.forEach((id) => clearTimeout(id));
      bossTimers.clear();
      resetBossTransientState();

      if (state.bossMode) {
        document.documentElement.dataset.bossMode = 'on';
        // Crisp opening desk ripple so toggle-on feels unmistakably alive right away
        bossSchedule(runActiveQuoteClock, 80);
        ASSET_CONFIGS.forEach((cfg, idx) => {
          const stagger = idx === 0 ? 220 : idx === 1 ? 460 : 700 + idx * 450 + randBetween(0, 350);
          bossSchedule(() => runSymbolStripLoop(cfg.symbol), stagger);
        });
        // Treasury spread bps tick (15-30s)
        bossSchedule(runSpreadSubValueLoop, randBetween(8000, 16000));
      } else {
        delete document.documentElement.dataset.bossMode;
        const asset = ASSETS[state.symbol];
        if (asset) {
          renderTickerStrip();
          renderActiveQuoteBar(asset);
          renderTimestamps(asset);
          renderMacroWidgets();
          updateOhlcv('daily', null, asset);
        }
      }
    }

    const bossModeBtn = document.getElementById('btnBossMode');
    if (bossModeBtn) {
      bossModeBtn.addEventListener('click', () => {
        setBossMode(!state.bossMode);
      });
    }

    const navHealthWrap = document.getElementById('navHealthWrap');
    const navHealthPill = document.getElementById('navHealthPill');
    const navHealthPopover = document.getElementById('navHealthPopover');
    if (navHealthPill && navHealthPopover) {
      navHealthPill.addEventListener('click', (e) => {
        e.stopPropagation();
        const nextOpen = navHealthPopover.hidden;
        navHealthPopover.hidden = !nextOpen;
        navHealthPill.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
      });

      navHealthPopover.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-nh-action]');
        if (!btn) return;
        const act = btn.dataset.nhAction;
        navHealthPopover.hidden = true;
        navHealthPill.setAttribute('aria-expanded', 'false');
        if (act === 'start-qg') {
          handleStartQuantGlass();
        } else if (act === 'refresh') {
          hydrateCrossAssetsAndMacro();
          if (state.symbol) selectSymbol(state.symbol);
          probeQuantGlassHealth(false);
        }
      });

      document.addEventListener('click', (e) => {
        if (!navHealthPopover.hidden && navHealthWrap && !navHealthWrap.contains(e.target)) {
          navHealthPopover.hidden = true;
          navHealthPill.setAttribute('aria-expanded', 'false');
        }
      });
    }

    // Keyboard shortcuts
    window.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        saveCurrentPageState();
        return;
      }
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
      if (e.key === '/') {
        e.preventDefault();
        document.getElementById('symbolInput').focus();
        return;
      }
      if (e.key === 'Escape') {
        const nhPop = document.getElementById('navHealthPopover');
        const nhPill = document.getElementById('navHealthPill');
        if (nhPop && !nhPop.hidden) {
          nhPop.hidden = true;
          if (nhPill) nhPill.setAttribute('aria-expanded', 'false');
        }
        dailyChart.setTool('crosshair');
        weeklyChart.setTool('crosshair');
        document.querySelectorAll('.tv-tool-rail').forEach((r) => {
          r.querySelectorAll('[data-tool]').forEach((b, i) => b.classList.toggle('active', i === 0));
        });
        return;
      }
      const idx = parseInt(e.key, 10) - 1;
      if (idx >= 0 && idx < ASSET_CONFIGS.length) {
        selectSymbol(ASSET_CONFIGS[idx].symbol);
      }
    });

    const ro = new ResizeObserver(() => {
      requestAnimationFrame(() => {
        dailyChart.resize();
        weeklyChart.resize();
        mcChart.render();
        renderAllMacroCharts();
        renderAllMiniSparklines();
      });
    });
    ro.observe(document.getElementById('workstationGrid'));
  }

  bindControls();

  let localSnap = null;
  try {
    const rawLocal = localStorage.getItem(STORAGE_STATE_KEY);
    if (rawLocal) {
      localSnap = JSON.parse(rawLocal);
      applySavedSnapshot(localSnap, { triggerSymbolLoad: false, restoreSymbol: false });
    }
  } catch (_) {
    localSnap = null;
  }

  async function autoRefreshMarketPrices() {
    if (priceAutoRefreshInFlight) return;
    priceAutoRefreshInFlight = true;
    try {
      const targetSym = state.symbol;
      const tasks = [hydrateCrossAssetsAndMacro()];
      if (Array.isArray(state.watchlist) && state.watchlist.length > 0 && typeof refreshWatchlistQuotes === 'function') {
        tasks.push(refreshWatchlistQuotes());
      }
      if (targetSym) {
        tasks.push(
          fetchLiveChartAsset(targetSym).then((res) => {
            if (!res || !res.ok || res.symbol !== state.symbol) return;
            state.offlineMode = false;
            state.healthMeta.assetFetchedAtMs = Date.now();
            const asset = ASSETS[state.symbol];
            if (!asset) return;
            renderActiveQuoteBar(asset);
            renderTimestamps(asset);
            renderDailyChart(asset, true);
            renderWeeklyChart(asset, true);
            renderPriceDesc(asset);
            renderTickerStrip();
            renderWatchlist();
          })
        );
      }
      if (window.PortfolioWorkspace && typeof window.PortfolioWorkspace.autoRefreshIfNeeded === 'function') {
        window.PortfolioWorkspace.autoRefreshIfNeeded();
      }
      await Promise.allSettled(tasks);
      evaluateAndRenderHealth();
    } finally {
      priceAutoRefreshInFlight = false;
    }
  }

  function refreshAllLocaleUi() {
    syncDocumentSeoMeta();
    if (fgChart && fgChart.opts) fgChart.opts.title = t('macro.cnnFearGreed', null, 'CNN 恐懼貪婪');
    if (hdChart && hdChart.opts) hdChart.opts.title = t('macro.fedHawkDove', null, 'Fed 鷹鴿指數');
    if (tokenChart && tokenChart.opts) tokenChart.opts.title = t('macro.openRouterUsage', null, 'OpenRouter 用量');
    if (global.QuantI18n && typeof global.QuantI18n.applyDom === 'function') {
      global.QuantI18n.applyDom();
    }
    renderMacroWidgets();
    renderTickerStrip();
    renderWatchlist();
    renderSidebarModelsPanel();
    evaluateAndRenderHealth();

    const asset = state.symbol ? ASSETS[state.symbol] : null;
    if (asset) {
      renderActiveQuoteBar(asset);
      renderPriceDesc(asset);
      renderFibEntryView(asset, activeFibData);
      renderForecastPanel(asset);
      syncFibOrderLines(asset, activeFibData);
      updateOhlcv('daily', null, asset);
      updateOhlcv('weekly', null, asset);
    } else {
      renderEmptyWorkspace();
    }
  }

  applyThemeAttrs();
  renderMacroWidgets();
  renderTickerStrip();
  renderEmptyWorkspace();
  if (global.QuantI18n) {
    if (typeof global.QuantI18n.onChange === 'function') {
      global.QuantI18n.onChange(() => {
        refreshAllLocaleUi();
      });
    }
    if (typeof global.QuantI18n.init === 'function') {
      global.QuantI18n.init().then(() => {
        refreshAllLocaleUi();
      }).catch(() => {});
    }
  }
  hydrateCrossAssetsAndMacro();
  loadWatchlist();
  probeQuantGlassHealth(true);
  healthRenderTimer = setInterval(evaluateAndRenderHealth, 30000);
  priceAutoRefreshTimer = setInterval(autoRefreshMarketPrices, PRICE_AUTO_REFRESH_MS);

  if (typeof fetchSavedState === 'function') {
    fetchSavedState().then((res) => {
      if (!res || !res.ok || !res.exists || !res.state) return;
      const srvTime = Date.parse(res.state.savedAt || '') || 0;
      const locTime = localSnap ? (Date.parse(localSnap.savedAt || '') || 0) : 0;
      if (!localSnap || srvTime > locTime) {
        try {
          localStorage.setItem(STORAGE_STATE_KEY, JSON.stringify(res.state));
        } catch (_) {}
        applySavedSnapshot(res.state, { triggerSymbolLoad: false, restoreSymbol: false });
      }
    });
  }
  window.TerminalBridge = {
    openSymbolInTerminal(sym) {
      setActiveView('terminal');
      selectSymbol(sym);
    },
    returnToTerminal() {
      setActiveView('terminal');
    },
  };

  if (window.PortfolioWorkspace && typeof window.PortfolioWorkspace.init === 'function') {
    window.PortfolioWorkspace.init({
      container: document.getElementById('portfolioWorkspace'),
      onReturnToTerminal: () => setActiveView('terminal'),
      onOpenSymbol: (sym) => {
        setActiveView('terminal');
        selectSymbol(sym);
      },
      getWatchlist: () => (Array.isArray(state.watchlist) ? state.watchlist.slice() : []),
      getActiveSymbol: () => state.symbol,
    });
  }
  // WatchlistNews initialization
  if (window.WatchlistNews && typeof window.WatchlistNews.init === 'function') {
    window.WatchlistNews.init({
      drawerEl: document.getElementById('watchlistNewsDrawer'),
      triggerBtn: document.getElementById('btnWatchlistNews'),
      badgeEl: document.getElementById('watchlistNewsBadge'),
      degradedDotEl: document.getElementById('watchlistNewsDegradedDot'),
      sidebarEl: document.getElementById('leftSidebar'),
      onSelectSymbol: (sym) => {
        setActiveView('terminal');
        selectSymbol(sym);
      },
      getWatchlist: () => (Array.isArray(state.watchlist) ? state.watchlist.slice() : []),
      getActiveSymbol: () => state.symbol
    });
    window.WatchlistNews.scheduleBootPreload();
  }
})(window);
