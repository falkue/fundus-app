/**
 * Forschung › Übersicht nach Theorie und Serie (#forschung?view=uebersicht): a secondary page with two plain count
 * tables – per series, and per theory within a chosen series (theory ids are per series). Every count links into the
 * list with the matching filters. No colours, no shapes.
 * Data: GET /api/research (board, evidence_map), normalised by normBoard.
 */
// i18n: done
import { el } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';
import { arr, api, put, VERDICTS, VERDICT, seriesLabel, normBoard } from './forschung-lib.js';
import { backLink } from './forschung-finding.js';

let mapSeries = null;   // chosen series of the theory table, kept while the portal is open

export function render(root, ctx, alive) {
  const body = el('div.fo-overview', el('p.fo-muted', t('forschung.common.loading')));
  root.append(backLink(), el('h1.fo-title', t('forschung.overview.title')),
    el('p.fo-summary', t('forschung.overview.intro')), body);
  api('').then(normBoard).then((b) => { if (alive()) put(body, seriesTable(b.series), theoryTable(arr(b.evidence_map?.rows))); })
    .catch((e) => put(body, el('p', t('common.error.not_loadable', { msg: e.message }))));
}

const list = (params) => `#forschung?${new URLSearchParams(params)}`;
const cell = (n, href) => el('td.num', n ? el('a', { href }, fmt.int(n)) : el('span.fo-muted', '0'));

function seriesTable(series) {
  const rows = arr(series).filter((s) => s.hypotheses || s.findings);
  return el('section.fo-sec', el('h2', t('forschung.overview.by_series')), el('div.fo-tablewrap', el('table.fo-ctable',
    el('thead', el('tr', el('th', t('forschung.label.series')), el('th.num', t('forschung.overview.hypotheses')), ...VERDICTS.map((v) => el('th.num', VERDICT[v])), el('th.num', t('forschung.overview.findings')), el('th.num', t('forschung.list.ip_missing')))),
    el('tbody', rows.map((s) => {
      const sl = s.slug ?? 'none';
      return el('tr', el('td', el('a', { href: list({ series: sl }) }, s.slug ? seriesLabel(s) : t('forschung.series.none')), /^serie-\d/.test(s.slug ?? '') ? el('div.fo-muted', s.title ?? '') : null),
        cell(s.hypotheses, list({ series: sl, art: 'h' })),
        ...VERDICTS.map((v) => cell(s.verdicts?.[v], list({ series: sl, result: v }))),
        cell(s.findings, list({ series: sl, art: 'f' })),
        cell(s.interpretation_missing, list({ series: sl, ip: 'missing' })));
    })))));
}

function theoryTable(all) {
  const box = el('section.fo-sec', el('h2', t('forschung.overview.by_theory')));
  if (!all.length) { box.append(el('p.fo-muted', t('forschung.overview.no_theories'))); return box; }
  const seriesKeys = [...new Set(all.map((r) => r.series ?? ''))];
  const total = (sl) => all.filter((r) => (r.series ?? '') === sl).reduce((a, r) => a + VERDICTS.reduce((b, v) => b + (r[v] ?? 0), 0), 0);
  if (mapSeries === null || !seriesKeys.includes(mapSeries)) mapSeries = seriesKeys.slice().sort((a, b) => total(b) - total(a))[0];
  const sel = el('select.input.fo-select', { 'aria-label': t('forschung.label.series') }, seriesKeys.map((sl) => el('option', { value: sl }, sl ? seriesLabel(sl) : t('forschung.series.none'))));
  sel.value = mapSeries;
  const wrap = el('div.fo-tablewrap');
  const draw = () => {
    const rows = all.filter((r) => (r.series ?? '') === mapSeries);
    put(wrap, el('table.fo-ctable',
      el('thead', el('tr', el('th', t('forschung.label.theory')), ...VERDICTS.map((v) => el('th.num', VERDICT[v])), el('th.num', t('forschung.result.none')), el('th.num', t('forschung.overview.findings')))),
      el('tbody', rows.map((r) => {
        const th = `${r.series ?? ''}|${r.theory}`;
        return el('tr', el('td', r.name ?? r.theory, arr(r.scholars).length ? el('div.fo-muted', arr(r.scholars).join('; ')) : null),
          ...VERDICTS.map((v) => cell(r[v], list({ theory: th, result: v }))),
          cell(r.open, list({ theory: th, result: 'none' })),
          cell(r.findings, list({ theory: th, art: 'f' })));
      }))));
  };
  sel.addEventListener('change', () => { mapSeries = sel.value; draw(); });
  draw();
  box.append(el('label.fo-form__row.fo-form__row--inline', el('span', t('forschung.label.series')), sel), wrap);
  return box;
}
