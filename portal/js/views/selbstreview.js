/**
 * Selbst-Review (0.3.6, #selbstreview?r=<id>&n=<position>[&e=<exhibit>][&o=1]): Falk geht einen Foliensatz selbst durch.
 * Arbeitsmodus ohne Seitenleiste: Leiste oben (‹ Foliensatz, ← n/N →, Werkzeuge, Fortschritt, Übersicht, Anordnung, ⋯),
 * Folienleiste links (Nummer, eigene Notizen, Urteilsfarbe), Bühne mit der neuesten Version der Folie (review-kit/draw.js),
 * direkt darunter die Urteilsleiste, Notizbereich unten oder rechts (review-kit/panel.js) mit den Reitern Folie, Zum ganzen
 * Satz, Quellen, Daten und dem klebenden Textfeld (review-kit/notefield.js). UX-CONCEPT §3.2–3.4, Mockups 02–04 und 06.
 *
 * Daten: GET /api/reviews/<id> (slides_list mit current_png, self {pos, verdicts, counts, done, notes}),
 * POST /api/reviews/<id> {action: self_verdict | self_undo | self_pos | close}, GET /api/feedback?review=<id>&status=all&source=owner
 * (eigene Notizen je Folie und zum ganzen Satz), GET /api/slide-review/<exhibit> (alle Beiträge, Quellen, Daten),
 * GET /api/exhibits/<exhibit> (Versionen, Decks), POST /api/feedback (neu | edit | withdraw).
 *
 * Tasten (keys.js; nicht im Textfeld): J/→ K/← blättern, N Notiz, 1/2/3 Urteil + nächste Folie, ⌘Z/Strg+Z rückgängig,
 * V R C A P T Werkzeuge (C = Kreis; O ist die Übersicht), H Markierungen ausblenden solange gedrückt, G andere Beiträge,
 * L Anordnung, O Übersicht. Esc verlässt den Modus nie.
 */
// i18n: done
import { el } from '../lib/dom.js';
import { t, tn } from '../lib/i18n.js';
import { openMenu } from '../lib/menu.js';
import { createDraw, shortText } from '../review-kit/draw.js';
import { createPanel } from '../review-kit/panel.js';
import { createNoteField } from '../review-kit/notefield.js';
import { bindKeys } from '../review-kit/keys.js';
import { undoToast } from '../review-kit/toast.js';
import { anchor, shapeNode, newSvg, isShape } from '../review-kit/shapes.js';
import { stageBadge, copyText } from './review-ui.js';
import { renderOverview, sessionOrder } from './selbstreview-uebersicht.js';
import { when } from './selbstreview-start.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false);

