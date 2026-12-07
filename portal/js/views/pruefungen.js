/**
 * Bereich „Prüfungen“ des Fundus-Portals (0.3: Entscheidungs-Inbox). Reiter Entscheiden · Offen · Laufende Prüfungen ·
 * Erledigt: Entscheiden/Offen/Erledigt sind Liste + Detail (pruefungen-inbox.js), „Laufende Prüfungen“ zeigt die
 * Prüfungen (Personen per Link, Gemini) und Prüfschleifen als dichte Tabellen. Eine Prüfung im Detail: Personen (Links
 * kopieren, entziehen, einladen), Folien und das Feedback mit seinem Status.
 * Hash: #pruefungen?t=entscheiden|offen|laufend|erledigt, #pruefungen?r=<id> (eine Prüfung).
 * Daten: GET /api/reviews, GET /api/reviews/<id>, POST /api/reviews/<id> {action}, GET /api/feedback?review|status,
 * GET /api/exhibits (Titel von Projekten und Foliensätzen).
 * 0.3.6: Selbst-Reviews stehen unter „Laufende Prüfungen“ als „Selbst · 6/24“ mit „Fortsetzen“; ihr Detail ist die
 * Übersicht im Selbst-Review (#selbstreview?r=<id>&o=1).
 */
// i18n: done
import { el, pageHead, card, emptyNote, dataTable, badge, confirmDialog, segmented } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';
import { api, feedbackItem, REVIEW_STATUS, GEMINI, linkField, progressRow } from './review-ui.js';
import { openViewer } from './viewer.js';
import { mount, flatten, nameIndex } from './pruefungen-inbox.js';
import { continueHref, href as selfHref } from './selbstreview-start.js';

const fullPng = (u) => (u ? u.replace(/\.preview\.png(\?|$)/, '.png$1') : u);
/** Vorschaubild, das per Klick die Grossansicht öffnet (blättern über alle Bilder der Gruppe). */
const zoomImg = (list, k, w, h) => {
  const s = list[k];
  const img = el('img.rv-zoom', { src: s.preview, alt: '', loading: 'lazy', width: w, height: h, title: t('pruef.slide.zoom'), tabindex: '0', role: 'button' });
  const open = () => openViewer(list.map((x) => ({ png: fullPng(x.preview), preview: x.preview, title: x.title, sub: x.sub, href: x.href })), k);
  img.addEventListener('click', open);
  img.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  return img;
};

const arr = (v) => (Array.isArray(v) ? v : []);
const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false);
const SCOPE = { selection: t('pruef.scope.selection'), set: t('pruef.scope.set'), deck: t('pruef.scope.deck') };
const GEMINI_SHORT = { queued: t('pruef.state.queued'), running: t('pruef.state.running'), done: t('pruef.state.done'), failed: t('pruef.state.failed') };
const ts = (v) => (v ? fmt.date(String(v).replace(' ', 'T')) : '–');
const LOOP_STATE = { queued: [t('pruef.state.queued'), 'outline'], checking: [t('pruef.loop.checking'), 'info'], waiting: [t('pruef.loop.waiting'), 'warning'],
  done: [t('pruef.state.done'), 'success'], stopped: [t('pruef.loop.stopped'), 'outline'] };
const seq = (a) => (arr(a).length ? arr(a).join(' → ') : '–');

