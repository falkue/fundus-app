/**
 * Betriebszustand lokaler Dienste auf dem Spark (systemd + MCP-Probe) für die Ansicht #statistik (fundus.js) und das
 * Detail-Panel (appdrawer.js). 0.3.8 WP-I0: aus appdrawer.js herausgelöst, damit die Statistik-Ansicht die übrigen
 * Dashboard-Module (firebase.js, apps-charts.js, echarts-de.js) nicht mehr nachlädt.
 */
// i18n: done
import { el, mark, lu, emptyNote } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { norm } from '../lib/state.js';
import { t } from '../../../js/lib/i18n.js';

/* ==========================================================================
 * Lokale Dienste auf dem Spark (platform: "service", z. B. Fundus).
 * Statt Firebase-Diensten: Betriebszustand aus systemd + MCP-Probe.
 * Gemeinsam genutzt von Kartenraster, Detail-Panel und Ansicht #fundus.
 * svc = {mcp:{url,ok,ms,error}, units:[{unit,active,sub,result,next,lastTrigger,since}],
 *        snapshot:{ageHours,bytes,path}, lastImportJob, lastSnapshotJob, dbBytes, repo}
 * ========================================================================== */
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const TZ_OFFSET = { CEST: '+02:00', CET: '+01:00', UTC: '+00:00', GMT: '+00:00' };
const UNIT_LABEL = { mcp: t('stats.ops.unit_mcp'), snapshot: t('stats.ops.unit_snapshot'), import: t('stats.ops.unit_import') };

/** systemd-Zeitangabe („Sat 2026-10-24 13:35:00 CEST“) → Date oder null. */
export function parseUnitTime(s) {
  if (!s || typeof s !== 'string') return null;
  const m = s.match(/(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)\s*([A-Z]{2,5})?/);
  if (!m) return fmt.parseDate(s);
  const d = new Date(`${m[1]}T${m[2]}${TZ_OFFSET[m[3]] ?? ''}`);
  return Number.isNaN(d.getTime()) ? null : d;
}
const when = (s) => { const d = parseUnitTime(s); return d ? `${fmt.dateTime(d)} (${fmt.ago(d)})` : null; };
const unitKind = (u) => (/mcp/.test(u?.unit ?? '') ? 'mcp' : /snapshot/.test(u?.unit ?? '') ? 'snapshot' : /import/.test(u?.unit ?? '') ? 'import' : null);
export function unitLabel(u) { return UNIT_LABEL[unitKind(u)] ?? (String(u?.unit ?? '').endsWith('.timer') ? t('stats.ops.timer') : t('stats.ops.service')); }
/** Zustand einer systemd-Einheit: aktiv = läuft, failed = kritisch, sonst Achtung; fehlt = keine Daten. */
export function unitState(u) {
  if (!u || !u.active) return 'unknown';
  if (u.active === 'failed' || u.result === 'failed') return 'crit';
  if (u.active !== 'active') return 'warn';
  if (u.result && u.result !== 'success') return 'warn';
  return 'ok';
}
const SUB_WORD = { running: t('stats.ops.sub_running'), waiting: t('stats.ops.sub_waiting'), exited: t('stats.ops.sub_exited'), dead: t('stats.ops.sub_dead'), failed: t('stats.ops.failed'), elapsed: t('stats.ops.sub_elapsed') };
const ACTIVE_WORD = { active: t('stats.ops.active'), inactive: t('stats.ops.inactive'), failed: t('stats.ops.failed'), activating: t('stats.ops.activating'), deactivating: t('stats.ops.deactivating'), reloading: t('stats.ops.reloading') };
function mcpState(m) { return !m ? 'unknown' : m.ok === true ? 'ok' : m.ok === false ? 'crit' : 'unknown'; }
/** Alter des Snapshots: bis 3 h normal (stündlicher Timer), bis 26 h Achtung, darüber kritisch. */
function snapshotState(s) { const h = s?.ageHours; return !isNum(h) ? 'unknown' : h <= 3 ? 'ok' : h <= 26 ? 'warn' : 'crit'; }
function jobState(j) { return !j || !j.result ? 'unknown' : j.result === 'success' ? 'ok' : 'crit'; }
function jobText(j) {
  if (!j || !j.result) return t('stats.ops.no_info');
  const res = j.result === 'success' ? t('stats.ops.success') : t('stats.ops.failed_with', { result: j.result });
  return `${res}${j.exitStatus !== undefined && j.exitStatus !== null ? t('stats.ops.exit', { code: j.exitStatus }) : ''}`;
}

