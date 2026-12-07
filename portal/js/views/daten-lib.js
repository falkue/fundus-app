/**
 * Gemeinsame Bausteine der Ansicht „Datensätze“ (daten.js, daten-katalog.js, daten-abdeckung.js, daten-archiv.js,
 * daten-detail.js): API-Aufruf, Katalog laden (mit kurzem Zwischenspeicher für den Wechsel zwischen den Reitern),
 * Bezeichnungen, Merkmale je Datensatz (Facetten), Abzeichen, kleine Status-Symbole, Hochladen-Dialog, Tooltip.
 *
 * Katalog: GET /api/datasets/catalog?removed=0|1 → {stats, facets, datasets}. Antwortet der Server noch nicht damit
 * (älterer Fundus-Server), baut normalize() denselben Aufbau aus GET /api/datasets?limit=500 – dann fehlen Nutzung,
 * Lebenszyklus und Archivangaben (data.legacy = true).
 */
// i18n: done
import { el, svgEl, segmented, badge } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';

export const arr = (v) => (Array.isArray(v) ? v : []);
export const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false);
export const hp = () => new URLSearchParams(location.hash.split('?')[1] ?? '');
export const sqlDate = (v) => (v ? String(v).replace(' ', 'T') : null);
/** replaceChildren ohne null/false (die DOM-Methode schriebe sonst „null“ als Text). */
export function put(node, ...c) { node.replaceChildren(...c.flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false)); return node; }
export const cell = (v) => (v === null || v === undefined ? el('span.muted', '–') : String(v));

export async function api(path, body) {
  const r = await fetch(`/api/datasets${path}`, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) { const e = new Error(d.error ?? `HTTP ${r.status}`); e.status = r.status; throw e; }
  return d;
}

// ---------------------------------------------------------------- Bezeichnungen
export const VIS = [{ value: 'public', label: t('common.visibility.public') }, { value: 'internal', label: t('daten.vis.internal_hint') }];
export const FREQ = [['', t('daten.freq.none_choice')], ['annual', t('daten.freq.annual')], ['semiannual', t('daten.freq.semiannual')], ['quarterly', t('daten.freq.quarterly')], ['monthly', t('daten.freq.monthly')], ['irregular', t('daten.freq.irregular')], ['once', t('daten.freq.once')]];
export const DUE = { overdue: t('daten.due.update_due'), never_checked: t('daten.due.never_checked'), stale_check: t('daten.due.stale_check') };
export const LABELS = {
  frequency: { ...Object.fromEntries(FREQ.slice(1)), none: t('daten.freq.none') },
  visibility: { public: t('common.visibility.public'), internal: t('common.visibility.internal') },
  lifecycle: { active: t('daten.life.active'), superseded: t('daten.life.superseded'), withdrawn: t('daten.life.withdrawn') },
  holding: { stored: t('daten.holding.stored'), reference: t('daten.holding.reference'), evicted: t('daten.holding.evicted') },
  origin: { downloaded: t('daten.origin.downloaded'), derived: t('daten.origin.derived'), own: t('daten.origin.own') },
  kind: { raw: t('daten.kind.raw'), derived: t('daten.kind.derived'), crosswalk: t('daten.kind.crosswalk'), text: t('daten.kind.text') },
  act_type: { law: t('daten.act.law'), regulation: t('daten.act.regulation'), directive: t('daten.act.directive'), ordinance: t('daten.act.ordinance'),
    guideline: t('daten.act.guideline'), standard: t('daten.act.standard'), terms: t('daten.act.terms'), policy: t('daten.act.policy'), other: t('daten.act.other') },
  size: { lt10mb: t('daten.size.lt10mb'), lt100mb: t('daten.size.lt100mb'), lt1gb: t('daten.size.lt1gb'), ge1gb: t('daten.size.ge1gb') },
  status: { new: t('daten.status.new'), described: t('daten.status.described'), failed: t('daten.status.failed') },
  state: { update_due: t('daten.due.update_due'), dormant: t('daten.state.dormant'), stale: t('daten.state.stale'), used: t('daten.state.used'), slides: t('daten.state.slides') },
};
export const LIFE_TONE = { superseded: 'warn', withdrawn: 'danger' };

