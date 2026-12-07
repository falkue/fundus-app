/**
 * Datensätze › Katalog (#daten, #daten?q=…&topic=ai|ml&sort=…&view=cards&r=1&i=<id>): Kennzahlen als eine Zeile
 * (ausklappbar), „Frage an den Bestand“ (lokales Modell, einklappbar), Facetten links (Anzahl je Wert reagiert auf die
 * übrigen Filter; schmal als Schublade), Suche (im Browser über Titel, Zusammenfassung, Schlagworte, Herausgeber; ab 3
 * Zeichen zusätzlich die Server-Suche, die auch Spaltennamen und -bedeutungen kennt), Sortierung, dichte Tabelle (Standard,
 * 28-px-Zeilen: Ref, Titel, Projekt, Zeitraum, Zustand, Verwendet in) oder Karten. Ein Klick auf eine Zeile öffnet rechts
 * den Inspector (daten-inspektor.js, Einzelheiten erst dann vom Server), Doppelklick den Steckbrief. Tasten J/K, Enter, Esc.
 * Alles Filtern und Sortieren läuft im Browser über die schlanke Liste (GET /api/datasets/catalog?slim=1).
 */
// i18n: done
import { el, svgEl, emptyNote, segmented, badge } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn, locale, collator } from '../lib/i18n.js';
import { arr, kids, hp, api, loadCatalog, FACETS, facetLabel, facetOrder, badges, figures, periodText, compact, put, isText, DUE } from './daten-lib.js';
import * as inspector from './daten-inspektor.js';

const SORTS = [
  { value: 'relevant', label: t('daten.sort.relevant') }, { value: 'new', label: t('common.sort.created_desc') }, { value: 'big', label: t('daten.sort.big') },
  { value: 'used', label: t('daten.sort.used') }, { value: 'due', label: t('daten.sort.due') }, { value: 'title', label: t('daten.sort.title') },
  { value: 'publisher', label: t('daten.sort.publisher') }, { value: 'period', label: t('daten.sort.period') }, { value: 'rows', label: t('daten.sort.rows') },
  { value: 'uses', label: t('daten.sort.uses') }];
const pubCollator = new Intl.Collator(locale, { sensitivity: 'base' });
const labelCollator = new Intl.Collator(locale);
const PAGE = 60;
const ASC = new Set(['title', 'publisher', 'period']);   // natürliche Richtung aufsteigend
const DUE_RANK = { overdue: 3, never_checked: 2, stale_check: 1 };
const STATE_ORDER = ['update_due', 'stale', 'dormant', 'used', 'slides'];
let askOpen = false;   // „Frage an den Bestand“ aufgeklappt (bleibt beim Wechsel der Reiter)
let kpiOpen = false;   // Kennzahlen als Kacheln ausgeklappt

