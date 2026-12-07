/**
 * Startseite „Heute“ (#heute, 0.3): drei Fragen an einem Ort.
 * 1. Was wartet auf mich? Entscheidungen, die Sessions an Falk übergeben haben (Feedback mit Status 'decision').
 *    Übernehmen = Vorschlag der Session umsetzen lassen, Vorgabe = eigene Anweisung; beides öffnet den Punkt wieder für
 *    die nächste Session (POST /api/feedback {id, action: 'reopen', instruction}). Tasten J/K wählen, A übernimmt.
 * 2. Was haben die Agenten gemacht? Änderungsprotokoll der letzten 24 h je Akteur (GET /api/today).
 * 3. Was braucht Aufmerksamkeit? Folien in Decks seit Prüfung geändert, alte offene Prüfpunkte, fällige Ausgaben.
 * 0.3.6: Karte „Offenes Selbst-Review“ (GET /api/reviews: mode 'self', status 'open') mit „Fortsetzen“.
 * Neue Installationen sehen zuerst „Erste Schritte“ (setup.js), solange etwas fehlt.
 */
// i18n: done
import { el, emptyNote, badge } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn, has } from '../lib/i18n.js';
import { setupCard } from './setup.js';
import { vorname, fpMono } from './team-ui.js';
import { openSelfReviews, continueHref, describe } from './selbstreview-start.js';

