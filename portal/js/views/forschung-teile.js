/**
 * Parts shared by the hypothesis and the finding page (both are plain documents): the interpretation section
 * (reading view, empty state and the seven-part editor), "Verwandt" (links, theory), the evidence list and the
 * change log for "Technische Details".
 */
// i18n: done
import { el } from '../lib/dom.js';
import { t } from '../lib/i18n.js';
import { arr, kids, put, SECTIONS, interpState, md, RELATION, resultPill, refLink, EVIDENCE, when, hypHref, findHref, isFinding, linkify,
  STATUS } from './forschung-lib.js';

// ---------------------------------------------------------------- interpretation
/**
 * The section body: reading view (filled parts with their headings), or an empty state with "Interpretation schreiben".
 * save(sections) → Promise<new interpretation | null>. readOnly hides the buttons (withdrawn items).
 */
export function interpretationSection({ interp, save, readOnly, ctx, verdict }) {
  const box = el('div.fo-interp');
  let current = interp ?? null;
  const show = () => {
    const st = interpState(current);
    if (!st.filled) {
      put(box, el('div.fo-empty', el('p', t('forschung.interp.empty')),
        el('p.fo-muted', t('forschung.interp.empty_hint')),
        readOnly ? null : el('button.btn.btn--primary', { type: 'button', on: { click: edit } }, t('forschung.interp.write'))));
      return;
    }
    put(box, SECTIONS.filter((s) => String(current.sections?.[s.key] ?? '').trim()).map((s) => el('div.fo-interp__part', el('h3', s.label), md(current.sections[s.key]))),
      el('p.fo-muted.fo-interp__by', kids(st.complete ? null : t('forschung.interp.incomplete', { missing: st.need - st.done, need: st.need }),
        current.author ? t('forschung.interp.by', { author: current.author }) : null, current.at ? when(current.at) : null).join(' · ')),
      readOnly ? null : el('button.btn', { type: 'button', on: { click: edit } }, t('common.action.edit')));
  };
  const edit = () => put(box, interpretationEditor({ interp: current, ctx, verdict,
    onCancel: show,
    save: async (sections) => { const next = await save(sections); current = next ?? { ...(current ?? {}), sections, at: new Date().toISOString() }; show(); return current; } }));
  show();
  return box;
}

/** The seven-part editor: a label, a short hint and a text field per part; four parts are needed. */
export function interpretationEditor({ interp, save, onCancel, ctx, verdict }) {
  const values = Object.fromEntries(SECTIONS.map((s) => [s.key, interp?.sections?.[s.key] ?? '']));
  const status = el('span.fo-muted', { 'aria-live': 'polite' });
  const saveB = el('button.btn.btn--primary', { type: 'button' }, t('common.action.save'));
  const cancelB = el('button.btn', { type: 'button', on: { click: () => onCancel?.() } }, t('common.action.cancel'));
  const drawStatus = () => {
    const st = interpState({ sections: values });
    status.textContent = st.complete ? t('forschung.interp.all_required') : t('forschung.interp.required_done', { done: st.done, need: st.need });
  };
  const parts = SECTIONS.map((s) => {
    const ta = el('textarea.input.fo-ed__ta', { rows: 3, id: `fo-ie-${s.key}`, 'aria-label': s.label });
    ta.value = values[s.key];
    const grow = () => { ta.style.height = 'auto'; ta.style.height = `${Math.min(480, ta.scrollHeight + 2)}px`; };
    ta.addEventListener('input', () => { values[s.key] = ta.value; grow(); drawStatus(); });
    requestAnimationFrame(grow);
    return el('div.fo-ed__part', el('label', { for: `fo-ie-${s.key}` }, s.label, s.req ? el('span.fo-muted', t('forschung.interp.required_suffix')) : null), el('p.fo-muted.fo-ed__hint', s.hint), ta);
  });
  saveB.addEventListener('click', async () => {
    saveB.disabled = true;
    try {
      await save(Object.fromEntries(SECTIONS.map((s) => [s.key, String(values[s.key] ?? '').trim()])));
      ctx?.toast(t('forschung.interp.saved'));
    } catch (e) { saveB.disabled = false; ctx?.toast(t('common.error.not_saved', { msg: e.message }), 6000); }
  });
  drawStatus();
  const lesson = verdict === 'not_supported' || verdict === 'inconclusive'
    ? el('p.fo-muted', t('forschung.interp.lesson')) : null;
  return el('div.fo-ed', lesson, parts, el('div.fo-ed__bar', saveB, cancelB, status));
}

