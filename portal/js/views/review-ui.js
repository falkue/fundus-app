/**
 * Bausteine für Prüfungen (Fundus Review) im Portal: Freigabe-Dialog, Feedback-Einträge, Quellen und Datenpunkte einer
 * Folie mit Prüfstufe, Änderungsprotokoll.
 *
 * Zwei getrennte Wege: „Mit Gemini prüfen“ (kein Link, nichts wird veröffentlicht) und „Personen einladen“ (ein Link je
 * Person, Name aus der Personenliste; die Person gibt nichts ein). Daten: GET/POST /api/reviews, /api/reviewers,
 * GET /api/slide-review/<id>, POST /api/feedback (eigener Punkt, wieder öffnen).
 * Prüfstufen: ungeprüft · verifiziert (1 unabhängige Prüfung: Person oder anderes KI-System) · bestätigt (2+) · strittig.
 */
// i18n: done
import { el, headline, badge, mark } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn } from '../lib/i18n.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false);

export async function api(path, body) {
  const opt = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' };
  const r = await fetch(path, opt);
  let data = null; try { data = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok) throw new Error(data?.error ?? `HTTP ${r.status}`);
  return data;
}

export const STATUS = {
  open: [t('common.status.open'), 'warning'], in_progress: [t('common.status.in_progress'), 'accent'], incorporated: [t('common.status.incorporated'), 'success'],
  answered: [t('common.status.answered'), 'outline'], rejected: [t('common.status.declined'), 'outline'], decision: [t('review.status.decision'), 'danger'], withdrawn: [t('review.status.withdrawn'), 'off'],
};
export const REVIEW_STATUS = { draft: [t('review.review_status.draft'), 'outline'], open: [t('review.review_status.open'), 'accent'], completed: [t('review.review_status.completed'), 'success'], closed: [t('review.review_status.closed'), 'off'] };
export const GEMINI = { queued: t('review.gemini.queued'), running: t('review.gemini.running'), done: t('review.gemini.done'), failed: t('review.gemini.failed') };
const KIND = { comment: t('review.kind.comment'), shape: t('review.kind.shape'), check: t('review.kind.check') };
const VERDICT = { ok: t('review.verdict.ok'), doubt: t('review.verdict.doubt'), wrong: t('review.verdict.wrong') };
const SEVERITY = { high: t('review.severity.high'), medium: t('review.severity.medium'), low: t('review.severity.low') };
const NUMBER = { sourced: [t('review.number.sourced'), 'success'], derived: [t('review.number.derived'), 'outline'], wrong: [t('review.verdict.wrong'), 'danger'], unverified: [t('review.number.unverified'), 'danger'] };
const FOCUS = [{ v: 'sources', l: t('review.label.sources') }, { v: 'numbers', l: t('review.label.numbers') }, { v: 'logic', l: t('review.focus.logic') }, { v: 'language', l: t('review.focus.language') }];

