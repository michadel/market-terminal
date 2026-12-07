/**
 * Zero-dependency unit tests for QuantI18n (site/public/i18n.js).
 * Uses only Node.js built-ins: node:test, node:assert/strict, node:vm, node:fs.
 *
 * Verifies: normalizeLang, detectInitialLang, resolveKey, interpolate,
 * fallback resolution (active -> zh-Hant -> explicit fallback -> key),
 * safe DOM updates (textContent/setAttribute, never innerHTML), and onChange.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcPath = path.resolve(__dirname, '../site/public/i18n.js');
const source = fs.readFileSync(srcPath, 'utf8');

function loadQuantI18n(extraGlobals = {}) {
  const sandbox = {
    globalThis: {},
    console,
    URLSearchParams,
    Map,
    Set,
    Array,
    Number,
    String,
    Object,
    Promise,
    encodeURIComponent,
    decodeURIComponent,
    ...extraGlobals
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: srcPath });
  return sandbox.QuantI18n;
}

const QuantI18n = loadQuantI18n();
const {
  SUPPORTED_LANGS,
  DEFAULT_LANG,
  LANG_LABELS,
  normalizeLang,
  detectInitialLang,
  resolveKey,
  interpolate
} = QuantI18n;

// ── Locale dictionary coverage guards ────────────────────────────────────────
// Load the four dictionaries and verify that (1) every data-i18n* key used in
// index.html, and (2) every t()-referenced key in the JS modules, resolves in
// ALL four locales; and (3) no CJK dictionary is contaminated with kana.
const PUBLIC_DIR = path.resolve(__dirname, '../site/public');
const LANG_LIST = ['zh-Hant', 'en', 'ja', 'zh-Hans'];
const dicts = Object.fromEntries(
  LANG_LIST.map((lang) => [lang, JSON.parse(fs.readFileSync(path.join(PUBLIC_DIR, 'locales', `${lang}.json`), 'utf8'))])
);

function dictResolve(dict, key) {
  if (Object.prototype.hasOwnProperty.call(dict, key) && typeof dict[key] === 'string') return dict[key];
  const parts = key.split('.');
  let cur = dict;
  for (const part of parts) {
    if (!cur || typeof cur !== 'object' || !Object.prototype.hasOwnProperty.call(cur, part)) return undefined;
    cur = cur[part];
  }
  return typeof cur === 'string' ? cur : undefined;
}

function collectHtmlI18nKeys(html) {
  const keys = new Set();
  const re = /data-i18n(?:-placeholder|-title|-aria-label)?="([A-Za-z0-9_.-]+)"/g;
  let m;
  while ((m = re.exec(html)) !== null) keys.add(m[1]);
  return keys;
}

function collectJsReferencedKeys() {
  const keys = new Set();
  const files = ['app.js', 'charts.js', 'data.js', 'portfolio-ui.js', 'watchlist-news.js', 'portfolio-engine.js', 'index.html'];
  const re = /(?:\b(?:_?t|tr)\s*\(\s*|titleKey:\s*|statusKey\s*[:=]\s*|data-i18n(?:-placeholder|-title|-aria-label)?=")(['"])([A-Za-z0-9_.-]+)\1/g;
  for (const f of files) {
    const src = fs.readFileSync(path.join(PUBLIC_DIR, f), 'utf8');
    let m;
    while ((m = re.exec(src)) !== null) {
      if (/^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z0-9_-]+)+$/.test(m[2])) keys.add(m[2]);
    }
  }
  return keys;
}

test('every data-i18n key in index.html resolves in all four locale dictionaries', () => {
  const html = fs.readFileSync(path.join(PUBLIC_DIR, 'index.html'), 'utf8');
  const missing = [];
  for (const key of collectHtmlI18nKeys(html)) {
    for (const lang of LANG_LIST) {
      if (dictResolve(dicts[lang], key) === undefined) missing.push(`${key} (${lang})`);
    }
  }
  assert.equal(missing.length, 0, `missing locale keys: ${missing.join(', ')}`);
});

test('every t()-referenced key across UI modules resolves in all four locale dictionaries', () => {
  const missing = [];
  for (const key of collectJsReferencedKeys()) {
    for (const lang of LANG_LIST) {
      if (dictResolve(dicts[lang], key) === undefined) missing.push(`${key} (${lang})`);
    }
  }
  assert.equal(missing.length, 0, `missing locale keys: ${missing.join(', ')}`);
});

test('zh-Hant / en / zh-Hans dictionaries contain no kana contamination', () => {
  // Kana letters only (exclude the middle dot U+30FB and prolonged mark U+30FC,
  // which are legitimate separators in zh-Hant text).
  const kana = /[\u3041-\u3096\u30A1-\u30FA]/;
  const offenders = [];
  for (const lang of ['zh-Hant', 'en', 'zh-Hans']) {
    const flat = [];
    (function walk(obj, prefix) {
      for (const [k, v] of Object.entries(obj)) {
        const key = prefix ? `${prefix}.${k}` : k;
        if (typeof v === 'string') flat.push([key, v]);
        else if (v && typeof v === 'object') walk(v, key);
      }
    })(dicts[lang], '');
    for (const [key, value] of flat) {
      if (kana.test(value)) offenders.push(`${lang}:${key}=${value}`);
    }
  }
  assert.equal(offenders.length, 0, `kana found in non-ja dictionaries: ${offenders.slice(0, 10).join('; ')}`);
});

test('exports supported languages, default lang, and native labels', () => {
  assert.deepEqual([...SUPPORTED_LANGS], ['zh-Hant', 'en', 'ja', 'zh-Hans']);
  assert.equal(DEFAULT_LANG, 'zh-Hant');
  assert.equal(LANG_LABELS['zh-Hant'], '繁體中文');
  assert.equal(LANG_LABELS.en, 'English');
  assert.equal(LANG_LABELS.ja, '日本語');
  assert.equal(LANG_LABELS['zh-Hans'], '简体中文');
});

test('normalizeLang maps Traditional, Simplified, Japanese, English variants and rejects invalid', () => {
  assert.equal(normalizeLang('zh-Hant'), 'zh-Hant');
  assert.equal(normalizeLang('zh-TW'), 'zh-Hant');
  assert.equal(normalizeLang('zh_hk'), 'zh-Hant');
  assert.equal(normalizeLang('zh-MO'), 'zh-Hant');
  assert.equal(normalizeLang('zh-Hant-TW'), 'zh-Hant');
  assert.equal(normalizeLang('zh'), 'zh-Hant');

  assert.equal(normalizeLang('zh-Hans'), 'zh-Hans');
  assert.equal(normalizeLang('zh-CN'), 'zh-Hans');
  assert.equal(normalizeLang('zh_SG'), 'zh-Hans');
  assert.equal(normalizeLang('zh-Hans-CN'), 'zh-Hans');

  assert.equal(normalizeLang('ja'), 'ja');
  assert.equal(normalizeLang('ja-JP'), 'ja');

  assert.equal(normalizeLang('en'), 'en');
  assert.equal(normalizeLang('en-US'), 'en');
  assert.equal(normalizeLang('en-GB'), 'en');

  assert.equal(normalizeLang('fr'), null);
  assert.equal(normalizeLang('de-DE'), null);
  assert.equal(normalizeLang(''), null);
  assert.equal(normalizeLang(null), null);
  assert.equal(normalizeLang(123), null);
});

test('detectInitialLang enforces precedence: ?lang= > preferredLang > navigator.language > zh-Hant', () => {
  assert.equal(
    detectInitialLang({
      urlSearch: '?foo=1&lang=ja',
      storedLang: 'en',
      navigatorLang: 'zh-TW'
    }),
    'ja'
  );

  assert.equal(
    detectInitialLang({
      urlSearch: '?lang=fr',
      storedLang: 'zh-CN',
      navigatorLang: 'en-US'
    }),
    'zh-Hans'
  );

  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: 'en-GB' }),
    'en'
  );
  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: 'zh-TW' }),
    'zh-Hant'
  );
  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: 'zh-CN' }),
    'zh-Hans'
  );
  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: 'ja' }),
    'ja'
  );
  // Non-zh/ja navigator language defaults to 'en'
  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: 'fr-FR' }),
    'en'
  );
  assert.equal(
    detectInitialLang({ urlSearch: '', storedLang: null, navigatorLang: '' }),
    'zh-Hant'
  );
});

test('resolveKey resolves nested dot-separated keys and returns undefined when missing', () => {
  const dict = {
    app: { title: 'Cross-Asset Decision Terminal' },
    portfolio: { totalValue: 'Total value', nested: { deep: 'OK' } }
  };

  assert.equal(resolveKey(dict, 'app.title'), 'Cross-Asset Decision Terminal');
  assert.equal(resolveKey(dict, 'portfolio.totalValue'), 'Total value');
  assert.equal(resolveKey(dict, 'portfolio.nested.deep'), 'OK');
  assert.equal(resolveKey(dict, 'portfolio.missing'), undefined);
  assert.equal(resolveKey(dict, 'portfolio'), undefined);
  assert.equal(resolveKey(null, 'app.title'), undefined);
  assert.equal(resolveKey(dict, ''), undefined);
});

test('interpolate substitutes placeholders safely without evaluating HTML', () => {
  assert.equal(interpolate('Added {symbol}', { symbol: '2330.TW' }), 'Added 2330.TW');
  assert.equal(
    interpolate('Add failed: {reason} ({symbol})', { reason: '<img src=x onerror=alert(1)>', symbol: 'NVDA' }),
    'Add failed: <img src=x onerror=alert(1)> (NVDA)'
  );
  assert.equal(interpolate('Keep {unknown}', { symbol: 'NVDA' }), 'Keep {unknown}');
  assert.equal(interpolate('Plain text'), 'Plain text');
  assert.equal(interpolate(null, { a: 1 }), '');
});

test('t() falls back active -> zh-Hant -> explicit fallback -> raw key and setLang persists + emits', async () => {
  const storageMap = new Map();
  const dispatched = [];
  const fetchCalls = [];
  const zhHantDict = {
    app: { title: '跨資產決策終端' },
    watchlist: { addSuccess: '已加入 {symbol}' },
    onlyZh: '僅繁中'
  };
  const enDict = {
    app: { title: 'Cross-Asset Decision Terminal' },
    watchlist: { addSuccess: 'Added {symbol}' }
  };

  function makeFakeEl(attrs = {}) {
    const map = new Map(Object.entries(attrs));
    let text = '';
    const classes = new Set();
    return {
      getAttribute: (k) => (map.has(k) ? map.get(k) : null),
      setAttribute: (k, v) => map.set(k, String(v)),
      get textContent() {
        return text;
      },
      set textContent(v) {
        text = String(v);
      },
      set innerHTML(_v) {
        throw new Error('innerHTML must NEVER be assigned by QuantI18n');
      },
      classList: {
        toggle: (cls, force) => (force ? classes.add(cls) : classes.delete(cls)),
        contains: (cls) => classes.has(cls)
      }
    };
  }

  const textEl = makeFakeEl({ 'data-i18n': 'app.title' });
  const phEl = makeFakeEl({ 'data-i18n-placeholder': 'watchlist.addSuccess' });
  const langBtnEn = makeFakeEl({ 'data-lang-val': 'en' });
  const langBtnZh = makeFakeEl({ 'data-lang-val': 'zh-Hant' });

  const fakeDocument = {
    title: '',
    readyState: 'complete',
    documentElement: { lang: 'zh-Hant', dataset: {} },
    getElementById: () => null,
    addEventListener: () => {},
    dispatchEvent: (ev) => dispatched.push(ev),
    querySelectorAll: (sel) => {
      if (sel === '[data-i18n]') return [textEl];
      if (sel === '[data-i18n-placeholder]') return [phEl];
      if (sel === '[data-lang-val]') return [langBtnZh, langBtnEn];
      return [];
    }
  };

  function CustomEventMock(type, init) {
    this.type = type;
    this.detail = init?.detail;
    this.bubbles = Boolean(init?.bubbles);
  }

  const i18n = loadQuantI18n({
    document: fakeDocument,
    CustomEvent: CustomEventMock,
    localStorage: {
      getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
      setItem: (k, v) => storageMap.set(k, String(v))
    },
    fetch: async (url) => {
      fetchCalls.push(url);
      if (url.includes('zh-Hant.json')) {
        return { ok: true, status: 200, json: async () => zhHantDict };
      }
      if (url.includes('en.json')) {
        return { ok: true, status: 200, json: async () => enDict };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }
  });

  const events = [];
  const off = i18n.onChange((lang) => events.push(lang));

  await i18n.setLang('en');

  assert.equal(i18n.getLang(), 'en');
  assert.equal(storageMap.get('preferredLang'), 'en');
  assert.equal(fakeDocument.documentElement.lang, 'en');
  assert.equal(fakeDocument.documentElement.dataset.lang, 'en');
  assert.equal(fakeDocument.title, 'Cross-Asset Decision Terminal');
  assert.equal(textEl.textContent, 'Cross-Asset Decision Terminal');
  assert.equal(langBtnEn.classList.contains('active'), true);
  assert.equal(langBtnEn.getAttribute('aria-pressed'), 'true');
  assert.equal(langBtnZh.classList.contains('active'), false);
  assert.equal(langBtnZh.getAttribute('aria-pressed'), 'false');
  assert.deepEqual(events, ['en']);
  assert.equal(dispatched.at(-1)?.type, 'quant:langchange');
  assert.equal(dispatched.at(-1)?.detail?.lang, 'en');
  assert.ok(fetchCalls.some((u) => u === './locales/en.json'));

  // Active -> zh-Hant fallback -> explicit fallback -> raw key
  assert.equal(i18n.t('watchlist.addSuccess', { symbol: 'NVDA' }), 'Added NVDA');
  assert.equal(i18n.t('onlyZh'), '僅繁中');
  assert.equal(i18n.t('missing.key', undefined, 'Explicit Fallback'), 'Explicit Fallback');
  assert.equal(i18n.t('missing.key'), 'missing.key');

  off();
  await i18n.setLang('zh-Hant');
  assert.deepEqual(events, ['en']);
});

function flattenLocale(obj, prefix = '', out = new Map()) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return out;
  for (const [k, v] of Object.entries(obj)) {
    const fullKey = prefix ? `${prefix}.${k}` : k;
    if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
      flattenLocale(v, fullKey, out);
    } else {
      out.set(fullKey, v);
    }
  }
  return out;
}

function extractPlaceholders(str) {
  const vars = new Set();
  const re = /\{([A-Za-z0-9_.-]+)\}/g;
  let m;
  while ((m = re.exec(String(str))) !== null) {
    vars.add(m[1]);
  }
  return [...vars].sort();
}

test('all 4 locale JSON files have 100% key parity, non-empty strings, and identical placeholders', () => {
  const localesDir = path.resolve(__dirname, '../site/public/locales');
  const flatByLang = new Map();
  const allKeys = new Set();

  for (const lang of SUPPORTED_LANGS) {
    const raw = fs.readFileSync(path.join(localesDir, `${lang}.json`), 'utf8');
    const parsed = JSON.parse(raw);
    assert.ok(parsed && typeof parsed === 'object' && !Array.isArray(parsed), `${lang}.json must be an object`);
    const flat = flattenLocale(parsed);
    flatByLang.set(lang, flat);
    for (const key of flat.keys()) allKeys.add(key);
  }

  assert.ok(allKeys.size >= 600, `Expected expanded locale keys, got ${allKeys.size}`);

  const baseLang = 'zh-Hant';
  const baseFlat = flatByLang.get(baseLang);

  for (const lang of SUPPORTED_LANGS) {
    const flat = flatByLang.get(lang);
    assert.equal(flat.size, allKeys.size, `${lang}.json key count (${flat.size}) must match total (${allKeys.size})`);
    for (const key of allKeys) {
      assert.ok(flat.has(key), `[${lang}] missing key: ${key}`);
      const val = flat.get(key);
      assert.equal(typeof val, 'string', `[${lang}] ${key} must be a string`);
      assert.ok(val.trim().length > 0, `[${lang}] ${key} must not be empty`);

      if (lang !== baseLang) {
        const expectedVars = extractPlaceholders(baseFlat.get(key));
        const actualVars = extractPlaceholders(val);
        assert.deepEqual(
          actualVars,
          expectedVars,
          `[${lang}] placeholder mismatch for ${key}: expected ${JSON.stringify(expectedVars)}, got ${JSON.stringify(actualVars)}`
        );
      }
    }
  }
});

test('real locale dictionaries resolve portfolio/watchlistNews keys and preserve WatchlistNews.formatRelativeTime with tFn', async () => {
  const localesDir = path.resolve(__dirname, '../site/public/locales');
  const dicts = {};
  for (const lang of SUPPORTED_LANGS) {
    dicts[lang] = JSON.parse(fs.readFileSync(path.join(localesDir, `${lang}.json`), 'utf8'));
  }

  const i18n = loadQuantI18n({
    fetch: async (url) => {
      for (const lang of SUPPORTED_LANGS) {
        if (url.includes(`${lang}.json`)) {
          return { ok: true, status: 200, json: async () => dicts[lang] };
        }
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }
  });

  await i18n.setLang('zh-Hant');
  assert.equal(i18n.t('portfolio.totalAssetsTwd'), '總資產 (TWD)');
  assert.equal(i18n.t('watchlistNews.matchedCount', { count: 4 }), '4 則');

  await i18n.setLang('en');
  assert.equal(i18n.t('portfolio.totalAssetsTwd'), 'Total Assets (TWD)');
  assert.equal(i18n.t('watchlistNews.matchedCount', { count: 4 }), '4 items');
  // Missing key falls back to explicit fallback then key
  assert.equal(i18n.t('portfolio.nonExistentKey', undefined, 'Fallback Text'), 'Fallback Text');
  assert.equal(i18n.t('portfolio.nonExistentKey'), 'portfolio.nonExistentKey');

  // Verify WatchlistNews.formatRelativeTime integrates cleanly with QuantI18n.t
  const wnPath = path.resolve(__dirname, '../site/public/watchlist-news.js');
  const wnSource = fs.readFileSync(wnPath, 'utf8');
  const wnSandbox = { globalThis: {}, console, Date, URL, Map, Set, Array, Number, String };
  wnSandbox.globalThis = wnSandbox;
  vm.createContext(wnSandbox);
  vm.runInContext(wnSource, wnSandbox, { filename: wnPath });

  const now = Date.parse('2026-12-05T12:00:00Z');
  assert.equal(wnSandbox.WatchlistNews.formatRelativeTime(now - 20000, now, i18n.t), 'Just now');
  await i18n.setLang('ja');
  assert.equal(wnSandbox.WatchlistNews.formatRelativeTime(now - 20000, now, i18n.t), dicts.ja.watchlistNews.justNow);
});