/** Kurzleiste für die App-Karte: MCP · Snapshot · Import, je Marke + Wort (Details im title). */
export function opsBar(svc) {
  const bar = el('span.opsbar');
  const units = svc?.units ?? [];
  const byKind = (k) => units.find((u) => unitKind(u) === k);
  const mcpUnit = byKind('mcp');
  const mcpS = svc?.mcp ? mcpState(svc.mcp) : unitState(mcpUnit);
  const items = [
    ['MCP', mcpS, svc?.mcp ? (svc.mcp.ok ? t('stats.ops.mcp_reachable', { ms: isNum(svc.mcp.ms) ? ` (${fmt.int(svc.mcp.ms)} ms)` : '' }) : t('stats.ops.mcp_unreachable', { err: svc.mcp.error ? `: ${svc.mcp.error}` : '' })) : t('stats.ops.mcp_no_probe')],
    [t('stats.ops.label_snapshot'), snapshotState(svc?.snapshot) === 'unknown' ? unitState(byKind('snapshot')) : snapshotState(svc?.snapshot), t('stats.ops.bar_snapshot', { state: ACTIVE_WORD[byKind('snapshot')?.active] ?? t('stats.ops.unknown'), age: isNum(svc?.snapshot?.ageHours) ? t('stats.ops.bar_snapshot_age', { age: fmt.hours(svc.snapshot.ageHours) }) : '' })],
    [t('stats.ops.label_import'), unitState(byKind('import')) === 'ok' ? jobState(svc?.lastImportJob) === 'crit' ? 'crit' : 'ok' : unitState(byKind('import')), t('stats.ops.bar_import', { state: ACTIVE_WORD[byKind('import')?.active] ?? t('stats.ops.unknown'), next: byKind('import')?.next ? t('stats.ops.bar_next', { when: when(byKind('import').next) }) : '', job: jobText(svc?.lastImportJob) })],
  ];
  for (const [label, s, title] of items) bar.append(el('span.opsbar__item', { class: `opsbar__item opsbar__item--${norm(s)}`, title }, mark(s), el('span', label)));
  return bar;
}

/** Gesamtzustand des Betriebs (schlechtester Einzelzustand; nur unbekannt, wenn gar nichts geliefert wurde). */
export function opsState(svc) {
  if (!svc) return 'unknown';
  const rank = { ok: 0, unknown: 1, warn: 2, crit: 3 };
  const states = [mcpState(svc.mcp), ...(svc.units ?? []).map(unitState), snapshotState(svc.snapshot), jobState(svc.lastImportJob)].filter((s) => s !== 'unknown');
  return states.length ? states.reduce((w, s) => (rank[s] > rank[w] ? s : w), 'ok') : 'unknown';
}

/** Betriebsliste (Drawer und Ansicht #fundus): MCP, Einheiten, Snapshot, Jobs, Datenbank, Repository. */
export function opsList(svc) {
  const list = el('div.ops', { role: 'list' });
  const row = (state, label, value, sub, title) => list.append(el('div.ops__row', { role: 'listitem' },
    mark(state), el('span.ops__label', { title: title ?? label }, label), el('span.ops__value', value ?? el('span.muted', t('stats.ops.no_info'))),
    sub ? el('span.ops__sub', { title: typeof sub === 'string' ? sub : null }, sub) : null));
  if (!svc) { list.append(emptyNote(t('stats.ops.no_data'))); return list; }
  const m = svc.mcp;
  row(mcpState(m), t('stats.ops.mcp_probe'), !m ? null : m.ok ? t('stats.ops.reachable', { ms: isNum(m.ms) ? ` · ${fmt.int(m.ms)} ms` : '' }) : t('stats.ops.unreachable'), m?.error ? t('stats.ops.error', { msg: m.error }) : (m?.url ?? null));
  for (const u of svc.units ?? []) {
    const k = unitKind(u);
    const word = [ACTIVE_WORD[u.active] ?? u.active, SUB_WORD[u.sub] ?? u.sub].filter(Boolean).join(' · ');
    let sub;
    if (k === 'mcp' || !String(u.unit).endsWith('.timer')) sub = u.since ? t('stats.ops.unit_since', { unit: u.unit, when: when(u.since) ?? u.since }) : u.unit;
    else sub = t('stats.ops.unit_timer', { unit: u.unit, next: u.next ? when(u.next) ?? u.next : t('stats.ops.none_planned'), last: u.lastTrigger ? when(u.lastTrigger) ?? u.lastTrigger : t('stats.ops.never_triggered') });
    row(unitState(u), unitLabel(u), word || null, sub, u.unit);
  }
  const s = svc.snapshot;
  row(snapshotState(s), t('stats.ops.last_snapshot'), isNum(s?.ageHours) ? t('stats.ops.ago', { age: fmt.hours(s.ageHours) }) : null, s ? [isNum(s.bytes) ? fmt.bytes(s.bytes) : null, s.path ?? null].filter(Boolean).join(' · ') || null : null);
  if (svc.lastSnapshotJob) row(jobState(svc.lastSnapshotJob), t('stats.ops.last_snapshot_run'), jobText(svc.lastSnapshotJob), svc.lastSnapshotJob.finished ? t('stats.ops.finished', { when: when(svc.lastSnapshotJob.finished) ?? svc.lastSnapshotJob.finished }) : t('stats.ops.no_end'));
  row(jobState(svc.lastImportJob), t('stats.ops.last_import_run'), jobText(svc.lastImportJob), svc.lastImportJob?.finished ? t('stats.ops.finished', { when: when(svc.lastImportJob.finished) ?? svc.lastImportJob.finished }) : t('stats.ops.no_end_import'));
  row(isNum(svc.dbBytes) ? 'ok' : 'unknown', t('stats.ops.database'), isNum(svc.dbBytes) ? fmt.bytes(svc.dbBytes) : null, svc.dbPath ?? null);
  if (svc.repo && /^https?:\/\//.test(svc.repo)) {
    list.append(el('div.ops__row', { role: 'listitem' }, lu('external-link', 'lu lu--sm ops__icon'), el('span.ops__label', t('stats.ops.repository')),
      el('a.ops__value.ops__link', { href: svc.repo, target: '_blank', rel: 'noopener noreferrer', title: svc.repo }, svc.repo.replace(/^https?:\/\/(www\.)?/, ''))));
  }
  return list;
}
