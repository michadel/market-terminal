/**
 * TradingView Lightweight Charts v5.3 Multi-Pane Engine + Drawing Tools
 * - Pane 0: Candlesticks + Overlays (MA, Bollinger Bands, VWAP) + Order PriceLines
 * - Pane 1: Volume Histogram + Fast/Slow Volume Moving Averages (VMA)
 * - Pane 2 (optional): RSI(14) sub-pane with 70/30 reference lines
 * - Interactive Drawing Overlay: Trendline, H-Line, Price Zone Rect, Ruler, Magnet OHLC
 */
(function (global) {
  'use strict';

  const _chartInstances = new Set();

  function _tr(key, vars, fb) {
    if (global.QuantI18n && typeof global.QuantI18n.t === 'function') {
      return global.QuantI18n.t(key, vars, fb);
    }
    return typeof fb === 'string' ? fb : String(key || '');
  }

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function refreshLocale() {
    _chartInstances.forEach((inst) => {
      if (!inst) return;
      try {
        if (typeof inst._renderPaneLegends === 'function') {
          inst._renderPaneLegends(inst.lastHoverEntry);
          inst._renderDrawings();
          inst._renderIndicators();
        } else if (typeof inst.render === 'function') {
          if (typeof inst._computeStats === 'function') inst._computeStats();
          inst.render();
        }
      } catch (_) {
        /* ignore detached chart instances */
      }
    });
  }

  function getThemeVars() {
    const cs = getComputedStyle(document.documentElement);
    const get = (name) => cs.getPropertyValue(name).trim();
    return {
      themeName: document.documentElement.getAttribute('data-theme') || 'bloomberg',
      canvasBg: get('--bg-canvas'),
      panelBg: get('--bg-panel'),
      headBg: get('--bg-head'),
      border: get('--border'),
      textPrimary: get('--text-primary'),
      textSecondary: get('--text-secondary'),
      textMuted: get('--text-muted'),
      accent: get('--accent'),
      accentContrast: get('--accent-contrast'),
      accent2: get('--accent-2'),
      gridLine: get('--grid-line'),
      crosshair: get('--crosshair'),
      up: get('--up'),
      upSoft: get('--up-soft'),
      down: get('--down'),
      downSoft: get('--down-soft'),
      ma1: get('--ma1'),
      ma2: get('--ma2'),
      ma3: get('--ma3'),
      vwap: get('--vwap'),
      borderStrong: get('--border-strong') || get('--border'),
      volUp: get('--vol-up') || 'rgba(8, 153, 129, 0.72)',
      volDown: get('--vol-down') || 'rgba(242, 54, 69, 0.72)',
      volUpHi: get('--vol-up-hi') || 'rgba(8, 153, 129, 0.96)',
      volDownHi: get('--vol-down-hi') || 'rgba(242, 54, 69, 0.96)',
      macdUp: get('--macd-up') || 'rgba(8, 153, 129, 0.85)',
      macdUpFade: get('--macd-up-fade') || 'rgba(8, 153, 129, 0.40)',
      macdDown: get('--macd-down') || 'rgba(242, 54, 69, 0.85)',
      macdDownFade: get('--macd-down-fade') || 'rgba(242, 54, 69, 0.40)',
      fontMono: get('--font-mono'),
      isHollowUp: document.documentElement.getAttribute('data-kfill') === 'hollow'
    };
  }

  class TVCandlestickChart {
    constructor(container, overlaySvg, opts) {
      this.container = container;
      this.overlaySvg = overlaySvg;
      this.indicatorSvg = opts.indicatorSvg || null;
      this.paneLegendsEl = opts.paneLegendsEl || null;
      this.onHover = opts.onHover || function () {};
      this.onCrosshairMove = typeof opts.onCrosshairMove === 'function' ? opts.onCrosshairMove : null;
      this.defaultVisibleBars = opts.defaultVisibleBars || 140;
      this.visibleBars = this.defaultVisibleBars;
      this.clipId = `clip_${container.id || Math.random().toString(36).slice(2, 8)}`;
      this.indClipId = `ind_${this.clipId}`;

      this.bars = [];
      this.barMap = new Map();
      this.overlays = [];
      this.overlaySeries = [];
      this.orderLines = [];
      this.orderLineHandles = [];
      this.userHLines = [];
      this.drawings = [];
      this.pendingDraw = null;
      this.hoverPoint = null;
      this.lastHoverEntry = null;
      this._syncingRemote = false;
      this._remoteCrosshairActive = false;
      this._crosshairVis = { vert: true, horz: true };

      this.activeTool = 'crosshair';
      this.magnet = false;
      this.gridVisible = true;
      this.scaleMode = 'normal'; // normal | log | pct
      this.autoScale = true;
      this.showOrderLines = true;
      this.showVMA = true;
      this.showMACD = true;
      this.showRSI = false;
      this.showPE = false;
      this.showPB = false;
      this.showMargin = false;
      this.showLIQ = true;
      this.showSR = true;
      this.showSMV = false;
      this.showForecast = false;
      this.forecastData = null;
      this.forecastDaysPerBar = 1;

      this.vmaFastData = [];
      this.vmaSlowData = [];
      this.vmaFastPeriod = 5;
      this.vmaSlowPeriod = 20;
      this.macdData = null;
      this.macdParams = { fast: 12, slow: 26, signal: 9 };
      this.rsiData = [];
      this.rsiPeriod = 14;
      this.liqSignals = [];
      this.vpSrData = null;
      this.smvData = null;
      this.smvZ = 2.0;
      this.peData = null;
      this.pbData = null;
      this.marginData = null;

      this.subPaneOrder = [];
      this.macdHistSeries = null;
      this.macdDifSeries = null;
      this.macdDeaSeries = null;
      this.macdZeroLine = null;
      this.rsiSeries = null;
      this.rsiPriceLines = [];
      this.peSeries = null;
      this.peSeriesAll = [];
      this.peTargetLine = null;
      this.pbSeries = null;
      this.pbSeriesAll = [];
      this.pbTargetLine = null;
      _chartInstances.add(this);
      this.marginSeries = null;
      this.marginD1HistSeries = null;
      this.marginD1LineSeries = null;
      this.marginD1ZeroLine = null;
      this.marginD2HistSeries = null;
      this.marginD2LineSeries = null;
      this.marginD2ZeroLine = null;
      this._rafOverlayPending = false;

      this.decimals = 2;
      this.tick = 0.01;

      const t = getThemeVars();
      this.chart = global.LightweightCharts.createChart(container, {
        autoSize: true,
        layout: {
          background: { type: global.LightweightCharts.ColorType.Solid, color: t.canvasBg },
          textColor: t.textMuted,
          fontFamily: t.fontMono,
          fontSize: 10,
          attributionLogo: true,
          panes: {
            enableResize: true,
            separatorColor: t.borderStrong,
            separatorHoverColor: t.accent
          }
        },
        grid: {
          vertLines: { color: t.gridLine, visible: true },
          horzLines: { color: t.gridLine, visible: true }
        },
        crosshair: {
          mode: global.LightweightCharts.CrosshairMode.Normal,
          vertLine: {
            color: t.crosshair,
            width: 1,
            style: global.LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: t.headBg
          },
          horzLine: {
            color: t.crosshair,
            width: 1,
            style: global.LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: t.headBg
          }
        },
        rightPriceScale: {
          borderColor: t.border,
          scaleMargins: { top: 0.06, bottom: 0.06 }
        },
        timeScale: {
          borderColor: t.border,
          rightOffset: 4,
          barSpacing: 5,
          minBarSpacing: 1.5
        }
      });

      // Pane 0: Candlesticks
      this.candleSeries = this.chart.addSeries(
        global.LightweightCharts.CandlestickSeries,
        {
          upColor: t.isHollowUp ? t.canvasBg : t.up,
          downColor: t.down,
          borderUpColor: t.up,
          borderDownColor: t.down,
          wickUpColor: t.up,
          wickDownColor: t.down,
          borderVisible: true,
          wickVisible: true
        },
        0
      );

      // Pane 1: Dedicated Volume Pane + Fast/Slow Volume MAs
      this.volumeSeries = this.chart.addSeries(
        global.LightweightCharts.HistogramSeries,
        {
          priceFormat: { type: 'volume' },
          lastValueVisible: true,
          priceLineVisible: false
        },
        1
      );
      try {
        this.volumeSeries.priceScale().applyOptions({
          scaleMargins: { top: 0.22, bottom: 0.02 }
        });
      } catch (_) {}

      this.vmaFastSeries = this.chart.addSeries(
        global.LightweightCharts.LineSeries,
        {
          color: t.ma1,
          lineWidth: 1.3,
          priceFormat: { type: 'volume' },
          lastValueVisible: false,
          priceLineVisible: false,
          crosshairMarkerVisible: false
        },
        1
      );

      this.vmaSlowSeries = this.chart.addSeries(
        global.LightweightCharts.LineSeries,
        {
          color: t.ma2,
          lineWidth: 1.3,
          priceFormat: { type: 'volume' },
          lastValueVisible: false,
          priceLineVisible: false,
          crosshairMarkerVisible: false
        },
        1
      );

      this._balancePanes();
      this._bindChartEvents();
      this._bindDrawingEvents();
    }

    _balancePanes() {
      const panes = this.chart.panes();
      const n = panes.length;
      let weights;
      if (n <= 2) {
        weights = [0.75, 0.25];
      } else if (n === 3) {
        weights = [0.56, 0.22, 0.22];
      } else if (n === 4) {
        weights = [0.46, 0.19, 0.19, 0.16];
      } else if (n === 5) {
        weights = [0.40, 0.16, 0.16, 0.14, 0.14];
      } else if (n === 6) {
        weights = [0.38, 0.12, 0.13, 0.15, 0.11, 0.11];
      } else {
        const subWeight = 0.66 / (n - 1);
        weights = [0.34, ...new Array(n - 1).fill(subWeight)];
      }
      for (let i = 0; i < n; i++) {
        if (panes[i] && weights[i] !== undefined) {
          panes[i].setStretchFactor(weights[i]);
        }
      }
    }

    _scheduleOverlaySync() {
      if (this._rafOverlayPending) return;
      this._rafOverlayPending = true;
      requestAnimationFrame(() => {
        this._rafOverlayPending = false;
        this._renderDrawings();
        this._renderIndicators();
        this._renderPaneLegends(this.lastHoverEntry);
      });
    }

    _bindChartEvents() {
      this.container.addEventListener('pointerenter', () => {
        this._remoteCrosshairActive = false;
        this._setCrosshairLinesVisible(true, true);
      }, { passive: true });

      this.chart.subscribeCrosshairMove((param) => {
        if (this._syncingRemote) return;
        if (param && param.point) {
          this._remoteCrosshairActive = false;
          this._setCrosshairLinesVisible(true, true);
        }
        if (!param || (!param.time && !param.point)) {
          this.lastHoverEntry = null;
          this._renderPaneLegends(null);
          this.onHover(null);
          if (this.onCrosshairMove) this.onCrosshairMove(null);
          return;
        }
        const entry = param.time ? (this.barMap.get(param.time) || null) : null;
        let hoverPrice = null;
        if (
          param.point &&
          Number.isFinite(param.point.y) &&
          (param.paneIndex === undefined || param.paneIndex === 0)
        ) {
          const rawP = this.candleSeries.coordinateToPrice(param.point.y);
          if (Number.isFinite(rawP)) hoverPrice = rawP;
        }
        this.lastHoverEntry = entry;
        this._renderPaneLegends(entry);
        this.onHover(entry);
        if (this.onCrosshairMove) {
          this.onCrosshairMove({ time: param.time || null, price: hoverPrice, entry });
        }
      });

      this.chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
        this._renderDrawings();
        this._renderIndicators();
        this._renderPaneLegends(this.lastHoverEntry);
      });

      this.container.addEventListener('wheel', () => this._scheduleOverlaySync(), { passive: true });
      this.container.addEventListener('pointermove', (e) => {
        if (e.buttons > 0) this._scheduleOverlaySync();
      }, { passive: true });
      this.container.addEventListener('pointerup', () => this._scheduleOverlaySync(), { passive: true });
    }

    _snapPoint(logical, rawPrice) {
      if (!this.magnet || !this.bars.length) {
        return { logical, price: rawPrice, snapped: false };
      }
      const idx = Math.max(0, Math.min(this.bars.length - 1, Math.round(logical)));
      const b = this.bars[idx];
      if (!b) return { logical, price: rawPrice, snapped: false };
      const candidates = [b.open, b.high, b.low, b.close];
      let best = candidates[0];
      let bestDiff = Math.abs(rawPrice - best);
      for (let i = 1; i < candidates.length; i++) {
        const d = Math.abs(rawPrice - candidates[i]);
        if (d < bestDiff) {
          bestDiff = d;
          best = candidates[i];
        }
      }
      return { logical: idx, price: best, snapped: true };
    }

    _pointFromEvent(e, clampBounds = false) {
      const rect = this.overlaySvg.getBoundingClientRect();
      const plotW = this.chart.timeScale().width() || rect.width;
      const pane0H = this.chart.panes()[0] ? this.chart.panes()[0].getHeight() : rect.height;
      let x = e.clientX - rect.left;
      let y = e.clientY - rect.top;

      if (clampBounds) {
        x = Math.max(0, Math.min(plotW - 1, x));
        y = Math.max(0, Math.min(pane0H - 1, y));
      } else if (x < 0 || x > plotW || y < 0 || y > pane0H) {
        return null;
      }

      const logical = this.chart.timeScale().coordinateToLogical(x);
      const rawPrice = this.candleSeries.coordinateToPrice(y);
      if (logical === null || rawPrice === null) return null;
      return this._snapPoint(logical, rawPrice);
    }

    _bindDrawingEvents() {
      if (!this.overlaySvg) return;

      this.overlaySvg.addEventListener('mousedown', (e) => {
        if (e.button === 2) {
          this.pendingDraw = null;
          this._renderDrawings();
          return;
        }
        if (this.activeTool === 'crosshair') return;

        const pt = this._pointFromEvent(e, false);
        if (!pt) return;

        if (this.activeTool === 'hline') {
          const t = getThemeVars();
          const handle = this.candleSeries.createPriceLine({
            price: pt.price,
            color: t.accent,
            lineWidth: 1,
            lineStyle: global.LightweightCharts.LineStyle.Solid,
            axisLabelVisible: true,
            title: 'H'
          });
          this.userHLines.push({ handle, price: pt.price });
          return;
        }

        if (!this.pendingDraw) {
          this.pendingDraw = { type: this.activeTool, p1: pt, p2: pt };
          this._renderDrawings();
        } else {
          this.pendingDraw.p2 = pt;
          this.drawings.push(this.pendingDraw);
          this.pendingDraw = null;
          this._renderDrawings();
        }
      });

      this.overlaySvg.addEventListener('mousemove', (e) => {
        if (this.activeTool === 'crosshair') {
          if (this.hoverPoint) {
            this.hoverPoint = null;
            this._renderDrawings();
          }
          return;
        }
        const pt = this._pointFromEvent(e, Boolean(this.pendingDraw));
        this.hoverPoint = pt;
        if (pt) {
          const idx = Math.max(0, Math.min(this.bars.length - 1, Math.round(pt.logical)));
          const b = this.bars[idx];
          if (b) {
            const entry = this.barMap.get(b.date);
            if (entry) this.onHover(entry);
            this._syncingRemote = true;
            try {
              this.chart.setCrosshairPosition(pt.price, b.date, this.candleSeries);
            } catch (_) {} finally {
              this._syncingRemote = false;
            }
            if (this.onCrosshairMove) {
              this.onCrosshairMove({ time: b.date, price: pt.price, entry: entry || null });
            }
          }
          if (this.pendingDraw) {
            this.pendingDraw.p2 = pt;
          }
        }
        this._renderDrawings();
      });

      this.overlaySvg.addEventListener('mouseleave', () => {
        if (this.hoverPoint) {
          this.hoverPoint = null;
          this._renderDrawings();
        }
        if (this.activeTool !== 'crosshair') {
          this._syncingRemote = true;
          try {
            this.chart.clearCrosshairPosition();
          } catch (_) {} finally {
            this._syncingRemote = false;
          }
          this.onHover(null);
          if (this.onCrosshairMove) this.onCrosshairMove(null);
        }
      });

      this.overlaySvg.addEventListener('contextmenu', (e) => {
        if (this.pendingDraw || this.activeTool !== 'crosshair') {
          e.preventDefault();
          this.pendingDraw = null;
          this._renderDrawings();
        }
      });
    }

    setTool(tool) {
      this.activeTool = tool;
      this.pendingDraw = null;
      this.hoverPoint = null;
      if (this.overlaySvg) {
        this.overlaySvg.classList.toggle('drawing-active', tool !== 'crosshair');
      }
      this._renderDrawings();
    }

    clearDrawings() {
      this.drawings = [];
      this.pendingDraw = null;
      this.hoverPoint = null;
      this.userHLines.forEach((h) => {
        try {
          this.candleSeries.removePriceLine(h.handle);
        } catch (_) {}
      });
      this.userHLines = [];
      this._renderDrawings();
    }

    setMagnet(on) {
      this.magnet = on;
      this.chart.applyOptions({
        crosshair: {
          mode: on ? global.LightweightCharts.CrosshairMode.MagnetOHLC : global.LightweightCharts.CrosshairMode.Normal
        }
      });
      this._renderDrawings();
    }

    _setCrosshairLinesVisible(vert, horz) {
      if (this._crosshairVis.vert === vert && this._crosshairVis.horz === horz) return;
      this.chart.applyOptions({
        crosshair: {
          vertLine: { visible: vert, labelVisible: vert },
          horzLine: { visible: horz, labelVisible: horz }
        }
      });
      this._crosshairVis = { vert, horz };
    }

    setSyncedCrosshair(payload) {
      if (!this.bars.length || !payload) {
        this.clearSyncedCrosshair();
        return;
      }
      const { time, price, showVert, showHorz } = payload;
      const useVert = Boolean(showVert && time && this.barMap.has(time));
      const useHorz = Boolean(showHorz && Number.isFinite(price));
      if (!useVert && !useHorz) {
        this.clearSyncedCrosshair();
        return;
      }

      let targetTime = null;
      if (useVert) {
        targetTime = time;
      } else {
        const range = this.chart.timeScale().getVisibleLogicalRange();
        let idx = this.bars.length - 1;
        if (range && Number.isFinite(range.from) && Number.isFinite(range.to)) {
          idx = Math.max(0, Math.min(this.bars.length - 1, Math.round((range.from + range.to) / 2)));
        }
        targetTime = this.bars[idx].date;
      }

      const barEntry = this.barMap.get(targetTime);
      const targetPrice = useHorz
        ? price
        : ((barEntry && Number.isFinite(barEntry.close)) ? barEntry.close : this.bars[this.bars.length - 1].close);

      this._remoteCrosshairActive = true;
      this._setCrosshairLinesVisible(useVert, useHorz);
      this._syncingRemote = true;
      try {
        this.chart.setCrosshairPosition(targetPrice, targetTime, this.candleSeries);
      } catch (_) {} finally {
        this._syncingRemote = false;
      }

      if (useVert) {
        const entry = barEntry || null;
        this.lastHoverEntry = entry;
        this._renderPaneLegends(entry);
        this.onHover(entry);
      } else if (this.lastHoverEntry !== null) {
        this.lastHoverEntry = null;
        this._renderPaneLegends(null);
        this.onHover(null);
      }
    }

    clearSyncedCrosshair() {
      if (!this._remoteCrosshairActive) return;
      this._remoteCrosshairActive = false;
      this._syncingRemote = true;
      try {
        this.chart.clearCrosshairPosition();
      } catch (_) {} finally {
        this._syncingRemote = false;
      }
      this._setCrosshairLinesVisible(true, true);
      this.lastHoverEntry = null;
      this._renderPaneLegends(null);
      this.onHover(null);
    }

    setGridVisible(visible) {
      this.gridVisible = visible;
      const t = getThemeVars();
      this.chart.applyOptions({
        grid: {
          vertLines: { color: t.gridLine, visible },
          horzLines: { color: t.gridLine, visible }
        }
      });
    }

    setScaleMode(mode) {
      this.scaleMode = mode;
      const map = {
        normal: global.LightweightCharts.PriceScaleMode.Normal,
        log: global.LightweightCharts.PriceScaleMode.Logarithmic,
        pct: global.LightweightCharts.PriceScaleMode.Percentage
      };
      this.chart.priceScale('right').applyOptions({
        mode: map[mode] ?? global.LightweightCharts.PriceScaleMode.Normal
      });
    }

    setAutoScale(auto) {
      this.autoScale = auto;
      this.chart.priceScale('right').applyOptions({ autoScale: auto });
    }

    exportState() {
      let visibleRange = null;
      try {
        const r = this.chart.timeScale().getVisibleLogicalRange();
        if (r && Number.isFinite(r.from) && Number.isFinite(r.to)) {
          visibleRange = { from: Number(r.from), to: Number(r.to) };
        }
      } catch (_) {}
      return {
        visibleBars: this.visibleBars,
        visibleRange,
        gridVisible: this.gridVisible,
        scaleMode: this.scaleMode,
        autoScale: this.autoScale,
        magnet: this.magnet,
        drawings: this.drawings.map((d) => ({
          type: d.type,
          p1: { logical: Number(d.p1.logical), price: Number(d.p1.price) },
          p2: { logical: Number(d.p2.logical), price: Number(d.p2.price) }
        })),
        userHLines: this.userHLines
          .map((h) => Number(h.price))
          .filter((p) => Number.isFinite(p) && p > 0)
      };
    }

    importState(saved) {
      if (!saved || typeof saved !== 'object') return;
      if (typeof saved.gridVisible === 'boolean') {
        this.setGridVisible(saved.gridVisible);
      }
      if (saved.scaleMode === 'normal' || saved.scaleMode === 'log' || saved.scaleMode === 'pct') {
        this.setScaleMode(saved.scaleMode);
      }
      if (typeof saved.autoScale === 'boolean') {
        this.setAutoScale(saved.autoScale);
      }
      if (typeof saved.magnet === 'boolean') {
        this.setMagnet(saved.magnet);
      }
      if (Number.isFinite(Number(saved.visibleBars)) && Number(saved.visibleBars) > 0) {
        this.visibleBars = Number(saved.visibleBars);
      }

      this.clearDrawings();
      const t = getThemeVars();
      if (Array.isArray(saved.userHLines)) {
        saved.userHLines.forEach((rawP) => {
          const price = Number(rawP);
          if (!Number.isFinite(price) || price <= 0) return;
          try {
            const handle = this.candleSeries.createPriceLine({
              price,
              color: t.accent,
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Solid,
              axisLabelVisible: true,
              title: 'H'
            });
            this.userHLines.push({ handle, price });
          } catch (_) {}
        });
      }

      if (Array.isArray(saved.drawings)) {
        this.drawings = saved.drawings
          .filter(
            (d) =>
              d &&
              typeof d.type === 'string' &&
              d.p1 &&
              d.p2 &&
              Number.isFinite(Number(d.p1.logical)) &&
              Number.isFinite(Number(d.p1.price)) &&
              Number.isFinite(Number(d.p2.logical)) &&
              Number.isFinite(Number(d.p2.price))
          )
          .map((d) => ({
            type: d.type,
            p1: { logical: Number(d.p1.logical), price: Number(d.p1.price), snapped: false },
            p2: { logical: Number(d.p2.logical), price: Number(d.p2.price), snapped: false }
          }));
      }

      const vr = saved.visibleRange;
      if (
        this.bars.length &&
        vr &&
        Number.isFinite(Number(vr.from)) &&
        Number.isFinite(Number(vr.to)) &&
        Number(vr.to) > Number(vr.from)
      ) {
        const maxTo = this.bars.length + 20;
        const from = Math.max(-10, Math.min(this.bars.length - 1, Number(vr.from)));
        const to = Math.max(from + 2, Math.min(maxTo, Number(vr.to)));
        try {
          this.chart.timeScale().setVisibleLogicalRange({ from, to });
        } catch (_) {
          this.setVisibleBars(this.visibleBars);
        }
      } else if (this.bars.length) {
        this.setVisibleBars(this.visibleBars);
      }

      this._renderDrawings();
    }

    setVolumeMAVisible(visible) {
      this.showVMA = visible;
      this.vmaFastSeries.applyOptions({ visible });
      this.vmaSlowSeries.applyOptions({ visible });
      this._renderPaneLegends(this.lastHoverEntry);
    }

    setSubPaneToggles({ showMACD, showRSI, showPE, showPB, showMargin }) {
      if (showMACD !== undefined) this.showMACD = Boolean(showMACD);
      if (showRSI !== undefined) this.showRSI = Boolean(showRSI);
      if (showPE !== undefined) this.showPE = Boolean(showPE);
      if (showPB !== undefined) this.showPB = Boolean(showPB);
      if (showMargin !== undefined) this.showMargin = Boolean(showMargin);
      this._syncSubPanes();
    }

    setPineToggles({ showLIQ, showSR, showSMV }) {
      if (showLIQ !== undefined) this.showLIQ = Boolean(showLIQ);
      if (showSR !== undefined) this.showSR = Boolean(showSR);
      if (showSMV !== undefined) this.showSMV = Boolean(showSMV);
      this._renderIndicators();
      this._renderPaneLegends(this.lastHoverEntry);
    }

    setRSIVisible(visible, rsiData) {
      this.showRSI = visible;
      if (rsiData) this.rsiData = rsiData;
      this._syncSubPanes();
    }

    _mapLineData(arr) {
      const pts = [];
      for (let i = 0; i < this.bars.length; i++) {
        const v = arr && arr[i];
        if (v !== null && v !== undefined && Number.isFinite(v)) {
          pts.push({ time: this.bars[i].date, value: v });
        }
      }
      return pts;
    }

    _buildVolumePoints(t) {
      const zScores = this.smvData && this.smvData.zScores;
      const th = this.smvZ || 2.0;
      return this.bars.map((b, i) => {
        const isUp = b.close >= b.open;
        const isHi = zScores && zScores[i] >= th;
        return {
          time: b.date,
          value: b.volume,
          color: isUp ? (isHi ? t.volUpHi : t.volUp) : (isHi ? t.volDownHi : t.volDown)
        };
      });
    }

    _buildMacdHistPoints(t) {
      if (!this.macdData || !this.macdData.hist) return [];
      return this._buildSignedHistPoints(this.macdData.hist, t.macdUp, t.macdUpFade, t.macdDown, t.macdDownFade);
    }

    _buildSignedHistPoints(arr, posCol, posFade, negCol, negFade) {
      if (!arr) return [];
      const pts = [];
      for (let i = 0; i < this.bars.length; i++) {
        const h = arr[i];
        if (h === null || h === undefined || !Number.isFinite(h)) continue;
        const prev = i > 0 ? arr[i - 1] : null;
        let color;
        if (h >= 0) {
          color = prev !== null && h >= prev ? posCol : posFade;
        } else {
          color = prev !== null && h <= prev ? negCol : negFade;
        }
        pts.push({ time: this.bars[i].date, value: h, color });
      }
      return pts;
    }

    _clearOptionalSubPanes() {
      const toRemove = [
        this.macdHistSeries,
        this.macdDifSeries,
        this.macdDeaSeries,
        this.rsiSeries,
        ...this.peSeriesAll,
        ...this.pbSeriesAll,
        this.marginSeries,
        this.marginD1HistSeries,
        this.marginD1LineSeries,
        this.marginD2HistSeries,
        this.marginD2LineSeries
      ].filter(Boolean);
      toRemove.forEach((s) => {
        try {
          this.chart.removeSeries(s);
        } catch (_) {}
      });
      this.macdHistSeries = null;
      this.macdDifSeries = null;
      this.macdDeaSeries = null;
      this.macdZeroLine = null;
      this.rsiSeries = null;
      this.rsiPriceLines = [];
      this.peSeries = null;
      this.peSeriesAll = [];
      this.peTargetLine = null;
      this.pbSeries = null;
      this.pbSeriesAll = [];
      this.pbTargetLine = null;
      _chartInstances.add(this);
      this.marginSeries = null;
      this.marginD1HistSeries = null;
      this.marginD1LineSeries = null;
      this.marginD1ZeroLine = null;
      this.marginD2HistSeries = null;
      this.marginD2LineSeries = null;
      this.marginD2ZeroLine = null;

      for (let p = this.chart.panes().length - 1; p >= 2; p--) {
        try {
          this.chart.removePane(p);
        } catch (_) {}
      }
      this.subPaneOrder = [];
    }

    _syncSubPanes() {
      const desired = [];
      if (this.showMACD) desired.push('macd');
      if (this.showRSI) desired.push('rsi');
      if (this.showPE) desired.push('pe');
      if (this.showPB) desired.push('pb');
      if (this.showMargin) {
        desired.push('margin');
        if (this.marginData && this.marginData.hasData) {
          desired.push('margin_d1', 'margin_d2');
        }
      }

      const sameOrder =
        desired.length === this.subPaneOrder.length &&
        desired.every((k, i) => k === this.subPaneOrder[i]);

      if (!sameOrder) {
        this._clearOptionalSubPanes();
        const t = getThemeVars();
        this.subPaneOrder = desired.slice();

        desired.forEach((kind, idx) => {
          const paneIdx = 2 + idx;
          if (kind === 'macd') {
            this.macdHistSeries = this.chart.addSeries(
              global.LightweightCharts.HistogramSeries,
              {
                priceLineVisible: false,
                lastValueVisible: false,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.macdDifSeries = this.chart.addSeries(
              global.LightweightCharts.LineSeries,
              {
                color: t.ma1,
                lineWidth: 1.4,
                priceLineVisible: false,
                lastValueVisible: true,
                crosshairMarkerVisible: true,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.macdDeaSeries = this.chart.addSeries(
              global.LightweightCharts.LineSeries,
              {
                color: t.ma2,
                lineWidth: 1.3,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.macdZeroLine = this.macdDifSeries.createPriceLine({
              price: 0,
              color: t.textMuted + '88',
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: false
            });
            try {
              this.macdDifSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.08 }
              });
            } catch (_) {}
          } else if (kind === 'rsi') {
            this.rsiSeries = this.chart.addSeries(
              global.LightweightCharts.LineSeries,
              {
                color: t.ma3,
                lineWidth: 1.4,
                priceLineVisible: false,
                lastValueVisible: true,
                crosshairMarkerVisible: true,
                priceFormat: { type: 'price', precision: 1, minMove: 0.1 },
                autoscaleInfoProvider: (baseImpl) => {
                  const res = baseImpl();
                  return {
                    priceRange: {
                      minValue: Math.min(5, res?.priceRange?.minValue ?? 5),
                      maxValue: Math.max(95, res?.priceRange?.maxValue ?? 95)
                    }
                  };
                }
              },
              paneIdx
            );
            this.rsiPriceLines = [
              {
                kind: 'overbought',
                handle: this.rsiSeries.createPriceLine({
                  price: 70,
                  color: t.down + '88',
                  lineWidth: 1,
                  lineStyle: global.LightweightCharts.LineStyle.Dashed,
                  axisLabelVisible: false
                })
              },
              {
                kind: 'oversold',
                handle: this.rsiSeries.createPriceLine({
                  price: 30,
                  color: t.up + '88',
                  lineWidth: 1,
                  lineStyle: global.LightweightCharts.LineStyle.Dashed,
                  axisLabelVisible: false
                })
              }
            ];
            try {
              this.rsiSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.22, bottom: 0.06 }
              });
            } catch (_) {}
          } else if (kind === 'pe') {
            const mkLine = (color, lineWidth, lineStyle, lastValueVisible = false) => {
              const s = this.chart.addSeries(
                global.LightweightCharts.LineSeries,
                {
                  color,
                  lineWidth,
                  lineStyle: lineStyle ?? global.LightweightCharts.LineStyle.Solid,
                  priceLineVisible: false,
                  lastValueVisible,
                  crosshairMarkerVisible: lastValueVisible,
                  priceFormat: { type: 'price', precision: 1, minMove: 0.1 }
                },
                paneIdx
              );
              this.peSeriesAll.push(s);
              return s;
            };
            const LStyle = global.LightweightCharts.LineStyle;
            this.peMaSeries = mkLine('#e91e63', 1.4, LStyle.Solid, false);
            this.peUp1Series = mkLine('#ef5350aa', 1, LStyle.Dashed, false);
            this.peLo1Series = mkLine('#26a69aaa', 1, LStyle.Dashed, false);
            this.peUp2Series = mkLine('#ef535066', 1, LStyle.Dotted, false);
            this.peLo2Series = mkLine('#26a69a66', 1, LStyle.Dotted, false);
            this.peFwdSeries = mkLine('#ff9800', 1.5, LStyle.Solid, false);
            this.peSeries = mkLine('#2962ff', 1.8, LStyle.Solid, true);
            try {
              this.peSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.08 }
              });
            } catch (_) {}
          } else if (kind === 'pb') {
            const mkLine = (color, lineWidth, lineStyle, lastValueVisible = false) => {
              const s = this.chart.addSeries(
                global.LightweightCharts.LineSeries,
                {
                  color,
                  lineWidth,
                  lineStyle: lineStyle ?? global.LightweightCharts.LineStyle.Solid,
                  priceLineVisible: false,
                  lastValueVisible,
                  crosshairMarkerVisible: lastValueVisible,
                  priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
                },
                paneIdx
              );
              this.pbSeriesAll.push(s);
              return s;
            };
            const LStyle = global.LightweightCharts.LineStyle;
            this.pbMaSeries = mkLine('#e91e63', 1.4, LStyle.Solid, false);
            this.pbUp1Series = mkLine('#ef5350aa', 1, LStyle.Dashed, false);
            this.pbLo1Series = mkLine('#26a69aaa', 1, LStyle.Dashed, false);
            this.pbUp2Series = mkLine('#ef535066', 1, LStyle.Dotted, false);
            this.pbLo2Series = mkLine('#26a69a66', 1, LStyle.Dotted, false);
            this.pbSeries = mkLine('#00bcd4', 1.8, LStyle.Solid, true);
            try {
              this.pbSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.08 }
              });
            } catch (_) {}
          } else if (kind === 'margin') {
            this.marginSeries = this.chart.addSeries(
              global.LightweightCharts.AreaSeries,
              {
                lineColor: '#38bdf8',
                topColor: 'rgba(56, 189, 248, 0.24)',
                bottomColor: 'rgba(56, 189, 248, 0.02)',
                lineWidth: 1.6,
                priceLineVisible: false,
                lastValueVisible: true,
                crosshairMarkerVisible: true,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            try {
              this.marginSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.06 }
              });
            } catch (_) {}
          } else if (kind === 'margin_d1') {
            this.marginD1HistSeries = this.chart.addSeries(
              global.LightweightCharts.HistogramSeries,
              {
                priceLineVisible: false,
                lastValueVisible: false,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.marginD1LineSeries = this.chart.addSeries(
              global.LightweightCharts.LineSeries,
              {
                color: t.textSecondary,
                lineWidth: 1.2,
                priceLineVisible: false,
                lastValueVisible: true,
                crosshairMarkerVisible: true,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.marginD1ZeroLine = this.marginD1LineSeries.createPriceLine({
              price: 0,
              color: t.textMuted + '88',
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: false
            });
            try {
              this.marginD1LineSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.08 }
              });
            } catch (_) {}
          } else if (kind === 'margin_d2') {
            this.marginD2HistSeries = this.chart.addSeries(
              global.LightweightCharts.HistogramSeries,
              {
                priceLineVisible: false,
                lastValueVisible: false,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.marginD2LineSeries = this.chart.addSeries(
              global.LightweightCharts.LineSeries,
              {
                color: '#c084fc',
                lineWidth: 1.35,
                priceLineVisible: false,
                lastValueVisible: true,
                crosshairMarkerVisible: true,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 }
              },
              paneIdx
            );
            this.marginD2ZeroLine = this.marginD2LineSeries.createPriceLine({
              price: 0,
              color: t.textMuted + '88',
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: false
            });
            try {
              this.marginD2LineSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.24, bottom: 0.08 }
              });
            } catch (_) {}
          }
        });
      }

      this._updateSubPaneData();
      this._balancePanes();
      requestAnimationFrame(() => {
        this._renderDrawings();
        this._renderIndicators();
        this._renderPaneLegends(this.lastHoverEntry);
      });
    }

    _updateSubPaneData() {
      if (!this.bars.length) return;
      const t = getThemeVars();

      if (this.macdHistSeries && this.macdDifSeries && this.macdDeaSeries) {
        const dif = this.macdData ? this.macdData.dif : [];
        const dea = this.macdData ? this.macdData.dea : [];
        this.macdHistSeries.setData(this._buildMacdHistPoints(t));
        this.macdDifSeries.setData(this._mapLineData(dif));
        this.macdDeaSeries.setData(this._mapLineData(dea));
      }

      if (this.rsiSeries) {
        this.rsiSeries.setData(this._mapLineData(this.rsiData));
      }

      if (this.peSeries) {
        const pe = this.peData;
        if (pe && pe.hasData) {
          this.peMaSeries.setData(this._mapLineData(pe.maPe));
          this.peUp1Series.setData(this._mapLineData(pe.upper1));
          this.peLo1Series.setData(this._mapLineData(pe.lower1));
          this.peUp2Series.setData(this._mapLineData(pe.upper2));
          this.peLo2Series.setData(this._mapLineData(pe.lower2));
          this.peFwdSeries.setData(this._mapLineData(pe.fwdPe));
          this.peSeries.setData(this._mapLineData(pe.currentPe));
          if (this.peTargetLine) {
            try { this.peSeries.removePriceLine(this.peTargetLine); } catch (_) {}
            this.peTargetLine = null;
      _chartInstances.add(this);
          }
          if (pe.targetPe > 0) {
            this.peTargetLine = this.peSeries.createPriceLine({
              price: pe.targetPe,
              color: '#ffd54f',
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: true,
              title: `${pe.targetPe}x`
            });
          }
        } else {
          this.peSeriesAll.forEach((s) => s.setData([]));
          if (this.peTargetLine) {
            try { this.peSeries.removePriceLine(this.peTargetLine); } catch (_) {}
            this.peTargetLine = null;
      _chartInstances.add(this);
          }
        }
      }

      if (this.pbSeries) {
        const pb = this.pbData;
        if (pb && pb.hasData) {
          this.pbMaSeries.setData(this._mapLineData(pb.maPb));
          this.pbUp1Series.setData(this._mapLineData(pb.upper1));
          this.pbLo1Series.setData(this._mapLineData(pb.lower1));
          this.pbUp2Series.setData(this._mapLineData(pb.upper2));
          this.pbLo2Series.setData(this._mapLineData(pb.lower2));
          this.pbSeries.setData(this._mapLineData(pb.currentPb));
          if (this.pbTargetLine) {
            try { this.pbSeries.removePriceLine(this.pbTargetLine); } catch (_) {}
            this.pbTargetLine = null;
          }
          if (pb.targetPb > 0) {
            this.pbTargetLine = this.pbSeries.createPriceLine({
              price: pb.targetPb,
              color: '#ffd54f',
              lineWidth: 1,
              lineStyle: global.LightweightCharts.LineStyle.Dashed,
              axisLabelVisible: true,
              title: `${pb.targetPb}x`
            });
          }
        } else {
          this.pbSeriesAll.forEach((s) => s.setData([]));
          if (this.pbTargetLine) {
            try { this.pbSeries.removePriceLine(this.pbTargetLine); } catch (_) {}
            this.pbTargetLine = null;
          }
        }
      }

      if (this.marginSeries) {
        const m = this.marginData;
        if (m && m.hasData) {
          const isInt = m.unit === '張';
          this.marginSeries.applyOptions({
            priceFormat: { type: 'price', precision: isInt ? 0 : 2, minMove: isInt ? 1 : 0.01 }
          });
          this.marginSeries.setData(this._mapLineData(m.values));
          if (this.marginD1HistSeries && this.marginD1LineSeries) {
            this.marginD1HistSeries.setData(
              this._buildSignedHistPoints(m.d1, t.macdUp, t.macdUpFade, t.macdDown, t.macdDownFade)
            );
            this.marginD1LineSeries.setData(this._mapLineData(m.d1));
          }
          if (this.marginD2HistSeries && this.marginD2LineSeries) {
            this.marginD2HistSeries.setData(
              this._buildSignedHistPoints(
                m.d2,
                'rgba(192, 132, 252, 0.55)',
                'rgba(192, 132, 252, 0.25)',
                'rgba(192, 132, 252, 0.55)',
                'rgba(192, 132, 252, 0.25)'
              )
            );
            this.marginD2LineSeries.setData(this._mapLineData(m.d2));
          }
        } else {
          this.marginSeries.setData([]);
          if (this.marginD1HistSeries) this.marginD1HistSeries.setData([]);
          if (this.marginD1LineSeries) this.marginD1LineSeries.setData([]);
          if (this.marginD2HistSeries) this.marginD2HistSeries.setData([]);
          if (this.marginD2LineSeries) this.marginD2LineSeries.setData([]);
        }
      }
    }

    applyTheme() {
      const t = getThemeVars();
      this.chart.applyOptions({
        layout: {
          background: { type: global.LightweightCharts.ColorType.Solid, color: t.canvasBg },
          textColor: t.textMuted,
          fontFamily: t.fontMono,
          panes: {
            separatorColor: t.borderStrong,
            separatorHoverColor: t.accent
          }
        },
        grid: {
          vertLines: { color: t.gridLine, visible: this.gridVisible },
          horzLines: { color: t.gridLine, visible: this.gridVisible }
        },
        crosshair: {
          vertLine: { color: t.crosshair, labelBackgroundColor: t.headBg },
          horzLine: { color: t.crosshair, labelBackgroundColor: t.headBg }
        },
        rightPriceScale: { borderColor: t.border },
        timeScale: { borderColor: t.border }
      });

      this.candleSeries.applyOptions({
        upColor: t.isHollowUp ? t.canvasBg : t.up,
        downColor: t.down,
        borderUpColor: t.up,
        borderDownColor: t.down,
        wickUpColor: t.up,
        wickDownColor: t.down
      });

      if (this.bars.length) {
        this.volumeSeries.setData(this._buildVolumePoints(t));
      }

      this.vmaFastSeries.applyOptions({ color: t.ma1 });
      this.vmaSlowSeries.applyOptions({ color: t.ma2 });

      if (this.macdDifSeries) {
        this.macdDifSeries.applyOptions({ color: t.ma1 });
        this.macdDeaSeries.applyOptions({ color: t.ma2 });
        if (this.macdZeroLine) {
          try { this.macdZeroLine.applyOptions({ color: t.textMuted + '88' }); } catch (_) {}
        }
        if (this.bars.length) {
          this.macdHistSeries.setData(this._buildMacdHistPoints(t));
        }
      }

      if (this.rsiSeries) {
        this.rsiSeries.applyOptions({ color: t.ma3 });
        this.rsiPriceLines.forEach((item) => {
          try {
            item.handle.applyOptions({
              color: (item.kind === 'overbought' ? t.down : t.up) + '88'
            });
          } catch (_) {}
        });
      }

      if (this.marginD1LineSeries) {
        this.marginD1LineSeries.applyOptions({ color: t.textSecondary });
        if (this.marginD1ZeroLine) {
          try { this.marginD1ZeroLine.applyOptions({ color: t.textMuted + '88' }); } catch (_) {}
        }
        if (this.marginD1HistSeries && this.marginData && this.marginData.hasData) {
          this.marginD1HistSeries.setData(
            this._buildSignedHistPoints(this.marginData.d1, t.macdUp, t.macdUpFade, t.macdDown, t.macdDownFade)
          );
        }
      }

      if (this.marginD2ZeroLine) {
        try { this.marginD2ZeroLine.applyOptions({ color: t.textMuted + '88' }); } catch (_) {}
      }

      this.userHLines.forEach((h) => {
        try {
          h.handle.applyOptions({ color: t.accent });
        } catch (_) {}
      });

      this.overlaySeries.forEach((item) => {
        item.series.applyOptions({ color: t[item.colorKey] || t.accent });
      });

      this._syncPriceLines();
      this._renderDrawings();
      this._renderIndicators();
      this._renderPaneLegends(this.lastHoverEntry);
    }

    setData(bars, opts) {
      const {
        overlays = [],
        vmaFast = [],
        vmaSlow = [],
        vmaFastPeriod = 5,
        vmaSlowPeriod = 20,
        macd = null,
        macdParams = { fast: 12, slow: 26, signal: 9 },
        rsi = [],
        rsiPeriod = 14,
        liqSignals = [],
        vpSr = null,
        smv = null,
        smvZ = 2.0,
        pe = null,
        pb = null,
        margin = null,
        decimals = 2,
        tick = 0.01,
        preserveRange = false
      } = opts;

      const prevRange = preserveRange ? this.chart.timeScale().getVisibleLogicalRange() : null;

      this.bars = bars;
      this.overlays = overlays;
      this.vmaFastData = vmaFast;
      this.vmaSlowData = vmaSlow;
      this.vmaFastPeriod = vmaFastPeriod;
      this.vmaSlowPeriod = vmaSlowPeriod;
      this.macdData = macd;
      this.macdParams = macdParams;
      this.rsiData = rsi;
      this.rsiPeriod = rsiPeriod;
      this.liqSignals = liqSignals;
      this.vpSrData = vpSr;
      this.smvData = smv;
      this.smvZ = smvZ;
      this.peData = pe;
      this.pbData = pb;
      this.marginData = margin;
      this.decimals = decimals;
      this.tick = tick;
      this.barMap.clear();

      for (let i = 0; i < bars.length; i++) {
        this.barMap.set(bars[i].date, {
          index: i,
          bar: bars[i],
          prev: i > 0 ? bars[i - 1] : null,
          vmaFast: vmaFast[i] ?? null,
          vmaSlow: vmaSlow[i] ?? null,
          dif: macd && macd.dif ? macd.dif[i] ?? null : null,
          dea: macd && macd.dea ? macd.dea[i] ?? null : null,
          hist: macd && macd.hist ? macd.hist[i] ?? null : null,
          rsi: rsi[i] ?? null,
          smvZ: smv && smv.zScores ? smv.zScores[i] ?? 0 : 0,
          pe: pe && pe.currentPe ? pe.currentPe[i] ?? null : null,
          fwdPe: pe && pe.fwdPe ? pe.fwdPe[i] ?? null : null,
          maPe: pe && pe.maPe ? pe.maPe[i] ?? null : null,
          stdPe: pe && pe.stdPe ? pe.stdPe[i] ?? null : null,
          pb: pb && pb.currentPb ? pb.currentPb[i] ?? null : null,
          maPb: pb && pb.maPb ? pb.maPb[i] ?? null : null,
          stdPb: pb && pb.stdPb ? pb.stdPb[i] ?? null : null,
          marginVal: margin && margin.values ? margin.values[i] ?? null : null,
          marginD1: margin && margin.d1 ? margin.d1[i] ?? null : null,
          marginD2: margin && margin.d2 ? margin.d2[i] ?? null : null,
          marginDate: margin && margin.sourceDates ? margin.sourceDates[i] ?? null : null
        });
      }

      const t = getThemeVars();
      this.candleSeries.applyOptions({
        priceFormat: {
          type: 'price',
          precision: decimals,
          minMove: tick || Math.pow(10, -decimals)
        }
      });

      this.candleSeries.setData(
        bars.map((b) => ({
          time: b.date,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close
        }))
      );

      this.volumeSeries.setData(this._buildVolumePoints(t));

      this.vmaFastSeries.setData(this._mapLineData(vmaFast));
      this.vmaSlowSeries.setData(this._mapLineData(vmaSlow));

      this.overlaySeries.forEach((item) => {
        try {
          this.chart.removeSeries(item.series);
        } catch (_) {}
      });
      this.overlaySeries = [];

      this.overlays.forEach((ov) => {
        const line = this.chart.addSeries(
          global.LightweightCharts.LineSeries,
          {
            color: t[ov.colorKey] || t.accent,
            lineWidth: ov.thin ? 1 : 1.35,
            lineStyle: ov.dashed ? global.LightweightCharts.LineStyle.Dashed : global.LightweightCharts.LineStyle.Solid,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
            visible: ov.visible
          },
          0
        );
        line.setData(this._mapLineData(ov.data));
        this.overlaySeries.push({ series: line, colorKey: ov.colorKey, label: ov.label });
      });

      if (prevRange) {
        this.chart.timeScale().setVisibleLogicalRange(prevRange);
      } else {
        this.setVisibleBars(this.visibleBars);
      }

      this._syncSubPanes();
      this._syncPriceLines();
      this._renderDrawings();
      this._renderIndicators();
      this._renderPaneLegends(this.lastHoverEntry);
    }

    setOrderLines(lines, visible) {
      this.orderLines = lines || [];
      this.showOrderLines = visible;
      this._syncPriceLines();
    }

    _getRightOffset() {
      if (!this.showForecast || !this.forecastData) return 4;
      const h = Number(this.forecastData.horizonDays) || 0;
      const dpb = Math.max(1, Number(this.forecastDaysPerBar) || 1);
      return Math.max(8, Math.ceil(h / dpb) + 6);
    }

    setForecastOverlay(payload, visible, opts = {}) {
      const wasShowing = this.showForecast;
      this.forecastData = payload || null;
      this.showForecast = Boolean(visible);
      if (opts && Number(opts.daysPerBar) > 0) {
        this.forecastDaysPerBar = Number(opts.daysPerBar);
      }
      this.chart.timeScale().applyOptions({ rightOffset: this._getRightOffset() });
      if (this.bars.length) {
        const ts = this.chart.timeScale();
        const vr = ts.getVisibleLogicalRange();
        if (this.showForecast && !wasShowing && this.forecastData) {
          const h = Number(this.forecastData.horizonDays) || 30;
          const neededTo = this.bars.length - 1 + Math.ceil(h / this.forecastDaysPerBar) + 5;
          if (vr && vr.to < neededTo) {
            try {
              ts.setVisibleLogicalRange({ from: vr.from, to: neededTo });
            } catch (_) {}
          }
        } else if (!this.showForecast && wasShowing) {
          if (vr && vr.to > this.bars.length + 5) {
            try {
              ts.setVisibleLogicalRange({ from: vr.from, to: this.bars.length + 4 });
            } catch (_) {}
          }
        }
      }
      this._renderIndicators();
    }

    _syncPriceLines() {
      this.orderLineHandles.forEach((pl) => {
        try {
          this.candleSeries.removePriceLine(pl);
        } catch (_) {}
      });
      this.orderLineHandles = [];

      if (!this.showOrderLines || !this.orderLines.length) return;
      const t = getThemeVars();

      this.orderLines.forEach((ol) => {
        const col = ol.color
          ? ol.color
          : ol.kind === 'stop'
            ? t.down
            : ol.kind === 'target'
              ? t.accent2
              : (ol.kind === 'fib' || ol.kind === 'reference')
                ? t.accent
                : t.up;
        const styleMap = {
          solid: global.LightweightCharts.LineStyle.Solid,
          dashed: global.LightweightCharts.LineStyle.Dashed,
          largeDashed: global.LightweightCharts.LineStyle.LargeDashed,
          dotted: global.LightweightCharts.LineStyle.Dotted
        };
        const style = (ol.lineStyle && styleMap[ol.lineStyle] !== undefined)
          ? styleMap[ol.lineStyle]
          : ol.kind === 'entry'
            ? global.LightweightCharts.LineStyle.Dashed
            : (ol.kind === 'fib' || ol.kind === 'reference')
              ? global.LightweightCharts.LineStyle.LargeDashed
              : global.LightweightCharts.LineStyle.Dotted;
        const lw = Number.isFinite(Number(ol.lineWidth)) && Number(ol.lineWidth) > 0
          ? Number(ol.lineWidth)
          : 1;
        const pl = this.candleSeries.createPriceLine({
          price: ol.price,
          color: col,
          lineWidth: lw,
          lineStyle: style,
          axisLabelVisible: true,
          title: ol.title
        });
        this.orderLineHandles.push(pl);
      });
    }

    setVisibleBars(count) {
      this.visibleBars = count;
      if (!this.bars.length) return;
      const n = Math.min(this.bars.length, count);
      this.chart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, this.bars.length - n),
        to: this.bars.length + this._getRightOffset()
      });
    }

    takeScreenshot(filename) {
      const canvas = this.chart.takeScreenshot(true, false);
      const url = canvas.toDataURL('image/png');
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.click();
    }

    resize() {
      const w = this.container.clientWidth;
      const h = this.container.clientHeight;
      if (w > 0 && h > 0) {
        this.chart.resize(w, h);
        this._renderDrawings();
        this._renderIndicators();
        this._renderPaneLegends(this.lastHoverEntry);
      }
    }

    _renderPaneLegends(entry) {
      if (!this.paneLegendsEl || !this.bars.length) return;
      const panes = this.chart.panes();
      if (!panes.length) return;

      const lastDate = this.bars[this.bars.length - 1].date;
      const e = entry || this.barMap.get(lastDate);
      if (!e || !e.bar) return;

      const ts = this.chart.timeScale();
      const plotW = Math.max(120, ts.width() || this.container.clientWidth - 52);
      const { formatPrice, formatVolume } = global.QuantData;

      const paneTops = [0];
      let accTop = 0;
      for (let i = 0; i < panes.length - 1; i++) {
        accTop += panes[i].getHeight() + 1;
        paneTops.push(accTop);
      }

      const rows = [];
      // Pane 1: Volume Legend
      if (panes[1]) {
        const b = e.bar;
        const isUp = b.close >= b.open;
        const vmaSlow = e.vmaSlow;
        const volRatio = vmaSlow && vmaSlow > 0 ? b.volume / vmaSlow : null;
        const ratioCls = volRatio !== null && volRatio >= 1.5 ? 'accent-val' : '';
        const z = e.smvZ || 0;
        const zBadge = z >= (this.smvZ || 2.0) ? `<span class="pl-badge">Z+${z.toFixed(1)}</span>` : '';
        const vmaHtml = this.showVMA
          ? `<span><i class="vma-dot" style="background:var(--ma1)"></i>VMA${this.vmaFastPeriod} <b>${e.vmaFast ? formatVolume(e.vmaFast) : '--'}</b></span>
             <span><i class="vma-dot" style="background:var(--ma2)"></i>VMA${this.vmaSlowPeriod} <b>${vmaSlow ? formatVolume(vmaSlow) : '--'}</b></span>`
          : '';
        rows.push(`
          <div class="pane-legend-row" style="top:${paneTops[1] + 2}px; max-width:${plotW - 8}px;">
            <span class="pl-title">VOL</span>
            <b class="${isUp ? 'up' : 'down'}">${formatVolume(b.volume)}</b>
            ${vmaHtml}
            <span>${escHtml(_tr('charts.volRatio', null, '量比'))} <b class="${ratioCls}">${volRatio !== null ? volRatio.toFixed(2) + 'x' : '--'}</b></span>
            ${zBadge}
          </div>
        `);
      }

      // Dynamic Optional Sub-panes (pane index 2+)
      this.subPaneOrder.forEach((kind, idx) => {
        const pIdx = 2 + idx;
        if (!panes[pIdx]) return;
        const topPx = paneTops[pIdx] + 2;

        if (kind === 'macd') {
          const { fast, slow, signal } = this.macdParams;
          const fmtM = (v) => (v !== null && v !== undefined && Number.isFinite(v) ? v.toFixed(2) : '--');
          const hVal = e.hist;
          const hCls = hVal !== null && hVal !== undefined ? (hVal >= 0 ? 'up' : 'down') : '';
          rows.push(`
            <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
              <span class="pl-title">MACD(${fast},${slow},${signal})</span>
              <span><i class="vma-dot" style="background:var(--ma1)"></i>DIF <b>${fmtM(e.dif)}</b></span>
              <span><i class="vma-dot" style="background:var(--ma2)"></i>DEA <b>${fmtM(e.dea)}</b></span>
              <span>HIST <b class="${hCls}">${hVal !== null && hVal !== undefined && Number.isFinite(hVal) ? (hVal >= 0 ? '+' : '') + hVal.toFixed(2) : '--'}</b></span>
            </div>
          `);
        } else if (kind === 'rsi') {
          const rv = e.rsi;
          const rCls = rv >= 70 ? 'down' : rv <= 30 ? 'up' : '';
          rows.push(`
            <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
              <span class="pl-title">RSI(${this.rsiPeriod})</span>
              <b class="${rCls}">${rv !== null && rv !== undefined ? rv.toFixed(1) : '--'}</b>
            </div>
          `);
        } else if (kind === 'pe') {
          const pe = this.peData;
          if (!pe || !pe.hasData) {
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">PE</span>
                <span class="neu">${escHtml(_tr('charts.noEpsPrompt', null, '無內建 EPS — 請於「參數」輸入手動 EPS'))}</span>
              </div>
            `);
          } else {
            const curPe = e.pe !== null && e.pe !== undefined ? e.pe : pe.latestPe;
            const fwdPe = e.fwdPe !== null && e.fwdPe !== undefined ? e.fwdPe : pe.latestFwdPe;
            const maPe = e.maPe !== null && e.maPe !== undefined ? e.maPe : pe.latestMaPe;
            const sdPe = e.stdPe !== null && e.stdPe !== undefined ? e.stdPe : pe.latestStdPe;
            const z = curPe && maPe && sdPe > 0 ? (curPe - maPe) / sdPe : pe.zScore;
            const zText = z !== null && z !== undefined ? `${z >= 0 ? '+' : ''}${z.toFixed(2)}σ` : '--';
            const ttmImp = pe.impTtmPrice !== null
              ? `${formatPrice(pe.impTtmPrice, this.decimals, this.tick)} (${pe.impTtmChgPct >= 0 ? '+' : ''}${pe.impTtmChgPct.toFixed(1)}%)`
              : '--';
            const fwdImp = pe.impFwdPrice !== null
              ? `${formatPrice(pe.impFwdPrice, this.decimals, this.tick)} (${pe.impFwdChgPct >= 0 ? '+' : ''}${pe.impFwdChgPct.toFixed(1)}%)`
              : '--';
            const peTargetHtml = escHtml(
              _tr('charts.peTargetSummary', { targetPe: pe.targetPe, ttm: '__TTM__', fwd: '__FWD__' }, '目標 {targetPe}x → TTM __TTM__ / Fwd __FWD__')
            )
              .replace('__TTM__', `<b>${escHtml(ttmImp)}</b>`)
              .replace('__FWD__', `<b>${escHtml(fwdImp)}</b>`);
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">PE</span>
                <span><i class="vma-dot" style="background:#2962ff"></i>TTM <b>${curPe ? curPe.toFixed(1) + 'x' : '--'}</b></span>
                <span><i class="vma-dot" style="background:#ff9800"></i>Fwd <b>${fwdPe ? fwdPe.toFixed(1) + 'x' : '--'}</b></span>
                <span><i class="vma-dot" style="background:#e91e63"></i>MA <b>${maPe ? maPe.toFixed(1) + 'x' : '--'}</b> (${zText})</span>
                <span class="pl-target">${peTargetHtml}</span>
              </div>
            `);
          }
        } else if (kind === 'pb') {
          const pb = this.pbData;
          if (!pb || !pb.hasData) {
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">PB</span>
                <span class="neu">${escHtml(_tr('charts.noBvpsPrompt', null, '無內建淨值 — 請於「參數」輸入手動淨值'))}</span>
              </div>
            `);
          } else {
            const curPb = e.pb !== null && e.pb !== undefined ? e.pb : pb.latestPb;
            const maPb = e.maPb !== null && e.maPb !== undefined ? e.maPb : pb.latestMaPb;
            const sdPb = e.stdPb !== null && e.stdPb !== undefined ? e.stdPb : pb.latestStdPb;
            const z = curPb && maPb && sdPb > 0 ? (curPb - maPb) / sdPb : pb.zScore;
            const zText = z !== null && z !== undefined ? `${z >= 0 ? '+' : ''}${z.toFixed(2)}σ` : '--';
            const pbImp = pb.impPrice !== null && pb.impPrice !== undefined
              ? `${formatPrice(pb.impPrice, this.decimals, this.tick)} (${pb.impChgPct >= 0 ? '+' : ''}${pb.impChgPct.toFixed(1)}%)`
              : '--';
            const pbTargetHtml = escHtml(
              _tr('charts.pbTargetSummary', { targetPb: pb.targetPb, imp: '__IMP__' }, '目標 {targetPb}x → __IMP__')
            ).replace('__IMP__', `<b>${escHtml(pbImp)}</b>`);
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">PB</span>
                <span><i class="vma-dot" style="background:#00bcd4"></i>PB <b>${curPb ? curPb.toFixed(2) + 'x' : '--'}</b></span>
                <span><i class="vma-dot" style="background:#e91e63"></i>MA <b>${maPb ? maPb.toFixed(2) + 'x' : '--'}</b> (${zText})</span>
                <span class="pl-target">${pbTargetHtml}</span>
              </div>
            `);
          }
        } else if (kind === 'margin') {
          const m = this.marginData;
          if (!m || !m.hasData) {
            const msg = m && m.reason ? m.reason : _tr('charts.marginLoading', null, '融資資料載入中…');
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">${escHtml((m && m.label) || _tr('charts.marginBalance', null, '融資餘額'))}</span>
                <span class="neu">${escHtml(msg)}</span>
              </div>
            `);
          } else {
            const mv = e.marginVal;
            let valTxt = '--';
            if (mv !== null && mv !== undefined && Number.isFinite(mv)) {
              if (m.unit === '張') {
                valTxt = `${Math.round(mv).toLocaleString('en-US')} ${_tr('charts.marginUnitShares', null, '張')}`;
              } else if (m.unit === 'B USD') {
                valTxt = `$${mv.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}B`;
              } else {
                valTxt = `${mv.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${m.unit || ''}`.trim();
              }
            }
            const cadTag = m.cadence === 'monthly' && e.marginDate
              ? `<span>${escHtml(_tr('charts.marginMonthlyTag', { date: e.marginDate }, `月(${e.marginDate})`))}</span>`
              : '';
            const d1v = e.marginD1;
            const d2v = e.marginD2;
            let regHtml = '';
            if (Number.isFinite(d1v)) {
              if (d1v > 0) {
                regHtml = Number.isFinite(d2v) && d2v < 0
                  ? `<span class="up">${escHtml(_tr('charts.regimeSlowing', null, '鈍化↗'))}</span>`
                  : `<span class="up">${escHtml(_tr('charts.regimeAccelUp', null, '加速↑'))}</span>`;
              } else if (d1v < 0) {
                regHtml = Number.isFinite(d2v) && d2v > 0
                  ? `<span class="down">${escHtml(_tr('charts.regimeConverging', null, '收斂↘'))}</span>`
                  : `<span class="down">${escHtml(_tr('charts.regimeAccelDown', null, '加速↓'))}</span>`;
              } else {
                regHtml = `<span class="neu">${escHtml(_tr('charts.regimeFlat', null, '持平'))}</span>`;
              }
            }
            rows.push(`
              <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
                <span class="pl-title">${escHtml(m.label || _tr('charts.marginBalance', null, '融資餘額'))}</span>
                <span><i class="vma-dot" style="background:#38bdf8"></i><b>${escHtml(valTxt)}</b></span>
                ${cadTag}
                ${regHtml}
              </div>
            `);
          }
        } else if (kind === 'margin_d1') {
          const d1v = e.marginD1;
          const d1Cls = Number.isFinite(d1v) ? (d1v >= 0 ? 'up' : 'down') : '';
          rows.push(`
            <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
              <span class="pl-title">${escHtml(_tr('charts.marginD1Title', null, '融資 d1'))}</span>
              <span>${escHtml(_tr('charts.marginD1Sub', null, '一階導數 · 斜率動能'))} <b class="${d1Cls}">${_formatDeriv(d1v)}</b></span>
            </div>
          `);
        } else if (kind === 'margin_d2') {
          const d2v = e.marginD2;
          rows.push(`
            <div class="pane-legend-row" style="top:${topPx}px; max-width:${plotW - 8}px;">
              <span class="pl-title">${escHtml(_tr('charts.marginD2Title', null, '融資 d2'))}</span>
              <span><i class="vma-dot" style="background:#c084fc"></i>${escHtml(_tr('charts.marginD2Sub', null, '二階導數 · 加速度拐點'))} <b style="color:#c084fc">${_formatDeriv(d2v)}</b></span>
            </div>
          `);
        }
      });

      this.paneLegendsEl.innerHTML = rows.join('');
    }

    _renderIndicators() {
      if (!this.indicatorSvg) return;
      const hasForecast = Boolean(this.showForecast && this.forecastData);
      if (!this.bars.length || (!this.showLIQ && !this.showSR && !this.showSMV && !hasForecast)) {
        this.indicatorSvg.innerHTML = '';
        return;
      }

      const t = getThemeVars();
      const ts = this.chart.timeScale();
      const plotW = ts.width() || this.indicatorSvg.clientWidth;
      const pane0H = this.chart.panes()[0] ? this.chart.panes()[0].getHeight() : this.indicatorSvg.clientHeight;
      if (!(plotW > 0 && pane0H > 0)) {
        this.indicatorSvg.innerHTML = '';
        return;
      }

      const range = ts.getVisibleLogicalRange();
      const visFrom = range ? Math.max(0, Math.floor(range.from) - 2) : 0;
      const visTo = range ? Math.min(this.bars.length - 1, Math.ceil(range.to) + 2) : this.bars.length - 1;
      const { formatPrice, formatVolume } = global.QuantData;
      const parts = [];

      // 1. Buyers & Sellers Profile + Dynamic S/R (Zeiierman)
      if (this.showSR && this.vpSrData) {
        const { profile, levels } = this.vpSrData;
        if (profile && profile.maxVol > 0) {
          const profMaxW = Math.min(82, Math.max(36, plotW * 0.16));
          const rightEdge = plotW - 3;
          const { bot, step, rows, tot, buy, maxVol, pocRow, pocPrice } = profile;

          for (let r = 0; r < rows; r++) {
            const rv = tot[r];
            if (rv <= 0) continue;
            const yTop = this.candleSeries.priceToCoordinate(bot + (r + 0.92) * step);
            const yBot = this.candleSeries.priceToCoordinate(bot + (r + 0.08) * step);
            if (yTop === null || yBot === null) continue;
            if (yBot < 0 || yTop > pane0H) continue;

            const h = Math.max(1.5, Math.abs(yBot - yTop));
            const y = Math.min(yTop, yBot);
            const str = rv / maxVol;
            const totalW = Math.max(2, profMaxW * str);
            const bShare = Math.max(0, Math.min(1, buy[r] / rv));
            const buyW = totalW * bShare;
            const sellW = totalW - buyW;
            const xStart = rightEdge - totalW;
            const alpha = (0.24 + 0.30 * str).toFixed(2);

            if (sellW > 0.5) {
              parts.push(`<rect x="${xStart.toFixed(1)}" y="${y.toFixed(1)}" width="${sellW.toFixed(1)}" height="${h.toFixed(1)}" fill="rgba(74, 88, 182, ${alpha})" />`);
            }
            if (buyW > 0.5) {
              parts.push(`<rect x="${(xStart + sellW).toFixed(1)}" y="${y.toFixed(1)}" width="${buyW.toFixed(1)}" height="${h.toFixed(1)}" fill="rgba(43, 158, 143, ${alpha})" />`);
            }
            if (r === pocRow) {
              parts.push(`<rect x="${xStart.toFixed(1)}" y="${y.toFixed(1)}" width="${totalW.toFixed(1)}" height="${h.toFixed(1)}" fill="none" stroke="${t.accent}" stroke-width="1.2" />`);
            }
          }

          const pocY = this.candleSeries.priceToCoordinate(pocPrice);
          if (pocY !== null && pocY >= 6 && pocY <= pane0H - 6) {
            const pocLeft = Math.max(6, rightEdge - profMaxW - 58);
            parts.push(`<line x1="${pocLeft.toFixed(1)}" y1="${pocY.toFixed(1)}" x2="${rightEdge.toFixed(1)}" y2="${pocY.toFixed(1)}" stroke="${t.accent}" stroke-width="1.1" stroke-dasharray="3,2" />`);
            const pocTxt = `POC ${formatPrice(pocPrice, this.decimals, this.tick)}`;
            const pocBw = pocTxt.length * 5.6 + 8;
            parts.push(`<rect x="${(pocLeft - pocBw - 2).toFixed(1)}" y="${(pocY - 7).toFixed(1)}" width="${pocBw.toFixed(1)}" height="14" fill="${t.headBg}" stroke="${t.accent}" stroke-width="0.8" />`);
            parts.push(`<text x="${(pocLeft - pocBw / 2 - 2).toFixed(1)}" y="${(pocY + 3).toFixed(1)}" text-anchor="middle" fill="${t.accent}" font-family="${t.fontMono}" font-size="9" font-weight="600">${pocTxt}</text>`);
          }
        }

        if (levels && levels.length) {
          levels.forEach((lv) => {
            const y = this.candleSeries.priceToCoordinate(lv.p);
            if (y === null || y < 2 || y > pane0H - 2) return;
            const rawX = ts.logicalToCoordinate(lv.bornIndex);
            const x1 = rawX === null ? 0 : Math.max(0, Math.min(plotW - 14, rawX));
            const x2 = plotW - 2;
            const col = lv.supp ? t.up : t.down;
            const sw = lv.sc >= 70 ? 1.8 : lv.sc >= 50 ? 1.3 : 1.0;
            const op = lv.sc >= 70 ? '0.88' : lv.sc >= 50 ? '0.68' : '0.48';

            parts.push(`<line x1="${x1.toFixed(1)}" y1="${y.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y.toFixed(1)}" stroke="${col}" stroke-width="${sw}" stroke-opacity="${op}" />`);
            if (rawX !== null && rawX >= 0 && rawX <= plotW) {
              parts.push(`<circle cx="${rawX.toFixed(1)}" cy="${y.toFixed(1)}" r="2.8" fill="${col}" fill-opacity="0.85" />`);
            }
            const scTxt = `${lv.supp ? 'S' : 'R'}${Math.round(lv.sc)}`;
            const pillW = 24;
            const pillX = Math.max(4, plotW - pillW - 4);
            const pillY = Math.max(2, Math.min(pane0H - 14, y - 6));
            parts.push(`<rect x="${pillX}" y="${pillY.toFixed(1)}" width="${pillW}" height="12" rx="1" fill="${t.headBg}" fill-opacity="0.88" stroke="${col}" stroke-width="0.7" />`);
            parts.push(`<text x="${pillX + pillW / 2}" y="${(pillY + 9).toFixed(1)}" text-anchor="middle" fill="${col}" font-family="${t.fontMono}" font-size="8.5" font-weight="700">${scTxt}</text>`);
          });
        }
      }

      // 2. Smart Money Volume Activity [AlgoAlpha]
      if (this.showSMV && this.smvData) {
        const { bubbles, levels, summary } = this.smvData;
        if (levels && levels.length) {
          levels.forEach((lv) => {
            const y = this.candleSeries.priceToCoordinate(lv.price);
            if (y === null || y < 2 || y > pane0H - 2) return;
            const rawX = ts.logicalToCoordinate(lv.createdIndex);
            const x1 = rawX === null ? 0 : Math.max(0, Math.min(plotW - 10, rawX));
            const col = lv.cls === 'smart'
              ? (lv.isBull ? '#00ffbb' : '#ff3b30')
              : (lv.isBull ? '#9ca3af' : '#6b7280');
            const op = lv.cls === 'smart' ? '0.78' : '0.45';
            parts.push(`<line x1="${x1.toFixed(1)}" y1="${y.toFixed(1)}" x2="${(plotW - 2).toFixed(1)}" y2="${y.toFixed(1)}" stroke="${col}" stroke-width="${lv.cls === 'smart' ? 1.4 : 1.0}" stroke-dasharray="4,2" stroke-opacity="${op}" />`);
          });
        }

        if (bubbles && bubbles.length) {
          bubbles.forEach((b) => {
            if (b.index < visFrom || b.index > visTo) return;
            const x = ts.logicalToCoordinate(b.index);
            const y = this.candleSeries.priceToCoordinate(b.price);
            if (x === null || y === null || y < 2 || y > pane0H - 2) return;
            const col = b.cls === 'smart'
              ? (b.isBull ? '#00ffbb' : '#ff3b30')
              : (b.isBull ? '#9ca3af' : '#6b7280');
            const r = Math.max(3.5, Math.min(12, 2 + b.z * 1.4));
            const op = Math.min(0.85, 0.25 + b.z * 0.1).toFixed(2);
            parts.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r.toFixed(1)}" fill="${col}" fill-opacity="${op}" stroke="${col}" stroke-width="1" />`);
          });
        }

        if (summary) {
          const boxW = 148;
          const boxH = 38;
          const bx = Math.max(6, plotW - boxW - 6);
          const by = 6;
          parts.push(`<rect x="${bx}" y="${by}" width="${boxW}" height="${boxH}" fill="${t.headBg}" fill-opacity="0.88" stroke="${t.borderStrong}" stroke-width="0.8" />`);
          const smartTxt = escHtml(_tr('charts.smartProfit', { win: formatVolume(summary.smartProfit), loss: formatVolume(summary.smartLoss) }, `Smart 盈 ${formatVolume(summary.smartProfit)} / 虧 ${formatVolume(summary.smartLoss)}`));
          const retailTxt = escHtml(_tr('charts.retailProfit', { win: formatVolume(summary.retailProfit), loss: formatVolume(summary.retailLoss) }, `Retail 盈 ${formatVolume(summary.retailProfit)} / 虧 ${formatVolume(summary.retailLoss)}`));
          parts.push(`<text x="${bx + 6}" y="${by + 12}" fill="#00ffbb" font-family="${t.fontMono}" font-size="8.5" font-weight="600">${smartTxt}</text>`);
          parts.push(`<text x="${bx + 6}" y="${by + 27}" fill="${t.textSecondary}" font-family="${t.fontMono}" font-size="8.5">${retailTxt}</text>`);
        }
      }

      // 3. Liquidity Hunter | Clean Signals
      if (this.showLIQ && this.liqSignals && this.liqSignals.length) {
        this.liqSignals.forEach((sig) => {
          if (sig.index < visFrom || sig.index > visTo) return;
          const x = ts.logicalToCoordinate(sig.index);
          const yRaw = this.candleSeries.priceToCoordinate(sig.price);
          if (x === null || yRaw === null) return;
          if (x < 6 || x > plotW - 6) return;

          const isBuy = sig.type === 'buy';
          const pillW = 28;
          const pillH = 13;
          const yOff = isBuy ? yRaw + 12 : yRaw - 12 - pillH;
          if (yOff < 2 || yOff + pillH > pane0H - 2) return;

          const px = Math.max(2, Math.min(plotW - pillW - 2, x - pillW / 2));
          const col = isBuy ? t.up : t.down;
          const txt = isBuy ? 'BUY' : 'SELL';
          if (isBuy) {
            parts.push(`<polygon points="${x.toFixed(1)},${(yRaw + 4).toFixed(1)} ${(x - 3.5).toFixed(1)},${(yOff + 1).toFixed(1)} ${(x + 3.5).toFixed(1)},${(yOff + 1).toFixed(1)}" fill="${col}" />`);
          } else {
            parts.push(`<polygon points="${x.toFixed(1)},${(yRaw - 4).toFixed(1)} ${(x - 3.5).toFixed(1)},${(yOff + pillH - 1).toFixed(1)} ${(x + 3.5).toFixed(1)},${(yOff + pillH - 1).toFixed(1)}" fill="${col}" />`);
          }
          parts.push(`<rect x="${px.toFixed(1)}" y="${yOff.toFixed(1)}" width="${pillW}" height="${pillH}" rx="2" fill="${col}" />`);
          parts.push(`<text x="${(px + pillW / 2).toFixed(1)}" y="${(yOff + 9.5).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-family="${t.fontMono}" font-size="8.5" font-weight="700">${txt}</text>`);
        });
      }

      // 4. Forecast Cone & Median Path Overlay
      if (hasForecast) {
        const fc = this.forecastData;
        const dpb = Math.max(1, Number(this.forecastDaysPerBar) || 1);
        const lastIdx = this.bars.length - 1;
        const lastX = ts.logicalToCoordinate(lastIdx);
        const prevX = lastIdx > 0 ? ts.logicalToCoordinate(lastIdx - 1) : null;
        const nextX = ts.logicalToCoordinate(lastIdx + 1);
        const pxPerBar =
          lastX !== null && prevX !== null && lastX > prevX
            ? lastX - prevX
            : nextX !== null && lastX !== null && nextX > lastX
              ? nextX - lastX
              : null;
        const xForStep = (step) => {
          if (step === 0) return lastX;
          if (lastX !== null && pxPerBar !== null) {
            return lastX + (step / dpb) * pxPerBar;
          }
          const intIdx = lastIdx + Math.round(step / dpb);
          return ts.logicalToCoordinate(intIdx);
        };

        const groupColors = { composite: t.accent, tech: '#38bdf8', macro: '#c084fc' };
        let primaryBands = null;
        let bandCol = t.accent;

        if (fc.mode === 'qg' && fc.groups) {
          const order = [fc.activeGroup, 'composite', 'tech', 'macro'];
          for (let i = 0; i < order.length; i++) {
            const gid = order[i];
            const g = gid && fc.groups[gid];
            if (g && g.activeCount > 0 && g.bands && Array.isArray(g.bands.p50) && g.bands.p50.length > 1) {
              primaryBands = g.bands;
              bandCol = groupColors[gid] || t.accent;
              break;
            }
          }
        } else if (fc.bands && Array.isArray(fc.bands.p50) && fc.bands.p50.length > 1) {
          primaryBands = fc.bands;
        }

        if (primaryBands) {
          const buildPolyPoints = (upperArr, lowerArr) => {
            const len = Math.min(upperArr.length, lowerArr.length);
            const topPts = [];
            const botPts = [];
            for (let i = 0; i < len; i++) {
              const x = xForStep(i);
              const yu = this.candleSeries.priceToCoordinate(upperArr[i]);
              const yl = this.candleSeries.priceToCoordinate(lowerArr[i]);
              if (x === null || yu === null || yl === null) continue;
              topPts.push(`${x.toFixed(1)},${yu.toFixed(1)}`);
              botPts.unshift(`${x.toFixed(1)},${yl.toFixed(1)}`);
            }
            return topPts.length >= 2 && botPts.length >= 2 ? [...topPts, ...botPts].join(' ') : null;
          };

          const buildLinePoints = (arr) => {
            const pts = [];
            for (let i = 0; i < arr.length; i++) {
              const x = xForStep(i);
              const y = this.candleSeries.priceToCoordinate(arr[i]);
              if (x === null || y === null) continue;
              pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
            }
            return pts.length >= 2 ? pts.join(' ') : null;
          };

          if (lastX !== null && lastX >= 0 && lastX <= plotW) {
            parts.push(`<line x1="${lastX.toFixed(1)}" y1="4" x2="${lastX.toFixed(1)}" y2="${(pane0H - 4).toFixed(1)}" stroke="${t.borderStrong}" stroke-width="1" stroke-dasharray="2,3" />`);
          }

          const poly9010 = buildPolyPoints(primaryBands.p90, primaryBands.p10);
          if (poly9010) {
            parts.push(`<polygon points="${poly9010}" fill="${bandCol}" fill-opacity="0.11" />`);
          }
          const poly7525 = buildPolyPoints(primaryBands.p75, primaryBands.p25);
          if (poly7525) {
            parts.push(`<polygon points="${poly7525}" fill="${bandCol}" fill-opacity="0.20" />`);
          }

          const line90 = buildLinePoints(primaryBands.p90);
          if (line90) {
            parts.push(`<polyline points="${line90}" fill="none" stroke="${bandCol}" stroke-width="1" stroke-dasharray="3,3" stroke-opacity="0.45" />`);
          }
          const line10 = buildLinePoints(primaryBands.p10);
          if (line10) {
            parts.push(`<polyline points="${line10}" fill="none" stroke="${bandCol}" stroke-width="1" stroke-dasharray="3,3" stroke-opacity="0.45" />`);
          }

          if (fc.mode === 'qg' && fc.groups) {
            const vis = fc.visibleGroups || {};
            ['composite', 'tech', 'macro'].forEach((gid) => {
              if (vis[gid] === false) return;
              const g = fc.groups[gid];
              if (!g || g.activeCount <= 0 || !g.bands || !Array.isArray(g.bands.p50)) return;
              const col = groupColors[gid] || t.accent;
              const isFocus = gid === fc.activeGroup;
              const pts = buildLinePoints(g.bands.p50);
              if (pts) {
                parts.push(
                  `<polyline points="${pts}" fill="none" stroke="${col}" stroke-width="${isFocus ? '2' : '1.35'}" ${isFocus ? '' : 'stroke-dasharray="4,2"'} stroke-opacity="${isFocus ? '0.95' : '0.8'}" />`
                );
              }
            });
          } else {
            const line50 = buildLinePoints(primaryBands.p50);
            if (line50) {
              parts.push(`<polyline points="${line50}" fill="none" stroke="${bandCol}" stroke-width="2" stroke-opacity="0.95" />`);
            }
          }

          // Terminal pills for P90, P50, P10 with vertical anti-overlap spacing
          const endIdx = primaryBands.p50.length - 1;
          const endX = xForStep(endIdx);
          if (endX !== null && endX >= 0 && endX <= plotW + 10) {
            const rawTags = [
              { key: 'P90', val: primaryBands.p90[endIdx], col: bandCol },
              { key: 'P50', val: primaryBands.p50[endIdx], col: bandCol },
              { key: 'P10', val: primaryBands.p10[endIdx], col: bandCol }
            ]
              .map((item) => {
                const y = this.candleSeries.priceToCoordinate(item.val);
                return y !== null ? { ...item, y } : null;
              })
              .filter(Boolean)
              .sort((a, b) => a.y - b.y);

            for (let i = 0; i < rawTags.length; i++) {
              rawTags[i].y = Math.max(9, Math.min(pane0H - 9, rawTags[i].y));
              if (i > 0 && rawTags[i].y - rawTags[i - 1].y < 14) {
                rawTags[i].y = Math.min(pane0H - 9, rawTags[i - 1].y + 14);
              }
            }
            for (let i = rawTags.length - 2; i >= 0; i--) {
              if (rawTags[i + 1].y - rawTags[i].y < 14) {
                rawTags[i].y = Math.max(9, rawTags[i + 1].y - 14);
              }
            }

            rawTags.forEach((tag) => {
              const label = `${tag.key} ${formatPrice(tag.val, this.decimals, this.tick)}`;
              const pw = Math.ceil(label.length * 5.6 + 8);
              const px = Math.max(4, Math.min(plotW - pw - 4, endX + 4));
              const py = tag.y - 6.5;
              const isMid = tag.key === 'P50';
              parts.push(`<rect x="${px.toFixed(1)}" y="${py.toFixed(1)}" width="${pw}" height="13" rx="1.5" fill="${isMid ? tag.col : t.headBg}" fill-opacity="0.92" stroke="${tag.col}" stroke-width="0.9" />`);
              parts.push(`<text x="${(px + pw / 2).toFixed(1)}" y="${(py + 9.5).toFixed(1)}" text-anchor="middle" fill="${isMid ? '#0b0f17' : t.textPrimary}" font-family="${t.fontMono}" font-size="8.5" font-weight="700">${label}</text>`);
            });
          }
        }
      }

      this.indicatorSvg.innerHTML = `<defs><clipPath id="${this.indClipId}"><rect x="0" y="0" width="${Math.max(0, plotW)}" height="${Math.max(0, pane0H)}" /></clipPath></defs><g clip-path="url(#${this.indClipId})">${parts.join('')}</g>`;
    }

    _renderDrawings() {
      if (!this.overlaySvg) return;
      const all = this.pendingDraw ? [...this.drawings, this.pendingDraw] : this.drawings;
      if (!all.length && !this.hoverPoint) {
        this.overlaySvg.innerHTML = '';
        return;
      }

      const t = getThemeVars();
      const ts = this.chart.timeScale();
      const plotW = ts.width() || this.overlaySvg.clientWidth;
      const pane0H = this.chart.panes()[0] ? this.chart.panes()[0].getHeight() : this.overlaySvg.clientHeight;
      const parts = [];

      all.forEach((d) => {
        const x1 = ts.logicalToCoordinate(d.p1.logical);
        const y1 = this.candleSeries.priceToCoordinate(d.p1.price);
        const x2 = ts.logicalToCoordinate(d.p2.logical);
        const y2 = this.candleSeries.priceToCoordinate(d.p2.price);
        if (x1 === null || y1 === null || x2 === null || y2 === null) return;
        if (y1 > pane0H && y2 > pane0H) return;

        if (d.type === 'trendline') {
          parts.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${t.accent}" stroke-width="1.5" />`);
          parts.push(`<circle cx="${x1}" cy="${y1}" r="3" fill="${t.accent}" />`);
          parts.push(`<circle cx="${x2}" cy="${y2}" r="3" fill="${t.accent}" />`);
        } else if (d.type === 'rect') {
          const rx = Math.min(x1, x2);
          const ry = Math.min(y1, y2);
          const rw = Math.max(2, Math.abs(x2 - x1));
          const rh = Math.max(2, Math.abs(y2 - y1));
          parts.push(
            `<rect x="${rx}" y="${ry}" width="${rw}" height="${rh}" fill="${t.accent}22" stroke="${t.accent}" stroke-width="1" stroke-dasharray="3,2" />`
          );
        } else if (d.type === 'ruler') {
          const rx = Math.min(x1, x2);
          const ry = Math.min(y1, y2);
          const rw = Math.max(2, Math.abs(x2 - x1));
          const rh = Math.max(2, Math.abs(y2 - y1));
          const diff = d.p2.price - d.p1.price;
          const pct = (diff / Math.max(1e-9, d.p1.price)) * 100;
          const barsCnt = Math.abs(Math.round(d.p2.logical - d.p1.logical));
          const isPos = diff >= 0;
          const col = isPos ? t.up : t.down;
          const label = `${isPos ? '+' : ''}${global.QuantData.formatPrice(diff, this.decimals, this.tick)} (${isPos ? '+' : ''}${pct.toFixed(2)}%) · ${_tr('charts.rulerBars', { bars: barsCnt }, `${barsCnt}根`)}`;
          const boxW = Math.max(126, Math.ceil(label.length * 6.3) + 14);
          const boxH = 19;
          const boxX = Math.max(4, Math.min(Math.max(4, plotW - boxW - 4), rx + rw / 2 - boxW / 2));
          const boxY = Math.max(4, Math.min(Math.max(4, pane0H - boxH - 4), ry + rh / 2 - boxH / 2));

          parts.push(`<rect x="${rx}" y="${ry}" width="${rw}" height="${rh}" fill="${col}24" stroke="${col}" stroke-width="1" />`);
          parts.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${col}" stroke-width="1" stroke-dasharray="3,2" />`);
          parts.push(`<rect x="${boxX}" y="${boxY}" width="${boxW}" height="${boxH}" fill="${t.headBg}" stroke="${col}" stroke-width="1" />`);
          parts.push(
            `<text x="${boxX + boxW / 2}" y="${boxY + 13}" text-anchor="middle" fill="${t.textPrimary}" font-family="${t.fontMono}" font-size="10" font-weight="600">${label}</text>`
          );
        }
      });

      if (this.hoverPoint && this.activeTool !== 'crosshair') {
        const hx = ts.logicalToCoordinate(this.hoverPoint.logical);
        const hy = this.candleSeries.priceToCoordinate(this.hoverPoint.price);
        if (hx !== null && hy !== null && hx >= 0 && hx <= plotW && hy >= 0 && hy <= pane0H) {
          if (this.hoverPoint.snapped) {
            parts.push(`<circle cx="${hx}" cy="${hy}" r="4.5" fill="none" stroke="${t.accent}" stroke-width="1.5" />`);
            parts.push(`<circle cx="${hx}" cy="${hy}" r="1.8" fill="${t.accent}" />`);
          } else {
            parts.push(`<circle cx="${hx}" cy="${hy}" r="2.2" fill="${t.accent}" opacity="0.7" />`);
          }
        }
      }

      this.overlaySvg.innerHTML = `<defs><clipPath id="${this.clipId}"><rect x="0" y="0" width="${Math.max(0, plotW)}" height="${Math.max(0, pane0H)}" /></clipPath></defs><g clip-path="url(#${this.clipId})">${parts.join('')}</g>`;
    }
  }

  function _withAlpha(color, alphaHex) {
    if (typeof color === 'string' && /^#[0-9a-fA-F]{6}$/.test(color)) {
      return color + alphaHex;
    }
    return color;
  }

  class MonteCarloChart {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.mc = null;
      this.forecast = null;
      this.mode = 'mc'; // 'mc' | 'forecast'
      this.decimals = 2;
      this.tick = 0.01;
      this.hoverStep = null;
      this.axisW = 86;
      this.histW = 28;
      this._bindEvents();
      _chartInstances.add(this);
    }

    setData(mc, decimals, tick) {
      this.mc = mc;
      this.forecast = null;
      this.mode = 'mc';
      this.decimals = decimals;
      this.tick = tick || 0;
      this.hoverStep = null;
      this.render();
    }

    setForecastData(payload, decimals, tick) {
      this.forecast = payload || null;
      this.mode = 'forecast';
      this.decimals = decimals;
      this.tick = tick || 0;
      this.hoverStep = null;
      this.render();
    }

    _resolveForecastContext() {
      const f = this.forecast;
      if (!f || !f.groups) return null;
      const order = ['composite', 'tech', 'macro'];
      const vis = f.visibleGroups || { composite: true, tech: true, macro: true };

      const hasGroupData = (key) => {
        const g = f.groups[key];
        return Boolean(g && g.activeCount > 0 && g.bands && Array.isArray(g.bands.p50) && g.bands.p50.length > 1);
      };

      const visibleKeys = order.filter((k) => vis[k] !== false && hasGroupData(k));
      if (!visibleKeys.length) {
        return null;
      }

      const activeKey = f.activeGroup && visibleKeys.includes(f.activeGroup)
        ? f.activeGroup
        : visibleKeys[0];

      const activeGroup = f.groups[activeKey];
      const horizonDays = Math.max(
        1,
        ...visibleKeys.map((k) => f.groups[k].bands.p50.length - 1),
        Number.isFinite(Number(f.horizonDays)) ? Number(f.horizonDays) : 0
      );

      return {
        f,
        activeKey,
        activeGroup,
        visibleKeys,
        horizonDays
      };
    }

    _getActiveHorizon() {
      if (this.mode === 'forecast') {
        const fc = this._resolveForecastContext();
        return fc ? fc.horizonDays : 0;
      }
      return this.mc ? this.mc.horizonDays : 0;
    }

    _bindEvents() {
      this.canvas.addEventListener('mousemove', (e) => {
        const horizonDays = this._getActiveHorizon();
        if (!horizonDays) return;
        const rect = this.canvas.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const axisW = this.axisW;
        const histW = this.histW;
        const fanW = Math.max(40, rect.width - axisW - histW - 14);
        if (x >= 8 && x <= 8 + fanW) {
          const frac = (x - 8) / fanW;
          this.hoverStep = Math.max(0, Math.min(horizonDays, Math.round(frac * horizonDays)));
        } else {
          this.hoverStep = null;
        }
        this.render();
      });

      this.canvas.addEventListener('mouseleave', () => {
        if (this.hoverStep !== null) {
          this.hoverStep = null;
          this.render();
        }
      });
    }

    _drawQuantileAxis(ctx, opts) {
      const { plotW, axisW, topPad, plotH, yOf, bands, endIdx, theme, accentColor, accentContrast, outerColor } = opts;
      const defs = [
        { key: 'P90', arr: bands.p90, role: 'outer' },
        { key: 'P75', arr: bands.p75, role: 'inner' },
        { key: 'P50', arr: bands.p50, role: 'mid' },
        { key: 'P25', arr: bands.p25, role: 'inner' },
        { key: 'P10', arr: bands.p10, role: 'outer' }
      ];

      const minY = topPad + 6;
      const maxY = topPad + plotH - 6;
      const items = [];
      defs.forEach((d) => {
        if (!Array.isArray(d.arr) || d.arr.length === 0) return;
        const idx = Math.min(endIdx, d.arr.length - 1);
        const price = Number(d.arr[idx]);
        if (!Number.isFinite(price)) return;
        const rawY = Math.max(minY, Math.min(maxY, yOf(price)));
        items.push({
          key: d.key,
          role: d.role,
          price,
          rawY,
          labelY: rawY
        });
      });
      if (!items.length) return;

      items.sort((a, b) => a.rawY - b.rawY);
      const minGap = Math.min(13, Math.max(10, Math.floor((plotH - 8) / items.length)));
      for (let i = 1; i < items.length; i++) {
        if (items[i].labelY - items[i - 1].labelY < minGap) {
          items[i].labelY = items[i - 1].labelY + minGap;
        }
      }
      if (items[items.length - 1].labelY > maxY) {
        items[items.length - 1].labelY = maxY;
        for (let i = items.length - 2; i >= 0; i--) {
          if (items[i + 1].labelY - items[i].labelY < minGap) {
            items[i].labelY = items[i + 1].labelY - minGap;
          }
        }
      }
      if (items[0].labelY < minY) {
        items[0].labelY = minY;
      }

      const rightX = plotW + axisW - 3;
      const leftX = plotW + 5;
      ctx.textBaseline = 'middle';

      items.forEach((it) => {
        const priceStr = global.QuantData.formatPrice(it.price, this.decimals, this.tick);
        const ly = it.labelY;

        // Tick / leader line from plot edge to label
        ctx.strokeStyle = it.role === 'mid' ? accentColor : _withAlpha(theme.textMuted, '88');
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(plotW, Math.round(it.rawY) + 0.5);
        ctx.lineTo(plotW + 3, Math.round(ly) + 0.5);
        ctx.stroke();

        if (it.role === 'mid') {
          ctx.fillStyle = accentColor;
          ctx.fillRect(plotW + 2, ly - 6.5, axisW - 3, 13);
          ctx.fillStyle = accentContrast || '#000000';
          ctx.font = `700 9px ${theme.fontMono}`;
          ctx.textAlign = 'left';
          ctx.fillText(it.key, leftX, ly + 0.5);
          ctx.textAlign = 'right';
          ctx.fillText(priceStr, rightX, ly + 0.5);
        } else if (it.role === 'outer') {
          ctx.font = `600 9px ${theme.fontMono}`;
          ctx.fillStyle = outerColor;
          ctx.textAlign = 'left';
          ctx.fillText(it.key, leftX, ly);
          ctx.fillStyle = theme.textPrimary;
          ctx.font = `700 9px ${theme.fontMono}`;
          ctx.textAlign = 'right';
          ctx.fillText(priceStr, rightX, ly);
        } else {
          ctx.font = `500 8.5px ${theme.fontMono}`;
          ctx.fillStyle = theme.textMuted;
          ctx.textAlign = 'left';
          ctx.fillText(it.key, leftX, ly);
          ctx.fillStyle = theme.textSecondary;
          ctx.textAlign = 'right';
          ctx.fillText(priceStr, rightX, ly);
        }
      });
    }

    render() {
      const wrap = this.canvas.parentElement;
      if (!wrap) return;
      if (this.mode === 'forecast') {
        this._renderForecast(wrap);
        return;
      }
      if (!this.mc) return;
      this._renderMonteCarlo(wrap);
    }

    _renderForecast(wrap) {
      const w = wrap.clientWidth;
      const h = wrap.clientHeight;
      if (w <= 0 || h <= 0) return;

      const dpr = window.devicePixelRatio || 1;
      if (this.canvas.width !== Math.floor(w * dpr) || this.canvas.height !== Math.floor(h * dpr)) {
        this.canvas.width = Math.floor(w * dpr);
        this.canvas.height = Math.floor(h * dpr);
      }

      const ctx = this.ctx;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const t = getThemeVars();

      ctx.fillStyle = t.canvasBg;
      ctx.fillRect(0, 0, w, h);

      const fc = this._resolveForecastContext();
      if (!fc) {
        ctx.fillStyle = t.textMuted;
        ctx.font = `10px ${t.fontMono}`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const hasAnyData = Boolean(
          this.forecast &&
          this.forecast.groups &&
          ['composite', 'tech', 'macro'].some((k) => {
            const g = this.forecast.groups[k];
            return g && g.activeCount > 0 && g.bands && Array.isArray(g.bands.p50) && g.bands.p50.length > 1;
          })
        );
        const msg = (this.forecast && this.forecast.statusText) || (hasAnyData ? _tr('charts.allGroupsHidden', null, '所有分組曲線已隱藏') : _tr('charts.noEnabledForecast', null, '尚無啟用模型預測'));
        ctx.fillText(msg, w / 2, h / 2);
        return;
      }

      const { f, activeKey, activeGroup, visibleKeys, horizonDays } = fc;
      const axisW = this.axisW;
      const histW = this.histW;
      const topPad = 16;
      const botPad = 18;
      const plotW = Math.max(60, w - axisW);
      const fanW = Math.max(40, plotW - histW - 14);
      const plotH = Math.max(40, h - topPad - botPad);

      const groupStyle = {
        composite: { color: t.accent, contrast: t.accentContrast || '#000000', label: _tr('models.compositeGroup', null, '綜合'), dash: [] },
        tech: { color: '#38bdf8', contrast: '#04121d', label: _tr('models.techGroup', null, 'K棒'), dash: [] },
        macro: { color: '#c084fc', contrast: '#160624', label: _tr('models.macroGroup', null, '總經'), dash: [4, 2] }
      };

      const activeStyle = groupStyle[activeKey] || groupStyle.composite;
      const activeBands = activeGroup.bands;
      const spot = Number.isFinite(Number(f.spot)) && Number(f.spot) > 0 ? Number(f.spot) : activeBands.p50[0];
      const terminalHist = activeGroup.terminalHist;

      let minP = Math.min(spot, ...activeBands.p10);
      let maxP = Math.max(spot, ...activeBands.p90);
      if (terminalHist) {
        minP = Math.min(minP, terminalHist.min);
        maxP = Math.max(maxP, terminalHist.max);
      }
      visibleKeys.forEach((k) => {
        const b = f.groups[k].bands;
        for (let i = 0; i < b.p50.length; i++) {
          if (b.p50[i] < minP) minP = b.p50[i];
          if (b.p50[i] > maxP) maxP = b.p50[i];
        }
      });

      const pad = (maxP - minP) * 0.07 || spot * 0.02;
      minP -= pad;
      maxP += pad;

      const xOf = (step) => 8 + (step / horizonDays) * fanW;
      const yOf = (p) => topPad + ((maxP - p) / (maxP - minP)) * plotH;

      // Grid
      for (let g = 0; g <= 3; g++) {
        const gy = topPad + (plotH / 3) * g;
        ctx.strokeStyle = t.gridLine;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, Math.round(gy) + 0.5);
        ctx.lineTo(plotW, Math.round(gy) + 0.5);
        ctx.stroke();
      }

      const activeEnd = activeBands.p50.length - 1;

      // Active Group P10-P90 Shaded Band
      ctx.fillStyle = _withAlpha(activeStyle.color, '1A');
      ctx.beginPath();
      for (let i = 0; i <= activeEnd; i++) ctx.lineTo(xOf(i), yOf(activeBands.p90[i]));
      for (let i = activeEnd; i >= 0; i--) ctx.lineTo(xOf(i), yOf(activeBands.p10[i]));
      ctx.closePath();
      ctx.fill();

      // Active Group P25-P75 Shaded Band
      ctx.fillStyle = _withAlpha(activeStyle.color, '2C');
      ctx.beginPath();
      for (let i = 0; i <= activeEnd; i++) ctx.lineTo(xOf(i), yOf(activeBands.p75[i]));
      for (let i = activeEnd; i >= 0; i--) ctx.lineTo(xOf(i), yOf(activeBands.p25[i]));
      ctx.closePath();
      ctx.fill();

      // Subtle Kronos sample paths (when present and composite/tech is focused)
      const samplePaths = Array.isArray(f.samplePaths) ? f.samplePaths : [];
      if (samplePaths.length && (activeKey === 'composite' || activeKey === 'tech')) {
        ctx.strokeStyle = _withAlpha(t.textMuted, '2E');
        ctx.lineWidth = 0.75;
        samplePaths.forEach((path) => {
          const maxLen = Math.min(path.length, horizonDays + 1);
          if (maxLen < 2) return;
          ctx.beginPath();
          for (let i = 0; i < maxLen; i++) {
            const x = xOf(i);
            const y = Math.max(topPad, Math.min(topPad + plotH, yOf(path[i])));
            if (i === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.stroke();
        });
      }

      // Active Group Dashed P90 / P10 Lines
      [activeBands.p90, activeBands.p10].forEach((arr) => {
        ctx.strokeStyle = _withAlpha(activeStyle.color, 'B8');
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        for (let i = 0; i <= activeEnd; i++) {
          if (i === 0) ctx.moveTo(xOf(i), yOf(arr[i]));
          else ctx.lineTo(xOf(i), yOf(arr[i]));
        }
        ctx.stroke();
        ctx.setLineDash([]);
      });

      // Spot Reference Line
      ctx.strokeStyle = _withAlpha(t.textMuted, '70');
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(0, yOf(spot));
      ctx.lineTo(plotW, yOf(spot));
      ctx.stroke();
      ctx.setLineDash([]);

      // Draw Visible Group P50 Curves (secondary first, active group on top)
      const drawOrder = visibleKeys.filter((k) => k !== activeKey).concat(activeKey);
      drawOrder.forEach((key) => {
        const g = f.groups[key];
        if (!g || !g.bands || !g.bands.p50.length) return;
        const st = groupStyle[key] || groupStyle.composite;
        const isFocus = key === activeKey;
        const arr = g.bands.p50;

        ctx.save();
        ctx.strokeStyle = st.color;
        ctx.lineWidth = isFocus ? 2.3 : 1.55;
        ctx.globalAlpha = isFocus ? 1.0 : 0.85;
        if (!isFocus && st.dash.length) {
          ctx.setLineDash(st.dash);
        }
        ctx.beginPath();
        for (let i = 0; i < arr.length; i++) {
          if (i === 0) ctx.moveTo(xOf(i), yOf(arr[i]));
          else ctx.lineTo(xOf(i), yOf(arr[i]));
        }
        ctx.stroke();
        ctx.setLineDash([]);

        // Terminal endpoint dot
        const lastIdx = arr.length - 1;
        ctx.fillStyle = st.color;
        ctx.beginPath();
        ctx.arc(xOf(lastIdx), yOf(arr[lastIdx]), isFocus ? 2.8 : 2.1, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      });

      // Right-hand Terminal Distribution Histogram
      const histX = 8 + fanW + 4;
      if (terminalHist && Array.isArray(terminalHist.bins) && terminalHist.bins.length) {
        const binCount = terminalHist.bins.length;
        const maxBin = Math.max(...terminalHist.bins) || 1;
        const binSpan = (terminalHist.max - terminalHist.min) / binCount;
        for (let b = 0; b < binCount; b++) {
          const pLo = terminalHist.min + b * binSpan;
          const pHi = pLo + binSpan;
          const yTop = yOf(pHi);
          const yBot = yOf(pLo);
          const barH = Math.max(1.5, yBot - yTop - 1);
          const barW = (terminalHist.bins[b] / maxBin) * histW;
          const midP = (pLo + pHi) / 2;
          ctx.fillStyle = midP >= spot ? _withAlpha(t.up, '88') : _withAlpha(t.down, '88');
          ctx.fillRect(histX, yTop, barW, barH);
        }
      }

      // Axis Divider + Bottom Time Labels
      ctx.strokeStyle = t.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(plotW + 0.5, 0);
      ctx.lineTo(plotW + 0.5, h);
      ctx.stroke();

      ctx.fillStyle = t.textMuted;
      ctx.font = `9.5px ${t.fontMono}`;
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      ctx.fillText('T+0', 8, h - 8);
      ctx.textAlign = 'center';
      ctx.fillText(`T+${Math.round(horizonDays / 2)}`, xOf(horizonDays / 2), h - 8);
      ctx.textAlign = 'right';
      ctx.fillText(`T+${horizonDays}D`, 8 + fanW, h - 8);
      ctx.textAlign = 'left';
      ctx.fillText(_tr('charts.distLabel', null, '分佈'), histX, h - 8);

      // Right-Axis Embedded Quantile Price Readouts (P90/P75/P50/P25/P10)
      this._drawQuantileAxis(ctx, {
        plotW,
        axisW,
        topPad,
        plotH,
        yOf,
        bands: activeBands,
        endIdx: activeEnd,
        theme: t,
        accentColor: activeStyle.color,
        accentContrast: activeStyle.contrast,
        outerColor: activeStyle.color
      });

      // Top Compact Legend / Hover Readout
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, plotW - 2, topPad + 2);
      ctx.clip();
      ctx.font = `9px ${t.fontMono}`;
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';

      if (this.hoverStep !== null) {
        const hs = Math.min(this.hoverStep, activeEnd);
        const p50 = global.QuantData.formatPrice(activeBands.p50[hs], this.decimals, this.tick);
        const p10 = global.QuantData.formatPrice(activeBands.p10[hs], this.decimals, this.tick);
        const p90 = global.QuantData.formatPrice(activeBands.p90[hs], this.decimals, this.tick);

        let cursorX = 6;
        ctx.fillStyle = t.textPrimary;
        const headTxt = `T+${this.hoverStep}D `;
        ctx.fillText(headTxt, cursorX, 8);
        cursorX += ctx.measureText(headTxt).width;

        ctx.fillStyle = activeStyle.color;
        const mainTxt = `${activeStyle.label}:${p50} (${p10}–${p90})`;
        ctx.fillText(mainTxt, cursorX, 8);
        cursorX += ctx.measureText(mainTxt).width + 6;

        visibleKeys.forEach((key) => {
          if (key === activeKey || cursorX >= plotW - 36) return;
          const g = f.groups[key];
          const idx = Math.min(this.hoverStep, g.bands.p50.length - 1);
          const st = groupStyle[key];
          const txt = `${st.label}:${global.QuantData.formatPrice(g.bands.p50[idx], this.decimals, this.tick)}`;
          ctx.fillStyle = st.color;
          ctx.fillText(txt, cursorX, 8);
          cursorX += ctx.measureText(txt).width + 6;
        });
      } else {
        let cursorX = 6;
        ['composite', 'tech', 'macro'].forEach((key) => {
          if (!visibleKeys.includes(key)) return;
          const st = groupStyle[key];
          const isFocus = key === activeKey;
          const marker = !isFocus && st.dash.length ? '┄' : '—';
          const txt = `${marker}${st.label}`;
          ctx.fillStyle = st.color;
          ctx.font = `${isFocus ? '700' : '500'} 9px ${t.fontMono}`;
          ctx.fillText(txt, cursorX, 8);
          cursorX += ctx.measureText(txt).width + 7;
        });

        if (f.macroTechDiff && Number.isFinite(f.macroTechDiff.spreadPct)) {
          const sp = f.macroTechDiff.spreadPct;
          const sign = sp >= 0 ? '+' : '';
          const diffTxt = `Δ${sign}${sp.toFixed(1)}% ${f.macroTechDiff.regimeLabel}`;
          ctx.fillStyle = sp > 0.35 ? t.up : (sp < -0.35 ? t.down : t.textMuted);
          ctx.font = `600 9px ${t.fontMono}`;
          ctx.fillText(diffTxt, cursorX, 8);
        }
      }
      ctx.restore();

      // Hover Crosshair + Group Dots
      if (this.hoverStep !== null) {
        const hx = xOf(this.hoverStep);
        ctx.strokeStyle = t.crosshair;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(Math.round(hx) + 0.5, topPad);
        ctx.lineTo(Math.round(hx) + 0.5, topPad + plotH);
        ctx.stroke();
        ctx.setLineDash([]);

        visibleKeys.forEach((key) => {
          const g = f.groups[key];
          const idx = Math.min(this.hoverStep, g.bands.p50.length - 1);
          const st = groupStyle[key];
          const hy = yOf(g.bands.p50[idx]);
          ctx.fillStyle = t.canvasBg;
          ctx.strokeStyle = st.color;
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.arc(hx, hy, key === activeKey ? 3.2 : 2.4, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        });
      }
    }

    _renderMonteCarlo(wrap) {
      const w = wrap.clientWidth;
      const h = wrap.clientHeight;
      if (w <= 0 || h <= 0) return;

      const dpr = window.devicePixelRatio || 1;
      if (this.canvas.width !== Math.floor(w * dpr) || this.canvas.height !== Math.floor(h * dpr)) {
        this.canvas.width = Math.floor(w * dpr);
        this.canvas.height = Math.floor(h * dpr);
      }

      const ctx = this.ctx;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const t = getThemeVars();

      ctx.fillStyle = t.canvasBg;
      ctx.fillRect(0, 0, w, h);

      const axisW = this.axisW;
      const histW = this.histW;
      const topPad = 14;
      const botPad = 18;
      const plotW = Math.max(60, w - axisW);
      const fanW = Math.max(40, plotW - histW - 14);
      const plotH = Math.max(40, h - topPad - botPad);

      const { bands, samplePaths, horizonDays, spot, terminalHist } = this.mc;
      let minP = Math.min(...bands.p10, terminalHist.min);
      let maxP = Math.max(...bands.p90, terminalHist.max);
      const pad = (maxP - minP) * 0.06 || spot * 0.02;
      minP -= pad;
      maxP += pad;

      const xOf = (step) => 8 + (step / horizonDays) * fanW;
      const yOf = (p) => topPad + ((maxP - p) / (maxP - minP)) * plotH;

      for (let g = 0; g <= 3; g++) {
        const gy = topPad + (plotH / 3) * g;
        ctx.strokeStyle = t.gridLine;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, Math.round(gy) + 0.5);
        ctx.lineTo(plotW, Math.round(gy) + 0.5);
        ctx.stroke();
      }

      ctx.fillStyle = t.accent2 + '1A';
      ctx.beginPath();
      for (let i = 0; i <= horizonDays; i++) ctx.lineTo(xOf(i), yOf(bands.p90[i]));
      for (let i = horizonDays; i >= 0; i--) ctx.lineTo(xOf(i), yOf(bands.p10[i]));
      ctx.closePath();
      ctx.fill();

      ctx.fillStyle = t.accent + '26';
      ctx.beginPath();
      for (let i = 0; i <= horizonDays; i++) ctx.lineTo(xOf(i), yOf(bands.p75[i]));
      for (let i = horizonDays; i >= 0; i--) ctx.lineTo(xOf(i), yOf(bands.p25[i]));
      ctx.closePath();
      ctx.fill();

      ctx.strokeStyle = t.textMuted + '30';
      ctx.lineWidth = 0.8;
      samplePaths.forEach((path) => {
        ctx.beginPath();
        for (let i = 0; i < path.length; i++) {
          const x = xOf(i);
          const y = yOf(path[i]);
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      });

      [bands.p90, bands.p10].forEach((arr) => {
        ctx.strokeStyle = t.accent2;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        for (let i = 0; i <= horizonDays; i++) {
          if (i === 0) ctx.moveTo(xOf(i), yOf(arr[i]));
          else ctx.lineTo(xOf(i), yOf(arr[i]));
        }
        ctx.stroke();
        ctx.setLineDash([]);
      });

      ctx.strokeStyle = t.textMuted + '70';
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(0, yOf(spot));
      ctx.lineTo(plotW, yOf(spot));
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.strokeStyle = t.accent;
      ctx.lineWidth = 2;
      ctx.beginPath();
      for (let i = 0; i <= horizonDays; i++) {
        if (i === 0) ctx.moveTo(xOf(i), yOf(bands.p50[i]));
        else ctx.lineTo(xOf(i), yOf(bands.p50[i]));
      }
      ctx.stroke();

      const histX = 8 + fanW + 4;
      const binCount = terminalHist.bins.length;
      const maxBin = Math.max(...terminalHist.bins) || 1;
      const binSpan = (terminalHist.max - terminalHist.min) / binCount;
      for (let b = 0; b < binCount; b++) {
        const pLo = terminalHist.min + b * binSpan;
        const pHi = pLo + binSpan;
        const yTop = yOf(pHi);
        const yBot = yOf(pLo);
        const barH = Math.max(1.5, yBot - yTop - 1);
        const barW = (terminalHist.bins[b] / maxBin) * histW;
        const midP = (pLo + pHi) / 2;
        ctx.fillStyle = midP >= spot ? t.up + '88' : t.down + '88';
        ctx.fillRect(histX, yTop, barW, barH);
      }

      ctx.strokeStyle = t.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(plotW + 0.5, 0);
      ctx.lineTo(plotW + 0.5, h);
      ctx.stroke();

      ctx.fillStyle = t.textMuted;
      ctx.font = `9.5px ${t.fontMono}`;
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      ctx.fillText('T+0', 8, h - 8);
      ctx.textAlign = 'center';
      ctx.fillText(`T+${Math.round(horizonDays / 2)}`, xOf(horizonDays / 2), h - 8);
      ctx.textAlign = 'right';
      ctx.fillText(`T+${horizonDays}D`, 8 + fanW, h - 8);
      ctx.textAlign = 'left';
      ctx.fillText(_tr('charts.distLabel', null, '分佈'), histX, h - 8);

      this._drawQuantileAxis(ctx, {
        plotW,
        axisW,
        topPad,
        plotH,
        yOf,
        bands,
        endIdx: horizonDays,
        theme: t,
        accentColor: t.accent,
        accentContrast: t.accentContrast,
        outerColor: t.accent2
      });

      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, plotW - 2, topPad + 4);
      ctx.clip();
      ctx.font = `9.5px ${t.fontMono}`;
      ctx.textAlign = 'left';
      if (this.hoverStep !== null) {
        const p50 = global.QuantData.formatPrice(bands.p50[this.hoverStep], this.decimals, this.tick);
        const p10 = global.QuantData.formatPrice(bands.p10[this.hoverStep], this.decimals, this.tick);
        const p90 = global.QuantData.formatPrice(bands.p90[this.hoverStep], this.decimals, this.tick);
        ctx.fillStyle = t.textPrimary;
        ctx.fillText(`T+${this.hoverStep}D  10:${p10}  50:${p50}  90:${p90}`, 6, 8);
      } else {
        ctx.fillStyle = t.accent;
        ctx.fillText('— P50', 8, 8);
        ctx.fillStyle = t.accent2;
        ctx.fillText('┄ P10–90', 54, 8);
        ctx.fillStyle = t.textMuted;
        ctx.fillText(`σ=${this.mc.sigmaPct.toFixed(1)}%`, 114, 8);
      }
      ctx.restore();

      if (this.hoverStep !== null) {
        const hx = xOf(this.hoverStep);
        ctx.strokeStyle = t.crosshair;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(Math.round(hx) + 0.5, topPad);
        ctx.lineTo(Math.round(hx) + 0.5, topPad + plotH);
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }
  }

  function renderSpreadSparkline(canvas, values) {
    if (!canvas || !values.length) return;
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (w <= 0 || h <= 0) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const t = getThemeVars();
    ctx.fillStyle = t.canvasBg;
    ctx.fillRect(0, 0, w, h);

    const minV = Math.min(...values) - 3;
    const maxV = Math.max(...values) + 3;
    const xOf = (i) => 4 + (i / (values.length - 1)) * (w - 8);
    const yOf = (v) => 4 + ((maxV - v) / (maxV - minV)) * (h - 8);

    ctx.strokeStyle = t.gridLine;
    ctx.beginPath();
    ctx.moveTo(0, Math.round(h / 2) + 0.5);
    ctx.lineTo(w, Math.round(h / 2) + 0.5);
    ctx.stroke();

    ctx.fillStyle = t.accent + '22';
    ctx.beginPath();
    ctx.moveTo(xOf(0), h);
    values.forEach((v, i) => ctx.lineTo(xOf(i), yOf(v)));
    ctx.lineTo(xOf(values.length - 1), h);
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = t.accent;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    values.forEach((v, i) => {
      if (i === 0) ctx.moveTo(xOf(i), yOf(v));
      else ctx.lineTo(xOf(i), yOf(v));
    });
    ctx.stroke();

    const lx = xOf(values.length - 1);
    const ly = yOf(values[values.length - 1]);
    ctx.fillStyle = t.accent;
    ctx.beginPath();
    ctx.arc(lx, ly, 2.5, 0, Math.PI * 2);
    ctx.fill();
  }

  function renderMiniWeeklySparkline(canvas, weeklyBars, isUp) {
    if (!canvas || !weeklyBars || !weeklyBars.length) return;
    const w = canvas.clientWidth || 56;
    const h = canvas.clientHeight || 16;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);

    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const t = getThemeVars();
    const closes = weeklyBars.slice(-24).map((b) => b.close);
    const minV = Math.min(...closes);
    const maxV = Math.max(...closes);
    const span = maxV - minV || 1;
    const col = isUp ? t.up : t.down;

    const xOf = (i) => 1 + (i / (closes.length - 1)) * (w - 3);
    const yOf = (v) => 2 + ((maxV - v) / span) * (h - 4);

    ctx.clearRect(0, 0, w, h);

    ctx.fillStyle = isUp ? t.upSoft : t.downSoft;
    ctx.beginPath();
    ctx.moveTo(xOf(0), h);
    closes.forEach((v, i) => ctx.lineTo(xOf(i), yOf(v)));
    ctx.lineTo(xOf(closes.length - 1), h);
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = col;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    closes.forEach((v, i) => {
      if (i === 0) ctx.moveTo(xOf(i), yOf(v));
      else ctx.lineTo(xOf(i), yOf(v));
    });
    ctx.stroke();

    const lx = xOf(closes.length - 1);
    const ly = yOf(closes[closes.length - 1]);
    ctx.fillStyle = col;
    ctx.beginPath();
    ctx.arc(lx, ly, 1.8, 0, Math.PI * 2);
    ctx.fill();
  }

  function _formatDeriv(v) {
    if (!Number.isFinite(v)) return '--';
    const prefix = v >= 0 ? '+' : '';
    const abs = Math.abs(v);
    if (abs >= 100) return `${prefix}${v.toFixed(0)}`;
    if (abs >= 10) return `${prefix}${v.toFixed(1)}`;
    if (abs >= 1) return `${prefix}${v.toFixed(2)}`;
    if (abs >= 0.01) return `${prefix}${v.toFixed(3)}`;
    return `${prefix}${v.toFixed(4)}`;
  }

  function _contrastInk(hex, fallback) {
    if (typeof hex === 'string' && /^#[0-9a-fA-F]{6}$/.test(hex)) {
      const r = parseInt(hex.slice(1, 3), 16);
      const g = parseInt(hex.slice(3, 5), 16);
      const b = parseInt(hex.slice(5, 7), 16);
      const lum = 0.299 * r + 0.587 * g + 0.114 * b;
      return lum > 152 ? '#000000' : '#ffffff';
    }
    return fallback || '#000000';
  }

  class MacroLineChart {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas ? canvas.getContext('2d') : null;
      this.opts = {
        key: opts.key || '',
        title: opts.title || '',
        colorKey: opts.colorKey || 'accent',
        refLines: opts.refLines || [],
        yDomain: opts.yDomain || null,
        minFloor: Number.isFinite(opts.minFloor) ? opts.minFloor : null,
        maxCeil: Number.isFinite(opts.maxCeil) ? opts.maxCeil : null,
        includeRefInDomain: opts.includeRefInDomain === true,
        zeroFill: Boolean(opts.zeroFill),
        showDerivatives: opts.showDerivatives !== false,
        expanded: Boolean(opts.expanded),
        logScale: Boolean(opts.logScale),
        allowLogScale: Boolean(opts.allowLogScale),
        onExpand: typeof opts.onExpand === 'function' ? opts.onExpand : null,
        formatValue: opts.formatValue || ((v) => Number(v).toFixed(2)),
        formatDate: opts.formatDate || ((d) => (d ? String(d).slice(5) : ''))
      };
      this.points = [];
      this.d1 = [];
      this.d2 = [];
      this._stats = null;
      this._plotRect = null;
      this._expandRect = null;
      this._hoverExpand = false;
      this.statusText = '';
      this.statusKey = 'charts.loading';
      this.hoverIdx = null;
      if (this.canvas) this._bindEvents();
      _chartInstances.add(this);
    }

    _computeDerivatives(values) {
      const n = values.length;
      if (n < 2) {
        return { d1: new Array(n).fill(null), d2: new Array(n).fill(null) };
      }
      const ema = (arr, alpha) => {
        const out = new Array(arr.length).fill(null);
        let prev = null;
        for (let i = 0; i < arr.length; i++) {
          const v = arr[i];
          if (!Number.isFinite(v)) continue;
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

    _robustScale(arr) {
      const absVals = [];
      for (let i = 0; i < arr.length; i++) {
        if (Number.isFinite(arr[i])) absVals.push(Math.abs(arr[i]));
      }
      if (!absVals.length) return 0;
      absVals.sort((a, b) => a - b);
      const maxAbs = absVals[absVals.length - 1];
      if (maxAbs === 0) return 0;
      const p95Idx = Math.min(absVals.length - 1, Math.floor((absVals.length - 1) * 0.95));
      const p95 = absVals[p95Idx];
      return maxAbs <= p95 * 1.4 ? maxAbs * 1.1 : Math.max(p95 * 1.25, maxAbs * 0.45);
    }

    _pctRank(arr, val) {
      if (!Number.isFinite(val)) return null;
      let n = 0;
      let below = 0;
      let equal = 0;
      for (let i = 0; i < arr.length; i++) {
        const x = arr[i];
        if (!Number.isFinite(x)) continue;
        n++;
        if (x < val) below++;
        else if (x === val) equal++;
      }
      if (!n) return null;
      if (n === 1) return 50;
      const pct = ((below + 0.5 * Math.max(0, equal - 1)) / (n - 1)) * 100;
      return Math.max(0, Math.min(100, Math.round(pct)));
    }

    _classifyRegime(d1Val, d2Val) {
      if (!Number.isFinite(d1Val)) return { text: _tr('charts.regimeFlat', null, '持平'), tone: 'neu' };
      if (d1Val > 0) {
        return Number.isFinite(d2Val) && d2Val < 0
          ? { text: _tr('charts.regimeSlowing', null, '鈍化↗'), tone: 'up' }
          : { text: _tr('charts.regimeAccelUp', null, '加速↑'), tone: 'up' };
      }
      if (d1Val < 0) {
        return Number.isFinite(d2Val) && d2Val > 0
          ? { text: _tr('charts.regimeConverging', null, '收斂↘'), tone: 'down' }
          : { text: _tr('charts.regimeAccelDown', null, '加速↓'), tone: 'down' };
      }
      return { text: _tr('charts.regimeFlat', null, '持平'), tone: 'neu' };
    }

    _findCrossings(pts, minGapPx) {
      const crossings = [];
      let prev = null;
      let lastX = -Infinity;
      const gap = minGapPx || 3;
      for (let i = 0; i < pts.length; i++) {
        const cur = pts[i];
        if (!Number.isFinite(cur.v) || cur.v === 0) continue;
        if (prev && prev.v * cur.v < 0) {
          const frac = Math.abs(prev.v) / (Math.abs(prev.v) + Math.abs(cur.v));
          const cx = prev.x + frac * (cur.x - prev.x);
          if (cx - lastX >= gap) {
            crossings.push({ x: cx, dir: cur.v > 0 ? 1 : -1 });
            lastX = cx;
          }
        }
        prev = cur;
      }
      return crossings;
    }

    _computeStats() {
      const n = this.points.length;
      if (!n) {
        this._stats = null;
        return;
      }
      let dataMin = Infinity;
      let dataMax = -Infinity;
      let minIdx = 0;
      let maxIdx = 0;
      for (let i = 0; i < n; i++) {
        const v = this.points[i].value;
        if (v < dataMin) {
          dataMin = v;
          minIdx = i;
        }
        if (v > dataMax) {
          dataMax = v;
          maxIdx = i;
        }
      }
      const lastIdx = n - 1;
      const lastVal = this.points[lastIdx].value;
      const valPosPct = dataMax > dataMin ? Math.round(((lastVal - dataMin) / (dataMax - dataMin)) * 100) : 50;

      let latestD1 = null;
      let latestD2 = null;
      for (let i = n - 1; i >= 0; i--) {
        if (latestD1 === null && Number.isFinite(this.d1[i])) latestD1 = this.d1[i];
        if (latestD2 === null && Number.isFinite(this.d2[i])) latestD2 = this.d2[i];
        if (latestD1 !== null && latestD2 !== null) break;
      }

      const d1PctRank = this._pctRank(this.d1, latestD1);
      const d2PctRank = this._pctRank(this.d2, latestD2);
      const regime = this._classifyRegime(latestD1, latestD2);

      this._stats = {
        dataMin,
        dataMax,
        minIdx,
        maxIdx,
        minDate: this.points[minIdx].date,
        maxDate: this.points[maxIdx].date,
        lastIdx,
        lastVal,
        lastDate: this.points[lastIdx].date,
        valPosPct,
        latestD1,
        latestD2,
        d1PctRank,
        d2PctRank,
        regime
      };
    }

    canLogScale() {
      return Boolean(this._stats && this.points.length >= 2 && this._stats.dataMin > 0);
    }

    getSummary() {
      return this._stats ? { ...this._stats } : null;
    }

    setLogScale(enabled) {
      this.opts.logScale = Boolean(enabled);
      this.render();
    }

    setData(points, extraOpts) {
      if (extraOpts) {
        Object.assign(this.opts, extraOpts);
      }
      this.points = Array.isArray(points)
        ? points
            .filter((p) => p && Number.isFinite(Number(p.value)))
            .map((p) => ({
              date: String(p.date || ''),
              value: Number(p.value)
            }))
        : [];
      const deriv = this._computeDerivatives(this.points.map((p) => p.value));
      this.d1 = deriv.d1;
      this.d2 = deriv.d2;
      this._computeStats();
      this.statusText = '';
      this.statusKey = this.points.length ? '' : 'charts.noDataShort';
      this.hoverIdx = null;
      this.render();
    }

    setStatus(text) {
      this.points = [];
      this.d1 = [];
      this.d2 = [];
      this._stats = null;
      this.statusText = text || '';
      this.statusKey = text ? '' : 'charts.noDataShort';
      this.hoverIdx = null;
      this.render();
    }

    _bindEvents() {
      const inRect = (x, y, r) => r && x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;

      this.canvas.addEventListener('mousemove', (e) => {
        if (!this.points.length) return;
        const rect = this.canvas.getBoundingClientRect();
        const pr = this._plotRect || {
          padL: this.opts.expanded ? 10 : 4,
          plotW: Math.max(20, rect.width - (this.opts.expanded ? 78 : 54))
        };
        const x = e.clientX - rect.left;
        const y = e.clientY - rect.top;

        const overExpand = inRect(x, y, this._expandRect);
        const expandChanged = overExpand !== this._hoverExpand;
        this._hoverExpand = overExpand;

        if (overExpand) {
          this.canvas.style.cursor = 'pointer';
        } else if (x >= pr.padL && x <= pr.padL + pr.plotW) {
          this.canvas.style.cursor = 'crosshair';
        } else {
          this.canvas.style.cursor = this.opts.onExpand ? 'pointer' : 'default';
        }

        if (x < pr.padL || x > pr.padL + pr.plotW) {
          if (this.hoverIdx !== null || expandChanged) {
            this.hoverIdx = null;
            this.render();
          }
          return;
        }
        const frac = Math.max(0, Math.min(1, (x - pr.padL) / pr.plotW));
        const idx = this.points.length === 1 ? 0 : Math.round(frac * (this.points.length - 1));
        if (idx !== this.hoverIdx || expandChanged) {
          this.hoverIdx = idx;
          this.render();
        }
      });

      this.canvas.addEventListener('click', () => {
        if (!this.points.length) return;
        if (!this.opts.expanded && this.opts.onExpand) {
          this.opts.onExpand(this.opts.key);
        }
      });

      this.canvas.addEventListener('mouseleave', () => {
        this.canvas.style.cursor = this.opts.onExpand ? 'pointer' : 'default';
        if (this.hoverIdx !== null || this._hoverExpand) {
          this.hoverIdx = null;
          this._hoverExpand = false;
          this.render();
        }
      });
    }

    render() {
      if (!this.canvas || !this.ctx) return;
      const w = this.canvas.clientWidth;
      const h = this.canvas.clientHeight;
      if (w <= 0 || h <= 0) return;

      const dpr = window.devicePixelRatio || 1;
      const targetW = Math.floor(w * dpr);
      const targetH = Math.floor(h * dpr);
      if (this.canvas.width !== targetW || this.canvas.height !== targetH) {
        this.canvas.width = targetW;
        this.canvas.height = targetH;
      }

      const ctx = this.ctx;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const t = getThemeVars();
      const expanded = Boolean(this.opts.expanded);

      ctx.fillStyle = t.canvasBg;
      ctx.fillRect(0, 0, w, h);

      this._expandRect = null;

      if (!this.points.length || !this._stats) {
        ctx.fillStyle = t.textMuted;
        ctx.font = `${expanded ? 12 : 9.5}px ${t.fontMono}`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const emptyTxt = this.statusText || _tr(this.statusKey || 'charts.noDataShort', null, '暫無資料');
        ctx.fillText(emptyTxt, w / 2, h / 2);
        return;
      }

      const st = this._stats;
      const n = this.points.length;

      const padL = expanded ? 10 : 4;
      const padR = expanded ? 68 : 50;
      const padT = expanded ? 18 : 13;
      const padB = expanded ? 20 : 2;
      const paneGap = expanded ? 14 : 4;
      const plotW = Math.max(20, w - padL - padR);
      this._plotRect = { padL, plotW, w, h };

      const showDeriv = this.opts.showDerivatives && n >= 2;
      const show3Band = showDeriv && (expanded ? h >= 140 : h >= 80);

      const availH = Math.max(24, h - padT - padB);
      const innerH = show3Band ? Math.max(36, availH - paneGap * 2) : availH;
      const valTop = padT;
      const valH = show3Band ? Math.round(innerH * 0.46) : availH;
      const d1Top = valTop + valH + paneGap;
      const d1H = show3Band ? Math.round(innerH * (expanded ? 0.27 : 0.28)) : 0;
      const d2Top = d1Top + d1H + paneGap;
      const d2H = show3Band ? Math.max(expanded ? 40 : 20, innerH - valH - d1H) : 0;
      const zeroY1 = d1Top + d1H * 0.5;
      const zeroY2 = d2Top + d2H * 0.5;

      const dataMin = st.dataMin;
      const dataMax = st.dataMax;
      const useLog = Boolean(this.opts.logScale && dataMin > 0);

      let minV = dataMin;
      let maxV = dataMax;
      let yOf;

      if (useLog) {
        const lMin = Math.log10(dataMin);
        const lMax = Math.log10(dataMax);
        const lSpan = lMax - lMin;
        const lPad = lSpan > 0 ? lSpan * 0.06 : 0.08;
        const domMin = lMin - lPad;
        const domMax = lMax + lPad;
        const domRange = domMax - domMin || 1;
        minV = Math.pow(10, domMin);
        maxV = Math.pow(10, domMax);
        yOf = (v) => valTop + ((domMax - Math.log10(Math.max(v, 1e-9))) / domRange) * valH;
      } else {
        if (Array.isArray(this.opts.yDomain) && this.opts.yDomain.length === 2) {
          minV = this.opts.yDomain[0];
          maxV = this.opts.yDomain[1];
        } else {
          if (this.opts.includeRefInDomain && this.opts.refLines && this.opts.refLines.length) {
            this.opts.refLines.forEach((rl) => {
              if (Number.isFinite(rl.value)) {
                minV = Math.min(minV, rl.value);
                maxV = Math.max(maxV, rl.value);
              }
            });
          }
          const span = maxV - minV;
          const pad = span > 0 ? span * 0.06 : Math.max(Math.abs(maxV) * 0.05, 0.5);
          minV -= pad;
          maxV += pad;
          if (this.opts.minFloor !== null) minV = Math.max(this.opts.minFloor, minV);
          if (this.opts.maxCeil !== null) maxV = Math.min(this.opts.maxCeil, maxV);
          if (maxV <= minV) maxV = minV + 1;
        }
        const rangeV = maxV - minV || 1;
        yOf = (v) => valTop + ((maxV - v) / rangeV) * valH;
      }

      const xOf = (i) => (n === 1 ? padL + plotW * 0.5 : padL + (i / (n - 1)) * plotW);
      const strokeCol = t[this.opts.colorKey] || t.accent;
      const d2Col = t.ma3 || '#e066ff';
      const gx = padL + plotW + (expanded ? 4 : 3);
      const gaugeW = expanded ? 4 : 3;

      // Helper to draw subtle backed band tag
      const drawBandTag = (label, x, y, color, fontSize) => {
        ctx.save();
        ctx.font = `700 ${fontSize}px ${t.fontMono}`;
        const tw = ctx.measureText(label).width;
        ctx.fillStyle = _withAlpha(t.canvasBg, 'CC');
        ctx.fillRect(x - 1, y - 0.5, tw + 4, fontSize + 2);
        ctx.fillStyle = color;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'top';
        ctx.fillText(label, x + 1, y);
        ctx.restore();
      };

      // Helper to draw right-axis value badge
      const drawAxisBadge = (text, targetY, topBound, botBound, bgCol, fontSize, badgeH) => {
        ctx.save();
        ctx.font = `700 ${fontSize}px ${t.fontMono}`;
        const tw = ctx.measureText(text).width;
        const maxW = padR - (expanded ? 11 : 8);
        const bw = Math.min(maxW, Math.ceil(tw) + (expanded ? 8 : 5));
        const by = Math.max(topBound, Math.min(botBound - badgeH, Math.round(targetY - badgeH / 2)));
        const bx = w - 1 - bw;
        ctx.fillStyle = bgCol;
        ctx.fillRect(bx, by, bw, badgeH);
        ctx.fillStyle = _contrastInk(bgCol, t.accentContrast);
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';
        ctx.fillText(text, w - (expanded ? 4 : 3), by + badgeH / 2 + 0.5);
        ctx.restore();
        return { y: by, h: badgeH };
      };

      // ======================================================================
      // BAND 1: VALUE SERIES
      // ======================================================================
      const valGridVals = [];
      if (expanded) {
        const steps = 4;
        ctx.save();
        ctx.strokeStyle = t.gridLine;
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 3]);
        for (let k = 0; k <= steps; k++) {
          const frac = k / steps;
          const gy = Math.round(valTop + frac * valH) + 0.5;
          ctx.beginPath();
          ctx.moveTo(padL, gy);
          ctx.lineTo(padL + plotW, gy);
          ctx.stroke();
          let gv;
          if (useLog) {
            const lMax = Math.log10(maxV);
            const lMin = Math.log10(minV);
            gv = Math.pow(10, lMax - frac * (lMax - lMin));
          } else {
            gv = maxV - frac * (maxV - minV);
          }
          valGridVals.push({ y: gy, v: gv });
        }
        ctx.restore();
      } else if (dataMax > dataMin) {
        // Subtle 50% midpoint dashed guide
        const midY = Math.round(yOf((dataMax + dataMin) * 0.5)) + 0.5;
        ctx.save();
        ctx.strokeStyle = t.gridLine;
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, midY);
        ctx.lineTo(padL + plotW, midY);
        ctx.stroke();
        ctx.restore();
      }

      // Reference lines that naturally fall inside [minV, maxV]
      (this.opts.refLines || []).forEach((rl) => {
        if (!Number.isFinite(rl.value)) return;
        if (useLog && rl.value <= 0) return;
        if (rl.value < minV || rl.value > maxV) return;
        const ry = Math.round(yOf(rl.value)) + 0.5;
        ctx.save();
        if (rl.value === 0) {
          ctx.strokeStyle = _withAlpha(t.textSecondary, 'AA');
          ctx.lineWidth = 1;
          ctx.setLineDash([3, 2]);
        } else {
          ctx.strokeStyle = t.gridLine;
          ctx.lineWidth = 1;
          if (rl.dashed !== false) ctx.setLineDash([2, 2]);
        }
        ctx.beginPath();
        ctx.moveTo(padL, ry);
        ctx.lineTo(padL + plotW, ry);
        ctx.stroke();
        ctx.restore();
      });

      const lastIdx = st.lastIdx;
      const lastVal = st.lastVal;
      const endX = xOf(lastIdx);
      const endY = yOf(lastVal);

      // Subtle dashed latest-value reference line
      if (n >= 2) {
        const lastY = Math.round(endY) + 0.5;
        ctx.save();
        ctx.strokeStyle = _withAlpha(strokeCol, '55');
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 2]);
        ctx.beginPath();
        ctx.moveTo(padL, lastY);
        ctx.lineTo(padL + plotW, lastY);
        ctx.stroke();
        ctx.restore();
      }

      // Vertical linear gradient fill + crisp value curve
      const baseY =
        this.opts.zeroFill && !useLog && minV <= 0 && maxV >= 0
          ? yOf(0)
          : valTop + valH;

      if (n >= 2) {
        const topCurveY = Math.min(yOf(dataMax), baseY);
        const botCurveY = Math.max(yOf(dataMin), baseY);
        const grad = ctx.createLinearGradient(0, topCurveY, 0, Math.max(topCurveY + 1, botCurveY));
        grad.addColorStop(0, _withAlpha(strokeCol, '30'));
        grad.addColorStop(1, _withAlpha(strokeCol, '04'));
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.moveTo(xOf(0), baseY);
        for (let i = 0; i < n; i++) ctx.lineTo(xOf(i), yOf(this.points[i].value));
        ctx.lineTo(xOf(lastIdx), baseY);
        ctx.closePath();
        ctx.fill();

        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = expanded ? 2.0 : 1.6;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        for (let i = 0; i < n; i++) {
          const px = xOf(i);
          const py = yOf(this.points[i].value);
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.stroke();
      }

      // Peak & Trough pinpoint dots
      const drawPinDot = (idx, isHigh) => {
        if (idx === lastIdx || n < 3) return;
        const px = xOf(idx);
        const py = yOf(this.points[idx].value);
        const r = expanded ? 3.0 : 2.1;
        ctx.save();
        ctx.fillStyle = t.canvasBg;
        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = expanded ? 1.5 : 1.25;
        ctx.beginPath();
        ctx.arc(px, py, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();

        if (expanded) {
          const tag = `${isHigh ? 'H' : 'L'} ${this.opts.formatValue(this.points[idx].value)} (${this.opts.formatDate(this.points[idx].date)})`;
          ctx.font = `600 9px ${t.fontMono}`;
          const tw = ctx.measureText(tag).width;
          const boxW = tw + 6;
          const boxH = 13;
          let bx = px + 6;
          if (bx + boxW > padL + plotW - 2) bx = px - 6 - boxW;
          bx = Math.max(padL + 2, Math.min(padL + plotW - boxW - 2, bx));
          let by = isHigh ? py - boxH - 3 : py + 4;
          by = Math.max(valTop + 14, Math.min(valTop + valH - boxH - 2, by));
          ctx.fillStyle = _withAlpha(t.headBg, 'D8');
          ctx.fillRect(bx, by, boxW, boxH);
          ctx.strokeStyle = _withAlpha(strokeCol, '66');
          ctx.lineWidth = 0.8;
          ctx.strokeRect(bx + 0.5, by + 0.5, boxW - 1, boxH - 1);
          ctx.fillStyle = t.textPrimary;
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(tag, bx + 3, by + boxH / 2 + 0.5);
        }
        ctx.restore();
      };
      if (dataMax > dataMin) {
        drawPinDot(st.maxIdx, true);
        drawPinDot(st.minIdx, false);
      }

      // Endpoint halo + dot
      ctx.fillStyle = _withAlpha(strokeCol, '33');
      ctx.beginPath();
      ctx.arc(endX, endY, expanded ? 5.5 : 4.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = strokeCol;
      ctx.beginPath();
      ctx.arc(endX, endY, expanded ? 3.0 : 2.3, 0, Math.PI * 2);
      ctx.fill();

      // Band 1 Vertical Range-Position Gauge (位階尺)
      {
        const yTopG = Math.max(valTop + 1, Math.min(valTop + valH - 5, yOf(dataMax)));
        const yBotG = Math.max(yTopG + 4, Math.min(valTop + valH - 1, yOf(dataMin)));
        const yCurG = Math.max(yTopG, Math.min(yBotG, endY));
        ctx.fillStyle = _withAlpha(t.textMuted, '33');
        ctx.fillRect(gx, yTopG, gaugeW, yBotG - yTopG);
        if (yBotG > yCurG) {
          ctx.fillStyle = strokeCol;
          ctx.fillRect(gx, yCurG, gaugeW, Math.max(1, yBotG - yCurG));
        }
        const rTick = Math.round(yCurG) + 0.5;
        ctx.strokeStyle = t.textPrimary;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(gx - 1, rTick);
        ctx.lineTo(gx + gaugeW + 1, rTick);
        ctx.stroke();
      }

      // Band 1 Right-axis labels + Current Value Badge
      const valBadge = drawAxisBadge(
        this.opts.formatValue(lastVal),
        endY,
        valTop,
        valTop + valH,
        strokeCol,
        expanded ? 9.5 : 8,
        expanded ? 14 : 10
      );

      if (expanded) {
        ctx.save();
        ctx.font = `9px ${t.fontMono}`;
        ctx.fillStyle = t.textMuted;
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';
        valGridVals.forEach((gv, idx) => {
          const ly = idx === 0 ? valTop + 5 : idx === valGridVals.length - 1 ? valTop + valH - 5 : gv.y;
          if (ly + 6 >= valBadge.y && ly - 6 <= valBadge.y + valBadge.h) return;
          ctx.fillText(this.opts.formatValue(gv.v), w - 4, ly);
        });
        ctx.restore();
        drawBandTag(useLog ? _tr('charts.valSeriesLog', null, '數值走勢 (對數)') : _tr('charts.valSeries', null, '數值走勢'), padL + 4, valTop + 2, t.textSecondary, 9.5);
      } else {
        ctx.save();
        ctx.font = `8px ${t.fontMono}`;
        ctx.fillStyle = t.textMuted;
        ctx.textAlign = 'right';
        if (valBadge.y - valTop >= 9) {
          ctx.textBaseline = 'top';
          ctx.fillText(this.opts.formatValue(dataMax), w - 2, valTop);
        }
        if (valTop + valH - (valBadge.y + valBadge.h) >= 9) {
          ctx.textBaseline = 'bottom';
          ctx.fillText(this.opts.formatValue(dataMin), w - 2, valTop + valH);
        }
        ctx.restore();
      }

      // ======================================================================
      // BAND 2 (d1) & BAND 3 (d2) — ALWAYS SEPARATED, NEVER OVERLAPPED
      // ======================================================================
      let yD1 = null;
      let yD2 = null;

      if (show3Band) {
        // Horizontal crisp dividers between Band 1/2 and Band 2/3
        const div1Y = Math.round(valTop + valH + paneGap / 2) + 0.5;
        const div2Y = Math.round(d1Top + d1H + paneGap / 2) + 0.5;
        ctx.save();
        ctx.strokeStyle = t.border;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, div1Y);
        ctx.lineTo(w - 2, div1Y);
        ctx.moveTo(padL, div2Y);
        ctx.lineTo(w - 2, div2Y);
        ctx.stroke();
        ctx.restore();

        const buildPts = (arr, yFn) => {
          const out = [];
          for (let i = 0; i < n; i++) {
            const v = arr[i];
            if (Number.isFinite(v)) out.push({ x: xOf(i), y: yFn(v), v, idx: i });
          }
          return out;
        };

        const drawExpandedDerivGrid = (top, bandH) => {
          if (!expanded) return;
          ctx.save();
          ctx.strokeStyle = t.gridLine;
          ctx.lineWidth = 1;
          ctx.setLineDash([2, 3]);
          [0.08, 0.29, 0.71, 0.92].forEach((f) => {
            const gy = Math.round(top + bandH * f) + 0.5;
            ctx.beginPath();
            ctx.moveTo(padL, gy);
            ctx.lineTo(padL + plotW, gy);
            ctx.stroke();
          });
          ctx.restore();
        };

        // ------------------------------------------------------------------
        // BAND 2: d1 (1st Derivative — MACD Histogram + Envelope + Turning Dots)
        // ------------------------------------------------------------------
        drawExpandedDerivGrid(d1Top, d1H);

        const d1Limit = this._robustScale(this.d1);
        const halfH1 = d1H * (expanded ? 0.42 : 0.44);
        const clampD1 = (py) => Math.max(d1Top + 1, Math.min(d1Top + d1H - 1, py));
        yD1 = d1Limit > 0 ? (v) => clampD1(zeroY1 - (v / d1Limit) * halfH1) : () => zeroY1;
        const pts1 = buildPts(this.d1, yD1);

        // MACD-style zero-anchored histogram bars (strengthening vs fading)
        const stepX = n > 1 ? plotW / (n - 1) : plotW;
        const barW = Math.max(1, Math.min(expanded ? 6 : 3.5, stepX * 0.72));
        let prevAbs1 = null;
        for (let k = 0; k < pts1.length; k++) {
          const pt = pts1[k];
          const absV = Math.abs(pt.v);
          const strengthening = prevAbs1 === null || absV >= prevAbs1;
          prevAbs1 = absV;
          const baseCol = pt.v >= 0 ? t.up : t.down;
          ctx.fillStyle = _withAlpha(baseCol, strengthening ? 'CC' : '55');
          const topY = Math.min(zeroY1, pt.y);
          const bh = Math.max(pt.v === 0 ? 0 : 1, Math.abs(pt.y - zeroY1));
          ctx.fillRect(pt.x - barW * 0.5, topY, barW, bh);
        }

        // Subtle 1px envelope line clipped above / below zeroY1
        if (pts1.length >= 2) {
          const drawClippedLine = (clipY, clipH, col) => {
            if (clipH <= 0) return;
            ctx.save();
            ctx.beginPath();
            ctx.rect(padL, clipY, plotW, clipH);
            ctx.clip();
            ctx.strokeStyle = col;
            ctx.lineWidth = expanded ? 1.2 : 1.0;
            ctx.beginPath();
            for (let k = 0; k < pts1.length; k++) {
              if (k === 0) ctx.moveTo(pts1[k].x, pts1[k].y);
              else ctx.lineTo(pts1[k].x, pts1[k].y);
            }
            ctx.stroke();
            ctx.restore();
          };
          drawClippedLine(d1Top, zeroY1 - d1Top, _withAlpha(t.up, 'DD'));
          drawClippedLine(zeroY1, d1Top + d1H - zeroY1, _withAlpha(t.down, 'DD'));
        }

        // Unmistakable 0 baseline AFTER bars
        const rZero1 = Math.round(zeroY1) + 0.5;
        ctx.save();
        ctx.strokeStyle = _withAlpha(t.textPrimary, '99');
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, rZero1);
        ctx.lineTo(padL + plotW, rZero1);
        ctx.stroke();
        ctx.restore();

        // Turning-point markers (轉折) at d1 zero-crossings
        const d1Crossings = this._findCrossings(pts1, expanded ? 5 : 3.5);
        const turnR = expanded ? 3.2 : 2.2;
        d1Crossings.forEach((c) => {
          ctx.save();
          ctx.fillStyle = c.dir > 0 ? t.up : t.down;
          ctx.strokeStyle = t.canvasBg;
          ctx.lineWidth = expanded ? 1.1 : 0.8;
          ctx.beginPath();
          ctx.arc(c.x, rZero1, turnR, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          ctx.restore();
        });

        // Left band micro-tag
        if (expanded) {
          drawBandTag(_tr('charts.d1Tag', null, 'd1 一階導數 · 斜率動能'), padL + 4, d1Top + 2, t.textSecondary, 9.5);
        } else {
          drawBandTag('d1', padL + 2, d1Top + 1, t.textSecondary, 7.5);
        }

        // Right-edge Bipolar 位階尺 + 0 + Pxx / numeric axis
        {
          const trTop = d1Top + 2;
          const trBot = d1Top + d1H - 2;
          ctx.fillStyle = _withAlpha(t.textMuted, '33');
          ctx.fillRect(gx, trTop, gaugeW, Math.max(2, trBot - trTop));
          if (st.latestD1 !== null) {
            const curY1 = Math.max(trTop, Math.min(trBot, yD1(st.latestD1)));
            const col1 = st.latestD1 >= 0 ? t.up : t.down;
            ctx.fillStyle = col1;
            const fy = Math.min(zeroY1, curY1);
            const fh = Math.max(1.5, Math.abs(curY1 - zeroY1));
            ctx.fillRect(gx, fy, gaugeW, fh);
          }
          ctx.strokeStyle = t.textPrimary;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(gx - 1, rZero1);
          ctx.lineTo(gx + gaugeW + 1, rZero1);
          ctx.stroke();

          if (expanded) {
            let b1 = null;
            if (st.latestD1 !== null) {
              b1 = drawAxisBadge(
                _formatDeriv(st.latestD1),
                yD1(st.latestD1),
                d1Top,
                d1Top + d1H,
                st.latestD1 >= 0 ? t.up : t.down,
                9,
                13
              );
            }
            ctx.save();
            ctx.textAlign = 'right';
            ctx.textBaseline = 'middle';
            const ticks1 = [
              { y: d1Top + 6, text: d1Limit > 0 ? _formatDeriv(d1Limit) : '+', bold: false },
              { y: zeroY1, text: '0', bold: true },
              { y: d1Top + d1H - 6, text: d1Limit > 0 ? _formatDeriv(-d1Limit) : '-', bold: false }
            ];
            ticks1.forEach((tk) => {
              if (b1 && tk.y + 6 >= b1.y && tk.y - 6 <= b1.y + b1.h) return;
              ctx.font = `${tk.bold ? '700 ' : ''}9px ${t.fontMono}`;
              ctx.fillStyle = tk.bold ? t.textPrimary : t.textMuted;
              ctx.fillText(tk.text, w - 4, tk.y);
            });
            ctx.restore();
          } else {
            ctx.save();
            ctx.font = `700 8px ${t.fontMono}`;
            ctx.fillStyle = t.textPrimary;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText('0', gx + 6, zeroY1 + 0.5);
            if (st.d1PctRank !== null) {
              ctx.font = `8px ${t.fontMono}`;
              ctx.fillStyle = st.latestD1 >= 0 ? t.up : t.down;
              ctx.textAlign = 'right';
              ctx.fillText(`P${st.d1PctRank}`, w - 2, zeroY1 + 0.5);
            }
            ctx.restore();
          }
        }

        // ------------------------------------------------------------------
        // BAND 3: d2 (2nd Derivative — Signed Split-Area + Magenta Line + Diamonds)
        // ------------------------------------------------------------------
        drawExpandedDerivGrid(d2Top, d2H);

        const d2Limit = this._robustScale(this.d2);
        const halfH2 = d2H * (expanded ? 0.42 : 0.44);
        const clampD2 = (py) => Math.max(d2Top + 1, Math.min(d2Top + d2H - 1, py));
        yD2 = d2Limit > 0 ? (v) => clampD2(zeroY2 - (v / d2Limit) * halfH2) : () => zeroY2;
        const pts2 = buildPts(this.d2, yD2);

        if (pts2.length >= 2) {
          const drawAreaHalf = (clipY, clipH, fillCol) => {
            if (clipH <= 0) return;
            ctx.save();
            ctx.beginPath();
            ctx.rect(padL, clipY, plotW, clipH);
            ctx.clip();
            ctx.fillStyle = fillCol;
            ctx.beginPath();
            ctx.moveTo(pts2[0].x, zeroY2);
            for (let k = 0; k < pts2.length; k++) ctx.lineTo(pts2[k].x, pts2[k].y);
            ctx.lineTo(pts2[pts2.length - 1].x, zeroY2);
            ctx.closePath();
            ctx.fill();
            ctx.restore();
          };
          drawAreaHalf(d2Top, zeroY2 - d2Top, _withAlpha(t.up, '34'));
          drawAreaHalf(zeroY2, d2Top + d2H - zeroY2, _withAlpha(t.down, '34'));

          ctx.save();
          ctx.strokeStyle = d2Col;
          ctx.lineWidth = expanded ? 1.7 : 1.3;
          ctx.lineJoin = 'round';
          ctx.beginPath();
          for (let k = 0; k < pts2.length; k++) {
            if (k === 0) ctx.moveTo(pts2[k].x, pts2[k].y);
            else ctx.lineTo(pts2[k].x, pts2[k].y);
          }
          ctx.stroke();
          ctx.restore();
        }

        // Unmistakable 0 baseline AFTER fill/curve
        const rZero2 = Math.round(zeroY2) + 0.5;
        ctx.save();
        ctx.strokeStyle = _withAlpha(t.textPrimary, '99');
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, rZero2);
        ctx.lineTo(padL + plotW, rZero2);
        ctx.stroke();
        ctx.restore();

        // Inflection-point rotated diamonds (拐點) at d2 zero-crossings
        const d2Crossings = this._findCrossings(pts2, expanded ? 5 : 3.5);
        const diaR = expanded ? 3.4 : 2.3;
        d2Crossings.forEach((c) => {
          ctx.save();
          ctx.fillStyle = d2Col;
          ctx.strokeStyle = t.canvasBg;
          ctx.lineWidth = expanded ? 1.1 : 0.8;
          ctx.beginPath();
          ctx.moveTo(c.x, rZero2 - diaR);
          ctx.lineTo(c.x + diaR, rZero2);
          ctx.lineTo(c.x, rZero2 + diaR);
          ctx.lineTo(c.x - diaR, rZero2);
          ctx.closePath();
          ctx.fill();
          ctx.stroke();
          ctx.restore();
        });

        // Latest d2 endpoint dot
        if (pts2.length >= 1) {
          const lastPt2 = pts2[pts2.length - 1];
          ctx.fillStyle = d2Col;
          ctx.beginPath();
          ctx.arc(lastPt2.x, lastPt2.y, expanded ? 2.8 : 2.1, 0, Math.PI * 2);
          ctx.fill();
        }

        // Left band micro-tag
        if (expanded) {
          drawBandTag(_tr('charts.d2Tag', null, 'd2 二階導數 · 加速度拐點'), padL + 4, d2Top + 2, d2Col, 9.5);
        } else {
          drawBandTag('d2', padL + 2, d2Top + 1, d2Col, 7.5);
        }

        // Right-edge Bipolar 位階尺 + 0 + Pxx / numeric axis
        {
          const trTop = d2Top + 2;
          const trBot = d2Top + d2H - 2;
          ctx.fillStyle = _withAlpha(t.textMuted, '33');
          ctx.fillRect(gx, trTop, gaugeW, Math.max(2, trBot - trTop));
          if (st.latestD2 !== null) {
            const curY2 = Math.max(trTop, Math.min(trBot, yD2(st.latestD2)));
            ctx.fillStyle = d2Col;
            const fy = Math.min(zeroY2, curY2);
            const fh = Math.max(1.5, Math.abs(curY2 - zeroY2));
            ctx.fillRect(gx, fy, gaugeW, fh);
          }
          ctx.strokeStyle = t.textPrimary;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(gx - 1, rZero2);
          ctx.lineTo(gx + gaugeW + 1, rZero2);
          ctx.stroke();

          if (expanded) {
            let b2 = null;
            if (st.latestD2 !== null) {
              b2 = drawAxisBadge(
                _formatDeriv(st.latestD2),
                yD2(st.latestD2),
                d2Top,
                d2Top + d2H,
                d2Col,
                9,
                13
              );
            }
            ctx.save();
            ctx.textAlign = 'right';
            ctx.textBaseline = 'middle';
            const ticks2 = [
              { y: d2Top + 6, text: d2Limit > 0 ? _formatDeriv(d2Limit) : '+', bold: false },
              { y: zeroY2, text: '0', bold: true },
              { y: d2Top + d2H - 6, text: d2Limit > 0 ? _formatDeriv(-d2Limit) : '-', bold: false }
            ];
            ticks2.forEach((tk) => {
              if (b2 && tk.y + 6 >= b2.y && tk.y - 6 <= b2.y + b2.h) return;
              ctx.font = `${tk.bold ? '700 ' : ''}9px ${t.fontMono}`;
              ctx.fillStyle = tk.bold ? t.textPrimary : t.textMuted;
              ctx.fillText(tk.text, w - 4, tk.y);
            });
            ctx.restore();
          } else {
            ctx.save();
            ctx.font = `700 8px ${t.fontMono}`;
            ctx.fillStyle = t.textPrimary;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText('0', gx + 6, zeroY2 + 0.5);
            if (st.d2PctRank !== null) {
              ctx.font = `8px ${t.fontMono}`;
              ctx.fillStyle = d2Col;
              ctx.textAlign = 'right';
              ctx.fillText(`P${st.d2PctRank}`, w - 2, zeroY2 + 0.5);
            }
            ctx.restore();
          }
        }
      }

      // ======================================================================
      // EXPANDED BOTTOM X-AXIS DATE LABELS (6 evenly spaced)
      // ======================================================================
      if (expanded && n >= 2) {
        const bottomLineY = Math.round(h - padB + 2) + 0.5;
        ctx.save();
        ctx.strokeStyle = t.border;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, bottomLineY);
        ctx.lineTo(padL + plotW, bottomLineY);
        ctx.stroke();

        ctx.font = `9.5px ${t.fontMono}`;
        ctx.fillStyle = t.textMuted;
        ctx.textBaseline = 'bottom';
        const tickCount = Math.min(6, n);
        for (let k = 0; k < tickCount; k++) {
          const idx = tickCount === 1 ? 0 : Math.round((k / (tickCount - 1)) * (n - 1));
          const tx = xOf(idx);
          ctx.textAlign = k === 0 ? 'left' : k === tickCount - 1 ? 'right' : 'center';
          ctx.fillText(this.points[idx].date || this.opts.formatDate(this.points[idx].date), tx, h - 4);
        }
        ctx.restore();
      }

      // ======================================================================
      // TOP HUD & SYNCHRONIZED 3-BAND HOVER
      // ======================================================================
      if (this.hoverIdx !== null && this.points[this.hoverIdx]) {
        const idx = this.hoverIdx;
        const hp = this.points[idx];
        const hx = xOf(idx);
        const hy = yOf(hp.value);

        // Synchronized vertical dashed crosshair spanning ALL 3 bands
        ctx.save();
        ctx.strokeStyle = t.crosshair;
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 2]);
        ctx.beginPath();
        ctx.moveTo(Math.round(hx) + 0.5, valTop);
        ctx.lineTo(Math.round(hx) + 0.5, show3Band ? d2Top + d2H : valTop + valH);
        ctx.stroke();
        ctx.restore();

        // Circular focus rings on Value, d1, d2
        const drawFocusRing = (cx, cy, r, col) => {
          ctx.save();
          ctx.fillStyle = t.canvasBg;
          ctx.strokeStyle = col;
          ctx.lineWidth = expanded ? 1.8 : 1.4;
          ctx.beginPath();
          ctx.arc(cx, cy, r, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          ctx.restore();
        };

        drawFocusRing(hx, hy, expanded ? 4.0 : 3.0, strokeCol);
        if (show3Band) {
          if (yD1 && Number.isFinite(this.d1[idx])) {
            const v1 = this.d1[idx];
            drawFocusRing(hx, yD1(v1), expanded ? 3.5 : 2.4, v1 >= 0 ? t.up : t.down);
          }
          if (yD2 && Number.isFinite(this.d2[idx])) {
            drawFocusRing(hx, yD2(this.d2[idx]), expanded ? 3.5 : 2.4, d2Col);
          }
        }

        // Top HUD hover pill
        ctx.save();
        ctx.font = `${expanded ? 10.5 : 8.5}px ${t.fontMono}`;
        ctx.textBaseline = 'top';
        const segs = [
          {
            text: expanded
              ? `${hp.date}  ${_tr('charts.hudValue', null, '數值')}:${this.opts.formatValue(hp.value)}`
              : `${this.opts.formatDate(hp.date)} ${this.opts.formatValue(hp.value)}`,
            color: t.textPrimary
          }
        ];
        if (showDeriv) {
          const v1 = this.d1[idx];
          const v2 = this.d2[idx];
          const pr1 = expanded && Number.isFinite(v1) ? ` (P${this._pctRank(this.d1, v1)})` : '';
          const pr2 = expanded && Number.isFinite(v2) ? ` (P${this._pctRank(this.d2, v2)})` : '';
          segs.push({
            text: `${expanded ? '  ' : ' '}d1:${_formatDeriv(v1)}${pr1}`,
            color: Number.isFinite(v1) ? (v1 >= 0 ? t.up : t.down) : t.textMuted
          });
          segs.push({
            text: `${expanded ? '  ' : ' '}d2:${_formatDeriv(v2)}${pr2}`,
            color: d2Col
          });
        }
        const totalW = segs.reduce((acc, s) => acc + ctx.measureText(s.text).width, 0);
        const maxPillW = w - padL - 2;
        const pillW = Math.min(maxPillW, totalW + 8);
        const pillH = expanded ? 15 : 11;
        ctx.fillStyle = _withAlpha(t.headBg, 'EE');
        ctx.fillRect(padL, 1, pillW, pillH);
        ctx.beginPath();
        ctx.rect(padL, 0, pillW, pillH + 2);
        ctx.clip();
        ctx.textAlign = 'left';
        let curX = padL + 4;
        segs.forEach((s) => {
          ctx.fillStyle = s.color;
          ctx.fillText(s.text, curX, expanded ? 3 : 2);
          curX += ctx.measureText(s.text).width;
        });
        ctx.restore();
      } else if (expanded) {
        // Expanded default top HUD
        ctx.save();
        ctx.font = `10px ${t.fontMono}`;
        ctx.textBaseline = 'top';
        const spanTxt = `${this.points[0].date} — ${this.points[lastIdx].date}`;
        ctx.fillStyle = t.textMuted;
        ctx.textAlign = 'left';
        ctx.fillText(spanTxt, padL, 3);
        const spanW = ctx.measureText(spanTxt).width;
        ctx.fillStyle = t.textSecondary;
        ctx.fillText(`  ${_tr('charts.rangePosPct', { pct: st.valPosPct }, `區間位階 ${st.valPosPct}%`)}`, padL + spanW, 3);

        // Right legend cues
        ctx.textAlign = 'right';
        let rx = padL + plotW;
        const legends = [
          { text: _tr('charts.legendZeroAxis', null, '── 0軸'), color: t.textPrimary },
          { text: _tr('charts.legendD2Inflect', null, '◆ d2拐點'), color: d2Col },
          { text: _tr('charts.legendD1Turn', null, '● d1轉折'), color: t.up }
        ];
        legends.forEach((lg) => {
          ctx.fillStyle = lg.color;
          ctx.fillText(lg.text, rx, 3);
          rx -= ctx.measureText(lg.text).width + 12;
        });
        ctx.restore();
      } else {
        // Inline default top HUD
        ctx.save();
        ctx.font = `8.5px ${t.fontMono}`;
        ctx.textBaseline = 'top';

        // Clickable subtle expand icon (11x11px at w - 13, 1)
        const ex = w - 13;
        const ey = 1;
        const es = 11;
        this._expandRect = { x: ex - 2, y: 0, w: es + 4, h: 13 };
        ctx.strokeStyle = this._hoverExpand ? t.textPrimary : t.textMuted;
        ctx.lineWidth = 1;
        // Top-right expand corner
        ctx.beginPath();
        ctx.moveTo(ex + 6, ey + 2);
        ctx.lineTo(ex + 9, ey + 2);
        ctx.lineTo(ex + 9, ey + 5);
        ctx.moveTo(ex + 9, ey + 2);
        ctx.lineTo(ex + 6, ey + 5);
        // Bottom-left expand corner
        ctx.moveTo(ex + 5, ey + 9);
        ctx.lineTo(ex + 2, ey + 9);
        ctx.lineTo(ex + 2, ey + 6);
        ctx.moveTo(ex + 2, ey + 9);
        ctx.lineTo(ex + 5, ey + 6);
        ctx.stroke();

        // Regime badge to the left of expand icon
        let rightLimitX = ex - 4;
        if (showDeriv && st.latestD1 !== null) {
          const rg = st.regime;
          const rgCol = rg.tone === 'up' ? t.up : rg.tone === 'down' ? t.down : t.textMuted;
          ctx.fillStyle = rgCol;
          ctx.textAlign = 'right';
          ctx.fillText(rg.text, ex - 3, 2);
          rightLimitX = ex - 6 - ctx.measureText(rg.text).width;
        }

        // Left date span + range position %
        const dateTxt = `${this.opts.formatDate(this.points[0].date)}–${this.opts.formatDate(this.points[lastIdx].date)}`;
        const posTxt = ` ${_tr('charts.rangePosShort', { pct: st.valPosPct }, `區間${st.valPosPct}%`)}`;
        ctx.beginPath();
        ctx.rect(padL, 0, Math.max(0, rightLimitX - padL), 13);
        ctx.clip();
        ctx.textAlign = 'left';
        ctx.fillStyle = t.textMuted;
        ctx.fillText(dateTxt, padL + 1, 2);
        const dateW = ctx.measureText(dateTxt).width;
        ctx.fillStyle = t.textSecondary;
        ctx.fillText(posTxt, padL + 1 + dateW, 2);
        ctx.restore();
      }
    }
  }

  if (global.QuantI18n && typeof global.QuantI18n.onChange === 'function') {
    global.QuantI18n.onChange(function () {
      refreshLocale();
    });
  }

  global.QuantCharts = {
    TVCandlestickChart,
    MonteCarloChart,
    MacroLineChart,
    renderSpreadSparkline,
    renderMiniWeeklySparkline,
    refreshLocale
  };
})(window);
