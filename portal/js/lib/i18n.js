/**
 * Sprachen des Portals (0.3.8, PLAN §3): Sprachwahl, Wörterbücher, Übersetzen mit Platzhaltern und Plural.
 *
 * Eine Sprache hinzufügen ist Daten, kein Code (PLAN §3.0): ein Eintrag in LANGS, ein Ordner js/i18n/<id>/ mit denselben
 * Bereichsdateien wie de/ und derselbe Eintrag in der kurzen Liste des frühen Schnipsels in index.html (ein Test prüft,
 * dass beide Listen gleich sind). Nirgends im Portal steht `lang === 'en'`; der Wächter-Test sperrt solche Abfragen.
 *
 * Laden: Top-Level-await holt die Wörterbücher der aktiven Sprache und ihrer Rückfallkette (aktive Sprache → Englisch →
 * Deutsch; Deutsch ist die Quelle und immer vollständig). Jedes Modul, das i18n.js importiert, wartet darauf, deshalb
 * dürfen Konstanten auf Modulebene t() aufrufen. Die Wörterbücher tragen das ?v= von main.js (Browser-Cache nach Release).
 *
 *   t('heute.status.connected', { slides: …, projects: … })   Platzhalter {name}; Zahlen formatiert der Aufrufer
 *   t('common.count.slides', { n: fmt.int(x), count: x })      Plural-Objekt {zero?, one, two?, few?, many?, other}
 *   tn('key', { link: el('a', …) })                            Array aus Text und Knoten für el()
 *
 * Wahl: localStorage 'fundus-lang' = auto | <id> (ohne Eintrag: auto; Auto nimmt die erste Browsersprache, die das Portal
 * kennt, sonst Englisch). Wechsel lädt die Seite neu. Cookie fundus_lang=<aufgelöste id> für die Anfragen an den Server.
 * Entwicklungsmodus localStorage 'fundus-i18n-debug' = '1': Texte aus der Rückfallkette als „⟦de⟧ …“, fehlende als „⟦?⟧ key“.
 */
// i18n: done

/** Die einzige Liste der Sprachen. hidden: nur im Entwicklungsmodus angeboten (eine Sprache unter 100 %, PLAN §3.0). */
export const LANGS = [
  { id: 'de', label: 'Deutsch', short: 'DE', locale: 'de-CH', dir: 'ltr' },   // i18n-ignore: endonym (label in its own language)
  { id: 'en', label: 'English', short: 'EN', locale: 'en-GB', dir: 'ltr' },   // i18n-ignore: endonym
];
/** Rückfallkette nach der aktiven Sprache; endet bei der Quellsprache. */
const FALLBACK = ['en', 'de'];
const SOURCE = 'de';
const PREF_KEY = 'fundus-lang';
const DEBUG_KEY = 'fundus-i18n-debug';
const COOKIE = 'fundus_lang';

const store = () => { try { return globalThis.localStorage ?? null; } catch { return null; } };
const known = (id) => LANGS.some((l) => l.id === id);
export const debug = (() => { try { return store()?.getItem(DEBUG_KEY) === '1'; } catch { return false; } })();

/** Gespeicherte Wahl: 'auto' oder eine id aus LANGS. */
export function langPref() {
  try { const v = store()?.getItem(PREF_KEY); return v && known(v) ? v : 'auto'; } catch { return 'auto'; }
}

/** Wahl → Sprache (rein, testbar). Auto: erster Eintrag aus navLangs, dessen Sprachteil in LANGS steht (de-AT → de,
 * pt-BR → pt), sonst Englisch. Versteckte Sprachen nur ausdrücklich oder im Entwicklungsmodus. */
export function resolveLang(pref, navLangs = globalThis.navigator?.languages ?? [], { withHidden = debug } = {}) {
  const usable = (id) => LANGS.some((l) => l.id === id && (!l.hidden || withHidden));
  if (pref && pref !== 'auto' && known(pref)) return pref;
  for (const n of navLangs ?? []) {
    const id = String(n ?? '').toLowerCase().split(/[-_]/)[0];
    if (usable(id)) return id;
  }
  return FALLBACK[0];
}

/** Sprachen, die die Sprachwahl anbietet. */
export function offered() { return LANGS.filter((l) => !l.hidden || debug || l.id === lang); }

/** Kette der Wörterbücher für eine Sprache: aktive Sprache, dann FALLBACK bis einschliesslich der Quellsprache. */
export function chainFor(id) {
  const out = [id];
  if (id === SOURCE) return out;
  for (const f of FALLBACK) {
    if (!out.includes(f) && known(f)) out.push(f);
    if (f === SOURCE) break;
  }
  if (!out.includes(SOURCE)) out.push(SOURCE);
  return out;
}

const PR = new Map();
function pluralRules(locale) {
  if (!PR.has(locale)) PR.set(locale, new Intl.PluralRules(locale));
  return PR.get(locale);
}
const isNode = (v) => typeof Node !== 'undefined' && v instanceof Node;

/**
 * Übersetzer über eine Kette von Wörterbüchern [{id, locale, dict}] (rein, testbar; das Modul baut daraus den aktiven).
 * Liefert { t, tn, has, raw }.
 */