// ---------------------------------------------------------------- Verwandt
/** Links to other hypotheses and findings, plus the theory the item is anchored in. */
export function relatedList({ links, theories, extra }) {
  const items = arr(links).map((l) => {
    const label = RELATION[l.relation]?.[l.direction === 'in' ? 'in' : 'out'] ?? l.relation_label ?? l.relation;
    const f = isFinding(l);
    return el('li', el('span.fo-muted', `${label} `), el('a', { href: f ? findHref(l) : hypHref(l) }, kids(l.code, l.title).join(' – ')),
      f ? el('span.fo-muted', t('forschung.related.finding_suffix')) : l.verdict ? el('span.fo-muted', ` · ${resultPill(l.verdict).textContent}`) : l.status ? el('span.fo-muted', ` · ${STATUS[l.status] ?? l.status}`) : null);
  });
  const th = arr(theories).map((tc) => el('li', el('span.fo-muted', t('forschung.related.theory_prefix')), tc.name ?? tc.id,
    arr(tc.scholars).length ? el('span.fo-muted', ` · ${arr(tc.scholars).map((s) => s.name ?? s).join('; ')}`) : null));
  const all = [...arr(extra), ...items, ...th];
  return all.length ? el('ul.fo-list', all) : el('p.fo-muted', t('forschung.related.empty'));
}

// ---------------------------------------------------------------- evidence (findings)
export function evidenceList(items) {
  const ev = arr(items);
  if (!ev.length) return el('p.fo-muted', t('forschung.evidence.empty'));
  const quotes = ev.filter((e) => e.kind === 'quote');
  const media = ev.filter((e) => e.kind === 'photo' || e.kind === 'video');
  const rest = ev.filter((e) => !['quote', 'photo', 'video'].includes(e.kind));
  return el('div.fo-ev',
    quotes.map((q) => el('figure.fo-quote', el('blockquote', t('forschung.evidence.quoted', { quote: String(q.quote ?? q.text ?? '').replace(/^[„"]|[“"]$/g, '') })),
      el('figcaption.fo-muted', kids(q.speaker ?? t('forschung.evidence.no_role'), q.note).join(' · ')))),
    media.length ? el('div.fo-media', media.map(mediaItem)) : null,
    rest.length ? el('ul.fo-list', rest.map((e) => el('li', el('span.fo-muted', `${EVIDENCE[e.kind] ?? e.kind} `),
      e.kind === 'file' ? el('span', fileName(e.ref)) : refLink(e.ref, kids(e.ref, e.title).join(' – ')),
      e.version ? el('span.fo-muted', t('forschung.evidence.version_suffix', { v: e.version })) : null,
      e.note && e.kind !== 'file' ? el('span.fo-muted', ` · ${e.note}`) : null))) : null);
}
const fileName = (p) => String(p ?? '').split('/').pop();

/** Photo or video from the media archive: picture from the item or, if missing, from /api/photos/<id>. */
function mediaItem(e) {
  const id = String(e.ref ?? '').split(':')[1];
  const img = el('img', { alt: e.note ?? e.ref ?? '', loading: 'lazy', decoding: 'async' });
  const link = el('a.fo-media__img', { target: '_blank', rel: 'noopener', title: t('forschung.evidence.open_larger') }, img);
  const fig = el('figure.fo-media__item', link, el('figcaption.fo-muted', kids(EVIDENCE[e.kind], e.note).join(' · ')));
  const setUrls = (p) => {
    if (p?.thumb_url) img.src = p.thumb_url; else fig.classList.add('is-missing');
    link.href = p?.view_url ?? p?.thumb_url ?? '#';
  };
  if (e.thumb_url) setUrls(e);
  else if (id) fetch(`/api/photos/${id}`, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then(setUrls).catch(() => setUrls(null));
  else setUrls(null);
  return fig;
}

// ---------------------------------------------------------------- change log (Technische Details)
const ACTION = { create: t('forschung.fstatus.recorded'), prereg: t('forschung.status.preregistered'), start: t('forschung.action.start'), deviate: t('forschung.action.deviate'), result: t('forschung.action.result'),
  interpret: t('forschung.action.interpret'), link: t('forschung.action.link'), withdraw: t('forschung.status.withdrawn'), revise: t('forschung.status.revised'), evidence: t('forschung.action.evidence'), derive: t('forschung.action.derive'),
  update: t('forschung.action.update'), import: t('forschung.action.import') };
export function logList(log) {
  const ls = arr(log).slice().sort((a, b) => String(b.at ?? '').localeCompare(String(a.at ?? '')));
  if (!ls.length) return el('p.fo-muted', t('forschung.log.empty'));
  return el('ul.fo-list.fo-log', ls.slice(0, 60).map((e) => el('li', el('span.fo-muted', `${when(e.at)} · `), ACTION[e.action] ?? e.action ?? '–',
    e.by ? el('span.fo-muted', ` · ${e.by}`) : null)));
}

/** Calm definition list; rows without a value are left out. */
export function defs(rows) {
  const r = rows.filter(([, v]) => v !== null && v !== undefined && v !== '' && !(Array.isArray(v) && !v.length));
  return el('dl.fo-dl', r.map(([k, v]) => el('div', el('dt', k), el('dd', typeof v === 'string' ? el('span', ...linkify(v)) : v))));
}
