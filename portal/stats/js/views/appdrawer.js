/**
 * Detail-Panel je App (im Drawer): Kennzahlen, Sparklines, Kontingente, Functions, Cloud Run, Aufrufer.
 */
import { el, clear, dl, statePill, mark, headline, badge, lu, emptyNote, append } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { norm } from '../lib/state.js';
import { sparkline } from '../charts/sparkline.js';
import { appStats } from '../charts/apps-charts.js';
import { quotaBullets, functionTable, callerList } from './firebase.js';

export const FB_SERVICES = [['firestore', 'database', 'Firestore'], ['functions', 'plug', 'Cloud Functions'], ['run', 'container', 'Cloud Run'], ['storage', 'archive', 'Storage'], ['auth', 'key-round', 'Authentication'], ['hosting', 'globe', 'Hosting']];

export function serviceBar(a) {
  const bar = el('span.svcbar');
  for (const [key, ic, name] of FB_SERVICES) {
    const v = a.services?.[key];
    const on = v === true || (typeof v === 'number' && v > 0);
    const unknown = v === null || v === undefined;
    bar.append(el('span.svcbar__item', { class: `svcbar__item${on ? ' svcbar__item--on' : unknown ? ' svcbar__item--unknown' : ''}`, title: `${name}: ${unknown ? 'unbekannt' : on ? (typeof v === 'number' ? `${fmt.int(v)}` : 'genutzt') : 'nicht genutzt'}` }, lu(ic, 'lu')));
  }
  return bar;
}

export function openAppDrawer(a) {
  if (a.platform === 'service') { openServiceDrawer(a); return; }
  const drawer = document.getElementById('drawer');
  const body = clear(document.getElementById('drawer-body'));
  const title = document.getElementById('drawer-title');
  clear(title); append(title, [a.label ?? a.id, el('em', { style: { color: 'var(--color-headline-accent)', fontStyle: 'italic' } }, ` ${a.tier ?? a.platform ?? ''}`)]);
  const st = appStats(a);
  body.append(el('div.row', statePill(a.state), a.access === 'missing' ? el('span.apps__access', lu('eye-off', 'lu lu--sm'), 'Nutzungsdaten nicht freigegeben') : null, serviceBar(a)));
  if (a.stateReason) body.append(el('p.secondary', a.stateReason));
  if (a.accessNote) body.append(el('p.small.muted', a.accessNote));
  body.append(section('Steckbrief', dl([['Rolle', a.role ?? null], ['Projekt', a.project ?? null], ['Tarif', a.tier ?? null], ['Region', a.region ?? null], ['Domains', (a.hosting ?? []).flatMap((h) => h.names ?? []).join(', ') || null], ['Stand', a.collected ? fmt.ago(a.collected) : null]])));
  // Kennzahlen mit Sparklines
  const k = el('div');
  const rowsK = [
    ['Lesezugriffe / Tag (Ø 7 T.)', st.readsDay === null ? null : fmt.int(st.readsDay), a.series?.reads],
    ['Schreibzugriffe / Tag', st.writesDay === null ? null : fmt.int(st.writesDay), a.series?.writes],
    ['Function-Aufrufe / Tag', st.fnDay === null ? null : fmt.int(st.fnDay), a.series?.fnExec],
    ['Fehlerquote Functions', st.errRate === null ? null : fmt.pct(st.errRate * 100, 2), a.series?.fnErrors],
    ['Kosten / Monat (Schätzung)', st.costMonth === null ? null : `${fmt.num2(st.costMonth)} USD`, a.series?.costUsd],
    ['Speicher', a.series?.storageBytes?.length ? fmt.bytes(a.series.storageBytes[a.series.storageBytes.length - 1][1]) : null, a.series?.storageBytes],
    ['Trend 7 Tage', typeof a.trend7d === 'number' ? `${a.trend7d > 0 ? '+' : ''}${fmt.num1(a.trend7d)} %` : null, null],
  ];
  for (const [label, value, ser] of rowsK) {
    const row = el('div.vital', el('span.vital__label', label), el('span.vital__value', value ?? el('span.row', mark('unknown'), el('span.small.muted', 'keine Daten'))));
    if (ser?.length) { const sp = el('span.vital__spark'); sparkline(sp, ser.map((p) => p[1]), { width: 90, height: 26 }); row.append(sp); }
    k.append(row);
  }
  body.append(section('Kennzahlen (30 Tage)', k));
  if (a.quotas?.length) body.append(section('Kontingente', quotaBullets(a)));
  if (a.functions?.length) body.append(section(`Functions (${a.functions.length})`, functionTable([a], { compact: true })));
  if (a.runServices?.length) body.append(section('Cloud Run', dl(a.runServices.map((r) => [r.name, `${fmt.int(r.requests24h)} Anfragen / 24 h · ${fmt.int(r.errors5xx24h)} 5xx · ${r.region ?? ''}`]))));
  if (a.readsByMethod) body.append(section('Lesezugriffe nach Methode', dl(Object.entries(a.readsByMethod).map(([k2, v]) => [k2, fmt.int(v)]))));
  if (a.callers?.length) body.append(section('Aufrufer (24 h)', callerList(a)));
  if (!st.hasData && a.access !== 'missing') body.append(emptyNote('Keine Nutzungsreihen erhoben.'));
  drawer.setAttribute('aria-hidden', 'false');
  document.getElementById('drawer-backdrop').dataset.open = 'true';
  document.getElementById('drawer-close').focus();
}
function section(t, ...content) { return el('div.drawer__section', headline('h3', t), ...content); }
export { badge };