export function createTranslator(chain, { debug: dbg = false, warn = (m) => console.warn(m) } = {}) {
  const warned = new Set();
  function lookup(key) {
    for (let i = 0; i < chain.length; i++) {
      const d = chain[i].dict;
      if (d && Object.prototype.hasOwnProperty.call(d, key)) return { v: d[key], level: i };
    }
    return null;
  }
  /** Wert → Zeichenkette (Plural gewählt), mit Debug-Präfix; vars für den Plural. */
  function template(key, vars) {
    const hit = lookup(key);
    if (!hit) {
      if (!warned.has(key)) { warned.add(key); warn(`i18n: missing key ${key}`); }
      return dbg ? `⟦?⟧ ${key}` : key;
    }
    let v = hit.v;
    if (v && typeof v === 'object') {
      const raw = vars?.count ?? vars?.n;
      const num = typeof raw === 'number' ? raw : Number(raw);
      if (num === 0 && typeof v.zero === 'string') v = v.zero;
      else {
        const cat = Number.isFinite(num) ? pluralRules(chain[hit.level].locale).select(num) : 'other';
        v = typeof v[cat] === 'string' ? v[cat] : v.other;
      }
    }
    v = typeof v === 'string' ? v : String(v ?? key);
    return dbg && hit.level > 0 ? `⟦${chain[hit.level].id}⟧ ${v}` : v;
  }
  const has = (key) => lookup(key) !== null;
  function t(key, vars) {
    const s = template(key, vars);
    if (!vars) return s;
    return s.replace(/\{(\w+)\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(vars, k) && vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m));
  }
  /** Wie t(), aber Platzhalter dürfen Knoten sein: Array aus Text und Knoten (leere Teile entfallen). */
  function tn(key, vars = {}) {
    const parts = template(key, vars).split(/\{(\w+)\}/);
    const out = [];
    parts.forEach((p, i) => {
      if (i % 2 === 0) { if (p) out.push(p); return; }
      const v = Object.prototype.hasOwnProperty.call(vars, p) ? vars[p] : undefined;
      if (v === undefined || v === null) out.push(`{${p}}`);
      else if (isNode(v) || (typeof v === 'object' && !Array.isArray(v))) out.push(v);
      else if (Array.isArray(v)) out.push(...v);
      else out.push(String(v));
    });
    return out;
  }
  return { t, tn, has, raw: (key) => lookup(key)?.v };
}

// ------------------------------------------------------------------ aktive Sprache laden
/** ?v= von main.js (aus dem Script-Tag; in Node leer): die Wörterbücher wechseln mit jedem Release die Adresse. */
const VER = (() => {
  try { return new URL(globalThis.document.querySelector('script[src*="main.js"]').src).search; } catch { return ''; }
})();

export const lang = resolveLang(langPref());
const meta = LANGS.find((l) => l.id === lang) ?? LANGS[0];
export const locale = meta.locale;
export const dir = meta.dir;
export const collator = new Intl.Collator(locale, { sensitivity: 'base', numeric: true });

async function loadDict(id) {
  try {
    return (await import(new URL(`../i18n/${id}/index.js${VER}`, import.meta.url).href)).default ?? {};
  } catch (e) {
    console.error(`i18n: dictionary ${id} not loaded`, e);
    return {};
  }
}
const CHAIN = await Promise.all(chainFor(lang).map(async (id) => ({ id, locale: LANGS.find((l) => l.id === id)?.locale ?? id, dict: await loadDict(id) })));
const active = createTranslator(CHAIN, { debug });
export const t = active.t;
export const tn = active.tn;
export const has = active.has;

/** Inhalte mit Sprachfeldern ({de, en, fr …}, z. B. Tour-Schritte): aktive Sprache, dann die Rückfallkette, sonst der erste Wert. */
export function pick(obj) {
  if (obj === null || obj === undefined || typeof obj !== 'object') return obj;
  for (const id of chainFor(lang)) if (obj[id] !== undefined && obj[id] !== null) return obj[id];
  return Object.values(obj)[0];
}

function writeCookie(id) {
  const cookie = `${COOKIE}=${id}; path=/; SameSite=Lax; max-age=31536000`;   // i18n-ignore: cookie
  try { globalThis.document.cookie = cookie; } catch { /* kein Dokument */ }
}

/** Wahl speichern ('auto' oder id), Cookie setzen und neu laden (Konstanten auf Modulebene bauen sich nur beim Laden). */
export function setLang(pref) {
  const p = pref && pref !== 'auto' && known(pref) ? pref : 'auto';
  try { if (p === 'auto') store()?.removeItem(PREF_KEY); else store()?.setItem(PREF_KEY, p); } catch { /* privat */ }
  writeCookie(resolveLang(p));
  globalThis.location?.reload();
}

/** Statische Texte in index.html: data-i18n (Text), data-i18n-title, -aria-label, -placeholder, -content. */
export function applyStatic(root = globalThis.document) {
  if (!root?.querySelectorAll) return;
  root.querySelectorAll('[data-i18n]').forEach((n) => { n.textContent = t(n.dataset.i18n); });
  for (const [attr, data] of [['title', 'i18nTitle'], ['aria-label', 'i18nAriaLabel'], ['placeholder', 'i18nPlaceholder'], ['content', 'i18nContent']]) {
    root.querySelectorAll(`[data-i18n-${attr}]`).forEach((n) => { n.setAttribute(attr, t(n.dataset[data])); });
  }
}

// beim Laden: <html lang/dir> und Cookie wie der frühe Schnipsel (falls die Wahl inzwischen anders ist)
try {
  const html = globalThis.document?.documentElement;
  if (html) { if (html.lang !== locale) html.lang = locale; if (html.dir !== dir) html.dir = dir; }
} catch { /* kein Dokument */ }
writeCookie(lang);
