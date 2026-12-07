(function () {
  'use strict';

  var STORAGE_KEY = 'mt_docs_autotranslate_lang';
  var GT_SCRIPT_ID = 'mt-google-translate-script';
  var GT_ELEM_ID = 'mt_google_translate_element';
  var BAR_ID = 'mt-translate-bar';
  var gtLoading = false;
  var gtReady = false;
  var pendingLang = null;

  function markNoTranslate() {
    var selectors = [
      'code',
      'pre',
      '.arithmatex',
      '.mermaid',
      '.md-header__topic',
      '.md-tabs',
      '.mt-no-translate',
      '#' + BAR_ID
    ];
    selectors.forEach(function (sel) {
      document.querySelectorAll(sel).forEach(function (el) {
        if (!el.classList.contains('notranslate')) {
          el.classList.add('notranslate');
        }
        el.setAttribute('translate', 'no');
      });
    });
  }

  function clearGoogTransCookies() {
    var past = 'Thu, 01 Jan 1970 00:00:00 GMT';
    document.cookie = 'googtrans=; expires=' + past + '; path=/';
    if (window.location.hostname) {
      document.cookie =
        'googtrans=; expires=' + past + '; path=/; domain=.' + window.location.hostname;
    }
  }

  function setGoogTransCookie(targetLang) {
    var val = '/auto/' + targetLang;
    document.cookie = 'googtrans=' + val + '; path=/';
    if (window.location.hostname) {
      document.cookie = 'googtrans=' + val + '; path=/; domain=.' + window.location.hostname;
    }
  }

  function isEnglishRoute() {
    return /\/en(\/|$)/.test(window.location.pathname);
  }

  function getDocRootPrefix() {
    var metaRoot = document.querySelector('meta[name="mt-docs-root"]');
    if (metaRoot && metaRoot.content) return metaRoot.content;
    // Detect site base relative to /en/ or subpages
    var path = window.location.pathname;
    if (path.indexOf('/zh-tw/') !== -1) {
      var parts = path.split('/zh-tw/');
      return parts[0] + '/zh-tw/' + (parts[1].split('/')[0] || 'latest') + '/';
    }
    if (isEnglishRoute()) {
      return path.replace(/en\/.*$/, '');
    }
    return './';
  }

  function applyGoogleLang(lang) {
    var select = document.querySelector('.goog-te-combo');
    if (!select) return false;
    select.value = lang;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  }

  function ensureGoogleTranslate(onReady) {
    if (gtReady && document.querySelector('.goog-te-combo')) {
      onReady();
      return;
    }
    if (!document.getElementById(GT_ELEM_ID)) {
      var holder = document.createElement('div');
      holder.id = GT_ELEM_ID;
      holder.className = 'notranslate';
      holder.style.display = 'none';
      document.body.appendChild(holder);
    }
    if (gtLoading) return;
    gtLoading = true;

    window.mtGoogleTranslateInit = function () {
      if (window.google && window.google.translate && window.google.translate.TranslateElement) {
        new window.google.translate.TranslateElement(
          {
            pageLanguage: isEnglishRoute() ? 'en' : 'zh-TW',
            includedLanguages: 'en,ja,zh-CN,zh-TW,ko',
            autoDisplay: false
          },
          GT_ELEM_ID
        );
        gtReady = true;
        gtLoading = false;
        setTimeout(function () {
          if (pendingLang) {
            applyGoogleLang(pendingLang);
            pendingLang = null;
          } else if (onReady) {
            onReady();
          }
        }, 350);
      }
    };

    if (!document.getElementById(GT_SCRIPT_ID)) {
      var script = document.createElement('script');
      script.id = GT_SCRIPT_ID;
      script.async = true;
      script.src =
        'https://translate.google.com/translate_a/element.js?cb=mtGoogleTranslateInit';
      script.onerror = function () {
        gtLoading = false;
        var status = document.getElementById('mt-tr-status');
        if (status) {
          status.textContent = 'Auto-translate blocked by network/adblocker';
          status.hidden = false;
        }
      };
      document.head.appendChild(script);
    }
  }

  function triggerAutoTranslate(lang) {
    markNoTranslate();
    var status = document.getElementById('mt-tr-status');
    if (status) status.hidden = true;

    if (!lang) {
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch (_) {}
      clearGoogTransCookies();
      window.location.reload();
      return;
    }

    try {
      localStorage.setItem(STORAGE_KEY, lang);
    } catch (_) {}
    setGoogTransCookie(lang);
    pendingLang = lang;

    if (applyGoogleLang(lang)) {
      pendingLang = null;
      updateActiveStates(lang);
      return;
    }

    ensureGoogleTranslate(function () {
      if (pendingLang) {
        applyGoogleLang(pendingLang);
        pendingLang = null;
      }
      updateActiveStates(lang);
    });
  }

  function updateActiveStates(activeLang) {
    var btns = document.querySelectorAll('#' + BAR_ID + ' [data-mt-lang]');
    btns.forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-mt-lang') === activeLang);
    });
    var sel = document.getElementById('mt-tr-select');
    if (sel && activeLang) sel.value = activeLang;
  }

  function buildBar() {
    var existing = document.getElementById(BAR_ID);
    if (existing) existing.remove();

    var mainInner = document.querySelector('.md-content__inner');
    if (!mainInner) return;

    var inEn = isEnglishRoute();
    var rootPrefix = getDocRootPrefix();
    var savedLang = '';
    try {
      savedLang = localStorage.getItem(STORAGE_KEY) || '';
    } catch (_) {}

    var bar = document.createElement('div');
    bar.id = BAR_ID;
    bar.className = 'mt-translate-bar notranslate';
    bar.setAttribute('translate', 'no');
    bar.setAttribute('role', 'region');
    bar.setAttribute('aria-label', 'Documentation language and auto-translate bar');

    var left = document.createElement('div');
    left.className = 'mt-tr-group';

    var tag = document.createElement('span');
    tag.className = 'mt-tr-tag';
    tag.textContent = 'TERMINAL LANG';
    left.appendChild(tag);

    var zhLink = document.createElement('a');
    zhLink.className = 'mt-tr-btn' + (!inEn && !savedLang ? ' is-active' : '');
    zhLink.href = rootPrefix;
    zhLink.textContent = '繁中 (原文)';
    zhLink.addEventListener('click', function () {
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch (_) {}
      clearGoogTransCookies();
    });
    left.appendChild(zhLink);

    var enLink = document.createElement('a');
    enLink.className = 'mt-tr-btn' + (inEn && !savedLang ? ' is-active' : '');
    enLink.href = rootPrefix + 'en/';
    enLink.textContent = 'English (Native)';
    enLink.addEventListener('click', function () {
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch (_) {}
      clearGoogTransCookies();
    });
    left.appendChild(enLink);

    var right = document.createElement('div');
    right.className = 'mt-tr-group';

    var autoLabel = document.createElement('span');
    autoLabel.className = 'mt-tr-label';
    autoLabel.textContent = 'Auto Translate:';
    right.appendChild(autoLabel);

    var quickLangs = [
      { code: 'en', label: 'EN' },
      { code: 'ja', label: '日本語' },
      { code: 'zh-CN', label: '简中' }
    ];
    quickLangs.forEach(function (item) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mt-tr-btn' + (savedLang === item.code ? ' is-active' : '');
      btn.setAttribute('data-mt-lang', item.code);
      btn.textContent = item.label;
      btn.addEventListener('click', function () {
        triggerAutoTranslate(item.code);
      });
      right.appendChild(btn);
    });

    var select = document.createElement('select');
    select.id = 'mt-tr-select';
    select.className = 'mt-tr-select';
    select.setAttribute('aria-label', 'Select auto-translate language');
    [
      { value: '', label: 'More / Reset…' },
      { value: 'en', label: 'English (Auto)' },
      { value: 'ja', label: '日本語 (Auto)' },
      { value: 'zh-CN', label: '简体中文 (Auto)' },
      { value: 'ko', label: '한국어 (Auto)' },
      { value: 'zh-TW', label: '繁體中文 (Auto)' }
    ].forEach(function (opt) {
      var o = document.createElement('option');
      o.value = opt.value;
      o.textContent = opt.label;
      select.appendChild(o);
    });
    if (savedLang) select.value = savedLang;
    select.addEventListener('change', function () {
      triggerAutoTranslate(select.value);
    });
    right.appendChild(select);

    if (savedLang) {
      var resetBtn = document.createElement('button');
      resetBtn.type = 'button';
      resetBtn.className = 'mt-tr-btn mt-tr-reset';
      resetBtn.textContent = 'Reset';
      resetBtn.addEventListener('click', function () {
        triggerAutoTranslate('');
      });
      right.appendChild(resetBtn);
    }

    var status = document.createElement('span');
    status.id = 'mt-tr-status';
    status.className = 'mt-tr-status';
    status.hidden = true;
    right.appendChild(status);

    bar.appendChild(left);
    bar.appendChild(right);
    mainInner.insertBefore(bar, mainInner.firstChild);

    markNoTranslate();
    if (savedLang) {
      ensureGoogleTranslate(function () {
        applyGoogleLang(savedLang);
      });
    }
  }

  function boot() {
    buildBar();
    if (window.document$ && typeof window.document$.subscribe === 'function') {
      window.document$.subscribe(function () {
        buildBar();
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
