/**
 * „Was ist neu“ (0.3.6, WP-6): wann die Tour (lib/tour.js) von selbst kommt, was sie sich merkt, und das Wiederöffnen.
 *
 * - Nach dem Start des Portals: GET /api/health liefert `version` (pyproject.toml des Servers). Weicht sie von
 *   localStorage['fundus-whatsnew-seen'] ab und gibt es portal/whatsnew/<version>.json, kommt die Begrüssung –
 *   aber nie, solange ein Dialog offen ist, der Fokus in einem Eingabefeld liegt oder ein Selbst-Review läuft
 *   (#selbstreview); dann wartet sie auf einen ruhigen Moment bzw. den nächsten Seitenwechsel.
 * - „Später“ gilt nur für diesen Seitenaufruf (sessionStorage); Fertig, Überspringen und Esc merken sich die Version.
 * - Wiederöffnen: ⌘K „Was ist neu?“ (Gruppe Hilfe) und der Link in der Verwaltung (openWhatsNew).
 * - Routen-Kürzel der Schritte: „@self-review“ = das zuletzt offene Selbst-Review (sonst gilt die Ausweichstelle).
 */
// i18n: done – no UI text (tour texts: whatsnew/<version>.json and tour.*)
import { startTour, shouldShow, isOpen } from './tour.js';
import { openSelfReviews, continueHref } from '../views/selbstreview-start.js';

const SEEN = 'fundus-whatsnew-seen';
const LATER = 'fundus-whatsnew-later';
const VERSION_RE = /^\d+\.\d+\.\d+$/;
let serverVersion = null;
let waiting = null;

const store = (s, k, v) => { try { if (v === undefined) return s.getItem(k); s.setItem(k, v); } catch { /* privat */ } return null; };

/** Inhalt der Tour für eine Version (whatsnew/<version>.json) oder null. */
export async function loadContent(version) {
  if (!VERSION_RE.test(String(version ?? ''))) return null;
  try {
    const r = await fetch(`whatsnew/${version}.json`, { cache: 'no-cache' });
    if (!r.ok) return null;
    const c = await r.json();
    return c && Array.isArray(c.steps) && c.steps.length ? { ...c, version: c.version ?? version } : null;
  } catch { return null; }
}

async function fetchVersion() {
  if (serverVersion) return serverVersion;
  try {
    const r = await fetch('/api/health', { cache: 'no-store' });
    if (r.ok) serverVersion = (await r.json()).version ?? null;
  } catch { /* Server kurz weg */ }
  return serverVersion;
}

async function resolveRoute(route) {
  if (route === '@self-review') {
    const open = await openSelfReviews().catch(() => []);
    return open.length ? continueHref(open[0]) : null;
  }
  return String(route).startsWith('#') ? route : null;
}

/** Jetzt nicht stören: Dialog offen, Fokus in einem Feld, mitten im Selbst-Review oder Tour schon offen. */
export function busy() {
  return isOpen() || !!document.querySelector('dialog[open]') || location.hash.startsWith('#selbstreview')
    || !!document.activeElement?.closest?.('input, textarea, select, [contenteditable]');
}

function run(content) {
  const v = content.version;
  return startTour(content, {
    resolveRoute,
    onClose: (reason) => {
      if (reason === 'later') store(sessionStorage, LATER, v);
      else store(localStorage, SEEN, v);
    },
  });
}

/** Nach dem Start: Tour anbieten, wenn die Server-Version neu ist und es Inhalte gibt (wartet auf einen ruhigen Moment). */
export async function autoStart(version) {
  if (version) serverVersion = version;
  const v = serverVersion;
  if (!v || store(sessionStorage, LATER) === v) return false;
  const content = await loadContent(v);
  if (!shouldShow(v, store(localStorage, SEEN), !!content)) return false;
  clearInterval(waiting);
  const tryNow = () => {
    if (busy()) return false;
    clearInterval(waiting); waiting = null;
    window.removeEventListener('hashchange', onHash);
    // nochmals prüfen: eine andere Karte (Tab) kann die Tour inzwischen gesehen haben
    if (store(localStorage, SEEN) === v || store(sessionStorage, LATER) === v) return true;
    run(content);
    return true;
  };
  const onHash = () => setTimeout(tryNow, 900);   // nach einem Seitenwechsel die neue Ansicht erst zeichnen lassen
  await new Promise((res) => setTimeout(res, 600));
  if (!tryNow()) {
    waiting = setInterval(tryNow, 2500);
    window.addEventListener('hashchange', onHash);
  }
  return true;
}

/** Wiederöffnen (⌘K, Verwaltung): Tour der laufenden Version. false, wenn es für diese Version keine gibt. */
export async function openWhatsNew() {
  const v = await fetchVersion();
  const content = await loadContent(v);
  if (!content) return false;
  run(content);
  return true;
}

/** Version des Servers, sobald bekannt (für die Verwaltung). */
export const knownVersion = () => serverVersion;
export { fetchVersion };

window.fundusWhatsNew = openWhatsNew;
