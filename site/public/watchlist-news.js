/**
 * Watchlist News Drawer UI
 * - Pure helpers: filterAndCapNewsItems, formatRelativeTime, sanitizeExternalUrl, escapeHtml
 * - Drawer controller: init, open, close, refresh, scheduleBootPreload, onWatchlistChanged, onActiveSymbolChanged
 * - Vanilla JS IIFE module, zero npm dependencies
 */
(function (global) {
  'use strict';

  // ============================================================
  // Pure Domain Helpers (no DOM/fetch side effects)
  // ============================================================

  /**
   * Filter and cap news items per symbol.
   * @param {Array} items - Raw news items from API
   * @param {Object} opts - Filter options
   * @param {string} opts.market - 'ALL' | 'TW' | 'TWO' | 'US' | 'JP'
   * @param {string} opts.symbol - 'ALL' | specific symbol
   * @param {number} opts.days - 1 | 3 | 7
   * @param {boolean} opts.majorOnly - true/false
   * @param {number} opts.nowMs - Current timestamp for relative time filtering
   * @param {number} opts.maxPerSymbol - Max items per symbol (default 3 for ALL view)
   * @returns {Array} Filtered and capped items
   */
  function toEpochMs(value) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return value < 1e12 ? value * 1000 : value;
    }
    if (typeof value === 'string' && value.trim()) {
      const num = Number(value);
      if (Number.isFinite(num)) return num < 1e12 ? num * 1000 : num;
      const parsed = Date.parse(value);
      return Number.isFinite(parsed) ? parsed : NaN;
    }
    return NaN;
  }

  function filterAndCapNewsItems(items, opts) {
    if (!Array.isArray(items)) return [];
    const {
      market = 'ALL',
      symbol = 'ALL',
      days = 7,
      majorOnly = false,
      nowMs = Date.now(),
      maxPerSymbol = 3
    } = opts || {};

    const dayMs = 86400000;
    const cutoffMs = nowMs - days * dayMs;

    // First pass: filter by time, market, major flag
    let filtered = items.filter((it) => {
      if (!it || typeof it !== 'object') return false;
      const pubMs = toEpochMs(it.publishedAt);
      if (!Number.isFinite(pubMs) || pubMs < cutoffMs) return false;
      if (majorOnly && !it.isMajor) return false;
      if (market !== 'ALL') {
        const mkts = Array.isArray(it.markets) && it.markets.length
          ? it.markets
          : [it.market].filter(Boolean);
        if (!mkts.includes(market)) return false;
      }
      return true;
    });

    // Sort by publishedAt desc (newest first)
    filtered.sort((a, b) => (toEpochMs(b.publishedAt) || 0) - (toEpochMs(a.publishedAt) || 0));

    // When symbol === 'ALL', cap each symbol to maxPerSymbol while keeping co-tagged items as single row
    if (symbol === 'ALL') {
      const perSymbolCount = new Map();
      const result = [];
      const coTaggedSeen = new Set();

      for (const it of filtered) {
        const symbols = Array.isArray(it.symbols) && it.symbols.length ? it.symbols : [it.symbol].filter(Boolean);
        const isCoTagged = symbols.length > 1;
        const coTagKey = isCoTagged ? symbols.sort().join(',') : null;

        if (isCoTagged) {
          // Co-tagged: keep as single row if not seen before
          if (!coTaggedSeen.has(coTagKey)) {
            coTaggedSeen.add(coTagKey);
            result.push(it);
            // Still count toward individual symbol caps
            for (const sym of symbols) {
              perSymbolCount.set(sym, (perSymbolCount.get(sym) || 0) + 1);
            }
          }
        } else {
          const sym = symbols[0];
          const count = perSymbolCount.get(sym) || 0;
          if (count < maxPerSymbol) {
            perSymbolCount.set(sym, count + 1);
            result.push(it);
          }
        }
      }
      return result;
    }

    // Single symbol view: no cap, return all matching
    return filtered.filter((it) => {
      const symbols = Array.isArray(it.symbols) && it.symbols.length ? it.symbols : [it.symbol].filter(Boolean);
      return symbols.includes(symbol);
    });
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

  function getLocaleTag() {
    const lang = global.QuantI18n && typeof global.QuantI18n.getLang === 'function'
      ? global.QuantI18n.getLang()
      : 'zh-Hant';
    if (lang === 'en') return 'en-US';
    if (lang === 'ja') return 'ja-JP';
    if (lang === 'zh-Hans') return 'zh-CN';
    return 'zh-TW';
  }

  const EVENT_TYPE_KEYS = {
    earnings: 'watchlistNews.eventEarnings',
    revenue: 'watchlistNews.eventRevenue',
    call: 'watchlistNews.eventGuidance',
    guidance: 'watchlistNews.eventGuidance',
    ma: 'watchlistNews.eventMna',
    mna: 'watchlistNews.eventMna',
    rating: 'watchlistNews.eventRating',
    dividend: 'watchlistNews.eventDividend',
    filing: 'watchlistNews.eventMajor',
    major: 'watchlistNews.eventMajor'
  };

  /**
   * Format relative time for compact terminal display.
   * @param {string|number} isoString - ISO timestamp or ms
   * @param {number} nowMs - Current timestamp
   * @param {Function} [tFn] - Optional translation function
   * @returns {string} Compact relative time token
   */
  function formatRelativeTime(isoString, nowMs, tFn) {
    const ts = toEpochMs(isoString);
    if (!Number.isFinite(ts)) return '  --';
    const diffMs = nowMs - ts;
    if (diffMs < 0) return '  --';
    const tr = typeof tFn === 'function' ? tFn : t;
    const diffSec = Math.floor(diffMs / 1000);
    if (diffSec < 60) return tr('watchlistNews.justNow', undefined, '剛剛');
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return tr('watchlistNews.minutesAgo', { n: diffMin }, `${diffMin}m`);
    const diffHour = Math.floor(diffMin / 60);
    if (diffHour < 24) return tr('watchlistNews.hoursAgo', { n: diffHour }, `${diffHour}h`);
    const diffDay = Math.floor(diffHour / 24);
    return tr('watchlistNews.daysAgo', { n: diffDay }, `${diffDay}d`);
  }

  /**
   * Sanitize external URL - only allow http: or https:
   * @param {string} url
   * @returns {string} Sanitized URL or empty string
   */
  function sanitizeExternalUrl(url) {
    if (!url || typeof url !== 'string') return '';
    try {
      const u = new URL(url);
      return (u.protocol === 'http:' || u.protocol === 'https:') ? u.toString() : '';
    } catch (_) {
      return '';
    }
  }

  /**
   * Escape HTML for safe rendering
   * @param {string} str
   * @returns {string}
   */
  function escapeHtml(str) {
    if (!str || typeof str !== 'string') return '';
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /**
   * Explain why the drawer is degraded when degradedSources is empty.
   * Pure logic (no DOM) so it can be unit-tested; the popover renders the result.
   * @param {Object} state - { staleSymbols?: string[], cacheAgeSec?: number }
   * @param {Function} [tFn] - Optional translation function
   * @returns {{hasDetail: boolean, headline: string, symbolsLabel: string,
   *            symbols: string, age: string}}
   */
  function describeStaleState(state, tFn) {
    const tr = typeof tFn === 'function' ? tFn : t;
    const symbols = Array.isArray(state && state.staleSymbols)
      ? state.staleSymbols.filter(Boolean)
      : [];
    const ageSec = Number(state && state.cacheAgeSec);
    const minutes = Number.isFinite(ageSec) && ageSec > 0 ? Math.max(1, Math.round(ageSec / 60)) : 0;
    return {
      hasDetail: symbols.length > 0 || minutes > 0,
      headline: tr('watchlistNews.staleHeadline', undefined, '即時來源暫時無法連線，已改用快取資料'),
      symbolsLabel: tr('watchlistNews.staleSymbolsLabel', undefined, '快取標的'),
      symbols: symbols.join(', '),
      age: minutes > 0 ? tr('watchlistNews.staleAge', { minutes }, `約 ${minutes} 分鐘前的資料`) : '',
    };
  }

  /**
   * Resolve title/summary text and translation toggle state for a news item.
   * Pure logic (no DOM) so it can be unit-tested.
   */
  function resolveNewsTextState(item, cache, isExpanded = false) {
    const it = item || {};
    const c = cache || {};
    const hasSummary = Boolean((it.summary || '').trim());
    const originalTitle = it.titleOriginal || it.title || '';
    const translatedTitle = it.title || originalTitle;
    const hasPreTranslatedTitle = Boolean(
      it.titleOriginal && it.title && it.titleOriginal.trim() !== it.title.trim()
    );
    const originalSummary = hasSummary ? it.summary : originalTitle;
    const translatedSummary = (c.translated && c.translatedText)
      ? c.translatedText
      : (!hasSummary && hasPreTranslatedTitle ? translatedTitle : '');
    const hasTranslatedSummary = Boolean(translatedSummary);
    const showOriginal = typeof c.showOriginal === 'boolean'
      ? c.showOriginal
      : !hasTranslatedSummary;
    const displayTitle = (isExpanded && showOriginal) ? originalTitle : translatedTitle;
    const displaySummary = showOriginal
      ? originalSummary
      : (translatedSummary || originalSummary);
    const needsNetworkTranslation = !it.isZhHant
      && !(c.loading || c.translated || c.attempted)
      && (hasSummary || !hasPreTranslatedTitle);

    return {
      hasSummary,
      originalTitle,
      translatedTitle,
      hasPreTranslatedTitle,
      originalSummary,
      translatedSummary,
      hasTranslatedSummary,
      showOriginal,
      displayTitle,
      displaySummary,
      needsNetworkTranslation,
    };
  }

  // ============================================================
  // Drawer UI Controller
  // ============================================================

  const WatchlistNews = {
    // Pure helpers exposed for testing
    filterAndCapNewsItems,
    formatRelativeTime,
    sanitizeExternalUrl,
    escapeHtml,
    describeStaleState,
    resolveNewsTextState,

    // State
    _state: {
      isOpen: false,
      items: [],
      updatedAt: null,
      stale: false,
      partialFailure: false,
      staleSymbols: [],
      cacheAgeSec: 0,
      degradedSources: [],
      count24h: 0,
      loading: false,
      error: null,
      expandedId: null,
      summaryCache: new Map(), // id -> { translatedText, translated, fallbackReason, loading, showOriginal }
      filters: {
        market: 'ALL',
        symbol: 'ALL',
        days: 7,
        majorOnly: false
      },
      activeSymbol: null
    },

    _elements: {
      drawer: null,
      triggerBtn: null,
      badge: null,
      degradedDot: null,
      sidebar: null,
      content: null,
      header: null,
      list: null,
      filterBar: null,
      statusPill: null,
      degradedPopover: null,
      refreshBtn: null,
      closeBtn: null,
      updatedAtEl: null,
      countBadge: null
    },

    _config: {
      onSelectSymbol: null,
      getWatchlist: null,
      getActiveSymbol: null
    },

    _pollTimer: null,
    _bootPreloadTimer: null,
    _lastFetchPromise: null,
    _langUnsub: null,
    _docEventsBound: false,

    // --------------------------------------------------------------------
    // Initialization
    // --------------------------------------------------------------------
    init(config) {
      const {
        drawerEl,
        triggerBtn,
        badgeEl,
        degradedDotEl,
        sidebarEl,
        onSelectSymbol,
        getWatchlist,
        getActiveSymbol
      } = config || {};

      this._elements = {
        drawer: drawerEl,
        triggerBtn: triggerBtn,
        badge: badgeEl,
        degradedDot: degradedDotEl,
        sidebar: sidebarEl,
        content: null,
        header: null,
        list: null,
        filterBar: null,
        statusPill: null,
        degradedPopover: null,
        refreshBtn: null,
        closeBtn: null,
        updatedAtEl: null,
        countBadge: null
      };

      this._config = {
        onSelectSymbol: onSelectSymbol || (() => {}),
        getWatchlist: getWatchlist || (() => []),
        getActiveSymbol: getActiveSymbol || (() => null)
      };

      if (!drawerEl || !triggerBtn) {
        console.warn('[WatchlistNews] init: missing required elements');
        return;
      }

      this._renderDrawerStructure();
      this._bindEvents();
      this._state.activeSymbol = this._config.getActiveSymbol();

      if (!this._langUnsub && global.QuantI18n && typeof global.QuantI18n.onChange === 'function') {
        this._langUnsub = global.QuantI18n.onChange(() => {
          this.refreshLocale();
        });
      }
    },

    refreshLocale() {
      const drawer = this._elements.drawer;
      if (!drawer) return;
      const setText = (sel, key, fb, vars) => {
        const el = drawer.querySelector(sel);
        if (el) el.textContent = t(key, vars, fb);
      };
      const setAttr = (sel, attr, key, fb) => {
        const el = drawer.querySelector(sel);
        if (el) el.setAttribute(attr, t(key, undefined, fb));
      };
      setText('.wn-head-title', 'watchlistNews.title', '自選股重大新聞');
      setAttr('#wnRefreshBtn', 'title', 'watchlistNews.refreshTitle', '手動重新整理');
      setAttr('#wnRefreshBtn', 'aria-label', 'watchlistNews.refreshAria', '重新整理');
      setAttr('#wnCloseBtn', 'aria-label', 'watchlistNews.closeAria', '關閉');
      setAttr('[data-wn-row="market-symbol"]', 'aria-label', 'watchlistNews.filterMarketSymbolAria', '市場與標的篩選');
      setAttr('.wn-market-seg', 'aria-label', 'watchlistNews.marketAria', '市場');
      setText('.wn-market-seg [data-market="ALL"]', 'watchlistNews.marketAll', '全部');
      setAttr('#wnSymbolSelect', 'aria-label', 'watchlistNews.symbolAria', '自選股');
      setAttr('[data-wn-row="time-major"]', 'aria-label', 'watchlistNews.filterTimeMajorAria', '時間與重大事件');
      setAttr('.wn-time-seg', 'aria-label', 'watchlistNews.timeAria', '時間範圍');
      setText('.wn-major-toggle span', 'watchlistNews.majorOnly', '僅看重大');
      setAttr('#wnDegradedPopover', 'aria-label', 'watchlistNews.degradedPopoverAria', '降級來源詳情');
      setText('#wnRetryDegraded', 'watchlistNews.retryFailed', '重試失敗來源');
      setAttr('#wnList', 'aria-label', 'watchlistNews.listAria', '新聞列表');
      setText('#wnEmptyRetry', 'watchlistNews.retryRefresh', '重新整理');

      this._updateSymbolDropdown();
      this._renderHeader();
      this._renderList();
      if (this._elements.degradedPopover && !this._elements.degradedPopover.hidden) {
        this._renderDegradedPopover();
      }
    },

    _renderDrawerStructure() {
      const drawer = this._elements.drawer;
      drawer.innerHTML = `
        <header class="wn-head">
          <div class="wn-head-left">
            <span class="wn-head-title">${this.escapeHtml(t('watchlistNews.title', undefined, '自選股重大新聞'))}</span>
            <span class="wn-head-updated mono" id="wnUpdatedAt">${this.escapeHtml(t('watchlistNews.notLoaded', undefined, '尚未載入'))}</span>
          </div>
          <div class="wn-head-right">
            <button type="button" class="wn-btn-refresh mono" id="wnRefreshBtn" title="${this.escapeHtml(t('watchlistNews.refreshTitle', undefined, '手動重新整理'))}" aria-label="${this.escapeHtml(t('watchlistNews.refreshAria', undefined, '重新整理'))}">⟳</button>
            <button type="button" class="wn-btn-close mono" id="wnCloseBtn" aria-label="${this.escapeHtml(t('watchlistNews.closeAria', undefined, '關閉'))}">×</button>
          </div>
        </header>
        <div class="wn-filters" id="wnFilters">
          <div class="wn-filter-row" data-wn-row="market-symbol" role="group" aria-label="${this.escapeHtml(t('watchlistNews.filterMarketSymbolAria', undefined, '市場與標的篩選'))}">
            <div class="wn-market-seg" role="group" aria-label="${this.escapeHtml(t('watchlistNews.marketAria', undefined, '市場'))}">
              <button type="button" class="wn-seg-btn active" data-market="ALL">${this.escapeHtml(t('watchlistNews.marketAll', undefined, '全部'))}</button>
              <button type="button" class="wn-seg-btn" data-market="TW">TW</button>
              <button type="button" class="wn-seg-btn" data-market="TWO">TWO</button>
              <button type="button" class="wn-seg-btn" data-market="US">US</button>
              <button type="button" class="wn-seg-btn" data-market="JP">JP</button>
            </div>
            <select class="wn-symbol-select mono" id="wnSymbolSelect" aria-label="${this.escapeHtml(t('watchlistNews.symbolAria', undefined, '自選股'))}">
              <option value="ALL">${this.escapeHtml(t('watchlistNews.allSymbols', undefined, '全部自選股'))}</option>
            </select>
          </div>
          <div class="wn-filter-row" data-wn-row="time-major" role="group" aria-label="${this.escapeHtml(t('watchlistNews.filterTimeMajorAria', undefined, '時間與重大事件'))}">
            <div class="wn-time-seg" role="group" aria-label="${this.escapeHtml(t('watchlistNews.timeAria', undefined, '時間範圍'))}">
              <button type="button" class="wn-seg-btn" data-days="1">24h</button>
              <button type="button" class="wn-seg-btn" data-days="3">3d</button>
              <button type="button" class="wn-seg-btn active" data-days="7">7d</button>
            </div>
            <label class="wn-major-toggle">
              <input type="checkbox" id="wnMajorOnly" />
              <span>${this.escapeHtml(t('watchlistNews.majorOnly', undefined, '僅看重大'))}</span>
            </label>
            <span class="wn-matched-count mono" id="wnMatchedCount">${this.escapeHtml(t('watchlistNews.matchedCount', { count: 0 }, '0 則'))}</span>
          </div>
        </div>
        <div class="wn-status-pill-wrap">
          <button type="button" class="wn-status-pill" id="wnStatusPill" hidden>
            <span class="wn-status-dot" aria-hidden="true"></span>
            <span class="wn-status-text mono" id="wnStatusText">${this.escapeHtml(t('watchlistNews.degradedDefault', undefined, '部分來源降級'))}</span>
            <span class="wn-status-chevron mono">▾</span>
          </button>
          <div class="wn-degraded-popover" id="wnDegradedPopover" hidden role="dialog" aria-label="${this.escapeHtml(t('watchlistNews.degradedPopoverAria', undefined, '降級來源詳情'))}">
            <div class="wn-degraded-list" id="wnDegradedList"></div>
            <button type="button" class="wn-btn-retry mono" id="wnRetryDegraded">${this.escapeHtml(t('watchlistNews.retryFailed', undefined, '重試失敗來源'))}</button>
          </div>
        </div>
        <div class="wn-list" id="wnList" role="feed" aria-label="${this.escapeHtml(t('watchlistNews.listAria', undefined, '新聞列表'))}"></div>
        <div class="wn-empty" id="wnEmpty" hidden>
          <span class="wn-empty-text"></span>
          <button type="button" class="wn-btn-retry mono" id="wnEmptyRetry">${this.escapeHtml(t('watchlistNews.retryRefresh', undefined, '重新整理'))}</button>
        </div>
      `;

      // Cache element references
      this._elements.content = drawer;
      this._elements.header = drawer.querySelector('.wn-head');
      this._elements.list = drawer.querySelector('#wnList');
      this._elements.filterBar = drawer.querySelector('#wnFilters');
      this._elements.statusPill = drawer.querySelector('#wnStatusPill');
      this._elements.degradedPopover = drawer.querySelector('#wnDegradedPopover');
      this._elements.refreshBtn = drawer.querySelector('#wnRefreshBtn');
      this._elements.closeBtn = drawer.querySelector('#wnCloseBtn');
      this._elements.updatedAtEl = drawer.querySelector('#wnUpdatedAt');
      this._elements.countBadge = drawer.querySelector('#wnMatchedCount');
      this._elements.symbolSelect = drawer.querySelector('#wnSymbolSelect');
      this._elements.majorOnlyChk = drawer.querySelector('#wnMajorOnly');
      this._elements.emptyEl = drawer.querySelector('#wnEmpty');
      this._elements.emptyTextEl = drawer.querySelector('.wn-empty-text');
      this._elements.emptyRetryBtn = drawer.querySelector('#wnEmptyRetry');
      this._elements.degradedListEl = drawer.querySelector('#wnDegradedList');
      this._elements.retryDegradedBtn = drawer.querySelector('#wnRetryDegraded');
      this._elements.statusTextEl = drawer.querySelector('#wnStatusText');

      // Populate symbol dropdown
      this._updateSymbolDropdown();
    },

    _bindEvents() {
      const { triggerBtn, drawer, refreshBtn, closeBtn, statusPill, degradedPopover, symbolSelect, majorOnlyChk, emptyRetryBtn, retryDegradedBtn } = this._elements;

      // Trigger button: toggle drawer
      triggerBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.toggle();
      });

      // Close button
      closeBtn.addEventListener('click', () => this.close());

      // Refresh button
      refreshBtn.addEventListener('click', () => this.refresh({ manual: true }));

      // Outside click to close
      document.addEventListener('click', (e) => {
        if (this._state.isOpen && !drawer.contains(e.target) && !triggerBtn.contains(e.target)) {
          this.close();
        }
        if (!degradedPopover.hidden && !degradedPopover.contains(e.target) && !statusPill.contains(e.target)) {
          degradedPopover.hidden = true;
        }
      });

      // ESC to close
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && this._state.isOpen) {
          this.close();
        }
      });

      // Market segment buttons
      this._elements.filterBar.querySelectorAll('[data-market]').forEach((btn) => {
        btn.addEventListener('click', () => {
          this._elements.filterBar.querySelectorAll('[data-market]').forEach(b => b.classList.remove('active'));
          btn.classList.add('active');
          this._state.filters.market = btn.dataset.market;
          this._renderList();
        });
      });

      // Time segment buttons
      this._elements.filterBar.querySelectorAll('[data-days]').forEach((btn) => {
        btn.addEventListener('click', () => {
          this._elements.filterBar.querySelectorAll('[data-days]').forEach(b => b.classList.remove('active'));
          btn.classList.add('active');
          this._state.filters.days = Number(btn.dataset.days);
          this._renderList();
        });
      });

      // Symbol select
      symbolSelect.addEventListener('change', () => {
        this._state.filters.symbol = symbolSelect.value;
        this._renderList();
      });

      // Major only toggle
      majorOnlyChk.addEventListener('change', () => {
        this._state.filters.majorOnly = majorOnlyChk.checked;
        this._renderList();
      });

      // Status pill - show degraded popover
      statusPill.addEventListener('click', (e) => {
        e.stopPropagation();
        degradedPopover.hidden = !degradedPopover.hidden;
        if (!degradedPopover.hidden) {
          this._renderDegradedPopover();
        }
      });

      // Retry degraded sources
      retryDegradedBtn.addEventListener('click', () => {
        this.refresh({ manual: true, retryDegraded: true });
        degradedPopover.hidden = true;
      });

      // Empty state retry
      emptyRetryBtn.addEventListener('click', () => this.refresh({ manual: true }));

      // Prevent drawer clicks from closing
      drawer.addEventListener('click', (e) => e.stopPropagation());
    },

    _updateSymbolDropdown() {
      const select = this._elements.symbolSelect;
      if (!select) return;
      const watchlist = this._config.getWatchlist() || [];
      const currentValue = select.value;
      select.innerHTML = `<option value="ALL">${this.escapeHtml(t('watchlistNews.allSymbols', undefined, '全部自選股'))}</option>` +
        watchlist.map(it => `<option value="${this.escapeHtml(it.symbol)}">${this.escapeHtml(it.symbol)}</option>`).join('');
      if ([...select.options].some(o => o.value === currentValue)) {
        select.value = currentValue;
      } else {
        select.value = 'ALL';
        this._state.filters.symbol = 'ALL';
      }
    },

    // --------------------------------------------------------------------
    // Public API
    // --------------------------------------------------------------------
    open() {
      if (this._state.isOpen) return;
      this._state.isOpen = true;
      this._state.filters.symbol = 'ALL'; // Reset to ALL on open per D-02
      this._elements.drawer.hidden = false;
      this._elements.triggerBtn.classList.add('active');
      this._updateSymbolDropdown();
      this._renderList();
      // Focus trap: not needed per D-04 (no full-screen backdrop)
    },

    close() {
      if (!this._state.isOpen) return;
      this._state.isOpen = false;
      this._elements.drawer.hidden = true;
      this._elements.triggerBtn.classList.remove('active');
      this._elements.degradedPopover.hidden = true;
    },

    toggle() {
      if (this._state.isOpen) this.close(); else this.open();
    },

    refresh(opts = {}) {
      if (this._state.loading && !opts.manual) return;
      this._fetchNews(opts);
    },

    scheduleBootPreload() {
      // Wait 4 seconds after initial load, then silently fetch once for 24h badge
      if (this._bootPreloadTimer) clearTimeout(this._bootPreloadTimer);
      this._bootPreloadTimer = setTimeout(() => {
        this._fetchNews({ silent: true, bootPreload: true });
        // Start 12-minute polling
        this._startPolling();
      }, 4000);
    },

    onWatchlistChanged(items, meta = {}) {
      this._updateSymbolDropdown();
      // If a new symbol was added, immediately refresh
      if (meta.addedSymbol) {
        this.refresh({ manual: false, addedSymbol: meta.addedSymbol });
      }
    },

    onActiveSymbolChanged(sym) {
      this._state.activeSymbol = sym;
      if (this._state.isOpen) {
        this._renderList(); // Re-render to update active tag highlights
      }
    },

    // --------------------------------------------------------------------
    // Internal: Fetch & Render
    // --------------------------------------------------------------------
    async _fetchNews(opts = {}) {
      const { silent, manual, bootPreload, addedSymbol, retryDegraded } = opts;
      if (this._state.loading && !manual && !retryDegraded) return;

      this._state.loading = true;
      if (!silent) this._setLoadingState(true);

      const params = new URLSearchParams();
      if (manual || retryDegraded) params.set('refresh', '1');
      if (retryDegraded) params.set('retry_degraded', '1');
      if (addedSymbol) params.set('added_symbol', addedSymbol);
      // Pass current filters to backend for server-side filtering
      if (this._state.filters.market && this._state.filters.market !== 'ALL') {
        params.set('market', this._state.filters.market);
      }
      if (this._state.filters.symbol && this._state.filters.symbol !== 'ALL') {
        params.set('symbol', this._state.filters.symbol);
      }
      params.set('days', String(this._state.filters.days));
      params.set('major_only', this._state.filters.majorOnly ? '1' : '0');

      try {
        const res = await fetch(`/api/watchlist/news?${params.toString()}`, { cache: 'no-store' });
        const data = await res.json().catch(() => ({}));

        if (!res.ok || !data.ok) {
          throw new Error(data.error || `HTTP ${res.status}`);
        }

        this._state.items = data.items || [];
        this._state.updatedAt = data.updatedAt || Date.now();
        this._state.stale = Boolean(data.stale);
        this._state.partialFailure = Boolean(data.partialFailure);
        this._state.degradedSources = data.degradedSources || [];
        this._state.staleSymbols = data.staleSymbols || [];
        this._state.cacheAgeSec = Number(data.cacheAgeSec) || 0;
        this._state.count24h = Number(data.count24h) || 0;
        this._state.error = null;

        this._renderHeader();
        this._renderList();
        this._updateBadge();

      } catch (err) {
        this._state.error = String(err);
        this._state.stale = false;
        this._state.partialFailure = true;
        if (!silent) {
          this._renderHeader();
          this._renderList();
        }
        console.warn('[WatchlistNews] fetch failed:', err);
      } finally {
        this._state.loading = false;
        if (!silent) this._setLoadingState(false);
      }
    },

    _startPolling() {
      if (this._pollTimer) clearInterval(this._pollTimer);
      this._pollTimer = setInterval(() => {
        if (!this._state.isOpen && !document.hidden) {
          this._fetchNews({ silent: true });
        }
      }, 720000); // 12 minutes
    },

    _setLoadingState(isLoading) {
      this._elements.triggerBtn.classList.toggle('is-loading', isLoading);
      this._elements.refreshBtn.classList.toggle('is-loading', isLoading);
    },

    _renderHeader() {
      const { updatedAtEl, statusPill, statusTextEl } = this._elements;
      const { updatedAt, stale, partialFailure, degradedSources } = this._state;

      if (updatedAtEl) {
        if (updatedAt) {
          const timeStr = new Date(updatedAt).toLocaleTimeString(getLocaleTag(), { hour: '2-digit', minute: '2-digit' });
          updatedAtEl.textContent = t('watchlistNews.lastUpdated', { time: timeStr }, `上次更新 ${timeStr}`);
        } else {
          updatedAtEl.textContent = t('watchlistNews.notLoaded', undefined, '尚未載入');
        }
      }

      const isDegraded = stale || partialFailure;
      if (statusPill) {
        statusPill.hidden = !isDegraded;
        if (isDegraded) {
          const unknownLabel = t('watchlistNews.unknownSource', undefined, '未知');
          const sep = getLocaleTag() === 'en-US' ? ', ' : '、';
          const srcNames = [...new Set((degradedSources || []).map(s =>
            typeof s === 'string' ? (s.split(':')[0] || unknownLabel) : (s.source || s.market || unknownLabel)
          ))].join(sep);
          statusTextEl.textContent = srcNames
            ? t('watchlistNews.degradedWithNames', { names: srcNames }, `部分來源降級：${srcNames}`)
            : (stale
                ? t('watchlistNews.staleCache', undefined, '使用快取資料')
                : t('watchlistNews.degradedDefault', undefined, '部分來源降級'));
        }
      }
    },

    _updateBadge() {
      const { badge, degradedDot } = this._elements;
      if (badge) {
        badge.textContent = String(this._state.count24h);
        badge.hidden = this._state.count24h === 0;
      }
      if (degradedDot) {
        degradedDot.hidden = !(this._state.stale || this._state.partialFailure);
      }
    },

    _renderDegradedPopover() {
      const { degradedListEl, retryDegradedBtn } = this._elements;
      const { degradedSources, staleSymbols, cacheAgeSec } = this._state;
      if (!degradedListEl) return;

      if (Array.isArray(degradedSources) && degradedSources.length) {
        if (retryDegradedBtn) {
          retryDegradedBtn.hidden = false;
          retryDegradedBtn.textContent = t('watchlistNews.retryFailed', undefined, '重試失敗來源');
        }
      } else {
        // No per-source failure note available: explain WHY the data may be
        // outdated instead of showing the useless 「無降級來源資訊」 placeholder.
        if (retryDegradedBtn) {
          retryDegradedBtn.hidden = false;
          retryDegradedBtn.textContent = t('watchlistNews.retryRefresh', undefined, '重新整理');
        }
        const detail = describeStaleState({ staleSymbols, cacheAgeSec });
        if (!detail.hasDetail) {
          degradedListEl.innerHTML = `<div class="wn-degraded-item">${this.escapeHtml(t('watchlistNews.noDegradedInfo', undefined, '無降級來源資訊'))}</div>`;
          return;
        }
        degradedListEl.innerHTML = `
        <div class="wn-degraded-item">
          <span class="wn-degraded-source">${this.escapeHtml(detail.headline)}</span>
          ${detail.symbols
            ? `<span class="wn-degraded-symbols mono">${this.escapeHtml(detail.symbolsLabel)}：${this.escapeHtml(detail.symbols)}</span>`
            : ''}
          ${detail.age ? `<span class="wn-degraded-reason mono">${this.escapeHtml(detail.age)}</span>` : ''}
        </div>
      `;
        return;
      }

      const unknownLabel = t('watchlistNews.unknownSource', undefined, '未知');
      const timeoutLabel = t('watchlistNews.timeoutFail', undefined, '逾時/失敗');

      degradedListEl.innerHTML = degradedSources.map(src => {
        if (typeof src === 'string') {
          const parts = src.split(':');
          const source = parts[0] || unknownLabel;
          const sym = parts[1] || '';
          const reason = parts.slice(2).join(':') || timeoutLabel;
          return `
            <div class="wn-degraded-item">
              <span class="wn-degraded-source mono">${this.escapeHtml(source)}</span>
              <span class="wn-degraded-symbols mono">${this.escapeHtml(sym)}</span>
              <span class="wn-degraded-reason mono">${this.escapeHtml(reason)}</span>
            </div>
          `;
        }
        return `
          <div class="wn-degraded-item">
            <span class="wn-degraded-source mono">${this.escapeHtml(src.source || src.market || unknownLabel)}</span>
            <span class="wn-degraded-symbols mono">${this.escapeHtml((src.symbols || []).join(', '))}</span>
            <span class="wn-degraded-reason mono">${this.escapeHtml(src.reason || timeoutLabel)}</span>
          </div>
        `;
      }).join('');
    },

    _renderList() {
      const { list, emptyEl, emptyTextEl } = this._elements;
      if (!list) return;

      const { items, filters, activeSymbol, summaryCache, expandedId } = this._state;
      const nowMs = Date.now();

      // Apply filters
      const filtered = this.filterAndCapNewsItems(items, {
        ...filters,
        nowMs
      });

      if (!filtered.length) {
        list.innerHTML = '';
        emptyEl.hidden = false;
        let msg = t('watchlistNews.emptyFiltered', undefined, '此條件下無符合新聞');
        if ((this._config.getWatchlist() || []).length === 0) {
          msg = t('watchlistNews.emptyNoWatchlist', undefined, '尚無自選股');
        } else if (this._state.error) {
          msg = t('watchlistNews.emptyError', undefined, '暫時無法取得新聞');
        }
        emptyTextEl.textContent = msg;
        this._elements.countBadge.textContent = t('watchlistNews.matchedCount', { count: 0 }, '0 則');
        return;
      }

      emptyEl.hidden = true;
      this._elements.countBadge.textContent = t('watchlistNews.matchedCount', { count: filtered.length }, `${filtered.length} 則`);

      list.innerHTML = filtered.map((it, idx) => this._renderRow(it, idx, nowMs, activeSymbol, expandedId, summaryCache)).join('');

      // Bind row events
      list.querySelectorAll('.wn-row').forEach((row) => {
        const id = row.dataset.newsId;
        // Row click toggles accordion
        row.addEventListener('click', (e) => {
          // Ignore clicks on tags/buttons inside
          if (e.target.closest('.wn-sym-tag, .wn-event-tag, .wn-btn-open, .wn-lang-toggle, .wn-detail')) return;
          this._toggleExpanded(id);
        });
      });

      // Symbol tag clicks - switch main chart
      list.querySelectorAll('.wn-sym-tag').forEach((tag) => {
        tag.addEventListener('click', (e) => {
          e.stopPropagation();
          const sym = tag.dataset.symbol;
          if (sym && this._config.onSelectSymbol) {
            this._config.onSelectSymbol(sym);
          }
        });
      });

      // Open original button
      list.querySelectorAll('.wn-btn-open').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const url = btn.dataset.url;
          if (url) window.open(url, '_blank', 'noopener,noreferrer');
        });
      });

      // Language toggle
      list.querySelectorAll('.wn-lang-toggle').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const id = btn.dataset.newsId;
          const item = filtered.find(it => this._getItemId(it) === id)
            || items.find(it => this._getItemId(it) === id);
          if (!item) return;

          let cache = summaryCache.get(id);
          if (!cache) {
            cache = { loading: false };
            summaryCache.set(id, cache);
          }
          if (cache.loading) return;

          const textState = this.resolveNewsTextState(item, cache, true);
          if (!textState.showOriginal) {
            cache.showOriginal = true;
            this._renderList();
          } else if (textState.hasTranslatedSummary) {
            cache.showOriginal = false;
            this._renderList();
          } else {
            this._ensureTranslation(id, item, { force: true });
          }
        });
      });

      // Trigger on-demand translation for expanded items
      if (expandedId) {
        const item = filtered.find(it => this._getItemId(it) === expandedId);
        if (item && this.resolveNewsTextState(item, summaryCache.get(expandedId), true).needsNetworkTranslation) {
          this._ensureTranslation(expandedId, item);
        }
      }
    },

    _getItemId(item) {
      return item.id || item.link || `${item.symbol}|${item.title}|${item.publishedAt}`;
    },

    _renderRow(item, index, nowMs, activeSymbol, expandedId, summaryCache) {
      const id = this._getItemId(item);
      const isExpanded = expandedId === id;
      const isMajor = Boolean(item.isMajor);
      const symbols = Array.isArray(item.symbols) && item.symbols.length ? item.symbols : [item.symbol].filter(Boolean);
      const relTime = this.formatRelativeTime(item.publishedAt, nowMs, t);
      const cache = summaryCache.get(id) || {};
      const textState = this.resolveNewsTextState(item, cache, isExpanded);
      const showOriginal = textState.showOriginal;

      const pubMs = toEpochMs(item.publishedAt);
      const isoDatetime = Number.isFinite(pubMs) ? new Date(pubMs).toISOString() : '';
      let rowHtml = `
        <article class="wn-row${isMajor ? ' is-major' : ''}" data-news-id="${this.escapeHtml(id)}">
          <time class="wn-time mono" datetime="${this.escapeHtml(isoDatetime)}">${this.escapeHtml(relTime)}</time>
          <div class="wn-tags">
      `;

      // Symbol tags
      symbols.forEach((sym) => {
        const isActive = sym === activeSymbol;
        rowHtml += `<span class="wn-sym-tag${isActive ? ' is-active-chart' : ''}" data-symbol="${this.escapeHtml(sym)}">${this.escapeHtml(sym)}</span>`;
      });

      // Event tag (major)
      const eventKey = item.eventType ? EVENT_TYPE_KEYS[String(item.eventType).toLowerCase()] : null;
      const eventText = eventKey
        ? t(eventKey, undefined, item.eventLabel || item.eventType)
        : (item.eventLabel || item.eventType);
      if (isMajor && eventText) {
        rowHtml += `<span class="wn-event-tag">${this.escapeHtml(eventText)}</span>`;
      }

      rowHtml += `
          </div>
          <h3 class="wn-title">${this.escapeHtml(textState.displayTitle)}</h3>
          <span class="wn-chevron mono">${isExpanded ? '▼' : '▶'}</span>
        </article>
      `;

      // Expanded detail
      if (isExpanded) {
        const summary = textState.displaySummary;
        const fallbackReason = cache.fallbackReason;
        const srcs = Array.isArray(item.relatedSources) ? item.relatedSources : [];
        const safeUrl = this.sanitizeExternalUrl(item.url || item.link);
        const mergedSrcLabels = srcs
          .map(s => this.escapeHtml(typeof s === 'string' ? s : ((s && s.publisher) || '')))
          .filter(Boolean)
          .join(', ');

        rowHtml += `
          <div class="wn-detail" data-news-id="${this.escapeHtml(id)}">
            <div class="wn-detail-meta">
              <span class="wn-publisher mono">${this.escapeHtml(item.publisher || t('watchlistNews.unknownPublisher', undefined, '未知來源'))}</span>
              ${mergedSrcLabels ? `<span class="wn-sources mono">${this.escapeHtml(t('watchlistNews.mergedSources', { sources: '' }, '合併來源: '))}${mergedSrcLabels}</span>` : ''}
            </div>
            <div class="wn-summary-wrap">
              ${!item.isZhHant && cache.loading ? `
                <div class="wn-skeleton">
                  <div class="wn-skeleton-line"></div>
                  <div class="wn-skeleton-line"></div>
                </div>
              ` : ''}
              <div class="wn-summary-text ${!item.isZhHant && cache.loading ? 'hidden' : ''}">${this.escapeHtml(summary)}</div>
              ${!item.isZhHant ? `
                <div class="wn-lang-toggle-wrap">
                  <button type="button" class="wn-lang-toggle mono" data-news-id="${this.escapeHtml(id)}"${cache.loading ? ' disabled' : ''}>
                    ${this.escapeHtml(showOriginal ? t('watchlistNews.viewTranslated', undefined, '看翻譯') : t('watchlistNews.viewOriginal', undefined, '看原文'))}
                  </button>
                  ${fallbackReason ? `<span class="wn-fallback-notice mono">${this.escapeHtml(fallbackReason)}</span>` : ''}
                </div>
              ` : ''}
            </div>
            ${safeUrl ? `
              <a class="wn-btn-open mono" href="${safeUrl}" target="_blank" rel="noopener noreferrer" data-url="${safeUrl}">${this.escapeHtml(t('watchlistNews.openOriginal', undefined, '閱讀原文 ↗'))}</a>
            ` : ''}
          </div>
        `;
      }

      return rowHtml;
    },

    _toggleExpanded(id) {
      this._state.expandedId = this._state.expandedId === id ? null : id;
      this._renderList();
    },

    async _ensureTranslation(newsId, item, { force = false } = {}) {
      const cache = this._state.summaryCache.get(newsId) || { loading: false };
      if (cache.loading) return;
      if (!force && (cache.translated || cache.attempted)) return;

      const sourceText = (item.summary && item.summary.trim())
        ? item.summary
        : (item.titleOriginal || item.title || '');
      if (!sourceText.trim()) {
        cache.attempted = true;
        cache.showOriginal = true;
        this._state.summaryCache.set(newsId, cache);
        return;
      }

      cache.loading = true;
      this._state.summaryCache.set(newsId, cache);
      this._renderList(); // Show skeleton

      try {
        const res = await fetch('/api/watchlist/news/translate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: newsId, text: sourceText, sourceLang: 'auto' })
        });
        const data = await res.json().catch(() => ({}));

        if (data.ok && data.translated && data.text) {
          cache.translatedText = data.text;
          cache.translated = true;
          cache.attempted = true;
          cache.showOriginal = false;
          cache.fallbackReason = data.fallbackReason || null;
        } else {
          cache.translated = false;
          cache.attempted = true;
          cache.showOriginal = true;
          cache.fallbackReason = data.fallbackReason || t('watchlistNews.translateUnavailable', undefined, '翻譯暫時不可用，顯示原文');
        }
      } catch (err) {
        cache.translated = false;
        cache.attempted = true;
        cache.showOriginal = true;
        cache.fallbackReason = t('watchlistNews.translateFailed', undefined, '翻譯請求失敗，顯示原文');
      } finally {
        cache.loading = false;
        this._state.summaryCache.set(newsId, cache);
        this._renderList();
      }
    },

    // Cleanup
    destroy() {
      if (this._pollTimer) clearInterval(this._pollTimer);
      if (this._bootPreloadTimer) clearTimeout(this._bootPreloadTimer);
      if (this._langUnsub) {
        this._langUnsub();
        this._langUnsub = null;
      }
      if (this._elements.drawer) this._elements.drawer.innerHTML = '';
      this._elements = {};
      this._config = {};
    }
  };

  // Export for browser and Node (testing)
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = WatchlistNews;
  } else {
    global.WatchlistNews = WatchlistNews;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);