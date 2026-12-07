/**
 * Forschung › Finding (#forschung?f=<id>): the same document pattern as a hypothesis. A finding is a result without a
 * prior hypothesis – "explorativ" once in the meta line, never shown as confirmed. Sections: Befund · Belege ·
 * Interpretation · Verwandt · Technische Details (collapsed). "Hypothese daraus ableiten" creates a linked hypothesis.
 * Data: GET /api/research/findings/<id>; POST {action: 'interpret' | 'derive_hypothesis'}.
 */
// i18n: done
import { el, segmented } from '../lib/dom.js';
import { t } from '../lib/i18n.js';
import { arr, kids, api, put, KIND, STRENGTH_LABEL, FSTATUS, DIRECTION, md, linkify, day, seriesLabel, hypHref, normFinding } from './forschung-lib.js';
import { interpretationSection, relatedList, evidenceList, logList, defs } from './forschung-teile.js';

const LIST_KEY = 'fundus-forschung-liste';
/** "← Forschung", back to the list with the filters the person used last. */
export function backLink() {
  let href = '#forschung';
  try { href = sessionStorage.getItem(LIST_KEY) || href; } catch { /* privat */ }
  return el('p.fo-back', el('a', { href }, t('forschung.doc.back')));
}
export const rememberList = (hash) => { try { sessionStorage.setItem(LIST_KEY, hash); } catch { /* privat */ } };