/** Facetten in der Reihenfolge des Filterfelds: key, Überschrift, Werte je Datensatz, offen? */
export const FACETS = [
  { key: 'project', title: t('daten.field.project'), open: true, of: (d) => (d.project ? [d.project] : []) },
  { key: 'topic', title: t('daten.field.topic'), open: true, of: (d) => arr(d.tags?.topic) },
  { key: 'region', title: t('daten.field.region'), open: true, of: (d) => arr(d.tags?.region) },
  { key: 'industry', title: t('daten.field.industry'), of: (d) => arr(d.tags?.industry) },
  { key: 'publisher_group', title: t('daten.field.publisher'), of: (d) => (d.publisher_group ? [d.publisher_group] : []) },
  { key: 'state', title: t('daten.field.state'), open: true, of: (d) => kids(d.update_due ? 'update_due' : null, d.dormant ? 'dormant' : null,
    arr(d.stale_inputs).length ? 'stale' : null, d.uses_30d > 0 ? 'used' : null, d.slides_n > 0 ? 'slides' : null) },
  { key: 'lifecycle', title: t('daten.field.lifecycle'), of: (d) => [d.lifecycle || 'active'] },
  { key: 'frequency', title: t('daten.field.editions'), of: (d) => [d.frequency || 'none'] },
  { key: 'kind', title: t('daten.field.kind'), of: (d) => [kindOf(d)] },
  { key: 'jurisdiction', title: t('daten.field.jurisdiction'), of: (d) => (d.kind === 'text' && d.jurisdiction ? [d.jurisdiction] : []) },
  { key: 'act_type', title: t('daten.field.act_type'), of: (d) => (d.kind === 'text' && d.act_type ? [d.act_type] : []) },
  { key: 'holding', title: t('daten.field.holding'), of: (d) => [d.holding || 'stored'] },
  { key: 'origin', title: t('daten.field.origin'), of: (d) => (d.origin ? [d.origin] : []) },
  { key: 'visibility', title: t('daten.field.visibility'), of: (d) => [d.visibility || 'public'] },
  { key: 'size', title: t('daten.field.size'), of: (d) => [d.size_class || sizeClass(d.bytes)] },
  { key: 'status', title: t('daten.field.description'), of: (d) => [d.status || 'described'] },
];
export const kindOf = (d) => (d.kind === 'text' ? 'text' : d.kind === 'crosswalk' ? 'crosswalk' : (d.inputs_n ?? 0) > 0 ? 'derived' : 'raw');
export const isText = (d) => d?.kind === 'text';
/** „gültig seit 27.07.2026“ / „gültig 12.07.2024 bis 26.07.2026“ (valid_to ist der letzte Tag). */
export function validity(v) {
  if (!v?.valid_from) return v?.valid_to ? t('daten.validity.until', { to: fmt.date(v.valid_to) }) : t('daten.validity.unknown');
  return v.valid_to ? t('daten.validity.range', { from: fmt.date(v.valid_from), to: fmt.date(v.valid_to) }) : t('daten.validity.since', { from: fmt.date(v.valid_from) });
}
export const sizeClass = (b) => { const x = b ?? 0; return x < 1e7 ? 'lt10mb' : x < 1e8 ? 'lt100mb' : x < 1e9 ? 'lt1gb' : 'ge1gb'; };
const SIZE_ORDER = ['lt10mb', 'lt100mb', 'lt1gb', 'ge1gb'];
export const facetOrder = (key) => (key === 'size' ? (a, b) => SIZE_ORDER.indexOf(a.value) - SIZE_ORDER.indexOf(b.value) : null);

/** Bezeichnung eines Facettenwerts: feste Liste, sonst Bezeichnung vom Server (Projekt-Titel, Vokabular), sonst der Wert. */
export function facetLabel(cat, key, value) {
  const fixed = LABELS[key]?.[value];
  if (fixed) return fixed;
  const f = arr(cat?.facets?.[key]).find((x) => x.value === value);
  return f?.label || prettify(value);
}
const prettify = (v) => (/^[a-z]{2}$/.test(v) ? v.toUpperCase() : String(v).replace(/-/g, ' '));

// ---------------------------------------------------------------- Katalog laden
let cache = {};   // {active|removed|…-slim: {at, promise}}
/** Katalog laden. slim: nur die Listenfelder (Tabelle, Facetten, Suche; GET …/catalog?slim=1) – der Katalog-Reiter lädt
 *  Einzelheiten je Datensatz erst im Inspector; Abdeckung, Archiv und Steckbrief brauchen den vollen Katalog. */
