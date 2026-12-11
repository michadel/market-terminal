/**
 * Coherent Quant Market Engine
 * - 480 daily OHLCV bars -> aggregated weekly bars
 * - Week-to-date (weekChgPct) & Month-to-date (monthChgPct)
 * - SMA, EMA, Bollinger Bands (20,2), VWAP(20), RSI(14)
 * - Quantitative metrics (HV20/60, ATR14, VWAP Z, 120D Rank, Skew, Kurtosis)
 * - 500-path GBM Monte Carlo + terminal histogram
 */
(function (global) {
  'use strict';

  function _tr(key, vars, fb) {
    if (global.QuantI18n && typeof global.QuantI18n.t === 'function') {
      return global.QuantI18n.t(key, vars, fb);
    }
    if (typeof vars === 'string' && fb === undefined) return vars;
    return typeof fb === 'string' ? fb : String(key || '');
  }

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function gaussian(rng) {
    const u1 = Math.max(1e-7, rng());
    const u2 = rng();
    return Math.sqrt(-2.0 * Math.log(u1)) * Math.cos(2.0 * Math.PI * u2);
  }

  function getTradingDates(count) {
    const dates = [];
    const cur = new Date(2026, 10, 27); // 2026-11-27
    while (dates.length < count) {
      const day = cur.getDay();
      if (day !== 0 && day !== 6) {
        dates.push(new Date(cur));
      }
      cur.setDate(cur.getDate() - 1);
    }
    dates.reverse();
    return dates;
  }

  function formatDateISO(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  function generateDailyAndWeekly(cfg) {
    const totalDays = 1300; // ~5.2 years daily + ~265 weekly
    const rng = mulberry32(cfg.seed + 101);
    const dates = getTradingDates(totalDays);
    const dt = 1 / 252;
    const stepVol = cfg.annualVol * Math.sqrt(dt);
    const stepDrift = cfg.annualDrift * dt;

    let price = cfg.targetSpot * Math.exp(-stepDrift * totalDays * 0.72);
    const dailyAll = [];

    for (let i = 0; i < totalDays; i++) {
      const shock = gaussian(rng);
      const regimeWave = Math.sin(i * 0.055) * 0.32 + Math.cos(i * 0.019) * 0.2;
      const ret = stepDrift + stepVol * (shock + regimeWave * 0.22);

      const open = price;
      const close = open * Math.exp(ret);
      const bodyHi = Math.max(open, close);
      const bodyLo = Math.min(open, close);
      const wickScale = Math.abs(stepVol) * (0.3 + rng() * 0.85);
      const high = bodyHi * (1 + wickScale * (0.35 + rng() * 0.65));
      const low = bodyLo * (1 - wickScale * (0.35 + rng() * 0.65));

      const volShock = 0.65 + Math.abs(shock) * 0.58 + rng() * 0.42;
      const volume = Math.round(cfg.avgVol * volShock);

      dailyAll.push({
        dateObj: dates[i],
        date: formatDateISO(dates[i]),
        open,
        high,
        low,
        close,
        volume
      });
      price = close;
    }

    const ratio = cfg.targetSpot / dailyAll[dailyAll.length - 1].close;
    for (let i = 0; i < dailyAll.length; i++) {
      const b = dailyAll[i];
      b.open *= ratio;
      b.high *= ratio;
      b.low *= ratio;
      b.close *= ratio;
    }

    const weekly = [];
    let currentWeekKey = null;
    let bucket = null;

    for (let i = 0; i < dailyAll.length; i++) {
      const b = dailyAll[i];
      const d = b.dateObj;
      const dayOfWeek = d.getDay();
      const monday = new Date(d);
      monday.setDate(d.getDate() - (dayOfWeek - 1));
      const wKey = formatDateISO(monday);

      if (wKey !== currentWeekKey) {
        if (bucket) weekly.push(bucket);
        currentWeekKey = wKey;
        bucket = {
          date: b.date,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume
        };
      } else {
        bucket.date = b.date;
        bucket.high = Math.max(bucket.high, b.high);
        bucket.low = Math.min(bucket.low, b.low);
        bucket.close = b.close;
        bucket.volume += b.volume;
      }
    }
    if (bucket) weekly.push(bucket);

    const daily = dailyAll.map(({ date, open, high, low, close, volume }) => ({
      date,
      open,
      high,
      low,
      close,
      volume
    }));

    const monthly = aggregateMonthlyFromDaily(daily);

    return { daily, weekly, monthly };
  }

  function calcEMA(values, period) {
    const out = new Array(values.length).fill(null);
    if (!values.length || period < 1) return out;
    const k = 2 / (period + 1);
    let sum = 0;
    let count = 0;
    let ema = null;
    for (let i = 0; i < values.length; i++) {
      const v = values[i];
      if (v === null || v === undefined || !Number.isFinite(v)) continue;
      if (ema === null) {
        sum += v;
        count++;
        if (count === period) {
          ema = sum / period;
          out[i] = ema;
        }
      } else {
        ema = v * k + ema * (1 - k);
        out[i] = ema;
      }
    }
    return out;
  }

  function calcMACD(bars, fast = 12, slow = 26, signal = 9) {
    const closes = bars.map((b) => b.close);
    const emaFast = calcEMA(closes, fast);
    const emaSlow = calcEMA(closes, slow);
    const dif = bars.map((_, i) =>
      emaFast[i] !== null && emaSlow[i] !== null ? emaFast[i] - emaSlow[i] : null
    );
    const dea = calcEMA(dif, signal);
    const hist = bars.map((_, i) =>
      dif[i] !== null && dea[i] !== null ? dif[i] - dea[i] : null
    );
    return { dif, dea, hist };
  }

  function calcATR(bars, period = 14) {
    const out = new Array(bars.length).fill(null);
    if (!bars.length) return out;
    const trs = new Array(bars.length).fill(0);
    trs[0] = bars[0].high - bars[0].low;
    for (let i = 1; i < bars.length; i++) {
      const b = bars[i];
      const pc = bars[i - 1].close;
      trs[i] = Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
    }
    if (bars.length < period) {
      let sum = 0;
      for (let i = 0; i < bars.length; i++) {
        sum += trs[i];
        out[i] = sum / (i + 1);
      }
      return out;
    }
    let rma = 0;
    for (let i = 0; i < period; i++) {
      rma += trs[i];
      out[i] = rma / (i + 1);
    }
    rma /= period;
    out[period - 1] = rma;
    for (let i = period; i < bars.length; i++) {
      rma = (rma * (period - 1) + trs[i]) / period;
      out[i] = rma;
    }
    return out;
  }

  function calcLiquidityHunter(bars, swingLen = 5) {
    const n = bars.length;
    const signals = [];
    if (n < swingLen * 2 + 2) return signals;

    let lastHigh = null;
    let lastLow = null;

    for (let i = swingLen * 2; i < n; i++) {
      const p = i - swingLen;
      const candHi = bars[p].high;
      const candLo = bars[p].low;

      let isPivotHi = true;
      let isPivotLo = true;
      for (let k = p - swingLen; k <= p + swingLen; k++) {
        if (k === p) continue;
        if (k < p) {
          if (bars[k].high > candHi) isPivotHi = false;
          if (bars[k].low < candLo) isPivotLo = false;
        } else {
          if (bars[k].high >= candHi) isPivotHi = false;
          if (bars[k].low <= candLo) isPivotLo = false;
        }
        if (!isPivotHi && !isPivotLo) break;
      }

      if (isPivotHi) lastHigh = candHi;
      if (isPivotLo) lastLow = candLo;

      const b = bars[i];
      const buySweep = lastLow !== null && b.low < lastLow && b.close > lastLow;
      const sellSweep = lastHigh !== null && b.high > lastHigh && b.close < lastHigh;

      if (buySweep) {
        signals.push({
          index: i,
          date: b.date,
          type: 'buy',
          price: b.low,
          sweptLevel: lastLow
        });
      }
      if (sellSweep) {
        signals.push({
          index: i,
          date: b.date,
          type: 'sell',
          price: b.high,
          sweptLevel: lastHigh
        });
      }
    }
    return signals;
  }

  function calcVolumeProfileAndSR(bars, opts = {}) {
    const {
      lookback = 220,
      rows = 48,
      swingLen = 5,
      srchAtr = 1.2,
      nodeMin = 0.08,
      evidMin = 0.22,
      pullMax = 0.85,
      scoreMin = 30,
      maxLvl = 8,
      mergeAtr = 0.22,
      breakAtr = 0.10,
      tick = 0.01
    } = opts;

    const n = bars.length;
    if (!n) return { profile: null, levels: [] };

    const clip = (x) => Math.max(0, Math.min(1, x));
    const minTick = tick > 0 ? tick : 0.01;
    const VOL_LEN = 40;
    const ABS_RAD = Math.min(3, swingLen);
    const PIV_VOL_X = 2.2;
    const ABS_BODY_MAX = 0.40;
    const ABS_VOL_X = 1.5;

    const avgVol = calcVolSMA(bars, VOL_LEN);
    const atr = calcATR(bars, 14);

    const buildProfile = (newestIdx, oldestIdx) => {
      let lo = bars[newestIdx].low;
      let hi = bars[newestIdx].high;
      for (let i = oldestIdx; i <= newestIdx; i++) {
        if (bars[i].low < lo) lo = bars[i].low;
        if (bars[i].high > hi) hi = bars[i].high;
      }
      const span = Math.max(hi - lo, minTick * rows);
      const bot = lo - (span - (hi - lo)) * 0.5;
      const step = span / rows;
      const tot = new Float64Array(rows);
      const buy = new Float64Array(rows);

      for (let i = oldestIdx; i <= newestIdx; i++) {
        const b = bars[i];
        const l = b.low;
        const h = b.high;
        const r = h - l;
        const v = Math.max(b.volume || 0, 0);
        const bf = r > 0 ? clip((b.close - l) / r) : 0.5;
        const r0 = Math.max(0, Math.min(rows - 1, Math.floor((l - bot) / step)));
        const r1 = Math.max(0, Math.min(rows - 1, Math.floor((h - bot) / step)));
        for (let j = r0; j <= r1; j++) {
          const rl = bot + j * step;
          const ov = r > 0 ? Math.max(0, Math.min(h, rl + step) - Math.max(l, rl)) : step;
          const frac = r > 0 ? ov / r : 1.0;
          if (frac > 0) {
            const av = v * frac;
            tot[j] += av;
            buy[j] += av * bf;
          }
        }
      }
      return { bot, step, tot, buy };
    };

    const pivotFeatures = (pIdx, supp) => {
      const vb = avgVol[pIdx] || bars[pIdx].volume || 1;
      const vr = vb > 0 ? (bars[pIdx].volume || 0) / vb : 1.0;
      const vSc = clip((vr - 0.8) / (PIV_VOL_X - 0.8));
      const pr = Math.max(bars[pIdx].high - bars[pIdx].low, minTick);
      const wick = supp
        ? Math.min(bars[pIdx].open, bars[pIdx].close) - bars[pIdx].low
        : bars[pIdx].high - Math.max(bars[pIdx].open, bars[pIdx].close);
      const wSc = clip((wick / pr) / 0.50);
      let absSc = 0;
      for (let k = pIdx - ABS_RAD; k <= pIdx + ABS_RAD; k++) {
        if (k < 0 || k >= n) continue;
        const b = bars[k];
        const cr = Math.max(b.high - b.low, minTick);
        const v = Math.max(b.volume || 0, 0);
        const base = avgVol[k] || v || 1;
        const vRat = base > 0 ? v / base : 1.0;
        const bRat = Math.abs(b.close - b.open) / cr;
        const small = clip((ABS_BODY_MAX - bRat) / ABS_BODY_MAX);
        const av = clip((vRat - 1.0) / (ABS_VOL_X - 1.0));
        absSc = Math.max(absSc, Math.sqrt(small * av));
      }
      return { vSc, wSc, absSc };
    };

    const profileNode = (raw, supp, atrP, prof) => {
      const { bot, step, tot, buy } = prof;
      let mx = 0.0000001;
      for (let r = 0; r < rows; r++) {
        if (tot[r] > mx) mx = tot[r];
      }
      const rad = Math.max(atrP * srchAtr, step * 2.0);
      let bestP = raw;
      let bestE = -1.0;
      let bestS = 0.0;

      for (let r = 0; r < rows; r++) {
        const p = bot + (r + 0.5) * step;
        const d = Math.abs(p - raw);
        if (d <= rad) {
          const rv = tot[r];
          const str = rv / mx;
          const lv = r > 0 ? tot[r - 1] : rv;
          const rv2 = r < rows - 1 ? tot[r + 1] : rv;
          const nAvg = Math.max((lv + rv2) * 0.5, mx * 0.01);
          const pk = clip((rv / nAvg - 0.85) / 0.65);
          const bSh = rv > 0 ? clip(buy[r] / rv) : 0.5;
          const dir = supp ? bSh : 1.0 - bSh;
          const prox = 1.0 - d / rad;
          const e = 0.50 * str + 0.20 * pk + 0.20 * dir + 0.10 * prox;
          if (e > bestE) {
            bestE = e;
            bestP = p;
            bestS = str;
          }
        }
      }
      return { node: bestP, evid: Math.max(bestE, 0.0), nStr: bestS };
    };

    const lvls = [];
    const startIdx = Math.max(swingLen * 2, VOL_LEN + swingLen * 2 + 5);

    const storeLevel = (p, raw, node, evid, nStr, supp, sc, bornIndex, atrP) => {
      const tol = Math.max(atrP * mergeAtr, minTick);
      let id = -1;
      let bestDist = Infinity;
      for (let j = 0; j < lvls.length; j++) {
        if (lvls[j].supp === supp) {
          const dist = Math.abs(lvls[j].p - p);
          if (dist <= tol && dist < bestDist) {
            bestDist = dist;
            id = j;
          }
        }
      }
      if (id >= 0) {
        if (sc > lvls[id].sc) {
          lvls[id] = { p, sc, raw, node, evid, nStr, supp, bornIndex };
        }
      } else {
        lvls.push({ p, sc, raw, node, evid, nStr, supp, bornIndex });
      }
    };

    for (let i = startIdx; i < n; i++) {
      const pIdx = i - swingLen;
      const candHi = bars[pIdx].high;
      const candLo = bars[pIdx].low;
      let isPh = true;
      let isPl = true;
      for (let k = pIdx - swingLen; k <= pIdx + swingLen; k++) {
        if (k === pIdx) continue;
        if (k < pIdx) {
          if (bars[k].high > candHi) isPh = false;
          if (bars[k].low < candLo) isPl = false;
        } else {
          if (bars[k].high >= candHi) isPh = false;
          if (bars[k].low <= candLo) isPl = false;
        }
        if (!isPh && !isPl) break;
      }

      if (isPl || isPh) {
        const winBars = Math.max(1, Math.min(lookback, pIdx + 1));
        const oldestIdx = Math.max(0, pIdx - winBars + 1);
        const prof = buildProfile(pIdx, oldestIdx);
        const atrP = Math.max(atr[pIdx] || minTick, minTick);

        if (isPl) {
          const { node, evid, nStr } = profileNode(candLo, true, atrP, prof);
          const { vSc, wSc, absSc } = pivotFeatures(pIdx, true);
          const ok = nStr >= nodeMin && evid >= evidMin;
          const pull = ok ? pullMax * clip(evid / 0.65) : 0;
          const p = candLo + (node - candLo) * pull;
          const sc = 100 * (0.50 * evid + 0.20 * absSc + 0.15 * vSc + 0.15 * wSc);
          if (ok && sc >= scoreMin) {
            storeLevel(p, candLo, node, evid, nStr, true, sc, pIdx, atrP);
          }
        }

        if (isPh) {
          const { node, evid, nStr } = profileNode(candHi, false, atrP, prof);
          const { vSc, wSc, absSc } = pivotFeatures(pIdx, false);
          const ok = nStr >= nodeMin && evid >= evidMin;
          const pull = ok ? pullMax * clip(evid / 0.65) : 0;
          const p = candHi + (node - candHi) * pull;
          const sc = 100 * (0.50 * evid + 0.20 * absSc + 0.15 * vSc + 0.15 * wSc);
          if (ok && sc >= scoreMin) {
            storeLevel(p, candHi, node, evid, nStr, false, sc, pIdx, atrP);
          }
        }
      }

      const buf = Math.max((atr[i] || 0) * breakAtr, 0);
      const cl = bars[i].close;
      for (let j = lvls.length - 1; j >= 0; j--) {
        const lv = lvls[j];
        const broken = lv.supp ? cl < lv.p - buf : cl > lv.p + buf;
        if (broken) lvls.splice(j, 1);
      }

      while (lvls.length > maxLvl) {
        let weakIdx = 0;
        for (let j = 1; j < lvls.length; j++) {
          if (lvls[j].sc < lvls[weakIdx].sc) weakIdx = j;
        }
        lvls.splice(weakIdx, 1);
      }
    }

    const dispBars = Math.max(1, Math.min(lookback, n));
    const finalProf = buildProfile(n - 1, n - dispBars);
    let maxVol = 0;
    let pocRow = 0;
    for (let r = 0; r < rows; r++) {
      if (finalProf.tot[r] > maxVol) {
        maxVol = finalProf.tot[r];
        pocRow = r;
      }
    }
    const pocPrice = finalProf.bot + (pocRow + 0.5) * finalProf.step;

    return {
      profile: {
        bot: finalProf.bot,
        step: finalProf.step,
        rows,
        tot: Array.from(finalProf.tot),
        buy: Array.from(finalProf.buy),
        maxVol,
        pocRow,
        pocPrice
      },
      levels: lvls.sort((a, b) => b.sc - a.sc)
    };
  }

  function calcSmartMoneyVolume(bars, opts = {}) {
    const { zLen = 50, thAbs = 2.0, maxLevels = 12 } = opts;
    const n = bars.length;
    const zScores = new Array(n).fill(0);
    const bubbles = [];
    const activeLevels = [];

    if (!n) {
      return {
        zScores,
        bubbles,
        levels: activeLevels,
        summary: { retailProfit: 0, retailLoss: 0, smartProfit: 0, smartLoss: 0 }
      };
    }

    const win = Math.max(5, zLen);
    for (let i = 0; i < n; i++) {
      const b = bars[i];
      const start = Math.max(0, i - win + 1);
      const cnt = i - start + 1;
      let sum = 0;
      for (let j = start; j <= i; j++) sum += bars[j].volume;
      const mean = sum / cnt;
      let varSum = 0;
      for (let j = start; j <= i; j++) {
        const d = bars[j].volume - mean;
        varSum += d * d;
      }
      const stdev = Math.sqrt(varSum / Math.max(1, cnt));
      const z = stdev > 0 ? (b.volume - mean) / stdev : 0;
      zScores[i] = z;

      const ocMin = Math.min(b.open, b.close);
      const ocMax = Math.max(b.open, b.close);
      for (let k = activeLevels.length - 1; k >= 0; k--) {
        const lv = activeLevels[k];
        if (i > lv.createdIndex && ocMin <= lv.price && ocMax >= lv.price) {
          activeLevels.splice(k, 1);
        }
      }

      if (cnt >= Math.min(10, win) && z >= thAbs) {
        const isBull = b.close >= b.open;
        const range = Math.max(b.high - b.low, 1e-9);
        const bodyRatio = Math.abs(b.close - b.open) / range;
        const cls = bodyRatio >= 0.45 ? 'smart' : 'retail';
        const price = (b.high + b.low + b.close) / 3;

        bubbles.push({
          index: i,
          date: b.date,
          price,
          z,
          isBull,
          cls,
          volume: b.volume
        });

        activeLevels.unshift({
          createdIndex: i,
          date: b.date,
          price,
          isBull,
          cls,
          z,
          volume: b.volume
        });
        while (activeLevels.length > maxLevels) {
          activeLevels.pop();
        }
      }
    }

    const lastClose = bars[n - 1].close;
    let retailProfit = 0;
    let retailLoss = 0;
    let smartProfit = 0;
    let smartLoss = 0;
    for (let k = 0; k < activeLevels.length; k++) {
      const lv = activeLevels[k];
      const inProfit = lv.isBull ? lastClose >= lv.price : lastClose <= lv.price;
      if (lv.cls === 'smart') {
        if (inProfit) smartProfit += lv.volume;
        else smartLoss += lv.volume;
      } else {
        if (inProfit) retailProfit += lv.volume;
        else retailLoss += lv.volume;
      }
    }

    return {
      zScores,
      bubbles,
      levels: activeLevels,
      summary: { retailProfit, retailLoss, smartProfit, smartLoss }
    };
  }

  function calcPEValuation(bars, opts = {}) {
    const {
      ttmEps = null,
      fwdEps = null,
      maLen = 252,
      minStdBars = 20,
      sd1Mult = 1.0,
      sd2Mult = 2.0,
      maxPeCap = 150,
      targetPe = 20
    } = opts;

    const n = bars.length;
    const validTtm = Number.isFinite(ttmEps) && ttmEps > 0 ? ttmEps : null;
    const validFwd = Number.isFinite(fwdEps) && fwdEps > 0 ? fwdEps : validTtm;

    const currentPe = new Array(n).fill(null);
    const fwdPe = new Array(n).fill(null);
    const maPe = new Array(n).fill(null);
    const stdPe = new Array(n).fill(null);
    const upper1 = new Array(n).fill(null);
    const lower1 = new Array(n).fill(null);
    const upper2 = new Array(n).fill(null);
    const lower2 = new Array(n).fill(null);

    if (!n || !validTtm) {
      return {
        hasData: false,
        currentPe,
        fwdPe,
        maPe,
        stdPe,
        upper1,
        lower1,
        upper2,
        lower2,
        targetPe,
        ttmEps: validTtm,
        fwdEps: validFwd,
        latestPe: null,
        latestFwdPe: null,
        latestMaPe: null,
        latestStdPe: null,
        diffPct: null,
        zScore: null,
        dragZ: null,
        impTtmPrice: null,
        impTtmChgPct: null,
        impFwdPrice: null,
        impFwdChgPct: null
      };
    }

    const cap = (v) => (v > 0 ? (maxPeCap > 0 && v > maxPeCap ? maxPeCap : v) : null);
    const alpha = 2.0 / (Math.max(2, maLen) + 1.0);
    const lambda = 1.0 - alpha;
    let emaW = 0;
    let emaW2 = 0;
    let emaVal = null;
    let emaS = 0;
    let validN = 0;

    for (let i = 0; i < n; i++) {
      const c = bars[i].close;
      const pe = cap(c / validTtm);
      const fpe = validFwd ? cap(c / validFwd) : null;
      currentPe[i] = pe;
      fwdPe[i] = fpe;

      if (pe !== null) {
        validN++;
        emaW = lambda * emaW + 1.0;
        emaW2 = lambda * lambda * emaW2 + 1.0;
        const effAlpha = 1.0 / emaW;
        if (emaVal === null) {
          emaVal = pe;
          emaS = 0;
        } else {
          const d1 = pe - emaVal;
          emaVal = emaVal + effAlpha * d1;
          const d2 = pe - emaVal;
          emaS = lambda * emaS + d1 * d2;
        }
        maPe[i] = emaVal;
        const denom = emaW - (emaW > 0 ? emaW2 / emaW : 0);
        if (validN >= minStdBars && denom > 0) {
          const sd = Math.sqrt(Math.max(0, emaS / denom));
          stdPe[i] = sd;
          upper1[i] = emaVal + sd1Mult * sd;
          if (emaVal - sd1Mult * sd > 0) lower1[i] = emaVal - sd1Mult * sd;
          upper2[i] = emaVal + sd2Mult * sd;
          if (emaVal - sd2Mult * sd > 0) lower2[i] = emaVal - sd2Mult * sd;
        }
      }
    }

    const lastIdx = n - 1;
    const spot = bars[lastIdx].close;
    const latestPe = currentPe[lastIdx];
    const latestFwdPe = fwdPe[lastIdx];
    const latestMaPe = maPe[lastIdx];
    const latestStdPe = stdPe[lastIdx];
    const diffPct = latestPe && latestMaPe ? ((latestPe - latestMaPe) / latestMaPe) * 100 : null;
    const zScore = latestPe && latestMaPe && latestStdPe > 0 ? (latestPe - latestMaPe) / latestStdPe : null;
    const dragZ = targetPe > 0 && latestMaPe && latestStdPe > 0 ? (targetPe - latestMaPe) / latestStdPe : null;
    const impTtmPrice = targetPe > 0 ? targetPe * validTtm : null;
    const impTtmChgPct = impTtmPrice && spot > 0 ? ((impTtmPrice - spot) / spot) * 100 : null;
    const impFwdPrice = targetPe > 0 && validFwd ? targetPe * validFwd : null;
    const impFwdChgPct = impFwdPrice && spot > 0 ? ((impFwdPrice - spot) / spot) * 100 : null;

    return {
      hasData: true,
      currentPe,
      fwdPe,
      maPe,
      stdPe,
      upper1,
      lower1,
      upper2,
      lower2,
      targetPe,
      ttmEps: validTtm,
      fwdEps: validFwd,
      latestPe,
      latestFwdPe,
      latestMaPe,
      latestStdPe,
      diffPct,
      zScore,
      dragZ,
      impTtmPrice,
      impTtmChgPct,
      impFwdPrice,
      impFwdChgPct
    };
  }

  function calcPBValuation(bars, opts = {}) {
    const {
      bvps = null,
      maLen = 252,
      minStdBars = 20,
      sd1Mult = 1.0,
      sd2Mult = 2.0,
      maxPbCap = 50,
      targetPb = 2.0
    } = opts;

    const n = Array.isArray(bars) ? bars.length : 0;
    const validBvps = Number.isFinite(bvps) && bvps > 0 ? bvps : null;

    const currentPb = new Array(n).fill(null);
    const maPb = new Array(n).fill(null);
    const stdPb = new Array(n).fill(null);
    const upper1 = new Array(n).fill(null);
    const lower1 = new Array(n).fill(null);
    const upper2 = new Array(n).fill(null);
    const lower2 = new Array(n).fill(null);

    if (!n || !validBvps) {
      return {
        hasData: false,
        currentPb,
        maPb,
        stdPb,
        upper1,
        lower1,
        upper2,
        lower2,
        targetPb,
        bvps: validBvps,
        latestPb: null,
        latestMaPb: null,
        latestStdPb: null,
        diffPct: null,
        zScore: null,
        dragZ: null,
        impPrice: null,
        impChgPct: null
      };
    }

    const cap = (v) => (Number.isFinite(v) && v > 0 ? (maxPbCap > 0 && v > maxPbCap ? maxPbCap : v) : null);
    const alpha = 2.0 / (Math.max(2, maLen) + 1.0);
    const lambda = 1.0 - alpha;
    let emaW = 0;
    let emaW2 = 0;
    let emaVal = null;
    let emaS = 0;
    let validN = 0;

    for (let i = 0; i < n; i++) {
      const c = bars[i].close;
      const pb = cap(c / validBvps);
      currentPb[i] = pb;

      if (pb !== null) {
        validN++;
        emaW = lambda * emaW + 1.0;
        emaW2 = lambda * lambda * emaW2 + 1.0;
        const effAlpha = 1.0 / emaW;
        if (emaVal === null) {
          emaVal = pb;
          emaS = 0;
        } else {
          const d1 = pb - emaVal;
          emaVal = emaVal + effAlpha * d1;
          const d2 = pb - emaVal;
          emaS = lambda * emaS + d1 * d2;
        }
        maPb[i] = emaVal;
        const denom = emaW - (emaW > 0 ? emaW2 / emaW : 0);
        if (validN >= minStdBars && denom > 0) {
          const sd = Math.sqrt(Math.max(0, emaS / denom));
          stdPb[i] = sd;
          upper1[i] = emaVal + sd1Mult * sd;
          if (emaVal - sd1Mult * sd > 0) lower1[i] = emaVal - sd1Mult * sd;
          upper2[i] = emaVal + sd2Mult * sd;
          if (emaVal - sd2Mult * sd > 0) lower2[i] = emaVal - sd2Mult * sd;
        }
      }
    }

    const lastIdx = n - 1;
    const spot = bars[lastIdx].close;
    const latestPb = currentPb[lastIdx];
    const latestMaPb = maPb[lastIdx];
    const latestStdPb = stdPb[lastIdx];
    const diffPct = latestPb && latestMaPb ? ((latestPb - latestMaPb) / latestMaPb) * 100 : null;
    const zScore = latestPb && latestMaPb && latestStdPb > 0 ? (latestPb - latestMaPb) / latestStdPb : null;
    const dragZ = targetPb > 0 && latestMaPb && latestStdPb > 0 ? (targetPb - latestMaPb) / latestStdPb : null;
    const impPrice = targetPb > 0 ? targetPb * validBvps : null;
    const impChgPct = impPrice && spot > 0 ? ((impPrice - spot) / spot) * 100 : null;

    return {
      hasData: true,
      currentPb,
      maPb,
      stdPb,
      upper1,
      lower1,
      upper2,
      lower2,
      targetPb,
      bvps: validBvps,
      latestPb,
      latestMaPb,
      latestStdPb,
      diffPct,
      zScore,
      dragZ,
      impPrice,
      impChgPct
    };
  }

  function calcSMA(bars, period) {
    const out = new Array(bars.length).fill(null);
    let sum = 0;
    for (let i = 0; i < bars.length; i++) {
      sum += bars[i].close;
      if (i >= period) sum -= bars[i - period].close;
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function calcVolSMA(bars, period) {
    const out = new Array(bars.length).fill(null);
    let sum = 0;
    for (let i = 0; i < bars.length; i++) {
      sum += bars[i].volume;
      if (i >= period) sum -= bars[i - period].volume;
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function calcBollinger(bars, period, mult) {
    const upper = new Array(bars.length).fill(null);
    const lower = new Array(bars.length).fill(null);
    for (let i = period - 1; i < bars.length; i++) {
      let sum = 0;
      for (let j = i - period + 1; j <= i; j++) sum += bars[j].close;
      const mean = sum / period;
      let varSum = 0;
      for (let j = i - period + 1; j <= i; j++) varSum += (bars[j].close - mean) ** 2;
      const sd = Math.sqrt(varSum / period);
      upper[i] = mean + mult * sd;
      lower[i] = mean - mult * sd;
    }
    return { upper, lower };
  }

  function calcRSI(bars, period) {
    const out = new Array(bars.length).fill(null);
    if (bars.length <= period) return out;
    let avgGain = 0;
    let avgLoss = 0;
    for (let i = 1; i <= period; i++) {
      const diff = bars[i].close - bars[i - 1].close;
      if (diff >= 0) avgGain += diff;
      else avgLoss -= diff;
    }
    avgGain /= period;
    avgLoss /= period;
    out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);

    for (let i = period + 1; i < bars.length; i++) {
      const diff = bars[i].close - bars[i - 1].close;
      const g = diff > 0 ? diff : 0;
      const l = diff < 0 ? -diff : 0;
      avgGain = (avgGain * (period - 1) + g) / period;
      avgLoss = (avgLoss * (period - 1) + l) / period;
      out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    }
    return out;
  }

  function calcRollingVWAP(bars, period) {
    const out = new Array(bars.length).fill(null);
    for (let i = 0; i < bars.length; i++) {
      const start = Math.max(0, i - period + 1);
      let pv = 0;
      let v = 0;
      for (let j = start; j <= i; j++) {
        const tp = (bars[j].high + bars[j].low + bars[j].close) / 3;
        pv += tp * bars[j].volume;
        v += bars[j].volume;
      }
      out[i] = v > 0 ? pv / v : bars[i].close;
    }
    return out;
  }

  function computeQuantStats(bars, sampleSize) {
    const win = Math.max(30, Math.min(bars.length, sampleSize || 120));
    const sliceN = bars.slice(-win);
    const n = sliceN.length;
    const closes = sliceN.map((b) => b.close);
    const rets = [];
    for (let i = 1; i < n; i++) {
      rets.push(Math.log(closes[i] / closes[i - 1]));
    }

    const std = (arr) => {
      const mean = arr.reduce((a, b) => a + b, 0) / arr.length;
      const v = arr.reduce((s, x) => s + (x - mean) ** 2, 0) / Math.max(1, arr.length - 1);
      return { mean, sd: Math.sqrt(v) };
    };

    const r20 = rets.slice(-20);
    const r60 = rets.slice(-Math.min(60, rets.length));
    const s20 = std(r20);
    const s60 = std(r60);
    const hv20 = s20.sd * Math.sqrt(252) * 100;
    const hv60 = s60.sd * Math.sqrt(252) * 100;

    const trs = [];
    for (let i = 1; i < n; i++) {
      const b = sliceN[i];
      const pc = sliceN[i - 1].close;
      trs.push(Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc)));
    }
    const atr14 = trs.slice(-14).reduce((a, b) => a + b, 0) / Math.min(14, trs.length);
    const atr60 = trs.slice(-60).reduce((a, b) => a + b, 0) / Math.min(60, trs.length);
    const spot = closes[n - 1];
    const atrPct = (atr14 / spot) * 100;

    const vwapArr = calcRollingVWAP(sliceN, 20);
    const vwap20 = vwapArr[n - 1];
    const devs = [];
    for (let i = Math.max(0, n - 20); i < n; i++) {
      devs.push(sliceN[i].close - vwapArr[i]);
    }
    const devStats = std(devs);
    const vwapZ = devStats.sd > 0 ? (spot - vwap20) / devStats.sd : 0;

    const hiN = Math.max(...sliceN.map((b) => b.high));
    const loN = Math.min(...sliceN.map((b) => b.low));
    const rangePct = hiN > loN ? ((spot - loN) / (hiN - loN)) * 100 : 50;

    const todayRange = (sliceN[n - 1].high - sliceN[n - 1].low) / spot;
    const rangesN = sliceN.map((b) => (b.high - b.low) / b.close);
    const rangeRank = (rangesN.filter((x) => x <= todayRange).length / rangesN.length) * 100;

    const m = s60.mean;
    const sd = s60.sd || 1e-6;
    const skew = r60.length ? r60.reduce((s, x) => s + ((x - m) / sd) ** 3, 0) / r60.length : 0;
    const kurt = r60.length ? r60.reduce((s, x) => s + ((x - m) / sd) ** 4, 0) / r60.length - 3 : 0;

    const ma20 = closes.slice(-20).reduce((a, b) => a + b, 0) / Math.min(20, closes.length);
    const ma60 = closes.slice(-60).reduce((a, b) => a + b, 0) / Math.min(60, closes.length);
    const ma20Dist = ma20 > 0 ? ((spot - ma20) / ma20) * 100 : 0;
    const ma60Dist = ma60 > 0 ? ((spot - ma60) / ma60) * 100 : 0;

    return {
      sampleSize: n,
      spot,
      prevClose: closes[Math.max(0, n - 2)],
      hv20: Number.isFinite(hv20) ? hv20 : 20,
      hv60: Number.isFinite(hv60) && hv60 > 0 ? hv60 : (Number.isFinite(hv20) && hv20 > 0 ? hv20 : 20),
      atr14,
      atr60,
      atrPct,
      vwap20,
      vwapZ,
      hi120: hiN,
      lo120: loN,
      rangePct,
      todayRangePct: todayRange * 100,
      rangeRank,
      skew,
      kurt,
      ma20,
      ma60,
      ma20Dist,
      ma60Dist
    };
  }

  function runMonteCarlo(spot, hvPct, driftAnn, horizonDays, seed, pathCount) {
    const rng = mulberry32(seed + horizonDays * 37);
    const numPaths = Math.max(100, pathCount || 500);
    const sampleCount = 26;
    const dt = 1 / 252;
    const sigma = Math.max(0.05, hvPct / 100);
    const driftTerm = (driftAnn - 0.5 * sigma * sigma) * dt;
    const volTerm = sigma * Math.sqrt(dt);

    const steps = Array.from({ length: horizonDays + 1 }, () => new Float64Array(numPaths));
    const samplePaths = [];

    for (let p = 0; p < numPaths; p++) {
      let s = spot;
      steps[0][p] = s;
      const track = p < sampleCount ? [s] : null;
      for (let t = 1; t <= horizonDays; t++) {
        const z = gaussian(rng);
        s = s * Math.exp(driftTerm + volTerm * z);
        steps[t][p] = s;
        if (track) track.push(s);
      }
      if (track) samplePaths.push(track);
    }

    const quantileAt = (sortedArr, q) => {
      const pos = q * (sortedArr.length - 1);
      const lo = Math.floor(pos);
      const hi = Math.ceil(pos);
      if (lo === hi) return sortedArr[lo];
      return sortedArr[lo] + (sortedArr[hi] - sortedArr[lo]) * (pos - lo);
    };

    const bands = { p10: [], p25: [], p50: [], p75: [], p90: [] };
    for (let t = 0; t <= horizonDays; t++) {
      const arr = Array.from(steps[t]).sort((a, b) => a - b);
      bands.p10.push(quantileAt(arr, 0.1));
      bands.p25.push(quantileAt(arr, 0.25));
      bands.p50.push(quantileAt(arr, 0.5));
      bands.p75.push(quantileAt(arr, 0.75));
      bands.p90.push(quantileAt(arr, 0.9));
    }

    const terminalVals = Array.from(steps[horizonDays]);
    const termMin = Math.min(...terminalVals);
    const termMax = Math.max(...terminalVals);
    const binCount = 18;
    const bins = new Array(binCount).fill(0);
    const span = termMax - termMin || 1;
    terminalVals.forEach((v) => {
      const idx = Math.min(binCount - 1, Math.floor(((v - termMin) / span) * binCount));
      bins[idx]++;
    });

    const end = horizonDays;
    const summary = [
      { key: 'P90', price: bands.p90[end], pct: ((bands.p90[end] - spot) / spot) * 100 },
      { key: 'P75', price: bands.p75[end], pct: ((bands.p75[end] - spot) / spot) * 100 },
      { key: 'P50', price: bands.p50[end], pct: ((bands.p50[end] - spot) / spot) * 100 },
      { key: 'P25', price: bands.p25[end], pct: ((bands.p25[end] - spot) / spot) * 100 },
      { key: 'P10', price: bands.p10[end], pct: ((bands.p10[end] - spot) / spot) * 100 }
    ];

    return {
      spot,
      horizonDays,
      sigmaPct: hvPct,
      samplePaths,
      bands,
      terminalHist: { bins, min: termMin, max: termMax },
      summary
    };
  }

  const QUICK_UNIVERSE = [
    { symbol: '2330.TW', name: '台積電', nameKey: 'assets.tsmc', market: 'TWSE', updatedAt: '11-27 13:30', currency: 'TWD', decimals: 0, tick: 5, targetSpot: 1065, annualVol: 0.285, annualDrift: 0.16, avgVol: 34200, seed: 2330, ttmEps: 45.2, fwdEps: 54.5 },
    { symbol: 'TXF', name: '台指期', nameKey: 'assets.txf', market: 'TAIFEX', updatedAt: '11-28 05:00', currency: 'PTS', decimals: 0, tick: 1, targetSpot: 23480, annualVol: 0.205, annualDrift: 0.11, avgVol: 88400, seed: 8801, ttmEps: null, fwdEps: null },
    { symbol: 'NVDA', name: 'NVIDIA', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 142.85, annualVol: 0.445, annualDrift: 0.24, avgVol: 215000000, seed: 4090, ttmEps: 2.95, fwdEps: 4.15 },
    { symbol: 'SOX', name: '費半', nameKey: 'assets.sox', market: 'PHLX', updatedAt: '11-28 05:00', currency: 'PTS', decimals: 2, tick: 0.01, targetSpot: 5180.4, annualVol: 0.315, annualDrift: 0.15, avgVol: 48000000, seed: 5180, ttmEps: null, fwdEps: null },
    { symbol: 'SPX', name: '標普500', nameKey: 'assets.spx', market: 'INDEX', updatedAt: '11-28 05:00', currency: 'PTS', decimals: 2, tick: 0.01, targetSpot: 6012.5, annualVol: 0.145, annualDrift: 0.095, avgVol: 310000000, seed: 6012, ttmEps: null, fwdEps: null },
    { symbol: 'USD/TWD', name: '美元', nameKey: 'assets.usd', market: 'FX', updatedAt: '11-29 23:55', currency: 'TWD', decimals: 3, tick: 0.005, targetSpot: 32.385, annualVol: 0.062, annualDrift: 0.015, avgVol: 1450, seed: 3238, ttmEps: null, fwdEps: null },
    { symbol: 'US10Y', name: '美債10Y', nameKey: 'assets.us10y', market: 'RATES', updatedAt: '11-28 06:00', currency: '%', decimals: 3, tick: 0.005, targetSpot: 4.285, annualVol: 0.165, annualDrift: -0.02, avgVol: 92000, seed: 1010, ttmEps: null, fwdEps: null },
    { symbol: '2317.TW', name: '鴻海', nameKey: 'assets.honhai', market: 'TWSE', updatedAt: '11-27 13:30', currency: 'TWD', decimals: 1, tick: 0.5, targetSpot: 208.5, annualVol: 0.32, annualDrift: 0.14, avgVol: 61500, seed: 2317, ttmEps: 11.2, fwdEps: 13.8 },
    { symbol: '2454.TW', name: '聯發科', nameKey: 'assets.mediatek', market: 'TWSE', updatedAt: '11-27 13:30', currency: 'TWD', decimals: 0, tick: 5, targetSpot: 1315, annualVol: 0.305, annualDrift: 0.13, avgVol: 8900, seed: 2454, ttmEps: 66.5, fwdEps: 74.0 },
    { symbol: '0050.TW', name: '元大台灣50', nameKey: 'assets.yuanta50', market: 'TWSE', updatedAt: '11-27 13:30', currency: 'TWD', decimals: 2, tick: 0.05, targetSpot: 196.4, annualVol: 0.19, annualDrift: 0.11, avgVol: 14800, seed: 50, ttmEps: null, fwdEps: null },
    { symbol: '2603.TW', name: '長榮', nameKey: 'assets.evergreen', market: 'TWSE', updatedAt: '11-27 13:30', currency: 'TWD', decimals: 1, tick: 0.5, targetSpot: 224.0, annualVol: 0.38, annualDrift: 0.10, avgVol: 24500, seed: 2603, ttmEps: 48.0, fwdEps: 36.0 },
    { symbol: 'AAPL', name: 'Apple', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 237.3, annualVol: 0.22, annualDrift: 0.12, avgVol: 48000000, seed: 1001, ttmEps: 6.75, fwdEps: 7.45 },
    { symbol: 'MSFT', name: 'Microsoft', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 423.4, annualVol: 0.21, annualDrift: 0.13, avgVol: 22000000, seed: 1002, ttmEps: 12.4, fwdEps: 13.9 },
    { symbol: 'TSLA', name: 'Tesla', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 345.1, annualVol: 0.56, annualDrift: 0.18, avgVol: 95000000, seed: 1003, ttmEps: 3.1, fwdEps: 3.8 },
    { symbol: 'AVGO', name: 'Broadcom', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 162.4, annualVol: 0.39, annualDrift: 0.20, avgVol: 31000000, seed: 1004, ttmEps: 4.85, fwdEps: 6.2 },
    { symbol: 'AMD', name: 'AMD', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 137.2, annualVol: 0.46, annualDrift: 0.14, avgVol: 44000000, seed: 1005, ttmEps: 3.3, fwdEps: 4.9 },
    { symbol: 'QQQ', name: 'Nasdaq 100', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 509.8, annualVol: 0.19, annualDrift: 0.13, avgVol: 36000000, seed: 1006, ttmEps: null, fwdEps: null },
    { symbol: 'KOSPI', name: '韓國KOSPI', nameKey: 'assets.kospi', market: 'KRX', updatedAt: '11-28 14:30', currency: 'PTS', decimals: 2, tick: 0.01, targetSpot: 2520, annualVol: 0.18, annualDrift: 0.06, avgVol: 450000000, seed: 1111, ttmEps: null, fwdEps: null },
    { symbol: 'RSP', name: '等權標普', nameKey: 'assets.rsp', market: 'NYSE', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 184.5, annualVol: 0.15, annualDrift: 0.09, avgVol: 6500000, seed: 1112, ttmEps: null, fwdEps: null },
    { symbol: 'IEF', name: '10年債ETF', nameKey: 'assets.ief', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 93.8, annualVol: 0.075, annualDrift: 0.02, avgVol: 7200000, seed: 1113, ttmEps: null, fwdEps: null },
    { symbol: 'WTI', name: '原油', nameKey: 'assets.wti', market: 'NYMEX', updatedAt: '11-28 05:00', currency: 'USD', decimals: 2, tick: 0.01, targetSpot: 69.2, annualVol: 0.34, annualDrift: 0.02, avgVol: 280000, seed: 1114, ttmEps: null, fwdEps: null },
    { symbol: 'GOLD', name: '黃金', nameKey: 'assets.gold', market: 'COMEX', updatedAt: '11-28 05:00', currency: 'USD', decimals: 1, tick: 0.1, targetSpot: 2650.0, annualVol: 0.15, annualDrift: 0.08, avgVol: 180000, seed: 1115, ttmEps: null, fwdEps: null },
    { symbol: 'BTC', name: '比特幣', nameKey: 'assets.btc', market: 'CRYPTO', updatedAt: '11-29 23:55', currency: 'USD', decimals: 0, tick: 1, targetSpot: 96500, annualVol: 0.62, annualDrift: 0.25, avgVol: 35000, seed: 1116, ttmEps: null, fwdEps: null },
    { symbol: 'NDX', name: '那指100', nameKey: 'assets.ndx', market: 'NASDAQ', updatedAt: '11-28 05:00', currency: 'PTS', decimals: 2, tick: 0.01, targetSpot: 20900, annualVol: 0.20, annualDrift: 0.13, avgVol: 220000000, seed: 1117, ttmEps: null, fwdEps: null },
    { symbol: '7203.T', name: '豐田汽車', nameKey: 'assets.toyota', market: 'TYO', updatedAt: '11-28 15:00', currency: 'JPY', decimals: 0, tick: 1, targetSpot: 3400, annualVol: 0.24, annualDrift: 0.08, avgVol: 22000000, seed: 7203, ttmEps: null, fwdEps: null },
    { symbol: '9984.T', name: '軟銀集團', nameKey: 'assets.softbank', market: 'TYO', updatedAt: '11-28 15:00', currency: 'JPY', decimals: 0, tick: 1, targetSpot: 9200, annualVol: 0.36, annualDrift: 0.12, avgVol: 14000000, seed: 9984, ttmEps: null, fwdEps: null },
    { symbol: '6758.T', name: '索尼集團', nameKey: 'assets.sony', market: 'TYO', updatedAt: '11-28 15:00', currency: 'JPY', decimals: 0, tick: 1, targetSpot: 3200, annualVol: 0.27, annualDrift: 0.10, avgVol: 16000000, seed: 6758, ttmEps: null, fwdEps: null },
    { symbol: '8035.T', name: '東京威力科創', nameKey: 'assets.tokyoElectron', market: 'TYO', updatedAt: '11-28 15:00', currency: 'JPY', decimals: 0, tick: 1, targetSpot: 24500, annualVol: 0.38, annualDrift: 0.14, avgVol: 4500000, seed: 8035, ttmEps: null, fwdEps: null },
    { symbol: 'N225', name: '日經225', nameKey: 'assets.nikkei225', market: 'TYO', updatedAt: '11-28 15:00', currency: 'PTS', decimals: 2, tick: 0.01, targetSpot: 38500, annualVol: 0.20, annualDrift: 0.09, avgVol: 800000000, seed: 225, ttmEps: null, fwdEps: null }
  ];

  /** Resolve an asset display name through i18n, falling back to the data name. */
  function assetDisplayName(entry) {
    if (!entry) return '';
    if (entry.nameKey) {
      const translated = _tr(entry.nameKey, null, entry.name || '');
      if (translated) return translated;
    }
    return entry.name || entry.symbol || '';
  }

  function hashSymbol(sym) {
    let h = 2166136261;
    for (let i = 0; i < sym.length; i++) {
      h ^= sym.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  const UNIVERSE_BY_SYMBOL = {};
  QUICK_UNIVERSE.forEach((cfg) => {
    UNIVERSE_BY_SYMBOL[cfg.symbol] = cfg;
  });

  const CROSS_ASSET_SYMBOLS = ['0050.TW', 'KOSPI', 'SPX', 'RSP', 'IEF', 'WTI', 'GOLD', 'BTC', 'NDX'];
  const ASSET_CONFIGS = CROSS_ASSET_SYMBOLS.map((sym) => UNIVERSE_BY_SYMBOL[sym]).filter(Boolean);

  const ALIAS_SYMBOLS = new Set(['TXF', 'SOX', 'SPX', 'USD/TWD', 'US10Y', 'VIX', 'KOSPI', 'WTI', 'GOLD', 'BTC', 'NDX', 'N225']);

  function sanitizeBars(rawBars) {
    if (!Array.isArray(rawBars)) return [];
    const byDate = new Map();
    for (let i = 0; i < rawBars.length; i++) {
      const b = rawBars[i];
      if (!b || typeof b.date !== 'string') continue;
      const o = Number(b.open);
      const h = Number(b.high);
      const l = Number(b.low);
      const c = Number(b.close);
      if (!(o > 0 && h > 0 && l > 0 && c > 0 && Number.isFinite(o) && Number.isFinite(h) && Number.isFinite(l) && Number.isFinite(c))) {
        continue;
      }
      const v = Number(b.volume);
      byDate.set(b.date, {
        date: b.date,
        open: o,
        high: Math.max(h, o, c),
        low: Math.min(l, o, c),
        close: c,
        volume: Number.isFinite(v) && v > 0 ? Math.round(v) : 0
      });
    }
    return Array.from(byDate.values()).sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  }

  function aggregateWeeklyFromDaily(dailyBars) {
    const weekly = [];
    let currentWeekKey = null;
    let bucket = null;
    for (let i = 0; i < dailyBars.length; i++) {
      const b = dailyBars[i];
      const parts = b.date.split('-');
      const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
      const dow = d.getDay() || 7;
      const monday = new Date(d);
      monday.setDate(d.getDate() - (dow - 1));
      const wKey = formatDateISO(monday);
      if (wKey !== currentWeekKey) {
        if (bucket) weekly.push(bucket);
        currentWeekKey = wKey;
        bucket = {
          date: b.date,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume
        };
      } else {
        bucket.date = b.date;
        bucket.high = Math.max(bucket.high, b.high);
        bucket.low = Math.min(bucket.low, b.low);
        bucket.close = b.close;
        bucket.volume += b.volume;
      }
    }
    if (bucket) weekly.push(bucket);
    return weekly;
  }

  function aggregateMonthlyFromDaily(dailyBars) {
    const monthly = [];
    let currentMonthKey = null;
    let bucket = null;
    for (let i = 0; i < dailyBars.length; i++) {
      const b = dailyBars[i];
      const mKey = b.date.slice(0, 7);
      if (mKey !== currentMonthKey) {
        if (bucket) monthly.push(bucket);
        currentMonthKey = mKey;
        bucket = {
          date: b.date,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume
        };
      } else {
        bucket.date = b.date;
        bucket.high = Math.max(bucket.high, b.high);
        bucket.low = Math.min(bucket.low, b.low);
        bucket.close = b.close;
        bucket.volume += b.volume;
      }
    }
    if (bucket) monthly.push(bucket);
    return monthly;
  }

  function computeWtdMtd(daily, weekly, spot, fallbackChgPct) {
    let weekChgPct = fallbackChgPct;
    if (weekly && weekly.length >= 2) {
      const wPrev = weekly[weekly.length - 2];
      if (wPrev && wPrev.close > 0) {
        weekChgPct = ((spot - wPrev.close) / wPrev.close) * 100;
      }
    }
    let monthChgPct = fallbackChgPct;
    if (daily && daily.length >= 2) {
      const curMonth = daily[daily.length - 1].date.slice(0, 7);
      let prevMonthBar = daily[Math.max(0, daily.length - 22)];
      for (let i = daily.length - 1; i >= 0; i--) {
        if (daily[i].date.slice(0, 7) !== curMonth) {
          prevMonthBar = daily[i];
          break;
        }
      }
      if (prevMonthBar && prevMonthBar.close > 0) {
        monthChgPct = ((spot - prevMonthBar.close) / prevMonthBar.close) * 100;
      }
    }
    return { weekChgPct, monthChgPct };
  }

  function inferTickAndDecimals(sym, currency, spot, knownCfg) {
    const isTwStock = sym.endsWith('.TW') || sym.endsWith('.TWO');
    if (isTwStock) {
      if (/^00\d+/.test(sym)) {
        return { decimals: 2, tick: spot >= 50 ? 0.05 : 0.01 };
      }
      if (spot >= 1000) return { decimals: 0, tick: 5 };
      if (spot >= 500) return { decimals: 0, tick: 1 };
      if (spot >= 100) return { decimals: 1, tick: 0.5 };
      if (spot >= 50) return { decimals: 1, tick: 0.1 };
      if (spot >= 10) return { decimals: 2, tick: 0.05 };
      return { decimals: 2, tick: 0.01 };
    }
    const isJpStock = sym.endsWith('.T') || currency === 'JPY';
    if (isJpStock) {
      if (spot >= 3000) return { decimals: 0, tick: 1 };
      return { decimals: 1, tick: 0.5 };
    }
    if (knownCfg) {
      return { decimals: knownCfg.decimals, tick: knownCfg.tick };
    }
    if (currency === 'TWD' || sym.includes('/')) {
      return { decimals: 3, tick: 0.005 };
    }
    return { decimals: 2, tick: 0.01 };
  }

  function estimateAnnualDrift(daily, fallback) {
    if (!daily || daily.length < 30) return fallback ?? 0.08;
    const win = daily.slice(-Math.min(252, daily.length));
    const c0 = win[0].close;
    const c1 = win[win.length - 1].close;
    if (!(c0 > 0 && c1 > 0)) return fallback ?? 0.08;
    const ann = Math.log(c1 / c0) * (252 / Math.max(1, win.length - 1));
    return Math.max(-0.25, Math.min(0.35, ann));
  }

  function buildAsset(cfg) {
    const { daily, weekly, monthly } = generateDailyAndWeekly(cfg);
    const stats = computeQuantStats(daily);
    const chg = stats.spot - stats.prevClose;
    const chgPct = (chg / stats.prevClose) * 100;
    const { weekChgPct, monthChgPct } = computeWtdMtd(daily, weekly, stats.spot, chgPct);

    const dailyBB = calcBollinger(daily, 20, 2);
    const weeklyBB = calcBollinger(weekly, 20, 2);

    return {
      ...cfg,
      ttmEps: cfg.ttmEps ?? null,
      fwdEps: cfg.fwdEps ?? null,
      source: 'sim',
      hasFullHistory: false,
      hasLiveSpark: false,
      daily,
      weekly,
      monthly,
      stats,
      chg,
      chgPct,
      weekChgPct,
      monthChgPct,
      dailyMA5: calcSMA(daily, 5),
      dailyMA20: calcSMA(daily, 20),
      dailyVWAP: calcRollingVWAP(daily, 20),
      dailyBBUpper: dailyBB.upper,
      dailyBBLower: dailyBB.lower,
      dailyRSI: calcRSI(daily, 14),
      dailyVolMA5: calcVolSMA(daily, 5),
      dailyVolMA20: calcVolSMA(daily, 20),
      weeklyMA10: calcSMA(weekly, 10),
      weeklyMA30: calcSMA(weekly, 30),
      weeklyMA60: calcSMA(weekly, 60),
      weeklyBBUpper: weeklyBB.upper,
      weeklyBBLower: weeklyBB.lower,
      weeklyRSI: calcRSI(weekly, 14),
      weeklyVolMA5: calcVolSMA(weekly, 5),
      weeklyVolMA20: calcVolSMA(weekly, 20)
    };
  }

  const ASSETS = {};
  QUICK_UNIVERSE.forEach((cfg) => {
    ASSETS[cfg.symbol] = buildAsset(cfg);
  });

  function foldHalfWidthUpper(rawInput) {
    return String(rawInput || '')
      .replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0))
      .replace(/\u3000/g, ' ')
      .trim()
      .toUpperCase();
  }

  function normalizeSymbolInput(rawInput) {
    let sym = foldHalfWidthUpper(rawInput).replace(/\s*:\s*/g, ':');
    if (!sym) return null;

    let m = sym.match(/^(?:TYO|TSE|JP|JPX):([0-9A-Z]{4})$/);
    if (m) sym = `${m[1]}.T`;
    else if ((m = sym.match(/^(?:TW|TWSE|TPE):(\d{4,6}[A-Z]?)$/))) sym = `${m[1]}.TW`;
    else if ((m = sym.match(/^(?:TWO|TPEX|OTC):(\d{4,6}[A-Z]?)$/))) sym = `${m[1]}.TWO`;
    else if ((m = sym.match(/^([0-9A-Z]{4})\.(?:JP|TYO|TSE|JPX)$/))) sym = `${m[1]}.T`;
    else if (/^\d(?=[0-9A-Z]*[A-Z])[0-9A-Z]{3}$/.test(sym)) sym = `${sym}.T`;

    if (UNIVERSE_BY_SYMBOL[sym]) return sym;
    if (/^\d{4,6}[A-Z]?$/.test(sym) && UNIVERSE_BY_SYMBOL[`${sym}.TW`]) {
      return `${sym}.TW`;
    }
    return sym;
  }

  function buildLiveAsset(requestedSym, dailyResp, weeklyResp, monthlyResp) {
    const daily = sanitizeBars(dailyResp && dailyResp.bars);
    if (!daily.length) return null;
    let weekly = sanitizeBars(weeklyResp && weeklyResp.bars);
    if (weekly.length < 2) {
      weekly = aggregateWeeklyFromDaily(daily);
    }
    let monthly = sanitizeBars(monthlyResp && monthlyResp.bars);
    if (monthly.length < 2) {
      monthly = aggregateMonthlyFromDaily(daily);
    }

    const yahooSym = (dailyResp.yahooSymbol || requestedSym).toUpperCase();
    const displaySym = ALIAS_SYMBOLS.has(requestedSym)
      ? requestedSym
      : (yahooSym.endsWith('.TW') || yahooSym.endsWith('.TWO') || yahooSym.endsWith('.T') ? yahooSym : requestedSym);

    const knownCfg = UNIVERSE_BY_SYMBOL[displaySym] || UNIVERSE_BY_SYMBOL[requestedSym] || null;
    const spot = Number.isFinite(Number(dailyResp.spot)) ? Number(dailyResp.spot) : daily[daily.length - 1].close;
    const lastBar = daily[daily.length - 1];
    if (lastBar && Math.abs(lastBar.close - spot) > 1e-9) {
      lastBar.close = spot;
      lastBar.high = Math.max(lastBar.high, spot);
      lastBar.low = Math.min(lastBar.low, spot);
    }
    const lastW = weekly[weekly.length - 1];
    if (lastW && Math.abs(lastW.close - spot) > 1e-9) {
      lastW.close = spot;
      lastW.high = Math.max(lastW.high, spot);
      lastW.low = Math.min(lastW.low, spot);
    }
    const lastM = monthly[monthly.length - 1];
    if (lastM && Math.abs(lastM.close - spot) > 1e-9) {
      lastM.close = spot;
      lastM.high = Math.max(lastM.high, spot);
      lastM.low = Math.min(lastM.low, spot);
    }

    const stats = computeQuantStats(daily);
    stats.spot = spot;
    const prevClose = Number.isFinite(Number(dailyResp.prevClose)) && Number(dailyResp.prevClose) > 0
      ? Number(dailyResp.prevClose)
      : stats.prevClose;
    stats.prevClose = prevClose;

    const chg = Number.isFinite(Number(dailyResp.chg)) ? Number(dailyResp.chg) : (spot - prevClose);
    const chgPct = Number.isFinite(Number(dailyResp.chgPct))
      ? Number(dailyResp.chgPct)
      : (prevClose > 0 ? (chg / prevClose) * 100 : 0);

    const { weekChgPct, monthChgPct } = computeWtdMtd(daily, weekly, spot, chgPct);
    const defaultCurrency = (displaySym.endsWith('.TW') || displaySym.endsWith('.TWO'))
      ? 'TWD'
      : (displaySym.endsWith('.T') ? 'JPY' : 'USD');
    const currency = knownCfg ? knownCfg.currency : (dailyResp.currency || defaultCurrency);
    const { decimals, tick } = inferTickAndDecimals(displaySym, currency, spot, knownCfg);
    const annualDrift = estimateAnnualDrift(daily, knownCfg ? knownCfg.annualDrift : 0.08);
    const dailyBB = calcBollinger(daily, 20, 2);
    const weeklyBB = calcBollinger(weekly, 20, 2);

    const asset = {
      symbol: displaySym,
      yahooSymbol: yahooSym,
      name: knownCfg ? knownCfg.name : (dailyResp.name || displaySym),
      market: knownCfg ? knownCfg.market : (dailyResp.exchange || 'LIVE'),
      updatedAt: dailyResp.updatedAtLocal || lastBar.date.slice(5),
      regularMarketTime: dailyResp.regularMarketTime || null,
      fetchedAtMs: Date.now(),
      marketState: dailyResp.marketState || 'CLOSED',
      currency,
      decimals,
      tick,
      targetSpot: spot,
      annualVol: Math.max(0.05, stats.hv60 / 100),
      annualDrift,
      seed: knownCfg ? knownCfg.seed : hashSymbol(displaySym),
      ttmEps: knownCfg ? (knownCfg.ttmEps ?? null) : null,
      fwdEps: knownCfg ? (knownCfg.fwdEps ?? null) : null,
      source: 'live',
      hasFullHistory: true,
      hasLiveSpark: true,
      daily,
      weekly,
      monthly,
      stats,
      chg,
      chgPct,
      weekChgPct,
      monthChgPct,
      dailyMA5: calcSMA(daily, 5),
      dailyMA20: calcSMA(daily, 20),
      dailyVWAP: calcRollingVWAP(daily, 20),
      dailyBBUpper: dailyBB.upper,
      dailyBBLower: dailyBB.lower,
      dailyRSI: calcRSI(daily, 14),
      dailyVolMA5: calcVolSMA(daily, 5),
      dailyVolMA20: calcVolSMA(daily, 20),
      weeklyMA10: calcSMA(weekly, 10),
      weeklyMA30: calcSMA(weekly, 30),
      weeklyMA60: calcSMA(weekly, 60),
      weeklyBBUpper: weeklyBB.upper,
      weeklyBBLower: weeklyBB.lower,
      weeklyRSI: calcRSI(weekly, 14),
      weeklyVolMA5: calcVolSMA(weekly, 5),
      weeklyVolMA20: calcVolSMA(weekly, 20)
    };

    ASSETS[displaySym] = asset;
    return asset;
  }

  async function fetchLiveChartAsset(rawInput) {
    const sym = normalizeSymbolInput(rawInput);
    if (!sym) return { ok: false, notFound: true, symbol: '' };

    try {
      const qSym = encodeURIComponent(sym);
      const [dRes, wRes, mRes] = await Promise.all([
        fetch(`/api/chart?symbol=${qSym}&interval=1d&range=5y`, { cache: 'no-store' }),
        fetch(`/api/chart?symbol=${qSym}&interval=1wk&range=5y`, { cache: 'no-store' }).catch(() => null),
        fetch(`/api/chart?symbol=${qSym}&interval=1mo&range=10y`, { cache: 'no-store' }).catch(() => null)
      ]);

      let dJson = null;
      try {
        dJson = await dRes.json();
      } catch (_) {}

      if (dRes.status === 404 || dRes.status === 400 || (dJson && dJson.source === 'error' && dRes.status < 500)) {
        return { ok: false, notFound: true, symbol: sym, error: (dJson && dJson.error) || `unknown symbol ${sym}` };
      }
      if (!dRes.ok || !dJson || !Array.isArray(dJson.bars) || !dJson.bars.length) {
        return { ok: false, offline: true, symbol: sym, error: (dJson && dJson.error) || `HTTP ${dRes.status}` };
      }

      let wJson = null;
      if (wRes && wRes.ok) {
        try {
          wJson = await wRes.json();
        } catch (_) {}
      }

      let mJson = null;
      if (mRes && mRes.ok) {
        try {
          mJson = await mRes.json();
        } catch (_) {}
      }

      const asset = buildLiveAsset(sym, dJson, wJson, mJson);
      if (!asset) {
        return { ok: false, notFound: true, symbol: sym, error: 'empty bars' };
      }
      return { ok: true, symbol: asset.symbol, asset };
    } catch (err) {
      return { ok: false, offline: true, symbol: sym, error: String(err && err.message || err) };
    }
  }

  async function fetchLiveQuotes(symbols) {
    try {
      const res = await fetch(`/api/quotes?symbols=${encodeURIComponent(symbols.join(','))}`, { cache: 'no-store' });
      if (!res.ok) return { ok: false, offline: true };
      const data = await res.json();
      if (!data || !Array.isArray(data.quotes)) return { ok: false, offline: true };
      return { ok: true, quotes: data.quotes, fetchedAt: data.fetchedAt };
    } catch (_) {
      return { ok: false, offline: true };
    }
  }

  async function fetchCrossAssetHistory(sym) {
    try {
      const res = await fetch(`/api/chart?symbol=${encodeURIComponent(sym)}&interval=1d&range=6mo`, { cache: 'no-store' });
      if (!res.ok) return null;
      const data = await res.json();
      if (!data || data.source !== 'live' || !Array.isArray(data.bars) || !data.bars.length) return null;
      const daily = sanitizeBars(data.bars);
      if (!daily.length) return null;
      const weekly = aggregateWeeklyFromDaily(daily);
      const spot = Number.isFinite(Number(data.spot)) ? Number(data.spot) : daily[daily.length - 1].close;
      const prevClose = Number.isFinite(Number(data.prevClose)) ? Number(data.prevClose) : daily[Math.max(0, daily.length - 2)].close;
      const chg = Number.isFinite(Number(data.chg)) ? Number(data.chg) : (spot - prevClose);
      const chgPct = Number.isFinite(Number(data.chgPct)) ? Number(data.chgPct) : (prevClose > 0 ? (chg / prevClose) * 100 : 0);
      const { weekChgPct, monthChgPct } = computeWtdMtd(daily, weekly, spot, chgPct);

      const cur = ASSETS[sym];
      if (cur && !cur.hasFullHistory) {
        const knownCfg = UNIVERSE_BY_SYMBOL[sym];
        const { decimals, tick } = inferTickAndDecimals(sym, cur.currency, spot, knownCfg);
        cur.decimals = decimals;
        cur.tick = tick;
        cur.stats.spot = spot;
        cur.stats.prevClose = prevClose;
        cur.chg = chg;
        cur.chgPct = chgPct;
        cur.weekChgPct = weekChgPct;
        cur.monthChgPct = monthChgPct;
        cur.weekly = weekly;
        cur.updatedAt = data.updatedAtLocal || cur.updatedAt;
        if (data.regularMarketTime) cur.regularMarketTime = data.regularMarketTime;
        cur.fetchedAtMs = Date.now();
        cur.source = 'live';
        cur.hasLiveSpark = true;
      } else if (cur && cur.hasFullHistory) {
        cur.stats.spot = spot;
        cur.chg = chg;
        cur.chgPct = chgPct;
        cur.weekChgPct = weekChgPct;
        cur.monthChgPct = monthChgPct;
        cur.updatedAt = data.updatedAtLocal || cur.updatedAt;
        if (data.regularMarketTime) cur.regularMarketTime = data.regularMarketTime;
        cur.fetchedAtMs = Date.now();
        cur.hasLiveSpark = true;
      }
      return ASSETS[sym];
    } catch (_) {
      return null;
    }
  }

  function applyLiveQuotePatch(sym, q) {
    const cur = ASSETS[sym];
    if (!cur || !q || q.source !== 'live' || !Number.isFinite(Number(q.spot))) return;
    const spot = Number(q.spot);
    const knownCfg = UNIVERSE_BY_SYMBOL[sym];
    const { decimals, tick } = inferTickAndDecimals(sym, cur.currency, spot, knownCfg);
    cur.decimals = decimals;
    cur.tick = tick;
    cur.stats.spot = spot;
    if (Number.isFinite(Number(q.prevClose))) cur.stats.prevClose = Number(q.prevClose);
    if (Number.isFinite(Number(q.chg))) cur.chg = Number(q.chg);
    if (Number.isFinite(Number(q.chgPct))) cur.chgPct = Number(q.chgPct);
    if (q.updatedAtLocal) cur.updatedAt = q.updatedAtLocal;
    if (q.regularMarketTime) cur.regularMarketTime = q.regularMarketTime;
    cur.fetchedAtMs = Date.now();
    cur.source = 'live';
  }

  function resolveSymbol(rawInput) {
    let sym = normalizeSymbolInput(rawInput);
    if (!sym) return null;
    if (/^\d{4,6}$/.test(sym) && !ASSETS[sym]) sym = `${sym}.TW`;
    if (ASSETS[sym]) return sym;

    const h = hashSymbol(sym);
    const isTw = sym.endsWith('.TW') || sym.endsWith('.TWO');
    const isJp = sym.endsWith('.T');
    const baseSpot = isTw
      ? 45 + (h % 650)
      : (isJp ? 1200 + (h % 8500) : 35 + (h % 380) + ((h % 99) / 100));
    const cfg = {
      symbol: sym,
      name: isTw ? _tr('fib.marketTw', null, '台股') : (isJp ? _tr('fib.marketJp', null, '日股') : _tr('fib.marketUs', null, '美股')),
      market: isTw ? 'TWSE' : (isJp ? 'TYO' : 'US'),
      updatedAt: isTw ? '11-27 13:30' : (isJp ? '11-28 15:00' : '11-28 05:00'),
      currency: isTw ? 'TWD' : (isJp ? 'JPY' : 'USD'),
      decimals: isTw ? (baseSpot >= 100 ? 0 : 1) : (isJp ? 0 : 2),
      tick: isTw ? (baseSpot >= 100 ? 1 : 0.1) : (isJp ? 1 : 0.01),
      targetSpot: baseSpot,
      annualVol: 0.22 + ((h % 25) / 100),
      annualDrift: 0.08 + (((h >> 4) % 14) / 100),
      avgVol: isTw ? 18000 : (isJp ? 12000000 : 15000000),
      seed: h
    };
    ASSETS[sym] = buildAsset(cfg);
    return sym;
  }

  const MACRO_SNAPSHOT = {
    fearGreed: { ok: false, value: null, updatedAt: '…', series: [] },
    hawkDove: { ok: false, value: null, updatedAt: '…', series: [] },
    spread10y2y: { ok: false, valueBps: null, updatedAt: '…', series: [] },
    usdtwd: { ok: false, spot: null, updatedAt: '…', series: [] },
    openrouterTokens: { ok: false, totalTrillions: null, updatedAt: '…', series: [] }
  };

  async function fetchLiveMacro() {
    try {
      const res = await fetch('/api/macro', { cache: 'no-store' });
      if (!res.ok) return { ok: false };
      const data = await res.json();
      if (!data || typeof data !== 'object') return { ok: false };
      return { ok: true, data };
    } catch (_) {
      return { ok: false };
    }
  }

  // =========================================================================
  // QuantGlass 4-Model / 3-Group Catalog + Exact Fib Entry Math + SSE Client
  // =========================================================================

  const QG_MODELS = [
    { id: 'kronos-small', shortName: 'Kronos', label: 'Kronos K線', group: 'tech', color: '#38bdf8' },
    { id: 'darts-conformal', shortName: 'Darts', label: 'Darts 保形', group: 'tech', color: '#22d3ee' },
    { id: 'neuralforecast-nhits', shortName: 'xLSTM', label: 'xLSTM 總經', group: 'macro', color: '#c084fc' },
    { id: 'autogluon-tabular', shortName: 'AutoGluon', label: 'AutoGluon 表格', group: 'macro', color: '#f472b6' }
  ];

  const QG_GROUPS = {
    composite: {
      id: 'composite',
      label: '綜合',
      modelIds: ['kronos-small', 'darts-conformal', 'neuralforecast-nhits', 'autogluon-tabular']
    },
    tech: {
      id: 'tech',
      label: 'K棒',
      modelIds: ['kronos-small', 'darts-conformal']
    },
    macro: {
      id: 'macro',
      label: '總經',
      modelIds: ['neuralforecast-nhits', 'autogluon-tabular']
    }
  };

  const FIB_RATIOS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618];
  const FIB_LABELS = ['0', '0.236', '0.382', '0.5', '0.618', '0.786', '1', '1.618', '2.618'];
  const ABOVE_TARGET_CAP_GRID = 5.0; // 0.786 Fibonacci level

  function _roundDec(val, digits = 4) {
    const num = Number(val);
    if (!Number.isFinite(num)) return 0;
    const f = Math.pow(10, digits);
    return Math.round((num + Number.EPSILON) * f) / f;
  }

  function _pyRoundInt(x) {
    const f = Math.floor(x);
    const diff = x - f;
    if (Math.abs(diff - 0.5) < 1e-12) {
      return f % 2 === 0 ? f : f + 1;
    }
    return Math.round(x);
  }

  function ratioToFibGrid(r) {
    const rf = Number(r);
    if (!Number.isFinite(rf)) return 0;
    const lastIdx = FIB_RATIOS.length - 1;
    if (rf < FIB_RATIOS[0]) {
      const lowSlope = 1.0 / (FIB_RATIOS[1] - FIB_RATIOS[0]);
      return (rf - FIB_RATIOS[0]) * lowSlope;
    }
    if (rf > FIB_RATIOS[lastIdx]) {
      const highSlope = 1.0 / (FIB_RATIOS[lastIdx] - FIB_RATIOS[lastIdx - 1]);
      return lastIdx + (rf - FIB_RATIOS[lastIdx]) * highSlope;
    }
    for (let i = 0; i < lastIdx; i++) {
      const lo = FIB_RATIOS[i];
      const hi = FIB_RATIOS[i + 1];
      if (rf >= lo && rf <= hi) {
        return i + (rf - lo) / (hi - lo);
      }
    }
    return lastIdx;
  }

  function fibGridToRatio(g) {
    const gf = Number(g);
    if (!Number.isFinite(gf)) return 0.5;
    const lastIdx = FIB_RATIOS.length - 1;
    if (gf < 0) {
      const lowSlope = FIB_RATIOS[1] - FIB_RATIOS[0];
      return FIB_RATIOS[0] + gf * lowSlope;
    }
    if (gf > lastIdx) {
      const highSlope = FIB_RATIOS[lastIdx] - FIB_RATIOS[lastIdx - 1];
      return FIB_RATIOS[lastIdx] + (gf - lastIdx) * highSlope;
    }
    const lo = Math.floor(gf);
    const hi = Math.min(lastIdx, lo + 1);
    const frac = gf - lo;
    return FIB_RATIOS[lo] + frac * (FIB_RATIOS[hi] - FIB_RATIOS[lo]);
  }

  function roundCleanEntryPrice(price) {
    const p = Number(price);
    if (!Number.isFinite(p) || p <= 0) return 0;
    let step;
    if (p >= 2000.0) step = 100.0;
    else if (p >= 1000.0) step = 50.0;
    else if (p >= 200.0) step = 10.0;
    else if (p >= 50.0) step = 5.0;
    else if (p >= 10.0) step = 1.0;
    else if (p >= 1.0) step = 0.5;
    else return _roundDec(p, 4);

    const rounded = _pyRoundInt(p / step) * step;
    const floorVal = p >= 1.0 ? step : 0.0001;
    return _roundDec(Math.max(floorVal, rounded), 4);
  }

  function _linearPercentile(sortedArr, qPct) {
    const n = sortedArr.length;
    if (!n) return 0;
    if (n === 1) return sortedArr[0];
    const pos = (qPct / 100.0) * (n - 1);
    const lo = Math.floor(pos);
    const hi = Math.ceil(pos);
    if (lo === hi) return sortedArr[lo];
    return sortedArr[lo] + (sortedArr[hi] - sortedArr[lo]) * (pos - lo);
  }

  function _describeFibGridBand(gridVal) {
    if (gridVal >= 6.0) {
      return `> 1.0 (高於目標價，約 ${fibGridToRatio(gridVal).toFixed(3)})`;
    }
    if (gridVal <= 0.0) {
      return `<= 0 (低於起漲點，約 ${fibGridToRatio(gridVal).toFixed(3)})`;
    }
    const loIdx = Math.max(0, Math.min(FIB_LABELS.length - 2, Math.floor(gridVal)));
    const hiIdx = loIdx + 1;
    return `${FIB_LABELS[loIdx]} ~ ${FIB_LABELS[hiIdx]}`;
  }

  function _parseBarTimestampMs(raw) {
    if (!raw) return NaN;
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      return raw > 1e12 ? raw : raw * 1000;
    }
    const str = String(raw).trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(str)) {
      return Date.parse(`${str}T00:00:00Z`);
    }
    return Date.parse(str);
  }

  function _formatCompactNum(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '0';
    return Number(n.toFixed(4)).toString();
  }

  function computeFibEntryLocal(dailyBars, spot, targetPrice, basePriceOverride) {
    if (!Array.isArray(dailyBars) || !dailyBars.length) {
      return {
        status: 'no_data',
        source: 'local',
        message: _tr('fib.noDailyData', null, '尚無日線歷史資料，無法推算斐波那契參考開倉價位。')
      };
    }

    const parsed = [];
    for (let i = 0; i < dailyBars.length; i++) {
      const b = dailyBars[i];
      if (!b) continue;
      const ts = _parseBarTimestampMs(b.date || b.timestamp);
      const hi = Number(b.high);
      const lo = Number(b.low);
      const cl = Number(b.close);
      if (Number.isFinite(ts) && Number.isFinite(hi) && Number.isFinite(lo) && Number.isFinite(cl) && cl > 0 && lo > 0) {
        const dStr = typeof b.date === 'string' && b.date.length >= 10
          ? b.date.slice(0, 10)
          : new Date(ts).toISOString().slice(0, 10);
        parsed.push({ ts, date: dStr, high: hi, low: lo, close: cl });
      }
    }

    if (!parsed.length) {
      return {
        status: 'no_data',
        source: 'local',
        message: _tr('fib.noValidCloses', null, '日線資料無有效收盤價，無法推算斐波那契參考開倉價位。')
      };
    }

    parsed.sort((a, b) => a.ts - b.ts);
    const lastBar = parsed[parsed.length - 1];
    const nowMs = lastBar.ts;
    const currentPrice = Number.isFinite(Number(spot)) && Number(spot) > 0 ? Number(spot) : lastBar.close;
    const DAY_MS = 86400000;

    // 1. Resolve 1-year takeoff low (Fib 0.0)
    let resolvedBase = null;
    let baseDate = null;
    let baseSource = 'auto_1y_low';
    const hasBaseOverride =
      basePriceOverride !== null &&
      basePriceOverride !== undefined &&
      basePriceOverride !== '' &&
      Number.isFinite(Number(basePriceOverride)) &&
      Number(basePriceOverride) > 0;

    if (hasBaseOverride) {
      resolvedBase = Number(basePriceOverride);
      baseSource = 'user';
    } else {
      const winStart = nowMs - 400 * DAY_MS;
      const winEnd = nowMs - 120 * DAY_MS;
      let yWin = parsed.filter((b) => b.ts >= winStart && b.ts <= winEnd);
      if (yWin.length < 10) {
        yWin = parsed.filter((b) => b.ts >= nowMs - 365 * DAY_MS);
      }
      if (!yWin.length) {
        yWin = parsed;
      }
      let minRow = yWin[0];
      for (let i = 1; i < yWin.length; i++) {
        if (yWin[i].low < minRow.low) minRow = yWin[i];
      }
      resolvedBase = minRow.low;
      baseDate = minRow.date;
      baseSource = 'auto_1y_low';
    }

    // 2. Resolve target price (Fib 1.0)
    const hasTarget =
      targetPrice !== null &&
      targetPrice !== undefined &&
      targetPrice !== '' &&
      Number.isFinite(Number(targetPrice)) &&
      Number(targetPrice) > 0;

    if (!hasTarget) {
      return {
        status: 'needs_target',
        source: 'local',
        message: _tr('fib.noAnalystTarget', null, '此標的尚無自動分析師平均目標價（例如加密貨幣或台股 ETF），請手動填入目標價以計算開倉價位。'),
        spot: _roundDec(currentPrice, 4),
        current_price: _roundDec(currentPrice, 4),
        base_price: _roundDec(resolvedBase, 4),
        base_date: baseDate,
        base_source: baseSource,
        target_price: null,
        target_source: 'none'
      };
    }

    const resolvedTarget = Number(targetPrice);
    const targetSource = 'user';

    if (resolvedTarget <= resolvedBase) {
      return {
        status: 'invalid_range',
        source: 'local',
        message: `目標價 (${resolvedTarget.toFixed(2)}) 須高於起漲價位 (${resolvedBase.toFixed(2)})，請調整目標價或手動指定起漲點。`,
        spot: _roundDec(currentPrice, 4),
        current_price: _roundDec(currentPrice, 4),
        base_price: _roundDec(resolvedBase, 4),
        base_date: baseDate,
        base_source: baseSource,
        target_price: _roundDec(resolvedTarget, 4),
        target_source: targetSource
      };
    }

    // 3. Extract half-year window (180 calendar days, fallback last 126 bars) & project onto Fib grid
    const halfStart = nowMs - 180 * DAY_MS;
    let halfDf = parsed.filter((b) => b.ts >= halfStart);
    if (halfDf.length < 10) {
      halfDf = parsed.slice(-Math.min(parsed.length, 126));
    }

    const span = resolvedTarget - resolvedBase;
    const gArr = halfDf.map((b) => ratioToFibGrid((b.close - resolvedBase) / span));
    let gSum = 0;
    for (let i = 0; i < gArr.length; i++) gSum += gArr[i];
    const meanGrid = gSum / gArr.length;
    const meanRatio = fibGridToRatio(meanGrid);
    const meanPrice = resolvedBase + meanRatio * span;

    const sortedG = gArr.slice().sort((a, b) => a - b);
    const p15Grid = _linearPercentile(sortedG, 15);
    const p85Grid = _linearPercentile(sortedG, 85);
    const rawSwingGrids = Math.max(0.0, p85Grid - p15Grid);
    const swingGrids = Math.max(0.5, Math.min(2.5, rawSwingGrids));
    const halfSwingGrids = 0.5 * swingGrids;

    let isAboveTargetRegime = false;
    let anchorGrid = meanGrid;
    let anchorLabel = _tr('fib.anchorMeanLabel', { ratio: meanRatio.toFixed(3) }, `半年均線位置 (${meanRatio.toFixed(3)})`);
    if (meanGrid > ABOVE_TARGET_CAP_GRID) {
      isAboveTargetRegime = true;
      anchorGrid = ABOVE_TARGET_CAP_GRID;
      anchorLabel = _tr('fib.anchorCapLabel', null, '0.786 基準線（長期高於目標價封頂）');
    }

    const entryGrid = Math.max(0.0, anchorGrid - halfSwingGrids);
    const entryRatio = fibGridToRatio(entryGrid);
    const rawEntryPrice = resolvedBase + entryRatio * span;
    const recommendedEntryPrice = roundCleanEntryPrice(rawEntryPrice);
    const distanceToSpotPct = ((recommendedEntryPrice - currentPrice) / Math.max(1e-8, currentPrice)) * 100.0;

    const fibLevels = FIB_RATIOS.map((r, idx) => ({
      ratio: r,
      label: FIB_LABELS[idx],
      price: _roundDec(resolvedBase + r * span, 4)
    }));

    const meanBandLabel = _describeFibGridBand(meanGrid);
    const ruleSummary = _tr(
      'fib.ruleSummary',
      {
        base: resolvedBase.toFixed(2),
        target: resolvedTarget.toFixed(2),
        band: meanBandLabel,
        swing: swingGrids.toFixed(2),
        half: halfSwingGrids.toFixed(2),
        anchor: anchorLabel,
        raw: rawEntryPrice.toFixed(2),
        entry: _formatCompactNum(recommendedEntryPrice)
      },
      `起漲點 ${resolvedBase.toFixed(2)} (0) → 目標價 ${resolvedTarget.toFixed(2)} (1)；` +
      `近半年平均回測位於 ${meanBandLabel}，震盪幅度 ${swingGrids.toFixed(2)} 格（半幅 ${halfSwingGrids.toFixed(2)} 格）。` +
      `基準採「${anchorLabel}」扣減 ${halfSwingGrids.toFixed(2)} 格得精算價 ${rawEntryPrice.toFixed(2)}，` +
      `取整數參考開倉價 ${_formatCompactNum(recommendedEntryPrice)}。`
    );

    return {
      status: 'ok',
      source: 'local',
      spot: _roundDec(currentPrice, 4),
      current_price: _roundDec(currentPrice, 4),
      base_price: _roundDec(resolvedBase, 4),
      base_date: baseDate,
      base_source: baseSource,
      target_price: _roundDec(resolvedTarget, 4),
      target_source: targetSource,
      half_year_bars: halfDf.length,
      mean_grid: _roundDec(meanGrid, 4),
      mean_ratio: _roundDec(meanRatio, 4),
      mean_price: _roundDec(meanPrice, 4),
      mean_band_label: meanBandLabel,
      swing_grids: _roundDec(swingGrids, 4),
      half_swing_grids: _roundDec(halfSwingGrids, 4),
      is_above_target_regime: isAboveTargetRegime,
      anchor_grid: _roundDec(anchorGrid, 4),
      anchor_label: anchorLabel,
      entry_grid: _roundDec(entryGrid, 4),
      entry_ratio: _roundDec(entryRatio, 4),
      raw_entry_price: _roundDec(rawEntryPrice, 4),
      recommended_entry_price: recommendedEntryPrice,
      distance_to_spot_pct: _roundDec(distanceToSpotPct, 2),
      fib_levels: fibLevels,
      rule_summary: ruleSummary
    };
  }

  async function fetchFibEntry(symbol, opts = {}) {
    const sym = String(symbol || '').trim();
    if (!sym) return { ok: false, status: 'error', error: 'missing symbol' };
    try {
      const params = new URLSearchParams({ symbol: sym });
      const tp = opts.targetPrice !== undefined ? opts.targetPrice : opts.target_price;
      const bp = opts.basePrice !== undefined ? opts.basePrice : opts.base_price;
      if (tp !== null && tp !== undefined && tp !== '' && Number.isFinite(Number(tp)) && Number(tp) > 0) {
        params.set('target_price', String(tp));
      }
      if (bp !== null && bp !== undefined && bp !== '' && Number.isFinite(Number(bp)) && Number(bp) > 0) {
        params.set('base_price', String(bp));
      }
      const res = await fetch(`/api/fib-entry?${params.toString()}`, { cache: 'no-store' });
      let json = null;
      try {
        json = await res.json();
      } catch (_) {}
      if (!res.ok || !json || typeof json !== 'object') {
        return {
          ok: false,
          status: 'error',
          error: (json && json.error) || `HTTP ${res.status}`,
          data: json
        };
      }
      return { ok: true, ...json, data: json };
    } catch (err) {
      return { ok: false, status: 'error', error: String((err && err.message) || err) };
    }
  }

  async function fetchQuantGlassHealth() {
    try {
      const res = await fetch('/api/qg/health', { cache: 'no-store' });
      let json = null;
      try {
        json = await res.json();
      } catch (_) {}
      if (!res.ok || !json || typeof json !== 'object') {
        return {
          ok: false,
          online: false,
          starting: false,
          workers: { trainable: false, kronos: false, autogluon: false },
          models: QG_MODELS.map((m) => m.id),
          error: (json && json.error) || `HTTP ${res.status}`
        };
      }
      return { ok: true, ...json, data: json };
    } catch (err) {
      return {
        ok: false,
        online: false,
        starting: false,
        workers: { trainable: false, kronos: false, autogluon: false },
        models: QG_MODELS.map((m) => m.id),
        error: String((err && err.message) || err)
      };
    }
  }

  async function startQuantGlassServices() {
    try {
      const res = await fetch('/api/qg/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
        cache: 'no-store'
      });
      let json = null;
      try {
        json = await res.json();
      } catch (_) {}
      if (!res.ok || !json || typeof json !== 'object') {
        return {
          ok: false,
          started: false,
          status: 'error',
          error: (json && json.error) || `HTTP ${res.status}`,
          data: json
        };
      }
      return { ok: true, ...json, data: json };
    } catch (err) {
      return {
        ok: false,
        started: false,
        status: 'error',
        error: String((err && err.message) || err)
      };
    }
  }

  function streamQuantGlassForecast(opts = {}) {
    const {
      symbol = '',
      timeframe = '1d',
      horizon = 30,
      modelIds,
      live = true,
      onEvent,
      onError,
      onClose
    } = opts;

    const idsStr = Array.isArray(modelIds)
      ? modelIds.filter(Boolean).join(',')
      : (typeof modelIds === 'string' && modelIds.trim()
        ? modelIds.trim()
        : QG_MODELS.map((m) => m.id).join(','));

    const params = new URLSearchParams({
      symbol: String(symbol || '').trim(),
      timeframe: String(timeframe || '1d'),
      horizon: String(Number.isFinite(Number(horizon)) ? Math.max(1, Math.round(Number(horizon))) : 30),
      model_ids: idsStr,
      live: live ? 'true' : 'false'
    });

    const url = `/api/qg/forecast/stream?${params.toString()}`;
    const es = new EventSource(url);
    let closed = false;
    let closeNotified = false;

    const notifyClose = () => {
      if (closeNotified) return;
      closeNotified = true;
      if (typeof onClose === 'function') {
        try {
          onClose();
        } catch (_) {}
      }
    };

    const close = () => {
      if (!closed) {
        closed = true;
        try {
          es.close();
        } catch (_) {}
      }
      notifyClose();
    };

    const EVENT_NAMES = [
      'stream_init',
      'gpu_queue_progress',
      'vram_eviction',
      'model_forecast',
      'model_error',
      'entry_signal',
      'stream_complete'
    ];

    EVENT_NAMES.forEach((evName) => {
      es.addEventListener(evName, (evt) => {
        if (closed) return;
        let payload = null;
        if (evt && typeof evt.data === 'string' && evt.data.length) {
          try {
            payload = JSON.parse(evt.data);
          } catch (_) {
            payload = evt.data;
          }
        }
        if (typeof onEvent === 'function') {
          onEvent(evName, payload, evt);
        }
        if (evName === 'stream_complete') {
          close();
        }
      });
    });

    es.onerror = (err) => {
      if (closed) return;
      closed = true;
      try {
        es.close();
      } catch (_) {}
      if (typeof onError === 'function') {
        onError(err);
      }
      notifyClose();
    };

    return { close, url, eventSource: es };
  }

  function _median(arr) {
    if (!arr.length) return 0;
    const s = arr.slice().sort((a, b) => a - b);
    const mid = Math.floor(s.length / 2);
    return s.length % 2 === 1 ? s[mid] : 0.5 * (s[mid - 1] + s[mid]);
  }

  function _extractPredictionRecord(raw) {
    if (!raw || typeof raw !== 'object') return null;
    if (raw.prediction && Array.isArray(raw.prediction.quantiles)) {
      return raw.prediction;
    }
    if (Array.isArray(raw.quantiles)) {
      return raw;
    }
    return null;
  }

  function _buildTerminalHistFromPaths(paths, binCount = 18) {
    const terminalVals = [];
    for (let i = 0; i < paths.length; i++) {
      const p = paths[i];
      if (!Array.isArray(p) || !p.length) continue;
      const last = Number(p[p.length - 1]);
      if (Number.isFinite(last)) terminalVals.push(last);
    }
    if (terminalVals.length < 4) return null;
    const minV = Math.min(...terminalVals);
    const maxV = Math.max(...terminalVals);
    const bins = new Array(binCount).fill(0);
    const span = maxV - minV || 1;
    for (let i = 0; i < terminalVals.length; i++) {
      const idx = Math.min(binCount - 1, Math.max(0, Math.floor(((terminalVals[i] - minV) / span) * binCount)));
      bins[idx]++;
    }
    return { bins, min: minV, max: maxV };
  }

  function _buildTerminalHistFromQuantiles(q10, q25, q50, q75, q90, binCount = 18) {
    const lowSpread = Math.max(q50 - q10, (q90 - q10) * 0.25, Math.abs(q50) * 0.002, 1e-6);
    const hiSpread = Math.max(q90 - q50, (q90 - q10) * 0.25, Math.abs(q50) * 0.002, 1e-6);
    const minV = q10 - 0.18 * lowSpread;
    const maxV = q90 + 0.18 * hiSpread;
    const span = Math.max(1e-6, maxV - minV);

    // Strictly monotonic piecewise-linear CDF anchors
    const xs = [minV, q10, q25, q50, q75, q90, maxV];
    const ps = [0.02, 0.10, 0.25, 0.50, 0.75, 0.90, 0.98];
    for (let i = 1; i < xs.length; i++) {
      if (xs[i] <= xs[i - 1]) xs[i] = xs[i - 1] + span * 1e-4;
    }

    const cdf = (x) => {
      if (x <= xs[0]) return 0;
      if (x >= xs[xs.length - 1]) return 1;
      for (let i = 0; i < xs.length - 1; i++) {
        if (x >= xs[i] && x <= xs[i + 1]) {
          const frac = (x - xs[i]) / (xs[i + 1] - xs[i]);
          return ps[i] + frac * (ps[i + 1] - ps[i]);
        }
      }
      return 1;
    };

    const bins = new Array(binCount).fill(0);
    const binW = span / binCount;
    for (let b = 0; b < binCount; b++) {
      const lo = minV + b * binW;
      const hi = lo + binW;
      bins[b] = Math.max(0.002, cdf(hi) - cdf(lo)) * 100;
    }
    return { bins, min: minV, max: maxV };
  }

  function computeGroupForecasts(predictionsMap, enabledModelIds, spot, horizonDays) {
    const getPred = (mid) => {
      if (!predictionsMap) return null;
      if (typeof predictionsMap.get === 'function') return predictionsMap.get(mid) || null;
      return predictionsMap[mid] || null;
    };

    let enabledSet;
    if (enabledModelIds instanceof Set) {
      enabledSet = enabledModelIds;
    } else if (Array.isArray(enabledModelIds)) {
      enabledSet = new Set(enabledModelIds);
    } else {
      enabledSet = new Set(QG_MODELS.map((m) => m.id));
    }

    const safeSpot = Number.isFinite(Number(spot)) && Number(spot) > 0 ? Number(spot) : null;
    const reqHorizon = Number.isFinite(Number(horizonDays)) && Number(horizonDays) > 0
      ? Math.floor(Number(horizonDays))
      : 0;

    // Extract Kronos sample paths if enabled
    const samplePaths = [];
    if (enabledSet.has('kronos-small')) {
      const kPred = _extractPredictionRecord(getPred('kronos-small'));
      const rawPaths = kPred && Array.isArray(kPred.sample_paths) ? kPred.sample_paths : [];
      const limit = Math.min(rawPaths.length, 32);
      for (let i = 0; i < limit; i++) {
        const rp = rawPaths[i];
        if (!Array.isArray(rp) || !rp.length) continue;
        const clean = rp.map(Number).filter(Number.isFinite);
        if (!clean.length) continue;
        const anchor = safeSpot !== null ? safeSpot : clean[0];
        samplePaths.push([anchor, ...clean]);
      }
    }

    const groups = {};
    let maxActiveHorizon = reqHorizon;

    Object.keys(QG_GROUPS).forEach((groupKey) => {
      const gDef = QG_GROUPS[groupKey];
      const activePreds = [];
      const activeModelIds = [];

      for (let i = 0; i < gDef.modelIds.length; i++) {
        const mid = gDef.modelIds[i];
        if (!enabledSet.has(mid)) continue;
        const pred = _extractPredictionRecord(getPred(mid));
        if (pred && Array.isArray(pred.quantiles) && pred.quantiles.length > 0) {
          activePreds.push(pred);
          activeModelIds.push(mid);
        }
      }

      if (!activePreds.length) {
        groups[groupKey] = {
          id: gDef.id,
          label: gDef.label,
          modelIds: gDef.modelIds.slice(),
          activeModelIds: [],
          activeCount: 0,
          horizonDays: reqHorizon,
          bands: null,
          summary: [],
          terminalP50: null,
          terminalRetPct: null,
          terminalHist: null,
          hasMock: false
        };
        return;
      }

      const stepsCount = Math.max(...activePreds.map((p) => p.quantiles.length));
      if (stepsCount > maxActiveHorizon) maxActiveHorizon = stepsCount;

      const anchor = safeSpot !== null ? safeSpot : Number(activePreds[0].quantiles[0].q50);
      const bands = {
        p10: [anchor],
        p25: [anchor],
        p50: [anchor],
        p75: [anchor],
        p90: [anchor]
      };

      for (let t = 0; t < stepsCount; t++) {
        const q10s = [];
        const q25s = [];
        const q50s = [];
        const q75s = [];
        const q90s = [];

        for (let k = 0; k < activePreds.length; k++) {
          const q = activePreds[k].quantiles[t];
          if (!q) continue;
          const v10 = Number(q.q10);
          const v25 = Number(q.q25);
          const v50 = Number(q.q50);
          const v75 = Number(q.q75);
          const v90 = Number(q.q90);
          if (Number.isFinite(v50)) {
            q50s.push(v50);
            q10s.push(Number.isFinite(v10) ? v10 : v50);
            q25s.push(Number.isFinite(v25) ? v25 : v50);
            q75s.push(Number.isFinite(v75) ? v75 : v50);
            q90s.push(Number.isFinite(v90) ? v90 : v50);
          }
        }

        if (!q50s.length) continue;
        const m50 = _median(q50s);
        const m25 = Math.min(_median(q25s), m50);
        const m10 = Math.min(_median(q10s), m25);
        const m75 = Math.max(_median(q75s), m50);
        const m90 = Math.max(_median(q90s), m75);

        bands.p10.push(m10);
        bands.p25.push(m25);
        bands.p50.push(m50);
        bands.p75.push(m75);
        bands.p90.push(m90);
      }

      const end = bands.p50.length - 1;
      const denom = Math.max(1e-8, anchor);
      const summary = [
        { key: 'P90', price: bands.p90[end], pct: ((bands.p90[end] - anchor) / denom) * 100 },
        { key: 'P75', price: bands.p75[end], pct: ((bands.p75[end] - anchor) / denom) * 100 },
        { key: 'P50', price: bands.p50[end], pct: ((bands.p50[end] - anchor) / denom) * 100 },
        { key: 'P25', price: bands.p25[end], pct: ((bands.p25[end] - anchor) / denom) * 100 },
        { key: 'P10', price: bands.p10[end], pct: ((bands.p10[end] - anchor) / denom) * 100 }
      ];

      const useKronosHist =
        activeModelIds.length === 1 &&
        activeModelIds[0] === 'kronos-small' &&
        samplePaths.length >= 4;

      const terminalHist =
        (useKronosHist && _buildTerminalHistFromPaths(samplePaths, 18)) ||
        _buildTerminalHistFromQuantiles(
          bands.p10[end],
          bands.p25[end],
          bands.p50[end],
          bands.p75[end],
          bands.p90[end],
          18
        );

      groups[groupKey] = {
        id: gDef.id,
        label: gDef.label,
        modelIds: gDef.modelIds.slice(),
        activeModelIds,
        activeCount: activeModelIds.length,
        horizonDays: end,
        bands,
        summary,
        terminalP50: bands.p50[end],
        terminalRetPct: ((bands.p50[end] - anchor) / denom) * 100,
        terminalHist,
        hasMock: activePreds.some((p) => Boolean(p.is_mock))
      };
    });

    // Macro vs Tech divergence
    let macroTechDiff = null;
    if (groups.tech.activeCount > 0 && groups.macro.activeCount > 0) {
      const tBands = groups.tech.bands;
      const mBands = groups.macro.bands;
      const tEnd = tBands.p50.length - 1;
      const mEnd = mBands.p50.length - 1;
      const techP50 = tBands.p50[tEnd];
      const macroP50 = mBands.p50[mEnd];
      const anchor = safeSpot !== null ? safeSpot : tBands.p50[0];
      const spreadPrice = macroP50 - techP50;
      const spreadPct = (spreadPrice / Math.max(1e-8, anchor)) * 100;

      const lo = Math.max(mBands.p10[mEnd], tBands.p10[tEnd]);
      const hi = Math.min(mBands.p90[mEnd], tBands.p90[tEnd]);
      const uLo = Math.min(mBands.p10[mEnd], tBands.p10[tEnd]);
      const uHi = Math.max(mBands.p90[mEnd], tBands.p90[tEnd]);
      const overlapPct = lo < hi ? ((hi - lo) / Math.max(1e-8, uHi - uLo)) * 100 : 0;

      let regimeLabel = _tr('models.divergenceConverge', null, '收斂');
      if (spreadPct > 0.35) regimeLabel = _tr('models.divergenceMacroBull', null, '總經偏多');
      else if (spreadPct < -0.35) regimeLabel = _tr('models.divergenceMacroBear', null, '總經偏空');

      macroTechDiff = {
        spreadPrice,
        spreadPct,
        overlapPct,
        regimeLabel,
        macroP50,
        techP50
      };
    }

    // Per-model summary map
    const perModel = {};
    QG_MODELS.forEach((m) => {
      const pred = _extractPredictionRecord(getPred(m.id));
      const enabled = enabledSet.has(m.id);
      if (pred && Array.isArray(pred.quantiles) && pred.quantiles.length > 0) {
        const rawQ50 = pred.quantiles.map((q) => Number(q.q50)).filter(Number.isFinite);
        const anchor = safeSpot !== null ? safeSpot : (rawQ50[0] || 0);
        const q50 = rawQ50.length ? [anchor, ...rawQ50] : [];
        const terminalP50 = q50.length ? q50[q50.length - 1] : null;
        const pct = terminalP50 !== null && anchor > 0
          ? ((terminalP50 - anchor) / anchor) * 100
          : null;
        perModel[m.id] = {
          modelId: m.id,
          q50,
          terminalP50,
          pct,
          enabled,
          hasData: q50.length > 1,
          isMock: Boolean(pred.is_mock),
          latencyMs: Number.isFinite(Number(pred.latency_ms)) ? Number(pred.latency_ms) : null,
          color: m.color,
          shortName: m.shortName,
          label: m.label,
          group: m.group
        };
      } else {
        perModel[m.id] = {
          modelId: m.id,
          q50: [],
          terminalP50: null,
          pct: null,
          enabled,
          hasData: false,
          isMock: false,
          latencyMs: null,
          color: m.color,
          shortName: m.shortName,
          label: m.label,
          group: m.group
        };
      }
    });

    return {
      spot: safeSpot,
      horizonDays: maxActiveHorizon || reqHorizon || 30,
      groups,
      perModel,
      samplePaths,
      macroTechDiff,
      activeCount: groups.composite.activeCount
    };
  }

  async function fetchSavedState() {
    try {
      const res = await fetch('/api/state', { cache: 'no-store' });
      if (!res.ok) return { ok: false, exists: false, state: null };
      const data = await res.json();
      if (!data || typeof data !== 'object') return { ok: false, exists: false, state: null };
      return data;
    } catch (_) {
      return { ok: false, exists: false, state: null };
    }
  }

  async function persistSavedState(snapshot) {
    try {
      const res = await fetch('/api/state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify(snapshot)
      });
      if (!res.ok) return { ok: false };
      return await res.json();
    } catch (_) {
      return { ok: false };
    }
  }

  async function clearSavedState() {
    try {
      const res = await fetch('/api/state', { method: 'DELETE' });
      if (!res.ok) return { ok: false };
      return await res.json();
    } catch (_) {
      return { ok: false };
    }
  }

  async function fetchWatchlist() {
    try {
      const res = await fetch('/api/watchlist', { cache: 'no-store' });
      if (!res.ok) return { ok: false, items: [] };
      const data = await res.json();
      if (!data || !Array.isArray(data.items)) return { ok: false, items: [] };
      return data;
    } catch (_) {
      return { ok: false, items: [] };
    }
  }

  async function addWatchlistSymbol(symbol, name) {
    try {
      const res = await fetch('/api/watchlist', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ symbol, name: name || '' })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data || !data.ok) {
        return { ok: false, error: (data && data.error) || `HTTP ${res.status}`, items: data.items || [] };
      }
      return data;
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err), items: [] };
    }
  }

  async function removeWatchlistSymbol(symbol) {
    try {
      const res = await fetch(`/api/watchlist?symbol=${encodeURIComponent(symbol)}`, {
        method: 'DELETE',
        headers: { Accept: 'application/json' }
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data || !data.ok) {
        return { ok: false, error: (data && data.error) || `HTTP ${res.status}`, items: data.items || [] };
      }
      return data;
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err), items: [] };
    }
  }

  async function fetchFundamentals(symbol) {
    const sym = String(symbol || '').trim();
    if (!sym) return { ok: false, available: false };
    try {
      const res = await fetch(`/api/fundamentals?symbol=${encodeURIComponent(sym)}`, { cache: 'no-store' });
      if (!res.ok) return { ok: false, available: false };
      const data = await res.json();
      if (!data || typeof data !== 'object') return { ok: false, available: false };
      return data;
    } catch (_) {
      return { ok: false, available: false };
    }
  }

  async function fetchMarginBalance(symbol) {
    const sym = String(symbol || '').trim();
    if (!sym) return { ok: false, available: false, series: [] };
    try {
      const res = await fetch(`/api/margin?symbol=${encodeURIComponent(sym)}`, { cache: 'no-store' });
      if (!res.ok) return { ok: false, available: false, reason: `HTTP ${res.status}`, series: [] };
      const data = await res.json();
      if (!data || typeof data !== 'object') return { ok: false, available: false, series: [] };
      return data;
    } catch (_) {
      return { ok: false, available: false, reason: _tr('charts.marginConnFail', null, '融資資料連線失敗'), series: [] };
    }
  }

  async function fetchWatchlistNews(opts = {}) {
    const {
      refresh = false,
      days = 7,
      symbol = 'ALL',
      market = 'ALL',
      majorOnly = false
    } = opts;
    const params = new URLSearchParams();
    if (refresh) params.set('refresh', '1');
    params.set('days', String(days));
    params.set('symbol', symbol);
    params.set('market', market);
    if (majorOnly) params.set('major_only', '1');
    try {
      const res = await fetch(`/api/watchlist/news?${params.toString()}`, { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data || !data.ok) {
        return { ok: false, error: (data && data.error) || `HTTP ${res.status}`, items: [], count24h: 0, degradedSources: [] };
      }
      return { ok: true, ...data };
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err), items: [], count24h: 0, degradedSources: [] };
    }
  }

  async function translateWatchlistNewsSummary(id, text, lang = 'zh-Hant') {
    try {
      const res = await fetch('/api/watchlist/news/translate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, text, lang }),
        cache: 'no-store'
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data) {
        return { ok: false, translated: false, text: '', fallbackReason: (data && data.fallbackReason) || `HTTP ${res.status}` };
      }
      return { ok: true, translated: Boolean(data.translated), text: data.translated || '', fallbackReason: data.fallbackReason || null };
    } catch (err) {
      return { ok: false, translated: false, text: '', fallbackReason: String((err && err.message) || err) };
    }
  }

  function _computeEmaDerivatives(values) {
    const n = values.length;
    if (n < 2) {
      return { d1: new Array(n).fill(null), d2: new Array(n).fill(null) };
    }
    const ema = (arr, alpha) => {
      const out = new Array(arr.length).fill(null);
      let prev = null;
      for (let i = 0; i < arr.length; i++) {
        const v = arr[i];
        if (v === null || v === undefined || !Number.isFinite(v)) continue;
        prev = prev === null ? v : alpha * v + (1 - alpha) * prev;
        out[i] = prev;
      }
      return out;
    };

    const longSeries = n >= 60;
    const alphaS = longSeries ? 0.16 : 0.25;
    const alphaD1 = longSeries ? 0.18 : 0.28;
    const alphaD2 = longSeries ? 0.18 : 0.26;

    const s = ema(values, alphaS);
    const d1Raw = new Array(n).fill(null);
    for (let i = 1; i < n; i++) {
      if (Number.isFinite(s[i]) && Number.isFinite(s[i - 1])) {
        d1Raw[i] = s[i] - s[i - 1];
      }
    }
    const d1 = ema(d1Raw, alphaD1);

    const d2Raw = new Array(n).fill(null);
    for (let i = 2; i < n; i++) {
      if (Number.isFinite(d1[i]) && Number.isFinite(d1[i - 1])) {
        d2Raw[i] = d1[i] - d1[i - 1];
      }
    }
    const d2 = ema(d2Raw, alphaD2);
    return { d1, d2 };
  }

  function calcMarginSeries(bars, payload) {
    const barCount = Array.isArray(bars) ? bars.length : 0;
    if (!payload || payload.loading) {
      return {
        hasData: false,
        loading: true,
        label: _tr('charts.marginBalance', null, '融資餘額'),
        reason: _tr('charts.marginLoading', null, '融資資料載入中…'),
        values: new Array(barCount).fill(null),
        d1: new Array(barCount).fill(null),
        d2: new Array(barCount).fill(null),
        sourceDates: new Array(barCount).fill(null)
      };
    }
    const rawSeries = Array.isArray(payload.series) ? payload.series : [];
    if (!payload.available || !rawSeries.length || !barCount) {
      return {
        hasData: false,
        loading: false,
        kind: payload.kind || '',
        label: payload.label || _tr('charts.marginBalance', null, '融資餘額'),
        reason: payload.reason || _tr('charts.marginNoData', null, '暫無融資餘額資料'),
        values: new Array(barCount).fill(null),
        d1: new Array(barCount).fill(null),
        d2: new Array(barCount).fill(null),
        sourceDates: new Array(barCount).fill(null)
      };
    }

    const native = rawSeries
      .filter((pt) => pt && Number.isFinite(Number(pt.value)))
      .map((pt) => ({
        date: String(pt.date || ''),
        month: String(pt.month || String(pt.date || '').slice(0, 7)),
        value: Number(pt.value)
      }));

    if (!native.length) {
      return {
        hasData: false,
        loading: false,
        kind: payload.kind || '',
        label: payload.label || _tr('charts.marginBalance', null, '融資餘額'),
        reason: payload.reason || _tr('charts.marginNoData', null, '暫無融資餘額資料'),
        values: new Array(barCount).fill(null),
        d1: new Array(barCount).fill(null),
        d2: new Array(barCount).fill(null),
        sourceDates: new Array(barCount).fill(null)
      };
    }

    const { d1: natD1, d2: natD2 } = _computeEmaDerivatives(native.map((pt) => pt.value));
    const isMonthly = payload.cadence === 'monthly';

    const values = new Array(barCount).fill(null);
    const d1 = new Array(barCount).fill(null);
    const d2 = new Array(barCount).fill(null);
    const sourceDates = new Array(barCount).fill(null);

    let ptr = -1;
    for (let i = 0; i < barCount; i++) {
      const bDate = String(bars[i].date || '');
      const bKey = isMonthly ? bDate.slice(0, 7) : bDate;
      while (ptr + 1 < native.length) {
        const nKey = isMonthly ? native[ptr + 1].month : native[ptr + 1].date;
        if (nKey <= bKey) ptr++;
        else break;
      }
      if (ptr >= 0) {
        values[i] = native[ptr].value;
        d1[i] = natD1[ptr];
        d2[i] = natD2[ptr];
        sourceDates[i] = isMonthly ? native[ptr].month : native[ptr].date;
      }
    }

    return {
      hasData: true,
      loading: false,
      kind: payload.kind || '',
      label: payload.label || _tr('charts.marginBalance', null, '融資餘額'),
      unit: payload.unit || '',
      cadence: payload.cadence || 'daily',
      sourceName: payload.sourceName || '',
      values,
      d1,
      d2,
      sourceDates
    };
  }

  function formatPrice(val, decimals, tick) {
    const num = tick && tick > 0 ? Math.round(val / tick) * tick : Number(val);
    if (decimals === 0) {
      return Math.round(num).toLocaleString('en-US', { maximumFractionDigits: 0 });
    }
    return num.toLocaleString('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals
    });
  }

  function formatVolume(v) {
    if (!v || v <= 0 || !Number.isFinite(v)) return '--';
    if (v >= 1e8) {
      // zh/ja use the 億 (100M) unit; en reads better in millions.
      const lang = global.QuantI18n && typeof global.QuantI18n.getLang === 'function'
        ? global.QuantI18n.getLang()
        : 'zh-Hant';
      if (lang === 'en') return (v / 1e6).toFixed(2) + 'M';
      return (v / 1e8).toFixed(2) + _tr('common.volumeUnitYi', null, '億');
    }
    if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
    if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
    return String(Math.round(v));
  }

  global.QuantData = {
    QUICK_UNIVERSE,
    ASSET_CONFIGS,
    ASSETS,
    MACRO_SNAPSHOT,
    QG_MODELS,
    QG_GROUPS,
    FIB_RATIOS,
    FIB_LABELS,
    assetDisplayName,
    calcSMA,
    calcEMA,
    calcVolSMA,
    calcBollinger,
    calcRSI,
    calcMACD,
    calcATR,
    calcRollingVWAP,
    calcLiquidityHunter,
    calcVolumeProfileAndSR,
    calcSmartMoneyVolume,
    calcPEValuation,
    calcPBValuation,
    calcMarginSeries,
    aggregateMonthlyFromDaily,
    computeQuantStats,
    normalizeSymbolInput,
    fetchLiveChartAsset,
    fetchLiveQuotes,
    fetchLiveMacro,
    fetchCrossAssetHistory,
    applyLiveQuotePatch,
    resolveSymbol,
    runMonteCarlo,
    ratioToFibGrid,
    fibGridToRatio,
    roundCleanEntryPrice,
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
    fetchWatchlistNews,
    translateWatchlistNewsSummary,
    fetchQuantGlassHealth,
    startQuantGlassServices,
    streamQuantGlassForecast,
    computeGroupForecasts,
    formatPrice,
    formatVolume
  };
})(window);