export function render(root, ctx, alive) {
  const p = hp();
  const st = {
    q: p.get('q') ?? '', sort: p.get('sort') ?? 'relevant', rev: p.get('rev') === '1', view: p.get('view') === 'cards' ? 'cards' : 'table',
    pick: p.get('i') ? Number(p.get('i')) : null, cursor: -1, shown: [],
    removed: p.get('r') === '1', sel: {}, open: {}, more: new Set(), limit: PAGE, server: null, serverQ: '', cat: null,
  };
  for (const f of FACETS) {
    const v = p.get(f.key);
    if (v) st.sel[f.key] = new Set(v.split('|').filter(Boolean));
  }

  const kline = el('div.dk-kline');
  const kpis = el('div.dk-kpis', { hidden: !kpiOpen });
  const inspBox = el('aside.dk-insp', { 'aria-label': t('daten.catalog.inspector_aria'), hidden: true });
  const q = el('input.input.dk-q', { type: 'search', placeholder: t('daten.catalog.search_ph'), value: st.q, 'aria-label': t('daten.catalog.search_aria') });
  const sort = el('select.input.dk-sort', { 'aria-label': t('daten.catalog.sort_aria') }, SORTS.map((s) => el('option', { value: s.value }, s.label)));
  sort.value = st.sort;
  const view = segmented([{ value: 'cards', label: t('daten.catalog.cards') }, { value: 'table', label: t('common.chart.table') }], st.view, (v) => { st.view = v; st.limit = PAGE; draw(); }, t('common.chart.mode'));
  const fbtn = el('button.btn.dk-fbtn', { type: 'button', 'aria-expanded': 'false', 'aria-controls': 'dk-facets' }, t('daten.filters.button'));
  const facets = el('aside.dk-facets#dk-facets', { 'aria-label': t('daten.filters.button') });
  const backdrop = el('div.dk-backdrop', { hidden: true });
  const info = el('div.dk-info', { 'aria-live': 'polite' });
  const results = el('div.dk-results');
  const legacy = el('p.small.muted.dk-legacy', { hidden: true });

  const ask = askBox(alive, () => st.cat?.model);
  const layout = el('div.dk-layout', facets, el('div.dk-main', el('div.dk-toolbar', q, sort, view.el, fbtn), info, results), inspBox);
  root.append(kline, kpis, ask, legacy, layout, backdrop);

  // ---- Ereignisse
  let tmr, stmr;
  q.addEventListener('input', () => {
    clearTimeout(tmr); tmr = setTimeout(() => { st.q = q.value.trim(); st.limit = PAGE; if (st.q && st.sort === 'relevant') sort.value = 'relevant'; draw(); serverSearch(); }, 160);
  });
  sort.addEventListener('change', () => { st.sort = sort.value; st.rev = false; draw(); });
  const drawer = (on) => {
    facets.classList.toggle('is-open', on); backdrop.hidden = !on; fbtn.setAttribute('aria-expanded', String(on));
    if (on) facets.querySelector('button, input, summary')?.focus();
  };
  fbtn.addEventListener('click', () => drawer(!facets.classList.contains('is-open')));
  backdrop.addEventListener('click', () => drawer(false));
  facets.addEventListener('keydown', (e) => { if (e.key === 'Escape' && facets.classList.contains('is-open')) { drawer(false); fbtn.focus(); } });

  // ---- Server-Suche (Spaltennamen und -bedeutungen) ab 3 Zeichen
  function serverSearch() {
    clearTimeout(stmr);
    const text = st.q;
    if (text.length < 3 || /^dataset:\d+$/i.test(text)) { st.server = null; st.serverQ = ''; return; }
    stmr = setTimeout(async () => {
      try {
        const r = await api(`?q=${encodeURIComponent(text)}&limit=120${st.removed ? '&removed=1' : ''}`);
        if (!alive() || text !== st.q) return;
        st.server = new Map(arr(r.datasets).map((x, i) => [x.id, i]));
        st.serverQ = text;
        draw();
      } catch { /* nur die Suche im Browser */ }
    }, 380);
  }

  // ---- Laden
  async function load(force) {
    put(results, el('div.dk-skel', Array.from({ length: 6 }, () => el('div.dk-skel__card'))));
    try {
      const cat = await loadCatalog({ removed: st.removed, force, slim: true });
      if (!alive()) return;
      st.cat = cat;
      for (const d of arr(cat.datasets)) d._fv ??= Object.fromEntries(FACETS.map((f) => [f.key, f.of(d)]));
      legacy.hidden = !cat.legacy;
      legacy.textContent = cat.legacy ? t('daten.catalog.legacy') : '';
      drawKpis();
      draw();
      ctx.setStatus?.('ok', t('common.conn.connected_with', { what: t('daten.count.datasets_all', { n: fmt.int(arr(cat.datasets).length), count: arr(cat.datasets).length }) }));
      if (st.q) serverSearch();
      if (st.pick && st.view === 'table') pick(st.pick, false);
    } catch (e) { put(results, el('div.alert.alert--error', t('daten.catalog.not_loadable', { msg: e.message }))); }
  }

  // ---- Kennzahlen: eine Zeile, ausklappbar zu Kacheln
  function drawKline() {
    const s = st.cat.stats ?? {};
    const item = (n, label, opts = {}) => {
      if (n === null || n === undefined) return null;
      const node = el(opts.onClick ? 'button.dk-kline__i' : 'span.dk-kline__i', { type: opts.onClick ? 'button' : null, title: opts.title ?? null,
        class: `dk-kline__i${opts.tone ? ` dk-kline__i--${opts.tone}` : ''}` }, el('strong', fmt.int(n)), ` ${label}`);
      if (opts.onClick) node.addEventListener('click', opts.onClick);
      return node;
    };
    const only = (key, v) => () => { st.sel = { [key]: new Set([v]) }; st.q = ''; q.value = ''; st.limit = PAGE; draw(); };
    const more = el('button.dk-kline__more', { type: 'button', 'aria-expanded': String(kpiOpen) }, kpiOpen ? t('daten.kline.collapse') : t('daten.kline.expand'));
    more.addEventListener('click', () => { kpiOpen = !kpiOpen; kpis.hidden = !kpiOpen; drawKline(); });
    const askBtn = el('button.dk-kline__more', { type: 'button', 'aria-expanded': String(ask.open) }, t('daten.ask.title'));
    askBtn.addEventListener('click', () => { ask.open = !ask.open; });
    put(kline,
      item(s.datasets, t('daten.kline.datasets', { count: s.datasets })),
      item(s.internal, t('common.visibility.internal'), { onClick: only('visibility', 'internal'), title: t('daten.kline.only_internal') }),
      item(s.update_due, t('daten.kline.update_due'), { onClick: only('state', 'update_due'), tone: s.update_due ? 'warn' : null, title: t('daten.kline.due_title') }),
      item(arr(st.cat.datasets).filter((d) => d.uses_30d > 0).length, t('daten.kline.used'), { onClick: only('state', 'used'), title: t('daten.kline.used_title') }),
      s.evicted ? item(s.evicted, t('daten.holding.evicted'), { onClick: only('holding', 'evicted'), title: t('daten.tip.evicted') }) : null,
      s.texts ? item(s.texts, t('daten.label.texts'), { onClick: only('kind', 'text') }) : null,
      el('span.bl-grow'), askBtn, more);
  }
  function drawKpis() {
    drawKline();
    const s = st.cat.stats ?? {};
    const stored = (s.bytes_original ?? 0) + (s.bytes_parquet ?? 0);
    const tile = (label, value, foot, opts = {}) => {
      const node = el(opts.onClick ? 'button.kpi.dk-kpi' : 'div.kpi.kpi--static.dk-kpi', { type: opts.onClick ? 'button' : null, title: opts.title ?? null },
        el('span.kpi__label', label), el('span.kpi__value', value), foot ? el('span.kpi__foot', foot) : null);
      if (opts.tone) node.classList.add(`dk-kpi--${opts.tone}`);
      if (opts.onClick) node.addEventListener('click', opts.onClick);
      return node;
    };
    const filterState = (v) => () => { st.sel = { state: new Set([v]) }; st.q = ''; q.value = ''; st.limit = PAGE; draw(); results.scrollIntoView({ block: 'start', behavior: 'smooth' }); };
    put(kpis, 
      tile(t('daten.kpi.datasets'), fmt.int(s.datasets), s.internal != null ? t('daten.kpi.of_which_internal', { n: fmt.int(s.internal) }) : null),
      tile(t('daten.kpi.tables'), fmt.int(s.tables), s.references ? t('daten.kpi.references_no_tables', { n: fmt.int(s.references), count: s.references }) : null),
      tile(t('daten.kpi.rows'), compact(s.rows), null, { title: t('daten.count.rows_all', { n: fmt.int(s.rows), count: s.rows }) }),
      tile(t('daten.kpi.storage'), s.bytes_original != null ? fmt.bytes(stored) : '–',
        kids(s.bytes_parquet != null ? t('daten.kpi.storage_split', { orig: fmt.bytes(s.bytes_original), parquet: fmt.bytes(s.bytes_parquet) }) : null,
          s.bytes_reference ? t('daten.kpi.storage_refs', { size: fmt.bytes(s.bytes_reference) }) : null).join(' · ') || null),
      s.texts != null ? tile(t('daten.label.texts'), fmt.int(s.texts), t('daten.kpi.texts_foot'),
        s.texts ? { onClick: () => { st.sel = { kind: new Set(['text']) }; st.q = ''; q.value = ''; st.limit = PAGE; draw(); results.scrollIntoView({ block: 'start', behavior: 'smooth' }); }, title: t('daten.kpi.show_in_catalogue') } : {}) : null,
      tile(t('daten.due.update_due'), fmt.int(s.update_due), t('daten.kpi.due_foot'), { onClick: filterState('update_due'), tone: s.update_due ? 'warn' : null, title: t('daten.kpi.show_in_catalogue') }),
      tile(t('daten.kpi.dormant'), s.dormant != null ? fmt.int(s.dormant) : '–', t('daten.tip.dormant'), s.dormant != null ? { onClick: filterState('dormant'), title: t('daten.kpi.show_in_catalogue') } : {}),
      tile(t('daten.kpi.uses'), s.uses_30d != null ? fmt.int(s.uses_30d) : '–', t('daten.kpi.uses_foot'), s.uses_30d ? { onClick: () => { st.sort = 'uses'; sort.value = 'uses'; draw(); }, title: t('daten.kpi.sort_by_use') } : {}));
  }

  // ---- Filtern
  function textScore(d, tokens) {
    if (!tokens.length) return 1;
    let score = 0;
    for (const tok of tokens) {
      if (tok.startsWith('dataset:')) { if (d.ref !== tok) return 0; score += 50; continue; }
      if (!d._hay.includes(tok)) return 0;
      score += d._title.includes(tok) ? (d._title.startsWith(tok) ? 6 : 4) : 1;
    }
    return score;
  }
  function passes(d, except) {
    for (const [key, set] of Object.entries(st.sel)) {
      if (key === except || !set?.size) continue;
      if (!d._fv[key].some((v) => set.has(v))) return false;
    }
    return true;
  }
  function textBase() {
    const tokens = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    const srv = st.server && st.serverQ === st.q ? st.server : null;
    const out = [];
    for (const d of arr(st.cat.datasets)) {
      let s = textScore(d, tokens);
      const r = srv?.get(d.id);
      if (r !== undefined) s += Math.max(0.5, 3 - r / 20);
      if (s > 0) { d._score = s; d._srvOnly = !textScore(d, tokens) && r !== undefined; out.push(d); }
    }
    return out;
  }

  function sorter() {
    const by = {
      relevant: st.q ? (a, b) => b._score - a._score : (a, b) => String(b.updated_at ?? '').localeCompare(String(a.updated_at ?? '')),
      new: (a, b) => String(b.created_at ?? b.updated_at ?? '').localeCompare(String(a.created_at ?? a.updated_at ?? '')) || b.id - a.id,
      big: (a, b) => (b.bytes ?? 0) - (a.bytes ?? 0),
      used: (a, b) => String(b.last_used ?? '').localeCompare(String(a.last_used ?? '')),
      due: (a, b) => (DUE_RANK[b.update_due] ?? 0) - (DUE_RANK[a.update_due] ?? 0) || String(a.next_expected ?? '9').localeCompare(String(b.next_expected ?? '9')),
      title: (a, b) => collator.compare(String(a.title), String(b.title)),
      publisher: (a, b) => pubCollator.compare(String(a.publisher_group ?? '￿'), String(b.publisher_group ?? '￿')),
      period: (a, b) => (a.period_from ?? 9999) - (b.period_from ?? 9999) || (a.period_to ?? 9999) - (b.period_to ?? 9999),
      rows: (a, b) => (b.rows ?? 0) - (a.rows ?? 0),
      uses: (a, b) => (b.uses_30d ?? 0) - (a.uses_30d ?? 0) || String(b.last_used ?? '').localeCompare(String(a.last_used ?? '')),
    }[st.sort] ?? ((a, b) => b.id - a.id);
    return st.rev ? (a, b) => by(b, a) : by;
  }

  function writeHash() {
    const h = new URLSearchParams();
    if (st.q) h.set('q', st.q);
    for (const f of FACETS) if (st.sel[f.key]?.size) h.set(f.key, [...st.sel[f.key]].join('|'));
    if (st.sort !== 'relevant') h.set('sort', st.sort);
    if (st.rev) h.set('rev', '1');
    if (st.view === 'cards') h.set('view', 'cards');
    if (st.pick) h.set('i', String(st.pick));
    if (st.removed) h.set('r', '1');
    const s = `#daten${h.toString() ? `?${h}` : ''}`;
    if (location.hash !== s) history.replaceState(null, '', s);
    try { sessionStorage.setItem('fundus-daten-katalog', s); } catch { /* privat */ }
  }

  function draw() {
    if (!st.cat) return;
    writeHash();
    const base = textBase();
    const shown = base.filter((d) => passes(d, null)).sort(sorter());
    drawFacets(base);
    drawInfo(shown.length);
    const list = shown.slice(0, st.limit);
    st.shown = list;
    st.cursor = list.findIndex((d) => d.id === st.pick);
    if (!shown.length) {
      put(results, emptyNote(st.removed ? t('daten.empty.none_deleted') : arr(st.cat.datasets).length ? t('daten.empty.no_match') : t('daten.empty.no_datasets')));
      return;
    }
    const more = shown.length > list.length ? el('div.row.dk-more',
      el('button.btn', { type: 'button', on: { click: () => { st.limit += PAGE; draw(); } } }, t('daten.more.next', { n: Math.min(PAGE, shown.length - list.length) })),
      el('button.btn.btn--ghost', { type: 'button', on: { click: () => { st.limit = Infinity; draw(); } } }, t('daten.more.all', { n: fmt.int(shown.length) }))) : null;
    put(results, st.view === 'table' ? tableView(list) : el('div.dk-cards', list.map(cardView)), more ?? '');
  }

  // ---- Facetten
  function drawFacets(base) {
    const sel = Object.values(st.sel).reduce((a, s) => a + (s?.size ?? 0), 0);
    fbtn.textContent = sel ? t('daten.filters.button_n', { n: sel }) : t('daten.filters.button');
    const groups = [];
    const scope = segmented([{ value: '', label: t('daten.filters.scope_current') }, { value: '1', label: t('daten.filters.scope_deleted') }], st.removed ? '1' : '',
      (v) => { st.removed = v === '1'; st.limit = PAGE; load(); }, t('daten.filters.scope_aria'));
    for (const f of FACETS) {
      const all = new Map();
      for (const d of arr(st.cat.datasets)) for (const v of d._fv[f.key]) all.set(v, 0);
      const chosen = st.sel[f.key] ?? new Set();
      if (all.size < 2 && !chosen.size) continue;
      for (const d of base) if (passes(d, f.key)) for (const v of d._fv[f.key]) all.set(v, (all.get(v) ?? 0) + 1);
      let vals = [...all].map(([value, count]) => ({ value, count, label: facetLabel(st.cat, f.key, value) }))
        .filter((x) => x.count > 0 || chosen.has(x.value));
      const ord = facetOrder(f.key);
      if (f.key === 'state') vals.sort((a, b) => STATE_ORDER.indexOf(a.value) - STATE_ORDER.indexOf(b.value));
      else if (ord) vals.sort(ord);
      else vals.sort((a, b) => b.count - a.count || labelCollator.compare(a.label, b.label));
      if (!vals.length) continue;
      const expanded = st.more.has(f.key);
      const top = expanded ? vals : vals.filter((x, i) => i < 8 || chosen.has(x.value));
      const det = el('details.dk-facet', { open: st.open[f.key] ?? (f.open || chosen.size > 0) },
        el('summary', el('span', f.title), chosen.size ? el('span.dk-facet__n', String(chosen.size)) : null),
        el('ul.dk-facet__list', top.map((x) => {
          const id = `dkf-${f.key}-${String(x.value).replace(/[^a-z0-9]/gi, '_')}`;
          const cb = el('input', { type: 'checkbox', id, checked: chosen.has(x.value) });
          cb.addEventListener('change', () => {
            const s = st.sel[f.key] ?? new Set();
            if (cb.checked) s.add(x.value); else s.delete(x.value);
            st.sel[f.key] = s; st.limit = PAGE; draw();
            document.getElementById(id)?.focus();
          });
          return el('li', { class: x.count ? null : 'is-zero' }, cb, el('label', { for: id, title: x.label }, el('span.dk-facet__l', x.label)), el('span.dk-facet__c', fmt.int(x.count)));
        })),
        vals.length > top.length || expanded ? el('button.btn.btn--ghost.btn--small.dk-facet__more', { type: 'button', on: { click: () => { if (expanded) st.more.delete(f.key); else st.more.add(f.key); draw(); } } },
          expanded ? t('daten.filters.less') : t('daten.filters.more', { n: vals.length - top.length })) : null);
      det.addEventListener('toggle', () => { st.open[f.key] = det.open; });
      groups.push(det);
    }
    const reset = el('button.btn.btn--small', { type: 'button', disabled: !sel && !st.q }, t('daten.filters.reset'));
    reset.addEventListener('click', () => { st.sel = {}; st.q = ''; q.value = ''; st.server = null; st.limit = PAGE; draw(); });
    const close = el('button.btn.btn--small.dk-facets__close', { type: 'button', on: { click: () => drawer(false) } }, t('daten.filters.done'));
    put(facets, el('div.dk-facets__head', el('span.label', t('daten.filters.button')), reset, close), scope.el, ...groups);
  }

  function drawInfo(n) {
    const total = arr(st.cat.datasets).length;
    const chips = [];
    for (const f of FACETS) for (const v of st.sel[f.key] ?? []) {
      chips.push(el('button.dk-chip', { type: 'button', title: t('daten.filters.remove'), on: { click: () => { st.sel[f.key].delete(v); draw(); } } },
        el('span.muted', t('daten.filters.chip_facet', { facet: f.title })), facetLabel(st.cat, f.key, v), el('span.dk-chip__x', { 'aria-hidden': 'true' }, '×')));
    }
    const srvN = st.server && st.serverQ === st.q ? arr(st.cat.datasets).filter((d) => d._srvOnly && passes(d, null)).length : 0;
    put(info, el('span.dk-count', n === total ? (st.removed ? t('daten.info.total_deleted', { n: fmt.int(total), count: total }) : t('common.count.datasets', { n: fmt.int(total), count: total }))
      : t('daten.info.n_of_total', { n: fmt.int(n), total: fmt.int(total), count: total })),
    st.q && st.q.length >= 3 && !st.server ? el('span.small.muted', t('daten.info.searching_columns')) : null,
    srvN ? el('span.small.muted', t('daten.info.server_found', { n: srvN })) : null,
    ...chips);
  }

  // ---- Karte
  function cardView(d) {
    const meta = isText(d) ? kids(d.jurisdiction, d.identifier, d.ref).join(' · ') : kids(d.publisher_group || d.publisher, periodText(d), d.ref).join(' · ');
    return el('a.card.dk-card', { href: `#daten?d=${d.slug}`, class: `card dk-card${d.lifecycle && d.lifecycle !== 'active' ? ' is-faded' : ''}` },
      el('div.dk-card__top', el('h3.dk-card__title', d.title)),
      el('p.dk-card__meta', meta),
      el('p.dk-card__fig', figures(d), d.uses_30d ? el('span.dk-card__use', t('daten.card.uses', { n: fmt.int(d.uses_30d) })) : null),
      badges(d, st.cat).length ? el('div.dk-badges', badges(d, st.cat)) : null,
      d.summary ? el('p.dk-card__sum', d.summary) : null,
      arr(d.keywords).length ? el('div.dk-kw', arr(d.keywords).slice(0, 5).map((k) => el('span.ds-chip', k))) : null,
      d._srvOnly ? el('p.small.muted.dk-card__why', t('daten.card.found_via')) : null);
  }

  // ---- Tabelle (dicht, 28 px): Ref, Titel, Projekt, Zeitraum, Zustand, Verwendet in
  const projTitle = (v) => facetLabel(st.cat, 'project', v);
  function stateCell(d) {
    const parts = kids(
      d.update_due ? el('span.bl-st', { class: `bl-st bl-st--${d.update_due === 'overdue' ? 'decide' : 'open'}`, title: DUE[d.update_due] ?? '' }, el('span.bl-st__dot'), el('span', t('daten.due.update_due'))) : null,
      d.holding === 'evicted' ? el('span.dk-tag', { title: t('daten.tip.evicted') }, t('daten.tag.evicted')) : null,
      d.holding === 'reference' ? el('span.dk-tag', { title: t('daten.tip.reference') }, t('daten.badge.reference')) : null,
      d.lifecycle === 'superseded' ? el('span.dk-tag.dk-tag--warn', { title: d.superseded_by ? t('daten.badge.superseded_by', { id: d.superseded_by }) : t('daten.life.superseded') }, t('daten.life.superseded')) : null,
      d.lifecycle === 'withdrawn' ? el('span.dk-tag.dk-tag--crit', t('daten.life.withdrawn')) : null,
      arr(d.stale_inputs).length ? el('span.dk-tag.dk-tag--warn', { title: t('daten.tag.stale_title', { list: arr(d.stale_inputs).join(', ') }) }, t('daten.tag.stale')) : null,
      d.dormant && !d.update_due ? el('span.dk-tag', { title: t('daten.tip.dormant') }, t('daten.badge.dormant')) : null,
      d.status === 'new' ? el('span.dk-tag', t('daten.status.new')) : d.status === 'failed' ? el('span.dk-tag.dk-tag--crit', t('daten.status.failed')) : null);
    return parts.length ? parts : el('span.muted', t('daten.tag.current'));
  }
  function usedCell(d) {
    const full = kids(d.slides_n ? t('common.count.slides', { n: fmt.int(d.slides_n), count: d.slides_n }) : null,
      d.research_n ? t('daten.used.research_full', { n: fmt.int(d.research_n), count: d.research_n }) : null,
      d.used_by_n ? t('daten.used.derived_full', { n: fmt.int(d.used_by_n), count: d.used_by_n }) : null);
    const short = kids(d.slides_n ? t('common.count.slides', { n: fmt.int(d.slides_n), count: d.slides_n }) : null,
      d.research_n ? t('daten.used.research_short', { n: fmt.int(d.research_n), count: d.research_n }) : null,
      d.used_by_n ? t('daten.used.derived_short', { n: fmt.int(d.used_by_n), count: d.used_by_n }) : null);
    return short.length ? el('span', { title: full.join(' · ') }, short.join(' · ')) : el('span.muted', '–');
  }
  function tableView(list) {
    const th = (label, key, cls) => {
      const on = key && st.sort === key;
      const b = el('th', { scope: 'col', class: `${cls ?? ''} dk-th${on ? ' is-on' : ''}${key ? ' is-sortable' : ''}`.trim(),
        'aria-sort': on ? (ASC.has(key) !== st.rev ? 'ascending' : 'descending') : null }, label, on ? el('span.bl-sortmark', ASC.has(key) !== st.rev ? ' ↑' : ' ↓') : null);
      if (key) b.addEventListener('click', () => { if (st.sort === key) st.rev = !st.rev; else { st.sort = key; st.rev = false; } sort.value = st.sort; draw(); });
      return b;
    };
    return el('div.dk-twrap', el('table.bl-table.dk-dtable',
      el('thead', el('tr', th(t('daten.table.ref'), null, 'dk-c-ref'), th(t('daten.field.title'), 'title', 'dk-c-title'), th(t('daten.field.project'), null, 'dk-c-proj'), th(t('daten.field.period'), 'period', 'dk-c-per'),
        th(t('daten.field.state'), 'due', 'dk-c-state'), th(t('daten.table.used_in'), 'uses', 'dk-c-used'))),
      el('tbody', list.map((d, i) => {
        const tr = el('tr', { class: `bl-row${d.id === st.pick ? ' is-sel' : ''}${d.lifecycle && d.lifecycle !== 'active' ? ' is-faded' : ''}`, data: { i: String(i) } },
          el('td.dk-c-ref', d.ref),
          el('td.dk-c-title', { title: [d.title, d.publisher].filter(Boolean).join('\n') }, el('span.bl-label', d.title),
            d.visibility === 'internal' ? el('span.bl-int', t('common.visibility.internal')) : null, d.publisher_group ? el('span.bl-sub', ` · ${d.publisher_group}`) : null),
          el('td.dk-c-proj', { title: d.project ?? '' }, d.project ? projTitle(d.project) : el('span.muted', '–')),
          el('td.dk-c-per', periodText(d) ?? el('span.muted', '–')),
          el('td.dk-c-state', stateCell(d)),
          el('td.dk-c-used', usedCell(d)));
        tr.addEventListener('click', (e) => { if (e.target.closest('a')) return; st.cursor = i; pick(d.id); });
        tr.addEventListener('dblclick', () => { location.hash = `#daten?d=${d.slug}`; });
        return tr;
      }))));
  }

  // ---- Inspector
  let inspRun = 0;
  function pick(id, focus = true) {
    st.pick = id;
    results.querySelectorAll('tr.bl-row').forEach((r) => r.classList.toggle('is-sel', st.shown[Number(r.dataset.i)]?.id === id));
    results.querySelector('tr.bl-row.is-sel')?.scrollIntoView({ block: 'nearest' });
    writeHash();
    const me = ++inspRun;
    inspBox.hidden = false; layout.classList.add('dk-layout--insp');
    inspector.load(inspBox, id, ctx, { cat: st.cat, onClose: unpick, stale: () => me !== inspRun || !alive() })
      .then((d) => { if (d && focus) inspBox.querySelector('.dk-insp__close')?.focus({ preventScroll: true }); });
  }
  function unpick() {
    st.pick = null; inspRun++; inspBox.hidden = true; layout.classList.remove('dk-layout--insp');
    results.querySelectorAll('tr.bl-row.is-sel').forEach((r) => r.classList.remove('is-sel'));
    writeHash();
  }
  const onKey = (e) => {
    if (!alive()) { document.removeEventListener('keydown', onKey); return; }
    if (e.metaKey || e.ctrlKey || e.altKey || st.view !== 'table') return;
    if (e.key === 'Escape' && !inspBox.hidden && !document.querySelector('dialog[open]') && !e.target.closest('input, textarea, select')) { e.preventDefault(); unpick(); return; }
    if (e.target.closest('input, textarea, select, [contenteditable]') || document.querySelector('dialog[open], .ctx-menu')) return;
    const list = st.shown;
    if (!list.length) return;
    if (e.key === 'j' || e.key === 'ArrowDown') { e.preventDefault(); st.cursor = Math.min(list.length - 1, st.cursor + 1); pick(list[st.cursor].id, false); }
    else if (e.key === 'k' || e.key === 'ArrowUp') { e.preventDefault(); st.cursor = Math.max(0, st.cursor - 1); pick(list[st.cursor].id, false); }
    else if (e.key === 'Enter' && st.cursor >= 0) { e.preventDefault(); location.hash = `#daten?d=${list[st.cursor].slug}`; }
  };
  document.addEventListener('keydown', onKey);

  load();
}

