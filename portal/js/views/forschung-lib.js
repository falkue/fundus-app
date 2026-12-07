/**
 * Shared building blocks of the "Forschung" view (forschung*.js): API calls, German labels in plain words, the neutral
 * result pill (every verdict looks the same – no colours, no shapes), a small markdown renderer (DOM only, no
 * innerHTML), links for Fundus references (dataset:N, hypothesis:N …), normalizers from the server shapes and a
 * responsive SVG helper for the small interval plot.
 *
 * REST (fundus/research.py via mcp_server, see RESEARCH-API-NOTES.md): GET /api/research, /api/research/series,
 * /api/research/hypotheses?…, /api/research/hypotheses/<id>, /api/research/findings?…, /api/research/findings/<id>;
 * POST /api/research/hypotheses/<id> | /api/research/findings/<id> {action, …}.
 */
// i18n: done
import { el } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, locale } from '../lib/i18n.js';

export const arr = (v) => (Array.isArray(v) ? v : []);
export const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false && x !== '');
export const hp = () => new URLSearchParams(location.hash.split('?')[1] ?? '');
export const sqlDate = (v) => (v ? String(v).replace(' ', 'T') : null);
export function put(node, ...c) { node.replaceChildren(...c.flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false)); return node; }

export async function api(path, body) {
  const r = await fetch(`/api/research${path}`, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) { const e = new Error(d.error ?? `HTTP ${r.status}`); e.status = r.status; throw e; }
  return d;
}

// ---------------------------------------------------------------- labels (plain German)
export const VERDICTS = ['supported', 'partly_supported', 'not_supported', 'inconclusive'];
export const VERDICT = { supported: t('forschung.verdict.supported'), partly_supported: t('forschung.verdict.partly_supported'), not_supported: t('forschung.verdict.not_supported'), inconclusive: t('forschung.verdict.inconclusive') };
export const STATUS = { idea: t('forschung.status.idea'), preregistered: t('forschung.status.preregistered'), running: t('forschung.status.running'), result: t('forschung.status.result'), revised: t('forschung.status.revised'), withdrawn: t('forschung.status.withdrawn') };
export const KIND = { quantitative: t('forschung.kind.quantitative'), qualitative: t('forschung.kind.qualitative'), mixed: t('forschung.kind.mixed') };
export const DIRECTION = { '+': t('forschung.direction.positive'), '-': t('forschung.direction.negative'), '−': t('forschung.direction.negative'),
  '≠': t('forschung.direction.difference'), none: t('forschung.direction.none'), qualitative: t('forschung.direction.qualitative') };
export const STRENGTH = ['single_observation', 'recurring_pattern', 'saturated', 'quantified'];
export const STRENGTH_LABEL = { single_observation: t('forschung.strength.single_observation'), recurring_pattern: t('forschung.strength.recurring_pattern'), saturated: t('forschung.strength.saturated'), quantified: t('forschung.strength.quantified') };
export const FSTATUS = { draft: t('forschung.fstatus.draft'), recorded: t('forschung.fstatus.recorded'), revised: t('forschung.status.revised'), withdrawn: t('forschung.status.withdrawn') };
export const TIMING = { before_analysis: t('forschung.timing.before_analysis'), after_data_seen: t('forschung.timing.after_data_seen') };
export const EVIDENCE = { dataset: t('forschung.evidence.dataset'), observation: t('forschung.evidence.observation'), document: t('forschung.evidence.document'), exhibit: t('forschung.evidence.exhibit'), photo: t('forschung.evidence.photo'), video: t('forschung.evidence.video'),
  quote: t('forschung.evidence.quote'), note: t('forschung.evidence.note'), file: t('forschung.evidence.file') };
/** Relation labels from the point of view of the page that shows the link (out = this → other, in = other → this). */
export const RELATION = {
  sharpens: { out: t('forschung.relation.sharpens_out'), in: t('forschung.relation.sharpens_in') }, replicates: { out: t('forschung.relation.replicates_out'), in: t('forschung.relation.replicates_in') },
  contradicts: { out: t('forschung.relation.contradicts'), in: t('forschung.relation.contradicts') }, extends: { out: t('forschung.relation.extends_out'), in: t('forschung.relation.extends_in') },
  derived_from: { out: t('forschung.relation.derived_from_out'), in: t('forschung.relation.derived_from_in') }, competes_with: { out: t('forschung.relation.competes_with'), in: t('forschung.relation.competes_with') },
  revises: { out: t('forschung.relation.revises_out'), in: t('forschung.relation.revises_in') },
};
export const PREREG_FIELDS = [
  ['statement', t('forschung.prereg.statement')], ['direction', t('forschung.prereg.direction')], ['unit', t('forschung.prereg.unit')], ['sample', t('forschung.prereg.sample')],
  ['measures', t('forschung.prereg.measures')], ['data', t('forschung.prereg.data')], ['method', t('forschung.prereg.method')], ['controls', t('forschung.prereg.controls')],
  ['decision_rule', t('forschung.prereg.decision_rule')], ['robustness_plan', t('forschung.prereg.robustness_plan')]];

