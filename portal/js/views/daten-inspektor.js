/**
 * Datensätze › Inspector (rechts neben der Katalog-Tabelle, 0.3): lädt einen Datensatz bei Bedarf (GET /api/datasets/<id>)
 * und zeigt Kopf, Kurzbeschreibung, Kennzahlen, Spalten mit Bedeutung (Codebuch), ein SQL-Beispiel und drei Knöpfe:
 * „Agent beauftragen“ (kopiert einen fertigen Auftrag mit dataset:N, Parquet-Pfad und Spalten für die nächste Claude-Session),
 * „Zitierzeile kopieren“ und „Vorschau“ (Steckbrief, Reiter Vorschau). Der volle Steckbrief bleibt unter #daten?d=<slug>.
 */
// i18n: done
import { el } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';
import { arr, kids, api, badges, periodText, compact, copyText, isText, LABELS, put } from './daten-lib.js';

const MAX_COLS = 40;
const NUM = /^(BIGINT|INTEGER|INT|SMALLINT|TINYINT|HUGEINT|DOUBLE|FLOAT|REAL|DECIMAL|UBIGINT|UINTEGER)/i;
const TIME = /^(year|jahr|time_period|period|periode|date|datum|month|monat|zeit|time)$/i;
const qid = (n) => (/^[a-z_][a-z0-9_]*$/.test(n) ? n : `"${String(n).replaceAll('"', '""')}"`);

/** Haupttabelle: die grösste Tabelle mit Spalten. */
export function mainTable(d) {
  const ts = arr(d.tables_detail).filter((x) => arr(x.columns).length);
  return ts.sort((a, b) => (b.rows ?? 0) - (a.rows ?? 0))[0] ?? null;
}

/** Ein SQL-Beispiel aus den Spalten: Gruppe × Summe im jüngsten Zeitraum, sonst die ersten Zeilen. */
export function sqlExample(d) {
  const tb = mainTable(d);
  if (!tb) return null;
  const name = arr(d.tables_detail).length > 1 ? qid(tb.table) : 't';
  const cols = arr(tb.columns);
  const time = cols.find((c) => TIME.test(c.name));
  const num = cols.find((c) => NUM.test(c.type ?? '') && c !== time && !/(_id|code)$/i.test(c.name));
  const cat = cols.find((c) => !NUM.test(c.type ?? '') && c !== time && (c.distinct ?? 99) > 1 && (c.distinct ?? 0) <= 500);
  if (num && cat) {
    const where = time && time.max != null ? `\nWHERE ${qid(time.name)} = ${NUM.test(time.type ?? '') ? time.max : `'${String(time.max).replaceAll("'", "''")}'`}` : '';
    return `SELECT ${qid(cat.name)}, sum(${qid(num.name)}) AS ${qid(num.name)}\nFROM ${name}${where}\nGROUP BY 1 ORDER BY 2 DESC LIMIT 20`;
  }
  return `SELECT * FROM ${name} LIMIT 20`;
}