// ---------------------------------------------------------------- Frage an den Bestand (lokales Modell)
const ANSWER = { ja: [t('daten.ask.yes'), 'ok'], teilweise: [t('daten.ask.partly'), 'warn'], nein: [t('daten.ask.no'), 'outline'] };

function askBox(alive, model) {
  const who = () => (model?.() ? t('daten.ask.model_named', { model: model() }) : t('daten.ask.model'));
  const input = el('input.input.ds-ask__q', { type: 'search', placeholder: t('daten.ask.placeholder'), 'aria-label': t('daten.ask.title') });
  const go = el('button.btn.btn--primary', { type: 'submit' }, t('daten.ask.submit'));
  const out = el('div.ds-ask__out', { 'aria-live': 'polite' });
  const form = el('form.row.ds-ask__form', input, go);
  let run = 0;
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const question = input.value.trim();
    if (question.length < 3) { input.focus(); return; }
    const my = ++run;
    go.disabled = true;
    put(out, el('p.small.muted.ds-ask__wait', el('span.ds-ask__spin', { 'aria-hidden': 'true' }), t('daten.ask.reading', { who: who() })));
    try {
      const r = await api('/ask', { question });
      if (!alive() || my !== run) return;
      put(out, answer(r));
    } catch (err) {
      if (my === run) put(out, el('div.alert.alert--error', t('daten.ask.no_answer', { msg: err.message })));
    } finally { if (my === run) go.disabled = false; }
  });
  const det = el('details.card.dk-ask', { open: askOpen },
    el('summary.dk-ask__sum', el('h3', tn('daten.ask.heading', { q: el('em', t('daten.ask.heading_em')) })), el('span.small.muted.dk-ask__who', t('daten.ask.who'))),
    el('div.dk-ask__body', form, out, el('p.small.muted', t('daten.ask.check_hits'))));
  det.addEventListener('toggle', () => {
    askOpen = det.open;
    if (model?.()) det.querySelector('.dk-ask__who').textContent = t('daten.ask.who_named', { model: model() });
    if (det.open) input.focus();
  });
  // ohne Sprachmodell (Verwaltung › Sprachmodell aus) keine Frage an den Bestand
  fetch('/api/health', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((h) => { if (h?.llm && h.llm.enabled === false) det.hidden = true; }).catch(() => {});
  return det;
}

