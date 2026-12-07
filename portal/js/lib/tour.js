/**
 * „Was ist neu“-Tour (0.3.6, WP-6): Begrüssungskarte, dann Spotlight-Schritte über echten Elementen des Portals.
 * Einzige Abhängigkeit ist lib/i18n.js (0.3.8: Sprache des Portals, Bedienelemente aus tour.*); die Inhalte kommen je
 * Release aus portal/whatsnew/<version>.json ({version, welcome?, features: [{de, en, …}], steps: [{route?, target,
 * side, title, text, fallback?}]}, Sprachfelder über pick()), die Steuerung
 * (wann, Speicher, Routen wie „@self-review“) aus lib/whatsnew.js.
 *
 * Schritt: `target` ist ein CSS-Selektor oder eine Liste (der erste sichtbare Treffer gilt). Steht das Ziel nicht auf der
 * aktuellen Seite, navigiert die Tour zu `route` (Hash oder Kürzel, das `resolveRoute` auflöst) und wartet bis ~2 s.
 * Fehlt es dann noch, gilt `fallback` ({route?, target, side?, title?, text?}); sonst wird der Schritt übersprungen –
 * die Tour zeigt nie ins Leere. Texte dürfen <kbd>, <b>, <strong>, <em> enthalten (alles andere wird Text, kein innerHTML).
 *
 * Bedienung: →/Enter weiter, ← zurück, Esc schliesst; Tab bleibt im Popover. Klicks auf die abgedunkelte Fläche tun nichts.
 * Andere Tasten erreichen die Seite nicht, solange die Tour offen ist (sonst setzte z. B. „1“ im Selbst-Review ein Urteil).
 */

// i18n: done – Bedienelemente aus tour.* (i18n/<id>/tour.js), Schritte aus whatsnew/<version>.json mit Sprachfeldern
import { lang, t, chainFor } from './i18n.js';

// ---------------------------------------------------------------- Sprache und Texte
/**
 * Text aus einem Objekt mit Sprachfeldern ({de, en, fr …}) oder einem String: Sprache `lg` (Standard: die Sprache des
 * Portals), dann ihre Rückfallkette (… → en → de), sonst der erste vorhandene Wert. Eigene Sprachlogik hat die Tour nicht.
 */
export function pick(v, lg = lang) {
  if (v == null) return '';
  if (typeof v !== 'object') return String(v);
  for (const id of chainFor(lg)) if (v[id] != null) return String(v[id]);
  const first = Object.values(v).find((x) => x != null);
  return first == null ? '' : String(first);
}

/** Tour zeigen? Nur bei bekannter Version, die noch nicht gesehen wurde, und wenn es Inhalte dafür gibt. */
export function shouldShow(version, seen, hasContent) {
  return typeof version === 'string' && version.trim() !== '' && version !== seen && !!hasContent;
}

// ---------------------------------------------------------------- Platzierung (reine Mathematik, getestet)
const welcomeText = (n) => t('tour.welcome.text', { n, count: n });

const OPPOSITE = { right: 'left', left: 'right', bottom: 'top', top: 'bottom' };

/** Überlappen sich zwei Rechtecke {left, top, right, bottom}? */
export function overlaps(a, b) {
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}

/**
 * Popover neben ein Ziel setzen. r: Zielrechteck {left, top, right, bottom} (mit Abstand für den Rahmen), pop {w, h},
 * view {w, h}. Bevorzugt `side`; reicht der Platz nicht, die Gegenseite (rechts↔links, unten↔oben), dann die beiden
 * anderen. Quer zur Seite wird ins Fenster geschoben. Liefert {x, y, side, arrow} – arrow = Abstand der Pfeilmitte vom
 * Popover-Rand entlang der Kante, auf die Zielmitte gerichtet.
 */
