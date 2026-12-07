/**
 * Befehlspalette ⌘K (0.3): ein Dialog (640 px) für alles, was man im Portal sucht.
 * Gruppen: Aktionen (0.3.6: „Selbst-Review fortsetzen: ‹Umfang›“ für offene Selbst-Reviews, „Selbst-Review: ‹Foliensatz›“ zum
 * Starten), Projekte & Foliensätze (aus GET /api/exhibits, im Browser gefiltert), Folien (GET /api/slide-search),
 * Belege (GET /api/evidence), Datensätze (GET /api/datasets?q=). Präfixe: „p:“ nur Projekte, „f:“ nur Folien, „b:“ nur
 * Belege, „d:“ nur Datensätze; „#123“ öffnet Folie 123, „dataset:21“ den Datensatz, „observation:12“ (quote:, fact: …)
 * den Beleg. ↑/↓ wählen, Enter öffnet, Esc schliesst; „Alle Treffer ›“ öffnet die volle Ansicht mit der Suche.
 * Hilfe (0.3.6): „Was ist neu?“ öffnet die Tour der laufenden Version (lib/whatsnew.js).
 * Bindung: ⌘K immer, Strg+K ausserhalb von Eingabefeldern. window.fundusPalette() öffnet sie (Suchfeld der Seitenleiste).
 * Sprache (0.3.8): Texte aus palette.*; „Sprache: English“ (je weitere angebotene Sprache ein Eintrag, dazu Auto) erscheint
 * in der Gruppe Hilfe, sobald die Eingabe passt („sprache“, „language“, der Name der Sprache).
 */
// i18n: done
import { el } from './dom.js';
import { t, tn, locale, lang, offered, langPref, setLang } from './i18n.js';
import { openViewer } from '../views/viewer.js';
import { openSelfReviews, continueHref, describe, startSelfReview } from '../views/selbstreview-start.js';
import { openWhatsNew } from './whatsnew.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const N = 5;
const KIND = Object.fromEntries(['observation', 'fact', 'quote', 'study', 'practice', 'forecast'].map((k) => [k, t(`common.kind.${k}`)]));
const PREFIX = { p: 'projects', f: 'slides', b: 'evidence', d: 'datasets' };
const GROUPS = [
  { id: 'actions', title: t('palette.group.actions') },
  { id: 'projects', title: t('palette.group.projects') },
  { id: 'slides', title: t('palette.group.slides'), all: (q) => `#suche?q=${encodeURIComponent(q)}` },
  { id: 'evidence', title: t('palette.group.evidence'), all: (q) => `#belege?q=${encodeURIComponent(q)}` },
  { id: 'datasets', title: t('palette.group.datasets'), all: (q) => `#daten?q=${encodeURIComponent(q)}` },
  { id: 'help', title: t('palette.group.help') },
];
const nf = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
const selfReviewError = (e) => window.alert?.(t('palette.error.self_review', { msg: e.message }));

let overview = null;      // {at, data} – Projekte und Foliensätze
let selfOpen = null;      // {at, data} – offene Selbst-Reviews (GET /api/reviews)
async function openReviews() {
  if (selfOpen && Date.now() - selfOpen.at < 30000) return selfOpen.data;
  const data = await openSelfReviews().catch(() => []);
  selfOpen = { at: Date.now(), data };
  return data;
}
/** Aktionen: offene Selbst-Reviews fortsetzen (immer, passend zur Eingabe gefiltert) und Foliensätze per Selbst-Review starten. */
export function matchActions(open, data, q) {
  const words = String(q ?? '').toLowerCase().split(/\s+/).filter(Boolean);
  const hit = (s) => words.every((w) => s.toLowerCase().includes(w) || 'selbst-review'.includes(w));
  const names = new Map(arr(data?.projects).map((p) => [p.project, p.title || p.project]));
  const out = [];
  for (const r of arr(open)) {
    const label = t('palette.action.continue', { scope: r.scope_label ?? r.title });
    if (!hit(`${label} ${names.get(r.project) ?? r.project}`)) continue;
    const d = describe(r);
    out.push({ tag: t('palette.tag.action'), title: label, meta: `${names.get(r.project) ?? r.project} · ${d.at} · ${d.sub}`, href: continueHref(r) });
  }
  if (words.length) {
    for (const p of arr(data?.projects)) {
      for (const s of arr(p.sets)) {
        const label = t('palette.action.start', { set: s.title || s.slug });
        if (!hit(`${label} ${p.title || p.project}`) || out.some((o) => o.title.endsWith(`: ${s.title || s.slug}`))) continue;
        out.push({ tag: t('palette.tag.action'), title: label, meta: t('palette.action.start_meta', { project: p.title || p.project, n: s.exhibits ?? 0 }),
          action: () => startSelfReview({ project: p.project, set: s.id }).catch(selfReviewError) });
      }
    }
  }
  return out;
}
/** Hilfe (0.3.6): „Was ist neu?“ öffnet die Tour der laufenden Version wieder – bei leerer Eingabe und passenden Wörtern. */
export function matchHelp(q) {
  const words = String(q ?? '').toLowerCase().split(/\s+/).filter(Boolean);
  const keys = 'was ist neu? neuerungen tour hilfe what\'s new whats new update version';   // i18n-ignore: search words (all languages)
  if (!words.every((w) => keys.includes(w))) return [];
  return [{ tag: t('palette.tag.help'), title: t('palette.help.whats_new'), meta: t('palette.help.whats_new_meta'),
    action: () => openWhatsNew().then((ok) => { if (!ok) window.alert?.(t('palette.help.no_tour')); }) }];
}
/** Sprache (0.3.8): „Sprache: English“ je weitere angebotene Sprache (und Auto, wenn eine feste Sprache gewählt ist) –
 * nur bei passender Eingabe („sprache“, „language“, „lang“, Name oder Kürzel der Sprache), damit die leere Palette bleibt. */