function answer(r) {
  const [label, tone] = ANSWER[r.answer] ?? ANSWER.nein;
  const meta = (x) => [x.ref, x.publisher, x.period, x.geo, x.rows ? t('daten.count.rows_all', { n: fmt.int(x.rows), count: x.rows }) : null].filter(Boolean).join(' · ');
  const hit = (x) => el('a.card.ds-item.ds-ask__hit', { href: `#daten?d=${x.slug ?? x.id}` },
    el('div.ds-item__head', el('strong', x.title), badge(x.fit === 'direkt' ? t('daten.ask.fit_direct') : t('daten.ask.fit_partial'), x.fit === 'direkt' ? 'ok' : 'warn'),   // i18n-ignore: server value ('direkt' is the fit from /api/datasets/ask)
      x.visibility === 'internal' ? badge(t('common.visibility.internal'), 'warn') : null),
    x.why ? el('p.small', x.why) : null,
    arr(x.columns).length ? el('div.ds-kw', el('span.small.muted', t('daten.ask.columns')), arr(x.columns).map((c) => el('span.ds-chip', c))) : null,
    el('p.small.muted', meta(x)));
  const rel = (x) => el('li', el('a', { href: `#daten?d=${x.slug ?? x.id}` }, x.title), x.why ? el('span.small.muted', ` – ${x.why}`) : null);
  return el('div.ds-ask__answer',
    el('div.ds-ask__verdict', badge(label, tone), r.summary ? el('p', r.summary) : null),
    arr(r.hits).length ? el('div.ds-list', arr(r.hits).map(hit)) : null,
    arr(r.related).length ? el('div.ds-ask__rel', el('h4', t('daten.ask.related')), el('ul', arr(r.related).map(rel))) : null,
    el('p.small.muted', t('daten.ask.footer', { n: r.candidates ?? 0, count: r.candidates ?? 0, time: r.cached ? t('daten.ask.cached') : `${fmt.int(Math.round(r.seconds ?? 0))} s`, model: r.model ?? '' })));
}

