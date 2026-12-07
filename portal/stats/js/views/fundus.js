/**
 * Ansicht „Fundus“ (#fundus): Kennzahlen des zentralen Evidenzarchivs auf dem Spark
 * (SQLite + MCP-Server). Quelle: landscape.json → fundus (erzeugt von fundus/metrics.py, stündlich).
 *
 * Aufbau: Kopfsatz + Kennzahlen · Zusammensetzung (Art × Status, Sichtbarkeit) · Projekte (+ Projekt × Art) ·
 * Folien und Grafiken (Exhibits: je Projekt, Versionen je Tag, Art, Grafiktypen, Dichte, Wiederverwendung) ·
 * Branchen × Themen, Regionen, Branchen · Zeitreihen (Perioden, Spannweite, Aktualität, längste Reihen) ·
 * Abdeckung über die Zeit (Kleinvielfache, gemeinsame Jahresachse, je eigene y-Skala) · Prognosen ·
 * Quellen · Datenqualität · Aktivität (30 Tage) · Betrieb (gemeinsamer Baustein mit dem Detail-Panel).
 *
 * Balken sind HTML (Raster mit minmax(0, …), Namen mit „…“ und title) – robust in Chrome und Safari.
 * Säulen und Kleinvielfache sind D3 in echten Pixeln; jede Achsenbeschriftung wird gemessen und
 * gekürzt bzw. ausgedünnt. Farben nur über Tokens/CSS-Klassen (Dark Mode ohne Neuzeichnen).
 * Fehlt fundus (Kollektor gescheitert), erscheint ein Fehlerzustand mit dem Kollektor-Text.
 */
