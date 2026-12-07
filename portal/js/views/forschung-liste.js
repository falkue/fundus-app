/**
 * Forschung – the main page: one list of hypotheses and findings (#forschung?q=…&art=h|f&series=…&result=…&ip=missing
 * &status=…&theory=…&dataset=…&flag=…). A one-line summary, a search field, three dropdowns (Art, Serie, Ergebnis) and
 * "Weitere Filter" for the rest. Rows: code · title with a muted second line · type · result · interpretation · date;
 * the whole row is a link. Filtering runs in the browser; from 3 characters the server search adds matches in plans,
 * results and interpretations, and the dataset filter asks the server.
 * Data: GET /api/research/hypotheses?limit=2000, /api/research/findings?limit=2000, /api/research/series.
 */
// i18n: done
import { el } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';
import { arr, kids, hp, api, put, listItems, VERDICTS, VERDICT, STATUS, KIND, interpWord, resultPill, itemHref, isFinding, seriesLabel, day, hay } from './forschung-lib.js';
import { rememberList } from './forschung-finding.js';

const PAGE = 100;
const NOTES = [['data_newer_than_result', t('forschung.flag.data_newer')], ['prereg_incomplete', t('forschung.flag.prereg_incomplete')], ['prereg_missing', t('forschung.flag.prereg_missing_short')],
  ['sample_only', t('forschung.flag.sample_only')]];
const codeKey = (c) => String(c ?? '').replace(/\d+/g, (d) => d.padStart(5, '0'));
const KEYS = ['q', 'art', 'series', 'result', 'ip', 'status', 'theory', 'dataset', 'flag'];