/** Prüfstand einer Folie (GET /api/feedback/counts → status): Stufe mit Konfidenz 0–3 und Begründung im Tooltip. */
export const SLIDE_STAGE = {
  not_needed: [t('common.stage.not_needed'), 'outline'], no_sources: [t('common.stage.no_sources'), 'danger'], unchecked: [t('common.stage.unchecked'), 'warning'], open: [t('common.stage.open'), 'warning'],
  changed: [t('common.stage.changed'), 'warning'], incorporated: [t('common.stage.incorporated'), 'success'], checked: [t('common.stage.checked'), 'success'],
  confirmed: [t('common.stage.confirmed'), 'success'],
};
export function stageWhy(s) {
  if (!s) return '';
  const n = s.numbers;
  return [
    t('review.why.confidence', { level: s.level }),
    s.no_sources ? t('review.why.no_sources_marked', { reason: s.no_sources }) : null,
    s.embedded_sources ? t('review.why.sources_embedded', { n: s.sources, embedded: s.embedded_sources }) : t('review.why.sources', { n: s.sources }),
    n ? t('review.why.numbers', { version: s.numbers_version >= 1 ? `v${s.numbers_version}` : t('review.why.earlier_version'), sourced: n.sourced, derived: n.derived, wrong: n.wrong, unverified: n.unverified }) : null,
    s.checked_version == null ? t('review.why.not_checked') : s.checked_version >= 1 ? t('review.why.last_checked', { checked: s.checked_version, version: s.version }) : t('review.why.last_checked_copy'),
    ...(s.shared_with ?? []).map((sw) => t('review.why.shared', { set: sw.set_title, slug: sw.slug, version: sw.version,
      until: sw.own_version === s.version ? '' : t('review.why.shared_until', { own: sw.own_version }), there: sw.is_current ? '' : t('review.why.shared_changed_there') })),
    s.feedback.suggestions ? t('review.why.feedback_ideas', { open: s.feedback.open, decision: s.feedback.decision, done: s.feedback.done, ideas: s.feedback.suggestions, count: s.feedback.suggestions })
      : t('review.why.feedback', { open: s.feedback.open, decision: s.feedback.decision, done: s.feedback.done }),
    s.reviewed_by?.length ? t('review.why.reviewed_by', { names: s.reviewed_by.join(', ') }) : null,
    s.reviewers?.length ? t('review.why.checked_by', { names: s.reviewers.join(', ') }) : null,
  ].filter(Boolean).join('\n');
}
export function stageChip(s, { long = false } = {}) {
  if (!s?.stage) return null;
  const [label, tone] = SLIDE_STAGE[s.stage] ?? [s.stage, 'outline'];
  const open = s.feedback.open + s.feedback.decision;
  const meter = el('span.rv-meter', { 'aria-hidden': 'true' }, [0, 1, 2].map((i) => el('span', { class: i < s.level ? `rv-meter__on rv-meter__on--${s.level}` : null })));
  return el('span.rv-stage', { title: stageWhy(s), 'aria-label': t('review.stage.aria', { label, level: s.level }) },
    meter, badge(`${label}${s.stage === 'open' && open ? ` (${open})` : ''}`, tone), long ? el('span.small.muted', t('review.stage.confidence_short', { level: s.level })) : null,
    verifiedNote(s));
}

/** Fixierte geprüfte Fassung, wenn die aktuelle Version neuer und noch nicht geprüft ist. */
export function verifiedNote(s) {
  const v = s?.verified;
  if (!v || v.is_current) return null;
  return el('span.rv-verified', { title: t('review.verified.title', { v: v.version, label: v.label ?? t('common.stage.checked'), current: s.version }) },
    t('review.verified.chip', { v: v.version }));
}

