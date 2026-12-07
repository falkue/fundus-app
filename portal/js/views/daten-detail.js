/**
 * Datensätze › Steckbrief (#daten?d=<slug>&t=<reiter>): Kopf mit Titel, Kennung, Zitat (kopieren, BibTeX), Abzeichen,
 * Eckdaten und Knöpfen (Bearbeiten, Neue Version, Neu beschreiben lassen, Löschen). Reiter: Überblick · Tabellen und
 * Spalten · Vorschau · Abfrage · Herkunft · Versionen · Verwendung · Dateien – jeder wird erst beim Öffnen gebaut,
 * Vorschau und Abfrage fragen den Server erst dann. „Bearbeiten“ öffnet die Formulare (Beschreibung, Quelle und
 * Abdeckung, Sichtbarkeit, neue Ausgaben, Lebenszyklus, Herkunft); gespeichert wird jedes Feld beim Verlassen.
 * Daten: GET /api/datasets?ref=…, /api/datasets/<id>/preview; POST /api/datasets/<id> {action}, /api/datasets/<id>/query.
 */
// i18n: done
import { el, svgEl, card, emptyNote, segmented, badge, confirmDialog, dl, icon } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn, locale } from '../lib/i18n.js';
import { arr, kids, hp, api, cell, sqlDate, VIS, FREQ, DUE, LABELS, badges, periodText, periodYears, loadCatalog, dropCatalog,
  uploadDialog, copyText, tip, hideTip, glyph, compact, put, isText, validity } from './daten-lib.js';
import { resultPill } from './forschung-lib.js';

const TABS = [
  { value: 'ueberblick', label: t('datendetail.tab.overview') }, { value: 'spalten', label: t('datendetail.tab.columns') }, { value: 'vorschau', label: t('datendetail.tab.preview') },
  { value: 'abfrage', label: t('datendetail.tab.query') }, { value: 'herkunft', label: t('datendetail.tab.lineage') }, { value: 'versionen', label: t('datendetail.tab.versions') },
  { value: 'verwendung', label: t('datendetail.tab.usage') }, { value: 'dateien', label: t('datendetail.tab.files') }, { value: 'fassungen', label: t('datendetail.tab.text_versions') }];
// Text mit Fassungen: keine Tabellen – statt Spalten, Vorschau, Abfrage und Versionen der Reiter „Fassungen“ (Zeitleiste)
const TEXT_TABS = ['ueberblick', 'fassungen', 'herkunft', 'verwendung', 'dateien'];
const DATA_TABS = ['ueberblick', 'spalten', 'vorschau', 'abfrage', 'herkunft', 'versionen', 'verwendung', 'dateien'];
// nur Dokumente (z. B. Interview-Transkripte): keine Tabellen – ohne Spalten, Vorschau und Abfrage
const DOC_TABS = ['ueberblick', 'herkunft', 'versionen', 'verwendung', 'dateien'];
const docsOnly = (d) => !isText(d) && d.holding !== 'reference' && !(d.tables > 0) && arr(d.documents).length > 0;
const ORIGIN = [{ value: 'downloaded', label: t('datendetail.origin.downloaded') }, { value: 'derived', label: t('datendetail.origin.derived') }, { value: 'own', label: t('datendetail.origin.own') }];
const ORIGIN_LONG = { downloaded: t('datendetail.origin_long.downloaded'), derived: t('datendetail.origin_long.derived'), own: t('datendetail.origin_long.own') };
const REHYD = { running: t('datendetail.rehydrate.running'), done: t('datendetail.rehydrate.done'), failed: t('datendetail.rehydrate.failed') };
const tabsOf = (d) => (isText(d) ? TEXT_TABS : docsOnly(d) ? DOC_TABS : DATA_TABS).map((v) => TABS.find((x) => x.value === v));
const ACT = [['law', t('datendetail.act.law')], ['regulation', t('datendetail.act.regulation')], ['directive', t('datendetail.act.directive')], ['ordinance', t('datendetail.act.ordinance')],
  ['guideline', t('datendetail.act.guideline')], ['standard', t('datendetail.act.standard')], ['terms', t('datendetail.act.terms')], ['policy', t('datendetail.act.policy')], ['other', t('datendetail.act.other')]];
const TOOLS = {
  show: t('datendetail.tool.show'), preview: t('datendetail.tab.preview'), query: t('datendetail.tab.query'), update: t('datendetail.tool.update'), path: t('datendetail.tool.path'), search_hit: t('datendetail.tool.search_hit'),
  ask_hit: t('datendetail.tool.ask_hit'), portal_view: t('datendetail.tool.portal_view'), portal_preview: t('datendetail.tool.portal_preview'), portal_query: t('datendetail.tool.portal_query'),
  cli_show: t('datendetail.tool.cli_show'), cli_preview: t('datendetail.tool.cli_preview'), cli_query: t('datendetail.tool.cli_query') };
const LIFE = [{ value: 'active', label: t('datendetail.life.active') }, { value: 'superseded', label: t('datendetail.life.superseded_label') }, { value: 'withdrawn', label: t('datendetail.life.withdrawn_label') }];
const LOC = { ok: ['ok', t('datendetail.loc.ok')], missing: ['danger', t('datendetail.loc.missing')], changed: ['warn', t('datendetail.loc.changed')] };
const TABLE_LIST_MAX = 200;
const LIN_MAX = 9;