/** The seven interpretation sections; `req` = needed for "vorhanden" (summary, explanation, limits, theory). */
export const SECTIONS = [
  { key: 'summary', label: t('forschung.interp.summary'), req: true, hint: t('forschung.interp.summary_hint') },
  { key: 'explanation', label: t('forschung.interp.explanation'), req: true, hint: t('forschung.interp.explanation_hint') },
  { key: 'alternatives', label: t('forschung.interp.alternatives'), req: false, hint: t('forschung.interp.alternatives_hint') },
  { key: 'limits', label: t('forschung.interp.limits'), req: true, hint: t('forschung.interp.limits_hint') },
  { key: 'theory', label: t('forschung.interp.theory'), req: true, hint: t('forschung.interp.theory_hint') },
  { key: 'relations', label: t('forschung.interp.relations'), req: false, hint: t('forschung.interp.relations_hint') },
  { key: 'next', label: t('forschung.interp.next'), req: false, hint: t('forschung.interp.next_hint') },
];
export function interpState(interp) {
  const s = interp?.sections ?? {};
  const done = SECTIONS.filter((x) => x.req && String(s[x.key] ?? '').trim()).length;
  const filled = SECTIONS.filter((x) => String(s[x.key] ?? '').trim()).length;
  const need = SECTIONS.filter((x) => x.req).length;
  return { done, need, filled, complete: done === need, state: done === need ? 'complete' : filled ? 'partial' : 'missing' };
}
/** "vorhanden" only when the four required parts are filled; a started one says "unvollständig". */
export const interpWord = (state) => (state === 'complete' ? t('forschung.interp_state.complete') : state === 'partial' || state === 'incomplete' ? t('forschung.interp_state.partial') : t('forschung.interp_state.missing'));

/** The result as plain text in a small neutral pill – all verdicts look the same. */
export function resultPill(verdict, none = t('forschung.result.none')) {
  return el('span.fo-pill', { class: `fo-pill${verdict ? '' : ' fo-pill--none'}` }, verdict ? (VERDICT[verdict] ?? verdict) : none);
}

// ---------------------------------------------------------------- references → links
const REF = /\b(dataset|observation|document|exhibit|photo|video|hypothesis|finding):(\d+)(?:\s?v(\d+))?\b/g;
export function refHref(ref) {
  // photos and videos have no deep link in the Mediathek yet – the evidence list links their picture instead
  const m = String(ref ?? '').match(/^(dataset|hypothesis|finding):(\d+)/);
  if (!m) return null;
  const [, kind, id] = m;
  return { dataset: `#daten?d=${id}`, hypothesis: `#forschung?h=${id}`, finding: `#forschung?f=${id}` }[kind];
}
export function refLink(ref, label) {
  const h = refHref(ref);
  return h ? el('a.fo-ref', { href: h }, label ?? ref) : el('span.fo-ref', label ?? ref);
}
/** Text with Fundus references turned into links. */
export function linkify(text) {
  const out = [];
  let last = 0;
  const s = String(text ?? '');
  for (const m of s.matchAll(REF)) {
    if (m.index > last) out.push(s.slice(last, m.index));
    out.push(refLink(`${m[1]}:${m[2]}`, m[0]));
    last = m.index + m[0].length;
  }
  if (last < s.length) out.push(s.slice(last));
  return out;
}
export const hypHref = (h) => `#forschung?h=${h.id ?? h}`;
export const findHref = (f) => `#forschung?f=${f.id ?? f}`;
export const isFinding = (x) => (x.type ?? (String(x.ref ?? '').startsWith('finding:') ? 'finding' : 'hypothesis')) === 'finding';
export const itemHref = (x) => (isFinding(x) ? findHref(x) : hypHref(x));
/** "Serie 8" for numbered series; a series object without a number shows its title. */
const serieName = (slug) => slug.replace(/^serie-([\s\S]*)$/, (m, rest) => t('forschung.series.numbered', { n: rest }));
export const seriesLabel = (s) => (!s ? t('forschung.series.none') : typeof s === 'string' ? serieName(s)
  : /^serie-\d/.test(s.slug ?? '') ? serieName(s.slug) : (s.title ?? s.slug));