async function api(path, body) {
  const r = await fetch(path, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

export const TOOLS = [
  { t: null, key: 'v', label: t('selbst.tool.pointer'), ic: 'v' },
  { t: 'rect', key: 'r', label: t('selbst.tool.rect'), ic: 'r' },
  { t: 'ellipse', key: 'c', label: t('selbst.tool.ellipse'), ic: 'o' },
  { t: 'arrow', key: 'a', label: t('selbst.tool.arrow'), ic: 'a' },
  { t: 'pen', key: 'p', label: t('selbst.tool.pen'), ic: 'p' },
  { t: 'text', key: 't', label: t('selbst.tool.text'), ic: 't' },
];
const TOOL_WORD = { rect: t('selbst.tool.rect'), ellipse: t('selbst.tool.ellipse'), arrow: t('selbst.tool.arrow'), pen: t('selbst.tool.sketch'), text: t('selbst.tool.text_on_slide') };
export const VERDICT = { ok: [t('common.verdict.keep'), 'ok'], fix: [t('common.verdict.revise'), 'fix'], cut: [t('selbst.verdict.cut_done'), 'cut'] };
const OWN_STATUS = {
  open: [t('common.status.open'), 'warning'], in_progress: [t('common.status.in_progress'), 'accent'], incorporated: [t('common.status.incorporated'), 'success'],
  answered: [t('common.status.answered'), 'outline'], rejected: [t('common.status.declined'), 'outline'], decision: [t('selbst.status.your_decision'), 'danger'],
};
const isOwn = (d) => d.source === 'owner' && d.target?.kind !== 'trash' && d.status !== 'withdrawn';

function statusChip(d) {
  const [label, tone] = OWN_STATUS[d.status] ?? [d.status, 'outline'];
  const word = d.status === 'incorporated' && d.resolved_version ? t('selbst.status.in_version', { status: label, v: d.resolved_version }) : label;
  return el('span.badge', { class: `badge badge--${tone}` }, word);
}
const weightSign = (d) => el('span.sr-wt', { title: d.weight === 'suggestion' ? t('common.weight.suggestion') : t('common.weight.error') }, d.weight === 'suggestion' ? '◇' : '!');

export function render(root, ctxIn) {
  // plain notices replace a visible undo notice instead of overlapping it
  const ctx = { ...ctxIn, toast: (msg, ms) => { st?.toast?.dismiss(); ctxIn.toast(msg, ms); } };
  const hp = new URLSearchParams(location.hash.split('?')[1] ?? '');
  const rid = hp.get('r');
  const shell = document.getElementById('shell');
  shell?.classList.add('shell--focus');
  root.classList.add('sr');
  let alive = true;
  const cleanups = [];
  const done = () => { alive = false; cleanups.forEach((f) => { try { f(); } catch { /* weiter aufräumen */ } }); shell?.classList.remove('shell--focus'); root.classList.remove('sr'); };
  if (!rid) {
    root.append(el('div.sr-empty', el('h1', t('selbst.label.self_review')), el('p', tn('selbst.empty.none', { link: el('a', { href: '#folien' }, t('selbst.empty.slides_link')) }))));
    return done;
  }

  const st = {
    review: null, slides: [], self: { verdicts: {}, counts: {} }, n: Number(hp.get('n')) || null, wantEx: hp.get('e'),
    mode: hp.get('o') ? 'overview' : 'review', tab: 'slide', tool: null, sel: null, pending: null,
    showOthers: false, hide: false, setNotes: [], ownCount: new Map(), slideData: new Map(), exData: new Map(), viewVersion: null,
    undo: [], toast: null,
  };

  // ------------------------------------------------------------------ Gerüst
  const bar = el('header.sr-bar');
  const strip = el('nav.sr-strip', { 'aria-label': t('selbst.label.slides') });
  const pane = el('div.sr-pane');
  const work = el('div.sr-work', strip, pane);
  root.append(bar, work);

  const img = el('img.sr-img', { alt: '', draggable: 'false' });
  const marks = newSvg();
  marks.classList.add('rk-layer', 'sr-marks');
  const pins = el('div.sr-pins');
  const verBanner = el('div.sr-verbanner', { hidden: true });
  const frame = el('div.rk-frame', img, marks, pins, verBanner);
  const stage = el('div.sr-stage', frame);
  const verdict = el('div.sr-verdict', { role: 'toolbar', 'aria-label': t('selbst.verdict.aria'), 'data-tour': 'sr-verdict' });
  const notesHead = el('div.sr-notes__head');
  const tabs = el('div.rk-tabs', { role: 'tablist', 'aria-label': t('selbst.notes.aria') });
  const collapsedLine = el('div.rk-collapsed');
  const list = el('div.rk-list', { role: 'list' });
  const notes = el('div.sr-notes', { 'data-tour': 'sr-notes' }, notesHead, tabs, collapsedLine, list);
  const fieldWrap = el('div.sr-fieldwrap');
  const main = el('div.sr-main');
  const overviewBox = el('div.sr-overview', { hidden: true });
  pane.append(main, overviewBox);
  main.append(stage, verdict, notes, fieldWrap);

  let panel = null;
  let field = null;
  let fieldKey = null;
  const draw = createDraw({
    frame, img,
    strings: { done: t('kit.sketch.done'), discard: t('kit.sketch.discard'), undo: t('kit.sketch.undo'), bar: t('kit.sketch.bar') },
    onShape: (shape) => onShape(shape),
    onCancel: () => {},
  });
  cleanups.push(() => draw.destroy());
  // Fokus ins Textfeld schliesst eine laufende Skizze ab (eine aktive Eingabe)
  fieldWrap.addEventListener('focusin', () => { if (draw.tool === 'pen') draw.finalize(); });
  fieldWrap.addEventListener('input', () => { if (st.pending?.tool === 'text') drawMarks(); });

  // ------------------------------------------------------------------ Daten
  const cur = () => st.slides.find((s) => s.position === st.n) ?? st.slides[0] ?? null;
  const total = () => st.slides.length;
  const verdictOf = (pos) => st.self.verdicts?.[pos] ?? st.self.verdicts?.[String(pos)] ?? null;
  const doneCount = () => Object.keys(st.self.verdicts ?? {}).length;

  async function loadReview() {
    const r = await api(`/api/reviews/${rid}`);
    st.review = r;
    st.slides = arr(r.slides_list);
    st.self = r.self ?? { verdicts: {}, counts: {} };
    if (st.wantEx) {
      const s = st.slides.find((x) => String(x.id) === String(st.wantEx));
      if (s) st.n = s.position;
      st.wantEx = null;
    }
    if (!st.n || !st.slides.some((s) => s.position === st.n)) st.n = st.self.pos || st.slides[0]?.position || 1;
  }
  async function loadOwn() {
    const fb = await api(`/api/feedback?review=${rid}&status=all&source=owner`);
    st.setNotes = arr(fb.set_notes).filter(isOwn);
    st.ownCount = new Map(arr(fb.slides).map((s) => [s.exhibit, arr(s.items).filter((d) => d.id && isOwn(d)).length]));
  }
  async function slideData(eid, fresh = false) {
    if (!fresh && st.slideData.has(eid)) return st.slideData.get(eid);
    const d = await api(`/api/slide-review/${eid}`);
    st.slideData.set(eid, d);
    return d;
  }
  async function exData(eid) {
    if (st.exData.has(eid)) return st.exData.get(eid);
    const d = await api(`/api/exhibits/${eid}`).catch(() => null);
    st.exData.set(eid, d);
    return d;
  }
  /** Beiträge zur Folie: eigene (nummeriert in Reihenfolge des Anlegens) und andere (Gemini, Personen). */
  function itemsOf(eid) {
    const d = st.slideData.get(eid);
    const items = arr(d?.feedback).flatMap((s) => arr(s.items));
    const own = items.filter(isOwn).sort((a, b) => a.id - b.id).map((x, i) => ({ ...x, number: i + 1 }));
    const others = items.filter((x) => x.source !== 'owner');
    return { own, others };
  }

  // ------------------------------------------------------------------ Leiste oben
  function drawBar() {
    const r = st.review;
    const s = cur();
    const backHref = r ? `#folien?p=${encodeURIComponent(r.project)}${r.set_id ? `&set=${r.set_id}` : ''}${s ? `&e=${s.id}` : ''}` : '#folien';
    const prev = el('button.btn.btn--small.sr-nav', { type: 'button', title: t('selbst.nav.prev_title'), 'aria-label': t('selbst.nav.prev'), disabled: st.n <= (st.slides[0]?.position ?? 1) }, '←');
    const next = el('button.btn.btn--small.sr-nav', { type: 'button', title: t('selbst.nav.next_title'), 'aria-label': t('selbst.nav.next'), disabled: st.n >= (st.slides[st.slides.length - 1]?.position ?? 1) }, '→');
    prev.addEventListener('click', () => go(-1, true));
    next.addEventListener('click', () => go(1, true));
    const tools = el('div.sr-tools', { role: 'group', 'aria-label': t('selbst.bar.tools'), 'data-tour': 'sr-tools' }, TOOLS.map((x) => {
      const b = el('button.sr-tool', { type: 'button', 'aria-pressed': String(st.tool === x.t), title: `${x.label} (${x.key.toUpperCase()})`, disabled: st.mode !== 'review' || st.tab === 'set' && x.t !== null },
        el('i', { class: `sr-tic sr-tic--${x.ic}`, 'aria-hidden': 'true' }), el('span.sr-tool__l', x.label), el('kbd', x.key.toUpperCase()));
      b.addEventListener('click', () => setTool(x.t));
      return b;
    }));
    const n = doneCount();
    const prog = el('span.sr-prog', { title: t('selbst.bar.progress_title', { n, total: total() }) },
      el('i', { style: { '--p': `${Math.round(100 * n / Math.max(1, total()))}%` } }), el('span.sr-prog__long', t('selbst.bar.progress', { n, total: total() })), el('span.sr-prog__short', `${n}/${total()}`));
    const ov = el('button.btn.btn--small', { type: 'button', title: t('selbst.bar.overview_title'), class: `btn btn--small${st.mode === 'overview' ? ' btn--primary' : ''}` }, t('selbst.bar.overview'));
    ov.addEventListener('click', () => setMode(st.mode === 'overview' ? 'review' : 'overview'));
    const lay = panel?.mode ?? 'dock';
    const side = el('button.sr-lay', { type: 'button', 'aria-pressed': String(lay === 'side'), title: t('selbst.bar.side_title'), 'aria-label': t('selbst.bar.side') }, '▥');
    const dock = el('button.sr-lay', { type: 'button', 'aria-pressed': String(lay === 'dock'), title: t('selbst.bar.dock_title'), 'aria-label': t('selbst.bar.dock') }, '▤');
    side.addEventListener('click', () => setLayout('side'));
    dock.addEventListener('click', () => setLayout('dock'));
    const more = el('button.btn.btn--small', { type: 'button', 'aria-haspopup': 'menu', 'aria-label': t('common.action.more'), title: t('selbst.bar.more_title') }, '⋯');
    more.addEventListener('click', () => openMenu(more, [
      [t('selbst.overview.title'), () => setMode('overview'), false, { kbd: 'O' }],
      [t('selbst.order.copy'), () => copyOrder()],
      [t('selbst.bar.keys'), () => keyHelp()],
      ['—'],
      [t('selbst.close.action'), () => setMode('overview')],
    ]));
    bar.replaceChildren(
      el('a.btn.btn--ghost.btn--small.sr-back', { href: backHref, title: t('selbst.nav.back_set_title') }, t('selbst.nav.back_set')),
      el('span.sr-crumb', el('span.sr-crumb__lbl', t('selbst.label.self_review')), el('b', { title: r?.title ?? '' }, r ? (r.scope_label ?? r.title) : '…')),
      el('span.sr-sep'), prev, el('span.sr-pos', `${st.n ?? '–'} / ${total() || '–'}`), next, el('span.sr-sep'),
      tools, el('span.sr-grow'), prog, ov, el('span.sr-layseg', { role: 'group', 'aria-label': t('selbst.bar.layout') }, side, dock), more);
  }

  // ------------------------------------------------------------------ Folienleiste
  function drawStrip() {
    strip.replaceChildren(...st.slides.map((s) => {
      const v = verdictOf(s.position);
      const c = st.ownCount.get(s.id) ?? 0;
      const b = el('button.sr-th', { type: 'button', class: `sr-th${s.position === st.n ? ' is-cur' : ''}${v === 'cut' ? ' is-cut' : ''}`,
        title: `${t('selbst.strip.thumb', { n: s.position, title: s.title || s.slug })}${v ? ` · ${VERDICT[v][0]}` : ''}`, 'aria-current': s.position === st.n ? 'true' : null, data: { pos: String(s.position) } },
      el('img', { src: s.current_preview || s.preview || '', alt: '', loading: 'lazy', draggable: 'false' }),
      el('span.sr-th__n', String(s.position)),
      c ? el('span.sr-th__c', String(c)) : null,
      v ? el('span.sr-th__v', { class: `sr-th__v sr-v--${v}`, 'aria-hidden': 'true' }) : null);
      b.addEventListener('click', () => goTo(s.position));
      return b;
    }));
    strip.querySelector('.is-cur')?.scrollIntoView({ block: 'nearest' });
  }

  // ------------------------------------------------------------------ Urteilsleiste
  function drawVerdict() {
    const s = cur();
    const v = s ? verdictOf(s.position) : null;
    const vb = (key, code, label, title, extra = null) => {
      const b = el('button.sr-vb', { type: 'button', class: `sr-vb sr-vb--${code}${v === code ? ' is-on' : ''}`, 'aria-pressed': String(v === code), title },
        el('kbd', key), extra, label);
      b.addEventListener('click', () => setVerdict(code));
      return b;
    };
    verdict.replaceChildren(
      el('span.sr-verdict__lbl', t('selbst.label.slide_n', { n: s?.position ?? '–' })),
      vb('1', 'ok', t('common.verdict.keep'), t('selbst.verdict.keep_title')),
      vb('2', 'fix', t('common.verdict.revise'), t('selbst.verdict.revise_title')),
      vb('3', 'cut', t('common.verdict.cut'), t('selbst.verdict.cut_title'), el('span.sr-vb__ic', { 'aria-hidden': 'true' }, '🗑')),
      el('span.sr-grow'),
      el('span.sr-hint', st.tool === 'pen' || st.pending?.tool === 'pen' ? t('selbst.hint.draw') : '',
        tn('selbst.hint.keys', { n: el('kbd', 'N'), j: el('kbd', 'J'), k: el('kbd', 'K') })));
  }

  // ------------------------------------------------------------------ Bühne und Markierungen
  async function showImage() {
    const s = cur();
    if (!s) return;
    let src = s.current_png || s.png || s.current_preview || '';
    verBanner.hidden = true;
    if (st.viewVersion && st.viewVersion !== s.current) {
      const ex = await exData(s.id);
      const v = arr(ex?.versions).find((x) => x.n === st.viewVersion);
      if (v?.urls?.png || v?.urls?.preview) {
        src = v.urls.png || v.urls.preview;
        const back = el('button.btn.btn--small', { type: 'button' }, t('selbst.version.back', { v: s.current }));
        back.addEventListener('click', () => { st.viewVersion = null; showImage(); drawMarks(); });
        verBanner.replaceChildren(el('span', t('selbst.version.showing', { v: st.viewVersion })), back);
        verBanner.hidden = false;
      }
    }
    if (img.getAttribute('src') !== src) img.src = src;
    img.alt = s.title || s.slug || '';
    frame.classList.toggle('sr-frame--cut', verdictOf(s.position) === 'cut');
  }
  const shownVersion = () => st.viewVersion ?? cur()?.current;

  function pin(x, y, label, cls = '', onClick = null, text = null) {
    const p = el('span.rk-pin', { class: `rk-pin ${cls}`.trim(), style: { left: `${x * 100}%`, top: `${y * 100}%` } }, label);
    if (onClick) { p.classList.add('sr-pin--click'); p.addEventListener('click', (e) => { e.stopPropagation(); onClick(); }); }
    const out = [p];
    if (text) out.push(el('span.rk-plabel', { class: `rk-plabel ${cls}`.trim(), style: { left: `${x * 100}%`, top: `${y * 100}%` } }, text));
    return out;
  }
  function drawMarks() {
    marks.replaceChildren();
    pins.replaceChildren();
    const s = cur();
    if (!s) return;
    frame.classList.toggle('sr-frame--hide', st.hide);
    if (st.tab === 'set') return;
    const { own, others } = itemsOf(s.id);
    const v = shownVersion();
    if (st.showOthers) {
      others.filter((d) => isShape(d.shape) && d.version === v).forEach((d) => {
        const c = d.source === 'ai' ? 'shape--ai' : 'shape--person';
        marks.append(shapeNode(d.shape, `shape ${c}`));
        const a = anchor(d.shape);
        pins.append(...pin(a.x, a.y, d.source === 'ai' ? 'G' : 'P', `sr-pin--${d.source === 'ai' ? 'ai' : 'person'}`));
      });
    }
    own.filter((d) => isShape(d.shape) && d.version === v).forEach((d) => {
      marks.append(shapeNode(d.shape, `shape${d.id === st.sel ? ' is-sel' : ''}`));
      const a = anchor(d.shape);
      pins.append(...pin(a.x, a.y, String(d.number), d.id === st.sel ? 'is-sel' : '', () => selectNote(d), d.shape.tool === 'text' ? shortText(d.text) : null));
    });
    if (st.pending && !st.viewVersion) {
      marks.append(shapeNode(st.pending, 'shape sr-pending'));
      const a = anchor(st.pending);
      const label = st.pending.tool === 'text' ? shortText(field?.value) || t('selbst.marks.text_pending') : null;
      pins.append(...pin(a.x, a.y, String(own.length + 1), 'sr-pin--pending', null, label));
    }
  }

  // ------------------------------------------------------------------ Notizbereich
  function drawTabs(d, own) {
    const counts = { slide: own.length, set: st.setNotes.length, src: arr(d?.sources).length, data: arr(d?.data).length + arr(d?.numbers).length };
    const tab = (id, label) => {
      const tb = el('span', { role: 'tab', tabindex: '0', 'aria-selected': String(st.tab === id), class: st.tab === id ? 'on' : null }, label, el('span.sr-tabc', String(counts[id])));
      const pick = () => setTab(id);
      tb.addEventListener('click', pick);
      tb.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
      return tb;
    };
    tabs.replaceChildren(tab('slide', t('selbst.label.slide')), tab('set', t('selbst.tab.set')), tab('src', t('selbst.tab.sources')), tab('data', t('selbst.tab.data')));
    const listBtn = el('button.btn.btn--small', { type: 'button' }, t('selbst.notes.list'));
    listBtn.addEventListener('click', () => { notes.classList.remove('rk-notes--collapsed'); });
    const others = itemsOf(cur()?.id).others.length;
    const noteCount = t('common.count.notes', { n: own.length, count: own.length });
    collapsedLine.replaceChildren(el('span.sr-verdict__lbl', t('selbst.label.slide_n', { n: st.n })),
      el('span', others ? t('selbst.notes.with_others', { notes: noteCount, n: others, count: others }) : noteCount), el('span.sr-grow'), listBtn);
  }
  async function drawNotes() {
    const s = cur();
    if (!s) return;
    const d = st.slideData.get(s.id);
    const { own, others } = itemsOf(s.id);
    const ex = st.exData.get(s.id);
    const curV = arr(ex?.versions).find((x) => x.n === s.current);
    notesHead.replaceChildren(el('div.sr-notes__meta', `${t('selbst.notes.meta', { n: s.position, v: s.current })}${s.current > s.version && curV?.created_at ? t('selbst.notes.new_since', { when: when(curV.created_at) }) : s.current > s.version ? t('selbst.notes.new_since_start', { v: s.version }) : ''}`),
      el('div.sr-notes__title', s.title || s.slug));
    drawTabs(d, own);
    if (!d) { list.replaceChildren(el('p.sr-muted.sr-pad', t('selbst.notes.loading'))); return; }
    if (st.tab === 'slide') {
      const rows = [...own.map(ownRow), ...others.map(otherRow)];
      list.replaceChildren(...(rows.length ? rows : [el('p.sr-muted.sr-pad', t('selbst.notes.empty_slide'))]));
    } else if (st.tab === 'set') {
      const rows = st.setNotes.map((x, i) => ownRow({ ...x, number: `S${i + 1}` }));
      list.replaceChildren(...(rows.length ? rows : [el('p.sr-muted.sr-pad', t('selbst.notes.empty_set'))]));
    } else if (st.tab === 'src') {
      const srcs = arr(d.sources);
      list.replaceChildren(...(srcs.length ? srcs.map((x) => el('div.sr-row.sr-row--plain',
        el('div.sr-row__main', el('div.sr-row__tx', x.url ? el('a', { href: x.url, target: '_blank', rel: 'noopener' }, x.title || x.url) : (x.title ?? t('selbst.src.fallback', { id: x.id }))),
          el('div.sr-row__meta', [x.authors, x.journal, x.publisher, x.published, x.locator ? t('selbst.src.locator', { loc: x.locator }) : null].filter(Boolean).join(' · ') || ' ')),
        stageBadge(x.verification)))
        : [el('p.sr-muted.sr-pad', d.sources_text ? t('selbst.src.line_unlinked', { text: d.sources_text }) : t('selbst.src.none'))]));
    } else {
      const rows = [
        ...arr(d.numbers).map((x) => el('div.sr-row.sr-row--plain', el('div.sr-row__main', el('div.sr-row__tx', el('strong', x.number), x.claim ? ` – ${x.claim}` : ''),
          el('div.sr-row__meta', `${t('selbst.data.number_meta', { verdict: x.verdict ?? '' })}${x.note ? ` · ${x.note}` : ''}`)))),
        ...arr(d.data).map((x) => el('div.sr-row.sr-row--plain', el('div.sr-row__main',
          el('div.sr-row__tx', `${x.label ?? x.name ?? `${x.kind} ${x.id}`}${x.value !== undefined ? ` · ${x.value}${x.unit ? ` ${x.unit}` : ''}` : ''}${x.period ? ` (${x.period})` : ''}`),
          el('div.sr-row__meta', x.source?.title ?? ' ')), stageBadge(x.verification))),
      ];
      list.replaceChildren(...(rows.length ? rows : [el('p.sr-muted.sr-pad', t('selbst.data.none'))]));
    }
  }
  function ownRow(d) {
    const s = cur();
    const older = st.tab === 'slide' && d.version && s && d.version !== s.current;
    const what = d.shape?.tool ? TOOL_WORD[d.shape.tool] ?? d.shape.tool : t('selbst.notes.note');
    const meta = [older ? t('selbst.notes.for_version', { what, v: d.version }) : what, 'Falk', when(d.created_at)].filter(Boolean).join(' · ');   // i18n-ignore: data (owner name)
    const r = el('div.sr-row', { role: 'listitem', tabindex: '0', class: `sr-row${d.id === st.sel ? ' is-sel' : ''}`, title: d.status === 'open' ? t('selbst.notes.click_edit') : '' },
      el('span.sr-num', { class: `sr-num${older ? ' sr-num--old' : ''}${st.tab === 'set' ? ' sr-num--set' : ''}` }, String(d.number)),
      el('div.sr-row__main', el('div.sr-row__tx', weightSign(d), d.text), el('div.sr-row__meta', meta)),
      statusChip(d));
    r.addEventListener('click', () => selectNote(d));
    r.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); selectNote(d); } });
    r.addEventListener('mouseenter', () => pins.querySelectorAll('.rk-pin').forEach((p) => p.classList.toggle('is-hover', p.textContent === String(d.number))));
    r.addEventListener('mouseleave', () => pins.querySelectorAll('.is-hover').forEach((p) => p.classList.remove('is-hover')));
    return r;
  }
  function otherRow(d) {
    const who = d.source === 'ai' ? 'Gemini' : (d.author || t('selbst.others.person'));
    return el('div.sr-row.sr-row--other', { role: 'listitem' },
      el('span.sr-num', { class: `sr-num sr-num--${d.source === 'ai' ? 'ai' : 'person'}` }, d.source === 'ai' ? 'G' : 'P'),
      el('div.sr-row__main', el('div.sr-row__tx', d.text), el('div.sr-row__meta', [who, when(d.created_at), isShape(d.shape) ? (st.showOthers ? t('selbst.others.shown') : t('selbst.others.hidden')) : null].filter(Boolean).join(' · '))),
      el('span.badge.badge--outline', t('selbst.others.badge')));
  }

  // ------------------------------------------------------------------ Textfeld
  function makeField(force = false) {
    const s = cur();
    const key = st.tab === 'set' ? `sr:${rid}:set` : `sr:${rid}:${s?.id}`;
    if (field && fieldKey === key && !force) return;
    field?.destroy();
    fieldKey = key;
    field = createNoteField({
      strings: { newNote: st.tab === 'set' ? t('selbst.field.new_set_note') : t('kit.field.new_note'), editNote: st.tab === 'set' ? t('selbst.field.edit_set_note') : t('kit.field.edit_note'),
        error: t('kit.field.error'), suggestion: t('kit.field.suggestion'), save: t('kit.field.save'), chars: t('kit.field.chars'), count: t('kit.field.count'),
        draftSaving: t('kit.field.draft_saving'), draftSaved: t('kit.field.draft_saved'), draft: t('kit.field.draft'),
        chip: { rect: t('kit.chip.rect'), ellipse: t('kit.chip.ellipse'), arrow: t('kit.chip.arrow'), pen: t('selbst.tool.sketch'), text: t('kit.chip.text') } },
      draftKey: key,
      onSave: (v) => saveNote(v),
      onCancel: () => {},
    });
    fieldWrap.replaceChildren(field.root);
    const ta = field.root.querySelector('textarea');
    ta.placeholder = st.tab === 'set' ? t('selbst.field.placeholder_set') : t('selbst.field.placeholder_slide');
    // einen gespeicherten Entwurf gleich zeigen (das Feld lädt ihn beim Fokus)
    try { if (localStorage.getItem(`fundus-review-draft:${key}`)) { ta.focus({ preventScroll: true }); ta.blur(); } } catch { /* privat */ }
    if (st.pending) field.attach(st.pending);
  }
  function selectNote(d) {
    st.sel = d.id === st.sel ? null : d.id;
    const s = cur();
    if (st.sel && st.tab === 'slide' && d.version && s && d.version !== s.current && isShape(d.shape)) st.viewVersion = d.version;
    else st.viewVersion = null;
    if (st.sel && d.status === 'open') {
      st.pending = null;
      makeField();
      field.edit({ number: String(d.number).replace(/^S/, ''), text: d.text, weight: d.weight, shape: d.shape ?? null });
      if (!d.shape) field.attach(null);
    } else {
      makeField(true);
    }
    showImage(); drawMarks(); drawNotes();
  }
  async function saveNote({ text, weight, saveAndNext }) {
    const s = cur();
    const editing = st.sel && (st.tab === 'set' ? st.setNotes : itemsOf(s?.id).own).find((x) => x.id === st.sel && x.status === 'open');
    try {
      let saved;
      if (editing) {
        saved = await api('/api/feedback', { id: editing.id, action: 'edit', text, weight, ...(st.pending ? { shape: st.pending } : {}) });
        ctx.toast(t('selbst.toast.note_changed', { n: `${st.tab === 'set' ? 'S' : ''}${editing.number}` }));
      } else if (st.tab === 'set') {
        saved = await api('/api/feedback', { scope: 'set', review: Number(rid), text, weight, kind: 'comment' });
        const entry = { type: 'note', id: saved.id };
        st.undo.push(entry);
        st.toast?.dismiss(); st.toast = undoToast(t('selbst.toast.set_note_saved'), () => undoEntry(entry), undefined, { undo: t('kit.toast.undo') });
      } else {
        saved = await api('/api/feedback', { exhibit: s.id, version: s.current, review: Number(rid), text, weight,
          kind: st.pending ? 'shape' : 'comment', ...(st.pending ? { shape: st.pending } : {}) });
        const entry = { type: 'note', id: saved.id };
        st.undo.push(entry);
        st.toast?.dismiss(); st.toast = undoToast(t('selbst.toast.note_saved'), () => undoEntry(entry), undefined, { undo: t('kit.toast.undo') });
      }
    } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 6000); return; }
    st.pending = null; st.sel = null;
    await refreshSlide();
    makeField(true);
    if (saveAndNext) go(1, true);
  }

  // ------------------------------------------------------------------ Zeichnen
  function setTool(tool) {
    if (st.mode !== 'review') return;
    st.tool = tool;
    draw.setTool(tool);
    drawBar(); drawVerdict();
  }
  function onShape(shape) {
    if (!isShape(shape) || st.tab === 'set') return;
    st.viewVersion = null;
    if (st.sel) { st.sel = null; makeField(true); }   // eine neue Markierung startet immer eine neue Notiz
    st.pending = shape;
    st.undo.push({ type: 'shape' });
    makeField();
    field.attach(shape);
    showImage(); drawMarks(); drawNotes();
    if (!navigating) field.focus();
  }

  // ------------------------------------------------------------------ Navigation
  let navigating = false;
  let posTimer = null;
  async function leaveSlide() {
    navigating = true;
    try { draw.finalize(); } finally { navigating = false; }
    if (st.pending) {
      const text = field?.value.trim();
      if (text) await saveNote({ text, weight: 'error', saveAndNext: false });
      else { st.pending = null; ctx.toast(t('selbst.toast.mark_discarded')); }
    }
    st.sel = null; st.viewVersion = null;
  }
  async function goTo(pos) {
    if (!st.slides.some((s) => s.position === pos) || (pos === st.n && st.mode === 'review')) { if (st.mode !== 'review') setMode('review'); return; }
    await leaveSlide();
    st.n = pos;
    if (st.mode !== 'review') { setMode('review'); return; }
    syncUrl();
    clearTimeout(posTimer);
    posTimer = setTimeout(() => api(`/api/reviews/${rid}`, { action: 'self_pos', position: pos }).catch(() => {}), 600);
    showSlide();
  }
  function go(d) {
    const i = st.slides.findIndex((s) => s.position === st.n);
    const j = Math.max(0, Math.min(st.slides.length - 1, i + d));
    if (j !== i) goTo(st.slides[j].position);
  }
  function syncUrl() {
    const h = `#selbstreview?r=${rid}&n=${st.n}${st.mode === 'overview' ? '&o=1' : ''}`;
    if (location.hash !== h) history.replaceState(null, '', h);
  }
  async function refreshSlide() {
    const s = cur();
    if (!s) return;
    await Promise.all([slideData(s.id, true).catch(() => null), loadOwn().catch(() => null)]);
    if (!alive) return;
    drawStrip(); drawMarks(); drawNotes();
  }
  async function showSlide() {
    const s = cur();
    if (!s) return;
    drawBar(); drawStrip(); drawVerdict();
    makeField();
    showImage(); drawMarks();
    drawNotes();
    await Promise.all([slideData(s.id).catch(() => null), exData(s.id)]);
    if (!alive || cur() !== s) return;
    drawMarks(); drawNotes(); showImage();
    // die nächste Folie vorladen
    const nx = st.slides[st.slides.indexOf(s) + 1];
    if (nx) { slideData(nx.id).catch(() => null); const im = new Image(); im.src = nx.current_png || nx.png || ''; }
  }
  function setTab(id) {
    if (st.tab === id) return;
    if (id === 'set' && st.pending) { ctx.toast(t('selbst.toast.save_mark_first'), 4000); return; }
    st.tab = id; st.sel = null; st.viewVersion = null;
    if (id === 'set') { draw.setTool(null); st.tool = null; }
    makeField();
    drawBar(); drawMarks(); drawNotes(); showImage();
  }
  function setLayout(m) { panel?.setMode(m); drawBar(); }

  // ------------------------------------------------------------------ Urteile
  async function setVerdict(v) {
    const s = cur();
    if (!s || st.mode !== 'review') return;
    await leaveSlide();
    const prev = verdictOf(s.position);
    if (prev === v) { advanceAfterVerdict(s.position); return; }
    let out;
    try {
      if (prev === 'cut') await api(`/api/reviews/${rid}`, { action: 'self_undo', position: s.position });
      out = await api(`/api/reviews/${rid}`, { action: 'self_verdict', position: s.position, verdict: v });
    } catch (e) { ctx.toast(t('selbst.toast.verdict_not_saved', { msg: e.message }), 6000); return; }
    st.self = { ...st.self, ...out };
    if (v === 'cut') s.trashed = true;
    const entry = { type: 'verdict', pos: s.position, prev: prev === 'cut' ? null : prev, v };
    st.undo.push(entry);
    st.toast?.dismiss();
    let text = t('selbst.toast.verdict', { n: s.position, verdict: VERDICT[v][0] });
    if (v === 'cut') {
      const decks = [...new Set(arr(st.exData.get(s.id)?.decks).map((k) => k.deck))];
      text = decks.length ? t('selbst.toast.cut_decks', { n: s.position, decks: decks.slice(0, 2).join(t('selbst.toast.deck_sep')) }) : t('selbst.toast.cut', { n: s.position });
    }
    st.toast = undoToast(text, () => undoEntry(entry), undefined, { undo: t('kit.toast.undo') });
    advanceAfterVerdict(s.position);
  }
  function advanceAfterVerdict(pos) {
    const i = st.slides.findIndex((x) => x.position === pos);
    if (i >= st.slides.length - 1) { drawBar(); drawStrip(); setMode('overview'); return; }
    goTo(st.slides[i + 1].position);
  }
  async function undoEntry(entry) {
    const k = st.undo.indexOf(entry);
    if (k >= 0) st.undo.splice(k, 1);
    try {
      if (entry.type === 'verdict') {
        const out = await api(`/api/reviews/${rid}`, { action: 'self_undo', position: entry.pos });
        st.self = { ...st.self, ...out };
        if (entry.prev) st.self = { ...st.self, ...(await api(`/api/reviews/${rid}`, { action: 'self_verdict', position: entry.pos, verdict: entry.prev })) };
        const s = st.slides.find((x) => x.position === entry.pos);
        if (s) s.trashed = false;
        ctx.toast(entry.v === 'cut' ? t('selbst.toast.slide_restored', { n: entry.pos }) : t('selbst.toast.verdict_undone', { n: entry.pos }));
        if (st.mode === 'review') goTo(entry.pos); else renderOv();
      } else if (entry.type === 'note') {
        await api('/api/feedback', { id: entry.id, action: 'withdraw' });
        ctx.toast(t('selbst.toast.note_withdrawn'));
        await refreshSlide();
      } else if (entry.type === 'shape') {
        st.pending = null; field?.attach(null); drawMarks();
      }
    } catch (e) { ctx.toast(t('selbst.toast.undo_failed', { msg: e.message }), 6000); }
    drawBar(); drawStrip(); drawVerdict();
  }
  function undoLast() {
    const entry = st.undo[st.undo.length - 1];
    if (!entry) { ctx.toast(t('selbst.toast.nothing_to_undo')); return; }
    st.toast?.dismiss();
    undoEntry(entry);
  }

  // ------------------------------------------------------------------ Übersicht
  let ovCleanup = null;
  function renderOv() {
    ovCleanup?.();
    ovCleanup = renderOverview(overviewBox, {
      rid, review: st.review, toast: ctx.toast,
      onOpen: (pos) => { st.n = pos; setMode('review'); },
      onBack: () => setMode('review'),
      onChange: async () => { await loadReview().catch(() => null); drawBar(); drawStrip(); },
    });
  }
  function setMode(m) {
    st.mode = m;
    if (m === 'overview') {
      draw.setTool(null); st.tool = null;
      main.hidden = true; overviewBox.hidden = false;
      renderOv();
    } else {
      ovCleanup?.(); ovCleanup = null;
      overviewBox.hidden = true; main.hidden = false;
      window.dispatchEvent(new Event('resize'));   // das Panel misst die nun sichtbare Fläche neu
      showSlide();
    }
    root.classList.toggle('sr--overview', m === 'overview');
    syncUrl();
    drawBar();
  }
  async function copyOrder() {
    const r = st.review;
    await copyText(sessionOrder(r), ctx.toast);
  }
  function keyHelp() {
    const rows = [['J / →', t('selbst.keys.next')], ['K / ←', t('selbst.keys.prev')], ['N', t('selbst.keys.new_note')], ['1 / 2 / 3', t('selbst.keys.verdicts')],
      [t('selbst.keys.undo_key'), t('selbst.keys.undo')], ['V R C A P T', t('selbst.keys.tools')], [t('selbst.keys.hide_key'), t('selbst.keys.hide')],
      ['G', t('selbst.keys.others')], ['L', t('selbst.keys.layout')], ['O', t('selbst.bar.overview')], ['⌘↵ / ⌘⇧↵', t('selbst.keys.save')],
      ['Esc', t('selbst.keys.esc')]];
    const dlg = el('dialog.dialog.sr-help', { 'aria-label': t('selbst.keys.title') },
      el('div.dialog__body', el('h3', t('selbst.keys.title')), el('table.sr-help__t', rows.map(([k, v]) => el('tr', el('td', el('kbd', k)), el('td', v)))),
        el('p.sr-muted', t('selbst.keys.note'))));
    const close = el('button.btn', { type: 'button' }, t('common.action.close'));
    close.addEventListener('click', () => dlg.close());
    dlg.querySelector('.dialog__body').append(el('div.row.dialog__actions', close));
    dlg.addEventListener('close', () => dlg.remove());
    document.body.append(dlg);
    dlg.showModal?.();
  }

  // ------------------------------------------------------------------ Tasten
  const inField = (e) => e.target?.closest?.('input, textarea, select, [contenteditable]');
  const busy = () => !!document.querySelector('dialog[open], .ctx-menu');
  const map = {
    j: () => go(1), ArrowRight: () => go(1), k: () => go(-1), ArrowLeft: () => go(-1),
    n: () => { if (st.mode === 'review') field?.focus(); },
    1: () => setVerdict('ok'), 2: () => setVerdict('fix'), 3: () => setVerdict('cut'),
    'meta+z': () => undoLast(),
    g: () => { st.showOthers = !st.showOthers; drawMarks(); drawNotes(); ctx.toast(st.showOthers ? t('selbst.toast.others_shown') : t('selbst.toast.others_hidden'), 1800); },
    l: () => setLayout(panel?.mode === 'dock' ? 'side' : 'dock'),
    o: () => setMode(st.mode === 'overview' ? 'review' : 'overview'),
    h: () => { if (!st.hide) { st.hide = true; drawMarks(); } },
  };
  for (const x of TOOLS) map[x.key] = () => setTool(x.t);
  // in der Übersicht wirken nur O (zurück) und ⌘Z
  const ovKey = (e) => e.key.toLowerCase() === 'o' || (e.metaKey && e.key.toLowerCase() === 'z');
  const unbind = bindKeys(map, { except: (e) => busy() || (st.mode === 'overview' && !ovKey(e)) });
  const onKeyUp = (e) => { if (e.key.toLowerCase() === 'h' && st.hide) { st.hide = false; drawMarks(); } };
  const onCtrlZ = (e) => { if (e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === 'z' && !inField(e) && !busy()) { e.preventDefault(); undoLast(); } };
  window.addEventListener('keyup', onKeyUp);
  window.addEventListener('keydown', onCtrlZ);
  const onBlur = () => { if (st.hide) { st.hide = false; drawMarks(); } };
  window.addEventListener('blur', onBlur);
  cleanups.push(unbind, () => window.removeEventListener('keyup', onKeyUp), () => window.removeEventListener('keydown', onCtrlZ),
    () => window.removeEventListener('blur', onBlur), () => clearTimeout(posTimer), () => st.toast?.dismiss(), () => ovCleanup?.(),
    () => field?.destroy(), () => panel?.destroy());

  // Finger: waagrecht wischen blättert (die Bühne lässt pan-y dem Browser)
  let x0 = null;
  stage.addEventListener('touchstart', (e) => {
    // with a drawing tool chosen the finger draws – no page turn then
    x0 = e.touches.length === 1 && !stage.querySelector('.rk-frame--draw') ? e.touches[0].clientX : null;
  }, { passive: true });
  stage.addEventListener('touchend', (e) => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0; x0 = null;
    if (Math.abs(dx) > 60) go(dx < 0 ? 1 : -1);
  });

  // ------------------------------------------------------------------ Start
  bar.append(el('span.sr-muted', t('selbst.load.loading')));
  Promise.all([loadReview(), loadOwn()]).then(() => {
    if (!alive) return;
    if (st.review.mode !== 'self') {
      main.replaceChildren(el('div.sr-empty', el('p', tn('selbst.load.not_self', { link: el('a', { href: `#pruefungen?r=${rid}` }, t('selbst.load.to_review')) }))));
      return;
    }
    document.title = t('nav.title.page', { view: t('selbst.load.doc_view', { scope: st.review.scope_label ?? st.review.title }) });
    // the work area follows the visible height: with an on-screen keyboard (iPad) field and „Speichern“ stay above it
    const fitViewport = () => root.style.setProperty('--sr-vvh', `${Math.round(window.visualViewport?.height ?? window.innerHeight)}px`);
    window.visualViewport?.addEventListener('resize', fitViewport);
    window.addEventListener('resize', fitViewport);
    fitViewport();
    cleanups.push(() => { window.visualViewport?.removeEventListener('resize', fitViewport); window.removeEventListener('resize', fitViewport); root.style.removeProperty('--sr-vvh'); });
    panel = createPanel({ root: main, stage, verdict, notes, field: fieldWrap,
      strings: { resize: t('selbst.panel.resize'), handleDock: t('kit.panel.handle_dock'), handleSide: t('kit.panel.handle_side') }, layout: { strip: 0, bar: 0 } });
    if (st.review.status === 'closed') ctx.toast(t('selbst.load.closed'), 4000);
    if (st.mode === 'overview') setMode('overview'); else showSlide();
    syncUrl();
    ctx.setStatus?.('ok', t('common.conn.connected'));
  }).catch((e) => {
    if (!alive) return;
    bar.replaceChildren(el('a.btn.btn--ghost.btn--small', { href: '#folien' }, t('selbst.nav.back_slides')));
    main.replaceChildren(el('div.alert.alert--error', el('strong', t('selbst.load.not_loadable')), e.message));
  });

  return done;
}