/** Prüfschleifen aus Sessions: Runde, Zustand und die Kennzahl, wie stark der Folienumfang je Runde schrumpft. */
function loopsCard(loops, names = null) {
  if (!arr(loops).length) return null;
  const cols = [
    { key: 'project', label: t('pruef.label.project'), render: (l) => `${names ? names.project(l.project) : l.project} · #${l.loop}` },
    { key: 'round', label: t('pruef.col.round'), num: true, render: (l) => `${l.round}/${l.max_rounds}` },
    { key: 'state', label: t('pruef.col.state'), render: (l) => {
      const [label, tone] = LOOP_STATE[l.state] ?? [l.state, 'outline'];
      return el('span', badge(l.state === 'checking' && l.running ? `${label} ${l.running.done ?? 0}/${l.running.total ?? '?'}` : label, tone),
        l.state === 'waiting' && l.open_errors ? el('span.small.muted', t('pruef.loop.errors_open', { n: fmt.int(l.open_errors), count: l.open_errors })) : null);
    } },
    { key: 'vol', label: t('pruef.col.slides_per_round'), render: (l) => seq(l.kpi?.volume_per_round) },
    { key: 'err', label: t('pruef.col.with_errors'), render: (l) => seq(l.kpi?.errors_per_round) },
    { key: 'kpi', label: t('pruef.col.convergence'), num: true, render: (l) => {
      const k = l.kpi ?? {};
      if (k.convergence_pct == null) return '–';
      return el('span', { class: k.shrinking ? 'rv-ok' : 'rv-err', title: t('pruef.loop.shrink_title', { list: arr(k.shrink_pct).map((x) => `${x} %`).join(', ') }) },
        `${fmt.num1(k.convergence_pct)} %`);
    } },
    { key: 'first', label: t('pruef.col.first_clean'), num: true, render: (l) => (l.kpi?.first_pass_clean_pct == null ? '–' : `${l.kpi.first_pass_clean_pct} %`) },
    { key: 'reason', label: t('pruef.col.result'), render: (l) => l.reason ?? (l.state === 'waiting' ? t('pruef.loop.waiting_session') : '–') },
  ];
  return el('section.ib-sec', el('div.ib-sec__head', el('h2', t('pruef.loops.title')),
    el('span.ib-note', t('pruef.loops.note'))),
  dataTable(cols, loops, { compact: true }));
}

const TABS = [{ value: 'entscheiden', label: t('pruef.tab.decide') }, { value: 'offen', label: t('pruef.tab.open') },   // i18n-ignore: data (tab values)
  { value: 'laufend', label: t('pruef.tab.running') }, { value: 'erledigt', label: t('pruef.tab.done') }];   // i18n-ignore: data (tab values)