/** Fortschritt einer Person in einer Prüfung: Balken, „7 von 12 (58 %)“, Zustand. */
export const PROGRESS_STATE = { invited: [t('review.progress.invited'), 'outline'], active: [t('common.status.in_progress'), 'accent'], done: [t('review.progress.done'), 'success'] };
export function progressRow(p, { compact = false } = {}) {
  const [st, tone] = PROGRESS_STATE[p.state] ?? [p.state, 'outline'];
  const bar = el('span.rv-pbar', { role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': p.total, 'aria-valuenow': p.done, 'aria-label': t('review.progress.aria', { name: p.name, done: p.done, total: p.total, count: p.total }) },
    el('span', { style: { width: `${p.percent}%` } }));
  return el('div.rv-prow', el('span.rv-prow__name', p.name), bar,
    el('span.small.rv-prow__num', `${p.done}/${p.total} (${p.percent} %)`), badge(st, tone),
    compact ? null : el('span.small.muted', [p.contributions ? t('review.progress.contributions', { n: p.contributions, count: p.contributions }) : null, p.checks ? t('review.progress.checks', { n: p.checks, count: p.checks }) : null,
      p.last ? t('review.progress.last', { when: fmt.dateTime(String(p.last).replace(' ', 'T')) }) : null].filter(Boolean).join(' · ')));
}

export function statusBadge(s) { const [label, tone] = STATUS[s] ?? [s, 'outline']; return badge(label, tone); }

/** Prüfstufe einer Quelle oder eines Datenpunkts. */
export function stageBadge(v) {
  if (!v) return null;
  const who = arr(v.ok).map((x) => `${x.reviewer}${x.at ? ` (${fmt.date(x.at.replace(' ', 'T'))})` : ''}`).join(', ');
  if (v.stage === 'disputed') return el('span', { title: arr(v.wrong).map((x) => (x.note ? t('review.stage_badge.wrong_by_note', { who: x.reviewer, note: x.note }) : t('review.stage_badge.wrong_by', { who: x.reviewer }))).join('\n') }, badge(t('review.stage_badge.disputed'), 'danger'));
  if (v.stage === 'confirmed') return el('span', { title: t('review.stage_badge.confirmed_by', { who }) }, badge(t('review.stage_badge.confirmed_n', { n: v.confirmations }), 'success'));
  if (v.stage === 'verified') return el('span', { title: t('review.stage_badge.verified_by', { who }) }, badge(t('review.stage_badge.verified_one'), 'success'));
  return badge(t('common.stage.unchecked'), 'outline');
}

/** In die Zwischenablage kopieren. Über http:// (Tailnet) sperren Safari/iPad die Zwischenablage – dann wird das sichtbare
 *  Feld markiert, und man kopiert über das normale Menü. Gibt true zurück, wenn kopiert wurde. */
export async function copyText(text, toast, field = null) {
  const pick = () => { if (field) { field.focus(); field.select(); field.setSelectionRange(0, text.length); } };
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); toast?.(t('review.link.copied')); pick(); return true; } catch { /* weiter unten */ }
  }
  pick();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  toast?.(ok ? t('review.link.copied') : t('review.link.selected'), ok ? 3200 : 6000);
  return ok;
}

/** Sichtbarer Link mit Kopier-Knopf: das Feld lässt sich antippen und markiert dann den ganzen Link. */
export function linkField(url, toast, { disabled = false } = {}) {
  const input = el('input.input.rv-link__input', { type: 'text', readonly: true, value: url ?? '', 'aria-label': t('review.link.personal'), disabled: disabled || !url });
  input.addEventListener('focus', () => input.select());
  input.addEventListener('click', () => { input.select(); input.setSelectionRange(0, input.value.length); });
  const btn = el('button.btn.btn--small', { type: 'button', disabled: disabled || !url }, t('common.action.copy'));
  btn.addEventListener('click', () => copyText(url, toast, input));
  return el('div.rv-link', input, btn);
}