/** Fertiger Auftrag für eine Claude-Session: Datensatz, Pfade, Spalten, Regeln. */
export function agentPrompt(d) {
  const tables = arr(d.tables_detail);
  // Der Auftrag bleibt deutsch (PLAN §2.8: Aufträge für Sessions lösen Regeln mit deutschen Auslöse-Sätzen aus).
  const lines = [`Werte ${d.ref} aus Fundus aus: „${d.title}“ (Fassung ${d.version ?? 1}${d.publisher ? `, ${d.publisher}` : ''}${d.period ? `, ${d.period}` : ''}).`, '']; // i18n-ignore: session prompt
  lines.push('Daten:'); // i18n-ignore: session prompt
  for (const tb of tables.slice(0, 12)) {
    const where = tb.path ? tb.path : tb.evicted ? `ausgelagert – Stichprobe ${tb.sample_path ?? ''} (${fmt.int(tb.sample_rows ?? 0)} Zeilen)` : tb.original_path ?? '–'; // i18n-ignore: session prompt
    lines.push(`- Tabelle ${tb.table} (${tb.rows != null ? `${fmt.int(tb.rows)} Zeilen` : 'Zeilen unbekannt'}): ${where}`); // i18n-ignore: session prompt
  }
  if (tables.length > 12) lines.push(`- … und ${tables.length - 12} weitere Tabellen (fundus_dataset('${d.ref}'))`); // i18n-ignore: session prompt
  lines.push(`Laden mit DuckDB/pandas (read_parquet) oder fundus_dataset('${d.ref}', action='query', sql=…).`); // i18n-ignore: session prompt
  if (d.holding === 'evicted') lines.push(`Ausgelagert: zuerst fundus_dataset('${d.ref}', action='rehydrate') anfordern.`); // i18n-ignore: session prompt
  const tb = mainTable(d);
  if (tb) {
    lines.push('', `Spalten von ${tb.table}:`); // i18n-ignore: session prompt
    for (const c of arr(tb.columns).slice(0, MAX_COLS)) lines.push(`- ${c.name} (${c.type ?? '?'})${c.meaning ? `: ${c.meaning}` : ''}`);
    if (arr(tb.columns).length > MAX_COLS) lines.push(`- … ${arr(tb.columns).length - MAX_COLS} weitere Spalten`); // i18n-ignore: session prompt
  }
  const docs = arr(d.documents);
  if (docs.length) lines.push('', `Codebuch und Dokumente: ${docs.map((x) => x.file).join(', ')}`); // i18n-ignore: session prompt
  if (d.unit_of_observation) lines.push(`Beobachtungseinheit: ${d.unit_of_observation}`); // i18n-ignore: session prompt
  lines.push('', 'Regeln: Auswertung als Skript auf der Spark (keine Rohdaten in den Kontext, nur Ergebnisse ansehen); Skripte und', // i18n-ignore: session prompt
    `Ergebnisse im Projekt ablegen; selbst berechnete Ergebnisse als Datensatz in Fundus (fundus_dataset_add, Ausgangsdaten ${d.ref});`, // i18n-ignore: session prompt
    `Hypothesen vorher präregistrieren (fundus_hypothesis).${d.visibility === 'internal' ? ' Der Datensatz ist intern: Ergebnisse ebenfalls intern.' : ''}`); // i18n-ignore: session prompt
  if (d.citation) lines.push(`Zitierzeile: ${d.citation}`); // i18n-ignore: session prompt
  return lines.join('\n');
}