export function render(root, ctx, ref, alive) {
  const back = el('a.dk-back', { href: '#daten' }, t('datendetail.head.back_catalog'));
  const head = el('header.dk-sb');
  const edit = el('div.dk-edit', { hidden: true });
  const tabsBox = el('div.dk-dtabs');
  const body = el('div.dk-tabbody');
  root.append(el('p', back), head, edit, tabsBox, body);
  let d = null;
  let cat = null;
  let tab = TABS.find((x) => x.value === hp().get('t'))?.value ?? 'ueberblick';
  let tableIdx = 0;
  let editing = false;
  let fassung = null;   // Reiter „Fassungen“: gewählte Fassung (Nummer)
  const linOpen = new Set();   // Stammbaum: ausgeklappte Spalten
  const built = new Map();   // Reiter → bereits gebauter Inhalt (bleibt beim Hin- und Herwechseln erhalten)

  async function load() {
    put(head, el('div.dk-skel', el('div.dk-skel__card')));
    try {
      d = await api(`?ref=${encodeURIComponent(ref)}`);      // Kennung (slug) oder Nummer
      if (!alive()) return;
      if (!tabsOf(d).some((x) => x.value === tab)) tab = isText(d) && tab === 'versionen' ? 'fassungen' : 'ueberblick';
      built.clear();
      draw();
      loadCatalog().then((c) => { if (!alive()) return; cat = c; if (tab === 'herkunft' || editing) { built.delete(tab); showTab(tab); } }).catch(() => {});
    } catch (e) { put(head, el('div.alert.alert--error', e.message)); }
  }

  async function save(changes, msg) {
    try {
      d = await api(`/${d.id}`, { action: 'update', changes });
      dropCatalog();
      ctx.toast(msg ?? t('datendetail.toast.saved'));
      built.clear(); draw();
    } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 6000); }
  }

  function draw() {
    drawHead();
    if (editing) drawEdit();
    const seg = segmented(tabsOf(d).map((x) => ({ ...x, count: tabCount(x.value) })), tab, (v) => showTab(v), t('datendetail.tab.aria'));
    seg.el.classList.add('dk-dtabs__seg');
    put(tabsBox, seg.el);
    showTab(tab);
  }

  function tabCount(tv) {
    if (tv === 'spalten') return d.tables > 1 ? fmt.int(d.tables) : undefined;
    if (tv === 'versionen' || tv === 'fassungen') return arr(d.versions).length > 1 ? String(arr(d.versions).length) : undefined;
    if (tv === 'verwendung') { const n = (d.uses?.d30 ?? 0); return n ? String(n) : undefined; }
    return undefined;
  }

  function showTab(v) {
    tab = v;
    const p = hp(); p.set('d', ref);
    if (v === 'ueberblick') p.delete('t'); else p.set('t', v);
    const h = `#daten?${p}`;
    if (location.hash !== h) history.replaceState(null, '', h);
    if (!built.has(v)) built.set(v, buildTab(v));
    put(body, built.get(v));
  }

  function buildTab(v) {
    try {
      return { ueberblick: overview, spalten: tablesTab, vorschau: previewTab, abfrage: queryTab, herkunft: provenanceTab,
        versionen: versionsTab, verwendung: usageTab, dateien: filesTab, fassungen: fassungenTab }[v]();
    } catch (e) { return el('div.alert.alert--error', t('datendetail.error.tab', { msg: e.message })); }
  }

  // ---------------------------------------------------------------- Kopf (Steckbrief)
  function drawHead() {
    const editB = el('button.btn', { type: 'button', 'aria-pressed': String(editing) }, editing ? t('datendetail.head.edit_close') : t('common.action.edit'));
    editB.addEventListener('click', () => { editing = !editing; edit.hidden = !editing; drawHead(); if (editing) { drawEdit(); edit.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } });
    const ver = el('button.btn', { type: 'button' }, isText(d) ? t('datendetail.head.new_text_version') : t('datendetail.head.new_version'));
    ver.addEventListener('click', () => uploadDialog(ctx, d, () => load()));
    const again = el('button.btn', { type: 'button' }, t('datendetail.head.redescribe'));
    again.addEventListener('click', async () => { try { await api(`/${d.id}`, { action: 'redescribe' }); ctx.toast(t('datendetail.toast.redescribe_queued')); } catch (e) { ctx.toast(e.message, 5000); } });
    const req = d.holding === 'evicted' ? el('button.btn.btn--primary', { type: 'button', disabled: d.rehydrate?.state === 'running',
      title: t('datendetail.head.rehydrate_title') },
    d.rehydrate?.state === 'running' ? t('datendetail.head.rehydrate_running') : t('datendetail.head.rehydrate')) : null;
    req?.addEventListener('click', async () => {
      try { await api(`/${d.id}`, { action: 'rehydrate' }); ctx.toast(t('datendetail.toast.rehydrate_started'), 6000); load(); } catch (e) { ctx.toast(t('datendetail.error.not_requested', { msg: e.message }), 6000); }
    });
    const del = el('button.btn', { type: 'button' }, d.removed_at ? t('common.action.restore') : t('common.action.delete'));
    del.addEventListener('click', async () => {
      if (!d.removed_at && !await confirmDialog({ title: t('datendetail.confirm.delete_title'), text: t('datendetail.confirm.delete_text', { title: d.title }), confirmLabel: t('common.action.delete') })) return;
      try { await api(`/${d.id}`, { action: d.removed_at ? 'restore' : 'remove' }); dropCatalog(); ctx.toast(d.removed_at ? t('datendetail.toast.restored') : t('datendetail.toast.deleted')); load(); } catch (e) { ctx.toast(e.message, 5000); }
    });
    const [py0, py1] = d.period ? periodYears(d.period) : [null, null];
    const brief = { ...d, period_from: d.period_from ?? py0, period_to: d.period_to ?? py1, inputs_n: arr(d.inputs).length };
    const main = arr(d.tables_detail).reduce((a, x) => (!a || (x.rows ?? 0) > (a.rows ?? 0) ? x : a), null);
    const cols = d.columns_max != null || main ? (main ? arr(main.columns).length : d.columns) : d.columns;
    const inForce = d.in_force ? arr(d.versions).find((v) => v.n === d.in_force.n) ?? d.in_force : null;
    const goFassung = (e) => { e.preventDefault(); fassung = inForce.n; built.delete('fassungen'); tab = 'fassungen'; draw(); };
    const nVer = arr(d.versions).length;
    const visText = d.visibility === 'internal' ? t('datendetail.facts.vis_internal') : t('datendetail.facts.vis_public');
    const lastUsed = d.uses?.last ? `${fmt.ago(sqlDate(d.uses.last))}` : d.uses ? t('datendetail.facts.never') : '–';
    const facts = isText(d) ? kids(
      [t('datendetail.facts.identifier'), d.identifier || '–'],
      [t('datendetail.facts.jurisdiction'), d.jurisdiction || '–'],
      [t('datendetail.facts.act_type'), LABELS.act_type[d.act_type] ?? d.act_type ?? '–'],
      [t('datendetail.facts.issuer'), d.issuer || d.publisher || '–'],
      [t('datendetail.facts.in_force'), inForce ? el('span.dk-facts__in', el('a', { href: '#', on: { click: goFassung } }, inForce.version_label || t('datendetail.facts.text_version_n', { n: inForce.n })),
        el('span.dk-facts__sub', validity(inForce))) : t('datendetail.facts.none_today')],
      [t('datendetail.tab.text_versions'), nVer > 1 ? t('datendetail.facts.versions_since', { n: nVer, date: fmt.date(arr(d.versions).map((v) => v.valid_from).filter(Boolean).sort()[0]) }) : `${nVer}`],
      [t('datendetail.facts.license'), d.license || '–'],
      [t('datendetail.facts.visibility'), visText],
      [t('datendetail.facts.last_used'), lastUsed]) : kids(
      [t('datendetail.facts.publisher'), d.publisher || '–'],
      [t('datendetail.facts.license'), d.license || '–'],
      [t('datendetail.facts.period'), periodText(brief) || '–'],
      [t('datendetail.facts.region'), d.geo || arr(d.tags?.region).map((r) => r.toUpperCase()).join(', ') || '–'],
      [t('datendetail.facts.extent'), d.holding === 'reference' ? t('datendetail.facts.reference') : docsOnly(d) ? t('datendetail.count.documents', { n: fmt.int(arr(d.documents).length), count: arr(d.documents).length }) : kids(t('datendetail.count.rows', { n: fmt.int(d.rows), count: d.rows }), d.tables > 1 ? t('datendetail.count.tables', { n: fmt.int(d.tables) }) : t('datendetail.count.one_table'), cols != null ? (d.tables > 1 ? t('datendetail.count.columns_largest', { n: fmt.int(cols), count: cols }) : t('datendetail.count.columns', { n: fmt.int(cols), count: cols })) : null).join(' · ')],
      [t('datendetail.facts.size'), d.holding === 'reference' ? fmt.bytes(d.location?.bytes) : d.holding === 'evicted' ? t('datendetail.facts.evicted', { size: fmt.bytes(d.bytes) }) : fmt.bytes(d.bytes)],
      [t('datendetail.facts.origin'), d.origin ? (d.origin_source === 'inferred' ? t('datendetail.facts.origin_inferred', { origin: LABELS.origin?.[d.origin] ?? d.origin }) : `${LABELS.origin?.[d.origin] ?? d.origin}`) : '–'],
      [t('datendetail.facts.version'), arr(d.versions)[0]?.created_at ? t('datendetail.facts.version_of', { n: d.version, date: fmt.date(sqlDate(arr(d.versions)[0].created_at)) }) : `${d.version}`],
      [t('datendetail.facts.visibility'), visText],
      [t('datendetail.facts.last_used'), lastUsed]);
    const cite = d.citation ? el('div.dk-cite',
      el('span.label', t('datendetail.cite.label')),
      el('p.dk-cite__text', d.citation),
      el('div.row', copyBtn(t('datendetail.cite.copy'), d.citation, t('datendetail.cite.copied')), d.citation_bibtex ? copyBtn(t('datendetail.cite.copy_bibtex'), d.citation_bibtex, t('datendetail.cite.copied_bibtex')) : null)) : null;
    const life = d.lifecycle === 'superseded' ? el('div.alert.dk-life-alert', glyph('arrow', t('datendetail.life.superseded_label'), 'warn'), el('span', t('datendetail.life.superseded'),
      d.successor ? el('span', tn('datendetail.life.by', { link: el('a', { href: `#daten?d=${d.successor.slug ?? d.successor.id}` }, `${d.successor.ref ?? `dataset:${d.successor.id}`} ${d.successor.title ?? ''}`) })) : d.superseded_by ? t('datendetail.life.by', { link: `dataset:${d.superseded_by}` }) : '',
      d.lifecycle_at ? t('datendetail.life.since', { date: fmt.date(sqlDate(d.lifecycle_at)) }) : '', d.lifecycle_note ? ` – ${d.lifecycle_note}` : '', t('datendetail.life.superseded_hint')))
      : d.lifecycle === 'withdrawn' ? el('div.alert.alert--error.dk-life-alert', el('span', t('datendetail.life.withdrawn'), d.lifecycle_at ? t('datendetail.life.on', { date: fmt.date(sqlDate(d.lifecycle_at)) }) : '', d.lifecycle_note ? ` – ${d.lifecycle_note}` : '', t('datendetail.life.withdrawn_hint')))
        : null;
    const pred = arr(d.predecessors ?? (d.predecessor ? [d.predecessor] : []));
    put(head,
      el('div.dk-sb__top', el('span.label', kids(t('datendetail.head.label'), d.ref, d.version > 1 ? t('datendetail.head.version', { n: d.version }) : null).join(' · ')),
        el('div.row.dk-sb__actions', req, editB, ver, again, del)),
      el('h1.dk-sb__title', d.title),
      el('div.dk-badges', badges(brief, cat)),
      life,
      d.notice && !life ? el('div.alert.alert--info', d.notice) : null,
      d.rehydrate ? el(`div.alert${d.rehydrate.state === 'failed' ? '.alert--error' : '.alert--info'}`, `${REHYD[d.rehydrate.state] ?? d.rehydrate.state}`,
        d.rehydrate.started ? t('datendetail.rehydrate.started', { time: fmt.dateTime(sqlDate(d.rehydrate.started)) }) : '',
        d.rehydrate.result ? t('datendetail.rehydrate.result', { result: d.rehydrate.result === 'identical' ? t('datendetail.rehydrate.identical') : d.rehydrate.result === 'new_version' ? t('datendetail.rehydrate.new_version') : d.rehydrate.result }) : '',
        d.rehydrate.error ? ` – ${d.rehydrate.error}` : '') : null,
      pred.length ? el('p.small.muted', tn('datendetail.head.successor_of', { list: pred.map((x, i) => el('span', i ? ', ' : '', el('a', { href: `#daten?d=${x.slug ?? x.id}` }, x.ref ?? `dataset:${x.id}`))) })) : null,
      el('dl', { class: isText(d) ? 'dk-facts dk-facts--text' : 'dk-facts' }, facts.map(([k, v]) => el('div', el('dt', k), el('dd', { title: typeof v === 'string' ? v : null }, v)))),
      projectsLine(),
      cite,
      d.status === 'failed' ? el('div.alert.alert--error', t('datendetail.error.describe_failed', { msg: d.error ?? '' })) : null);
    // aus einem Projekt geöffnet (#daten?d=…&p=<projekt>): zurück zum Projekt, sonst zum Katalog
    const fromP = hp().get('p');
    if (fromP) {
      const pr = arr(d.projects).find((x) => x.project === fromP);
      back.href = `#folien?p=${encodeURIComponent(fromP)}`;
      back.textContent = `← ${pr?.title || fromP}`;
    } else { back.href = lastCatalog(); back.textContent = t('datendetail.head.back_catalog'); }
  }

  // ---------------------------------------------------------------- Projekte (Daten in Projekten)
  /** „Projekte“: in welchen Projekten der Datensatz erscheint (Seitenleiste, unter den Foliensätzen) – zuordnen, entfernen. */
  function projectsLine() {
    const ps = arr(d.projects);
    const chips = ps.map((x) => {
      const rm = el('button.dk-pchip__x', { type: 'button', 'aria-label': t('datendetail.projects.remove_aria', { name: x.title || x.project }), title: t('datendetail.projects.remove_title') }, '×');
      rm.addEventListener('click', () => assignTo(x.project, 'unassign'));
      return el('span.dk-pchip', el('a.dk-pchip__link', { href: `#folien?p=${encodeURIComponent(x.project)}`, title: x.title ? `${x.title} (${x.project})` : x.project },
        icon('ic-folder', 'dk-pchip__ic'), el('span', x.title || x.project)), rm);
    });
    const open = el('button.btn.btn--small.btn--ghost', { type: 'button' }, t('datendetail.projects.assign_open'));
    const form = el('div.dk-passign', { hidden: true });
    open.addEventListener('click', async () => {
      open.style.display = 'none'; form.hidden = false;
      const known = await projectList();
      const have = new Set(ps.map((x) => x.project));
      const inp = el('input.input.dk-passign__in', { type: 'text', list: 'dk-proj-list', placeholder: t('datendetail.projects.input_placeholder'), 'aria-label': t('datendetail.projects.input_aria') });
      const list = el('datalist#dk-proj-list', known.filter((x) => !have.has(x.project)).map((x) => el('option', { value: x.project }, x.title || x.project)));
      const go = el('button.btn.btn--small.btn--primary', { type: 'button' }, t('datendetail.projects.assign'));
      const cancel = el('button.btn.btn--small', { type: 'button' }, t('common.action.cancel'));
      const submit = () => {
        const v = inp.value.trim();
        const byTitle = known.find((x) => (x.title || '').toLowerCase() === v.toLowerCase());
        if (v) assignTo(byTitle ? byTitle.project : v, 'assign'); else inp.focus();
      };
      go.addEventListener('click', submit);
      inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } if (e.key === 'Escape') cancel.click(); });
      cancel.addEventListener('click', () => { form.hidden = true; open.style.display = ''; open.focus(); });
      put(form, inp, list, go, cancel);
      inp.focus();
    });
    return el('div.dk-projects', el('span.dk-projects__label', t('datendetail.projects.label')),
      el('div.dk-projects__chips', chips.length ? chips : el('span.small.muted', t('datendetail.projects.none')), open, form));
  }

  async function assignTo(project, action) {
    try {
      d = await api(`/${d.id}`, { action, project });
      dropCatalog();
      ctx.toast(action === 'assign' ? t('datendetail.toast.assigned') : t('datendetail.toast.unassigned'));
      built.clear(); draw();
      ctx.refreshNav?.();
    } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 6000); }
  }

  function copyBtn(label, text, done) {
    const b = el('button.btn.btn--small', { type: 'button' }, label);
    b.addEventListener('click', async () => { ctx.toast(await copyText(text) ? done : t('datendetail.toast.copy_failed')); });
    return b;
  }

  // ---------------------------------------------------------------- Bearbeiten
  function field(key, label, multi, type) {
    const f = el(multi ? 'textarea.input.ds-field' : 'input.input.ds-field', { 'aria-label': label, placeholder: label, rows: multi ? 4 : undefined, type: multi ? undefined : (type ?? 'text') });
    f.value = (type === 'date' ? String(d[key] ?? '').slice(0, 10) : d[key]) ?? '';
    f.addEventListener('change', () => save({ [key]: f.value || null }, t('datendetail.toast.field_saved', { label })));
    return el('label.ds-row', el('span.label', label), f);
  }

  function drawEdit() {
    const title = el('input.input.ds-field', { value: d.title, 'aria-label': t('datendetail.edit.title') });
    title.addEventListener('change', () => { if (title.value.trim()) save({ title: title.value.trim() }, t('datendetail.toast.title_saved')); });
    const vis = segmented(VIS, d.visibility, (v) => save({ visibility: v }, t('datendetail.toast.visibility_saved')), t('datendetail.facts.visibility'));
    const fsel = el('select.input', { 'aria-label': t('datendetail.edit.frequency') }, FREQ.map(([v, l]) => el('option', { value: v }, l)));
    fsel.value = d.frequency ?? '';
    fsel.addEventListener('change', () => save({ frequency: fsel.value || null }, t('datendetail.toast.frequency_saved')));
    const nxt = el('input.input', { type: 'month', value: (d.next_expected ?? '').slice(0, 7), 'aria-label': t('datendetail.edit.next_edition') });
    nxt.addEventListener('change', () => save({ next_expected: nxt.value || null }, t('datendetail.toast.next_edition_saved')));
    const scope = d.version > 1 && !isText(d) ? segmented([{ value: 'version', label: t('datendetail.edit.scope_version') }, { value: 'merged', label: t('datendetail.edit.scope_merged') }],
      d.table_scope ? 'merged' : 'version', (v) => save({ table_scope: v }, v === 'merged' ? t('datendetail.toast.scope_merged') : t('datendetail.toast.scope_version')), t('datendetail.edit.tables')) : null;
    put(edit, el('div.dk-edit__grid',
      card({ title: t('datendetail.edit.description'), accent: t('datendetail.edit.description'), cls: 'dk-edit__card' },
        el('label.ds-row', el('span.label', t('datendetail.edit.title')), title),
        field('description', t('datendetail.edit.own_description'), true),
        field('sketch', t('datendetail.edit.sketch'), true),
        el('div.ds-row', el('span.label', t('datendetail.facts.visibility')), vis.el)),
      card({ title: t('datendetail.edit.source_card'), accent: t('datendetail.edit.source_accent'), cls: 'dk-edit__card' },
        el('div.ds-grid', field('publisher', t('datendetail.facts.publisher')), field('source_title', t('datendetail.edit.source_title')), field('url', t('datendetail.edit.url')), field('license', t('datendetail.facts.license')),
          field('published', t('datendetail.edit.published')), field('period', t('datendetail.facts.period')), field('geo', t('datendetail.facts.region')), field('project', t('datendetail.edit.project')))),
      card({ title: t('datendetail.tab.lineage'), accent: t('datendetail.tab.lineage'), cls: 'dk-edit__card', sub: t('datendetail.edit.lineage_sub') },
        el('div.ds-grid', field('retrieved_at', t('datendetail.edit.retrieved_at'), false, 'date'), field('script', t('datendetail.edit.script'))),
        field('update_hint', t('datendetail.edit.update_hint'), true),
        el('div.ds-row', el('span.label', d.origin_source === 'inferred' ? t('datendetail.edit.origin_inferred') : t('datendetail.facts.origin')),
          segmented(ORIGIN, d.origin_source === 'set' ? d.origin : null, (v) => save({ origin: v }, t('datendetail.toast.origin_saved')), t('datendetail.facts.origin')).el),
        scope ? el('div.ds-row', el('span.label', t('datendetail.edit.tables')), scope.el) : null),
      card({ title: t('datendetail.edit.editions_card'), accent: t('datendetail.edit.editions_accent'), cls: 'dk-edit__card', sub: t('datendetail.edit.editions_sub') },
        el('div.ds-grid', el('label.ds-row', el('span.label', t('datendetail.edit.frequency')), fsel), el('label.ds-row', el('span.label', t('datendetail.edit.next_expected')), nxt))),
      isText(d) ? textForm() : null,
      lifecycleForm()));
  }

  function textForm() {
    const sel = el('select.input', { 'aria-label': t('datendetail.facts.act_type') }, ACT.map(([v, l]) => el('option', { value: v }, l)));
    sel.value = d.act_type ?? 'other';
    sel.addEventListener('change', () => save({ act_type: sel.value }, t('datendetail.toast.act_type_saved')));
    return card({ title: t('datendetail.edit.text_card'), accent: t('datendetail.edit.text_accent'), cls: 'dk-edit__card', sub: t('datendetail.edit.text_sub') },
      el('div.ds-grid', field('identifier', t('datendetail.edit.identifier')), field('jurisdiction', t('datendetail.edit.jurisdiction')),
        el('label.ds-row', el('span.label', t('datendetail.facts.act_type')), sel), field('issuer', t('datendetail.facts.issuer'))));
  }

  function lifecycleForm() {
    let life = d.lifecycle ?? 'active';
    const succ = el('input.input', { type: 'text', list: 'dk-succ-list', placeholder: t('datendetail.life.successor_placeholder'), 'aria-label': t('datendetail.life.successor'), value: d.superseded_by ? `dataset:${d.superseded_by}${cat?.byId?.get(d.superseded_by) ? ` ${cat.byId.get(d.superseded_by).title}` : ''}` : '' });
    const list = el('datalist#dk-succ-list', arr(cat?.datasets).filter((x) => x.id !== d.id).slice(0, 400).map((x) => el('option', { value: `${x.ref} ${x.title}` })));
    const note = el('textarea.input.ds-field', { rows: 2, placeholder: t('datendetail.life.note_placeholder'), 'aria-label': t('datendetail.life.note') });
    note.value = d.lifecycle_note ?? '';
    const succRow = el('label.ds-row', el('span.label', t('datendetail.life.successor')), succ, list);
    const seg = segmented(LIFE, life, (v) => { life = v; succRow.hidden = v !== 'superseded'; }, t('datendetail.life.title'));
    succRow.hidden = life !== 'superseded';
    const go = el('button.btn.btn--primary', { type: 'button' }, t('datendetail.life.save'));
    go.addEventListener('click', () => {
      const changes = { lifecycle: life, lifecycle_note: note.value.trim() || null };
      if (life === 'superseded') {
        const m = succ.value.match(/dataset:(\d+)/) ?? succ.value.match(/^\s*(\d+)\s*$/);
        const byTitle = !m ? arr(cat?.datasets).find((x) => x.title === succ.value.trim()) : null;
        const id = m ? Number(m[1]) : byTitle?.id;
        if (!id || id === d.id) { ctx.toast(t('datendetail.toast.pick_successor'), 5000); succ.focus(); return; }
        changes.superseded_by = id;
      } else changes.superseded_by = null;
      save(changes, t('datendetail.toast.lifecycle_saved'));
    });
    return card({ title: t('datendetail.life.title'), accent: t('datendetail.life.title'), cls: 'dk-edit__card', sub: t('datendetail.life.sub') },
      seg.el, succRow, el('label.ds-row', el('span.label', t('datendetail.life.note')), note), el('div.row', go));
  }

  // ---------------------------------------------------------------- Überblick
  function overview() {
    const tags = Object.entries(d.tags ?? {}).flatMap(([f, vs]) => arr(vs).map((v) => el('span.ds-chip.ds-chip--tag', { title: { industry: t('datendetail.overview.tag_industry'), topic: t('datendetail.overview.tag_topic'), region: t('datendetail.facts.region') }[f] ?? f }, v)));
    const about = card({ title: t('datendetail.edit.description'), accent: t('datendetail.edit.description'), sub: d.described_at ? t('datendetail.overview.described_sub', { time: fmt.dateTime(sqlDate(d.described_at)) }) : null },
      ...kids(d.summary_de || d.summary ? el('p.dk-lead', d.summary_de || d.summary) : el('p.muted', d.status === 'new' ? t('datendetail.overview.describing') : t('datendetail.overview.no_summary')),
        d.description ? el('div.dk-own', el('span.label', t('datendetail.overview.own_description')), el('p', d.description)) : null,
        d.unit_of_observation ? el('p.small', el('strong', t('datendetail.overview.row_is')), d.unit_of_observation) : null,
        arr(d.keywords).length ? el('div', el('span.label', t('datendetail.overview.keywords')), el('div.ds-kw', arr(d.keywords).map((k) => el('span.ds-chip', k)))) : null,
        tags.length ? el('div', el('span.label', t('datendetail.overview.vocab')), el('div.ds-kw', tags)) : null,
        d.note ? el('p.small.muted', el('strong', t('datendetail.overview.note')), d.note) : null));
    const ok = el('button.btn.btn--small', { type: 'button' }, t('datendetail.overview.checked_today'));
    ok.addEventListener('click', async () => {
      try { d = await api(`/${d.id}`, { action: 'checked' }); dropCatalog(); ctx.toast(d.next_expected ? t('datendetail.toast.checked_next', { next: d.next_expected }) : t('datendetail.toast.checked')); built.clear(); draw(); }
      catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 6000); }
    });
    const ed = card({ title: t('datendetail.edit.editions_card'), accent: t('datendetail.edit.editions_accent') },
      ...kids(d.update_due ? el('p', badge(DUE[d.update_due], d.update_due === 'overdue' ? 'danger' : 'warn')) : null,
        dl([[t('datendetail.edit.frequency'), LABELS.frequency[d.frequency ?? 'none']], [t('datendetail.edit.next_edition'), d.next_expected ?? '–'],
          [t('datendetail.overview.last_checked'), d.last_checked ? fmt.date(d.last_checked) : t('datendetail.facts.never')],
          [t('datendetail.overview.series'), arr(d.tracker_series).length ? arr(d.tracker_series).join(', ') : '–']]),
        d.update_hint ? el('p.small.dk-hint', d.update_hint) : null,
        d.frequency ? el('div.row', ok, el('span.small.muted', t('datendetail.overview.checked_hint'))) : el('p.small.muted', t('datendetail.overview.no_frequency'))));
    const xw = d.crosswalk;
    const systems = arr(d.code_systems);
    const links = xw || systems.length || d.stale ? card({ title: t('datendetail.codes.title'), accent: t('datendetail.codes.title') },
      ...kids(d.stale ? el('p.small', badge(t('datendetail.codes.stale'), 'warn'), t('datendetail.codes.stale_text')) : null,
        xw ? el('div', el('span.label', t('datendetail.codes.crosswalk')), arr(xw.pairs).map((p) => el('div.small', `${p.from_system}${p.from_version ? ` (${p.from_version})` : ''} → ${p.to_system}${p.to_version ? ` (${p.to_version})` : ''}${p.rows != null ? ` · ${t('datendetail.count.rows', { n: fmt.int(p.rows), count: p.rows })}` : ''}`)),
          el('div.small.muted', kids(xw.method ? t('datendetail.codes.method', { method: xw.method }) : null, xw.quality ? t('datendetail.codes.quality', { quality: xw.quality }) : null, xw.valid_from || xw.valid_to ? t('datendetail.codes.valid', { from: xw.valid_from ?? '…', to: xw.valid_to ?? '…' }) : null).join(' · '))) : null,
        systems.length ? el('div', el('span.label', t('datendetail.codes.systems')), el('div.ds-kw', systems.map((x) => el('span.ds-chip.ds-chip--tag', x)))) : null)) : null;
    return el('div.dk-ov', about, el('div.dk-ov__side', ed, links));
  }

  // ---------------------------------------------------------------- Tabellen und Spalten
  function tablesTab() {
    const tabs = arr(d.tables_detail);
    if (d.holding === 'reference') return card({}, emptyNote(t('datendetail.tables.reference')));
    if (!tabs.length) return card({}, emptyNote(t('datendetail.tables.none')));
    const prof = el('div.dk-prof');
    const wrap = el('div', { class: tabs.length > 1 ? 'dk-tt' : 'dk-tt dk-tt--one' });
    if (tabs.length > 1) {
      const q = el('input.input', { type: 'search', placeholder: tabs.length > 20 ? t('datendetail.tables.search_many', { n: fmt.int(tabs.length) }) : t('datendetail.tables.search'), 'aria-label': t('datendetail.tables.search_aria') });
      const ul = el('ul.dk-tt__list', { role: 'listbox', 'aria-label': t('datendetail.tables.list_aria') });
      const more = el('p.small.muted');
      const index = tabs.map((x) => `${x.table} ${x.file} ${arr(x.columns).map((c) => c.name).join(' ')}`.toLowerCase());
      const drawList = () => {
        const words = q.value.toLowerCase().split(/\s+/).filter(Boolean);
        const hits = [];
        for (let i = 0; i < tabs.length; i++) if (words.every((w) => index[i].includes(w))) hits.push(i);
        put(ul, ...hits.slice(0, TABLE_LIST_MAX).map((i) => {
          const tb = tabs[i];
          const li = el('li', { role: 'option', 'aria-selected': String(i === tableIdx), tabindex: '0' },
            el('span.dk-tt__name', { title: tb.table }, tb.table), el('span.dk-tt__meta', `${compact(tb.rows)} × ${arr(tb.columns).length}`));
          const pick = () => { tableIdx = i; built.delete('vorschau'); drawList(); drawProfile(); };
          li.addEventListener('click', pick);
          li.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
          return li;
        }));
        more.textContent = hits.length > TABLE_LIST_MAX ? t('datendetail.tables.hits_capped', { n: fmt.int(hits.length), max: TABLE_LIST_MAX }) : t('datendetail.tables.hits', { n: fmt.int(hits.length), total: fmt.int(tabs.length) });
      };
      let tmr;
      q.addEventListener('input', () => { clearTimeout(tmr); tmr = setTimeout(drawList, 120); });
      drawList();
      wrap.append(el('div.dk-tt__side', q, more, ul));
    }
    wrap.append(prof);
    function drawProfile() {
      const tb = tabs[Math.min(tableIdx, tabs.length - 1)];
      const cols = arr(tb.columns);
      const filt = el('input.input.dk-colq', { type: 'search', placeholder: t('datendetail.tables.column_search'), 'aria-label': t('datendetail.tables.column_search') });
      const tbody = el('tbody');
      const fill = () => {
        const w = filt.value.toLowerCase();
        put(tbody, ...cols.filter((c) => !w || `${c.name} ${c.meaning ?? ''}`.toLowerCase().includes(w)).map((c) => colRow(c, tb)));
      };
      filt.addEventListener('input', fill);
      fill();
      put(prof, card({ title: tb.table, sub: `${tb.file}${tb.table !== tb.file ? ` · ${t('datendetail.tables.table_name', { name: tb.table })}` : ''} · ${t('datendetail.count.rows', { n: fmt.int(tb.rows), count: tb.rows })} · ${t('datendetail.count.columns', { n: fmt.int(cols.length), count: cols.length })} · ${fmt.bytes(tb.bytes)}${tb.sampled ? ` · ${t('datendetail.tables.sampled', { n: fmt.int(tb.sampled), count: tb.sampled })}` : ''}`, cls: 'dk-prof__card' },
        cols.length > 12 ? filt : null,
        el('div.table-wrap', el('table.table.table--compact.dk-cols',
          el('thead', el('tr', [t('datendetail.cols.column'), t('datendetail.cols.type'), t('datendetail.cols.meaning'), t('datendetail.cols.empty'), t('datendetail.cols.distinct'), t('datendetail.cols.distribution')].map((h, i) => el('th', { class: i === 3 || i === 4 ? 'num' : null, scope: 'col' }, h)))), tbody))));
    }
    drawProfile();
    return wrap;
  }

  function colRow(c, tb) {
    return el('tr',
      el('td.dk-cols__name', el('strong', c.name), c.code_system ? el('div', el('span.ds-chip.ds-chip--tag', { title: t('datendetail.cols.code_system') }, c.code_system)) : null),
      el('td.muted.small', c.type),
      el('td.dk-cols__mean', c.meaning ? c.meaning : el('span.muted', '–')),
      el('td.num', c.nulls_pct != null ? nullBar(c.nulls_pct) : '–'),
      el('td.num', fmt.int(c.distinct)),
      el('td.dk-cols__dist', distChart(c, tb)));
  }

  function nullBar(p) {
    const s = svgEl('svg', { class: 'dk-null', viewBox: '0 0 40 6', width: 40, height: 6, 'aria-hidden': 'true' },
      svgEl('rect', { x: 0, y: 0, width: 40, height: 6, rx: 2, class: 'dk-null__track' }),
      p > 0 ? svgEl('rect', { x: 0, y: 0, width: Math.max(1.5, (p / 100) * 40), height: 6, rx: 2, class: 'dk-null__bar' }) : null);
    return el('span.dk-nullcell', fmt.pct(p, 1), s);
  }

  /** Häufige Werte als kleine Balken, sonst Quartile (kleinster Wert, 25 %, Median, 75 %, grösster Wert) als Streifen. */
  function distChart(c, tb) {
    const top = arr(c.top).slice(0, 4);
    const num = (v) => (v === null || v === undefined || v === '' ? null : Number(v));
    const [mn, q1, q2, q3, mx] = [c.min, c.q25, c.q50, c.q75, c.max].map(num);
    if (c.q50 != null && [mn, q1, q2, q3, mx].every((v) => Number.isFinite(v)) && !(top.length && c.distinct <= 12)) {
      const W = 170, H = 22;
      const span = mx - mn || 1;
      const x = (v) => 4 + ((v - mn) / span) * (W - 8);
      const q = { min: c.min, q25: c.q25, q50: c.q50, q75: c.q75, max: c.max };
      const s = svgEl('svg', { class: 'dk-q', viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img',
        'aria-label': t('datendetail.dist.aria', q) },
      svgEl('line', { x1: x(mn), x2: x(mx), y1: 8, y2: 8, class: 'dk-q__whisk' }),
      svgEl('rect', { x: x(q1), y: 3, width: Math.max(2, x(q3) - x(q1)), height: 10, rx: 2, class: 'dk-q__box' }),
      svgEl('line', { x1: x(q2), x2: x(q2), y1: 2, y2: 14, class: 'dk-q__med' }),
      svgEl('text', { x: 2, y: H - 1, class: 'dk-q__t' }, short(c.min)), svgEl('text', { x: W - 2, y: H - 1, 'text-anchor': 'end', class: 'dk-q__t' }, short(c.max)));
      s.addEventListener('mousemove', (e) => tip(e, [t('datendetail.cols.distribution'), `${t('datendetail.dist.tip', q)}${c.avg != null ? t('datendetail.dist.tip_avg', { avg: fmt.num2(Number(c.avg)) }) : ''}`]));
      s.addEventListener('mouseleave', hideTip);
      return s;
    }
    if (top.length) {
      const max = Math.max(...top.map((x) => x[1] ?? 0), 1);
      const rows = tb?.rows || max;
      return el('div.dk-top', top.map(([v, n]) => el('div.dk-top__row', { title: `${v}: ${fmt.int(n)} (${fmt.pct((n / rows) * 100, 1)})` },
        el('span.dk-top__v', v === null ? t('datendetail.dist.empty_value') : String(v)),
        el('span.dk-top__b', el('span', { style: { width: `${Math.max(2, (n / max) * 100)}%` } })),
        el('span.dk-top__n', compact(n)))));
    }
    if (c.min != null || c.max != null) return el('span.small.muted', `${short(c.min)} … ${short(c.max)}`);
    return el('span.small.muted', arr(c.examples).slice(0, 3).join(' · ') || '–');
  }
  const short = (v) => { const s = String(v ?? ''); const n = Number(s); return s.length > 14 ? (Number.isFinite(n) ? compact(n) : `${s.slice(0, 13)}…`) : s; };

  // ---------------------------------------------------------------- Vorschau (lädt erst jetzt)
  function previewTab() {
    const tabs = arr(d.tables_detail);
    if (d.holding === 'reference') return card({}, emptyNote(t('datendetail.preview.reference', { path: d.location?.path ?? t('datendetail.ref.your_path') })));
    if (!tabs.length) return card({}, emptyNote(t('datendetail.empty.no_table')));
    const tb = tabs[Math.min(tableIdx, tabs.length - 1)];
    const ev = tb.evicted ? el('div.alert.alert--info', t('datendetail.preview.evicted', { sample: fmt.int(tb.sample_rows ?? 0), rows: fmt.int(tb.rows), count: tb.rows })) : null;
    const grid = el('div.ds-grid-prev');
    const pager = el('div.row.ds-pager');
    const big = (tb.rows ?? 0) >= 5000000;      // Sortieren liest dann die ganze Tabelle auf dem Server (der Browser bekommt nur 100 Zeilen)
    let off = 0, order = null;
    async function page() {
      put(grid, el('p.small.muted', order && big ? t('datendetail.preview.sorting', { n: fmt.int(tb.rows), count: tb.rows }) : t('datendetail.state.loading')));
      try {
        const p = await api(`/${d.id}/preview?table=${tb.id}&offset=${off}&limit=100${order ? `&order=${encodeURIComponent(order)}` : ''}`);
        if (!alive()) return;
        const ths = p.columns.map((c) => {
          const th = el('th', { title: big ? t('datendetail.preview.sort_big', { n: fmt.int(tb.rows), count: tb.rows }) : t('datendetail.preview.sort') }, c, order?.startsWith(`${c}:`) ? (order.endsWith(':desc') ? ' ↓' : ' ↑') : '');
          th.addEventListener('click', () => { order = order === `${c}:asc` ? `${c}:desc` : `${c}:asc`; off = 0; page(); });
          return th;
        });
        put(grid, el('div.table-wrap.ds-scroll', el('table.table.table--compact.ds-data', el('thead', el('tr', el('th.muted', '#'), ...ths)),
          el('tbody', p.rows.map((r, i) => el('tr', el('td.muted.num', fmt.int(off + i + 1)), ...r.map((v) => el('td', { title: v == null ? '' : String(v) }, cell(v)))))))));
        const prev = el('button.btn.btn--small', { type: 'button', disabled: off === 0 }, t('datendetail.preview.prev'));
        const next = el('button.btn.btn--small', { type: 'button', disabled: off + 100 >= p.total }, t('datendetail.preview.next'));
        prev.addEventListener('click', () => { off = Math.max(0, off - 100); page(); });
        next.addEventListener('click', () => { off += 100; page(); });
        put(pager, prev, el('span.small.muted', t('datendetail.preview.range', { from: fmt.int(off + 1), to: fmt.int(Math.min(off + 100, p.total)), total: fmt.int(p.total), count: p.total })), next);
      } catch (e) { put(grid, el('p.small', t('datendetail.preview.failed', { msg: e.message }))); }
    }
    page();
    const pick = tabs.length > 1 ? el('p.small.muted', tn('datendetail.preview.pick', { table: el('strong', tb.table) })) : null;
    return card({ title: t('datendetail.tab.preview'), accent: t('datendetail.tab.preview'), sub: t('datendetail.preview.sub') }, ev, pick, pager, grid);
  }

  // ---------------------------------------------------------------- Abfrage
  function queryTab() {
    const tabs = arr(d.tables_detail);
    if (d.holding === 'reference') return card({}, emptyNote(t('datendetail.query.reference', { path: d.location?.path ?? t('datendetail.ref.your_path') })));
    if (d.holding === 'evicted') return card({}, emptyNote(t('datendetail.query.evicted')));
    if (!tabs.length) return card({}, emptyNote(t('datendetail.empty.no_table')));
    const ta = el('textarea.input.ds-sql', { rows: 5, spellcheck: 'false', 'aria-label': 'SQL' });
    const first = tabs[0];
    const cols = arr(first.columns).slice(0, 3).map((c) => `"${c.name}"`).join(', ');
    ta.value = `SELECT ${cols || '*'}, count(*) AS n\nFROM t\nGROUP BY ALL\nORDER BY n DESC\nLIMIT 20`;
    const go = el('button.btn.btn--primary', { type: 'button' }, t('datendetail.query.run'));
    const out = el('div.ds-qout');
    const run = async () => {
      go.disabled = true; put(out, el('p.small.muted', t('datendetail.query.running')));
      try {
        const r = await api(`/${d.id}/query`, { sql: ta.value });
        put(out, el('p.small.muted', t(r.truncated ? 'datendetail.query.rows_truncated' : 'datendetail.count.rows', { n: fmt.int(r.rows.length), count: r.rows.length })),
          el('div.table-wrap.ds-scroll', el('table.table.table--compact.ds-data', el('thead', el('tr', r.columns.map((c) => el('th', c)))),
            el('tbody', r.rows.map((row) => el('tr', row.map((v) => el('td', cell(v)))))))));
      } catch (e) { put(out, el('p.small.ds-err', e.message)); }
      go.disabled = false;
    };
    go.addEventListener('click', run);
    ta.addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); run(); } });
    const names = tabs.slice(0, 30).map((x) => x.table).join(', ') + (tabs.length > 30 ? t('datendetail.query.more_tables', { n: fmt.int(tabs.length - 30), count: tabs.length - 30 }) : '');
    return card({ title: t('datendetail.tab.query'), accent: t('datendetail.tab.query'), sub: t('datendetail.query.sub', { names }) },
      ta, el('div.row', go), out);
  }

  // ---------------------------------------------------------------- Herkunft
  function provenanceTab() {
    const lin = lineage();
    const ins = arr(d.inputs);
    const link = (x) => el('a', { href: `#daten?d=${String(x.ref).split(':')[1]}` }, `${x.ref} ${x.title ?? ''}`);
    const originText = (o) => (d.origin_source === 'inferred' ? t('datendetail.prov.origin_inferred', { origin: o, reason: d.origin_reason ?? '' }) : o);
    const facts = dl(kids(
      [t('datendetail.prov.source'), d.source_title || '–'], [t('datendetail.facts.publisher'), d.publisher || '–'],
      ['URL', d.url ? el('a', { href: d.url, target: '_blank', rel: 'noopener' }, d.url) : '–'],
      [t('datendetail.facts.license'), d.license || '–'], [t('datendetail.edit.published'), d.published || '–'],
      [t('datendetail.edit.retrieved_at'), d.retrieved_at ? fmt.date(sqlDate(d.retrieved_at)) : '–'],
      [t('datendetail.prov.script'), d.script ? el('code.dk-code', d.script) : '–'],
      [t('datendetail.edit.editions_card'), d.update_hint ? el('span.dk-hint', d.update_hint) : '–'],
      [t('datendetail.facts.origin'), d.origin ? originText(ORIGIN_LONG[d.origin] ?? d.origin) : '–'],
      [t('datendetail.prov.recipe'), d.recipe_ok ? kids(arr(d.recipe?.download_urls).length ? t('datendetail.prov.recipe_links', { n: arr(d.recipe.download_urls).length, count: arr(d.recipe.download_urls).length }) : null,
        d.recipe?.command ? t('datendetail.prov.recipe_command') : null, d.recipe?.script ? t('datendetail.prov.script') : null, arr(d.recipe?.source_urls).length ? t('datendetail.prov.recipe_source_url') : null,
        d.recipe?.expected_checksums ? t('datendetail.prov.recipe_checksums', { n: d.recipe.expected_checksums, count: d.recipe.expected_checksums }) : null).join(' · ') : t('datendetail.prov.recipe_none')],
      d.holding === 'evicted' ? [t('datendetail.prov.evicted_at'), fmt.dateTime(sqlDate(d.evicted_at))] : null,
      [t('datendetail.prov.created'), `${fmt.dateTime(sqlDate(d.created_at))}${d.created_by ? ` · ${d.created_by}` : ''}`]));
    return el('div.dk-prov',
      card({ title: t('datendetail.prov.tree_title'), accent: t('datendetail.prov.tree_title'), sub: t('datendetail.prov.tree_sub') }, lin),
      el('div.dk-ov',
        card({ title: t('datendetail.prov.facts_title'), accent: t('datendetail.prov.facts_accent') }, facts),
        ins.length ? card({ title: t('datendetail.prov.inputs_title'), accent: t('datendetail.prov.inputs_accent') },
          el('ul.dk-life__list', ins.map((x) => el('li', link(x), el('div.small.muted', t('datendetail.head.version', { n: x.version }),
            x.stale ? el('span', ' ', badge(t('datendetail.prov.newer_version', { n: x.current_version }), 'warn')) : null,
            x.visibility === 'internal' ? el('span', ' ', badge(t('common.visibility.internal'), 'warn')) : null,
            x.evicted ? el('span', ' ', badge(t('datendetail.prov.input_evicted'), 'accent')) : null, x.note ? ` · ${x.note}` : ''))))) : null));
  }

  function lineage() {
    let L = d.lineage;
    if (!L || !arr(L.nodes).length) {      // ohne Server-Stammbaum: eine Stufe aus inputs / used_by
      const me = { ref: d.ref, title: d.title, depth: 0, visibility: d.visibility };
      const up = arr(d.inputs).map((x) => ({ ref: x.ref, title: x.title, depth: -1, visibility: x.visibility }));
      const down = arr(d.used_by).map((x) => ({ ref: x.ref, title: x.title, depth: 1 }));
      L = { nodes: [me, ...up, ...down], edges: [...up.map((x) => ({ from: x.ref, to: d.ref })), ...down.map((x) => ({ from: d.ref, to: x.ref }))] };
    }
    let nodes = arr(L.nodes);
    if (nodes.length <= 1) return emptyNote(t('datendetail.lineage.none'));
    const depths = [...new Set(nodes.map((n) => n.depth))].sort((a, b) => a - b);
    // Lange Spalten (z. B. 48 Eingangsdatensätze) kürzen: die ersten LIN_MAX, dann ein Knoten „+ N weitere“ (Klick zeigt alle)
    const hidden = new Map();
    let edges = arr(L.edges);
    const cols = new Map(depths.map((k) => {
      const all = nodes.filter((n) => n.depth === k);
      if (k === 0 || all.length <= LIN_MAX || linOpen.has(k)) return [k, all];
      const keep = all.slice(0, LIN_MAX - 1);
      const more = { ref: `more:${k}`, title: t('datendetail.lineage.more', { n: all.length - keep.length, count: all.length - keep.length }), depth: k, more: true };
      for (const n of all.slice(LIN_MAX - 1)) hidden.set(n.ref, more.ref);
      return [k, [...keep, more]];
    }));
    if (hidden.size) {
      const seen = new Set();
      edges = edges.map((e) => ({ from: hidden.get(e.from) ?? e.from, to: hidden.get(e.to) ?? e.to }))
        .filter((e) => { const key = `${e.from}>${e.to}`; if (seen.has(key)) return false; seen.add(key); return true; });
    }
    nodes = [...cols.values()].flat();
    const NW = 180, NH = 40, GX = 40, GY = 10;
    const maxN = Math.max(...[...cols.values()].map((c) => c.length));
    const W = depths.length * NW + (depths.length - 1) * GX + 8;
    const H = maxN * (NH + GY) + 8;
    const pos = new Map();
    depths.forEach((k, ci) => {
      const list = cols.get(k);
      const off = (H - list.length * (NH + GY)) / 2;
      list.forEach((n, i) => pos.set(n.ref, { x: 4 + ci * (NW + GX), y: off + i * (NH + GY) + GY / 2, n }));
    });
    const s = svgEl('svg', { class: 'dk-lin', viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', 'aria-label': t('datendetail.lineage.aria') });
    for (const e of edges) {
      const a = pos.get(e.from), b = pos.get(e.to);
      if (!a || !b) continue;
      const x1 = a.x + NW, y1 = a.y + NH / 2, x2 = b.x, y2 = b.y + NH / 2, mx = (x1 + x2) / 2;
      s.append(svgEl('path', { d: `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2 - 4},${y2}`, class: 'dk-lin__edge', 'marker-end': 'url(#dk-arrow)' }));
    }
    s.prepend(svgEl('defs', {}, svgEl('marker', { id: 'dk-arrow', viewBox: '0 0 8 8', refX: 6, refY: 4, markerWidth: 7, markerHeight: 7, orient: 'auto' },
      svgEl('path', { d: 'M0,0 L8,4 L0,8 z', class: 'dk-lin__head' }))));
    for (const { x, y, n } of pos.values()) {
      const me = n.depth === 0;
      const max = 24;
      const title = String(n.title ?? '');
      if (n.more) {
        const g = svgEl('g', { class: 'dk-lin__node is-more', tabindex: '0', role: 'button' },
          svgEl('rect', { x, y, width: NW, height: NH, rx: 7 }), svgEl('text', { x: x + 10, y: y + 24, class: 'dk-lin__t' }, title));
        const open = () => { linOpen.add(n.depth); built.delete('herkunft'); showTab('herkunft'); };
        g.addEventListener('click', open);
        g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
        s.append(g);
        continue;
      }
      const g = svgEl(me ? 'g' : 'a', { class: `dk-lin__node${me ? ' is-me' : ''}${n.visibility === 'internal' ? ' is-internal' : ''}`, href: me ? null : `#daten?d=${String(n.ref).split(':')[1]}` },
        svgEl('title', {}, `${n.ref} ${title}${n.evicted ? ` – ${n.note ?? t('datendetail.lineage.evicted_note')}` : ''}`),
        svgEl('rect', { x, y, width: NW, height: NH, rx: 7 }),
        svgEl('text', { x: x + 10, y: y + 16, class: 'dk-lin__ref' }, `${n.ref}${n.visibility === 'internal' ? ` · ${t('common.visibility.internal')}` : ''}${n.evicted ? ` · ${t('datendetail.lineage.evicted')}` : ''}`),
        svgEl('text', { x: x + 10, y: y + 31, class: 'dk-lin__t' }, title.length > max ? `${title.slice(0, max - 1)}…` : title));
      s.append(g);
    }
    const lab = el('div.dk-lin__cols', depths.map((k) => el('span', { style: { width: `${NW}px` } }, k < 0 ? (k === -1 ? t('datendetail.lineage.col_inputs') : t('datendetail.lineage.col_inputs_of_inputs')) : k === 0 ? t('datendetail.lineage.col_self') : k === 1 ? t('datendetail.lineage.col_used_by') : t('datendetail.lineage.col_downstream'))));
    lab.style.gap = `${GX}px`;
    return el('div.dk-lin__wrap', lab, s);
  }

  // ---------------------------------------------------------------- Versionen
  function versionsTab() {
    const vs = arr(d.versions);
    if (!vs.length) return card({}, emptyNote(t('datendetail.versions.none')));
    const diff = (c) => {
      if (!c) return null;
      const items = [];
      if (arr(c.tables_added).length) items.push(el('li.dk-diff--add', t('datendetail.versions.tables_added', { n: arr(c.tables_added).length, count: arr(c.tables_added).length, list: `${arr(c.tables_added).slice(0, 6).join(', ')}${arr(c.tables_added).length > 6 ? ' …' : ''}` })));
      if (arr(c.tables_removed).length) items.push(el('li.dk-diff--del', t('datendetail.versions.tables_removed', { n: arr(c.tables_removed).length, count: arr(c.tables_removed).length, list: `${arr(c.tables_removed).slice(0, 6).join(', ')}${arr(c.tables_removed).length > 6 ? ' …' : ''}` })));
      for (const [tbl, cs] of Object.entries(c.columns_added ?? {})) items.push(el('li.dk-diff--add', t('datendetail.versions.columns_added', { table: tbl, cols: arr(cs).join(', ') })));
      for (const [tbl, cs] of Object.entries(c.columns_removed ?? {})) items.push(el('li.dk-diff--del', t('datendetail.versions.columns_removed', { table: tbl, cols: arr(cs).join(', ') })));
      if (c.rows_delta) items.push(el('li', { class: c.rows_delta > 0 ? 'dk-diff--add' : 'dk-diff--del' }, t('datendetail.versions.rows_delta', { sign: c.rows_delta > 0 ? '+' : '−', n: fmt.int(Math.abs(c.rows_delta)), count: Math.abs(c.rows_delta) })));
      return items.length ? el('ul.dk-diff', items) : el('p.small.muted', t('datendetail.versions.same'));
    };
    return card({ title: t('datendetail.tab.versions'), accent: t('datendetail.tab.versions'), sub: t('datendetail.versions.sub') },
      el('ol.dk-vers', vs.map((v, i) => el('li', { class: v.n === d.version ? 'is-current' : null },
        el('div.dk-vers__head', el('strong', t('datendetail.head.version', { n: v.n })), v.n === d.version ? badge(t('datendetail.versions.current'), 'accent') : null,
          el('span.small.muted', kids(fmt.dateTime(sqlDate(v.created_at)), v.created_by).join(' · '))),
        v.note ? el('p.small', v.note) : null,
        i < vs.length - 1 || v.changes ? diff(v.changes) : el('p.small.muted', t('datendetail.versions.first'))))));
  }

  // ---------------------------------------------------------------- Fassungen (Text mit Fassungen)
  function fassungenTab() {
    const vs = arr(d.versions).slice().reverse();          // älteste oben
    if (!vs.length) return card({}, emptyNote(t('datendetail.texts.none')));
    const cur = vs.find((v) => v.in_force)?.n ?? null;
    if (fassung === null || !vs.some((v) => v.n === fassung)) fassung = cur ?? vs[vs.length - 1].n;
    const panel = el('div.dk-fa__panel', { 'aria-live': 'polite' });
    const list = el('ol.dk-vers.dk-fa__list');
    const svgBox = timeline(vs, cur, (n) => select(n));
    function select(n) {
      fassung = n;
      for (const g of svgBox.querySelectorAll('.dk-fa__row')) g.classList.toggle('is-sel', Number(g.dataset.n) === n);
      for (const li of list.children) li.classList.toggle('is-sel', Number(li.dataset.n) === n);
      drawPanel();
    }
    function drawPanel() {
      const v = vs.find((x) => x.n === fassung);
      if (!v) { put(panel); return; }
      const files = arr(v.files);
      put(panel,
        el('div.dk-fa__phead', el('strong', v.version_label || t('datendetail.facts.text_version_n', { n: v.n })), v.in_force ? badge(t('datendetail.texts.in_force_today'), 'accent') : null),
        el('p.small.muted', kids(t('datendetail.facts.text_version_n', { n: v.n }), validity(v), v.published_at ? t('datendetail.texts.published', { date: fmt.date(v.published_at) }) : null,
          t('datendetail.texts.stored', { date: fmt.date(sqlDate(v.created_at)) })).join(' · ')),
        v.note ? el('p.small', v.note) : null,
        v.source_url ? el('p.small.dk-fa__src', tn('datendetail.texts.source', { link: el('a', { href: v.source_url, target: '_blank', rel: 'noopener' }, v.source_url) })) : null,
        files.length ? el('ul.ds-docs', files.map((f) => el('li', el('a', { href: f.download_url, download: '' }, f.file), el('span.small.muted', ` · ${f.format} · ${fmt.bytes(f.bytes)}`))))
          : el('p.small.muted', t('datendetail.texts.no_files')));
    }
    put(list, ...arr(d.versions).map((v) => el('li', { 'data-n': String(v.n), class: kids(v.in_force ? 'is-current' : null, v.n === fassung ? 'is-sel' : null).join(' ') || null },
      el('button.dk-fa__item', { type: 'button', on: { click: () => { select(v.n); panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } } },
        el('span.dk-vers__head', el('strong', t('datendetail.facts.text_version_n', { n: v.n })), v.in_force ? badge(t('datendetail.texts.in_force_today'), 'accent') : null, el('span.small.muted', validity(v))),
        v.version_label ? el('span.small', v.version_label) : null))));
    drawPanel();
    return el('div.dk-fa',
      card({ title: t('datendetail.tab.text_versions'), accent: t('datendetail.tab.text_versions'), sub: t('datendetail.texts.sub') },
        svgBox, panel),
      card({ title: t('datendetail.texts.all_title'), accent: t('datendetail.texts.all_accent') }, list));
  }

  /** Zeitleiste: je Fassung ein Balken von valid_from bis valid_to (offen: bis heute, mit Pfeil); die heute gültige hervorgehoben. */
  function timeline(vs, cur, onPick) {
    const DAY = 864e5;
    const day = (v) => (v ? Date.parse(`${String(v).slice(0, 10)}T00:00:00Z`) : null);
    const today = day(new Date().toISOString());
    const starts = vs.map((v) => day(v.valid_from)).filter((ms) => ms !== null);
    const ends = vs.map((v) => (v.valid_to ? day(v.valid_to) + DAY : today));
    let t0 = Math.min(...starts, today);
    let t1 = Math.max(...ends, today);
    const pad = Math.max((t1 - t0) * 0.04, 30 * DAY);
    t0 -= pad; t1 += pad * 2;
    // in Pixeln der Kartenbreite gezeichnet (nicht skaliert: die Schrift bleibt bei 1000 px lesbar); schmaler wird gescrollt
    const W = Math.max(560, Math.round((body.clientWidth || 940) - 52)), LW = 92, RW = 12, AX = 30, RH = 32, BH = 20;
    const H = AX + vs.length * RH + 6;
    const x = (ms) => LW + ((ms - t0) / (t1 - t0)) * (W - LW - RW);
    const s = svgEl('svg', { class: 'dk-fa__svg', viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'group', 'aria-label': t('datendetail.texts.timeline_aria', { n: vs.length, count: vs.length }) });
    const y0 = new Date(t0).getUTCFullYear();
    const y1 = new Date(t1).getUTCFullYear();
    const step = Math.max(1, Math.ceil((y1 - y0 + 1) / 10));
    for (let y = y0; y <= y1 + 1; y += step) {
      const ms = Date.UTC(y, 0, 1);
      if (ms < t0 || ms > t1) continue;
      s.append(svgEl('line', { x1: x(ms), x2: x(ms), y1: AX - 8, y2: H - 2, class: 'dk-fa__grid' }));
      if (x(ms) + 34 < W && Math.abs(x(ms) - x(today)) > 22) s.append(svgEl('text', { x: x(ms) + 4, y: AX - 12, class: 'dk-fa__tick' }, String(y)));
    }
    s.append(svgEl('line', { x1: x(today), x2: x(today), y1: 14, y2: H - 2, class: 'dk-fa__today' }),
      svgEl('text', { x: x(today), y: 10, 'text-anchor': 'middle', class: 'dk-fa__todayt' }, t('common.time.today')));
    vs.forEach((v, i) => {
      const y = AX + i * RH + (RH - BH) / 2;
      const a = day(v.valid_from);
      const open = !v.valid_to;
      const g = svgEl('g', { class: `dk-fa__row${v.n === cur ? ' is-current' : ''}${v.n === fassung ? ' is-sel' : ''}`, 'data-n': String(v.n), tabindex: '0', role: 'button',
        'aria-label': t(v.n === cur ? 'datendetail.texts.row_aria_current' : 'datendetail.texts.row_aria', { n: v.n, label: v.version_label ?? '', validity: validity(v) }) });
      g.append(svgEl('rect', { x: 0, y: AX + i * RH, width: W, height: RH, class: 'dk-fa__hit' }),
        svgEl('text', { x: 0, y: y + BH / 2 + 4, class: 'dk-fa__lab' }, t('datendetail.facts.text_version_n', { n: v.n })));
      if (a === null) {
        g.append(svgEl('text', { x: LW, y: y + BH / 2 + 4, class: 'dk-fa__none' }, t('datendetail.texts.no_validity')));
      } else {
        const xa = x(a);
        const xb = Math.max(x(open ? today : day(v.valid_to) + DAY), xa + 4);
        g.append(svgEl('rect', { x: xa, y, width: xb - xa, height: BH, rx: 3, class: 'dk-fa__bar' }));
        if (open) g.append(svgEl('path', { d: `M${xb + 2} ${y + 3} l8 ${BH / 2 - 3} l-8 ${BH / 2 - 3} z`, class: 'dk-fa__open' }));
        const lbl = `${fmt.date(v.valid_from)} – ${open ? t('common.time.today') : fmt.date(v.valid_to)}`;
        const tw = lbl.length * 6.6;                       // ungefähre Breite bei 11.5 px
        if (xb - xa > tw + 16) g.append(svgEl('text', { x: xa + 8, y: y + BH / 2 + 4, class: 'dk-fa__in' }, lbl));
        else if (xb + (open ? 14 : 6) + tw < W) g.append(svgEl('text', { x: xb + (open ? 14 : 6), y: y + BH / 2 + 4, class: 'dk-fa__out' }, lbl));
        else g.append(svgEl('text', { x: xa - 6, y: y + BH / 2 + 4, 'text-anchor': 'end', class: 'dk-fa__out' }, lbl));
      }
      g.addEventListener('click', () => onPick(v.n));
      g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick(v.n); } });
      g.addEventListener('mousemove', (e) => tip(e, [v.version_label || t('datendetail.facts.text_version_n', { n: v.n }), validity(v), t('datendetail.texts.tip_files', { n: arr(v.files).length, count: arr(v.files).length })]));
      g.addEventListener('mouseleave', hideTip);
      s.append(g);
    });
    return el('div.dk-fa__wrap', s);
  }

  // ---------------------------------------------------------------- Verwendung
  function usageTab() {
    const u = d.uses;
    const slides = arr(d.used_on_slides);
    const ub = arr(d.used_by);
    const parts = [];
    if (u) {
      const daily = arr(u.daily_90);
      parts.push(card({ title: t('datendetail.usage.title'), accent: t('datendetail.usage.title'), sub: t('datendetail.usage.sub') },
        el('div.dk-use__nums',
          el('div', el('span.label', t('datendetail.usage.total')), el('strong', fmt.int(u.total))),
          el('div', el('span.label', t('datendetail.usage.d30')), el('strong', fmt.int(u.d30))),
          el('div', el('span.label', t('datendetail.usage.last')), el('strong', u.last ? fmt.ago(sqlDate(u.last)) : t('datendetail.usage.never')))),
        daily.length ? spark(daily) : null,
        Object.keys(u.by_tool ?? {}).length ? toolBars(u.by_tool) : null,
        arr(u.recent).length ? el('div', el('span.label', t('datendetail.usage.recent')), el('ul.dk-recent', arr(u.recent).map((r) => el('li',
          el('span.dk-recent__ts', fmt.dateTime(sqlDate(r.ts))), el('span', TOOLS[r.tool] ?? r.tool), el('span.muted', kids(r.actor, r.project).join(' · ')))))) : null));
    } else parts.push(card({ title: t('datendetail.usage.title'), accent: t('datendetail.usage.title') }, el('p.small.muted', t('datendetail.usage.not_counted'))));
    parts.push(card({ title: t('datendetail.usage.slides_title'), accent: t('datendetail.usage.slides_accent'), sub: slides.length ? t('datendetail.usage.slides_sub', { n: slides.length, count: slides.length }) : null },
      slides.length ? el('ul.dk-life__list', slides.map((s) => el('li', el('a', { href: `#folien?p=${encodeURIComponent(String(s.ref ?? '').split('/')[0])}` }, s.title ?? s.ref), el('div.small.muted', s.ref ?? '')))) : el('p.small.muted', t('datendetail.usage.no_slides'))));
    if (Array.isArray(d.research)) {
      // Hypotheses and findings that use this dataset (GET /api/datasets/<id> → research [{ref, code, title, verdict, version}])
      const rs = d.research;
      parts.push(card({ title: t('datendetail.usage.research_title'), accent: t('datendetail.usage.research_accent'), sub: rs.length ? t('datendetail.usage.research_sub', { n: rs.length, count: rs.length }) : null },
        rs.length ? el('ul.dk-life__list.fo-dsuse', rs.map((x) => {
          const isF = String(x.ref ?? '').startsWith('finding:');
          const id = String(x.ref ?? '').split(':')[1] ?? x.id;
          return el('li', el('a', { href: isF ? `#forschung?f=${id}` : `#forschung?h=${id}` }, el('strong', x.code ?? x.ref), ' ', x.title ?? ''),
            el('div.row', isF ? el('span.fo-pill', t('datendetail.usage.finding')) : resultPill(x.verdict),
              x.version != null && x.version < d.version ? badge(t('datendetail.usage.uses_version', { n: x.version }), 'warn') : null));
        })) : el('p.small.muted', t('datendetail.usage.no_research'))));
    }
    parts.push(card({ title: t('datendetail.usage.downstream_title'), accent: t('datendetail.usage.downstream_accent') },
      ub.length ? el('ul.dk-life__list', ub.map((x) => el('li', el('a', { href: `#daten?d=${String(x.ref).split(':')[1]}` }, `${x.ref} ${x.title ?? ''}`),
        x.input_version < d.version ? el('div', badge(t('datendetail.usage.uses_version', { n: x.input_version }), 'warn')) : null))) : el('p.small.muted', t('datendetail.usage.no_downstream')),
      arr(d.tracker_series).length ? el('p.small', el('strong', t('datendetail.usage.series_label')), arr(d.tracker_series).join(', ')) : null));
    return el('div.dk-use', ...parts);
  }

  function spark(daily) {
    const W = 540, H = 56, n = 90;
    const map = new Map(daily.map(([day, v]) => [day, v]));
    const today = new Date();
    const days = Array.from({ length: n }, (_, i) => { const dt = new Date(today); dt.setDate(dt.getDate() - (n - 1 - i)); return dt.toISOString().slice(0, 10); });
    const vals = days.map((x) => map.get(x) ?? 0);
    const max = Math.max(1, ...vals);
    const bw = W / n;
    const s = svgEl('svg', { class: 'dk-spark', viewBox: `0 0 ${W} ${H + 14}`, preserveAspectRatio: 'none', role: 'img', 'aria-label': t('datendetail.usage.spark_aria', { max }) },
      svgEl('line', { x1: 0, x2: W, y1: H, y2: H, class: 'dk-spark__base' }),
      vals.map((v, i) => (v ? svgEl('rect', { x: i * bw + 0.5, y: H - (v / max) * (H - 4), width: Math.max(1, bw - 1), height: (v / max) * (H - 4), class: 'dk-spark__bar' }, svgEl('title', {}, `${fmt.date(days[i])}: ${v}`)) : null)),
      svgEl('text', { x: 0, y: H + 12, class: 'dk-spark__t' }, fmt.date(days[0])), svgEl('text', { x: W, y: H + 12, 'text-anchor': 'end', class: 'dk-spark__t' }, t('common.time.today')));
    return el('div', el('span.label', t('datendetail.usage.spark_label')), s);
  }

  function toolBars(by) {
    const items = Object.entries(by).sort((a, b) => b[1] - a[1]);
    const max = Math.max(1, ...items.map((x) => x[1]));
    return el('div', el('span.label', t('datendetail.usage.by_tool')), el('div.dk-top.dk-top--wide', items.map(([k, n]) => el('div.dk-top__row',
      el('span.dk-top__v', TOOLS[k] ?? k), el('span.dk-top__b', el('span', { style: { width: `${Math.max(2, (n / max) * 100)}%` } })), el('span.dk-top__n', fmt.int(n))))));
  }

  // ---------------------------------------------------------------- Dateien
  function filesTab() {
    const parts = [];
    if (d.holding === 'reference') {
      const loc = d.location ?? {};
      const [tone, word] = LOC[loc.status] ?? ['outline', loc.status ?? t('datendetail.files.unknown')];
      let man = loc.manifest;
      if (typeof man === 'string') { try { man = JSON.parse(man); } catch { man = []; } }
      man = arr(man);
      parts.push(card({ title: t('datendetail.files.location_title'), accent: t('datendetail.files.location_accent'), sub: t('datendetail.files.location_sub') },
        dl([[t('datendetail.files.path'), el('code.dk-code', loc.path ?? '–')], [t('datendetail.files.status'), badge(word, tone)], [t('datendetail.facts.size'), fmt.bytes(loc.bytes)], [t('datendetail.files.files'), fmt.int(loc.files)],
          [t('datendetail.files.newest'), loc.newest_mtime ? fmt.dateTime(sqlDate(loc.newest_mtime)) : '–'], [t('datendetail.overview.last_checked'), loc.checked_at ? fmt.dateTime(sqlDate(loc.checked_at)) : '–']]),
        man.length ? el('div.table-wrap.ds-scroll', el('table.table.table--compact', el('thead', el('tr', el('th', t('datendetail.files.file')), el('th.num', t('datendetail.facts.size')), el('th', t('datendetail.files.modified')))),
          el('tbody', man.slice(0, 500).map((m) => (typeof m === 'string' || m.more ? el('tr', el('td.small.muted', { colspan: '3' }, typeof m === 'string' ? m : m.name))
            : el('tr', el('td.dk-path', m.name), el('td.num', fmt.bytes(m.bytes)), el('td.small', m.mtime ? fmt.date(typeof m.mtime === 'number' ? m.mtime * 1000 : sqlDate(m.mtime)) : '–')))))))
          : el('p.small.muted', t('datendetail.files.no_list'))));
    }
    const tabs = arr(d.tables_detail);
    if (tabs.length) {
      const q = tabs.length > 30 ? el('input.input', { type: 'search', placeholder: t('datendetail.files.filter_placeholder', { n: fmt.int(tabs.length), count: tabs.length }), 'aria-label': t('datendetail.files.filter_aria') }) : null;
      const tbody = el('tbody');
      const fix = (tb) => (tb.verified_ok == null ? el('span.small.muted', t('datendetail.files.unchecked'))
        : tb.verified_ok ? el('span.dk-fixok', { title: t('datendetail.files.checked_at', { time: fmt.dateTime(sqlDate(tb.verified_at)) }) }, glyph('check', t('datendetail.loc.ok'), 'ok'), ` ${fmt.date(sqlDate(tb.verified_at))}`)
          : badge(t('datendetail.files.faulty', { date: fmt.date(sqlDate(tb.verified_at)) }), 'danger'));
      const pq = (tb) => (String(tb.path ?? '').endsWith('.parquet') && tb.format !== 'parquet'
        ? el('a.btn.btn--small', { href: `/datasets/${String(tb.path).split('/').pop()}?name=${encodeURIComponent(`${tb.table}.parquet`)}`, download: '' }, 'Parquet') : null);
      const fill = () => {
        const w = (q?.value ?? '').toLowerCase();
        const list = tabs.filter((tb) => !w || `${tb.table} ${tb.file}`.toLowerCase().includes(w));
        put(tbody, ...list.slice(0, 300).map((tb) => el('tr',
          el('td', el('strong', tb.table), tb.table !== tb.file ? el('div.small.muted', tb.file) : null, el('div.dk-path', { title: t('datendetail.files.path_title') }, tb.path)),
          el('td.small', tb.format), el('td.num', fmt.int(tb.rows)), el('td.num', fmt.bytes(tb.bytes)), el('td', fix(tb)),
          el('td', el('div.row', el('a.btn.btn--small', { href: tb.download_url, download: '' }, t('datendetail.files.original')), pq(tb))))),
        list.length > 300 ? el('tr', el('td.small.muted', { colspan: '6' }, t('datendetail.files.more_rows', { n: fmt.int(list.length - 300), count: list.length - 300 }))) : '');
      };
      q?.addEventListener('input', fill);
      fill();
      parts.push(card({ title: t('datendetail.edit.tables'), accent: t('datendetail.edit.tables'), sub: t('datendetail.files.tables_sub') },
        q, el('div.table-wrap.ds-scroll', el('table.table.table--compact.dk-files', el('thead', el('tr', [t('datendetail.files.th_table'), t('datendetail.files.th_format'), t('datendetail.files.th_rows'), t('datendetail.facts.size'), t('datendetail.files.th_checksum'), t('datendetail.files.th_download')].map((h, i) => el('th', { class: i === 2 || i === 3 ? 'num' : null }, h)))), tbody))));
    }
    const docs = arr(d.documents);
    parts.push(card({ title: t('datendetail.files.docs_title'), accent: t('datendetail.files.docs_title') },
      docs.length ? el('ul.ds-docs', docs.map((x) => el('li', el('a', { href: x.download_url, download: '' }, x.file), el('span.small.muted', ` · ${x.format} · ${fmt.bytes(x.bytes)}`),
        x.verified_ok === 0 || x.verified_ok === false ? el('span', ' ', badge(t('datendetail.files.checksum_faulty'), 'danger')) : null))) : el('p.small.muted', t('datendetail.files.no_docs'))));
    if (d.how_to_use) parts.push(card({ title: t('datendetail.files.session_title'), accent: t('datendetail.files.session_accent') }, el('p.small.dk-hint', d.how_to_use)));
    return el('div.dk-files__wrap', ...parts);
  }

  load();
}

const PROJECT_COLLATOR = new Intl.Collator(locale, { sensitivity: 'base' });   // wie bisher localeCompare(…, { sensitivity: 'base' }), ohne numeric
/** Zurück in den Katalog mit den zuletzt gesetzten Filtern (daten-katalog.js merkt sie sich). */
/** Projekte für „Einem Projekt zuordnen …“: aus der Projektliste der Seitenleiste (GET /api/exhibits). */
async function projectList() {
  try {
    const r = await fetch('/api/exhibits', { cache: 'no-store' });
    if (!r.ok) return [];
    return ((await r.json()).projects ?? []).map((p) => ({ project: p.project, title: p.title }))
      .sort((a, b) => PROJECT_COLLATOR.compare(a.title || a.project, b.title || b.project));
  } catch { return []; }
}

function lastCatalog() {
  try { return sessionStorage.getItem('fundus-daten-katalog') || '#daten'; } catch { return '#daten'; }
}