/* ------------------------------------------------------------------ Feedback-Eintrag */
export function feedbackItem(d, { onReopen, mark: num } = {}) {
  const tg = d.target;
  const target = tg ? (tg.kind === 'document'
    ? el('span', tn('review.fb.source', { src: tg.url ? el('a', { href: tg.url, target: '_blank', rel: 'noopener' }, tg.title || tg.url) : (tg.title ?? `#${tg.id}`) }))
    : el('span', `${tg.label ?? tg.name ?? `${tg.kind} ${tg.id}`}${tg.value !== undefined ? ` · ${tg.value}${tg.unit ? ` ${tg.unit}` : ''}` : ''}`)) : null;
  const head = el('div.rv-fb__head',
    num ? el('span.rv-fb__mark', { title: t('review.fb.mark_title') }, String(num)) : null,
    el('strong', d.author), d.weight === 'suggestion' ? badge(t('common.weight.suggestion'), 'outline') : null, el('span.small.muted', `${KIND[d.kind] ?? d.kind}${d.verdict ? ` · ${VERDICT[d.verdict] ?? d.verdict}` : ''}${d.severity ? ` · ${SEVERITY[d.severity]}` : ''} · v${d.version}`),
    el('span.fg-tools__grow'), statusBadge(d.status));
  const body = kids(
    head,
    target ? el('p.small.rv-fb__target', target) : null,
    d.text ? el('p.rv-fb__text', d.text) : null,
    d.note ? el('p.small.rv-fb__note', el('span.label', t('review.fb.note')), d.note) : null,
    d.votes ? el('p.small.muted', t('review.fb.votes', { n: d.votes.length, count: d.votes.length, names: d.votes.join(', ') })) : null,
    d.conflict ? el('p.small.rv-fb__conflict', mark('warn'), ` ${d.conflict}`) : null,
    d.instruction ? el('p.small.rv-fb__instr', el('span.label', t('review.fb.your_instruction')), d.instruction) : null,
    d.resolution ? el('p.small.rv-fb__res', el('span.label', d.status === 'decision' ? t('review.fb.question_for_you') : t('review.fb.answer')),
      d.resolution, d.resolved_version ? ` (v${d.resolved_version})` : '') : null,
    d.locked ? el('p.small.muted', d.locked) : null);
  const box = el('li.rv-fb', { data: { status: d.status } }, ...body);
  if (onReopen && ['decision', 'incorporated', 'answered', 'rejected'].includes(d.status)) {
    const input = el('input.input', { type: 'text', placeholder: d.status === 'decision' ? t('review.fb.decision_placeholder') : t('review.fb.missing_placeholder'), 'aria-label': t('review.fb.instruction') });
    const btn = el('button.btn.btn--small', { type: 'button' }, d.status === 'decision' ? t('review.fb.decide') : t('review.fb.reopen'));
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try { await onReopen(d, input.value.trim()); } finally { btn.disabled = false; }
    });
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') btn.click(); });
    box.append(el('div.rv-fb__act', input, btn));
  }
  return box;
}

