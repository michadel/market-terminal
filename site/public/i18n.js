/**
 * Zero-dependency QuantI18n runtime module.
 * - Pure language normalization, initial detection, nested key resolution, and interpolation
 * - Fetches /locales/<lang>.json with cache: 'no-cache'
 * - Safe DOM translation strictly via textContent and setAttribute (never innerHTML)
 * - Syncs #btnSidebarLang + #langPopover + #langSwitcher across all [data-lang-val] controls
 */
(function (global) {
  'use strict';

  const SUPPORTED_LANGS = Object.freeze(['zh-Hant', 'en', 'ja', 'zh-Hans']);
  const DEFAULT_LANG = 'zh-Hant';
  const STORAGE_KEY = 'preferredLang';
  const LANG_LABELS = Object.freeze({
    'zh-Hant': '繁體中文',
    en: 'English',
    ja: '日本語',
    'zh-Hans': '简体中文'
  });

  let _currentLang = DEFAULT_LANG;
  const _dicts = Object.create(null);
  const _inFlight = Object.create(null);
  const _listeners = new Set();
  let _initPromise = null;
  let _uiBound = false;

  /**
   * Normalize BCP-47 / variant language tags into one of SUPPORTED_LANGS, or null if unsupported.
   * @param {unknown} raw
   * @returns {string|null}
   */
  function normalizeLang(raw) {
    if (typeof raw !== 'string') return null;
    const cleaned = raw.trim().replace(/_/g, '-');
    if (!cleaned) return null;
    const lower = cleaned.toLowerCase();

    if (
      lower === 'zh-hant' ||
      lower.startsWith('zh-hant-') ||
      lower === 'zh-tw' ||
      lower.startsWith('zh-tw-') ||
      lower === 'zh-hk' ||
      lower.startsWith('zh-hk-') ||
      lower === 'zh-mo' ||
      lower.startsWith('zh-mo-')
    ) {
      return 'zh-Hant';
    }

    if (
      lower === 'zh-hans' ||
      lower.startsWith('zh-hans-') ||
      lower === 'zh-cn' ||
      lower.startsWith('zh-cn-') ||
      lower === 'zh-sg' ||
      lower.startsWith('zh-sg-') ||
      lower === 'zh-my' ||
      lower.startsWith('zh-my-')
    ) {
      return 'zh-Hans';
    }

    if (lower === 'zh') {
      return 'zh-Hant';
    }

    if (lower === 'ja' || lower.startsWith('ja-')) {
      return 'ja';
    }

    if (lower === 'en' || lower.startsWith('en-')) {
      return 'en';
    }

    return null;
  }

  function extractLangQueryParam(search) {
    if (typeof search !== 'string' || !search.trim()) return null;
    const query = search.startsWith('?') ? search.slice(1) : search;
    if (!query) return null;
    if (typeof URLSearchParams === 'function') {
      try {
        return new URLSearchParams(query).get('lang');
      } catch (_) {
        /* fall through to manual parse */
      }
    }
    const pairs = query.split('&');
    for (let i = 0; i < pairs.length; i += 1) {
      const idx = pairs[i].indexOf('=');
      const k = idx >= 0 ? pairs[i].slice(0, idx) : pairs[i];
      if (decodeURIComponent(k) === 'lang') {
        const v = idx >= 0 ? pairs[i].slice(idx + 1) : '';
        return decodeURIComponent(v.replace(/\+/g, ' '));
      }
    }
    return null;
  }

  /**
   * Detect initial language by priority:
   * 1. URL ?lang=
   * 2. localStorage 'preferredLang'
   * 3. navigator.language (non-zh/ja defaults to 'en')
   * 4. DEFAULT_LANG ('zh-Hant')
   * @param {object} [opts]
   * @returns {string}
   */
  function detectInitialLang(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};

    let urlSearch = o.urlSearch;
    if (urlSearch === undefined && global.location && typeof global.location.search === 'string') {
      urlSearch = global.location.search;
    }
    const fromUrl = normalizeLang(extractLangQueryParam(urlSearch));
    if (fromUrl) return fromUrl;

    let storedLang = o.storedLang;
    if (storedLang === undefined && global.localStorage) {
      try {
        storedLang = global.localStorage.getItem(STORAGE_KEY);
      } catch (_) {
        storedLang = null;
      }
    }
    const fromStorage = normalizeLang(storedLang);
    if (fromStorage) return fromStorage;

    let navigatorLang = o.navigatorLang;
    if (navigatorLang === undefined && global.navigator) {
      navigatorLang = global.navigator.language || global.navigator.userLanguage || '';
    }
    if (typeof navigatorLang === 'string' && navigatorLang.trim()) {
      const fromNav = normalizeLang(navigatorLang);
      return fromNav || 'en';
    }

    return DEFAULT_LANG;
  }

  /**
   * Resolve a dot-separated key inside a nested locale dictionary.
   * @param {object} dict
   * @param {string} key
   * @returns {string|undefined}
   */
  function resolveKey(dict, key) {
    if (!dict || typeof dict !== 'object' || typeof key !== 'string' || !key) {
      return undefined;
    }
    if (Object.prototype.hasOwnProperty.call(dict, key) && typeof dict[key] === 'string') {
      return dict[key];
    }
    const parts = key.split('.');
    let cur = dict;
    for (let i = 0; i < parts.length; i += 1) {
      const part = parts[i];
      if (!cur || typeof cur !== 'object' || !Object.prototype.hasOwnProperty.call(cur, part)) {
        return undefined;
      }
      cur = cur[part];
    }
    return typeof cur === 'string' ? cur : undefined;
  }

  /**
   * Replace `{name}` placeholders cleanly without HTML evaluation.
   * @param {string} template
   * @param {object} [vars]
   * @returns {string}
   */
  function interpolate(template, vars) {
    if (typeof template !== 'string') return '';
    if (!vars || typeof vars !== 'object') return template;
    return template.replace(/\{([A-Za-z0-9_.-]+)\}/g, function (match, k) {
      if (
        Object.prototype.hasOwnProperty.call(vars, k) &&
        vars[k] !== undefined &&
        vars[k] !== null
      ) {
        return String(vars[k]);
      }
      return match;
    });
  }

  function _readDoc() {
    return typeof global.document !== 'undefined'
      ? global.document
      : typeof document !== 'undefined'
        ? document
        : null;
  }

  function _getFetch() {
    if (typeof global.fetch === 'function') return global.fetch.bind(global);
    if (typeof fetch === 'function') return fetch;
    return null;
  }

  /**
   * Fetch and cache a validated locale JSON dictionary.
   * @param {string} lang
   * @returns {Promise<object>}
   */
  async function loadLocale(lang) {
    const norm = normalizeLang(lang);
    if (!norm || SUPPORTED_LANGS.indexOf(norm) === -1) {
      throw new Error('Unsupported locale: ' + String(lang));
    }
    if (_dicts[norm]) {
      return _dicts[norm];
    }
    if (_inFlight[norm]) {
      return _inFlight[norm];
    }
    const fetchFn = _getFetch();
    if (!fetchFn) {
      throw new Error('fetch is not available');
    }

    const url = './locales/' + encodeURIComponent(norm) + '.json';
    _inFlight[norm] = fetchFn(url, { cache: 'no-cache' })
      .then(function (res) {
        if (!res || !res.ok) {
          throw new Error('Failed to load locale ' + norm + ': HTTP ' + (res ? res.status : 'unknown'));
        }
        return res.json();
      })
      .then(function (data) {
        if (!data || typeof data !== 'object' || Array.isArray(data)) {
          throw new Error('Invalid locale payload for ' + norm);
        }
        _dicts[norm] = data;
        return data;
      })
      .finally(function () {
        delete _inFlight[norm];
      });

    return _inFlight[norm];
  }

  function registerLocale(lang, dict) {
    const norm = normalizeLang(lang);
    if (!norm || SUPPORTED_LANGS.indexOf(norm) === -1) {
      throw new Error('Unsupported locale: ' + String(lang));
    }
    if (!dict || typeof dict !== 'object' || Array.isArray(dict)) {
      throw new Error('Invalid locale dictionary');
    }
    _dicts[norm] = dict;
    return dict;
  }

  function _lookupRaw(key) {
    const activeDict = _dicts[_currentLang];
    const fromActive = resolveKey(activeDict, key);
    if (fromActive !== undefined) return fromActive;

    if (_currentLang !== DEFAULT_LANG) {
      const fromDefault = resolveKey(_dicts[DEFAULT_LANG], key);
      if (fromDefault !== undefined) return fromDefault;
    }

    return undefined;
  }

  /**
   * Translate key using active locale -> zh-Hant fallback -> explicit fallback -> raw key.
   * @param {string} key
   * @param {object|string} [vars]
   * @param {string} [fallback]
   * @returns {string}
   */
  function t(key, vars, fallback) {
    let tplVars = vars;
    let fb = fallback;
    if (typeof vars === 'string' && fallback === undefined) {
      fb = vars;
      tplVars = undefined;
    }

    const raw = _lookupRaw(key);
    const chosen = raw !== undefined ? raw : typeof fb === 'string' ? fb : String(key || '');
    return interpolate(chosen, tplVars);
  }

  function _syncHtmlAttrs(lang) {
    const doc = _readDoc();
    if (doc && doc.documentElement) {
      doc.documentElement.lang = lang;
      if (doc.documentElement.dataset) {
        doc.documentElement.dataset.lang = lang;
      } else {
        doc.documentElement.setAttribute('data-lang', lang);
      }
    }
  }

  function syncLangControls(lang, root) {
    const doc = root || _readDoc();
    if (!doc || typeof doc.querySelectorAll !== 'function') return;
    const buttons = doc.querySelectorAll('[data-lang-val]');
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const val = btn.getAttribute('data-lang-val');
      const isActive = val === lang;
      if (btn.classList && typeof btn.classList.toggle === 'function') {
        btn.classList.toggle('active', isActive);
      }
      btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
      const role = btn.getAttribute('role');
      if (role === 'menuitemradio' || role === 'menuitem') {
        btn.setAttribute('aria-checked', isActive ? 'true' : 'false');
      }
    }
  }

  /**
   * Apply translations to static DOM nodes strictly via textContent and setAttribute.
   * Never uses innerHTML.
   * @param {ParentNode} [root]
   */
  function applyDom(root) {
    const doc = _readDoc();
    const scope = root || doc;
    if (!scope || typeof scope.querySelectorAll !== 'function') return;

    const textNodes = scope.querySelectorAll('[data-i18n]');
    for (let i = 0; i < textNodes.length; i += 1) {
      const el = textNodes[i];
      const key = el.getAttribute('data-i18n');
      const resolved = _lookupRaw(key);
      if (typeof resolved === 'string') {
        el.textContent = resolved;
      }
    }

    const attrBindings = [
      ['data-i18n-placeholder', 'placeholder'],
      ['data-i18n-title', 'title'],
      ['data-i18n-title-key', 'title'],
      ['data-i18n-aria-label', 'aria-label']
    ];

    for (let b = 0; b < attrBindings.length; b += 1) {
      const dataAttr = attrBindings[b][0];
      const targetAttr = attrBindings[b][1];
      const nodes = scope.querySelectorAll('[' + dataAttr + ']');
      for (let i = 0; i < nodes.length; i += 1) {
        const el = nodes[i];
        const key = el.getAttribute(dataAttr);
        const resolved = _lookupRaw(key);
        if (typeof resolved === 'string') {
          el.setAttribute(targetAttr, resolved);
        }
      }
    }

    if (doc && scope === doc) {
      const titleVal = _lookupRaw('app.title');
      if (typeof titleVal === 'string') {
        doc.title = titleVal;
      }
    }
  }

  function _emitChange(nextLang) {
    const callbacks = Array.from(_listeners);
    for (let i = 0; i < callbacks.length; i += 1) {
      try {
        callbacks[i](nextLang);
      } catch (_) {
        /* ignore listener errors */
      }
    }

    const doc = _readDoc();
    const CustomEv =
      typeof global.CustomEvent === 'function'
        ? global.CustomEvent
        : typeof CustomEvent === 'function'
          ? CustomEvent
          : null;

    if (CustomEv) {
      if (doc && typeof doc.dispatchEvent === 'function') {
        doc.dispatchEvent(new CustomEv('quant:langchange', { bubbles: true, detail: { lang: nextLang } }));
      } else if (typeof global.dispatchEvent === 'function') {
        global.dispatchEvent(new CustomEv('quant:langchange', { detail: { lang: nextLang } }));
      }
    }
  }

  function _setPopoverOpen(open) {
    const doc = _readDoc();
    if (!doc) return;
    const btn = doc.getElementById('btnSidebarLang');
    const pop = doc.getElementById('langPopover');
    if (pop) {
      pop.hidden = !open;
    }
    if (btn) {
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (btn.classList) btn.classList.toggle('is-open', Boolean(open));
    }
  }

  function _bindUiControls() {
    const doc = _readDoc();
    if (!doc || _uiBound || typeof doc.addEventListener !== 'function') return;
    _uiBound = true;

    const btn = doc.getElementById('btnSidebarLang');
    const pop = doc.getElementById('langPopover');

    if (btn && pop) {
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        _setPopoverOpen(Boolean(pop.hidden));
      });
    }

    doc.addEventListener('click', function (ev) {
      const target = ev.target && typeof ev.target.closest === 'function' ? ev.target : null;
      const langBtn = target ? target.closest('[data-lang-val]') : null;
      if (langBtn) {
        const chosen = langBtn.getAttribute('data-lang-val');
        _setPopoverOpen(false);
        setLang(chosen).catch(function () {});
        return;
      }

      if (pop && !pop.hidden && target && !pop.contains(target) && (!btn || !btn.contains(target))) {
        _setPopoverOpen(false);
      }
    });

    doc.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && pop && !pop.hidden) {
        _setPopoverOpen(false);
        if (btn && typeof btn.focus === 'function') btn.focus();
      }
    });
  }

  /**
   * Switch active language, persist preference, update DOM, and notify listeners.
   * @param {string} lang
   * @param {object} [opts]
   * @returns {Promise<string>}
   */
  async function setLang(lang, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const nextLang = normalizeLang(lang) || DEFAULT_LANG;

    if (!_dicts[DEFAULT_LANG]) {
      try {
        await loadLocale(DEFAULT_LANG);
      } catch (_) {
        /* fallback dictionary optional if offline */
      }
    }

    await loadLocale(nextLang);
    _currentLang = nextLang;

    if (o.persist !== false && global.localStorage) {
      try {
        global.localStorage.setItem(STORAGE_KEY, nextLang);
      } catch (_) {
        /* ignore storage quota/privacy mode errors */
      }
    }

    _syncHtmlAttrs(nextLang);
    syncLangControls(nextLang);
    applyDom();
    _emitChange(nextLang);
    return nextLang;
  }

  /**
   * Initialize QuantI18n: detect initial language, load fallback + active locale, bind UI, apply DOM.
   * Concurrent calls coalesce onto the same promise unless force=true.
   * @param {object} [opts]
   * @returns {Promise<string>}
   */
  async function init(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (_initPromise && !o.force) {
      return _initPromise;
    }

    _initPromise = (async function () {
      _bindUiControls();
      const targetLang = normalizeLang(o.lang) || detectInitialLang(o);

      const tasks = [];
      if (!_dicts[DEFAULT_LANG]) {
        tasks.push(
          loadLocale(DEFAULT_LANG).catch(function () {
            return null;
          })
        );
      }
      if (targetLang !== DEFAULT_LANG && !_dicts[targetLang]) {
        tasks.push(
          loadLocale(targetLang).catch(function () {
            return null;
          })
        );
      }
      if (tasks.length > 0) {
        await Promise.all(tasks);
      }

      if (_dicts[targetLang]) {
        _currentLang = targetLang;
      } else if (_dicts[DEFAULT_LANG]) {
        _currentLang = DEFAULT_LANG;
      } else {
        _currentLang = targetLang;
      }

      _syncHtmlAttrs(_currentLang);
      syncLangControls(_currentLang);
      applyDom();
      return _currentLang;
    })();

    return _initPromise;
  }

  function getLang() {
    return _currentLang;
  }

  function onChange(fn) {
    if (typeof fn !== 'function') {
      return function () {};
    }
    _listeners.add(fn);
    return function () {
      _listeners.delete(fn);
    };
  }

  const QuantI18n = {
    SUPPORTED_LANGS: SUPPORTED_LANGS,
    DEFAULT_LANG: DEFAULT_LANG,
    STORAGE_KEY: STORAGE_KEY,
    LANG_LABELS: LANG_LABELS,
    normalizeLang: normalizeLang,
    detectInitialLang: detectInitialLang,
    resolveKey: resolveKey,
    interpolate: interpolate,
    loadLocale: loadLocale,
    registerLocale: registerLocale,
    init: init,
    setLang: setLang,
    getLang: getLang,
    t: t,
    applyDom: applyDom,
    syncLangControls: syncLangControls,
    onChange: onChange
  };

  global.QuantI18n = QuantI18n;
  if (typeof globalThis !== 'undefined' && globalThis !== global) {
    globalThis.QuantI18n = QuantI18n;
  }

  // Auto-initialize cleanly in browser environments without blocking Node unit test sandboxes.
  const doc = _readDoc();
  if (doc && _getFetch()) {
    if (doc.readyState === 'loading' && typeof doc.addEventListener === 'function') {
      doc.addEventListener('DOMContentLoaded', function () {
        init().catch(function () {});
      });
    } else {
      Promise.resolve().then(function () {
        init().catch(function () {});
      });
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