export function placement(r, pop, view, side = 'bottom', { gap = 16, margin = 12 } = {}) {
  const pref = OPPOSITE[side] ? side : 'bottom';
  const order = [pref, OPPOSITE[pref], ...(pref === 'left' || pref === 'right' ? ['bottom', 'top'] : ['right', 'left'])];
  const room = { right: view.w - margin - (r.right + gap), left: r.left - gap - margin, bottom: view.h - margin - (r.bottom + gap), top: r.top - gap - margin };
  const need = (s) => (s === 'left' || s === 'right' ? pop.w : pop.h);
  let s = order.find((x) => room[x] >= need(x));
  if (!s) s = order.reduce((a, b) => (room[b] - need(b) > room[a] - need(a) ? b : a));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, Math.max(lo, hi)));
  let x, y;
  if (s === 'right' || s === 'left') {
    x = s === 'right' ? r.right + gap : r.left - gap - pop.w;
    y = clamp(r.top - 8, margin, view.h - margin - pop.h);
    x = clamp(x, margin, view.w - margin - pop.w);
  } else {
    y = s === 'bottom' ? r.bottom + gap : r.top - gap - pop.h;
    x = clamp(r.left - 8, margin, view.w - margin - pop.w);
    y = clamp(y, margin, view.h - margin - pop.h);
  }
  const along = s === 'right' || s === 'left' ? (r.top + r.bottom) / 2 - y : (r.left + r.right) / 2 - x;
  const len = s === 'right' || s === 'left' ? pop.h : pop.w;
  return { x: Math.round(x), y: Math.round(y), side: s, arrow: Math.round(clamp(along, 16, len - 16)) };
}

// ---------------------------------------------------------------- DOM-Helfer
const ALLOWED = new Set(['kbd', 'b', 'strong', 'em']);
/** Text mit <kbd>/<b>/<strong>/<em> als DOM-Knoten (ohne innerHTML); andere Tags bleiben sichtbarer Text. */
export function richNodes(text, doc = globalThis.document) {
  const out = [];
  const stack = [{ tag: null, kids: out }];
  const re = /<(\/?)([a-z]+)>/gi;
  let last = 0, m;
  const push = (s) => { if (s) stack[stack.length - 1].kids.push(doc.createTextNode(s.replace(/&nbsp;/g, ' '))); };
  while ((m = re.exec(text))) {
    const tag = m[2].toLowerCase();
    if (!ALLOWED.has(tag)) continue;
    push(text.slice(last, m.index));
    last = re.lastIndex;
    if (!m[1]) stack.push({ tag, kids: [] });
    else if (stack.length > 1 && stack[stack.length - 1].tag === tag) {
      const f = stack.pop();
      const e = doc.createElement(f.tag);
      e.append(...f.kids);
      stack[stack.length - 1].kids.push(e);
    }
  }
  push(text.slice(last));
  while (stack.length > 1) { const f = stack.pop(); stack[stack.length - 1].kids.push(...f.kids); }
  return out;
}

function mk(tag, cls, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const k of kids) if (k != null) e.append(k);
  return e;
}

function visible(e) {
  if (!e || !e.isConnected || e.closest('[hidden], [inert]')) return false;
  const r = e.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  const cs = getComputedStyle(e);
  return cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0.05;
}
function find(target) {
  for (const sel of Array.isArray(target) ? target : [target]) {
    if (!sel) continue;
    let list = [];
    try { list = [...document.querySelectorAll(sel)]; } catch { continue; }
    const hit = list.find(visible);
    if (hit) return hit;
  }
  return null;
}
const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
async function waitFor(target, ms) {
  const end = Date.now() + ms;
  for (;;) {
    const e = find(target);
    if (e) return e;
    if (Date.now() > end) return null;
    await sleep(100);
  }
}

// ---------------------------------------------------------------- Tour
let current = null;
export const isOpen = () => !!current;

/**
 * Tour starten. content: Inhalt aus whatsnew/<version>.json. opts: {resolveRoute(route) → Promise<hash|null>,
 * onClose(reason) mit reason 'later' | 'done' | 'skip' | 'esc', wait (ms, Standard 2000), skipWelcome}.
 * Liefert {close}. Navigiert die Tour, kehrt sie beim Schliessen zur Ausgangsseite zurück.
 */