/* ------------------------------------------------------------------ Quellen, Daten, Feedback einer Folie */
export function slidePanel(exhibitId, ctx, onChange, onShapes) {
  const root = el('div.rv-panel', el('span.small.muted', t('review.panel.loading')));
  const reopen = async (d, instruction) => {
    try { await api('/api/feedback', { id: d.id, action: 'reopen', instruction }); ctx.toast(t('review.toast.reopened')); }
    catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); return; }
    load(); onChange?.();
  };
  function draw(d) {
    const items = arr(d.feedback).flatMap((s) => arr(s.items));
    const openAll = items.filter((x) => ['open', 'in_progress', 'decision'].includes(x.status));
    const open = openAll.filter((x) => x.weight !== 'suggestion');
    const ideas = openAll.filter((x) => x.weight === 'suggestion');
    const shapeList = openAll.filter((x) => x.shape);
    onShapes?.(shapeList);
    const markOf = (x) => { const k = shapeList.filter((y) => y.version === x.version).indexOf(x); return k >= 0 ? k + 1 : null; };
    const done = items.filter((x) => !openAll.includes(x));
    const text = el('textarea.input.rv-own__text', { rows: 2, placeholder: t('review.panel.own_placeholder'), 'aria-label': t('review.panel.own_feedback') });
    const sev = el('select.input.rv-own__sev', { 'aria-label': t('review.panel.weight') }, el('option', { value: '' }, t('review.panel.weight')),
      ...Object.entries(SEVERITY).map(([v, l]) => el('option', { value: v }, l)));
    const add = el('button.btn.btn--small.btn--primary', { type: 'button' }, t('review.action.add'));
    add.addEventListener('click', async () => {
      if (!text.value.trim()) { text.focus(); return; }
      add.disabled = true;
      try { await api('/api/feedback', { exhibit: exhibitId, text: text.value.trim(), severity: sev.value || null }); ctx.toast(t('review.toast.feedback_saved')); load(); onChange?.(); }
      catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); add.disabled = false; }
    });
    const srcs = arr(d.sources);
    const data = arr(d.data);
    root.replaceChildren(...kids(
      el('span.label', open.length ? t('review.panel.errors_open', { n: open.length }) : t('review.panel.errors')),
      open.length ? el('ul.rv-fbs', open.map((x) => feedbackItem(x, { onReopen: reopen, mark: markOf(x) })))
        : el('p.small.muted', items.length ? t('review.panel.no_open_errors') : t('review.panel.no_feedback')),
      ideas.length ? el('details.rv-done', el('summary.small', t('review.panel.ideas', { n: ideas.length, count: ideas.length })),
        el('ul.rv-fbs', ideas.map((x) => feedbackItem(x, { onReopen: reopen, mark: markOf(x) })))) : null,
      done.length ? el('details.rv-done', el('summary.small', t('review.panel.done', { n: done.length, count: done.length })), el('ul.rv-fbs', done.map((x) => feedbackItem(x, { onReopen: reopen })))) : null,
      el('div.rv-own', text, el('div.row.rv-own__row', sev, add)),
      el('span.label', t('review.label.sources')),
      srcs.length ? el('ul.rv-src', srcs.map((s) => el('li',
        el('div.rv-src__head', s.url ? el('a', { href: s.url, target: '_blank', rel: 'noopener' }, s.title || s.url) : el('span', s.title ?? t('review.panel.source_n', { id: s.id })), stageBadge(s.verification)),
        el('span.small.muted', [s.authors, s.journal, s.publisher, s.published].filter(Boolean).join(' · ') || ' '),
        s.locator || s.doi ? el('span.small', [s.locator ? t('review.panel.locator', { loc: s.locator }) : null, s.doi ? `DOI ${s.doi}` : null, s.zotero_key ? `Zotero ${s.zotero_key}` : null].filter(Boolean).join(' · ')) : null,   // i18n-ignore: data (DOI and Zotero are names)
        s.link ? el('span.small', { class: s.link.ok ? 'small muted' : 'small rv-src__bad' }, s.link.ok ? t('review.panel.link_ok', { date: fmt.date(s.link.checked_at.replace(' ', 'T')) }) : t('review.panel.link_bad', { reason: s.link.status ?? s.link.error ?? t('review.panel.link_error') })) : null,
        s.verification?.source && s.verification.source.stage !== 'unchecked' ? el('span.small', { class: s.verification.source.stage === 'disputed' ? 'small rv-src__bad' : 'small muted' },
          s.verification.source.stage === 'disputed' ? t('review.panel.source_fake', { names: arr(s.verification.source.wrong).map((x) => x.reviewer).join(', ') })
            : t('review.panel.source_genuine', { names: arr(s.verification.source.ok).map((x) => x.reviewer).join(', ') })) : null,
        s.evidence?.quote ? el('blockquote.small.rv-quote', t('review.panel.quote_by', { quote: s.evidence.quote, by: s.evidence.by })) : null,
        s.deep_url ? el('a.small', { href: s.deep_url, target: '_blank', rel: 'noopener' }, t('review.panel.open_locator')) : null))) :
        el('p.small.muted', d.sources_text ? t('review.panel.source_line_unmatched', { text: d.sources_text }) : t('review.panel.no_sources')),
      arr(d.numbers).length ? el('span.label', t('review.panel.numbers_checked', { by: d.numbers[0].by ?? 'Gemini', version: d.numbers[0].version })) : null,
      arr(d.numbers).length ? el('ul.rv-src', d.numbers.map((x) => el('li',
        el('div.rv-src__head', el('span', el('strong', x.number), x.claim ? ` – ${x.claim}` : ''), badge(...(NUMBER[x.verdict] ?? [x.verdict, 'outline']))),
        x.people && x.people.stage !== 'unchecked' ? el('span.small', stageBadge(x.people), ' ',
          [...arr(x.people.ok).map((y) => `${y.reviewer} ✓`), ...arr(x.people.wrong).map((y) => `${y.reviewer} ✗${y.note ? ` (${y.note})` : ''}`)].join(', ')) : null,
        x.note && x.verdict !== 'sourced' ? el('span.small.muted', x.note) : null,
        x.evidence ? el('blockquote.small.rv-quote', t('review.panel.quote', { quote: x.evidence })) : null,
        x.deep_url ? el('a.small', { href: x.deep_url, target: '_blank', rel: 'noopener' }, t('review.panel.open_locator')) : null))) : null,
      el('span.label', t('review.panel.data_points')),
      data.length ? el('ul.rv-src', data.map((x) => el('li',
        el('div.rv-src__head', el('span', `${x.label ?? x.name ?? `${x.kind} ${x.id}`}${x.value !== undefined ? ` · ${x.value}${x.unit ? ` ${x.unit}` : ''}` : ''}${x.period ? ` (${x.period})` : ''}`), stageBadge(x.verification)),
        x.source?.title ? el('span.small.muted', x.source.url ? el('a', { href: x.source.url, target: '_blank', rel: 'noopener' }, x.source.title) : x.source.title) : null,
        x.quote || x.locator ? el('blockquote.small.rv-quote', x.locator ? `${x.locator}: ` : '', x.quote ?? '') : null,
        x.deep_url ? el('a.small', { href: x.deep_url, target: '_blank', rel: 'noopener' }, t('review.panel.open_locator')) : null))) :
        el('p.small.muted', t('review.panel.no_data_points')),
      arr(d.changelog).length ? el('span.label', t('review.panel.changelog')) : null,
      arr(d.changelog).length ? el('ul.rv-log', arr(d.changelog).map((c) => el('li',
        el('span.small', el('strong', c.to_version ? `v${c.from_version} → v${c.to_version}` : `v${c.from_version}`), ` ${STATUS[c.outcome]?.[0] ?? c.outcome}: ${c.note}`),
        el('span.small.muted', t('review.panel.log_on', { author: c.author, feedback: c.feedback }))))) : null));
  }
  function load() { api(`/api/slide-review/${exhibitId}`).then(draw).catch((e) => root.replaceChildren(el('span.small.muted', t('review.panel.not_loadable', { msg: e.message })))); }
  load();
  return root;
}

