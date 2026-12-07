// scripts/extract-i18n.mjs
// Scans site/public/*.js and site/public/index.html for hardcoded CJK strings
// and emits a template locale JSON (zh-Hant skeleton) to os.tmpdir()/extracted-i18n.json.
// Also supports `--check` to verify 100% key parity and non-empty strings across all 4 locales/*.json.
// Zero npm dependencies. Node 18+.

import { readdirSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, '..');
const PUBLIC_DIR = join(ROOT, 'site', 'public');
const LOCALES_DIR = join(PUBLIC_DIR, 'locales');
const SUPPORTED_LOCALES = ['zh-Hant', 'en', 'ja', 'zh-Hans'];
const OUT_DIR = tmpdir();
const OUT_FILE = join(OUT_DIR, 'extracted-i18n.json');

const CJK = /[\u4e00-\u9fff]+/;

function collectFromFile(absPath) {
  const text = readFileSync(absPath, 'utf8');
  const found = new Set();
  // Match any run of CJK chars possibly interleaved with ASCII/punctuation/spaces
  // We capture the smallest meaningful segment: sequences containing at least one CJK char.
  const re = /[^\s"'`<>{}=;:,\[\]\(\)]*[\u4e00-\u9fff]+[^\s"'`<>{}=;:,\[\]\(\)]*/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    const s = m[0].trim();
    if (s && CJK.test(s)) found.add(s);
  }
  return found;
}

function flattenLocale(obj, prefix = '', out = new Map()) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    return out;
  }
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

function checkLocales() {
  const maps = new Map();
  const allKeys = new Set();
  const errors = [];

  for (const lang of SUPPORTED_LOCALES) {
    const filePath = join(LOCALES_DIR, `${lang}.json`);
    let parsed;
    try {
      parsed = JSON.parse(readFileSync(filePath, 'utf8'));
    } catch (err) {
      errors.push(`[${lang}] Failed to parse ${filePath}: ${err.message}`);
      continue;
    }
    const flat = flattenLocale(parsed);
    maps.set(lang, flat);
    for (const key of flat.keys()) allKeys.add(key);
  }

  for (const lang of SUPPORTED_LOCALES) {
    const flat = maps.get(lang);
    if (!flat) continue;
    for (const key of allKeys) {
      if (!flat.has(key)) {
        errors.push(`[${lang}] Missing key: ${key}`);
        continue;
      }
      const val = flat.get(key);
      if (typeof val !== 'string' || val.trim().length === 0) {
        errors.push(`[${lang}] Empty or non-string value for key: ${key}`);
      }
    }
  }

  if (errors.length > 0) {
    for (const e of errors) process.stderr.write(`${e}\n`);
    process.stderr.write(`extract-i18n --check: FAILED (${errors.length} issue(s))\n`);
    process.exitCode = 1;
    return;
  }

  process.stdout.write(
    `extract-i18n --check: OK (${allKeys.size} keys verified across ${SUPPORTED_LOCALES.join(', ')})\n`
  );
}

function extractStrings() {
  const strings = new Map(); // value -> { files:Set, count }

  const jsFiles = readdirSync(PUBLIC_DIR).filter((f) => f.endsWith('.js'));
  for (const f of jsFiles) {
    const abs = join(PUBLIC_DIR, f);
    for (const s of collectFromFile(abs)) {
      if (!strings.has(s)) strings.set(s, { files: new Set(), count: 0 });
      const e = strings.get(s);
      e.files.add(f);
      e.count += 1;
    }
  }

  const indexPath = join(PUBLIC_DIR, 'index.html');
  try {
    for (const s of collectFromFile(indexPath)) {
      if (!strings.has(s)) strings.set(s, { files: new Set(), count: 0 });
      const e = strings.get(s);
      e.files.add('index.html');
      e.count += 1;
    }
  } catch {
    /* index.html missing — skip */
  }

  // Build a flat template: key = slugified index, value = original zh-Hant string
  const template = {};
  const meta = {};
  let i = 0;
  for (const [s, info] of strings) {
    i += 1;
    const key = `string_${String(i).padStart(4, '0')}`;
    template[key] = s;
    meta[key] = { files: [...info.files], count: info.count };
  }

  mkdirSync(OUT_DIR, { recursive: true });
  writeFileSync(OUT_FILE, JSON.stringify({ template, meta }, null, 2), 'utf8');

  const total = Object.keys(template).length;
  process.stdout.write(`extract-i18n: ${total} unique CJK strings -> ${OUT_FILE}\n`);
}

function main() {
  const args = process.argv.slice(2);
  if (args.includes('--check')) {
    checkLocales();
    return;
  }
  extractStrings();
}

main();