export function render(root, ctx, id, alive) {
  const doc = el('article.fo-doc');
  root.append(doc);
  let f = null;

  async function load() {
    put(doc, el('p.fo-muted', t('forschung.common.loading')));
    try {
      f = normFinding(await api(`/findings/${encodeURIComponent(id)}`));
      if (!alive()) return;
      draw();
      document.title = t('forschung.doc.title', { code: f.code ?? t('forschung.type.finding') });
    } catch (e) { put(doc, backLink(), el('p', e.status === 404 ? t('forschung.finding.not_found', { id }) : t('common.error.not_loadable', { msg: e.message }))); }
  }

  function draw() {
    const c = f.context ?? {};
    const derived = f.links.filter((l) => l.relation === 'derived_from' && l.direction === 'in');
    const deriveB = f.status !== 'withdrawn' ? el('button.btn', { type: 'button', on: { click: deriveDialog } }, t('forschung.finding.derive')) : null;
    put(doc,
      backLink(),
      el('header.fo-doc__head',
        el('p.fo-doc__code', kids(f.code, t('forschung.type.finding')).join(' · ')),
        el('h1', f.title),
        el('p.fo-muted', kids(f.series ? seriesLabel(f.series) : t('forschung.series.none'), KIND[f.kind], t('forschung.finding.exploratory'), f.visibility === 'internal' ? t('common.visibility.internal') : null,
          f.status && f.status !== 'recorded' ? FSTATUS[f.status] : null, f.created_at ? t('forschung.doc.recorded_on', { date: day(f.created_at) }) : null).join(' · ')),
        derived.length ? el('p.fo-muted', t('forschung.finding.derived_label'), derived.map((l, i) => el('span', i ? ', ' : '', el('a', { href: hypHref(l) }, l.code ?? t('forschung.type.hypothesis'))))) : null,
        deriveB ? el('div.fo-doc__actions', deriveB) : null),
      el('section.fo-sec', el('h2', t('forschung.finding.section')),
        f.statement ? el('p', ...linkify(f.statement)) : null,
        defs([[t('forschung.finding.strength'), STRENGTH_LABEL[f.strength] ?? null], [t('forschung.finding.setting'), c.setting ?? null], [t('forschung.prereg.sample'), c.sample ?? null], [t('forschung.finding.period'), c.period ?? null], [t('forschung.prereg.method'), f.method ?? null]]),
        f.detail ? el('details.fo-fulltext', el('summary', t('forschung.finding.full_text')), md(f.detail)) : null),
      el('section.fo-sec', el('h2', t('forschung.finding.evidence')), evidenceList(f.evidence)),
      el('section.fo-sec', el('h2', t('forschung.label.interpretation')), interpretationSection({ interp: f.interpretation, ctx, readOnly: f.status === 'withdrawn',
        save: async (sections) => {
          const r = await api(`/findings/${f.id}`, { action: 'interpret', interpretation: sections, author: 'Falk (Portal)' });   // i18n-ignore: server value
          if (r?.id) { f = normFinding(r); return f.interpretation; }
          return null;
        } })),
      el('section.fo-sec', el('h2', t('forschung.doc.related')), relatedList({ links: f.links.filter((l) => !derived.includes(l)), theories: f.theories })),
      el('details.fo-tech', el('summary', t('forschung.doc.technical')), el('div.fo-tech__body',
        defs([[t('forschung.doc.source'), f.source ?? null], [t('forschung.doc.identifier'), f.ref ?? `finding:${f.id}`]]),
        el('div', el('h3', t('forschung.doc.history')), logList(f.log)))));
  }

  // ---------------------------------------------------------------- derive a hypothesis
  function deriveDialog() {
    const dlg = el('dialog.dialog.fo-derive');
    const title = el('input.input', { type: 'text', 'aria-label': t('forschung.label.title'), placeholder: t('forschung.derive.title_placeholder') });
    const stmt = el('textarea.input', { rows: 3, 'aria-label': t('forschung.prereg.statement'), placeholder: t('forschung.derive.statement_placeholder') });
    stmt.value = f.statement ?? '';
    let kind = f.kind === 'quantitative' ? 'quantitative' : 'qualitative';
    const kseg = segmented(Object.entries(KIND).map(([value, label]) => ({ value, label })), kind, (v) => { kind = v; }, t('forschung.label.kind'));
    const dir = el('select.input', { 'aria-label': t('forschung.prereg.direction') }, ['+', '-', '≠', 'qualitative'].map((v) => el('option', { value: v }, DIRECTION[v])));
    dir.value = kind === 'qualitative' ? 'qualitative' : '+';
    const msg = el('p.fo-muted', t('forschung.derive.hint', { code: f.code ?? t('forschung.derive.this_finding') }));
    const ok = el('button.btn.btn--primary', { type: 'button' }, t('forschung.derive.create'));
    const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const close = () => { dlg.close(); dlg.remove(); };
    cancel.addEventListener('click', close);
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
    ok.addEventListener('click', async () => {
      if (!title.value.trim() || !stmt.value.trim()) { msg.textContent = t('forschung.derive.required'); return; }
      ok.disabled = true;
      try {
        const body = { title: title.value.trim(), statement: stmt.value.trim(), kind, direction: dir.value === 'qualitative' ? null : dir.value };
        const r = await api(`/findings/${f.id}`, { action: 'derive_hypothesis', hypothesis: body, ...body });
        close();
        const hid = r?.hypothesis?.id ?? (r?.type === 'hypothesis' || r?.code ? r.id : null);
        ctx.toast(t('forschung.derive.created', { code: r?.hypothesis?.code ?? r?.code ?? '' }), 5000);
        if (hid) location.hash = hypHref(hid); else load();
      } catch (e) { ok.disabled = false; msg.textContent = t('forschung.derive.not_created', { msg: e.message }); }
    });
    const row = (l, c) => el('label.fo-form__row', el('span', l), c);
    dlg.append(el('div.dialog__body.fo-form', el('h3', t('forschung.finding.derive')), row(t('forschung.label.title'), title), row(t('forschung.prereg.statement'), stmt),
      el('div.fo-form__row', el('span', t('forschung.label.kind')), kseg.el), row(t('forschung.prereg.direction'), dir), msg, el('div.fo-form__bar', ok, cancel)));
    document.body.append(dlg);
    dlg.showModal();
    title.focus();
  }

  load();
}