export function render(root, ctx, alive) {
  const p = hp();
  const st = Object.fromEntries(KEYS.map((k) => [k, p.get(k) ?? '']));
  st.limit = PAGE;
  const names = new Map();
  const sName = (slug) => names.get(slug) ?? seriesLabel(slug);
  let items = null, seriesList = [], server = null, serverQ = '', dsIds = null, dsRef = '', theories = null;

  const summary = el('p.fo-summary', { 'aria-live': 'polite' });
  const q = el('input.input.fo-q', { type: 'search', value: st.q, placeholder: t('forschung.list.search_placeholder'), 'aria-label': t('forschung.list.search_aria') });
  const select = (key, label, opts) => {
    const s = el('select.input.fo-select', { 'aria-label': label }, opts.map(([v, l]) => el('option', { value: v }, l)));
    s.value = st[key];
    s.addEventListener('change', () => { st[key] = s.value; st.limit = PAGE; if (key === 'dataset') loadDataset(); draw(); });
    return s;
  };
  const art = select('art', t('forschung.label.kind'), [['', t('forschung.list.hyps_and_findings')], ['h', t('forschung.list.only_hyps')], ['f', t('forschung.list.only_findings')]]);
  const seriesSel = select('series', t('forschung.label.series'), [['', t('forschung.list.all_series')]]);
  const result = select('result', t('forschung.label.result'), [['', t('forschung.list.any_result')], ...VERDICTS.map((v) => [v, VERDICT[v]]), ['none', t('forschung.result.none')]]);
  const status = select('status', t('forschung.label.status'), [['', t('forschung.list.any_status')], ...Object.entries(STATUS).map(([v, l]) => [v, t('forschung.list.status_option', { status: l })])]);
  const flag = select('flag', t('forschung.list.notes'), [['', t('forschung.list.all_notes')], ...NOTES]);
  const ipSel = select('ip', t('forschung.label.interpretation'), [['', t('forschung.list.ip_all')], ['missing', t('forschung.list.ip_missing')], ['complete', t('forschung.list.ip_complete')]]);
  const theory = select('theory', t('forschung.label.theory'), [['', t('forschung.list.any_theory')]]);
  const dataset = el('input.input.fo-select', { type: 'text', value: st.dataset, placeholder: t('forschung.list.dataset_placeholder'), 'aria-label': t('forschung.label.dataset') });
  dataset.addEventListener('change', () => { st.dataset = dataset.value.trim(); st.limit = PAGE; loadDataset(); });
  const more = el('details.fo-morefilters', { open: !!(st.status || st.theory || st.dataset || st.flag || st.ip) },
    el('summary', t('forschung.list.more_filters')), el('div.fo-filters', status, theory, flag, ipSel, dataset));
  more.addEventListener('toggle', () => { if (more.open) loadTheories(); });
  const results = el('div.fo-results');
  const foot = el('p.fo-foot', el('a', { href: '#forschung?view=uebersicht' }, t('forschung.overview.title')));
  root.append(el('h1.fo-title', t('forschung.list.title')), summary, el('div.fo-toolbar', q, art, seriesSel, result), more, results, foot);

  let tmr, stmr;
  q.addEventListener('input', () => { clearTimeout(tmr); tmr = setTimeout(() => { st.q = q.value.trim(); st.limit = PAGE; draw(); serverSearch(); }, 160); });

  async function load() {
    put(results, el('p.fo-muted', t('forschung.common.loading')));
    try {
      const [h, f, s] = await Promise.all([api('/hypotheses?limit=2000'), api('/findings?limit=2000'), api('/series').catch(() => ({}))]);
      if (!alive()) return;
      seriesList = arr(s.series);
      // newest series first: numbered series by number (serie-13 before serie-2), the others after them
      const order = new Map(seriesList.map((x) => [x.slug, Number((x.slug ?? '').match(/^serie-(\d+)/)?.[1] ?? 0)]));
      for (const x of seriesList) if (!/^serie-\d/.test(x.slug ?? '')) names.set(x.slug, shorten(x.title ?? x.slug, 32));
      items = [...listItems(h, 'hypotheses').map((x) => ({ ...x, type: 'hypothesis' })), ...listItems(f, 'findings').map((x) => ({ ...x, type: 'finding' }))];
      for (const x of items) {
        x._s = x.series?.slug ?? x.series ?? '';
        x._hay = hay(x.code, x.title, x.statement, x._s, sName(x._s), x.project, KIND[x.kind], VERDICT[x.verdict]);
        x._ord = [order.has(x._s) ? order.get(x._s) : -1, isFinding(x) ? 1 : 0, codeKey(x.code)];
        x._ip = isFinding(x) || x.verdict ? interpWord(x.interpretation_state) : null;
      }
      items.sort((a, b) => b._ord[0] - a._ord[0] || a._ord[1] - b._ord[1] || a._ord[2].localeCompare(b._ord[2]));
      const used = new Set(items.map((x) => x._s));
      put(seriesSel, el('option', { value: '' }, t('forschung.list.all_series')),
        seriesList.filter((x) => used.has(x.slug)).map((x) => el('option', { value: x.slug }, /^serie-\d/.test(x.slug) ? `${seriesLabel(x.slug)} – ${shorten(x.title, 60)}` : shorten(x.title ?? x.slug, 70))),
        used.has('') ? el('option', { value: 'none' }, t('forschung.series.none')) : null);
      seriesSel.value = st.series;
      if (more.open) loadTheories();
      if (st.dataset) await loadDataset();
      draw();
      if (st.q) serverSearch();
    } catch (e) { put(results, el('p', t('forschung.list.not_loadable', { msg: e.message }))); }
  }

  async function loadTheories() {
    if (theories) return;
    theories = [];
    try {
      const b = await api('');
      theories = arr(b.evidence_map).map((r) => ({ key: `${r.series ?? ''}|${r.theory}`, label: `${r.series ? `${seriesLabel(r.series)}: ` : ''}${shorten(r.name ?? r.theory, 70)}` }));
      if (!alive()) return;
      put(theory, el('option', { value: '' }, t('forschung.list.any_theory')), theories.map((th) => el('option', { value: th.key }, th.label)));
      theory.value = st.theory;
    } catch { /* no theory filter */ }
  }

  async function loadDataset() {
    const ref = st.dataset;
    if (!ref) { dsIds = null; dsRef = ''; draw(); return; }
    try {
      const r = (x) => api(`/${x}?dataset=${encodeURIComponent(/^\d+$/.test(ref) ? `dataset:${ref}` : ref)}&limit=2000`);
      const [h, f] = await Promise.all([r('hypotheses'), r('findings')]);
      dsIds = new Set([...listItems(h, 'hypotheses').map((x) => `h${x.id}`), ...listItems(f, 'findings').map((x) => `f${x.id}`)]);
      dsRef = ref;
      draw();
    } catch (e) { ctx.toast(t('forschung.list.dataset_filter_error', { msg: e.message }), 5000); }
  }

  function serverSearch() {
    clearTimeout(stmr);
    const text = st.q;
    if (text.length < 3) { server = null; serverQ = ''; return; }
    stmr = setTimeout(async () => {
      try {
        const [h, f] = await Promise.all([api(`/hypotheses?q=${encodeURIComponent(text)}&limit=500`), api(`/findings?q=${encodeURIComponent(text)}&limit=500`)]);
        if (!alive() || text !== st.q) return;
        server = new Set([...listItems(h, 'hypotheses').map((x) => `h${x.id}`), ...listItems(f, 'findings').map((x) => `f${x.id}`)]);
        serverQ = text;
        draw();
      } catch { /* browser search only */ }
    }, 380);
  }

  const key = (x) => `${isFinding(x) ? 'f' : 'h'}${x.id}`;
  function passes(x) {
    const tokens = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    if (tokens.length && !(server && serverQ === st.q && server.has(key(x))) && !tokens.every((tok) => x._hay.includes(tok))) return false;
    if (st.art === 'h' && isFinding(x)) return false;
    if (st.art === 'f' && !isFinding(x)) return false;
    if (st.series && (st.series === 'none' ? x._s : x._s !== st.series)) return false;
    if (st.result && (isFinding(x) || (st.result === 'none' ? !!x.verdict : x.verdict !== st.result))) return false;
    if (st.ip === 'missing' && (x._ip === null || x._ip === interpWord('complete'))) return false;
    if (st.ip === 'complete' && x._ip !== interpWord('complete')) return false;
    if (st.status && (isFinding(x) || x.status !== st.status)) return false;
    if (st.flag && !arr(x.flags).includes(st.flag)) return false;
    if (st.theory) {
      const [ts, tid] = st.theory.split('|');
      if (!arr(x.theory_refs).includes(tid) || (ts && x._s !== ts)) return false;
    }
    if (st.dataset && dsIds && dsRef === st.dataset && !dsIds.has(key(x))) return false;
    return true;
  }

  function writeHash() {
    const h = new URLSearchParams();
    for (const k of KEYS) if (st[k]) h.set(k, st[k]);
    const s = `#forschung${h.toString() ? `?${h}` : ''}`;
    if (location.hash !== s && !(location.hash === '' && s === '#forschung')) history.replaceState(null, '', s);
    rememberList(s);
  }

  function drawSummary() {
    const hs = items.filter((x) => !isFinding(x));
    const fs = items.length - hs.length;
    const missing = items.filter((x) => x._ip && x._ip !== interpWord('complete')).length;
    const link = st.ip === 'missing'
      ? el('a', { href: '#', on: { click: (e) => { e.preventDefault(); st.ip = ''; ipSel.value = ''; draw(); } } }, t('forschung.list.show_all'))
      : el('a', { href: '#', on: { click: (e) => { e.preventDefault(); st.ip = 'missing'; ipSel.value = 'missing'; draw(); } } }, t('forschung.list.without_interp', { n: fmt.int(missing) }));
    const withResult = hs.filter((x) => x.verdict).length;
    put(summary, t('forschung.list.summary', { hyps: t('forschung.list.summary_hyps', { n: fmt.int(hs.length), count: hs.length }),
      results: t('forschung.list.summary_results', { n: fmt.int(withResult) }), findings: t('forschung.list.summary_findings', { n: fmt.int(fs), count: fs }) }),
    el('span.fo-summary__sep', ' · '), link);
  }

  function draw() {
    if (!items) return;
    writeHash();
    drawSummary();
    const shown = items.filter(passes);
    const list = shown.slice(0, st.limit);
    const active = KEYS.some((k) => st[k]);
    const reset = active ? el('button.btn.btn--ghost.btn--small', { type: 'button', on: { click: resetAll } }, t('forschung.list.reset')) : null;
    if (!shown.length) { put(results, el('div.fo-empty', el('p', t('forschung.list.nothing_found')), reset)); return; }
    put(results,
      active ? el('p.fo-count', t('forschung.list.count', { shown: fmt.int(shown.length), total: fmt.int(items.length) }), ' ', reset) : null,
      el('div.fo-table', { role: 'table', 'aria-label': t('forschung.list.hyps_and_findings') },
        el('div.fo-row.fo-row--head', { role: 'row' }, [t('forschung.list.col_code'), t('forschung.label.title'), t('forschung.label.kind'), t('forschung.label.result'), t('forschung.label.interpretation'), t('forschung.list.col_date')].map((h) => el('span', { role: 'columnheader' }, h))),
        list.map(row)),
      shown.length > list.length ? el('div.fo-more', el('button.btn', { type: 'button', on: { click: () => { st.limit += PAGE; draw(); } } },
        t('forschung.list.show_more', { n: fmt.int(Math.min(PAGE, shown.length - list.length)) })), el('span.fo-muted', t('forschung.list.remaining', { n: fmt.int(shown.length - list.length) }))) : null);
  }

  function resetAll() {
    for (const k of KEYS) st[k] = '';
    q.value = ''; dataset.value = ''; dsIds = null;
    for (const s of [art, seriesSel, result, status, flag, ipSel, theory]) s.value = '';
    draw();
  }

  function row(x) {
    const f = isFinding(x);
    const date = f ? x.updated_at : (x.preregistered_at ?? x.updated_at);
    return el('a.fo-row', { href: itemHref(x), role: 'row' },
      el('span.fo-row__code', { role: 'cell' }, x.code ?? '–'),
      el('span.fo-row__title', { role: 'cell' }, el('span.fo-row__t', x.title || x.statement || x.code), el('span.fo-row__sub', kids(x._s ? sName(x._s) : t('forschung.series.none'), KIND[x.kind]).join(' · '))),
      el('span.fo-row__type', { role: 'cell' }, f ? t('forschung.type.finding') : t('forschung.type.hypothesis')),
      el('span.fo-row__res', { role: 'cell' }, f ? el('span.fo-muted.fo-dash', '–') : resultPill(x.verdict)),
      el('span.fo-row__ip', { role: 'cell', class: `fo-row__ip${x._ip === interpWord('missing') ? ' is-missing' : ''}` }, x._ip ? [el('span.fo-mlabel', t('forschung.list.ip_label')), x._ip] : el('span.fo-muted', '–')),
      el('span.fo-row__date', { role: 'cell' }, date ? day(date) : '–'));
  }

  load();
}

const shorten = (s, n) => (String(s ?? '').length > n ? `${String(s).slice(0, n - 1)}…` : String(s ?? ''));