// ---------------------------------------------------------------- minimal markdown (paragraphs, lists, headings, code, **bold**, `code`, links)
function inline(text) {
  const out = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\((https?:[^)\s]+)\))/g;
  let last = 0;
  const s = String(text);
  for (const m of s.matchAll(re)) {
    if (m.index > last) out.push(...linkify(s.slice(last, m.index)));
    const tok = m[0];
    if (tok.startsWith('**')) out.push(el('strong', ...linkify(tok.slice(2, -2))));
    else if (tok.startsWith('`')) out.push(el('code', tok.slice(1, -1)));
    else { const lm = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/); out.push(el('a', { href: lm[2], target: '_blank', rel: 'noopener' }, lm[1])); }
    last = m.index + tok.length;
  }
  if (last < s.length) out.push(...linkify(s.slice(last)));
  return out;
}
export function md(text, cls = 'fo-md') {
  const root = el(`div.${cls}`);
  const lines = String(text ?? '').replace(/\r/g, '').split('\n');
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.startsWith('```')) {
      const buf = []; i++;
      while (i < lines.length && !lines[i].startsWith('```')) buf.push(lines[i++]);
      i++;
      root.append(el('pre.fo-md__code', el('code', buf.join('\n'))));
      continue;
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { root.append(el(h[1].length <= 2 ? 'h4' : 'h5', inline(h[2]))); i++; continue; }
    if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const list = el(ordered ? 'ol' : 'ul');
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        let item = lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ''); i++;
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+\.)\s+/.test(lines[i])) item += ` ${lines[i++].trim()}`;
        list.append(el('li', inline(item)));
      }
      root.append(list);
      continue;
    }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*([-*]|\d+\.)\s+)/.test(lines[i])) buf.push(lines[i++].trim());
    root.append(el('p', inline(buf.join(' '))));
  }
  return root;
}

// ---------------------------------------------------------------- numbers
const nfs = (d) => new Intl.NumberFormat(locale, { maximumFractionDigits: d, minimumFractionDigits: 0 });
export function num(v) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '–';
  const a = Math.abs(v);
  const s = nfs(a >= 100 ? 0 : a >= 10 ? 1 : a >= 1 ? 2 : 3).format(v);
  return v < 0 ? s.replace('-', '−') : s;
}
export const when = (v) => fmt.dateTime(sqlDate(v));
export const day = (v) => fmt.date(sqlDate(v));

/**
 * Redraw an SVG whenever the container width changes (tabs that become visible, window resize).
 * draw(width) returns an <svg>; returns the wrapper.
 */
export function responsive(cls, draw, fallback = 640) {
  const wrap = el(`div.${cls}`);
  let w = 0;
  const paint = (width) => {
    const nw = Math.round(width || fallback);
    if (Math.abs(nw - w) < 4) return;
    w = nw;
    put(wrap, draw(w));
  };
  paint(fallback);
  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver((es) => { for (const e of es) if (e.contentRect.width > 0) paint(e.contentRect.width); });
    ro.observe(wrap);
  }
  return wrap;
}

/** Strings for search (lower case). */
export function hay(...parts) { return parts.flat(Infinity).filter(Boolean).join(' \n ').toLowerCase(); }