/** Inhalt des Inspectors für einen geladenen Datensatz. */
export function inspector(d, ctx, { onClose, cat } = {}) {
  const close = el('button.btn.btn--ghost.btn--small.dk-insp__close', { type: 'button', 'aria-label': t('datendetail.insp.close_aria'), title: t('datendetail.insp.close_title') }, '✕');
  close.addEventListener('click', () => onClose?.());
  const copy = async (text, ok) => ctx.toast(await copyText(text) ? ok : t('datendetail.insp.copy_failed'));
  const agent = el('button.btn.btn--primary.btn--small', { type: 'button', title: t('datendetail.insp.agent_title') }, t('datendetail.insp.agent'));
  agent.addEventListener('click', () => copy(agentPrompt(d), t('datendetail.insp.agent_copied', { ref: d.ref })));
  const cite = el('button.btn.btn--small', { type: 'button', disabled: !d.citation, title: d.citation ?? '' }, t('datendetail.insp.cite_copy'));
  cite.addEventListener('click', () => copy(d.citation, t('datendetail.insp.cite_copied')));
  const prev = el('a.btn.btn--small', { href: `#daten?d=${encodeURIComponent(d.slug)}&t=vorschau` }, t('datendetail.tab.preview'));
  const full = el('a.dk-insp__full', { href: `#daten?d=${encodeURIComponent(d.slug)}` }, t('datendetail.insp.full'));
  const tb = mainTable(d);
  const sql = sqlExample(d);
  const sqlBox = sql ? el('pre.dk-insp__sql', { title: t('datendetail.insp.sql_title') }, sql) : null;
  sqlBox?.addEventListener('click', () => copy(sql, t('datendetail.insp.sql_copied')));
  const row = (k, v) => (v === null || v === undefined || v === '' ? null : [el('dt', k), el('dd', v)]);
  const projects = kids(d.project, ...arr(d.projects).map((p) => p.project)).filter((v, i, a) => a.indexOf(v) === i);
  const research = arr(d.research);
  const slides = arr(d.used_on_slides);
  const usedBy = arr(d.used_by);
  return el('div.dk-insp__in',
    el('div.dk-insp__top', el('span.dk-insp__meta', kids(d.ref, LABELS.visibility[d.visibility] ?? d.visibility, d.version ? t('datendetail.facts.text_version_n', { n: d.version }) : null).join(' · ')),
      el('span.bl-grow'), full, close),
    el('h2.dk-insp__title', d.title),
    d.summary || d.description ? el('p.dk-insp__sum', d.summary || d.description) : null,
    badges(d, cat).length ? el('div.dk-badges', badges(d, cat)) : null,
    el('div.dk-insp__btns', agent, cite, prev),
    el('dl.bl-dl',
      row(t('datendetail.facts.publisher'), d.publisher_group && d.publisher_group !== d.publisher ? `${d.publisher} (${d.publisher_group})` : d.publisher),
      row(t('datendetail.facts.period'), periodText(d)), row(t('datendetail.facts.region'), d.geo),
      row(t('datendetail.facts.extent'), isText(d) ? t('datendetail.insp.text_versions', { n: fmt.int(d.version), count: d.version })
        : kids(d.rows != null ? t('datendetail.count.rows', { n: compact(d.rows), count: d.rows }) : null, d.tables ? t('datendetail.insp.tables', { n: fmt.int(d.tables), count: d.tables }) : null, d.bytes != null ? fmt.bytes(d.bytes) : null).join(' · ')),
      row(t('datendetail.insp.project'), projects.length ? projects.join(', ') : null),
      row(t('datendetail.edit.editions_card'), d.frequency ? (d.next_expected ? t('datendetail.insp.frequency_expected', { frequency: LABELS.frequency[d.frequency] ?? d.frequency, date: d.next_expected }) : `${LABELS.frequency[d.frequency] ?? d.frequency}`) : null),
      row(t('datendetail.facts.license'), d.license),
      row(t('datendetail.insp.unit'), d.unit_of_observation)),
    tb ? el('section.bl-isec', el('h3', arr(d.tables_detail).length > 1 ? t('datendetail.insp.columns_of', { table: tb.table, n: fmt.int(arr(tb.columns).length) }) : t('datendetail.insp.columns', { n: fmt.int(arr(tb.columns).length) })),
      el('dl.dk-cols', arr(tb.columns).slice(0, MAX_COLS).flatMap((c) => [el('dt', { title: c.type ?? '' }, c.name), el('dd', c.meaning ?? el('span.muted', c.type ?? ''))])),
      arr(tb.columns).length > MAX_COLS ? el('p.small.muted', t('datendetail.insp.more_columns', { n: arr(tb.columns).length - MAX_COLS, count: arr(tb.columns).length - MAX_COLS })) : null) : null,
    sqlBox ? el('section.bl-isec', el('h3', t('datendetail.insp.sql_example')), sqlBox) : null,
    slides.length || research.length || usedBy.length ? el('section.bl-isec', el('h3', t('datendetail.insp.used_in')),
      el('ul.dk-insp__used',
        research.map((r) => el('li', el('a', { href: `#forschung?${r.type === 'finding' ? 'f' : 'h'}=${r.id}` }, r.code ?? r.ref), ` ${r.title ?? ''}`, r.verdict_label ? el('span.bl-sub', ` · ${r.verdict_label}`) : null)),
        slides.slice(0, 8).map((s) => el('li', el('span.bl-sub', t('datendetail.insp.slide_prefix')), el('a', { href: `#folien?p=${encodeURIComponent(String(s.ref).split('/')[0])}` }, s.title ?? s.ref))),
        slides.length > 8 ? el('li.bl-sub', t('datendetail.insp.more_slides', { n: slides.length - 8, count: slides.length - 8 })) : null,
        usedBy.map((u) => el('li', el('span.bl-sub', t('datendetail.insp.dataset_prefix')), el('a', { href: `#daten?d=${String(u.ref).split(':')[1]}` }, u.title ?? u.ref))))) : null,
    d.notice ? el('p.small.muted', d.notice) : null,
    d.citation ? el('p.bl-cite', el('span.bl-sub', t('datendetail.insp.cite_prefix')), d.citation) : null);
}

/** Inspector in `box` laden; gibt eine Funktion zurück, die einen späteren Ladevorgang verwirft. */
export async function load(box, id, ctx, opts) {
  put(box, el('p.muted.bl-pad', t('datendetail.state.loading')));
  try {
    const d = await api(`/${encodeURIComponent(id)}`);
    if (opts?.stale?.()) return null;
    put(box, inspector(d, ctx, opts));
    return d;
  } catch (e) {
    if (!opts?.stale?.()) put(box, el('div.bl-pad', el('div.alert.alert--error', t('common.error.not_loadable', { msg: e.message }))));
    return null;
  }
}
