/**
 * Zero-dependency unit tests for the Watchlist News pure logic layer.
 * Uses only Node.js built-ins: node:test, node:assert/strict, node:vm, node:fs.
 *
 * Verifies: filterAndCapNewsItems (3-per-symbol cap + co-tag merge,
 * single-symbol uncapped, market/time/major filters), formatRelativeTime,
 * sanitizeExternalUrl, and escapeHtml.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcPath = path.resolve(__dirname, '../site/public/watchlist-news.js');
const source = fs.readFileSync(srcPath, 'utf8');

// Load the IIFE module in a minimal sandbox and capture the WatchlistNews export.
const sandbox = { globalThis: {}, console, Date, URL, Map, Set, Array, Number, String };
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: srcPath });

const {
  filterAndCapNewsItems,
  formatRelativeTime,
  sanitizeExternalUrl,
  escapeHtml,
  describeStaleState,
  resolveNewsTextState
} = sandbox.WatchlistNews;

const NOW = Date.parse('2026-12-05T12:00:00Z');
const hoursAgo = (h) => NOW - h * 3600000;

function item(id, symbols, hours, extra = {}) {
  return {
    id,
    symbol: symbols[0],
    symbols,
    market: extra.market || 'TW',
    publishedAt: hoursAgo(hours),
    isMajor: Boolean(extra.isMajor),
    title: extra.title || `title-${id}`,
    ...extra
  };
}

test('filterAndCapNewsItems caps each symbol to 3 newest in ALL view', () => {
  const items = [];
  // 5 stories for 2330.TW, 2 for NVDA
  for (let i = 0; i < 5; i++) items.push(item(`a${i}`, ['2330.TW'], i + 1));
  for (let i = 0; i < 2; i++) items.push(item(`b${i}`, ['NVDA'], i + 1));

  const out = filterAndCapNewsItems(items, { symbol: 'ALL', days: 7, nowMs: NOW });
  const tw = out.filter((it) => (it.symbols || [it.symbol]).includes('2330.TW'));
  const nv = out.filter((it) => (it.symbols || [it.symbol]).includes('NVDA'));
  assert.equal(tw.length, 3, '2330.TW capped to 3');
  assert.equal(nv.length, 2, 'NVDA keeps its 2 (< 3)');
  // Newest first: the 3 kept TW items are hours 1,2,3
  const twIds = tw.map((it) => it.id);
  assert.ok(twIds.includes('a0') && twIds.includes('a1') && twIds.includes('a2'), `Expected a0,a1,a2 got ${twIds}`);
});

test('filterAndCapNewsItems keeps co-tagged multi-symbol item as one row', () => {
  const items = [
    item('c0', ['2330.TW', 'NVDA'], 1),
    item('c1', ['2330.TW'], 2),
    item('c2', ['2330.TW'], 3),
    item('c3', ['2330.TW'], 4)
  ];
  const out = filterAndCapNewsItems(items, { symbol: 'ALL', days: 7, nowMs: NOW });
  // Co-tagged counts as one row AND counts toward the 2330.TW cap.
  const coTagged = out.filter((it) => it.id === 'c0');
  assert.equal(coTagged.length, 1, 'co-tagged item appears exactly once');
  const twCount = out.filter((it) => (it.symbols || [it.symbol]).includes('2330.TW')).length;
  assert.ok(twCount <= 3, 'co-tag counts toward the per-symbol cap');
});

test('filterAndCapNewsItems removes the cap in single-symbol view', () => {
  const items = [];
  for (let i = 0; i < 6; i++) items.push(item(`a${i}`, ['2330.TW'], i + 1));
  items.push(item('x', ['NVDA'], 1));

  const out = filterAndCapNewsItems(items, { symbol: '2330.TW', days: 7, nowMs: NOW });
  assert.equal(out.length, 6, 'all 6 TW stories returned, uncapped');
  assert.ok(out.every((it) => (it.symbols || [it.symbol]).includes('2330.TW')));
});

test('filterAndCapNewsItems applies market, time window and majorOnly filters', () => {
  const items = [
    item('m1', ['2330.TW'], 2, { market: 'TW', isMajor: true }),
    item('m2', ['0050.TWO'], 5, { market: 'TWO', isMajor: false }),
    item('m3', ['NVDA'], 30, { market: 'US', isMajor: true }),
    item('m4', ['7203.T'], 200, { market: 'JP', isMajor: false }) // outside 7d
  ];

  const tw = filterAndCapNewsItems(items, { market: 'TW', days: 7, nowMs: NOW });
  const twIds = tw.map((it) => it.id);
  assert.ok(twIds.includes('m1') && twIds.length === 1, `Expected only m1, got ${twIds}`);

  const major = filterAndCapNewsItems(items, { market: 'ALL', days: 7, majorOnly: true, nowMs: NOW });
  const majorIds = major.map((it) => it.id).sort();
  assert.ok(majorIds.length === 2 && majorIds.includes('m1') && majorIds.includes('m3'), `Expected m1,m3 got ${majorIds}`);

  const within3d = filterAndCapNewsItems(items, { market: 'ALL', days: 3, nowMs: NOW });
  assert.ok(!within3d.some((it) => it.id === 'm4'), '200h-old item excluded from 3d window');
  assert.ok(within3d.some((it) => it.id === 'm1'));
});

test('formatRelativeTime emits compact fixed-width tokens', () => {
  assert.equal(formatRelativeTime(hoursAgo(0.01), NOW), '剛剛');
  assert.equal(formatRelativeTime(NOW - 5 * 60000, NOW), '5m');
  assert.equal(formatRelativeTime(NOW - 3 * 3600000, NOW), '3h');
  assert.equal(formatRelativeTime(NOW - 2 * 86400000, NOW), '2d');
  assert.equal(formatRelativeTime('not-a-date', NOW), '  --');
});

test('sanitizeExternalUrl allows http/https and rejects dangerous schemes', () => {
  assert.equal(sanitizeExternalUrl('https://example.com/a'), 'https://example.com/a');
  assert.equal(sanitizeExternalUrl('http://example.com/a'), 'http://example.com/a');
  assert.equal(sanitizeExternalUrl('javascript:alert(1)'), '');
  assert.equal(sanitizeExternalUrl('data:text/html,<script>'), '');
  assert.equal(sanitizeExternalUrl(''), '');
  assert.equal(sanitizeExternalUrl(null), '');
});

test('escapeHtml neutralizes script payloads', () => {
  assert.equal(
    escapeHtml('<script>alert("x")</script>'),
    '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;'
  );
  assert.equal(escapeHtml("a & b 'c'"), 'a &amp; b &#39;c&#39;');
  assert.equal(escapeHtml(null), '');
});

test('describeStaleState explains stale cache instead of an empty placeholder', () => {
  const detail = describeStaleState({ staleSymbols: ['2330.TW', '00687B.TWO'], cacheAgeSec: 5000 });
  assert.equal(detail.hasDetail, true);
  assert.equal(detail.symbols, '2330.TW, 00687B.TWO');
  assert.equal(detail.age, '約 83 分鐘前的資料');
  assert.ok(detail.headline.length > 0);
  assert.ok(detail.symbolsLabel.length > 0);
});

test('describeStaleState reports no detail when nothing is stale', () => {
  assert.equal(describeStaleState({}).hasDetail, false);
  assert.equal(describeStaleState({ staleSymbols: [], cacheAgeSec: 0 }).hasDetail, false);
  assert.equal(describeStaleState(null).hasDetail, false);
});

test('describeStaleState uses the injected translation function', () => {
  const tFn = (key, vars) => `X:${key}:${JSON.stringify(vars || {})}`;
  const detail = describeStaleState({ staleSymbols: ['NVDA'], cacheAgeSec: 120 }, tFn);
  assert.equal(detail.headline, 'X:watchlistNews.staleHeadline:{}');
  assert.equal(detail.age, 'X:watchlistNews.staleAge:{"minutes":2}');
  assert.equal(detail.symbols, 'NVDA');
});

test('resolveNewsTextState handles Yahoo empty summary with pre-translated title without blanking', () => {
  const yahooItem = {
    id: 'y1',
    title: '輝達因 AI 需求大漲',
    titleOriginal: 'NVIDIA surges on AI demand',
    summary: '',
    isZhHant: false
  };

  // Initial expanded state: defaults to translated view, no network call needed
  const initial = resolveNewsTextState(yahooItem, undefined, true);
  assert.equal(initial.showOriginal, false);
  assert.equal(initial.hasTranslatedSummary, true);
  assert.equal(initial.needsNetworkTranslation, false);
  assert.equal(initial.displayTitle, '輝達因 AI 需求大漲');
  assert.equal(initial.displaySummary, '輝達因 AI 需求大漲');

  // Toggle to original: shows original title in both header and detail, never blank
  const orig = resolveNewsTextState(yahooItem, { showOriginal: true }, true);
  assert.equal(orig.showOriginal, true);
  assert.equal(orig.displayTitle, 'NVIDIA surges on AI demand');
  assert.equal(orig.displaySummary, 'NVIDIA surges on AI demand');
});

test('resolveNewsTextState handles RSS summary before, during, and after translation', () => {
  const rssItem = {
    id: 'r1',
    title: '輝達財報',
    titleOriginal: 'NVIDIA earnings',
    summary: 'Revenue jumped 94% year over year.',
    isZhHant: false
  };

  // Before translation: shows original summary and requests network translation
  const before = resolveNewsTextState(rssItem, undefined, true);
  assert.equal(before.showOriginal, true);
  assert.equal(before.hasTranslatedSummary, false);
  assert.equal(before.needsNetworkTranslation, true);
  assert.equal(before.displaySummary, 'Revenue jumped 94% year over year.');

  // After successful translation: shows translated summary, can toggle back to original
  const cacheTranslated = {
    translated: true,
    attempted: true,
    translatedText: '營收年增 94%。',
    showOriginal: false
  };
  const after = resolveNewsTextState(rssItem, cacheTranslated, true);
  assert.equal(after.showOriginal, false);
  assert.equal(after.needsNetworkTranslation, false);
  assert.equal(after.displayTitle, '輝達財報');
  assert.equal(after.displaySummary, '營收年增 94%。');

  const toggledBack = resolveNewsTextState(rssItem, { ...cacheTranslated, showOriginal: true }, true);
  assert.equal(toggledBack.showOriginal, true);
  assert.equal(toggledBack.displayTitle, 'NVIDIA earnings');
  assert.equal(toggledBack.displaySummary, 'Revenue jumped 94% year over year.');
});

test('resolveNewsTextState prevents infinite loop and blanking on failed translation', () => {
  const item = {
    id: 'f1',
    title: 'Apple launches M5',
    titleOriginal: 'Apple launches M5',
    summary: 'Apple announced new silicon today.',
    isZhHant: false
  };
  const failedCache = {
    loading: false,
    translated: false,
    attempted: true,
    showOriginal: false // even if toggled, never blanks out
  };
  const state = resolveNewsTextState(item, failedCache, true);
  assert.equal(state.needsNetworkTranslation, false);
  assert.equal(state.displaySummary, 'Apple announced new silicon today.');
});

test('resolveNewsTextState skips translation for pure zh-Hant items', () => {
  const zhItem = {
    id: 'z1',
    title: '台積電法說會報喜',
    titleOriginal: '台積電法說會報喜',
    summary: '資本支出維持高檔。',
    isZhHant: true
  };
  const state = resolveNewsTextState(zhItem, undefined, true);
  assert.equal(state.needsNetworkTranslation, false);
  assert.equal(state.displaySummary, '資本支出維持高檔。');
});