const arr = (v) => (Array.isArray(v) ? v : []);
async function api(path, body) {
  const r = await fetch(path, body === undefined ? { cache: 'no-store' } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}
const hhmm = (ts) => (ts ? fmt.timeLocal(new Date(`${String(ts).replace(' ', 'T')}Z`), { hour: '2-digit', minute: '2-digit' }) : '');
/** „vor 3 Std.“ – Zeit mit oder ohne Zeitzonen-Angabe (Team-Ereignisse haben +00:00); unter einer Minute „gerade eben“. */
const agoTime = (ts) => fmt.agoShort(ts, { justNow: true });
const projectHref = (p) => `#folien?p=${encodeURIComponent(p)}`;

export function render(root, ctx) {
  let alive = true;
  let data = null;
  let sel = 0;
  let invitations = [];         // GET /api/team/invitations: {team, from, title, fingerprint, members, error?}
  const eventsByTeam = new Map();   // team id → events (letzte 24 Std.)
  const gidTitle = new Map();       // gid → Folientitel (aus der Galerie des Team-Projekts)
  const head = el('div.hd-head');
  const setup = el('div');
  const invBox = el('div.hd-invites');
  const selfBox = el('div.hd-self');
  const grid = el('div.hd-grid');
  const att = el('div');
  let selfOpen = [];
  root.append(head, setup, invBox, selfBox, grid, att);
  setupCard(setup, ctx);

  async function load() {
    try {
      data = await api('/api/today?hours=24');
    } catch (e) {
      data = null;
      grid.replaceChildren(el('div.alert.alert--error', t('heute.error.not_loadable', { msg: e.message })));
    }
    try { await loadTeam(); } catch { /* Team-Bereich bleibt leer */ }
    try { selfOpen = await openSelfReviews(); } catch { selfOpen = []; }
    if (!alive) return;
    if (!data) {
      invBox.replaceChildren(invitations.length ? [invitationsPanel()] : []);
      return;
    }
    draw();
  }

  /** Team-Einladungen und Team-Ereignisse der letzten 24 Std. – ungefähr einmal pro Anfrage. */
  async function loadTeam() {
    invitations = [];
    eventsByTeam.clear(); gidTitle.clear();
    try {
      const inv = await api('/api/team/invitations');
      invitations = arr(inv.invitations);
    } catch { invitations = []; }
    let teams = [];
    try { const st = await api('/api/team/status'); teams = arr(st.teams); } catch { teams = []; }
    for (const tm of teams) {
      try {
        const ev = await api(`/api/team/events?team=${encodeURIComponent(tm.id)}&limit=20`);
        eventsByTeam.set(String(tm.id), arr(ev.events));
      } catch { eventsByTeam.set(String(tm.id), []); }
      try {   // Titel der Folien über die Galerie des Team-Projekts – sonst bleibt „eine Folie“
        const g = await api(`/api/exhibits?project=${encodeURIComponent(tm.project ?? '')}`);
        for (const x of arr(g.exhibits)) if (x.team?.gid && x.title) gidTitle.set(x.team.gid, x.title);
      } catch { /* Galerie nicht verfügbar – Zeilen zeigen „eine Folie“ */ }
    }
  }

  function draw() {
    const h = data.headline;
    ctx.setStatus('ok', t('common.conn.connected_with', { what: t('heute.status.new_versions', { n: fmt.int(h.versions), count: h.versions }) }));
    head.replaceChildren(el('h1', t('heute.head.title')), el('div.hd-sum',
      tn('heute.head.since_yesterday', {
        versions: el('strong', t('heute.head.versions', { n: fmt.int(h.versions), count: h.versions })),
        projects: t('heute.head.projects', { n: fmt.int(h.projects), count: h.projects }),
      }),
      ' · ', el('strong', { class: h.decisions ? 'hd-red' : '' }, t('heute.head.decisions', { n: fmt.int(h.decisions), count: h.decisions })),
      h.reviews_running ? ` · ${t('heute.head.reviews_running', { n: fmt.int(h.reviews_running), count: h.reviews_running })}` : '',
      h.loops_waiting ? ` · ${t('heute.head.loops_waiting', { n: fmt.int(h.loops_waiting), count: h.loops_waiting })}` : ''));
    invBox.replaceChildren(invitations.length ? [invitationsPanel()] : []);
    selfBox.replaceChildren(...(selfOpen.length ? [selfPanel()] : []));
    grid.replaceChildren(decisionsPanel(), activityPanel());
    att.replaceChildren(attentionBar());
  }
  /** Offene Selbst-Reviews: wo Falk stehen geblieben ist, mit „Fortsetzen“. */
  function selfPanel() {
    return el('section.hd-panel.hd-selfrev', { 'data-tour': 'heute-selfrev' },
      el('div.hd-panel__head', el('h2', t('heute.self.open_title', { n: selfOpen.length, count: selfOpen.length })),
        el('span.hd-meta', t('heute.self.notes_visible'))),
      el('div.hd-selfrev__list', selfOpen.slice(0, 4).map((r) => {
        const d = describe(r);
        return el('div.hd-selfrev__row',
          el('div.hd-selfrev__main', el('strong', r.scope_label ?? r.title), el('div.hd-meta', `${r.project} · ${d.at} · ${d.sub}`)),
          el('a.btn.btn--small.btn--primary', { href: continueHref(r) }, t('heute.self.continue')));
      })));
  }
  function invitationsPanel() {
    return el('section.hd-panel.hd-panel--invites', { 'aria-label': t('heute.invite.aria') },
      el('div.hd-panel__head', el('h2', t('heute.invite.title')), el('span.hd-meta', t('heute.invite.count', { n: fmt.int(invitations.length), count: invitations.length }))),
      el('div.hd-inv-list', invitations.map(invitationRow)));
  }

  function invitationRow(r) {
    if (r.error) {
      return el('div.hd-inv.hd-inv--error',
        el('div.hd-inv__main', el('strong', r.title || r.team), el('span.hd-meta', r.from ? t('heute.invite.from', { from: r.from }) : '')),
        el('p.small.rv-err', r.error));
    }
    const accept = el('button.btn.btn--primary.btn--small', { type: 'button' }, t('heute.invite.accept'));
    const decline = el('button.btn.btn--small', { type: 'button' }, t('heute.invite.decline'));
    accept.addEventListener('click', async () => {
      const name = window.prompt(t('heute.prompt.project_name'), r.title || '');
      if (name === null) return;
      accept.disabled = true;
      try {
        await api('/api/team/accept', { team: r.team, project: name.trim() || (r.title || '') });
        ctx.toast(t('heute.invite.accepted', { title: r.title || r.team }));
        load();
      } catch (e) { ctx.toast(t('heute.invite.not_accepted', { msg: e.message }), 6000); accept.disabled = false; }
    });
    decline.addEventListener('click', async () => {
      decline.disabled = true;
      try {
        await api('/api/team/decline', { team: r.team });
        ctx.toast(t('heute.invite.declined'));
        load();
      } catch (e) { ctx.toast(t('heute.invite.not_declined', { msg: e.message }), 6000); decline.disabled = false; }
    });
    return el('div.hd-inv',
      el('div.hd-inv__main',
        el('div.hd-inv__title', el('strong', r.title || r.team), el('span.hd-meta', r.from ? t('heute.invite.from', { from: r.from }) : '')),
        el('div.hd-meta', arr(r.members).length ? t('heute.invite.members', { members: r.members.join(', ') }) : t('heute.invite.no_members')),
        el('div.hd-inv__fp', fpMono(r.fingerprint), el('span.small.muted', t('heute.invite.compare_fp', { name: vorname(r.from ?? '') })))),
      el('div.hd-inv__btns', decline, accept));
  }

  /* ---------- Team-Ereignisse: eine Zeile je Ereignis ---------- */
  function teamEventLines() {
    const now = Date.now();
    const lines = [];
    for (const [, events] of eventsByTeam) {
      for (const ev of events) {
        if (ev.kind === 'sync') continue;
        const at = new Date(String(ev.at).replace(' ', 'T') + (/[zZ+]/.test(String(ev.at)) ? '' : 'Z')).getTime();
        if (!Number.isFinite(at) || now - at > 24 * 3600 * 1000) continue;
        const line = teamEventLine(ev);
        if (line) lines.push({ at: ev.at, strong: line.strong, text: line.text });
      }
    }
    return lines.sort((a, b) => String(b.at).localeCompare(String(a.at))).slice(0, 10);
  }

  function teamEventLine(ev) {
    const d = ev.detail ?? {};
    const title = (gid) => (gid && gidTitle.get(gid) ? gidTitle.get(gid) : t('heute.event.a_slide'));
    const actor = vorname(ev.email ?? '');
    switch (ev.kind) {
      case 'checkin': return { strong: actor, text: t('heute.event.checkin', { title: title(ev.gid), version: d.version ?? '?' }) };
      case 'lock': return { strong: actor, text: t('heute.event.lock', { title: title(ev.gid) }) };
      case 'release': return { strong: actor, text: d.expired_lock_of
        ? t('heute.event.release_expired', { name: vorname(d.expired_lock_of) })
        : t('heute.event.release', { title: title(ev.gid) }) };
      case 'conflict': return { strong: actor, text: t('heute.event.conflict', { title: title(ev.gid) }) };
      case 'delete': return { strong: actor, text: t('heute.event.delete', { title: title(ev.gid) }) };
      case 'member':
        if (d.joined) return { strong: actor, text: t('heute.event.joined') };
        if (d.invited) return { strong: actor, text: t('heute.event.invited', { names: d.invited.map((e) => vorname(e)).join(', ') }) };
        if (d.removed) return { strong: actor, text: t('heute.event.removed', { name: vorname(d.removed) }) };
        return { strong: actor, text: t('heute.event.member') };
      case 'invite': return { strong: t('heute.event.team'), text: t('heute.event.invite', { name: vorname(ev.email ?? '') }) };
      default: return null;
    }
  }

  function decisionsPanel() {
    const ds = arr(data.decisions);
    const list = el('div.hd-list', { role: 'listbox', 'aria-label': t('heute.decisions.aria'), tabindex: '0' });
    ds.forEach((d, i) => list.append(decisionRow(d, i)));
    if (!ds.length) list.append(emptyNote(t('heute.decisions.empty')));
    return el('section.hd-panel',
      el('div.hd-panel__head', el('h2', t('heute.decisions.title')), el('span.hd-meta', ds.length ? t('heute.decisions.keys', { n: ds.length }) : ''),
        el('a.hd-more', { href: '#pruefungen' }, t('heute.decisions.all_reviews'))), list);
  }

  function decisionRow(d, i) {
    const proposal = d.resolution || '';
    const take = el('button.btn.btn--primary.btn--small', { type: 'button', disabled: !proposal, title: proposal ? t('heute.decisions.proposal_title', { proposal }) : t('heute.decisions.no_proposal') }, t('heute.decisions.accept'));
    const own = el('button.btn.btn--small', { type: 'button' }, t('heute.decisions.instruction'));
    take.addEventListener('click', () => answer(d, `Wie vorgeschlagen umsetzen: ${proposal}`));   // i18n-ignore: session prompt
    own.addEventListener('click', () => ownInstruction(d));
    const row = el('div.hd-dec', { role: 'option', 'aria-selected': String(i === sel), data: { i: String(i) } },
      d.preview ? el('img.hd-thumb', { src: d.preview, alt: '', loading: 'lazy' }) : el('div.hd-thumb'),
      el('div.hd-dec__main',
        el('div.hd-dec__title', d.title || d.ref),
        el('div.hd-meta', el('a', { href: projectHref(d.project) }, d.ref.split('/').slice(0, 2).join(' › ')), ` · v${d.version} · ${d.author ?? ''} · ${fmt.agoShort(d.created_at)}`),
        el('div.hd-dec__ask', { title: d.text }, d.text),
        proposal ? el('div.hd-dec__prop', { title: proposal }, el('span.hd-tag', t('heute.decisions.proposal')), proposal) : null),
      el('div.hd-dec__btns', take, own));
    row.addEventListener('click', (e) => { if (!e.target.closest('button, a')) { sel = i; markSel(); } });
    return row;
  }
  function markSel() {
    grid.querySelectorAll('.hd-dec').forEach((r) => r.setAttribute('aria-selected', String(Number(r.dataset.i) === sel)));
    grid.querySelector(`.hd-dec[data-i="${sel}"]`)?.scrollIntoView({ block: 'nearest' });
  }
  async function answer(d, instruction) {
    try {
      await api('/api/feedback', { id: d.id, action: 'reopen', instruction });
      ctx.toast(t('heute.decisions.passed_on'));
      ctx.refreshNav?.(); load();
    } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 6000); }
  }
  function ownInstruction(d) {
    const txt = window.prompt(t('heute.prompt.instruction', { title: d.title || d.ref }), '');
    if (txt && txt.trim()) answer(d, txt.trim());
  }

  function activityPanel() {
    const acts = arr(data.activity).filter((g) => g.group !== 'background');
    const bg = arr(data.activity).filter((g) => g.group === 'background');
    const rows = acts.map((g) => el('div.hd-act',
      el('div.hd-act__head', el('strong', g.actor), el('span.hd-meta', g.first === g.last ? hhmm(g.first) : `${hhmm(g.first)}–${hhmm(g.last)}`)),
      el('div.hd-meta', g.summary.slice(0, 4).map((x) => (has(`heute.kind.${x.kind}`) ? t(`heute.kind.${x.kind}`, { n: fmt.int(x.n), count: x.n }) : `${fmt.int(x.n)} ${x.label}`)).join(' · '),
        g.projects.length ? el('span', ' · ', ...g.projects.map((p, i) => [i ? ', ' : '', el('a', { href: projectHref(p) }, p)])) : ''),
      g.thumbs.length ? el('div.hd-act__thumbs', g.thumbs.filter((th) => th.preview).map((th) => el('img', { src: th.preview, alt: th.title || '', title: th.title || '', loading: 'lazy' }))) : null));
    for (const l of teamEventLines()) rows.push(el('div.hd-act.hd-act--team',
      el('div.hd-act__head', el('strong', l.strong), el('span.hd-meta', agoTime(l.at))),
      el('div.hd-meta', l.text)));
    if (bg.length) rows.push(el('div.hd-act.hd-act--bg', el('span.hd-meta', t('heute.activity.background', { list: bg.map((g) => t('heute.activity.changes', { n: fmt.int(g.changes), count: g.changes })).join(' · ') }))));
    return el('section.hd-panel',
      el('div.hd-panel__head', el('h2', t('heute.activity.title')), el('span.hd-meta', t('heute.activity.last_24h'))),
      rows.length ? el('div.hd-acts', rows) : emptyNote(t('heute.activity.empty')));
  }

  function attentionBar() {
    const a = data.attention ?? {};
    const item = (n, label, href, tone) => (n ? el('a.hd-att__item', { href }, el('strong', { class: tone ? `hd-${tone}` : '' }, fmt.int(n)), ` ${label}`) : null);
    const items = [
      item(a.changed_in_decks, t('heute.attention.changed_in_decks'), '#suche', 'orange'),
      item(a.stale_feedback, t('heute.attention.stale_feedback', { days: a.stale_days }), '#pruefungen?t=offen', 'orange'),
      item(a.series_due, t('heute.attention.series_due'), '#belege?due=1'),
      item(a.datasets_due, t('heute.attention.datasets_due'), '#daten?due=1'),
    ].filter(Boolean);
    return el('section.hd-att', el('h2', t('heute.attention.title')), items.length ? items : el('span.hd-meta', t('heute.attention.all_fine')));
  }

  const onKey = (e) => {
    if (!data || e.target.closest('input, textarea, select, [contenteditable]') || e.metaKey || e.ctrlKey || e.altKey) return;
    const ds = arr(data.decisions);
    if (!ds.length) return;
    if (e.key === 'j' || e.key === 'ArrowDown') { sel = Math.min(ds.length - 1, sel + 1); markSel(); e.preventDefault(); }
    else if (e.key === 'k' || e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); markSel(); e.preventDefault(); }
    else if (e.key === 'a' && ds[sel]?.resolution) { answer(ds[sel], `Wie vorgeschlagen umsetzen: ${ds[sel].resolution}`); }   // i18n-ignore: session prompt
    else if (e.key === 'e') { e.preventDefault(); ownInstruction(ds[sel]); }
  };
  document.addEventListener('keydown', onKey);
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 120000);
  return () => { alive = false; clearInterval(timer); document.removeEventListener('keydown', onKey); };
}