/* ------------------------------------------------------------------ Freigabe-Dialog */
/**
 * opts: {project, projectName, set: {id, name}|null, order: {id, label}|null (geordnetes Deck), selection: [ids],
 *        mode: 'gemini' | 'people', ctx} → Promise<review|null>
 */
export function openReviewDialog(opts) {
  return new Promise((resolve) => {
    const { ctx } = opts;
    const dlg = el('dialog.dialog.rv-dialog', { 'aria-label': t('review.dialog.title') });
    const finish = (v) => { dlg.close(); dlg.remove(); resolve(v); };
    const scopes = [
      opts.selection.length ? { v: 'selection', l: t('review.scope.selection', { n: fmt.int(opts.selection.length), count: opts.selection.length }) } : null,
      opts.order ? { v: 'deck', l: t('review.scope.deck', { label: opts.order.label }) } : null,
      opts.set ? { v: 'set', l: t('review.scope.set', { name: opts.set.name }) } : null,
    ].filter(Boolean);
    let scope = scopes[0]?.v;
    const scopeBox = el('div.rv-radios', { role: 'radiogroup', 'aria-label': t('review.dialog.scope') }, scopes.map((s) => {
      const id = `rv-scope-${s.v}`;
      const r = el('input', { type: 'radio', name: 'rv-scope', id, value: s.v, checked: s.v === scope });
      r.addEventListener('change', () => { scope = s.v; });
      return el('label.rv-radio', { for: id }, r, s.l);
    }));
    const title = el('input.input', { type: 'text', id: 'rv-title', placeholder: t('review.dialog.title_placeholder'), maxlength: 160 });

    // Gemini
    const gem = el('input', { type: 'checkbox', id: 'rv-gemini', checked: opts.mode === 'gemini' });
    const focus = new Set(['sources', 'numbers', 'logic']);
    const chips = el('div.rv-chips', FOCUS.map((f) => {
      const b = el('button.chip.rv-chip', { type: 'button', 'aria-pressed': String(focus.has(f.v)) }, f.l);
      b.addEventListener('click', () => { if (focus.has(f.v)) focus.delete(f.v); else focus.add(f.v); b.setAttribute('aria-pressed', String(focus.has(f.v))); });
      return b;
    }));
    const model = el('select.input.rv-model', { id: 'rv-model', 'aria-label': t('review.dialog.gemini_model') }, el('option', { value: '' }, t('review.dialog.model_loading')));
    const modelNote = el('span.small.muted');
    const offNote = el('p.small.rv-off', { hidden: true }, tn('review.dialog.gemini_off', {
      link: el('a', { href: '#verwaltung?t=gemini' }, t('review.dialog.gemini_settings')) }));
    api('/api/reviews/models').then((d) => {
      if (d.enabled === false) { gem.checked = false; gem.disabled = true; model.disabled = true; offNote.hidden = false; }
      model.replaceChildren(...arr(d.models).map((m) => el('option', { value: m.id, selected: m.id === d.default }, m.label)));
      const note = () => { modelNote.textContent = arr(d.models).find((m) => m.id === model.value)?.note ?? ''; };
      model.addEventListener('change', note); note();
    }).catch(() => model.replaceChildren(el('option', { value: '' }, t('review.dialog.default_model'))));
    const gemBox = el('fieldset.rv-sec', el('legend', el('label.rv-check', { for: 'rv-gemini' }, gem, 'Gemini')), offNote,
      el('p.small.muted', t('review.dialog.gemini_note')),
      el('label.rv-inline', { for: 'rv-model' }, t('review.dialog.model'), model), modelNote,
      el('span.label', t('review.dialog.focus')), chips);

    // Personen
    const ppl = el('input', { type: 'checkbox', id: 'rv-people', checked: opts.mode === 'people' });
    const chosen = [];
    const list = el('ul.rv-people');
    const known = el('datalist', { id: 'rv-known' });
    const who = el('input.input', { type: 'text', id: 'rv-who', list: 'rv-known', placeholder: t('review.dialog.who_placeholder'), autocomplete: 'off' });
    const addBtn = el('button.btn.btn--small', { type: 'button' }, t('review.action.add'));
    let reviewers = [];
    api('/api/reviewers').then((d) => { reviewers = arr(d.reviewers); known.replaceChildren(...reviewers.map((r) => el('option', { value: r.label }, r.org ?? ''))); }).catch(() => {});
    const drawPeople = () => list.replaceChildren(...chosen.map((p, i) => {
      const rm = el('button.btn.btn--ghost.btn--small', { type: 'button', 'aria-label': t('review.dialog.remove_person', { name: p }) }, '✕');
      rm.addEventListener('click', () => { chosen.splice(i, 1); drawPeople(); });
      const isKnown = reviewers.some((r) => r.label.toLowerCase() === p.toLowerCase());
      return el('li', el('span', p), el('span.small.muted', isKnown ? t('review.dialog.known') : t('review.dialog.new')), el('span.fg-tools__grow'), rm);
    }));
    const addPerson = () => {
      const v = who.value.trim().replace(/\s+/g, ' ');
      if (!v) return;
      if (!v.includes(',') && v.split(' ').length < 2) { ctx.toast(t('review.toast.name_format'), 4000); return; }
      if (!chosen.some((p) => p.toLowerCase() === v.toLowerCase())) chosen.push(v);
      who.value = ''; ppl.checked = true; drawPeople(); who.focus();
    };
    addBtn.addEventListener('click', addPerson);
    who.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addPerson(); } });
    const days = el('select.input.rv-days', { id: 'rv-days', 'aria-label': t('review.dialog.expiry') }, [14, 30, 60, 90].map((d) => el('option', { value: d, selected: d === 30 }, t('common.count.days', { n: d, count: d }))));
    const pplBox = el('fieldset.rv-sec', el('legend', el('label.rv-check', { for: 'rv-people' }, ppl, t('review.dialog.people'))),
      el('p.small.muted', t('review.dialog.people_note')),
      el('div.row.rv-who', who, addBtn), known, list, el('label.rv-inline', { for: 'rv-days' }, t('review.dialog.links_valid'), days));

    const err = el('p.small.rv-err', { role: 'alert' });
    const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const go = el('button.btn.btn--primary', { type: 'button' }, t('review.dialog.start'));
    cancel.addEventListener('click', () => finish(null));
    go.addEventListener('click', async () => {
      err.textContent = '';
      if (who.value.trim()) addPerson();
      const people = ppl.checked ? chosen : [];
      if (!gem.checked && !people.length) { err.textContent = t('review.dialog.err_choose'); return; }
      if (ppl.checked && !people.length) { err.textContent = t('review.dialog.err_people'); return; }
      if (gem.checked && !focus.size) { err.textContent = t('review.dialog.err_focus'); return; }
      const body = { project: opts.project, title: title.value.trim() || null, people, gemini: gem.checked, focus: gem.checked ? [...focus] : null,
        model: gem.checked ? (model.value || null) : null, expires_days: Number(days.value) };
      if (scope === 'selection') body.slides = opts.selection;
      else if (scope === 'deck') body.deck = opts.order.id;
      else body.set = opts.set.id;
      go.disabled = true;
      try { const r = await api('/api/reviews', body); finish(r); }
      catch (e) { err.textContent = t('review.dialog.not_created', { msg: e.message }); go.disabled = false; }
    });
    dlg.append(el('div.dialog__body',
      headline('h3', t('review.dialog.title'), t('review.dialog.title_accent')),
      el('p.small.muted', t('review.dialog.project_note', { name: opts.projectName })),
      el('span.label', t('review.dialog.scope')), scopeBox, title, gemBox, pplBox, err,
      el('div.row.dialog__actions', cancel, go)));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(null); });
    document.body.append(dlg);
    dlg.showModal();
    (opts.mode === 'people' ? who : go).focus();
  });
}