// i18n: done
import { el, pageHead, chartFrame, card, legend, mark, emptyNote, dataTable, dl, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import * as tip from '../lib/tooltip.js';
import { responsive, svgPx } from '../lib/chart.js';
import { fitOne, wrapText, measure } from '../lib/svgtext.js';
import { sparkline } from '../charts/sparkline.js';
import { opsList, opsState } from './fundus-ops.js';
import { t, has } from '../../../js/lib/i18n.js';

const d3 = globalThis.d3;
const FUNDUS_PORTAL = 'http://127.0.0.1:8010/portal/';   // eigenständiges Fundus-Portal (Fundus-Server, nur im Tailnet)
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const arr = (v) => (Array.isArray(v) ? v : []);
const sum = (xs) => xs.reduce((s, v) => s + (isNum(v) ? v : 0), 0);
const share = (n, base) => (isNum(n) && isNum(base) && base > 0 ? n / base : null);

const KIND = { observation: t('stats.kind.observations'), forecast: t('stats.kind.forecasts'), study: t('stats.kind.studies'), quote: t('stats.kind.quotes'), practice: t('stats.kind.practices'), fact: t('stats.kind.facts') };
const KIND_ORDER = ['observation', 'fact', 'quote', 'study', 'practice', 'forecast'];
const STATUS = [
  { key: 'verified', label: t('common.stage.verified'), cls: 'fx-seg--ok', swatch: 'var(--state-ok)', state: 'ok' },
  { key: 'unverified', label: t('stats.status.unverified'), cls: 'fx-seg--unknown', hatch: true, state: 'unknown' },
  { key: 'disputed', label: t('stats.status.disputed'), cls: 'fx-seg--warn', swatch: 'var(--state-warn)', state: 'warn' },
  { key: 'retracted', label: t('stats.status.retracted'), cls: 'fx-seg--off', swatch: 'var(--state-off)', state: 'off' },
];
// Reihenfolge im Stapel geprüft (dataviz-Validator): Orange nie neben Koralle oder Grün, Grau trennt Grün und Koralle.
const OUTCOME = [
  { key: 'due', label: t('stats.outcome.due'), cls: 'fx-seg--warn', swatch: 'var(--state-warn)' },
  { key: 'open', label: t('stats.outcome.open'), cls: 'fx-seg--series', swatch: 'var(--chart-series)' },
  { key: 'hit', label: t('stats.outcome.hit'), cls: 'fx-seg--ok', swatch: 'var(--state-ok)' },
  { key: 'partly', label: t('stats.outcome.partly'), cls: 'fx-seg--ok-hatch', swatch: 'var(--state-ok)', hatch: true },
  { key: 'unresolvable', label: t('stats.outcome.unresolvable'), cls: 'fx-seg--off', swatch: 'var(--state-off)' },
  { key: 'miss', label: t('stats.outcome.miss'), cls: 'fx-seg--crit', swatch: 'var(--state-crit)' },
];
const PUB_TYPE = { academic: t('stats.pubtype.academic'), media: t('stats.pubtype.media'), vendor: t('stats.pubtype.vendor'), company: t('stats.pubtype.company'), official: t('stats.pubtype.official'), association: t('stats.pubtype.association'), consultancy: t('stats.pubtype.consultancy'), analyst: t('stats.pubtype.analyst'), ngo: t('stats.pubtype.ngo'), other: t('stats.pubtype.other'), unbekannt: t('stats.pubtype.unknown') };
const DOC_KIND = { article: t('stats.dockind.article'), paper: t('stats.dockind.paper'), report: t('stats.dockind.report'), website: t('stats.dockind.website'), survey_report: t('stats.dockind.survey_report'), press_release: t('stats.dockind.press_release'), other: t('stats.pubtype.other'), unbekannt: t('stats.pubtype.unknown'), dataset: t('stats.dockind.dataset'), book: t('stats.dockind.book'), video: t('stats.dockind.video'), podcast: t('stats.dockind.podcast'), interview: t('stats.dockind.interview') };

export function render(root, data, ctx) {
  const f = data.fundus && typeof data.fundus === 'object' ? data.fundus : null;
  const app = data.apps.find((a) => a.platform === 'service' && a.id === 'fundus') ?? null;
  if (!f) return renderUnavailable(root, data, app);

  const totals = f.totals ?? {};
  const items = isNum(f.itemsTotal) ? f.itemsTotal : sum(KIND_ORDER.map((k) => totals[k]));
  const projects = arr(f.byProject);
  const q = f.quality ?? {};
  const ser = f.series ?? {};
  const fc = f.forecasts ?? {};
  const src = f.sources ?? {};
  const act = f.activity ?? {};
  const svc = healthOf(f, app);
  const now = fmt.parseDate(f.generatedAt) ?? new Date();
  const verified = sum(arr(f.byKindStatus).map((r) => r.verified));

  // ---------- 1 Kopf + Kennzahlen
  root.append(pageHead({
    title: items ? t('stats.head.title', { items: fmt.int(items), count: items, projects: fmt.int(projects.length) }) : t('stats.head.title_empty'),
    accent: items ? t('stats.head.accent') : t('stats.head.accent_empty'),
    lede: [
      t('stats.head.lede_items', { n: fmt.int(items), count: items }),
      isNum(src.documents) ? t('stats.head.lede_documents', { docs: fmt.int(src.documents), publishers: fmt.int(totals.publisher) }) : null,
      isNum(q.verifiedShare) ? t('stats.head.lede_verified', { pct: fmt.pct(q.verifiedShare * 100, 1) }) : null,
      isNum(fc.byOutcome?.due) ? t('stats.head.lede_due', { n: fmt.int(fc.byOutcome.due), count: fc.byOutcome.due }) : null,
    ].filter(Boolean).join(' · ') + t('stats.head.lede_tail', { date: fmt.dateTime(f.generatedAt), ago: fmt.ago(f.generatedAt), db: isNum(f.db?.bytes) ? t('stats.head.lede_db', { size: fmt.bytes(f.db.bytes) }) : '' }),
  }));
  const ins = ctx.insight('fundus', { quiet: true }); if (ins) root.append(ins);

  const callsByDay = arr(act.toolCallsByDay);
  const today = String(f.generatedAt ?? '').slice(0, 10);
  const callsToday = isNum(app?.metrics?.toolCallsToday) ? app.metrics.toolCallsToday : (callsByDay.find((d) => d.date === today)?.calls ?? (callsByDay.length ? 0 : null));
  const grid = el('div.grid.grid--kpi.fx-kpis');
  grid.append(kpi({ label: t('stats.kpi.items'), value: fmt.int(items), foot: t('stats.kpi.items_foot', { projects: fmt.int(projects.length), series: fmt.int(totals.series) }), state: items ? 'ok' : 'unknown' }));
  grid.append(kpi({ label: t('stats.kpi.multi_period'), value: fmt.int(ser.multiPeriod), foot: t('stats.kpi.multi_period_foot', { total: fmt.int(ser.total), due: fmt.int(ser.dueForCheck) }), state: isNum(ser.dueForCheck) && ser.dueForCheck > 0 ? 'warn' : isNum(ser.multiPeriod) ? 'ok' : 'unknown' }));
  grid.append(kpi({ label: t('stats.kpi.verified_share'), value: isNum(q.verifiedShare) ? fmt.num1(q.verifiedShare * 100) : '–', unit: '%', meter: isNum(q.verifiedShare) ? q.verifiedShare : null, foot: t('stats.kpi.verified_foot', { verified: fmt.int(verified), items: fmt.int(items), disputed: fmt.int(q.disputed) }), state: isNum(q.verifiedShare) ? 'ok' : 'unknown' }));
  const dsm = f.datasets && !f.datasets.error ? f.datasets : null;
  if (dsm) {
    grid.append(kpi({ label: t('stats.kpi.datasets'), value: fmt.int(dsm.datasets), spark: arr(dsm.callsByDay).map((d) => d.add + d.search + d.use),
      foot: dsm.datasets ? t('stats.kpi.datasets_foot', { tables: fmt.int(dsm.tables), rows: fmt.int(dsm.rows), size: fmt.bytes(dsm.bytes_stored), due: arr(dsm.updateDue).length ? t('stats.kpi.datasets_due', { n: fmt.int(dsm.updateDue.length), count: dsm.updateDue.length }) : '' }) : t('stats.kpi.datasets_none'),
      state: dsm.failed || arr(dsm.updateDue).length ? 'warn' : dsm.datasets ? 'ok' : 'unknown' }));
  }
  const cl = f.cleanup && !f.cleanup.error ? f.cleanup : null;
  if (cl) {
    const sc = isNum(cl.score) ? cl.score : null;
    grid.append(kpi({ label: t('stats.kpi.quality'), value: sc === null ? '–' : fmt.num1(sc * 100), unit: '%', meter: sc,
      foot: sc === null ? t('stats.kpi.quality_unchecked') : t('stats.kpi.quality_foot', { affected: fmt.int(cl.affected), total: fmt.int(cl.total), open: fmt.int(cl.open_decisions) }),
      state: sc === null ? 'unknown' : sc >= 0.98 ? 'ok' : sc >= 0.9 ? 'warn' : 'crit' }));
  }
  grid.append(kpi({ label: t('stats.kpi.due_forecasts'), value: fmt.int(fc.byOutcome?.due), foot: t('stats.kpi.due_forecasts_foot', { total: fmt.int(fc.total), past: fmt.int(fc.pastTargetUnresolved), year: now.getFullYear() }), state: isNum(fc.byOutcome?.due) ? (fc.byOutcome.due > 0 ? 'warn' : 'ok') : 'unknown' }));
  grid.append(kpi({ label: t('stats.kpi.documents'), value: fmt.int(src.documents), foot: t('stats.kpi.documents_foot', { count: totals.publisher, publishers: fmt.int(totals.publisher), pct: isNum(src.top10Share) ? fmt.pct(src.top10Share * 100) : '–' }), state: isNum(src.documents) ? 'ok' : 'unknown' }));
  grid.append(kpi({ label: t('stats.kpi.calls_today'), value: isNum(callsToday) ? fmt.int(callsToday) : '–', spark: callsByDay.map((d) => d.calls), foot: t('stats.kpi.calls_foot', { n: fmt.int(act.sessionWrites7d), count: act.sessionWrites7d, extra: callsByDay.length ? '' : t('stats.kpi.calls_not_logged') }), state: callsByDay.length ? 'ok' : 'unknown' }));
  const ex = f.exhibits && typeof f.exhibits === 'object' ? f.exhibits : null;
  const exUse = ex?.usage ?? {};
  const exHits30 = sum(arr(exUse.searchHitsByDay).map((d) => d.searches));
  grid.append(kpi({ label: t('stats.kpi.exhibits'), value: ex ? fmt.int(ex.logical) : '–', spark: ex ? arr(ex.versionsByDay).map((d) => d.n) : null,
    foot: ex ? t('stats.kpi.exhibits_foot', { versions: fmt.int(ex.versions), projects: fmt.int(arr(ex.byProject).length), week: fmt.int(ex.versions7d) }) : t('stats.kpi.exhibits_missing'), state: ex ? (ex.logical ? 'ok' : 'unknown') : 'unknown' }));
  grid.append(kpi({ label: t('stats.kpi.views'), value: ex ? fmt.int(exUse.views30d) : '–', spark: ex ? arr(exUse.exhibitCallsByDay).map((d) => d.calls) : null,
    foot: ex ? t('stats.kpi.views_foot', { hits: fmt.int(exHits30), targeted: fmt.int(exUse.kindFilterSearches30d) }) : t('stats.kpi.views_none'), state: ex ? 'ok' : 'unknown' }));
  root.append(grid);

  // ---------- 2 Zusammensetzung · 3 Projekte
  root.append(sectionLabel(t('stats.section.stock')));
  const two = el('div.grid.grid--2');
  const kindRows = KIND_ORDER.map((k) => arr(f.byKindStatus).find((r) => r.kind === k) ?? null).filter(Boolean)
    .map((r) => ({ label: KIND[r.kind] ?? r.kind, values: Object.fromEntries(STATUS.map((s) => [s.key, r[s.key] ?? 0])) }));
  const f2 = chartFrame({ title: t('stats.stock.title'), accent: t('stats.stock.accent'), sub: t('stats.stock.sub'), legend: statusLegend() });
  if (kindRows.length) hbars(f2.plot, kindRows, { segments: STATUS, format: fmt.int, sort: true, valueText: (r) => fmt.int(sum(Object.values(r.values))), sub: (r) => t('stats.stock.verified_pct', { pct: fmt.pct(share(r.values.verified, sum(Object.values(r.values))) * 100) }) });
  else f2.plot.append(emptyNote(t('stats.stock.empty')));
  const vis = f.visibility ?? {};
  if (isNum(vis.public) || isNum(vis.internal)) f2.plot.append(visibilityBar(vis));
  f2.table([{ key: 'label', label: t('stats.col.kind') }, ...STATUS.map((s) => ({ key: s.key, label: s.label, num: true, render: (r) => fmt.int(r.values[s.key]) })), { key: 't', label: t('stats.col.total'), num: true, render: (r) => fmt.int(sum(Object.values(r.values))) }], kindRows);
  two.append(card({}, f2.el));

  const projRows = projects.map((p) => {
    const ver = isNum(p.verifiedShare) ? Math.round(p.verifiedShare * p.items) : null;
    return { label: p.project, values: { verified: ver ?? 0, unverified: ver === null ? p.items : p.items - ver }, items: p.items, vs: p.verifiedShare, byKind: p.byKind ?? {} };
  });
  const f3 = chartFrame({ title: t('stats.projects.title'), accent: t('stats.projects.accent'), sub: t('stats.projects.sub'),
    legend: legend([{ swatch: 'var(--state-ok)', label: t('common.stage.verified') }, { hatch: true, label: t('stats.status.not_verified') }]) });
  if (projRows.length) hbars(f3.plot, projRows, { segments: [STATUS[0], { ...STATUS[1], label: t('stats.status.not_verified') }], format: fmt.int, valueText: (r) => fmt.int(r.items), sub: (r) => (isNum(r.vs) ? t('stats.stock.verified_pct', { pct: fmt.pct(r.vs * 100) }) : t('stats.projects.share_unknown')), tipExtra: (r) => [[t('stats.kpi.verified_share'), isNum(r.vs) ? fmt.pct(r.vs * 100, 1) : null], ...KIND_ORDER.filter((k) => r.byKind[k]).map((k) => [KIND[k], fmt.int(r.byKind[k])])] });
  else f3.plot.append(emptyNote(t('stats.projects.empty')));
  f3.table([{ key: 'label', label: t('stats.col.project') }, { key: 'items', label: t('stats.col.items'), num: true, fmt: fmt.int }, { key: 'vs', label: t('common.stage.verified'), num: true, render: (r) => (isNum(r.vs) ? fmt.pct(r.vs * 100, 1) : '–') }], projRows);
  two.append(card({}, f3.el));
  root.append(two);

  // Projekt × Art (statt 6-farbiger Stapel: Werte lesbar, auch für kleine Projekte)
  if (projRows.length) {
    const kinds = KIND_ORDER.filter((k) => projRows.some((r) => r.byKind[k]));
    const fpk = chartFrame({ title: t('stats.project_kind.title'), accent: t('stats.project_kind.accent'), sub: t('stats.project_kind.sub'), legend: heatLegend() });
    heatTable(fpk.plot, { rows: projRows.map((r) => ({ label: r.label })), cols: kinds.map((k) => ({ label: KIND[k] })), values: projRows.map((r) => kinds.map((k) => r.byKind[k] ?? 0)), corner: t('stats.col.project'), vertical: false, minWidth: 520 });
    fpk.table([{ key: 'label', label: t('stats.col.project') }, ...kinds.map((k) => ({ key: k, label: KIND[k], num: true, render: (r) => fmt.int(r.byKind[k] ?? 0) }))], projRows);
    root.append(card({}, fpk.el));
  }

  // ---------- 3b Folien und Grafiken (Exhibits)
  root.append(sectionLabel(t('stats.kpi.exhibits')));
  root.append(el('div.row.fx-portal', el('a.btn.btn--primary', { href: FUNDUS_PORTAL, target: '_blank', rel: 'noopener' }, t('stats.exhibits.portal_link')),
    el('span.small.muted', t('stats.exhibits.portal_note'))));
  if (ex) renderExhibits(root, ex, now);
  else root.append(card({}, emptyNote(t('stats.exhibits.missing'))));

  if (dsm) renderDatasets(root, dsm);

  // ---------- 4 Branchen × Themen · Regionen · Branchen
  root.append(sectionLabel(t('stats.section.topics')));
  const mx = f.matrix ?? {};
  const fm = chartFrame({ title: t('stats.topics.matrix_title'), accent: t('stats.topics.matrix_accent'), sub: t('stats.topics.matrix_sub', { industries: fmt.int(f.vocab?.industry), topics: fmt.int(f.vocab?.topic), regions: fmt.int(f.vocab?.region) }), legend: heatLegend() });
  if (arr(mx.rows).length && arr(mx.cols).length) {
    heatTable(fm.plot, { rows: mx.rows, cols: mx.cols, values: arr(mx.values), corner: t('stats.col.industry'), vertical: true, minWidth: 640 });
    fm.table([{ key: 'label', label: t('stats.col.industry') }, ...mx.cols.map((c, j) => ({ key: `c${j}`, label: c.label ?? c.value, num: true, render: (r) => fmt.int(r.vals[j]) }))], mx.rows.map((r, i) => ({ label: r.label ?? r.value, vals: arr(mx.values[i]) })));
  } else fm.plot.append(emptyNote(t('stats.topics.matrix_empty')));
  root.append(card({}, fm.el));

  const four = el('div.grid.grid--2');
  four.append(card({}, simpleBars(t('stats.topics.regions'), t('stats.topics.regions'), t('stats.topics.regions_sub'), arr(f.byRegion).slice(0, 12).map((r) => ({ label: r.label ?? r.value, n: r.items, sub: r.parent ? t('stats.topics.region_parent', { parent: labelOf(f.byRegion, r.parent) }) : null })), t('stats.col.region')).el));
  four.append(card({}, simpleBars(t('stats.topics.industries'), t('stats.topics.industries'), t('stats.topics.industries_sub'), arr(f.byIndustry).map((r) => ({ label: r.label ?? r.value, n: r.items, sub: r.parent ? t('stats.topics.industry_parent', { parent: labelOf(f.byIndustry, r.parent) }) : null })), t('stats.col.industry')).el));
  root.append(four);

  // ---------- 5 Zeitreihen
  root.append(sectionLabel(t('stats.section.series')));
  root.append(el('div.fx-stats', [
    stat(t('stats.section.series'), fmt.int(ser.total), t('stats.series.with_obs', { n: fmt.int(ser.withObservations) })),
    stat(t('stats.series.multi_period'), fmt.int(ser.multiPeriod), isNum(share(ser.multiPeriod, ser.total)) ? t('stats.series.multi_share', { pct: fmt.pct(share(ser.multiPeriod, ser.total) * 100) }) : null),
    stat(t('stats.series.due'), fmt.int(ser.dueForCheck), t('stats.series.due_sub'), isNum(ser.dueForCheck) && ser.dueForCheck > 0 ? 'warn' : 'ok'),
    stat(t('stats.series.never'), fmt.int(ser.neverChecked), t('stats.series.never_sub'), isNum(ser.neverChecked) && ser.neverChecked > 0 ? 'warn' : 'ok'),
  ]));
  const three = el('div.grid.grid--3');
  const hist = arr(ser.periodsHistogram).map((h) => ({ label: h.periods, value: h.series, cls: h.periods === '1' ? 'fx-col--soft' : 'fx-col' }));
  three.append(card({}, colFrame(t('stats.series.periods_title'), t('stats.series.periods_accent'), t('stats.series.periods_sub'), hist, t('stats.series.periods_accent'), t('stats.series.axis_series'),
    legend([{ swatch: 'var(--chart-series)', label: t('stats.series.legend_multi') }, { swatch: 'var(--chart-series-2)', label: t('stats.series.legend_single') }])).el));
  three.append(card({}, colFrame(t('stats.series.span_title'), t('stats.series.span_accent'), t('stats.series.span_sub'), arr(ser.spanYears).map((h) => ({ label: h.span === '0' ? '< 1' : h.span, value: h.series, cls: 'fx-col' })), t('stats.series.axis_years'), t('stats.series.axis_series')).el));
  three.append(card({}, colFrame(t('stats.series.fresh_title'), t('stats.series.fresh_accent'), t('stats.series.fresh_sub', { year: now.getFullYear() }),
    arr(ser.freshness).map((h) => ({ label: bucketLabel(h), value: h.series, cls: h.code === 'none' || /ohne/.test(h.bucket) ? 'fx-col--hatch' : 'fx-col' })), t('stats.series.axis_age'), t('stats.series.axis_series')).el));
  root.append(three);
  const topCard = card({ title: t('stats.series.top_title'), accent: t('stats.series.top_accent'), sub: t('stats.series.top_sub') });
  topCard.append(dataTable([
    { key: 'name', label: t('stats.col.series'), render: (r) => el('span.fx-cell-clamp', { title: `${r.name ?? r.id}${r.id ? ` (${r.id})` : ''}` }, r.name ?? r.id) },
    { key: 'publisher', label: t('stats.col.publisher'), render: (r) => el('span.fx-cell-clamp', { title: r.publisher ?? '' }, r.publisher ?? '–') },
    { key: 'periods', label: t('stats.series.periods_accent'), num: true, fmt: fmt.int },
    { key: 'range', label: t('stats.col.range'), render: (r) => `${r.first ?? '?'} – ${r.last ?? '?'}` },
    { key: 'unit', label: t('stats.col.unit'), render: (r) => r.unit ?? '–' },
  ], arr(ser.top), { compact: true, empty: t('stats.series.top_empty') }));
  root.append(topCard);

  // ---------- 6 Abdeckung über die Zeit
  root.append(sectionLabel(t('stats.section.coverage')));
  const cov = f.coverage ?? {};
  const covPanels = [
    { key: 'obs', title: t('stats.coverage.obs'), rows: arr(cov.observationsByYear) },
    { key: 'doc', title: t('stats.coverage.doc'), rows: arr(cov.documentsByPublishedYear) },
    { key: 'fc', title: t('stats.coverage.fc'), rows: arr(cov.forecastTargetYears) },
  ];
  const allYears = covPanels.flatMap((p) => p.rows.map((r) => r.year)).filter(isNum);
  const f6 = chartFrame({ title: t('stats.coverage.title'), accent: t('stats.coverage.accent'), sub: t('stats.coverage.sub', { year: now.getFullYear() }) });
  if (allYears.length) {
    const y0 = Math.min(...allYears), y1 = Math.max(...allYears, now.getFullYear());
    const cats = d3.range(y0, y1 + 1);
    panelColumns(f6.plot, { cats, catLabel: String, tickEvery: 5, marker: now.getFullYear(), panels: covPanels.map((p) => ({ title: p.title, values: new Map(p.rows.map((r) => [r.year, r.n])) })), tipTitle: (c) => t('stats.coverage.tip_year', { year: c }) });
    f6.table([{ key: 'year', label: t('stats.col.year') }, ...covPanels.map((p) => ({ key: p.key, label: p.title, num: true, render: (r) => fmt.int(r[p.key] ?? 0) }))],
      cats.map((y) => ({ year: y, ...Object.fromEntries(covPanels.map((p) => [p.key, p.rows.find((r) => r.year === y)?.n ?? 0])) })).filter((r) => covPanels.some((p) => r[p.key])).reverse());
  } else f6.plot.append(emptyNote(t('stats.coverage.empty')));
  root.append(card({}, f6.el));

  // ---------- 7 Prognosen
  root.append(sectionLabel(t('stats.kind.forecasts')));
  const seven = el('div.grid.grid--2');
  const byT = arr(fc.byTargetYear).filter((r) => isNum(r.year));
  const present = OUTCOME.filter((o) => byT.some((r) => r[o.key] > 0));
  const f7 = chartFrame({ title: t('stats.coverage.fc'), accent: t('stats.forecast.accent'), sub: t('stats.forecast.sub', { later: byT.some((r) => r.year > now.getFullYear() + 12) ? t('stats.forecast.sub_later', { year: now.getFullYear() + 12 }) : '' }),
    legend: legend(present.map((o) => (o.hatch ? { hatch: true, label: o.label } : { swatch: o.swatch, label: o.label }))) });
  if (byT.length) {
    const cut = now.getFullYear() + 12;
    const yMin = Math.min(...byT.map((r) => r.year)), yMax = Math.min(cut, Math.max(...byT.map((r) => r.year)));
    const cats = d3.range(yMin, yMax + 1).map(String);
    const rowsMap = new Map(cats.map((c) => [c, Object.fromEntries(OUTCOME.map((o) => [o.key, 0]))]));
    const later = byT.filter((r) => r.year > cut);
    const LATER = t('stats.forecast.later');
    if (later.length) { cats.push(LATER); rowsMap.set(LATER, Object.fromEntries(OUTCOME.map((o) => [o.key, 0]))); }
    for (const r of byT) { const k = r.year > cut ? LATER : String(r.year); const row = rowsMap.get(k); for (const o of OUTCOME) row[o.key] += r[o.key] ?? 0; }
    stackedColumns(f7.plot, { cats, rows: rowsMap, segments: present.length ? present : OUTCOME.slice(0, 2), shadeBefore: String(now.getFullYear()), shadeLabel: t('stats.forecast.shade'), tickEvery: 2, tipTitle: (c) => (c === LATER ? t('stats.forecast.tip_later', { year: cut }) : t('stats.forecast.tip_year', { year: c })) });
    f7.table([{ key: 'year', label: t('stats.forecast.accent') }, ...OUTCOME.map((o) => ({ key: o.key, label: o.label, num: true, fmt: fmt.int }))], byT);
  } else f7.plot.append(emptyNote(t('stats.forecast.empty')));
  seven.append(card({}, f7.el));

  const res = card({ title: t('stats.resolution.title'), accent: t('stats.resolution.title'), sub: t('stats.resolution.sub') });
  const bo = fc.byOutcome ?? {};
  res.append(el('div.fx-stats.fx-stats--tight', [
    stat(t('stats.resolution.total'), fmt.int(fc.total), null),
    stat(t('stats.outcome.open'), fmt.int(bo.open), t('stats.resolution.open_sub')),
    stat(t('stats.outcome.due'), fmt.int(bo.due), t('stats.resolution.due_sub'), isNum(bo.due) && bo.due > 0 ? 'warn' : 'ok'),
    stat(t('stats.resolution.resolved'), fmt.int(fc.resolved), isNum(fc.resolved) && fc.resolved > 0 ? t('stats.resolution.resolved_sub', { hit: fmt.int(bo.hit), partly: fmt.int(bo.partly), miss: fmt.int(bo.miss) }) : t('stats.resolution.none_yet')),
  ]));
  if (isNum(fc.hitRate) && fc.resolved > 0) {
    res.append(el('div.compare', el('div.compare__num', fmt.pct(fc.hitRate * 100)), el('div', el('div', t('stats.resolution.hit_rate', { n: fmt.int(fc.resolved), count: fc.resolved })), el('div.small.muted', t('stats.resolution.hit_rate_note')))));
  } else res.append(emptyNote(t('stats.resolution.empty', { past: isNum(fc.pastTargetUnresolved) && fc.pastTargetUnresolved ? t('stats.resolution.empty_past', { n: fmt.int(fc.pastTargetUnresolved), count: fc.pastTargetUnresolved }) : '' })));
  res.append(dl([[t('stats.resolution.linked'), isNum(fc.linkedToSeries) ? t('stats.resolution.linked_value', { n: fmt.int(fc.linkedToSeries), total: fmt.int(fc.total) }) : null], [t('stats.resolution.past_unresolved'), isNum(fc.pastTargetUnresolved) ? fmt.int(fc.pastTargetUnresolved) : null]]));
  seven.append(res);
  root.append(seven);
  const due = card({ title: t('stats.kpi.due_forecasts'), accent: t('stats.due.accent'), sub: t('stats.due.sub', { max: arr(fc.dueList).length >= 12 ? t('stats.due.sub_max') : '' }) });
  due.append(dataTable([
    { key: 'target_period', label: t('stats.col.target'), render: (r) => r.target_period ?? '–' },
    { key: 'statement', label: t('stats.col.statement'), render: (r) => el('span.fx-cell-clamp.fx-cell-clamp--wide', { title: r.statement ?? '' }, r.statement ?? '–') },
    { key: 'value', label: t('stats.col.value'), num: true, render: (r) => (isNum(r.value) ? `${fmt.num1(r.value).replace(/\.0$/, '')}${r.unit ? ` ${r.unit}` : ''}` : '–') },
    { key: 'who', label: t('stats.col.source'), render: (r) => el('span.fx-cell-clamp', { title: r.who ?? '' }, r.who ?? '–') },
  ], arr(fc.dueList), { compact: true, empty: t('stats.due.empty') }));
  root.append(due);

  // ---------- 8 Quellen
  root.append(sectionLabel(t('stats.section.sources')));
  const eight = el('div.grid.grid--2');
  const pt = arr(src.publisherTypes).map((r) => ({ label: PUB_TYPE[r.type] ?? r.type, n: r.documents, sub: t('stats.sources.publishers_n', { n: fmt.int(r.publishers), count: r.publishers }) }));
  eight.append(card({}, simpleBars(t('stats.sources.by_type_title'), t('stats.sources.by_type_accent'), t('stats.sources.by_type_sub'), pt, t('stats.col.type'), { unit: t('stats.unit.documents') }).el));
  const tp = arr(src.topPublishers).map((r) => ({ label: r.name ?? r.id, n: r.items, sub: t('stats.sources.top_sub', { type: PUB_TYPE[r.type] ?? r.type ?? t('stats.sources.type_unknown'), docs: t('stats.sources.documents_n', { n: fmt.int(r.documents), count: r.documents }) }) }));
  eight.append(card({}, simpleBars(t('stats.sources.top_title'), t('stats.sources.top_accent'), t('stats.sources.top_bars_sub'), tp, t('stats.col.publisher_short'), { unit: t('stats.col.items') }).el));
  root.append(eight);
  const eight2 = el('div.grid.grid--2');
  const dk = Object.entries(src.byKind ?? {}).map(([k, n]) => ({ label: DOC_KIND[k] ?? k, n }));
  eight2.append(card({}, simpleBars(t('stats.sources.doc_kinds'), t('stats.sources.doc_kinds'), t('stats.sources.doc_kinds_sub'), dk, t('stats.col.kind'), { unit: t('stats.unit.documents') }).el));
  const ac = card({ title: t('stats.sources.access_title'), accent: t('stats.sources.access_accent'), sub: t('stats.sources.access_sub') });
  const doc = src.documents;
  const sb = el('div.fx-shares');
  sb.append(shareRow(t('stats.sources.with_url'), src.withUrl, doc, t('stats.sources.with_url_note')));
  sb.append(shareRow(t('stats.sources.with_doi'), src.withDoi, doc, t('stats.sources.with_doi_note')));
  sb.append(shareRow(t('stats.sources.vendor'), src.vendor, doc, t('stats.sources.vendor_note')));
  sb.append(shareRow(t('stats.sources.top10'), isNum(src.top10Share) ? src.top10Share : null, 1, t('stats.sources.top10_note'), true));
  sb.append(shareRow(t('stats.sources.single_doc'), src.publishersWithOneDocument, totals.publisher, t('stats.sources.single_doc_note')));
  ac.append(sb);
  eight2.append(ac);
  root.append(eight2);

  // ---------- 9 Datenqualität
  root.append(sectionLabel(t('stats.kpi.quality')));
  if (cl) root.append(renderCleanup(cl, ctx));
  const nine = el('div.grid.grid--2');
  const qc = card({ title: t('stats.quality.gaps_title'), accent: t('stats.quality.gaps_accent'), sub: t('stats.quality.gaps_sub') });
  // Vierter Wert: Schlüssel des Hinweises „{n} von {base} <Grundmenge>“ (ganzer Satz je Grundmenge, keine Verkettung).
  const qrows = [
    [t('stats.quality.obs_no_population'), q.observationsWithoutPopulation, totals.observation, 'stats.quality.of_observations'],
    [t('stats.quality.quotes_no_speaker'), q.quotesWithoutSpeaker, totals.quote, 'stats.quality.of_quotes'],
    [t('stats.quality.obs_no_period'), q.observationsWithoutPeriod, totals.observation, 'stats.quality.of_observations'],
    [t('stats.quality.obs_no_unit'), q.observationsWithoutUnit, totals.observation, 'stats.quality.of_observations'],
    [t('stats.quality.items_no_source'), q.itemsWithoutSource, items, 'stats.quality.of_items'],
    [t('stats.quality.disputed'), q.disputed, items, 'stats.quality.of_items'],
    [t('stats.quality.retracted'), q.retracted, items, 'stats.quality.of_items'],
  ];
  const ql = el('div.fx-shares');
  for (const [label, n, base, whatKey] of qrows) ql.append(shareRow(label, n, base, t(whatKey, { n: fmt.int(n), base: fmt.int(base) }), false, true));
  qc.append(ql);
  qc.append(el('p.small.muted', t('stats.quality.merged', { n: fmt.int(q.mergedDuplicates), count: q.mergedDuplicates })));
  nine.append(qc);
  const units = arr(q.unitsTop).map((u) => ({ label: u.unit, n: u.n }));
  const uf = simpleBars(t('stats.quality.units_title'), t('stats.quality.units_accent'), t('stats.quality.units_sub', { n: fmt.int(q.distinctUnits) }), units, t('stats.col.unit'), { unit: t('stats.unit.obs_short') });
  nine.append(card({}, uf.el));
  root.append(nine);

  // ---------- 10 Aktivität (30 Tage)
  root.append(sectionLabel(t('stats.section.activity')));
  const ten = el('div.grid.grid--2');
  const end = d3.timeDay.floor(now);
  const days = d3.timeDays(d3.timeDay.offset(end, -29), d3.timeDay.offset(end, 1)).map((d) => d3.timeFormat('%Y-%m-%d')(d));
  const actDays = arr(act.days);
  const f10 = chartFrame({ title: t('stats.activity.changes_title'), accent: t('stats.activity.changes_accent'), sub: t('stats.activity.changes_sub') });
  if (actDays.length) {
    const pick = (k) => new Map(actDays.map((d) => [d.date, d[k] ?? 0]));
    panelColumns(f10.plot, { cats: days, catLabel: (c) => fmt.dateShort(c), tickEvery: 7, panels: [{ title: t('stats.activity.imports'), values: pick('imports') }, { title: t('stats.activity.sessions_mcp'), values: pick('sessions') }, { title: t('stats.activity.maintenance'), values: pick('maintenance') }], tipTitle: (c) => fmt.date(c), panelH: 64 });
    if (actDays.length < 3) f10.setHint(t('stats.activity.few_days', { n: actDays.length, count: actDays.length, date: fmt.date(actDays[0].date) }));
  } else f10.plot.append(emptyNote(t('stats.activity.changes_empty')));
  f10.table([{ key: 'date', label: t('stats.col.day'), render: (r) => fmt.date(r.date) }, { key: 'imports', label: t('stats.activity.imports'), num: true, fmt: fmt.int }, { key: 'sessions', label: t('stats.activity.sessions'), num: true, fmt: fmt.int }, { key: 'maintenance', label: t('stats.activity.maintenance'), num: true, fmt: fmt.int }], [...actDays].reverse());
  ten.append(card({}, f10.el));
  const byTool = arr(act.toolCalls30d);
  const f10b = chartFrame({ title: t('stats.activity.calls_title'), accent: t('stats.activity.calls_accent'), sub: t('stats.activity.calls_sub') });
  if (callsByDay.length) {
    panelColumns(f10b.plot, { cats: days, catLabel: (c) => fmt.dateShort(c), tickEvery: 7, panels: [{ title: t('stats.activity.calls_per_day'), values: new Map(callsByDay.map((d) => [d.date, d.calls])) }], tipTitle: (c) => fmt.date(c), panelH: 72 });
  }
  if (byTool.length) hbars(f10b.plot, byTool.map((tc) => ({ label: tc.tool, values: { n: tc.calls } })), { segments: [{ key: 'n', label: t('stats.activity.calls'), cls: 'fx-seg--series' }], format: fmt.int, sort: true });
  if (!callsByDay.length && !byTool.length) f10b.plot.append(emptyNote(t('stats.activity.calls_empty')));
  f10b.plot.append(dl([
    [t('stats.activity.last_import'), act.lastImport ? t('stats.activity.when', { date: fmt.dateTime(act.lastImport), ago: fmt.ago(act.lastImport) }) : null],
    [t('stats.activity.last_session_write'), act.lastSessionWrite ? t('stats.activity.when', { date: fmt.dateTime(act.lastSessionWrite), ago: fmt.ago(act.lastSessionWrite) }) : null],
    [t('stats.activity.writes_7d'), isNum(act.sessionWrites7d) ? fmt.int(act.sessionWrites7d) : null],
    [t('stats.activity.inserts_30d'), isNum(act.sessionInserts30d) ? fmt.int(act.sessionInserts30d) : null],
  ]));
  f10b.table([{ key: 'tool', label: t('stats.col.tool') }, { key: 'calls', label: t('stats.activity.calls_30d'), num: true, fmt: fmt.int }], byTool);
  ten.append(card({}, f10b.el));
  root.append(ten);

  // ---------- 11 Betrieb
  root.append(sectionLabel(t('stats.section.ops')));
  const st = opsState(svc);
  root.append(card({ title: t('stats.ops.title'), accent: t('stats.section.ops'), sub: t('stats.ops.sub', { state: { ok: t('stats.ops.state_ok'), warn: t('stats.ops.state_warn'), crit: t('stats.ops.state_crit'), unknown: t('stats.ops.state_unknown') }[st] ?? st }) }, opsList(svc)));
}

/* ---------------------------------------------------------------- Folien und Grafiken */
const EX_KIND = { chart: t('stats.exkind.chart'), slide: t('stats.exkind.slide'), section: t('stats.exkind.section'), poster: t('stats.exkind.poster') };
const EX_KIND_SUB = { chart: t('stats.exkind.chart_sub'), slide: t('stats.exkind.slide_sub'), section: t('stats.exkind.section_sub'), poster: t('stats.exkind.poster_sub') };
const EX_PALETTE = { hsg: t('stats.palette.hsg'), blue: t('stats.palette.blue') };
const EX_POLICY = {
  share_everything: [t('stats.policy.share_everything'), t('stats.policy.share_everything_note')],
  internal_default: [t('stats.policy.internal_default'), t('stats.policy.internal_default_note')],
  auto_sources: [t('stats.policy.auto_sources'), t('stats.policy.auto_sources_note')],
};
const EX_DENSITY = [
  { key: 'OK', label: 'OK', cls: 'fx-seg--ok', swatch: 'var(--state-ok)' },
  { key: 'CHECK', label: t('stats.density.check'), cls: 'fx-seg--warn', swatch: 'var(--state-warn)' },
  { key: 'SPLIT', label: t('stats.density.split'), cls: 'fx-seg--crit', swatch: 'var(--state-crit)' },
];

const DS_PORTAL = `${FUNDUS_PORTAL}#daten`;
function renderDatasets(root, d) {
  root.append(sectionLabel(t('stats.kpi.datasets')));
  root.append(el('div.row.fx-portal', el('a.btn.btn--primary', { href: DS_PORTAL, target: '_blank', rel: 'noopener' }, t('stats.datasets.portal_link')),
    el('span.small.muted', t('stats.datasets.portal_note'))));
  if (!d.datasets) { root.append(card({}, emptyNote(t('stats.datasets.empty')))); return; }
  const top = el('div.grid.grid--2');
  const st = card({ title: t('stats.section.stock'), accent: t('stats.section.stock'), sub: t('stats.datasets.stock_sub') });
  st.append(el('div.fx-stats',
    stat(t('stats.kpi.datasets'), fmt.int(d.datasets), t('stats.datasets.versions_sub', { n: fmt.int(d.with_versions), removed: d.removed ? t('stats.datasets.removed', { n: fmt.int(d.removed) }) : '' })),
    stat(t('stats.datasets.tables'), fmt.int(d.tables), t('stats.datasets.documents_sub', { n: fmt.int(d.documents) })),
    stat(t('stats.col.rows'), fmt.int(d.rows), t('stats.datasets.columns_sub', { n: fmt.int(d.columns) })),
    stat(t('stats.datasets.storage'), fmt.bytes(d.bytes_stored), t('stats.datasets.current_sub', { size: fmt.bytes(d.bytes_current) })),
    stat(t('stats.datasets.described'), t('stats.datasets.described_value', { n: fmt.int(d.described), total: fmt.int(d.datasets) }), d.pending ? t('stats.datasets.pending', { n: fmt.int(d.pending) }) : t('stats.datasets.by_model'), d.failed ? 'warn' : d.pending ? 'unknown' : 'ok'),
    stat(t('stats.datasets.internal'), fmt.int(d.internal), t('stats.datasets.internal_sub')),
    stat(t('stats.datasets.update_due'), fmt.int(arr(d.updateDue).length), t('stats.datasets.tracked_sub', { n: fmt.int(d.tracked ?? 0) }), arr(d.updateDue).length ? 'warn' : (d.tracked ? 'ok' : null))));
  if (arr(d.updateDue).length) {
    st.append(el('p.small', el('strong', t('stats.datasets.new_edition_due')), ...arr(d.updateDue).flatMap((x, i) => [i ? ' · ' : '',
      el('a', { href: `${FUNDUS_PORTAL}#daten?d=${x.slug}`, target: '_blank', rel: 'noopener', title: x.update_hint ?? '' }, x.title), x.next_expected ? ` (${x.next_expected})` : ''])));
  }
  top.append(st);
  const lg = card({ title: t('stats.datasets.largest_title'), accent: t('stats.datasets.largest_accent'), sub: t('stats.datasets.largest_sub') });
  lg.append(dataTable([
    { key: 'title', label: t('stats.col.dataset'), render: (r) => el('a.fx-cell-clamp', { href: `${FUNDUS_PORTAL}#daten?d=${r.slug}`, target: '_blank', rel: 'noopener', title: r.title }, r.title) },
    { key: 'rows', label: t('stats.col.rows'), num: true, render: (r) => fmt.int(r.rows) },
    { key: 'bytes', label: t('stats.col.size'), num: true, render: (r) => fmt.bytes(r.bytes) },
  ], arr(d.largest), { compact: true }));
  top.append(lg);
  root.append(top);
  const mid = el('div.grid.grid--2');
  mid.append(card({}, simpleBars(t('stats.datasets.by_project_title'), t('stats.accent.project'), t('stats.datasets.by_project_sub'), arr(d.byProject).map((r) => ({ label: r.project, n: r.datasets })), t('stats.col.project'), { unit: t('stats.kpi.datasets') }).el));
  mid.append(card({}, simpleBars(t('stats.datasets.formats'), t('stats.datasets.formats'), t('stats.datasets.formats_sub'), arr(d.formats).map((r) => ({ label: r.format, sub: fmt.bytes(r.bytes), n: r.files })), t('stats.col.format'), { unit: t('stats.unit.files') }).el));
  root.append(mid);
  const days = arr(d.callsByDay).map((x) => x.date);
  const fu = chartFrame({ title: t('stats.datasets.usage_title'), accent: t('stats.datasets.usage_accent'), sub: t('stats.datasets.usage_sub') });
  if (days.length) {
    panelColumns(fu.plot, { cats: days, catLabel: (c) => fmt.dateShort(c), tickEvery: 7, panelH: 52, tipTitle: (c) => fmt.date(c), panels: [
      { title: t('stats.datasets.panel_added'), values: new Map(arr(d.addedByDay).map((x) => [x.date, x.n])) },
      { title: t('stats.datasets.panel_searched'), values: new Map(arr(d.callsByDay).map((x) => [x.date, x.search])) },
      { title: t('stats.datasets.panel_used'), values: new Map(arr(d.callsByDay).map((x) => [x.date, x.use])) }] });
    const added = new Map(arr(d.addedByDay).map((x) => [x.date, x.n]));
    fu.table([{ key: 'date', label: t('stats.col.day'), render: (r) => fmt.date(r.date) }, { key: 'added', label: t('stats.datasets.col_added'), num: true }, { key: 'search', label: t('stats.datasets.col_searched'), num: true },
      { key: 'use', label: t('stats.datasets.col_used'), num: true }], [...arr(d.callsByDay)].reverse().map((x) => ({ ...x, added: added.get(x.date) ?? 0 })));
  }
  const nw = card({ title: t('stats.datasets.newest_title'), accent: t('stats.datasets.newest_accent') });
  nw.append(dataTable([
    { key: 'title', label: t('stats.col.dataset'), render: (r) => el('a.fx-cell-clamp', { href: `${FUNDUS_PORTAL}#daten?d=${r.slug}`, target: '_blank', rel: 'noopener', title: r.title }, r.title) },
    { key: 'created_at', label: t('stats.datasets.col_created'), render: (r) => fmt.dateTime(String(r.created_at).replace(' ', 'T')) },
    { key: 'by', label: t('stats.datasets.col_by'), render: (r) => (r.by ?? '–').replace(/^mcp:?/, t('stats.datasets.by_session')) },
  ], arr(d.newest), { compact: true }));
  const bot = el('div.grid.grid--2');
  bot.append(card({}, fu.el), nw);
  root.append(bot);
}

function renderExhibits(root, ex, now) {
  const projects = arr(ex.byProject);
  const decks = ex.decks ?? {};
  const dens = ex.density ?? {};
  const use = ex.usage ?? {};
  const pol = EX_POLICY[ex.policy] ?? [ex.policy ?? t('stats.pubtype.unknown'), null];
  root.append(el('div.fx-stats', [
    stat(t('stats.exhibits.slides'), fmt.int(ex.logical), t('stats.exhibits.logical_sub')),
    stat(t('stats.exhibits.versions'), fmt.int(ex.versions), isNum(ex.logical) && ex.logical > 0 ? t('stats.exhibits.per_slide', { n: fmt.num1(ex.versions / ex.logical) }) : null),
    stat(t('stats.exhibits.decks'), fmt.int(decks.count), isNum(decks.memberships) ? t('stats.exhibits.deck_places', { n: fmt.int(decks.memberships) }) : null),
    stat(t('stats.exhibits.with_script'), isNum(ex.withScriptShare) ? fmt.pct(ex.withScriptShare * 100) : '–', t('stats.exhibits.with_script_sub')),
    stat(t('stats.exhibits.sharing'), pol[0], t('stats.exhibits.sharing_sub', { shared: fmt.int(ex.shared), internal: fmt.int(ex.internal) }), ex.policy === 'share_everything' ? 'ok' : null),
  ]));

  const two = el('div.grid.grid--2');
  const projRows = projects.map((p) => ({ label: p.project, values: { logical: p.logical ?? 0, more: Math.max(0, (p.versions ?? 0) - (p.logical ?? 0)) }, p }))
    .sort((a, b) => b.values.logical - a.values.logical);   // nach Folien, nicht nach Versionen (Zahl rechts = Folien)
  const fp = chartFrame({ title: t('stats.exhibits.by_project_title'), accent: t('stats.accent.project'), sub: t('stats.exhibits.by_project_sub'),
    legend: legend([{ swatch: 'var(--chart-series)', label: t('stats.exhibits.slides') }, { swatch: 'var(--chart-series-2)', label: t('stats.exhibits.more_versions') }]) });
  if (projRows.length) hbars(fp.plot, projRows, { segments: [{ key: 'logical', label: t('stats.exhibits.slides'), cls: 'fx-seg--series' }, { key: 'more', label: t('stats.exhibits.more_versions'), cls: 'fx-seg--soft' }], format: fmt.int,
    valueText: (r) => fmt.int(r.p.logical), sub: (r) => t('stats.exhibits.project_sub', { versions: fmt.int(r.p.versions), decks: t('stats.exhibits.decks_n', { n: fmt.int(r.p.decks), count: r.p.decks }) }) });
  else fp.plot.append(emptyNote(t('stats.exhibits.empty')));
  fp.table([{ key: 'label', label: t('stats.col.project') }, { key: 'l', label: t('stats.exhibits.slides'), num: true, render: (r) => fmt.int(r.p.logical) }, { key: 'v', label: t('stats.exhibits.versions'), num: true, render: (r) => fmt.int(r.p.versions) }, { key: 'd', label: t('stats.exhibits.decks'), num: true, render: (r) => fmt.int(r.p.decks) }], projRows);
  two.append(card({}, fp.el));

  const end = d3.timeDay.floor(now);
  const days = d3.timeDays(d3.timeDay.offset(end, -29), d3.timeDay.offset(end, 1)).map((d) => d3.timeFormat('%Y-%m-%d')(d));
  const vbd = arr(ex.versionsByDay);
  const fv = chartFrame({ title: t('stats.exhibits.per_day_title'), accent: t('stats.exhibits.per_day_accent'), sub: t('stats.exhibits.per_day_sub') });
  if (vbd.length) {
    panelColumns(fv.plot, { cats: days, catLabel: (c) => fmt.dateShort(c), tickEvery: 7, panels: [{ title: t('stats.exhibits.new_versions'), values: new Map(vbd.map((d) => [d.date, d.n])) }], tipTitle: (c) => fmt.date(c), panelH: 96 });
    fv.plot.append(dl([[t('stats.exhibits.new_7d'), fmt.int(ex.versions7d)], [t('stats.exhibits.new_30d'), fmt.int(ex.versions30d)]]));
  } else fv.plot.append(emptyNote(t('stats.exhibits.per_day_empty')));
  fv.table([{ key: 'date', label: t('stats.col.day'), render: (r) => fmt.date(r.date) }, { key: 'n', label: t('stats.exhibits.new_versions'), num: true, fmt: fmt.int }], [...vbd].filter((d) => d.n).reverse());
  two.append(card({}, fv.el));
  root.append(two);

  const three = el('div.grid.grid--3');
  const kinds = Object.entries(ex.byKind ?? {}).map(([k, n]) => ({ label: EX_KIND[k] ?? k, n, sub: EX_KIND_SUB[k] ?? null }));
  three.append(card({}, simpleBars(t('stats.col.kind'), t('stats.col.kind'), t('stats.exhibits.kind_sub'), kinds, t('stats.col.kind'), { unit: t('stats.exhibits.slides') }).el));
  const ct = arr(ex.topChartTypes).map((r) => ({ label: r.type, n: r.n }));
  three.append(card({}, simpleBars(t('stats.exhibits.chart_types'), t('stats.exhibits.chart_types'), t('stats.exhibits.chart_types_sub'), ct, t('stats.col.type'), { unit: t('stats.exhibits.slides') }).el));
  const dc = chartFrame({ title: t('stats.exhibits.density_title'), accent: t('stats.exhibits.density_accent'), sub: t('stats.exhibits.density_sub', { n: fmt.int(dens.measured) }),
    legend: legend(EX_DENSITY.map((d) => ({ swatch: d.swatch, label: d.label }))) });
  if (isNum(dens.measured) && dens.measured > 0) {
    const sh = el('div.fx-shares');
    for (const d of EX_DENSITY) {
      const row = shareRow(d.label, dens[d.key], dens.measured, t('stats.exhibits.of_slides', { n: fmt.int(dens[d.key]), base: fmt.int(dens.measured) }));
      row.querySelector('.fx-bar__seg')?.classList.replace('fx-seg--series', d.cls);
      sh.append(row);
    }
    dc.plot.append(sh);
    const pal = ex.byPalette ?? {};
    dc.plot.append(dl([
      [t('stats.exhibits.palette'), Object.entries(pal).map(([k, n]) => `${EX_PALETTE[k] ?? k} ${fmt.int(n)}`).join(' · ') || null],
      [t('stats.exhibits.language'), Object.entries(ex.byLanguage ?? {}).map(([k, n]) => `${k === 'unknown' ? t('stats.pubtype.unknown') : k.toUpperCase()} ${fmt.int(n)}`).join(' · ') || null],
    ]));
  } else dc.plot.append(emptyNote(t('stats.exhibits.density_empty')));
  dc.table([{ key: 'label', label: t('stats.exhibits.verdict') }, { key: 'n', label: t('stats.exhibits.slides'), num: true, fmt: fmt.int }], EX_DENSITY.map((d) => ({ label: d.label, n: dens[d.key] ?? 0 })));
  three.append(card({}, dc.el));
  root.append(three);

  const two2 = el('div.grid.grid--2');
  const fu = chartFrame({ title: t('stats.exhibits.reuse'), accent: t('stats.exhibits.reuse'), sub: t('stats.exhibits.reuse_sub') });
  const calls = arr(use.exhibitCallsByDay), hits = arr(use.searchHitsByDay);
  if (calls.length || hits.length) {
    panelColumns(fu.plot, { cats: days, catLabel: (c) => fmt.dateShort(c), tickEvery: 7, panels: [{ title: t('stats.exhibits.panel_calls'), values: new Map(calls.map((d) => [d.date, d.calls])) }, { title: t('stats.exhibits.panel_hits'), values: new Map(hits.map((d) => [d.date, d.searches])) }], tipTitle: (c) => fmt.date(c), panelH: 56 });
  }
  fu.plot.append(dl([
    [t('stats.kpi.views'), isNum(use.views30d) ? t('stats.exhibits.views_value', { n: fmt.int(use.views30d) }) : null],
    [t('stats.exhibits.targeted'), isNum(use.kindFilterSearches30d) ? fmt.int(use.kindFilterSearches30d) : null],
  ]));
  fu.table([{ key: 'date', label: t('stats.col.day'), render: (r) => fmt.date(r.date) }, { key: 'calls', label: t('stats.exhibits.col_calls'), num: true, fmt: fmt.int }, { key: 'searches', label: t('stats.exhibits.col_hits'), num: true, fmt: fmt.int }],
    days.map((d) => ({ date: d, calls: calls.find((x) => x.date === d)?.calls ?? 0, searches: hits.find((x) => x.date === d)?.searches ?? 0 })).filter((r) => r.calls || r.searches).reverse());
  two2.append(card({}, fu.el));

  const tv = card({ title: t('stats.exhibits.top_title'), accent: t('stats.exhibits.top_accent'), sub: t('stats.exhibits.top_sub', { policy: pol[0], note: pol[1] ? ` – ${pol[1]}` : '' }) });
  tv.append(dataTable([
    { key: 'title', label: t('stats.exhibits.col_slide'), render: (r) => el('span.fx-cell-clamp.fx-cell-clamp--wide', { title: `${r.title ?? ''} (#${r.id})` }, r.title || `#${r.id}`) },
    { key: 'project', label: t('stats.col.project'), render: (r) => r.project ?? '–' },
    { key: 'kind', label: t('stats.col.kind'), render: (r) => EX_KIND[r.kind] ?? r.kind ?? '–' },
    { key: 'views', label: t('stats.exhibits.col_views'), num: true, fmt: fmt.int },
  ], arr(use.topViewed), { compact: true, empty: t('stats.exhibits.top_empty') }));
  two2.append(tv);
  root.append(two2);
}

/* ---------------------------------------------------------------- Fehler-/Leerzustand */
// ---------- Aufräumen (fundus/cleanup.py, REST /api/cleanup)
const CLEAN_CLASSES = [
  ['variant', t('stats.cleanup.variant'), t('stats.cleanup.variant_sub'), true],
  ['safe', t('stats.cleanup.safe'), t('stats.cleanup.safe_sub'), true],
  ['orphan', t('stats.cleanup.orphan'), t('stats.cleanup.orphan_sub'), true],
  ['probable', t('stats.cleanup.probable'), t('stats.cleanup.probable_sub'), false],
  ['contradiction', t('stats.cleanup.contradiction'), t('stats.cleanup.contradiction_sub'), false],
];
const RUN_KIND = { apply: t('stats.cleanup.kind_apply'), decide: t('stats.cleanup.kind_decide'), undo: t('stats.cleanup.kind_undo'), analyze: t('stats.cleanup.kind_analyze') };
const RUN_DONE = { variant: 'stats.cleanup.done_variant', safe: 'stats.cleanup.done_safe', orphan: 'stats.cleanup.done_orphan' };

async function cleanupPost(body) {
  const r = await fetch('/api/cleanup', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error ?? `HTTP ${r.status}`);
  return d;
}

function renderCleanup(c, ctx) {
  const cls = c.classes ?? {};
  const autoGroups = sum(CLEAN_CLASSES.filter((x) => x[3]).map(([k]) => cls[k]?.groups));
  const box = card({ title: t('stats.cleanup.title'), accent: t('stats.cleanup.title'), sub: t('stats.cleanup.sub', { last: c.last_analysis ? t('stats.cleanup.sub_last', { date: fmt.dateTime(c.last_analysis.replace(' ', 'T')) }) : '' }) });
  const rows = el('div.fx-shares');
  for (const [k, label, sub, auto] of CLEAN_CLASSES) {
    const v = cls[k] ?? {};
    rows.append(el('div.fx-cleanrow', mark(v.groups ? (auto ? 'warn' : 'info') : 'ok'),
      el('span.fx-cleanrow__label', el('strong', label), el('span.small.muted', ` – ${sub}`)),
      el('span.fx-cleanrow__n', v.groups ? t('stats.cleanup.findings', { groups: fmt.int(v.groups), records: fmt.int(v.records) }) : t('stats.cleanup.none')),
      el('span.small.muted', auto ? t('stats.cleanup.auto') : t('stats.cleanup.decision'))));
  }
  box.append(rows);
  const status = el('p.small.fx-cleanstatus', { role: 'status', 'aria-live': 'polite' });
  const check = el('button.btn', { type: 'button' }, t('stats.cleanup.check_now'));
  const apply = el('button.btn.btn--primary', { type: 'button', disabled: !c.auto_records }, c.auto_records ? t('stats.cleanup.apply_n', { n: fmt.int(c.auto_records) }) : t('stats.cleanup.apply_none'));
  const decide = el('a.btn', { href: '#datenqualitaet' }, t('stats.cleanup.decide_n', { n: fmt.int(c.open_decisions ?? 0) }));
  const busy = (on) => { check.disabled = on; apply.disabled = on || !c.auto_records; };
  const watch = () => {
    const tick = async () => {
      try {
        const s = await fetch('/api/cleanup', { cache: 'no-store' }).then((r) => r.json());
        const j = s.job ?? {};
        if (j.state === 'running') { status.textContent = t('stats.cleanup.running', { what: RUN_KIND[j.action] ?? j.action, time: j.started?.slice(11) }); setTimeout(tick, 2000); return; }
        busy(false);
        if (j.state === 'failed') { status.textContent = t('stats.cleanup.failed', { msg: j.error }); return; }
        if (j.state === 'done') { ctx.toast?.(t('stats.cleanup.done', { what: RUN_KIND[j.action] ?? j.action, score: isNum(j.result?.score) ? t('stats.cleanup.done_score', { pct: fmt.num1(j.result.score * 100) }) : '' })); ctx.reload?.(); }
      } catch (e) { status.textContent = t('stats.cleanup.status_failed', { msg: e.message }); busy(false); }
    };
    tick();
  };
  const run = async (body) => {
    busy(true); status.textContent = t('stats.cleanup.started');
    try { await cleanupPost(body); watch(); } catch (e) { status.textContent = e.message; busy(false); }
  };
  check.addEventListener('click', () => run({ action: 'analyze' }));
  apply.addEventListener('click', async () => {
    const ex = [cls.variant?.groups ? t('stats.cleanup.ex_variant', { n: fmt.int(cls.variant.records) }) : null,
      cls.safe?.groups ? t('stats.cleanup.ex_safe', { n: fmt.int(cls.safe.groups) }) : null,
      cls.orphan?.groups ? t('stats.cleanup.ex_orphan', { n: fmt.int(cls.orphan.groups) }) : null].filter(Boolean).join(', ');
    if (await confirmDialog({ title: t('stats.cleanup.confirm_title'), text: t('stats.cleanup.confirm_text', { list: ex }), confirmLabel: t('stats.cleanup.confirm_label') }))
      run({ action: 'apply' });
  });
  box.append(el('div.row.fx-cleanactions', check, apply, decide), status);
  const runs = arr(c.runs);
  if (runs.length) {
    const list = el('ul.small.fx-cleanruns');
    for (const r of runs.slice(0, 6)) {
      const s = r.summary ?? {};
      const what = r.kind === 'apply' ? Object.entries(s.done ?? {}).filter(([, v]) => v.groups).map(([k, v]) => (RUN_DONE[k] ? t(RUN_DONE[k], { n: fmt.int(v.records) }) : `${fmt.int(v.records)} ${k}`)).join(', ')
        : r.kind === 'decide' ? t('stats.cleanup.decided', { n: fmt.int(s.records), action: s.action }) : r.kind === 'undo' ? t('stats.cleanup.undone_run', { run: s.undone }) : '';
      const li = el('li', `${fmt.dateTime(r.started_at.replace(' ', 'T'))} · ${RUN_KIND[r.kind] ?? r.kind}${what ? ` · ${what}` : ''}${r.state === 'undone' ? t('stats.cleanup.undone_suffix') : ''} `);
      if ((r.kind === 'apply' || r.kind === 'decide') && r.state === 'done') {
        const u = el('button.btn.btn--small', { type: 'button' }, t('common.action.undo'));
        u.addEventListener('click', async () => {
          if (await confirmDialog({ title: t('stats.cleanup.undo_title'), text: t('stats.cleanup.undo_text'), confirmLabel: t('stats.cleanup.undo_label') }))
            run({ action: 'undo', run: r.id });
        });
        li.append(u);
      }
      list.append(li);
    }
    box.append(el('div', el('span.label', t('stats.cleanup.recent_runs')), list));
  }
  if (arr(c.running).length) { status.textContent = t('stats.cleanup.active'); busy(true); watch(); }
  return box;
}

function renderUnavailable(root, data, app) {
  const col = data.collectors.find((c) => c.id === 'fundus') ?? null;
  const errs = arr(col?.errors).map((e) => (typeof e === 'string' ? e : e?.message ?? e?.msg ?? e?.error ?? JSON.stringify(e)));
  root.append(pageHead({ title: t('stats.unavailable.title'), accent: t('stats.unavailable.accent'),
    lede: col ? t('stats.unavailable.lede', { date: fmt.dateTime(col.at), ago: fmt.ago(col.at) }) : t('stats.unavailable.lede_none') }));
  root.append(el('div.alert.alert--error', mark('crit'), el('div',
    el('strong', col ? (col.ok === false ? t('stats.unavailable.failed') : t('stats.unavailable.no_result')) : t('stats.unavailable.no_data')),
    errs.length ? el('ul.fx-errors', errs.map((msg) => el('li', msg))) : el('span', col ? t('stats.unavailable.no_message') : t('stats.unavailable.no_text')))));
  if (app?.service) root.append(card({ title: t('stats.ops.title'), accent: t('stats.section.ops'), sub: t('stats.unavailable.ops_sub') }, opsList({ ...app.service, repo: app.repo ?? null })));
  else root.append(card({}, emptyNote(t('stats.unavailable.empty'))));
}

/* ---------------------------------------------------------------- Bausteine */
function healthOf(f, app) {
  const h = f.health ?? null;
  if (h) return { ...h, dbBytes: f.db?.bytes ?? app?.service?.dbBytes ?? null, dbPath: f.db?.path ?? null, repo: h.repo ?? app?.repo ?? null };
  return app?.service ? { ...app.service, repo: app.repo ?? null } : null;
}
function sectionLabel(text) { return el('h2.fx-section', text); }
function labelOf(list, value) {
  const hit = arr(list).find((r) => r.value === value)?.label;
  if (hit) return hit;
  const v = String(value ?? '');
  return v.length <= 4 ? v.toUpperCase() : v.split('-').map((w, i) => (i ? w : w.charAt(0).toUpperCase() + w.slice(1))).join(' ');
}
/** Freshness bucket: by code since 0.3.8 (stats.series.fresh_*); older collector output only has the German bucket text. */
function bucketLabel(h) {
  if (h?.code && has(`stats.series.fresh_${h.code}`)) return t(`stats.series.fresh_${h.code}`);
  const s = String(h?.bucket ?? '');
  // ältere Kollektor-Stände haben „>“ aus dem Text entfernt („ 5 Jahre“)
  return /^\s+\d/.test(s) ? `> ${s.trim()}` : s.trim();
}

function kpi({ label, value, unit, state, foot, spark, meter }) {
  const tile = el('div.kpi.kpi--static.fx-kpi', { role: 'group', 'aria-label': `${label}: ${value} ${unit ?? ''} – ${foot}` });
  tile.append(el('span.kpi__label', { title: label }, label));
  tile.append(el('span.kpi__value', value, unit ? el('small', unit) : null));
  if (isNum(meter)) {
    tile.append(el('span.kpi__meter.fx-meter', { title: `${fmt.pct(meter * 100, 1)}` }, el('span.fx-meter__fill', { style: { width: `${Math.max(0, Math.min(100, meter * 100))}%` } })));
  } else if (spark) {
    const sp = el('span.kpi__spark', { 'aria-hidden': 'true' });
    sparkline(sp, spark, { width: 84, height: 30 });
    tile.append(sp);
  }
  tile.append(el('span.kpi__foot', mark(state), el('span', foot)));
  return tile;
}
function stat(label, value, sub, state) {
  return el('div.fx-stat', el('span.fx-stat__label', { title: label }, label), el('span.fx-stat__value', state ? mark(state) : null, value),
    sub ? el('span.fx-stat__sub', { title: sub }, sub) : null);
}
function statusLegend() { return legend(STATUS.map((s) => (s.hatch ? { hatch: true, label: s.label } : { swatch: s.swatch, label: s.label }))); }
function heatLegend() {
  const l = el('div.legend');
  l.append(el('span.legend__item', el('span.fx-hm__key', [0, 1, 2, 3, 4].map((i) => el(`span.fx-hm__keycell.fx-hm--${i}`))), t('stats.legend.little_much')));
  return l;
}

/**
 * HTML-Balken: Raster [Name | Spur | Wert]; unter 420 px Containerbreite steht der Name über der Spur.
 * rows: [{label, sub?, values:{key:n}}]; segments: [{key,label,cls}].
 */
function hbars(container, rows, { segments, format = fmt.int, sort = false, valueText, sub, tipExtra, unit } = {}) {
  const tot = (r) => sum(segments.map((s) => r.values?.[s.key]));
  const list = sort ? [...rows].sort((a, b) => tot(b) - tot(a)) : rows;
  const max = Math.max(1, ...list.map(tot));
  const wrap = el('div.fx-bars', { role: 'list' });
  for (const r of list) {
    const total = tot(r);
    const s = sub ? sub(r) : r.sub;
    const row = el('div.fx-bar', { role: 'listitem', tabindex: '0', 'aria-label': `${r.label}: ${format(total)}${unit ? ` ${unit}` : ''}` });
    row.append(el('span.fx-bar__label', { title: s ? `${r.label} – ${s}` : r.label }, el('span.fx-bar__name', r.label), s ? el('span.fx-bar__sub', s) : null));
    const track = el('span.fx-bar__track');
    const fill = el('span.fx-bar__fill', { style: { width: `${(100 * total) / max}%` } });
    for (const sg of segments) {
      const v = r.values?.[sg.key];
      if (!isNum(v) || v <= 0) continue;
      fill.append(el('span.fx-bar__seg', { class: `fx-bar__seg ${sg.cls}`, style: { flexGrow: String(v) } }));
    }
    track.append(fill);
    row.append(track);
    const vt = valueText ? valueText(r) : format(total);
    row.append(el('span.fx-bar__val', { title: vt }, vt));
    tip.bindEl(row, () => ({ title: r.label, rows: [...(segments.length > 1 ? segments.map((sg) => [sg.label, format(r.values?.[sg.key] ?? 0)]) : []), [segments.length > 1 ? t('stats.col.total') : (segments[0]?.label ?? t('stats.col.count')), `${format(total)}${unit ? ` ${unit}` : ''}`], ...(tipExtra ? tipExtra(r) : (s ? [['', s]] : []))] }));
    wrap.append(row);
  }
  container.append(wrap);
  return wrap;
}
/** Einfache Balkenliste (eine Serie, blau) mit Rahmen, Tabelle und Leerzustand. */
function simpleBars(title, accent, subText, rows, colLabel, { unit } = {}) {
  const f = chartFrame({ title, accent, sub: subText });
  const data = rows.filter((r) => isNum(r.n));
  if (data.length) hbars(f.plot, data.map((r) => ({ label: r.label, sub: r.sub, values: { n: r.n } })), { segments: [{ key: 'n', label: unit ?? t('stats.col.items'), cls: 'fx-seg--series' }], format: fmt.int, sort: true, unit });
  else f.plot.append(emptyNote(t('stats.empty.no_data')));
  f.table([{ key: 'label', label: colLabel }, { key: 'n', label: unit ?? t('stats.col.items'), num: true, fmt: fmt.int }, ...(data.some((r) => r.sub) ? [{ key: 'sub', label: t('stats.col.note'), render: (r) => r.sub ?? '–' }] : [])], data);
  return f;
}
/** Anteil-Zeile: Name | Spur (Anteil) | „n · x %“. */
function shareRow(label, n, base, note, isRatio = false, flag = false) {
  const p = isRatio ? (isNum(n) ? n : null) : share(n, base);
  const row = el('div.fx-bar.fx-bar--share', { tabindex: '0', role: 'group', 'aria-label': `${label}: ${p === null ? t('stats.share.no_data') : fmt.pct(p * 100, 1)}` });
  const warn = flag && p !== null && p >= 0.1;
  row.append(el('span.fx-bar__label', { title: note ? `${label} – ${note}` : label }, el('span.fx-bar__name', flag ? mark(p === null ? 'unknown' : warn ? 'warn' : 'ok') : null, label), note ? el('span.fx-bar__sub', note) : null));
  const track = el('span.fx-bar__track.fx-bar__track--bg');
  if (p === null) track.append(el('span.fx-bar__fill.fx-bar__fill--hatch', { style: { width: '100%' } }));
  else track.append(el('span.fx-bar__fill', { style: { width: `${Math.max(p > 0 ? 0.6 : 0, Math.min(100, p * 100))}%` } }, el('span.fx-bar__seg', { class: `fx-bar__seg ${warn ? 'fx-seg--warn' : 'fx-seg--series'}`, style: { flexGrow: '1' } })));
  row.append(track);
  const pctText = (v) => (v > 0 && v < 0.001 ? '< 0.1 %' : fmt.pct(v * 100, v < 0.1 ? 1 : 0));
  const vt = p === null ? t('stats.share.no_data') : isRatio ? fmt.pct(p * 100) : `${fmt.int(n)} · ${pctText(p)}`;
  row.append(el('span.fx-bar__val', { title: vt }, vt));
  tip.bindEl(row, () => ({ title: label, rows: [[t('stats.share.share'), p === null ? t('stats.share.no_data') : fmt.pct(p * 100, 1)], ...(isRatio ? [] : [[t('stats.col.count'), fmt.int(n)], [t('stats.share.base'), fmt.int(base)]])], note }));
  return row;
}
/** Sichtbarkeit: zwei Segmente (öffentlich / intern) mit Worten neben dem Balken. */
function visibilityBar(vis) {
  const pub = vis.public ?? 0, int = vis.internal ?? 0, all = pub + int || 1;
  const w = el('div.fx-vis');
  w.append(el('div.fx-vis__head', el('span.label', t('stats.visibility.label')), el('span.small.muted', t('stats.visibility.summary', { pub: fmt.int(pub), internal: fmt.int(int), pct: fmt.pct((100 * int) / all, 1) }))));
  const bar = el('div.sharebar.fx-vis__bar', { role: 'img', 'aria-label': t('stats.visibility.aria', { pub: fmt.int(pub), internal: fmt.int(int) }) });
  bar.append(el('div.sharebar__seg', { style: { width: `${(100 * pub) / all}%`, background: 'var(--chart-series)' }, title: t('stats.visibility.public_n', { n: fmt.int(pub) }) }));
  bar.append(el('div.sharebar__seg', { style: { width: `${(100 * int) / all}%`, background: 'var(--chart-series-2)' }, title: t('stats.visibility.internal_n', { n: fmt.int(int) }) }));
  w.append(bar);
  w.append(legend([{ swatch: 'var(--chart-series)', label: t('stats.visibility.public_note') }, { swatch: 'var(--chart-series-2)', label: t('common.visibility.internal') }]));
  return w;
}

/**
 * Heatmap als HTML-Tabelle (sequentiell blau, Wurzel-Skala, 5 Stufen; Stufe 0 = genau null).
 * Spaltenköpfe senkrecht (vertical) oder umbrechend; Zeilenköpfe mit „…“ + title.
 * Unter minWidth scrollt der Rahmen waagrecht (beabsichtigter Scroll-Container).
 */
function heatTable(container, { rows, cols, values, corner, vertical = true, minWidth = 560 }) {
  const max = Math.max(1, ...values.flat().filter(isNum));
  const level = (v) => (!isNum(v) || v <= 0 ? 0 : Math.max(1, Math.min(4, Math.ceil(Math.sqrt(v / max) * 4))));
  const table = el('table.fx-hm', { class: `fx-hm${vertical ? ' fx-hm--vertical' : ''}`, style: { minWidth: `${minWidth}px` } });
  table.append(el('colgroup', el('col.fx-hm__col-row'), cols.map(() => el('col'))));
  table.append(el('thead', el('tr', el('th.fx-hm__corner', { scope: 'col' }, el('span', corner)), cols.map((c) => el('th.fx-hm__colhead', { scope: 'col', title: c.label ?? c.value }, el('span.fx-hm__colhead-text', c.label ?? c.value))))));
  const tb = el('tbody');
  rows.forEach((r, i) => {
    const tr = el('tr', el('th.fx-hm__rowhead', { scope: 'row', title: r.label ?? r.value }, el('span', r.label ?? r.value)));
    cols.forEach((c, j) => {
      const v = values[i]?.[j];
      const td = el('td.fx-hm__cell', { class: `fx-hm__cell fx-hm--${level(v)}`, tabindex: '0', 'aria-label': `${r.label ?? r.value} × ${c.label ?? c.value}: ${fmt.int(v ?? 0)}` }, isNum(v) && v > 0 ? fmt.int(v) : '');
      tip.bindEl(td, () => ({ title: `${r.label ?? r.value} × ${c.label ?? c.value}`, rows: [[t('stats.col.items'), fmt.int(v ?? 0)]] }));
      tr.append(td);
    });
    tb.append(tr);
  });
  table.append(tb);
  container.append(el('div.fx-hm-wrap', table));
}

/* ---------------------------------------------------------------- D3: Säulen */
function colFrame(title, accent, subText, rows, xTitle, yTitle, legendEl) {
  const f = chartFrame({ title, accent, sub: subText, legend: legendEl });
  if (rows.length && rows.some((r) => isNum(r.value))) {
    const cats = rows.map((r) => r.label);
    stackedColumns(f.plot, { cats, rows: new Map(rows.map((r) => [r.label, { v: r.value }])), segments: [{ key: 'v', label: yTitle, cls: 'fx-col' }], clsFor: (c) => rows.find((r) => r.label === c)?.cls, wrapLabels: true, height: 168, tipTitle: (c) => `${xTitle}: ${c}` });
  } else f.plot.append(emptyNote(t('stats.empty.no_data')));
  f.table([{ key: 'label', label: xTitle }, { key: 'value', label: yTitle, num: true, fmt: fmt.int }], rows);
  return f;
}

const colPath = (x, yTop, w, h) => roundedTop(x, yTop, w, h, Math.min(4, w / 2));
function roundedTop(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  if (h <= 0 || w <= 0) return '';
  if (r <= 0) return `M${x} ${y}h${w}v${h}h${-w}z`;
  return `M${x} ${y + h}V${y + r}a${r} ${r} 0 0 1 ${r} ${-r}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}V${y + h}z`;
}
/**
 * Achsenbeschriftung unten: ausgedünnt (show), gemessen, ohne Überlappung und ohne über den Rand zu
 * laufen. Die letzte Kategorie hat Vorrang: kollidiert sie, weicht die vorherige Beschriftung.
 */
function xLabels(g, cats, x, band, { label = String, show = () => true, wrap = false, y = 11, W, minX = 0 }) {
  const placed = [];
  cats.forEach((c, i) => {
    const isLast = i === cats.length - 1;
    if (!wrap && !show(c, i) && !isLast) return;
    const cx = x(c) + band / 2;
    const tx = g.append('text').attr('class', 'fx-axis-label').attr('x', cx).attr('y', y).attr('text-anchor', 'middle').text(label(c));
    if (wrap) { wrapText(tx.node(), Math.max(10, band - 2), { maxLines: 2, lineHeight: 1.15 }); return; }
    const w = measure(tx.node());
    let x0 = cx - w / 2, x1 = cx + w / 2;
    if (x1 > W) { tx.attr('text-anchor', 'end').attr('x', W - 1); x0 = W - 1 - w; x1 = W - 1; }
    if (x0 < minX) { if (isLast) { tx.remove(); return; } tx.attr('text-anchor', 'start').attr('x', minX); x0 = minX; x1 = minX + w; }
    if (isLast) { while (placed.length && placed[placed.length - 1].x1 + 6 > x0) placed.pop().node.remove(); }
    else if (placed.length && placed[placed.length - 1].x1 + 6 > x0) { tx.remove(); return; }
    placed.push({ node: tx.node(), x0, x1 });
  });
}

/**
 * Gestapelte (oder einfache) Säulen über Kategorien.
 * rows: Map(cat → {segKey: n}); segments: [{key,label,cls}]; shadeBefore: Kategorie, vor der hinterlegt wird.
 */
function stackedColumns(container, { cats, rows, segments, height = 210, tickEvery = 1, wrapLabels = false, shadeBefore = null, shadeLabel = '', clsFor = null, tipTitle = String }) {
  const total = (c) => sum(segments.map((s) => rows.get(c)?.[s.key]));
  return responsive(container, (W) => {
    const maxV = Math.max(1, ...cats.map(total));
    const y = d3.scaleLinear().domain([0, maxV]).nice(3);
    // Breite der y-Beschriftung aus den tatsächlich gezeichneten Ticks (nach nice()) messen
    const yTickW = Math.max(18, ...y.ticks(3).map((v) => measureText(fmt.int(v), 11))) + 8;
    const m = { top: shadeBefore ? 22 : 10, right: 6, bottom: wrapLabels ? 36 : 24, left: Math.ceil(yTickW) };
    const H = height;
    y.range([H - m.bottom, m.top]);
    const svg = svgPx(container, W, H, t('stats.chart.columns_aria', { n: cats.length }));
    const x = d3.scaleBand().domain(cats).range([m.left, W - m.right]).paddingInner(cats.length > 20 ? 0.18 : 0.22).paddingOuter(0.08);
    const band = x.bandwidth();
    if (shadeBefore && cats.includes(shadeBefore)) {
      const xi = cats.indexOf(shadeBefore);
      if (xi > 0) {
        const x1 = x(shadeBefore) - (x.step() * x.paddingInner()) / 2;
        svg.append('rect').attr('class', 'fx-shade').attr('x', m.left).attr('y', m.top - 16).attr('width', Math.max(0, x1 - m.left)).attr('height', H - m.bottom - m.top + 16);
        const sl = svg.append('text').attr('class', 'chart-note').attr('x', m.left + 4).attr('y', m.top - 5).text(shadeLabel);
        fitOne(sl.node(), x1 - m.left - 8);
      }
    }
    svg.append('g').attr('class', 'axis grid').attr('transform', `translate(${m.left}, 0)`).call(d3.axisLeft(y).ticks(3).tickFormat((v) => fmt.int(v)).tickSize(-(W - m.left - m.right)));
    const gx = svg.append('g').attr('transform', `translate(0, ${H - m.bottom + 6})`);
    const every = Math.max(tickEvery, Math.ceil(28 / Math.max(1, x.step())));
    xLabels(gx, cats, x, band, { show: (c, i) => i % every === 0, wrap: wrapLabels, W, minX: m.left });
    const g = svg.append('g');
    for (const c of cats) {
      let acc = 0;
      const ct = total(c);
      const col = g.append('g').attr('class', 'fx-colg').attr('tabindex', 0).attr('role', 'img').attr('aria-label', `${tipTitle(c)}: ${fmt.int(ct)}`);
      col.append('rect').attr('class', 'hit').attr('x', x(c) - (x.step() - band) / 2).attr('width', x.step()).attr('y', m.top).attr('height', H - m.bottom - m.top);
      const segs = segments.filter((s) => isNum(rows.get(c)?.[s.key]) && rows.get(c)[s.key] > 0);
      segs.forEach((s, si) => {
        const v = rows.get(c)[s.key];
        const y0 = y(acc), y1 = y(acc + v);
        const top = si === segs.length - 1;
        const gap = si > 0 ? 2 : 0;
        const h = Math.max(0, y0 - y1 - gap);
        if (h > 0) col.append('path').attr('class', `fx-colseg ${clsFor?.(c) ?? s.cls}`).attr('d', top ? colPath(x(c), y1, band, h) : `M${x(c)} ${y1}h${band}v${h}h${-band}z`);
        acc += v;
      });
      tip.bind(col, () => ({ title: tipTitle(c), rows: [...(segments.length > 1 ? segments.map((s) => [s.label, fmt.int(rows.get(c)?.[s.key] ?? 0)]) : []), [segments.length > 1 ? t('stats.col.total') : segments[0].label, fmt.int(ct)]] }));
    }
    // selektive Direktbeschriftung: nur der Höchstwert
    const top = cats.reduce((b, c) => (total(c) > total(b) ? c : b), cats[0]);
    if (total(top) > 0) {
      const lt = svg.append('text').attr('class', 'chart-value fx-maxlabel').attr('x', x(top) + band / 2).attr('y', y(total(top)) - 4).attr('text-anchor', 'middle').text(fmt.int(total(top)));
      const w = measure(lt.node());
      const cx = x(top) + band / 2;
      if (cx + w / 2 > W) lt.attr('text-anchor', 'end').attr('x', W - 1);
      else if (cx - w / 2 < m.left) lt.attr('text-anchor', 'start').attr('x', m.left);
      if (y(total(top)) - 4 - 11 < (shadeBefore ? m.top - 4 : 0)) lt.remove();
    }
  }, { minWidth: 240, scroll: true });
}

/**
 * Kleinvielfache: N Säulenreihen übereinander auf derselben Kategorieachse, je eigene y-Skala
 * (Höchstwert rechts im Titel). Zeiger zeigt alle Reihen für die Kategorie.
 */
function panelColumns(parent, { cats, panels, catLabel = String, tickEvery = 5, marker = null, tipTitle = String, panelH = 78 }) {
  // eigener Behälter: responsive() leert ihn bei jedem Neuzeichnen, später Angehängtes im Rahmen bleibt stehen
  const container = el('div.fx-panels');
  parent.append(container);
  return responsive(container, (W) => {
    const left = 4, right = 4, titleH = 20, gapY = 12, axisH = 20;
    const H = panels.length * (titleH + panelH + gapY) - gapY + axisH;
    const svg = svgPx(container, W, H, t('stats.chart.panels_aria', { n: panels.length }));
    const x = d3.scaleBand().domain(cats).range([left, W - right]).paddingInner(cats.length > 40 ? 0.12 : 0.2);
    const band = x.bandwidth();
    panels.forEach((p, i) => {
      const top = i * (titleH + panelH + gapY);
      const g = svg.append('g').attr('transform', `translate(0, ${top})`);
      const vals = cats.map((c) => p.values.get(c) ?? 0);
      const maxV = Math.max(0, ...vals);
      const tot = sum(vals);
      const ttl = g.append('text').attr('class', 'chart-label').attr('x', left).attr('y', 13).text(p.title);
      const note = g.append('text').attr('class', 'chart-note').attr('x', W - right).attr('y', 13).attr('text-anchor', 'end').text(maxV > 0 ? t('stats.chart.panel_note', { sum: fmt.int(tot), max: fmt.int(maxV) }) : t('stats.chart.none'));
      const nw = measure(note.node());
      fitOne(ttl.node(), Math.max(40, W - left - right - nw - 12));
      if (measure(ttl.node()) + nw + 12 > W - left - right) fitOne(note.node(), Math.max(0, W - left - right - measure(ttl.node()) - 12));
      const y = d3.scaleLinear().domain([0, Math.max(1, maxV)]).range([titleH + panelH, titleH + 4]);
      g.append('line').attr('class', 'fx-baseline').attr('x1', left).attr('x2', W - right).attr('y1', titleH + panelH + 0.5).attr('y2', titleH + panelH + 0.5);
      if (marker !== null && cats.includes(marker)) {
        const mx = x(marker) + band / 2;
        g.append('line').attr('class', 'fx-marker').attr('x1', mx).attr('x2', mx).attr('y1', titleH + 2).attr('y2', titleH + panelH);
      }
      cats.forEach((c, j) => {
        const v = vals[j];
        if (v > 0) g.append('path').attr('class', 'fx-colseg fx-col').attr('d', colPath(x(c), y(v), band, Math.max(1, titleH + panelH - y(v))));
      });
    });
    // gemeinsame x-Achse unten
    const gx = svg.append('g').attr('transform', `translate(0, ${H - axisH + 4})`);
    const raw = Math.max(1, tickEvery, Math.ceil(44 / Math.max(1, x.step())));
    const every = typeof cats[0] === 'number' ? Math.ceil(raw / 5) * 5 : raw;
    xLabels(gx, cats, x, band, { label: catLabel, show: (c, i) => (typeof c === 'number' ? c % every === 0 : i % every === 0), W });
    // Zeiger: eine Spalte über alle Reihen
    const hl = svg.append('rect').attr('class', 'fx-hover').attr('y', 0).attr('height', H - axisH).attr('width', x.step()).style('opacity', 0);
    const hits = svg.append('g').selectAll('rect').data(cats).join('rect').attr('class', 'hit').attr('x', (c) => x(c) - (x.step() - band) / 2).attr('width', x.step()).attr('y', 0).attr('height', H - axisH).attr('tabindex', -1);
    hits.on('pointerenter.hl', (e, c) => hl.attr('x', x(c) - (x.step() - band) / 2).style('opacity', 1)).on('pointerleave.hl', () => hl.style('opacity', 0));
    tip.bind(hits, (c) => ({ title: tipTitle(c), rows: panels.map((p) => [p.title, fmt.int(p.values.get(c) ?? 0)]) }));
  }, { minWidth: 300, scroll: true });
}

let measureCanvas;
function measureText(s, size = 12) {
  measureCanvas ??= document.createElement('canvas').getContext('2d');
  measureCanvas.font = `${size}px ${getComputedStyle(document.documentElement).getPropertyValue('--sans') || 'Inter, sans-serif'}`;   // i18n-ignore: data (CSS font stack)
  return measureCanvas.measureText(String(s)).width;
}
