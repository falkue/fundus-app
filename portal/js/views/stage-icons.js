/**
 * Prüfstand als Symbol (ein Zeichen pro Folie, ohne Text auf der Kachel) und Sperren als zweites Zeichen.
 * Farbe UND Form tragen die Bedeutung (auch bei Farbschwäche lesbar); die Erklärung erscheint beim Darüberfahren
 * oder Antippen (data-tip). Symbole: <symbol id="st-…"> in index.html.
 *
 * Zuordnung aus slide_status (fundus/reviews.py):
 *   conf  leuchtend grüner Haken  bestätigt (Konfidenz 3)
 *   ok    grüner Haken            geprüft, eingearbeitet (Konfidenz 2)
 *   old   grüner Ring + Punkt     seit der Prüfung geändert, geprüfte ältere Fassung liegt bereit
 *   open  oranges Dreieck         offene Fehler
 *   dec   rote Raute              wartet auf Falks Entscheidung
 *   un    gestrichelter Kreis     ungeprüft (auch: geändert ohne geprüfte Fassung)
 *   nosrc roter Kreis, gestrichen Zahlen ohne Quelle
 *   na    grauer Punkt            braucht keine Prüfung (Titel, Agenda, Abschnitt)
 */
// i18n: done
import { el, svgEl } from '../lib/dom.js';
import { t } from '../lib/i18n.js';
import * as fmt from '../lib/fmt.js';

export const STAGE_KEYS = ['conf', 'ok', 'old', 'open', 'dec', 'un', 'nosrc', 'na'];
export const STAGE_NAME = {
  conf: t('common.stage_icon.conf'), ok: t('common.stage_icon.ok'), old: t('common.stage_icon.old'),
  open: t('common.stage_icon.open'), dec: t('common.stage_icon.dec'), un: t('common.stage_icon.un'), nosrc: t('common.stage_icon.nosrc'),
  na: t('common.stage_icon.na'),
};

const arr = (v) => (Array.isArray(v) ? v : []);
const day = (s) => (s ? fmt.dateLocal(new Date(String(s).replace(' ', 'T') + (/[zZ+]/.test(s) ? '' : 'Z'))) : '');

/** Schlüssel des Symbols für eine Folie (x: Galerie-Eintrag, s: slide_status). */
export function stageKey(x, s) {
  if (!s?.stage) return 'na';                                    // Abschnitt: kein Prüfstand
  const fb = s.feedback ?? {};
  if (fb.decision) return 'dec';
  if (s.stage === 'open') return 'open';
  if (s.stage === 'confirmed') return 'conf';
  if (s.stage === 'checked' || s.stage === 'incorporated') return 'ok';
  if (s.stage === 'not_needed') return 'na';
  if (s.stage === 'no_sources') return 'nosrc';
  if (s.verified && !s.verified.is_current) return 'old';
  return 'un';
}

/** Kurze Erklärung (zwei, drei Zeilen) für das Symbol. */
export function stageTip(key, x, s) {
  const who = arr(s?.reviewers).join(', ');
  const v = s?.version ? `v${s.version}` : '';
  const fb = s?.feedback ?? {};
  // Prüfvermerk des Absenders (erhaltene Folie, unverändert): „geprüft bei <Absender>“
  if ((key === 'conf' || key === 'ok') && s?.foreign && s.label) return t('heute.stage.tip_foreign', { label: s.label, level: s.level, v });
  switch (key) {
    case 'conf': return t('heute.stage.tip_conf', { v, who: who ? ` · ${who}` : '' });
    case 'ok': return s?.stage === 'incorporated' ? t('heute.stage.tip_incorporated', { v, who: who ? ` · ${who}` : '' }) : t('heute.stage.tip_checked', { v, who: who ? ` · ${who}` : '' });
    case 'old': return t('heute.stage.tip_old', { version: s.verified.version, v });
    case 'open': { const by = who ? t('heute.stage.reviewed_by', { who }) : ''; return fb.open ? t('heute.stage.tip_open', { n: fb.open, count: fb.open, v, who: by }) : t('heute.stage.tip_open_none', { v, who: by }); }
    case 'dec': return t('heute.stage.tip_dec', { n: fb.decision, count: fb.decision, extra: fb.open ? t('heute.stage.plus_open', { n: fb.open, count: fb.open }) : '' });
    case 'nosrc': return t('heute.stage.tip_nosrc');
    case 'na': return s?.stage === 'not_needed' ? (s.no_sources ? t('heute.stage.tip_na_reason', { reason: s.no_sources }) : t('common.stage_icon.na')) : t('heute.stage.tip_section');
    default: return s?.checked_version != null ? t('heute.stage.tip_changed', { v }) : t('common.stage_icon.un');
  }
}

/** Erklärung der Sperre (Archiv oder laufende Prüfung) oder null. */
export function lockTip(x) {
  if (x.locked) return t('heute.stage.lock_archived', { date: day(x.locked.locked_at), note: x.locked.note ? `\n${x.locked.note}` : '' });
  const r = arr(x.in_review);
  if (!r.length) return null;
  const lines = r.map((q) => (q.gemini ? t('heute.stage.gemini_reviewing') : t('heute.stage.people_reviewing', { people: q.people, until: q.until ? t('heute.stage.invite_until', { date: day(q.until) }) : '' })));
  return t('heute.stage.lock_in_review', { lines: [...new Set(lines)].join('\n') });
}

export function symbol(id, cls = 'st-ic') {
  const s = svgEl('svg', { class: cls, viewBox: '0 0 22 22', 'aria-hidden': 'true', focusable: 'false' });
  s.append(svgEl('use', { href: `#${id}` }));
  return s;
}

/** Symbol mit Erklärung: Hover/Fokus zeigt sie, Antippen schaltet sie (Touch). */
export function tipIcon(id, tip, cls = '') {
  const b = el('span.st-tip', { class: `st-tip ${cls}`.trim(), tabindex: '0', role: 'img', 'aria-label': tip.replace(/\n/g, ' · '), data: { tip } },
    symbol(id));
  b.addEventListener('click', (e) => {
    e.stopPropagation(); e.preventDefault();
    const on = !b.classList.contains('is-tip');
    document.querySelectorAll('.st-tip.is-tip').forEach((o) => o.classList.remove('is-tip'));
    b.classList.toggle('is-tip', on);
  });
  return b;
}
document.addEventListener('click', () => document.querySelectorAll('.st-tip.is-tip').forEach((o) => o.classList.remove('is-tip')));

/** Zeichen über dem Vorschaubild einer Kachel: Prüfstand unten rechts, Sperre unten links. */
export function tileSymbols(x, s) {
  const key = stageKey(x, s);
  const lock = lockTip(x);
  return el('span.st-layer',
    lock ? tipIcon(x.locked ? 'st-lock' : 'st-rev', lock, 'st-tip--lock') : null,
    tipIcon(`st-${key}`, stageTip(key, x, s), 'st-tip--stage'));
}
