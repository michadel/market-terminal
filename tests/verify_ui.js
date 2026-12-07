const fs = require('fs');
const html = fs.readFileSync('site/public/index.html', 'utf8');
const css = fs.readFileSync('site/public/styles.css', 'utf8');

if (!html.includes('btnWatchlistNews') || !html.includes('watchlistNewsDrawer') || !html.includes('watchlist-news.js')) {
  console.error('HTML missing required elements');
  process.exit(1);
}

if (!css.includes('.wn-drawer') || !css.includes('clamp(460px, 38vw, 580px)')) {
  console.error('CSS missing .wn-drawer or clamp');
  process.exit(1);
}

const wnCss = css.slice(css.indexOf('.wn-drawer'));
const regex = /var\(--(?:up|down)\b/;
if (regex.test(wnCss)) {
  console.error('CSS uses --up/--down in .wn-* rules');
  process.exit(2);
}

console.log('UI wiring & polarity-safe CSS verified');