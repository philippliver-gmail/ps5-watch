// Runs inside the product page. It only collects raw signals; every decision is made in detect.py.
(cfg) => {
  const norm = (s) => (s || '').replace(/[ \t\r ]+/g, ' ').replace(/ *\n[\n ]*/g, '\n').trim();
  const buyRe = new RegExp(cfg.buy_regex, 'i');
  const disabledRe = new RegExp(cfg.disabled_class_regex, 'i');
  const excludeTokens = new Set(cfg.exclude_segments || []);
  const HIDE = 'data-ps5w-hidden';

  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    if (typeof el.checkVisibility === 'function' &&
        !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const visibleLoose = (el) => (typeof el.checkVisibility === 'function'
    ? el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : true);
  const classStr = (n) => (typeof n.className === 'string' ? n.className : (n.getAttribute && n.getAttribute('class')) || '');

  // Is this element itself a container we never trust (recommendations, reviews, site chrome)?
  const ownExclusion = (n) => {
    const tag = n.tagName.toLowerCase();
    const role = (n.getAttribute('role') || '').toLowerCase();
    if (tag === 'footer' || tag === 'nav' || tag === 'dialog') return tag;
    if (role === 'navigation' || role === 'contentinfo' || role === 'banner') return `role=${role}`;
    if (tag === 'header' && !(n.parentElement && n.parentElement.closest('main,article,[role=main]'))) return 'site header';
    const desc = [n.id, classStr(n), n.getAttribute('data-testid'), n.getAttribute('data-component')].filter(Boolean).join(' ');
    if (!desc) return null;
    for (const tok of desc.replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase().split(/[^a-z0-9]+/)) {
      if (excludeTokens.has(tok)) return `${tok} (${desc.slice(0, 60)})`;
    }
    return null;
  };
  const exclusionOf = (el) => {
    for (let n = el; n && n.nodeType === 1 && n !== document.body; n = n.parentElement) {
      const why = ownExclusion(n);
      if (why) return why;
    }
    return null;
  };
  const ancestors = (el) => { const a = []; for (let n = el; n; n = n.parentElement) a.push(n); return a; };
  const num = (v) => { const x = parseFloat(String(v ?? '').replace(/[^0-9.]/g, '')); return Number.isFinite(x) && x > 0 ? x : null; };
  const asArr = (x) => (Array.isArray(x) ? x : x == null ? [] : [x]);

  // ---- Title -------------------------------------------------------------
  const titleEl = (cfg.title_selector && document.querySelector(cfg.title_selector)) ||
    [...document.querySelectorAll('h1')].find(visible) || null;
  const metaVal = (sel) => {
    const m = document.querySelector(sel);
    return m ? (m.getAttribute('content') || m.getAttribute('href') || m.textContent || '').trim() : null;
  };
  const title = {
    h1: titleEl ? norm(titleEl.innerText || titleEl.textContent).slice(0, 300) : null,
    og: metaVal('meta[property="og:title"]'),
    doc: norm(document.title).slice(0, 300),
  };

  // ---- Structured data (JSON-LD + meta) -----------------------------------
  const ldNames = [];
  const availability = [];
  const structuredPrices = [];
  const walk = (o, depth = 0) => {
    if (!o || typeof o !== 'object' || depth > 8) return;
    if (Array.isArray(o)) { o.forEach((x) => walk(x, depth + 1)); return; }
    if (o['@graph']) walk(o['@graph'], depth + 1);
    const types = asArr(o['@type']).map(String);
    if (types.some((t) => /product/i.test(t))) {
      if (o.name) ldNames.push(String(o.name).slice(0, 200));
      const offers = [];
      for (const off of asArr(o.offers)) { offers.push(off); for (const sub of asArr(off && off.offers)) offers.push(sub); }
      for (const off of offers) {
        if (!off || typeof off !== 'object') continue;
        if (off.availability) availability.push(String(off.availability).slice(0, 80));
        for (const k of ['price', 'lowPrice']) { const v = num(off[k]); if (v) structuredPrices.push({ value: v, source: 'jsonld' }); }
        for (const ps of asArr(off.priceSpecification)) { const v = num(ps && ps.price); if (v) structuredPrices.push({ value: v, source: 'jsonld' }); }
      }
      for (const v of asArr(o.hasVariant)) walk(v, depth + 1);
    }
  };
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try { walk(JSON.parse(s.textContent)); } catch (e) { /* malformed JSON-LD is common; ignore */ }
  }
  for (const sel of ['meta[property="product:availability"]', 'meta[property="og:availability"]', '[itemprop="availability"]']) {
    document.querySelectorAll(sel).forEach((m) => {
      const v = m.getAttribute('content') || m.getAttribute('href') || m.textContent;
      if (v) availability.push(norm(v).slice(0, 80));
    });
  }
  for (const sel of ['meta[property="product:price:amount"]', 'meta[property="og:price:amount"]', 'meta[itemprop="price"]', '[itemprop="price"][content]']) {
    document.querySelectorAll(sel).forEach((m) => { const v = num(m.getAttribute('content')); if (v) structuredPrices.push({ value: v, source: 'meta' }); });
  }

  // ---- Buy buttons ----------------------------------------------------------
  const titleAnc = titleEl ? new Set(ancestors(titleEl)) : null;
  const lcaWithTitle = (el) => { if (!titleAnc) return null; for (let n = el; n; n = n.parentElement) if (titleAnc.has(n)) return n; return null; };
  let selectorEls = [];
  if (cfg.buy_button_selector) { try { selectorEls = [...document.querySelectorAll(cfg.buy_button_selector)]; } catch (e) { /* bad selector */ } }
  const selectorSet = new Set(selectorEls);
  const candidates = new Set([...document.querySelectorAll('button, input[type=submit], input[type=button], a[href], [role=button]'), ...selectorEls]);
  const raw = [];
  for (const el of candidates) {
    const text = norm(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '');
    const bySelector = selectorSet.has(el);
    if (!bySelector && (text.length > 80 || !buyRe.test(text))) continue;
    const cs = getComputedStyle(el);
    const disabled = !!(el.disabled || el.getAttribute('aria-disabled') === 'true' || el.closest('fieldset[disabled]') ||
      disabledRe.test(classStr(el)) || cs.pointerEvents === 'none' || cs.cursor === 'not-allowed' || parseFloat(cs.opacity) < 0.5);
    const lca = lcaWithTitle(el);
    const dy = titleEl ? Math.round(el.getBoundingClientRect().top - titleEl.getBoundingClientRect().top) : null;
    raw.push({ el, lca, info: {
      dy,
      text: text.slice(0, 80), tag: el.tagName.toLowerCase(), by_selector: bySelector,
      visible: visible(el), disabled, excluded: exclusionOf(el),
      lca_is_root: lca ? (lca === document.body || lca === document.documentElement) : null,
      lca_depth: lca ? ancestors(el).indexOf(lca) : null,
    } });
  }
  for (const r of raw) {
    r.info.lca_button_count = r.lca ? raw.filter((o) => o.info.visible && !o.info.excluded && r.lca.contains(o.el)).length : null;
  }

  // ---- Product scope text (used for price candidates) -----------------------
  let scope = null;
  const best = raw.filter((r) => r.info.visible && !r.info.excluded && r.lca && !r.info.lca_is_root)
    .sort((a, b) => a.info.lca_depth - b.info.lca_depth)[0];
  if (best) scope = best.lca;
  else if (titleEl) { scope = titleEl; for (let i = 0; i < 4 && scope.parentElement && scope.parentElement !== document.body; i++) scope = scope.parentElement; }
  let scopeText = '';
  if (scope) {
    const t = norm(scope.innerText);
    const at = title.h1 ? t.indexOf(title.h1) : -1;
    scopeText = t.slice(Math.max(0, at - 300), Math.max(0, at) + 3000);
  }
  const selectorText = (sel) => {
    if (!sel) return null;
    try { return norm([...document.querySelectorAll(sel)].map((e) => e.innerText || e.textContent).join('\n')).slice(0, 5000); }
    catch (e) { return null; }
  };

  // ---- Visible page text with untrusted containers removed ------------------
  const rawText = norm(document.body ? document.body.innerText : '');
  const hidden = [];
  if (document.body) {
    for (const n of document.body.querySelectorAll('*')) {
      if (n.closest(`[${HIDE}]`)) continue;
      const why = ownExclusion(n);
      if (why) { hidden.push([n, n.getAttribute('style')]); n.setAttribute(HIDE, why); n.style.setProperty('display', 'none', 'important'); }
    }
  }
  const visibleText = norm(document.body ? document.body.innerText : '').slice(0, 300000);
  for (const [n, st] of hidden) { n.removeAttribute(HIDE); if (st == null) n.removeAttribute('style'); else n.setAttribute('style', st); }

  const badgeTexts = [...document.querySelectorAll('img[alt], [aria-label]')]
    .filter((e) => visibleLoose(e) && !exclusionOf(e))
    .map((e) => norm(e.getAttribute('alt') || e.getAttribute('aria-label')))
    .filter((t) => t && t.length < 80 && /sold|stock|unavailable|notify|coming soon/i.test(t))
    .slice(0, 20);

  const challengeSelectors = ['#px-captcha', 'script[src*="_Incapsula_Resource"]', 'iframe[src*="_Incapsula_Resource"]',
    '#challenge-form', '#cf-challenge-running', 'form[action*="validateCaptcha"]', '[id^="sec-if-cpt"]', '#sec-overlay'];

  return {
    title, ld_names: ldNames, availability, structured_prices: structuredPrices,
    buttons: raw.map((r) => r.info),
    scope_text: scopeText,
    price_selector_text: selectorText(cfg.price_selector),
    seller_text: selectorText(cfg.seller_selector),
    negatives_text: selectorText(cfg.negatives_selector),
    visible_text: visibleText,
    badge_texts: badgeTexts,
    excluded_containers: hidden.length,
    raw_head: rawText.slice(0, 3000),
    body_len: rawText.length,
    challenge_elements: challengeSelectors.filter((s) => { try { return !!document.querySelector(s); } catch (e) { return false; } }),
  };
}