export function loadCatalog({ removed = false, force = false, slim = false } = {}) {
  const key = `${removed ? 'removed' : 'active'}${slim ? '-slim' : ''}`;
  const c = cache[key];
  if (!force && c && Date.now() - c.at < 45000) return c.promise;
  const fullKey = key.replace('-slim', '');
  if (slim && !force && cache[fullKey] && Date.now() - cache[fullKey].at < 45000) return cache[fullKey].promise;   // der volle tut es auch
  const promise = (async () => {
    try { return enrich(await api(`/catalog?removed=${removed ? 1 : 0}${slim ? '&slim=1' : ''}`)); }
    catch (e) {
      if (e.status !== 404 && e.status !== 405 && !/not found|HTTP 4/i.test(e.message)) throw e;
      const d = await api(`?limit=500${removed ? '&removed=1' : ''}`);
      return enrich(normalize(d));
    }
  })();
  cache[key] = { at: Date.now(), promise };
  promise.catch(() => { if (cache[key]?.promise === promise) delete cache[key]; });
  return promise;
}
export const dropCatalog = () => { cache = {}; };

const YEAR = /(?<!\d)(1[6-9]\d\d|20\d\d)(?!\d)/g;
export function periodYears(p) {
  const ys = [...String(p ?? '').matchAll(YEAR)].map((m) => Number(m[1]));
  return ys.length ? [Math.min(...ys), Math.max(...ys)] : [null, null];
}
function pubGroup(p) {
  if (!p) return null;
  if (p.startsWith('Jane Doe')) return 'Eigene Daten (Jane Doe)';   // i18n-ignore: server value (dataset_catalog.OWN_GROUP, facet value)
  return p.split(/ \(|, | – | \/ /)[0].trim();
}

/** Alte Liste (GET /api/datasets) in den Katalog-Aufbau bringen. */
function normalize(d) {
  const ds = arr(d.datasets).map((x) => {
    const [pf, pt] = periodYears(x.period);
    return { ...x, period_from: pf, period_to: pt, size_class: sizeClass(x.bytes), publisher_group: pubGroup(x.publisher),
      lifecycle: 'active', holding: 'stored', dormant: false, uses_30d: null, seen_30d: null, last_used: null,
      inputs_n: null, used_by_n: null, slides_n: null, bytes_disk: null };
  });
  const s = d.stats ?? {};
  return { legacy: true, datasets: ds, facets: {},
    stats: { datasets: ds.length, tables: ds.reduce((a, x) => a + (x.tables ?? 0), 0), rows: s.rows ?? ds.reduce((a, x) => a + (x.rows ?? 0), 0),
      bytes_original: s.bytes ?? null, bytes_parquet: null, bytes_reference: null, internal: ds.filter((x) => x.visibility === 'internal').length,
      update_due: ds.filter((x) => x.update_due).length, dormant: null, superseded: null, withdrawn: null, references: null, fixity: null, uses_30d: null } };
}

/** Suchtext je Datensatz einmal vorberechnen (Titel, Zusammenfassung, Schlagworte, Herausgeber, Kennung, Projekt). */
function enrich(cat) {
  const byId = new Map();
  for (const d of arr(cat.datasets)) {
    if (d.period_from === undefined) [d.period_from, d.period_to] = periodYears(d.period);
    d.size_class ??= sizeClass(d.bytes);
    d._hay = [d.title, d.summary, d.summary_en, arr(d.keywords).join(' '), d.publisher, d.publisher_group, d.ref, d.slug, d.project, d.period, d.geo,
      d.identifier, d.jurisdiction, d.issuer, d.in_force?.version_label,
      Object.values(d.tags ?? {}).flat().join(' '), arr(d.code_systems).join(' ')].filter(Boolean).join(' \n ').toLowerCase();
    d._title = String(d.title ?? '').toLowerCase();
    byId.set(d.id, d);
  }
  cat.byId = byId;
  return cat;
}

// ---------------------------------------------------------------- Abzeichen und Symbole
/** Abzeichen eines Datensatzes (Karte, Steckbrief). */
export function badges(d, cat) {
  const succ = d.superseded_by ? cat?.byId?.get(d.superseded_by) : null;
  return kids(
    d.visibility === 'internal' ? badge(t('common.visibility.internal'), 'warn') : null,
    d.update_due ? badge(DUE[d.update_due] ?? t('daten.due.update_due'), d.update_due === 'overdue' ? 'danger' : 'warn') : null,
    d.lifecycle === 'superseded' ? badge(succ ? t('daten.badge.superseded_by', { id: succ.id }) : t('daten.life.superseded'), 'warn') : null,
    d.lifecycle === 'withdrawn' ? badge(t('daten.life.withdrawn'), 'danger') : null,
    d.dormant ? badge(t('daten.badge.dormant'), 'outline') : null,
    d.holding === 'reference' ? badge(t('daten.badge.reference'), 'accent') : null,
    d.holding === 'evicted' ? badge(t('daten.badge.evicted'), 'accent') : null,
    isText(d) ? badge(t('daten.kind.text'), 'accent') : null,
    d.kind === 'crosswalk' ? badge(t('daten.badge.crosswalk'), 'outline') : null,
    (d.inputs_n ?? arr(d.inputs).length) > 0 ? badge(t('daten.origin.derived'), 'outline') : null,
    arr(d.stale_inputs).length ? badge(t('daten.state.stale'), 'warn') : null,
    d.status === 'new' ? badge(t('daten.status.new'), 'outline') : d.status === 'failed' ? badge(t('daten.status.failed'), 'danger') : null,
    d.removed_at ? badge(t('daten.badge.deleted', { date: fmt.date(sqlDate(d.removed_at)) }), 'danger') : null);
}

const ICON_PATHS = {
  lock: 'M4.5 7V5.2a3.5 3.5 0 0 1 7 0V7M3.5 7h9v6.5h-9z',
  clock: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2zM8 4.8V8l2.2 1.4',
  moon: 'M12.8 9.6A5.4 5.4 0 0 1 6.4 3.2a5.4 5.4 0 1 0 6.4 6.4z',
  arrow: 'M2.5 8h10M9 4.5 12.5 8 9 11.5',
  ban: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2zM3.9 3.9l8.2 8.2',
  link: 'M6.6 9.4l2.8-2.8M7 4.6l1.2-1.2a2.6 2.6 0 0 1 3.7 3.7L10.7 8.3M9 11.4l-1.2 1.2a2.6 2.6 0 0 1-3.7-3.7l1.2-1.2',
  swap: 'M2.5 5.5h10L10 3M13.5 10.5h-10L6 13',
  branch: 'M4.5 2.5v11M4.5 9c0-3 7-2 7-5.5M11.5 3.5v0',
  spin: 'M8 2.5a5.5 5.5 0 1 0 5.5 5.5',
  alert: 'M8 2.2 14 13H2zM8 6.5v3M8 11.2v.1',
  check: 'M3 8.5l3.2 3L13 4.5',
  text: 'M4 2.5h5.5L12 5v8.5H4zM9.5 2.5V5H12M6 8h4M6 10.5h4',
};
export function glyph(name, title, tone) {
  const s = svgEl('svg', { class: `dk-ic${tone ? ` dk-ic--${tone}` : ''}`, viewBox: '0 0 16 16', role: 'img', 'aria-label': title });
  s.append(svgEl('title', {}, title), svgEl('path', { d: ICON_PATHS[name], fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
  return s;
}
/** Status-Symbole für die Tabellenansicht (jedes mit Titel). */
export function glyphs(d) {
  return kids(
    d.visibility === 'internal' ? glyph('lock', t('common.visibility.internal'), 'warn') : null,
    d.update_due ? glyph('clock', DUE[d.update_due] ?? t('daten.due.update_due'), d.update_due === 'overdue' ? 'crit' : 'warn') : null,
    d.lifecycle === 'superseded' ? glyph('arrow', d.superseded_by ? t('daten.badge.superseded_by', { id: d.superseded_by }) : t('daten.life.superseded'), 'warn') : null,
    d.lifecycle === 'withdrawn' ? glyph('ban', t('daten.life.withdrawn'), 'crit') : null,
    d.dormant ? glyph('moon', t('daten.glyph.dormant')) : null,
    d.holding === 'reference' ? glyph('link', t('daten.tip.reference'), 'accent') : null,
    d.holding === 'evicted' ? glyph('moon', t('daten.glyph.evicted'), 'accent') : null,
    isText(d) ? glyph('text', d.version > 1 ? t('daten.glyph.text_versions', { n: d.version, count: d.version }) : t('daten.kind.text'), 'accent') : null,
    d.kind === 'crosswalk' ? glyph('swap', t('daten.kind.crosswalk')) : null,
    (d.inputs_n ?? 0) > 0 ? glyph('branch', t('daten.glyph.derived_from', { n: d.inputs_n, count: d.inputs_n })) : null,
    d.status === 'new' ? glyph('spin', t('daten.status.new')) : d.status === 'failed' ? glyph('alert', t('daten.status.failed'), 'crit') : null);
}

/** Kurzform grosser Zahlen: 172.6 Mio., 1.2 Mrd. */
export function compact(n) {
  if (typeof n !== 'number' || !Number.isFinite(n)) return '–';
  if (Math.abs(n) >= 1e9) return t('daten.compact.billion', { n: fmt.num1(n / 1e9) });
  if (Math.abs(n) >= 1e6) return t('daten.compact.million', { n: fmt.num1(n / 1e6) });
  return fmt.int(n);
}

/** „18’863 Zeilen · 3 Tabellen · 17.6 MB“ */
export function figures(d) {
  if (isText(d)) {
    return kids(d.version ? t('daten.fig.versions', { n: fmt.int(d.version), count: d.version }) : null,
      d.in_force ? t('daten.fig.in_force', { n: d.in_force.n, validity: validity(d.in_force) }) : t('daten.fig.none_in_force'),
      d.bytes != null ? fmt.bytes(d.bytes) : null).join(' · ');
  }
  return kids(d.rows != null ? t('daten.count.rows_all', { n: fmt.int(d.rows), count: d.rows }) : null, d.tables > 1 ? t('daten.count.tables', { n: fmt.int(d.tables), count: d.tables }) : d.tables === 1 ? t('daten.count.tables', { n: '1', count: 1 }) : null,
    d.bytes != null ? fmt.bytes(d.bytes) : null).join(' · ');
}
export function periodText(d) {
  if (d.period_from && d.period_to) return d.period_from === d.period_to ? String(d.period_from) : `${d.period_from}–${d.period_to}`;
  return d.period || null;
}

// ---------------------------------------------------------------- Tooltip (#tooltip aus index.html)
export function tip(evt, lines) {
  const box = document.getElementById('tooltip');
  if (!box) return;
  if (!lines) { box.dataset.show = 'false'; return; }
  put(box, ...lines.map((x, i) => el(i === 0 ? 'div.tooltip__title' : 'div.tooltip__note', x)));
  const pad = 14;
  const w = box.offsetWidth || 240;
  const h = box.offsetHeight || 40;
  const x = Math.min(window.innerWidth - w - 8, evt.clientX + pad);
  const y = evt.clientY + h + pad > window.innerHeight ? evt.clientY - h - pad : evt.clientY + pad;
  box.style.left = `${Math.max(8, x)}px`; box.style.top = `${Math.max(8, y)}px`;
  box.dataset.show = 'true';
}
export const hideTip = () => tip(null, null);

/** Text in die Zwischenablage (mit Rückfall für http ohne Clipboard-API). */
export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* Rückfall */ }
  const ta = el('textarea', { style: { position: 'fixed', opacity: '0' } });
  ta.value = text; document.body.append(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  return ok;
}

// ---------------------------------------------------------------- Hochladen
export function uploadDialog(ctx, version, onDone) {
  const dlg = el('dialog.dialog.ds-upload');
  const files = el('input', { type: 'file', multiple: true, accept: '.csv,.tsv,.txt,.xlsx,.xlsm,.json,.jsonl,.ndjson,.parquet,.pdf,.md,.docx,.doc,.html,.xhtml,.xml,.pptx' });
  const title = el('input.input', { type: 'text', placeholder: t('daten.upload.title_ph') });
  const descr = el('textarea.input', { rows: 3, placeholder: t('daten.upload.descr_ph') });
  const pub = el('input.input', { type: 'text', placeholder: t('daten.upload.publisher_ph') });
  const urlI = el('input.input', { type: 'url', placeholder: t('daten.upload.url_ph') });
  const proj = el('input.input', { type: 'text', placeholder: t('daten.upload.project_ph') });
  let visibility = 'public';
  const vis = segmented(VIS, visibility, (v) => { visibility = v; }, t('daten.field.visibility'));
  const note = el('input.input', { type: 'text', placeholder: t('daten.upload.note_ph') });
  const bar = el('progress.ph-progress', { max: 100, value: 0, hidden: true });
  const msg = el('p.small.muted', t('daten.upload.hint'));
  const ok = el('button.btn.btn--primary', { type: 'button' }, t('daten.upload.submit'));
  const cancel = el('button.btn', { type: 'button' }, t('common.action.close'));
  const row = (label, c) => el('label.ph-uprow', el('span.label', label), c);
  // neue Fassung eines Texts mit Fassungen: Gültigkeit und Bezeichnung (gültig ab ist Pflicht)
  const text = isText(version);
  const vFrom = el('input.input', { type: 'date', 'aria-label': t('daten.upload.valid_from_aria') });
  const vTo = el('input.input', { type: 'date', 'aria-label': t('daten.upload.valid_to_aria') });
  const vLabel = el('input.input', { type: 'text', placeholder: t('daten.upload.label_ph') });
  const vSrc = el('input.input', { type: 'url', placeholder: t('daten.upload.version_url_ph') });
  if (text) msg.textContent = t('daten.upload.text_hint');
  dlg.append(el('div.dialog__body', el('h3', version ? (text ? t('daten.upload.new_text_version', { title: version.title }) : t('daten.upload.new_version', { title: version.title })) : t('daten.upload.heading')), row(t('daten.upload.files'), files),
    ...(text ? [el('div.ph-upgrid', row(t('daten.upload.valid_from'), vFrom), row(t('daten.upload.valid_to'), vTo)), row(t('daten.upload.label'), vLabel), row(t('daten.upload.source'), vSrc), row(t('daten.upload.note'), note)]
      : version ? [row(t('daten.upload.note'), note)] : [row(t('daten.field.title'), title), row(t('daten.field.description'), descr), el('div.ph-upgrid', row(t('daten.field.publisher'), pub), row('URL', urlI), row(t('daten.field.project'), proj)),
        row(t('daten.field.visibility'), vis.el)]), msg, bar, el('div.row.dialog__actions', cancel, ok)));
  cancel.addEventListener('click', () => { dlg.close(); dlg.remove(); });
  ok.addEventListener('click', () => {
    if (!files.files.length) { msg.textContent = t('daten.upload.pick_files'); return; }
    if (text && !vFrom.value) { msg.textContent = t('daten.upload.need_valid_from'); vFrom.focus(); return; }
    const huge = [...files.files].filter((f) => f.size > 2 * 1024 ** 3);
    if (huge.length) { msg.textContent = t('daten.upload.too_big', { files: huge.map((f) => `${f.name} (${fmt.bytes(f.size)})`).join(', ') }); return; }
    const fd = new FormData();
    for (const f of files.files) fd.append('files', f, f.name);
    const fields = version ? [['dataset', String(version.id)], ['note', note.value],
      ...(text ? [['valid_from', vFrom.value], ['valid_to', vTo.value], ['version_label', vLabel.value], ['source_url', vSrc.value]] : [])]
      : [['title', title.value], ['description', descr.value], ['publisher', pub.value], ['url', urlI.value], ['project', proj.value], ['visibility', visibility]];
    for (const [k, v] of fields) if (v?.trim()) fd.append(k, v.trim());
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/datasets/upload');
    bar.hidden = false; ok.disabled = true;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) { bar.value = Math.round((e.loaded / e.total) * 100); msg.textContent = t('daten.upload.progress', { n: bar.value }); } };
    xhr.upload.onload = () => { msg.textContent = text ? t('daten.upload.done_text') : t('daten.upload.done_tables'); };
    xhr.onload = () => {
      ok.disabled = false;
      let d = {};
      try { d = JSON.parse(xhr.responseText); } catch { /* leer */ }
      if (xhr.status !== 200) { msg.textContent = t('common.error.failed', { msg: d.error ?? xhr.status }); return; }
      ctx.toast(arr(d.documents).length
        ? t('daten.upload.saved_docs', { tables: t('daten.count.tables_all', { n: arr(d.tables).length, count: arr(d.tables).length }), docs: t('daten.count.documents_all', { n: arr(d.documents).length, count: arr(d.documents).length }) })
        : t('daten.upload.saved', { tables: t('daten.count.tables_all', { n: arr(d.tables).length, count: arr(d.tables).length }) }), 6000);
      dropCatalog();
      dlg.close(); dlg.remove(); onDone?.(d);
    };
    xhr.onerror = () => { ok.disabled = false; msg.textContent = t('daten.upload.failed_conn'); };
    xhr.send(fd);
  });
  document.body.append(dlg);
  dlg.showModal();
}