export function startTour(content, opts = {}) {
  current?.close('replaced');
  const version = String(content?.version ?? '');
  const steps = Array.isArray(content?.steps) ? content.steps : [];
  const features = Array.isArray(content?.features) ? content.features : [];
  const resolveRoute = opts.resolveRoute ?? (async (r) => (String(r).startsWith('#') ? r : null));
  const wait = opts.wait ?? 2000;
  const startHash = location.hash || '#heute';
  const returnFocus = document.activeElement;
  let navigated = false;
  let idx = -1;          // -1 = Begrüssung
  let seq = 0;           // laufende Schritt-Anfrage (ältere verwerfen)
  let tgt = null, tgtSel = null, side = 'bottom';
  let closed = false;

  const scrim = mk('div', 'wn-scrim');
  const hole = mk('div', 'wn-hole');
  const pop = mk('div', 'wn-pop');
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-modal', 'true');
  pop.setAttribute('aria-labelledby', 'wn-title');
  pop.setAttribute('aria-describedby', 'wn-text');
  pop.tabIndex = -1;
  scrim.setAttribute('aria-hidden', 'true');
  hole.setAttribute('aria-hidden', 'true');
  // Klicks auf die abgedunkelte Fläche: nichts tun (kein versehentliches Schliessen), aber auch nicht zur Seite durchlassen
  for (const ev of ['pointerdown', 'mousedown', 'click', 'touchstart', 'wheel']) scrim.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); }, { passive: false });
  document.body.append(scrim, hole, pop);
  document.documentElement.classList.add('wn-open');

  function close(reason) {
    if (closed) return;
    closed = true;
    seq++;
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onMove);
    window.removeEventListener('scroll', onMove, true);
    scrim.remove(); hole.remove(); pop.remove();
    document.documentElement.classList.remove('wn-open');
    if (current === ctl) current = null;
    if (reason !== 'replaced') {
      if (navigated && location.hash !== startHash) location.hash = startHash;
      setTimeout(() => { if (returnFocus?.isConnected) returnFocus.focus?.({ preventScroll: true }); }, navigated ? 300 : 0);
      try { opts.onClose?.(reason); } catch { /* Aufrufer */ }
    }
  }

  function onKey(e) {
    if (closed) return;
    const k = e.key;
    if (k === 'Escape') { e.preventDefault(); close('esc'); }
    else if (k === 'ArrowRight' || (k === 'Enter' && !e.target.closest?.('.wn-skip, .wn-btn--back, .wn-btn--later'))) { e.preventDefault(); next(); }
    else if (k === 'ArrowLeft') { e.preventDefault(); if (idx > 0) go(idx - 1, -1); }
    else if (k === 'Tab') {
      const f = [...pop.querySelectorAll('button:not([disabled])')];
      if (f.length) {
        const i = f.indexOf(document.activeElement);
        const n = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i === f.length - 1 ? 0 : i + 1);
        e.preventDefault();
        f[n].focus();
      }
    }
    // keine Taste erreicht die Seite, solange die Tour offen ist (Leertaste/Enter auf Knöpfen wirken weiter)
    e.stopImmediatePropagation();
  }
  let raf = 0;
  function onMove() {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (closed) return;
      if (idx < 0) { center(); return; }
      if (tgt && !tgt.isConnected && tgtSel) tgt = find(tgtSel) ?? tgt;   // Ansicht neu gezeichnet: Ziel neu suchen
      if (tgt?.isConnected) place();
    });
  }
  window.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onMove);
  window.addEventListener('scroll', onMove, true);

  function btn(label, cls, fn) {
    const b = mk('button', `wn-btn ${cls}`, label);
    b.type = 'button';
    b.addEventListener('click', fn);
    return b;
  }
  function center() {
    Object.assign(hole.style, { left: '50%', top: '50%', width: '0px', height: '0px' });
    const w = pop.offsetWidth, h = pop.offsetHeight;
    pop.style.left = `${Math.max(12, Math.round((innerWidth - w) / 2))}px`;
    pop.style.top = `${Math.max(12, Math.round((innerHeight - h) / 2.4))}px`;
  }
  function place() {
    // Rahmen ums Ziel, aufs Fenster beschnitten (grosse Ziele wie der Notizbereich ragen sonst hinaus)
    const b = tgt.getBoundingClientRect(), pad = 6, e = 4;
    const r = { left: Math.max(e, b.left - pad), top: Math.max(e, b.top - pad),
      right: Math.min(innerWidth - e, b.right + pad), bottom: Math.min(innerHeight - e, b.bottom + pad) };
    Object.assign(hole.style, { left: `${r.left}px`, top: `${r.top}px`, width: `${r.right - r.left}px`, height: `${r.bottom - r.top}px` });
    const p = placement(r, { w: pop.offsetWidth, h: pop.offsetHeight }, { w: innerWidth, h: innerHeight }, side);
    pop.style.left = `${p.x}px`;
    pop.style.top = `${p.y}px`;
    pop.dataset.side = p.side;
    pop.style.setProperty('--wn-arrow', `${p.arrow}px`);
  }
  function focusPrimary() { (pop.querySelector('.wn-btn--primary') ?? pop).focus({ preventScroll: true }); }

  function welcome() {
    idx = -1;
    pop.className = 'wn-pop wn-pop--center';
    delete pop.dataset.side;
    const w = content?.welcome ?? {};
    const ul = mk('ul', 'wn-list');
    for (const f of features) ul.append(mk('li', '', pick(f)));
    const title = mk('h2', '', w.title ? pick(w.title) : t('tour.welcome.title', { ver: version }));
    title.id = 'wn-title';
    const text = mk('p', '', ...richNodes(w.text ? pick(w.text) : welcomeText(features.length || steps.length)));
    text.id = 'wn-text';
    const body = mk('div', 'wn-pop__body', mk('div', 'wn-pop__kicker', t('tour.pop.kicker', { ver: version })), title, text, features.length ? ul : null);
    const foot = mk('div', 'wn-pop__foot', mk('span', 'wn-grow'),
      btn(t('tour.action.later'), 'wn-btn--later', () => close('later')),
      btn(t('tour.action.start'), 'wn-btn--primary', () => go(0, 1)));
    pop.replaceChildren(body, foot);
    center();
    focusPrimary();
  }

  /** Ziel eines Schritts finden: erst auf der aktuellen Seite, dann über die Route, dann die Ausweichstelle. */
  async function locate(step, my) {
    const tries = [step, step.fallback ? { ...step, ...step.fallback, fallback: null, isFallback: true } : null].filter(Boolean);
    for (const tr of tries) {
      let e = find(tr.target);
      if (!e && tr.route) {
        let hash = null;
        try { hash = await resolveRoute(tr.route); } catch { hash = null; }
        if (my !== seq) return null;
        if (hash) {
          if (location.hash !== hash) { navigated = true; location.hash = hash; }
          e = await waitFor(tr.target, wait);
          if (my !== seq) return null;
        }
      }
      if (e) return { el: e, spec: tr };
    }
    return null;
  }

  async function go(n, dir = 1) {
    if (closed) return;
    if (n >= steps.length) { close('done'); return; }
    if (n < 0) { welcome(); return; }
    const my = ++seq;
    pop.classList.add('wn-pop--busy');
    const hit = await locate(steps[n], my);
    if (my !== seq || closed) return;
    pop.classList.remove('wn-pop--busy');
    if (!hit) {
      // fehlt das Ziel, Schritt überspringen (rückwärts: weiter zurück; ganz vorne: Begrüssung bzw. vorwärts)
      if (dir < 0 && n - 1 >= 0) return go(n - 1, -1);
      if (dir < 0) return go(n + 1, 1);
      return go(n + 1, 1);
    }
    idx = n;
    const st = hit.spec;
    tgt = hit.el; tgtSel = st.target; side = st.side ?? 'bottom';
    pop.className = 'wn-pop';
    const title = mk('h2', '', pick(st.title));
    title.id = 'wn-title';
    const text = mk('p', '', ...richNodes(pick(st.text)));
    text.id = 'wn-text';
    const skip = btn(t('tour.action.skip'), 'wn-skip', () => close('skip'));
    skip.classList.remove('wn-btn');
    const body = mk('div', 'wn-pop__body', mk('span', 'wn-pop__arrow'), mk('div', 'wn-pop__kicker', st.kicker ? pick(st.kicker) : t('tour.pop.kicker', { ver: version })), title, text, skip);
    const dots = mk('div', 'wn-dots');
    dots.setAttribute('aria-hidden', 'true');
    for (let j = 0; j < steps.length; j++) dots.append(mk('i', j === n ? 'on' : (j < n ? 'past' : '')));
    const last = n === steps.length - 1;
    const back = n > 0 ? btn(t('common.action.back'), 'wn-btn--back', () => go(n - 1, -1)) : null;
    const foot = mk('div', 'wn-pop__foot', dots, mk('span', 'wn-count', t('tour.pop.count', { k: n + 1, n: steps.length })), back,
      btn(last ? t('tour.action.done') : t('common.action.next'), 'wn-btn--primary', () => next()));
    pop.replaceChildren(body, foot);
    // nur rollen, wenn das Ziel ganz ausserhalb liegt (teilweise sichtbar genügt; Rollen verschiebt sonst ganze Ansichten)
    const tb = tgt.getBoundingClientRect();
    if (tb.bottom < 8 || tb.top > innerHeight - 8 || tb.right < 8 || tb.left > innerWidth - 8) {
      try { tgt.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch { /* alt */ }
    }
    place();
    focusPrimary();
  }
  function next() { if (idx < 0) go(0, 1); else go(idx + 1, 1); }

  const ctl = { close: (reason = 'skip') => close(reason), go: (n) => go(n, 1) };
  current = ctl;
  if (opts.skipWelcome) go(0, 1); else welcome();
  return ctl;
}