/** Ergebnis nach dem Anlegen: Links zum Kopieren. */
export function showCreated(r, ctx) {
  const dlg = el('dialog.dialog.rv-dialog', { 'aria-label': t('review.created.title') });
  const close = el('button.btn.btn--primary', { type: 'button' }, t('review.created.done'));
  close.addEventListener('click', () => { dlg.close(); dlg.remove(); });
  const people = arr(r.reviewers);
  dlg.append(el('div.dialog__body',
    headline('h3', t('review.created.title'), t('review.created.title_accent')),
    el('p', `${r.title} · ${t('common.count.slides', { n: fmt.int(r.slides), count: r.slides })}`),
    r.gemini ? el('p.small', badge(GEMINI[r.gemini] ?? r.gemini, 'accent'), tn('review.created.gemini', { model: r.gemini_model,
      link: el('a', { href: `#pruefungen?r=${r.id}` }, t('review.created.reviews_link')) })) : null,
    people.length ? el('span.label', t('review.created.links')) : null,
    people.length ? el('ul.rv-people.rv-people--links', people.map((p) => el('li', el('span.rv-people__name', p.name), linkField(p.link, ctx.toast)))) : null,
    people.length ? el('p.small.muted', r.gemini ? t('review.created.links_after_gemini') : t('review.created.links_soon')) : null,
    el('div.row.dialog__actions', close)));
  document.body.append(dlg);
  dlg.showModal();
  close.focus();
}