// ---------------------------------------------------------------- normalizers: server shapes (RESEARCH-API-NOTES.md) → view model
const SEC_KEYS = SECTIONS.map((s) => s.key);
/** Items of a list/search response ({items} or {hypotheses:[…]}). */
export const listItems = (d, kind) => (Array.isArray(d?.[kind]) ? d[kind] : arr(d?.items));
function interpOf(block) {
  // result.interpretation / finding.interpretation: {state, current {sections…, author, at}, versions [{id, author, at, state}]}
  if (!block) return { interp: null, versions: [], state: 'missing' };
  if (block.sections) return { interp: block, versions: [block], state: interpState(block).state };
  const cur = block.current;
  const versions = arr(block.versions);
  const interp = cur ? { sections: Object.fromEntries(SEC_KEYS.map((k) => [k, cur[k] ?? ''])), author: cur.author, at: cur.at, version: versions.length || 1 } : null;
  return { interp, versions: versions.map((v, i) => ({ ...v, version: versions.length - i })), state: block.state ?? (interp ? interpState(interp).state : 'missing') };
}
function flatLinks(ls) {
  return arr(ls).map((l) => (l.other ? { ...l.other, relation: l.relation, direction: l.direction, note: l.note, relation_label: l.relation_label,
    type: l.other.type ?? (String(l.other.ref ?? '').startsWith('finding') ? 'finding' : 'hypothesis') } : l));
}
function flatHistory(hs) {
  return arr(hs).map((e) => ({ at: e.ts ?? e.at, action: e.action, by: e.actor ?? e.by,
    detail: typeof e.detail === 'string' ? e.detail : e.detail ? Object.entries(e.detail).filter(([k]) => k !== 'source').map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ') : '' }));
}
const idOf = (ref) => Number(String(ref ?? '').split(':')[1]) || ref;

/** Hypothesis detail → view model (current result, its interpretation, flat links, provenance columns). */
export function normHyp(h) {
  if (!h || h._norm) return h;
  h._norm = true;
  h.results = arr(h.results);
  const byAt = [...h.results].sort((a, b) => String(a.at ?? '').localeCompare(String(b.at ?? '')));
  byAt.forEach((r, i) => { r.version ??= i + 1; r.sample ??= r.sample_run; });
  h.result = h.current_result ? (h.results.find((r) => r.id === h.current_result.id) ?? h.current_result) : (h.result ?? h.results[0] ?? null);
  if (h.result && !h.results.length) h.results = [h.result];
  const io = interpOf(h.result?.interpretation ?? h.interpretation);
  if (!h.interpretation?.sections) h.interpretation = io.interp;
  h.interpretations ??= io.versions;
  h.interpretation_state ??= io.state;
  h.theories ??= h.theory_cards;
  h.links = flatLinks(h.links);
  h.log ??= flatHistory(h.history);
  h.flags = arr(h.flags).map((f) => (typeof f === 'string' ? { flag: f } : f));
  h.deviations = arr(h.deviations);
  if (h.derived_from_finding?.ref) h.derived_from_finding = { ...h.derived_from_finding, id: idOf(h.derived_from_finding.ref) };
  if (h.prereg) {
    h.prereg.theory ??= h.prereg.extra?.theory;
    if (h.prereg.frozen === false) h.prereg.frozen_at = null;
  }
  // outputs: 'exhibit:N' strings → objects with label/project/slug from the lineage
  const nodes = new Map(arr(h.lineage?.nodes).map((n) => [n.id, n]));
  for (const r of h.results) {
    r.outputs = arr(r.outputs).map((o) => {
      if (typeof o !== 'string') return o;
      const n = nodes.get(o) ?? {};
      const kind = o.split(':')[0];
      return { kind, ref: o, title: n.label, project: n.project, slug: n.slug };
    });
    r.inputs = arr(r.inputs).map((x) => {
      const n = nodes.get(x.ref) ?? {};
      return { ...x, title: x.title ?? n.label, current_version: x.current_version ?? n.current_version, stale: x.stale ?? n.stale };
    });
  }
  return h;
}

/** Finding detail → view model. */
export function normFinding(f) {
  if (!f || f._norm) return f;
  f._norm = true;
  const io = interpOf(f.interpretation);
  f.interpretation = io.interp;
  f.interpretations = io.versions;
  f.interpretation_state ??= io.state;
  f.evidence = arr(f.evidence).map((e) => ({ ...e, speaker: e.speaker ?? e.speaker_role }));
  f.links = flatLinks(f.links);
  for (const d of arr(f.derived_hypotheses)) {
    const id = idOf(d.ref);
    if (!f.links.some((l) => l.relation === 'derived_from' && (l.id === id || l.ref === d.ref))) f.links.push({ ...d, id, type: 'hypothesis', relation: 'derived_from', direction: 'in' });
  }
  f.theories ??= f.theory_cards;
  f.log ??= flatHistory(f.history);
  f.flags = arr(f.flags).map((x) => (typeof x === 'string' ? { flag: x } : x));
  return f;
}

/** GET /api/research → {series (from board), evidence_map: {rows}} for the overview page. */
export function normBoard(d) {
  if (!d || d._norm) return d;
  d._norm = true;
  d.series = Array.isArray(d.board) ? d.board : arr(d.series);
  if (Array.isArray(d.evidence_map)) d.evidence_map = { rows: d.evidence_map.map((r) => ({ ...r, ...(r.verdicts ?? {}) })) };
  return d;
}