import { parseUnitTime, unitLabel, unitState, opsBar, opsState, opsList } from './fundus-ops.js';
// Betriebszustand lokaler Dienste: seit 0.3.8 in fundus-ops.js (die Ansicht #statistik braucht nur diesen Teil).
export { parseUnitTime, unitLabel, unitState, opsBar, opsState, opsList };
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

/** Betriebsdaten der App (apps[].service) in die gemeinsame Form bringen. */
export function serviceOf(a) { return a?.service ? { ...a.service, repo: a.service.repo ?? a.repo ?? null } : null; }

function openServiceDrawer(a) {
  const drawer = document.getElementById('drawer');
  const body = clear(document.getElementById('drawer-body'));
  const title = document.getElementById('drawer-title');
  clear(title); append(title, [a.label ?? a.id, el('em', { style: { color: 'var(--color-headline-accent)', fontStyle: 'italic' } }, ` ${a.tier ?? 'Dienst'}`)]);
  const svc = serviceOf(a);
  const mt = a.metrics ?? {};
  body.append(el('div.row', statePill(a.state), opsBar(svc)));
  if (a.stateReason) body.append(el('p.secondary', a.stateReason));
  body.append(section('Steckbrief', dl([['Rolle', a.role ?? null], ['Plattform', a.region ?? 'Spark'], ['Projekt', a.project ?? null], ['Quelle', a.source ?? null], ['Stand', a.collected ? fmt.ago(a.collected) : null]])));
  body.append(section('Betrieb', opsList(svc)));
  const k = el('div');
  const calls = (a.series?.toolCalls ?? []).map((p) => (Array.isArray(p) ? p[1] : p?.calls));
  const rowsK = [
    ['Einträge gesamt', isNum(mt.items) ? fmt.int(mt.items) : null, null],
    ['Projekte', isNum(mt.projects) ? fmt.int(mt.projects) : null, null],
    ['Zeitreihen mit ≥ 2 Perioden', isNum(mt.series) ? fmt.int(mt.series) : null, null],
    ['Anteil verifiziert', isNum(mt.verifiedShare) ? fmt.pct(mt.verifiedShare * 100, 1) : null, null],
    ['Fällige Prognosen', isNum(mt.forecastsDue) ? fmt.int(mt.forecastsDue) : null, null],
    ['Schreibvorgänge aus Sitzungen (7 T.)', isNum(mt.sessionWrites7d) ? fmt.int(mt.sessionWrites7d) : null, null],
    ['MCP-Werkzeugaufrufe heute', isNum(mt.toolCallsToday) ? fmt.int(mt.toolCallsToday) : null, calls],
    ['Folien und Grafiken', isNum(mt.exhibits) ? `${fmt.int(mt.exhibits)}${isNum(mt.exhibitVersions) ? ` · ${fmt.int(mt.exhibitVersions)} Versionen` : ''}` : null, null],
    ['Neue Folien-Versionen (7 T.)', isNum(mt.exhibitVersions7d) ? fmt.int(mt.exhibitVersions7d) : null, (a.series?.exhibitVersions ?? []).map((p) => (Array.isArray(p) ? p[1] : p?.n))],
  ];
  for (const [label, value, ser] of rowsK) {
    const r = el('div.vital', el('span.vital__label', label), el('span.vital__value', value ?? el('span.row', mark('unknown'), el('span.small.muted', 'keine Daten'))));
    if (ser) { const sp = el('span.vital__spark', { title: ser.length ? `${ser.length} Tage` : 'noch keine Aufrufe protokolliert' }); sparkline(sp, ser, { width: 90, height: 26 }); r.append(sp); }
    k.append(r);
  }
  body.append(section('Kennzahlen', k));
  if (!calls.length) body.append(el('p.small.muted', 'Werkzeugaufrufe werden erst gezählt, seit der MCP-Server die Nutzung protokolliert – bisher liegen keine Aufrufe vor.'));
  if (a.errors?.length) body.append(section('Fehler', el('ul.small', a.errors.map((e) => el('li', String(e?.message ?? e?.msg ?? e))))));
  body.append(el('div.row', el('a.btn.btn--primary', { href: '#fundus' }, 'Alle Fundus-Kennzahlen'), el('span.small.muted', 'Zusammensetzung, Folien, Zeitreihen, Prognosen, Quellen, Datenqualität')));
  body.append(el('div.row', el('a.btn', { href: 'http://127.0.0.1:8010/portal/', target: '_blank', rel: 'noopener' }, 'Fundus-Portal öffnen'), el('span.small.muted', 'Folien je Projekt und Foliensatz, Sichtbarkeit')));
  drawer.setAttribute('aria-hidden', 'false');
  document.getElementById('drawer-backdrop').dataset.open = 'true';
  document.getElementById('drawer-close').focus();
}