export function matchLang(q, { langs = offered(), active = lang, pref = langPref() } = {}) {
  const words = String(q ?? '').toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const base = 'sprache language langue lingua idioma lang';   // i18n-ignore: search words (all languages)
  const hit = (extra) => words.every((w) => `${base} ${extra}`.toLowerCase().includes(w));
  const out = langs.filter((l) => l.id !== active && hit(`${l.label} ${l.id} ${l.short ?? ''}`))
    .map((l) => ({ tag: t('palette.tag.help'), title: t('palette.lang.switch', { lang: l.label }), meta: t('palette.lang.meta'), action: () => setLang(l.id) }));
  if (pref !== 'auto' && hit('auto browser')) out.push({ tag: t('palette.tag.help'), title: t('palette.lang.auto'), meta: t('palette.lang.meta'), action: () => setLang('auto') });
  return out;
}
async function projects() {
  if (overview && Date.now() - overview.at < 60000) return overview.data;
  const r = await fetch('/api/exhibits', { cache: 'no-store' });
  const data = r.ok ? await r.json() : { projects: [] };
  overview = { at: Date.now(), data };
  return data;
}
async function getJSON(url, signal) {
  const r = await fetch(url, { cache: 'no-store', signal });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

/** Eingabe zerlegen: {only, q, jump} – jump: direkter Sprung (#123, dataset:21, quote:7). */
export function parse(raw) {
  const text = String(raw ?? '').trim();
  const m = text.match(/^([pfbd]):\s*(.*)$/i);
  const only = m ? PREFIX[m[1].toLowerCase()] : null;
  const q = (m ? m[2] : text).trim();
  let jump = null;
  const slide = q.match(/^#(\d+)$/);
  const ref = q.match(/^(dataset|observation|fact|quote|study|practice|forecast):(\d+)$/i);
  if (slide) jump = { kind: 'slide', id: Number(slide[1]) };
  else if (ref) jump = { kind: ref[1].toLowerCase(), id: Number(ref[2]) };
  return { only, q, jump };
}

function matchProjects(data, q) {
  const ql = q.toLowerCase();
  const out = [];
  for (const p of arr(data.projects)) {
    const name = p.title || p.project;
    if (!ql || `${name} ${p.project}`.toLowerCase().includes(ql)) {
      const n = p.exhibits ?? 0;
      out.push({ title: name, meta: arr(p.sets).length > 1 ? t('palette.project.meta_sets', { n, sets: arr(p.sets).length }) : t('palette.project.meta', { n }), tag: t('palette.tag.project'),
        href: `#folien?p=${encodeURIComponent(p.project)}` });
    }
    for (const s of arr(p.sets)) {
      if (ql && arr(p.sets).length > 1 && `${s.title} ${s.slug}`.toLowerCase().includes(ql)) {
        out.push({ title: s.title || s.slug, meta: t('palette.set.meta', { project: name, n: s.exhibits ?? 0 }), tag: t('palette.tag.set'),
          href: `#folien?p=${encodeURIComponent(p.project)}&set=${s.id}` });
      }
    }
  }
  // Treffer am Wortanfang zuerst
  return out.sort((a, b) => Number(!a.title.toLowerCase().startsWith(t)) - Number(!b.title.toLowerCase().startsWith(t)));
}

let dlg = null;
export function open(initial = '') {
  if (dlg?.open) { dlg.querySelector('input')?.select(); return; }
  dlg?.remove();
  const input = el('input.pal__input', { type: 'search', placeholder: t('palette.input.placeholder'), 'aria-label': t('common.action.search'), autocomplete: 'off',
    spellcheck: 'false', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'pal-list' });
  const list = el('div.pal__list#pal-list', { role: 'listbox', 'aria-label': t('palette.list.label') });
  const foot = el('div.pal__foot', el('span', tn('palette.foot.keys', { up: el('kbd', '↑'), down: el('kbd', '↓'), enter: el('kbd', '↵'), esc: el('kbd', 'Esc') })),
    el('span.pal__grow'), el('span', t('palette.foot.prefixes')));
  dlg = el('dialog.pal', { 'aria-label': t('palette.dialog.label') }, el('div.pal__head', el('span.pal__icon', { 'aria-hidden': 'true' }, '⌕'), input), list, foot);
  document.body.append(dlg);
  const state = { items: [], sel: 0, groups: {}, q: '', ctrl: null, seq: 0 };

  function draw() {
    const nodes = [];
    state.items = [];
    const { only, q } = parse(input.value);
    for (const g of GROUPS) {
      if (only && only !== g.id) continue;
      const res = state.groups[g.id];
      if (!res) continue;
      const items = arr(res.items);
      if (!items.length && !res.loading && !res.error) continue;
      const head = el('div.pal__ghead', el('span', g.title), res.loading ? el('span.pal__muted', t('palette.group.loading')) : null,
        res.error ? el('span.pal__muted', ` · ${res.error}`) : null,
        (typeof res.total === 'string' || res.total > items.length) ? el('span.pal__muted', ` · ${res.total}`) : null, el('span.pal__grow'));
      if (g.all && q) {
        const all = el('a.pal__all', { href: g.all(q) }, t('palette.group.all'));
        all.addEventListener('click', () => close());
        head.append(all);
      }
      nodes.push(head);
      for (const it of items) {
        const i = state.items.length;
        state.items.push(it);
        const row = el('div.pal__item', { role: 'option', id: `pal-o${i}`, 'aria-selected': String(i === state.sel), data: { i: String(i) } },
          it.thumb !== undefined ? (it.thumb ? el('img.pal__thumb', { src: it.thumb, alt: '', loading: 'lazy' }) : el('span.pal__thumb')) : el('span.pal__tag', it.tag ?? ''),
          el('span.pal__main', el('span.pal__title', it.title), it.meta ? el('span.pal__meta', it.meta) : null),
          it.right ? el('span.pal__right', it.right) : null);
        row.addEventListener('mousemove', () => { if (state.sel !== i) { state.sel = i; mark(); } });
        row.addEventListener('click', () => activate(it));
        nodes.push(row);
      }
    }
    if (!nodes.length) nodes.push(el('div.pal__empty', input.value.trim() ? t('palette.empty.none') : t('palette.empty.hint')));
    list.replaceChildren(...nodes);
    state.sel = Math.min(state.sel, Math.max(0, state.items.length - 1));
    mark();
  }
  function mark() {
    list.querySelectorAll('.pal__item').forEach((r) => r.setAttribute('aria-selected', String(Number(r.dataset.i) === state.sel)));
    const cur = list.querySelector(`.pal__item[data-i="${state.sel}"]`);
    cur?.scrollIntoView({ block: 'nearest' });
    input.setAttribute('aria-activedescendant', cur ? cur.id : '');
  }
  function close() { if (dlg?.open) dlg.close(); }
  function activate(it) {
    if (!it) return;
    close();
    if (it.action) it.action();
    else if (it.href) location.hash = it.href.replace(/^#/, '');
  }

  async function run() {
    const seq = ++state.seq;
    state.ctrl?.abort();
    const ctrl = new AbortController();
    state.ctrl = ctrl;
    const { only, q, jump } = parse(input.value);
    state.groups = {};
    state.sel = 0;
    if (jump) {
      state.groups.projects = { items: [jumpItem(jump)] };
      draw();
      return;
    }
    const want = (g) => !only || only === g;
    const set = (g, v) => { if (seq === state.seq) { state.groups[g] = v; draw(); } };
    if (want('projects')) projects().then((d) => set('projects', { items: matchProjects(d, q).slice(0, only ? 20 : N) })).catch(() => {});
    if (!only || only === 'projects') {
      Promise.all([openReviews(), projects()]).then(([open, d]) => set('actions', { items: matchActions(open, d, q).slice(0, N) })).catch(() => {});
    }
    if (!only) state.groups.help = { items: [...matchHelp(q), ...matchLang(q)] };
    if (q.length < 2) { draw(); return; }
    const lim = only ? 20 : N;
    for (const g of ['slides', 'evidence', 'datasets']) if (want(g)) state.groups[g] = { loading: true, items: [] };
    draw();
    if (want('slides')) {
      getJSON(`/api/slide-search?q=${encodeURIComponent(q)}&aspects=0&limit=${lim}`, ctrl.signal).then((r) => {
        const slides = arr(r.slides);
        set('slides', { total: r.count, items: slides.map((s, i) => ({ title: s.title || s.ref, meta: `${s.project}${s.set_title ? ` · ${s.set_title}` : ''}${s.year ? ` · ${s.year}` : ''}`,
          thumb: s.preview_url ?? null, right: s.label ?? null,
          action: () => openViewer(slides.map((x) => ({ png: x.png_url ?? x.preview_url, preview: x.preview_url, title: x.title, sub: x.ref, href: `#folien?p=${encodeURIComponent(x.project)}`,
            selfReview: x.id && x.project ? () => startSelfReview({ project: x.project, slides: [x.id], at: x.id }).catch(selfReviewError) : null })), i) })) });
      }).catch((e) => { if (e.name !== 'AbortError') set('slides', { error: t('palette.error.unreachable'), items: [] }); });
    }
    if (want('evidence')) {
      getJSON(`/api/evidence?q=${encodeURIComponent(q)}&limit=${lim}&facets=0`, ctrl.signal).then((r) => {
        set('evidence', { total: r.capped ? `${r.total}+` : r.total, items: arr(r.items).map((it) => ({ tag: KIND[it.kind] ?? it.kind, title: it.label,
          meta: [it.source?.publisher ?? it.source?.title, it.period, it.geo].filter(Boolean).join(' · '),
          right: it.value != null ? `${nf.format(it.value)}${it.unit ? ` ${it.unit}` : ''}` : null,
          href: `#belege?q=${encodeURIComponent(q)}&sel=${it.ref}` })) });
      }).catch((e) => { if (e.name !== 'AbortError') set('evidence', { error: t('palette.error.unreachable'), items: [] }); });
    }
    if (want('datasets')) {
      getJSON(`/api/datasets?q=${encodeURIComponent(q)}&limit=${lim}`, ctrl.signal).then((r) => {
        set('datasets', { total: r.total, items: arr(r.datasets).map((d) => ({ tag: t('palette.tag.data'), title: d.title,
          meta: [d.ref, d.publisher, d.period].filter(Boolean).join(' · '), href: `#daten?i=${d.id}&q=${encodeURIComponent(q)}` })) });
      }).catch((e) => { if (e.name !== 'AbortError') set('datasets', { error: t('palette.error.unreachable'), items: [] }); });
    }
  }
  function jumpItem(j) {
    if (j.kind === 'slide') {
      return { tag: t('palette.tag.slide'), title: t('palette.jump.slide', { id: j.id }), action: async () => {
        try {
          const s = await getJSON(`/api/exhibits/${j.id}`);
          openViewer([{ png: s.urls?.png ?? s.urls?.preview, preview: s.urls?.preview, title: s.title, sub: `#${s.id} · ${s.project}/${s.slug}`,
            href: `#folien?p=${encodeURIComponent(s.project)}`, selfReview: () => startSelfReview({ project: s.project, slides: [s.id], at: s.id }).catch(selfReviewError) }]);
        } catch (e) { window.alert?.(t('palette.jump.slide_error', { id: j.id, msg: e.message })); }
      } };
    }
    if (j.kind === 'dataset') return { tag: t('palette.tag.data'), title: t('palette.jump.ref', { ref: `dataset:${j.id}` }), href: `#daten?d=${j.id}` };
    return { tag: KIND[j.kind] ?? j.kind, title: t('palette.jump.ref', { ref: `${j.kind}:${j.id}` }), href: `#belege?sel=${j.kind}:${j.id}` };
  }

  let timer = null;
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(run, 220); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); state.sel = Math.min(state.items.length - 1, state.sel + 1); mark(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); state.sel = Math.max(0, state.sel - 1); mark(); }
    else if (e.key === 'Enter') { e.preventDefault(); clearTimeout(timer); activate(state.items[state.sel]); }
  });
  dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
  const me = dlg;
  me.addEventListener('close', () => { state.ctrl?.abort(); clearTimeout(timer); setTimeout(() => me.remove(), 0); });
  input.value = initial;
  dlg.showModal();
  input.focus();
  run();
}

window.fundusPalette = open;
document.addEventListener('keydown', (e) => {
  if (e.key?.toLowerCase() !== 'k' || e.altKey || e.shiftKey || !(e.metaKey || e.ctrlKey)) return;
  if (e.ctrlKey && !e.metaKey && e.target.closest?.('input, textarea, select, [contenteditable]')) return;   // Strg+K im Feld bleibt dem Feld
  e.preventDefault();
  open();
});