export function render(root, ctx) {
  let alive = true;
  let timer = null;
  const hp = new URLSearchParams(location.hash.split('?')[1] ?? '');
  const rid = hp.get('r');
  let head;
  let body;
  // Inbox (ohne ?r=): Reiter, Daten, eingehängte Liste
  let tab = TABS.some((x) => x.value === hp.get('t')) ? hp.get('t') : null;
  const data = { decision: [], open: [], done: null, reviews: [], loops: [], names: nameIndex(null), counted: false };
  let inbox = null;
  let tabsBox = null;
  if (rid) {
    head = pageHead({ title: t('pruef.page.title'), accent: t('pruef.page.title'), lede: t('pruef.page.loading_review') });
    body = el('div.rv-page', { 'aria-live': 'polite' });
    root.append(head, body);
  } else {
    tabsBox = el('div.ib-tabs');
    head = el('header.ib-head', el('h1', t('pruef.page.title')), tabsBox, el('span.ib-keys', t('pruef.page.keys')));
    head.dataset.keys = t('pruef.page.keys');
    body = el('div.ib-body');
    root.append(head, body);
  }
  const fail = (e) => { if (alive) body.replaceChildren(el('div.alert.alert--error', el('strong', t('pruef.error.not_loadable')), e.message)); };
  const reopen = async (d, instruction) => {
    try { await api('/api/feedback', { id: d.id, action: 'reopen', instruction }); ctx.toast(t('pruef.toast.reopened')); }
    catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); return; }
    load(); ctx.refreshNav?.();
  };
  const slideGroups = (slides) => {
    const pics = arr(slides).filter((s) => s.preview).map((s) => ({ preview: s.preview, title: s.title || s.ref, sub: `${s.ref} · v${s.current_version}`,
      href: `#folien?p=${encodeURIComponent(s.ref.split('/')[0])}` }));
    return el('div.rv-groups', arr(slides).map((s) => el('section.rv-group',
    el('div.rv-group__head',
      s.preview ? zoomImg(pics, pics.findIndex((x) => x.preview === s.preview), 160, 90) : null,
      el('div', el('strong', s.title || s.ref), el('p.small.muted', t('pruef.slide.ref_current', { ref: s.ref, v: s.current_version })),
        el('a.small', { href: `#folien?p=${encodeURIComponent(s.ref.split('/')[0])}` }, t('pruef.slide.open_in_project')))),
    el('ul.rv-fbs', arr(s.items).map((d) => feedbackItem(d, { onReopen: reopen }))))));
  };


  const now = () => new Date().toISOString().slice(0, 19).replace('T', ' ');
  // laufend: offen, nicht abgeschlossen, Links nicht abgelaufen – oder Gemini prüft gerade
  const isRunning = (r) => ['queued', 'running'].includes(r.gemini)
    || (['draft', 'open'].includes(r.status) && !r.completed_at && !(r.expires_at && r.expires_at < now()));
  const loopActive = (l) => ['queued', 'checking', 'waiting'].includes(l.state);

  /** Zahlen der Reiter und Daten der Inbox (Entscheiden, Offen, Prüfungen) laden. */
  async function loadInbox() {
    const [dec, open, rv, ov] = await Promise.all([api('/api/feedback?status=decision'), api('/api/feedback?status=open'), api('/api/reviews'),
      data.counted ? Promise.resolve(null) : api('/api/exhibits').catch(() => null)]);
    if (ov) data.names = nameIndex(ov);
    data.decision = flatten(dec);
    data.open = flatten(open);
    data.reviews = arr(rv.reviews);
    data.loops = arr(rv.loops);
    data.counted = true;
  }
  function drawTabs() {
    const n = { entscheiden: data.decision.length, offen: data.open.length,
      laufend: data.reviews.filter(isRunning).length + data.loops.filter(loopActive).length };
    const seg = segmented(TABS.map((x) => ({ ...x, count: n[x.value] })), tab, (v) => showTab(v), t('pruef.tab.aria'));
    seg.el.classList.add('dk-tabs');
    tabsBox.replaceChildren(seg.el);
  }
  async function showTab(v) {
    tab = v;
    history.replaceState(null, '', `#pruefungen?t=${v}`);
    drawTabs();
    inbox?.destroy(); inbox = null;
    clearTimeout(timer);
    if (v === 'laufend') { overview(); return; }
    let items = v === 'entscheiden' ? data.decision : data.open;
    if (v === 'erledigt') {
      body.replaceChildren(el('p.ib-note', t('pruef.page.loading_done')));
      try { data.done = flatten(await api('/api/feedback?status=done&limit=3000')); } catch (e) { fail(e); return; }
      if (!alive || tab !== v) return;
      items = data.done;
    }
    inbox = mount(body, ctx, { tab: v, items, names: data.names, reviews: data.reviews, onChange: () => refreshInbox(true),
      setHint: (txt) => { const k = head.querySelector('.ib-keys'); if (k) k.textContent = txt || head.dataset.keys; } });
    ctx.setStatus('ok', t('common.conn.connected'));
    poll(false, false, 60000);
  }
  /** Neu laden (nach einer Entscheidung oder alle 60 s): Zahlen und die Liste des Reiters, ohne Eingaben zu verlieren. */
  async function refreshInbox(quiet = false) {
    try { await loadInbox(); } catch (e) { if (!quiet) fail(e); return; }
    if (!alive) return;
    drawTabs();
    if (tab === 'laufend') return;
    if (tab === 'erledigt') { try { data.done = flatten(await api('/api/feedback?status=done&limit=3000')); } catch { return; } }
    if (inbox && !inbox.editing()) inbox.update(tab === 'entscheiden' ? data.decision : tab === 'offen' ? data.open : data.done);
    poll(false, false, 60000);
  }
  async function startInbox() {
    try { await loadInbox(); } catch (e) { fail(e); return; }
    if (!alive) return;
    if (!tab) tab = data.decision.length ? 'entscheiden' : 'offen';   // i18n-ignore: data (tab value)
    showTab(tab);
  }

  /** Reiter „Laufende Prüfungen“: Prüfungen (laufend, abgeschlossen) und Prüfschleifen als dichte Tabellen. */
  function overview() {
    api('/api/reviews').then((d) => {
      if (!alive || tab !== 'laufend') return;
      const loops = arr(d.loops);
      const rs = arr(d.reviews);
      data.reviews = rs; data.loops = loops;
      const self = (r) => r.mode === 'self';
      const cols = [
        { key: 'title', label: t('pruef.col.review'), render: (r) => (self(r) ? el('a', { href: continueHref(r) }, t('pruef.run.self_review', { title: r.scope_label ?? r.title }))
          : el('a', { href: `#pruefungen?r=${r.id}` }, r.title)) },
        { key: 'project', label: t('pruef.label.project'), render: (r) => data.names.project(r.project) },
        { key: 'slides', label: t('pruef.label.slides'), num: true, render: (r) => `${fmt.int(r.slides)} · ${SCOPE[r.scope] ?? r.scope}` },
        { key: 'who', label: t('pruef.col.who'), render: (r) => self(r) ? t('pruef.run.self_progress', { done: fmt.int(r.self?.done ?? 0), total: fmt.int(r.slides) }) : (kids(r.people ? `${t('pruef.run.people', { n: fmt.int(r.people), count: r.people })}` : null,
          r.gemini ? `Gemini (${GEMINI_SHORT[r.gemini] ?? r.gemini}${r.gemini === 'running' && r.gemini_progress ? ` ${r.gemini_progress.done ?? 0}/${r.gemini_progress.total ?? r.slides}` : ''})` : null).join(' · ') || '–') },   // i18n-ignore: product name Gemini
        { key: 'progress', label: t('pruef.col.progress'), render: (r) => self(r) ? (r.status === 'open'
          ? el('span.rv-pmini', el('span.small', t('pruef.run.slide_of', { pos: r.self?.pos || 1, total: r.slides })), ' ', el('a.btn.btn--small', { href: continueHref(r) }, t('pruef.run.continue')))
          : el('a.small', { href: selfHref(r.id) + '&o=1' }, t('pruef.run.overview'))) : arr(r.progress).length
          ? el('div.rv-pmini', arr(r.progress).map((p) => el('span.small', { title: t('pruef.run.person_progress', { name: p.name, done: p.done, total: p.total }) },
            `${p.name.split(' ')[0]} ${p.percent} %`))) : '–' },
        { key: 'status', label: t('pruef.label.status'), render: (r) => {
          const [label, tone] = r.status === 'closed' && !r.people && r.gemini === 'done' ? [t('pruef.state.done'), 'success']
            : r.completed_at && r.status !== 'closed' ? REVIEW_STATUS.completed : REVIEW_STATUS[r.status] ?? [r.status, 'outline'];
          return badge(label, tone);
        } },
        { key: 'fb', label: t('pruef.label.feedback'), render: (r) => `${t('pruef.run.feedback', { open: fmt.int(r.feedback.open), suggestions: fmt.int(r.feedback.suggestions ?? 0), done: fmt.int(r.feedback.done) })}${r.feedback.decision ? t('pruef.run.feedback_decision', { n: r.feedback.decision, count: r.feedback.decision }) : ''}` },
        { key: 'created_at', label: t('pruef.col.created'), render: (r) => ts(r.created_at) },
      ];
      const newest = (a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? ''));
      const live = rs.filter(isRunning).sort(newest);
      const done = rs.filter((r) => !isRunning(r)).sort(newest);
      const table = (list) => dataTable(cols, list, { compact: true, onRow: (r) => { location.hash = self(r) ? (r.status === 'open' ? continueHref(r) : `${selfHref(r.id)}&o=1`) : `#pruefungen?r=${r.id}`; } });
      const sec = (title, sub, ...c) => el('section.ib-sec', el('div.ib-sec__head', el('h2', title), sub ? el('span.ib-note', sub) : null), ...c);
      body.replaceChildren(el('div.ib-run', ...kids(
        sec(t('pruef.tab.running'), live.length ? t('pruef.run.live_note') : null,
          live.length ? table(live) : emptyNote(rs.length ? t('pruef.run.none_running') : t('pruef.run.none_yet'))),
        loopsCard(loops, data.names),
        done.length ? sec(t('pruef.run.done_title'), t('pruef.run.done_note'), table(done)) : null)));
      drawTabs();
      ctx.setStatus('ok', t('common.conn.connected'));
      poll(rs.some((r) => ['queued', 'running'].includes(r.gemini)) || loops.some(loopActive), rs.some((r) => r.status !== 'closed' && r.people));
    }).catch(fail);
  }

  function detail() {
    Promise.all([api(`/api/reviews/${rid}`), api(`/api/feedback?review=${rid}&status=all`), api('/api/reviewers')]).then(([r, fb, rvs]) => {
      if (!alive) return;
      if (r.mode === 'self') { location.replace(`${selfHref(r.id)}&o=1`); return; }
      head.querySelector('h1').textContent = r.title;
      const [st, tone] = r.status === 'closed' && !arr(r.reviewers).length && r.gemini === 'done' ? [t('pruef.state.done'), 'success']
        : r.completed_at && r.status !== 'closed' ? REVIEW_STATUS.completed : REVIEW_STATUS[r.status] ?? [r.status, 'outline'];
      head.querySelector('.lede').replaceChildren(badge(st, tone), ' ', r.gemini ? badge(`${GEMINI[r.gemini] ?? r.gemini} · ${r.gemini_model ?? ''}`, 'accent') : '',
        `${t('pruef.detail.lede', { project: r.project, slides: t('common.count.slides', { n: fmt.int(r.slides), count: r.slides }), scope: SCOPE[r.scope] ?? r.scope, created: ts(r.created_at) })}${r.expires_at ? t('pruef.detail.links_valid', { date: ts(r.expires_at) }) : ''}`);
      document.title = t('pruef.detail.doc_title', { title: r.title });
      const people = arr(r.reviewers);
      const act = async (payload, msg) => {
        try { await api(`/api/reviews/${r.id}`, payload); ctx.toast(msg); load(); }
        catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); }
      };
      const who = el('input.input', { type: 'text', list: 'rv-known-d', placeholder: t('pruef.people.name_placeholder'), 'aria-label': t('pruef.people.invite_aria') });
      const invite = el('button.btn.btn--small', { type: 'button' }, t('pruef.people.invite'));
      invite.addEventListener('click', () => { const v = who.value.trim(); if (v) act({ action: 'invite', people: [v] }, t('pruef.toast.invited', { name: v })); });
      who.addEventListener('keydown', (e) => { if (e.key === 'Enter') invite.click(); });
      const closeBtn = el('button.btn', { type: 'button', disabled: r.status === 'closed' }, t('pruef.detail.close'));
      closeBtn.addEventListener('click', async () => {
        if (await confirmDialog({ title: t('pruef.confirm.close_title'), text: t('pruef.confirm.close_text'), confirmLabel: t('pruef.confirm.close_label') })) act({ action: 'close' }, t('pruef.toast.closed'));
      });
      const purgeBtn = el('button.btn.btn--ghost', { type: 'button', disabled: !r.published }, t('common.action.delete'));
      purgeBtn.addEventListener('click', async () => {
        if (await confirmDialog({ title: t('pruef.confirm.purge_title'), text: t('pruef.confirm.purge_text'), confirmLabel: t('common.action.delete') })) act({ action: 'purge' }, t('pruef.toast.purged'));
      });
      const items = arr(fb.slides);
      body.replaceChildren(...kids(
        el('p', el('a', { href: '#pruefungen?t=laufend' }, t('pruef.detail.back_all'))),
        r.gemini ? geminiCard(r) : null,
        card({ title: t('pruef.people.title'), accent: t('pruef.people.title'), tools: el('div.row', closeBtn, purgeBtn),
          sub: people.length ? (r.published ? t('pruef.people.sub_published') : t('pruef.people.sub_unpublished')) : t('pruef.people.sub_none') },
        people.length ? el('ul.rv-people', people.map((p) => {
          const rev = el('button.btn.btn--ghost.btn--small', { type: 'button', disabled: !p.link || r.status === 'closed' }, t('pruef.people.revoke'));
          rev.addEventListener('click', () => act({ action: 'revoke', person: p.label }, t('pruef.toast.revoked', { name: p.name })));
          return el('li.rv-people__row', el('div.rv-people__head', el('strong', p.name), el('span.small.muted', p.link ? t('pruef.people.invited_at', { date: ts(p.invited_at) }) : t('pruef.people.revoked_at', { date: ts(p.revoked_at) })),
            el('span.fg-tools__grow'), rev), p.link ? linkField(p.link, ctx.toast) : null);
        })) : null,
        r.status !== 'closed' ? el('div.row.rv-who', who, invite, el('datalist', { id: 'rv-known-d' }, arr(rvs.reviewers).map((x) => el('option', { value: x.label })))) : null),
        arr(r.progress).length ? card({ title: t('pruef.progress.title'), accent: t('pruef.progress.accent'),
          sub: t('pruef.progress.sub') },
        el('div.rv-progress-list', arr(r.progress).map((p) => progressRow(p)))) : null,
        card({ title: t('pruef.label.slides'), accent: t('pruef.label.slides') }, el('div.rv-thumbs', arr(r.slides_list).map((s, k, all) => el('figure.rv-thumb',
          s.preview ? zoomImg(all.filter((x) => x.preview).map((x) => ({ preview: x.preview, title: `${x.position}. ${x.title || x.slug}`, sub: `v${x.version}`,
            href: `#folien?p=${encodeURIComponent(r.project)}` })), all.filter((x) => x.preview).indexOf(s), 320, 180) : null,
          el('figcaption.small', `${s.position}. ${s.title || s.slug}`, el('br'), el('span.muted', s.current > s.version ? t('pruef.thumb.state_newer', { v: s.version, current: s.current, open: s.feedback.open }) : t('pruef.thumb.state', { v: s.version, open: s.feedback.open })),
            arr(s.reviewed_by).length ? el('span.rv-thumb__done', { title: t('pruef.thumb.reviewed_by', { names: s.reviewed_by.join(', ') }) }, `✓ ${s.reviewed_by.join(', ')}`) : null))))),
        card({ title: t('pruef.label.feedback'), accent: t('pruef.label.feedback'), sub: t('pruef.feedback.sub', { open: fmt.int(r.feedback.open), suggestions: fmt.int(r.feedback.suggestions ?? 0), decision: fmt.int(r.feedback.decision), done: fmt.int(r.feedback.done) }) },
          items.length ? slideGroups(items) : emptyNote(t('pruef.feedback.empty')))));
      ctx.setStatus('ok', t('common.conn.connected'));
      poll(['queued', 'running'].includes(r.gemini), r.status !== 'closed' && arr(r.reviewers).length > 0);
    }).catch(fail);
  }
  /** Stand und Befund der Gemini-Prüfung; lädt sich neu, solange sie läuft. */
  function geminiCard(r) {
    const p = r.gemini_progress ?? {};
    const rep = r.gemini_report ?? {};
    const running = ['queued', 'running'].includes(r.gemini);
    const total = p.total ?? r.slides;
    const rerun = el('button.btn', { type: 'button', disabled: running }, t('pruef.gemini.rerun'));
    rerun.addEventListener('click', async () => {
      rerun.disabled = true;
      try { await api(`/api/reviews/${r.id}`, { action: 'rerun' }); ctx.toast(t('pruef.toast.rerun')); load(); }
      catch (e) { ctx.toast(t('pruef.error.not_started', { msg: e.message }), 5000); rerun.disabled = false; }
    });
    const tok = p.tokens ? t('pruef.gemini.tokens', { n: fmt.int((p.tokens.prompt ?? 0) + (p.tokens.output ?? 0)) }) : null;
    const slides = arr(rep.slides);
    return card({ title: t('pruef.gemini.title'), accent: 'Gemini', tools: (p.error || r.gemini === 'failed') ? rerun : null,
      sub: kids(t('pruef.gemini.model', { model: r.gemini_model ?? '–' }), running ? t('pruef.gemini.running_progress', { done: fmt.int(p.done ?? 0), total: fmt.int(total) }) : t('pruef.gemini.done_progress', { done: fmt.int(p.done ?? 0), total: fmt.int(total) }),
        tok, rep.searches ? t('pruef.gemini.searches', { n: fmt.int(rep.searches) }) : null, p.finished_at ? t('pruef.gemini.finished_at', { date: ts(p.finished_at) }) : null).join(' · ') },
      ...kids(
        running ? el('div.rv-progress', { role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': total, 'aria-valuenow': p.done ?? 0 },
          el('span', { style: { width: `${Math.round(100 * (p.done ?? 0) / Math.max(1, total))}%` } })) : null,
        p.error ? el('p.small.rv-err', p.error) : null,
        rep.deck?.summary ? el('p', el('strong', r.scope === 'deck' ? t('pruef.gemini.storyline') : t('pruef.gemini.context')), rep.deck.summary) : null,
        rep.deck?.error ? el('p.small.rv-err', t('pruef.gemini.deck_error', { msg: rep.deck.error })) : null,
        slides.length ? el('ul.rv-gem', slides.map((s) => el('li',
          el('span.rv-gem__pos', String(s.position ?? '')),
          el('div', s.error ? el('span.rv-err', t('pruef.gemini.not_checked', { msg: s.error })) : s.summary ?? '',
            s.skipped ? el('span.small.muted', t('pruef.gemini.skipped', { reason: s.skipped })) : null,
            s.mode === 'followup' ? el('span.small', { class: s.clean ? 'small rv-ok' : 'small rv-err' },
              t('pruef.gemini.followup', { v: s.since_version, fixed: fmt.int(s.fixed ?? 0), not_fixed: fmt.int(s.not_fixed ?? 0), new_errors: fmt.int(s.new_errors ?? 0) })) : null,
            s.verified_before || s.known_numbers ? el('span.small.muted', t('pruef.gemini.carried', { verified: fmt.int(s.verified_before ?? 0), known: fmt.int(s.known_numbers ?? 0) })) : null,
            !s.error ? el('span.small.muted', `${t('pruef.gemini.checks', { comments: fmt.int(s.comments ?? 0), checks: fmt.int(s.checks ?? 0) })}${arr(s.unreachable_sources).length ? t('pruef.gemini.unreachable', { n: s.unreachable_sources.length, count: s.unreachable_sources.length }) : ''}`) : null,
            !s.error && s.numbers && s.mode !== 'followup' ? numbersLine(s) : null)))) : null));
  }

  /** Bilanz der Zahlen einer Folie: belegt, abgeleitet, falsch, nicht belegbar – und fehlende Quellen. */
  function numbersLine(s) {
    const n = s.numbers;
    const total = (n.sourced ?? 0) + (n.derived ?? 0) + (n.wrong ?? 0) + (n.unverified ?? 0);
    const bad = (n.wrong ?? 0) + (n.unverified ?? 0);
    return el('p.small.rv-nums', badge(bad ? t('pruef.numbers.bad', { n: bad, count: bad }) : t('pruef.numbers.all_ok'), bad ? 'danger' : 'success'),
      t('pruef.numbers.summary', { total: fmt.int(total), sourced: fmt.int(n.sourced ?? 0), derived: fmt.int(n.derived ?? 0), wrong: fmt.int(n.wrong ?? 0), unverified: fmt.int(n.unverified ?? 0) }),
      s.missing_sources ? t('pruef.numbers.missing_sources', { n: fmt.int(s.missing_sources), count: s.missing_sources }) : '',
      s.claims && (s.claims.doubt || s.claims.wrong) ? t('pruef.numbers.claims', { wrong: fmt.int(s.claims.wrong ?? 0), doubt: fmt.int(s.claims.doubt ?? 0) }) : '');
  }

  /** Solange Gemini prüft, alle 5 s neu laden. */
  // Gemini prüft: alle 5 s; offene Prüfung mit Personen: alle 30 s (Fortschritt und Beiträge kommen über den Sync)
  function poll(running, people = false, every = 0) {
    clearTimeout(timer);
    const ms = running ? 5000 : people ? 30000 : every;
    if (alive && ms) timer = setTimeout(() => refresh(ms), ms);
  }
  // Nicht neu zeichnen, solange jemand in ein Feld schreibt (sonst verliert das Feld den Fokus und der Text geht verloren)
  function editing() {
    const a = document.activeElement;
    if (a && body.contains(a) && a.matches('input, textarea, select')) return true;
    return [...body.querySelectorAll('input[type=text], textarea')].some((x) => x.value.trim());
  }
  function refresh(ms) {
    if (!alive) return;
    if (editing()) { clearTimeout(timer); timer = setTimeout(() => refresh(ms), ms); return; }
    load();
  }
  function load() {
    clearTimeout(timer);
    if (rid) detail(); else if (tab === 'laufend') overview(); else refreshInbox(true);
  }
  if (rid) detail(); else startInbox();
  return () => { alive = false; clearTimeout(timer); inbox?.destroy(); };
}
