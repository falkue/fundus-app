/**
 * Austausch zwischen Fundus-Installationen (fundus/package.py):
 * - „Erhaltene Foliensätze“ (#erhalten): Pakete anderer Personen. Liste (Absender, Titel, Datum, Folien, Status); ein
 *   Paket öffnen zeigt das Original so, wie es ankam – nur lesen, in der Grossansicht mit Prüfvermerk, Quellen, Daten
 *   und Skript. „Annehmen …“: Zielprojekt (bestehend oder neu), alle oder einzelne Folien, Fragen „neue Version?“.
 *   Danach: Link auf die eigene Kopie und der Hinweis „seit Erhalt geändert“.
 * - „Gesendet“ (#gesendet): verschickte oder für den Versand exportierte Pakete.
 * Daten: GET /api/received, /api/received/<id>; POST /api/received/<id> {action: accept | reject | install_skill};
 * GET /api/sent; Projekte für die Auswahl aus GET /api/exhibits.
 * Sprache (0.3.8): Texte aus cloud.*; Prüfstand-Wörter aus common.stage.*; Fallbezeichnungen (plan.label) kommen vom Server.
 */
// i18n: done
import { el, pageHead, emptyNote, badge, confirmDialog, headline } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn, collator } from '../lib/i18n.js';
import { openViewer } from './viewer.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const when = (s) => (s ? fmt.dateTime(String(s).replace(' ', 'T') + (/[zZ+]/.test(s) ? '' : 'Z')) : '–');
const STATUS = { new: [t('cloud.status.new'), 'accent'], accepted: [t('cloud.status.accepted'), 'success'], partly: [t('cloud.status.partly'), 'warning'], rejected: [t('cloud.status.rejected'), 'outline'] };
const CASE_TONE = { new: 'accent', same: 'outline', older: 'outline', update: 'warning', conflict: 'danger', locked: 'danger' };
const ACTION = { accept: t('cloud.action.accept'), new_version: t('cloud.action.new_version'), variant: t('cloud.action.variant'), skip: t('cloud.action.skip') };
const STAGE_WORD = { confirmed: t('common.stage.confirmed'), checked: t('common.stage.checked'), incorporated: t('common.stage.incorporated'), open: t('common.stage.open'), changed: t('common.stage.changed'),
  unchecked: t('common.stage.unchecked'), no_sources: t('common.stage.no_sources'), not_needed: t('common.stage.not_needed') };
const ROLE = { project: t('cloud.role.project'), extern: t('cloud.role.extern'), skill: t('cloud.role.skill'), data: t('cloud.role.data') };

async function api(url, body) {
  const r = await fetch(url, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) throw new Error(d.error ?? `HTTP ${r.status}`);
  return d;
}

function statusBadge(s) { const [label, tone] = STATUS[s] ?? [s, 'outline']; return badge(label, tone); }
function stageText(n) {
  if (!n?.stage) return null;
  const lvl = n.level >= 2;
  const word = STAGE_WORD[n.stage] ?? n.stage;
  return lvl ? t('cloud.stage.at_origin', { stage: word, origin: n.origin }) : word;
}

// ---------------------------------------------------------------- Erhaltene Foliensätze
export function render(root, ctx) {
  const id = new URLSearchParams(location.hash.split('?')[1] ?? '').get('id');
  return id ? renderOne(root, ctx, id) : renderList(root, ctx);
}

function renderList(root, ctx) {
  let alive = true;
  const list = el('div.tr-list');
  const info = el('p.small.muted');
  root.append(pageHead({ title: t('cloud.received.title'), accent: t('cloud.received.accent'),
    lede: t('cloud.received.lede') }), info, list);
  (async () => {
    try {
      const d = await api('/api/received');
      if (!alive) return;
      const packages = t('cloud.count.packages', { n: fmt.int(d.count), count: d.count });
      info.textContent = d.count ? (d.new ? t('cloud.received.count_new', { packages, n: fmt.int(d.new) }) : packages) : '';
      list.replaceChildren(...(arr(d.items).length ? arr(d.items).map((p) => {
        const open = el('a.btn.btn--primary', { href: `#erhalten?id=${p.id}` }, t('common.action.open'));
        return el('div.card.tr-item.rx-item',
          el('div.tr-main',
            el('div.tr-title', statusBadge(p.status), el('a.rx-title', { href: `#erhalten?id=${p.id}` }, el('strong', p.title || t('cloud.received.package', { id: p.id })))),
            el('p.small', t('cloud.received.item_meta', { sender: p.sender || t('cloud.received.unknown'), when: when(p.received_at), slides: t('common.count.slides', { n: fmt.int(p.slides ?? 0), count: p.slides ?? 0 }) })),
            p.accepted_project ? el('p.small.muted', tn('cloud.received.taken_into', { project: el('a', { href: `#folien?p=${encodeURIComponent(p.accepted_project)}` }, p.accepted_project) })) : null),
          el('div.row.tr-actions', open));
      }) : [emptyNote(t('cloud.received.empty'))]));
    } catch (e) { info.textContent = t('common.error.not_loadable', { msg: e.message }); }
  })();
  return () => { alive = false; };
}

function renderOne(root, ctx, id) {
  let alive = true;
  let data = null;
  const head = el('div');
  const tools = el('div.row.rx-tools');
  const notes = el('div.rx-notes');
  const grid = el('div.fg-grid.rx-grid', { role: 'list' });
  const extra = el('div.rx-extra');
  root.append(el('p.small', el('a', { href: '#erhalten' }, t('cloud.one.back'))), head, tools, notes, grid, extra);

  async function load() {
    try {
      data = await api(`/api/received/${encodeURIComponent(id)}`);
      if (alive) draw();
    } catch (e) { head.replaceChildren(pageHead({ title: t('cloud.one.title'), lede: t('common.error.not_loadable', { msg: e.message }) })); }
  }

  function draw() {
    const d = data;
    const counts = {};
    d.slides.forEach((s) => { const c = s.plan?.case; if (c) counts[c] = (counts[c] ?? 0) + 1; });
    head.replaceChildren(pageHead({ title: d.title || t('cloud.received.package', { id: d.id }), accent: null,
      lede: t('cloud.one.lede', { sender: d.sender || t('cloud.received.unknown'), when: when(d.received_at), slides: t('common.count.slides', { n: fmt.int(d.slides.length), count: d.slides.length }),
        decks: arr(d.decks).length ? ` · ${t('cloud.count.decks', { n: fmt.int(d.decks.length), count: d.decks.length })}` : '' }) }));
    const acc = el('button.btn.btn--primary', { type: 'button' }, d.status === 'accepted' ? t('cloud.one.accept_again') : t('cloud.one.accept'));
    acc.addEventListener('click', () => acceptDialog(d, ctx, load));
    const rej = d.status === 'new' ? el('button.btn', { type: 'button' }, t('cloud.one.reject')) : null;
    rej?.addEventListener('click', async () => {
      if (!await confirmDialog({ title: t('cloud.one.reject_title'), text: t('cloud.one.reject_text'), confirmLabel: t('cloud.one.reject') })) return;
      try { await api(`/api/received/${d.id}`, { action: 'reject' }); ctx.toast(t('cloud.one.rejected')); load(); } catch (e) { ctx.toast(t('cloud.one.not_rejected', { msg: e.message }), 6000); }
    });
    tools.replaceChildren(...[statusBadge(d.status),
      ...Object.entries(counts).map(([c, n]) => badge(`${n} ${d.slides.find((s) => s.plan?.case === c)?.plan?.label ?? c}`, CASE_TONE[c])),
      el('span.fg-tools__grow'), rej, acc].filter(Boolean));
    const nb = [];
    if (d.accepted_project) {
      nb.push(el('p.small', tn('cloud.one.taken_into', { project: el('a', { href: `#folien?p=${encodeURIComponent(d.accepted_project)}` }, el('strong', d.accepted_project)),
        when: when(d.accepted_at) })));
    }
    const changed = d.slides.filter((s) => s.own?.changed).length;
    if (changed) nb.push(el('p.small', badge(t('cloud.one.changed_badge'), 'warning'), t('cloud.one.copies_changed', { n: fmt.int(changed), count: changed })));
    if (d.skill) nb.push(skillBox(d, ctx, load));
    notes.replaceChildren(...nb);
    const view = d.slides.map((s) => ({ png: s.current?.png, preview: s.current?.preview, title: s.title || s.ref,
      sub: t('cloud.one.tile_sub', { v: s.current_version, sender: d.sender }), href: s.own?.href ?? null, side: () => sidePanel(s, d) }));
    grid.replaceChildren(...d.slides.map((s, i) => {
      const tile = el('button.fg-tile', { type: 'button', 'aria-label': s.title || s.ref },
        el('span.fg-tile__img', s.current?.preview ? el('img', { src: s.current.preview, alt: '', loading: 'lazy', width: 640, height: 360 }) : el('span.small.muted', t('cloud.one.no_preview'))),
        el('span.fg-tile__title', { title: s.title ?? '' }, s.title || s.ref),
        el('span.fg-tags',
          s.plan ? badge(s.plan.label, CASE_TONE[s.plan.case]) : null,
          s.stage?.level >= 2 ? badge(stageText(s.stage), 'success') : null,
          s.versions.length > 1 ? el('span.fg-tag', t('common.count.versions', { n: s.versions.length, count: s.versions.length })) : null,
          s.internal ? badge(t('common.visibility.internal'), 'warning') : null,
          s.own?.changed ? badge(t('cloud.one.changed_badge'), 'warning') : null));
      tile.addEventListener('click', () => openViewer(view, i));
      const own = s.own ? el('a.small.rx-own', { href: s.own.href }, t('cloud.one.open_own')) : null;
      return el('div.fg-tile-wrap.rx-wrap', { role: 'listitem' }, tile, own);
    }));
    const refs = arr(d.references);
    extra.replaceChildren(...(refs.length ? [el('section.card.rx-refs', headline('h3', t('cloud.one.not_included')),
      el('ul.small', refs.map((r) => el('li', r.dataset ? `${r.title ?? r.dataset}${r.source ? ` – ${r.source}` : ''}${r.download_hint ? ` · ${r.download_hint}` : ''}` : `${(r.file ?? r.path ?? '').split('/').pop()} – ${r.reason}`))))] : []));
  }

  load();
  return () => { alive = false; };
}

function sidePanel(s, d) {
  const box = el('div.rx-side');
  box.append(el('h2.fg-lb__title', s.title || s.ref));
  if (s.so_what) box.append(el('p.fg-lb__sowhat.small', s.so_what));
  const st = s.stage;
  box.append(el('div.fg-lb__stage-info', el('strong.small', t('cloud.side.stage')),
    st ? el('span.small', `${stageText(st)}${arr(st.reviewers).length ? ` · ${st.reviewers.join(', ')}` : ''}${st.at ? ` · ${when(st.at)}` : ''}`)
      : el('span.small.muted', t('cloud.side.no_stage')),
    st?.level >= 2 ? el('span.small.muted', t('cloud.side.counts_checked')) : null));
  if (s.plan) {
    box.append(el('p.small', badge(s.plan.label, CASE_TONE[s.plan.case]),
      s.plan.local ? el('span', tn('cloud.side.local', { ref: el('a', { href: `#folien?p=${encodeURIComponent(s.plan.local.project)}` }, s.plan.local.ref) })) : ''));
  }
  if (s.own) box.append(el('p.small', el('a', { href: s.own.href }, t('cloud.one.open_own')), s.own.changed ? el('span', ' · ', badge(t('cloud.one.changed_badge'), 'warning')) : ''));
  box.append(el('div', el('strong.small', t('cloud.side.versions')), el('ul.small.rx-vers', s.versions.slice().reverse().map((v) => el('li',
    `v${v.n}${v.created_at ? ` · ${when(v.created_at)}` : ''} `,
    v.png ? el('a', { href: v.png, target: '_blank', rel: 'noopener' }, 'PNG') : null, v.html ? ' · ' : '',
    v.html ? el('a', { href: v.html, target: '_blank', rel: 'noopener' }, 'HTML') : null, v.script ? ' · ' : '',
    v.script ? el('a', { href: v.script, target: '_blank', rel: 'noopener' }, t('cloud.side.script')) : null)))));
  const srcs = arr(s.source_list).length ? s.source_list.map((x) => (typeof x === 'string' ? x : [x.title, x.publisher, x.published].filter(Boolean).join(', ')))
    : (s.sources ? s.sources.split(' · ') : []);
  box.append(el('div', el('strong.small', t('cloud.side.sources')), srcs.length ? el('ul.small', srcs.map((x) => el('li', x))) : el('p.small.muted', t('cloud.side.no_sources'))));
  if (arr(s.observations).length) {
    box.append(el('div', el('strong.small', t('cloud.side.data_points')), el('ul.small', s.observations.map((o) => el('li',
      `${o.metric}${o.category ? ` (${o.category})` : ''}: ${o.value ?? o.value_text ?? '–'}${o.unit ? ` ${o.unit}` : ''}${o.period ? ` · ${o.period}` : ''}`)))));
  }
  if (arr(s.datasets).length) box.append(el('div', el('strong.small', t('cloud.side.datasets')), el('ul.small', s.datasets.map((x) => el('li', `${x.title}${x.download_hint ? ` · ${x.download_hint}` : ''}`)))));
  const sf = arr(s.script_files);
  if (sf.length) {
    box.append(el('div', el('strong.small', t('cloud.side.script_files')), el('ul.small', sf.map((f) => el('li',
      `${f.path.split('/').pop()} – ${ROLE[f.role] ?? f.role}${f.included ? t('cloud.side.included') : f.reason ? `, ${f.reason}` : ''}`)))));
  }
  return box;
}

function skillBox(d, ctx, reload) {
  // Sicherheitsprüfung 6.12.2026: Ein Skill enthält Skripte, die später laufen – Installation nur im Terminal.
  const sk = d.skill;
  const ver = (sk.version ?? '').slice(0, 10);
  const state = sk.up_to_date ? t('cloud.skill.up_to_date') : sk.local_changes ? t('cloud.skill.local_changes') : sk.local_newer ? t('cloud.skill.local_newer') : sk.installed_version ? t('cloud.skill.installed', { version: String(sk.installed_version).slice(0, 10) }) : t('cloud.skill.not_installed');
  return el('p.small.rx-skill', t('cloud.skill.contains', { version: ver, date: sk.date ? `, ${fmt.date(sk.date)}` : '', state }),
    sk.up_to_date ? '' : el('span.muted', tn('cloud.skill.terminal_only', {
      cmd: el('code', `fundus package install-skill ${d.id}`) })));
}

async function acceptDialog(d, ctx, reload) {
  let projects = [];
  try { projects = arr((await api('/api/exhibits')).projects); } catch { /* nur neues Projekt */ }
  const dlg = el('dialog.dialog.rv-dialog.rx-dialog', { 'aria-label': t('cloud.accept.title') });
  const sel = el('select.input', { 'aria-label': t('cloud.accept.target') },
    el('option', { value: '' }, t('cloud.accept.new_project')),
    ...projects.slice().sort((a, b) => collator.compare(a.title || a.project, b.title || b.project)).map((p) => el('option', { value: p.project }, p.title ? `${p.title} (${p.project})` : p.project)));
  const name = el('input.input', { type: 'text', placeholder: t('cloud.accept.new_name'), value: d.title || '', 'aria-label': t('cloud.accept.new_name') });
  if (d.accepted_project && projects.some((p) => p.project === d.accepted_project)) { sel.value = d.accepted_project; name.hidden = true; }
  sel.addEventListener('change', () => { name.hidden = !!sel.value; });
  const rows = d.slides.map((s) => {
    const p = s.plan ?? { options: ['accept', 'skip'], default: 'accept', case: 'new', label: t('cloud.status.new') };
    const take = p.options.some((o) => o !== 'skip');
    const box = el('input', { type: 'checkbox', checked: take, disabled: !take, 'aria-label': t('cloud.accept.take_slide', { title: s.title }) });
    const choices = p.options.filter((o) => o !== 'skip');
    const dec = choices.length > 1 || (choices.length === 1 && choices[0] !== 'accept')
      ? el('select.input.rx-dec', { 'aria-label': t('cloud.accept.what_to_do', { title: s.title }) }, choices.map((o) => el('option', { value: o }, ACTION[o] ?? o)))
      : null;
    if (dec) dec.value = choices.includes(p.default) ? p.default : choices[0];
    const q = p.case === 'update' ? t('cloud.accept.q_update') : p.case === 'conflict' ? t('cloud.accept.q_conflict') : p.case === 'locked' ? t('cloud.accept.q_locked', { state: p.locked ?? t('cloud.accept.locked') }) : null;
    return { s, box, dec, node: el('li.rx-row', el('label.rx-row__main', box, el('span', el('strong', s.title || s.ref), ' ', badge(p.label, CASE_TONE[p.case]))),
      q ? el('div.rx-row__q', el('span.small', q), dec) : dec) };
  });
  const all = el('button.btn.btn--ghost.btn--small', { type: 'button' }, t('cloud.accept.all'));
  const none = el('button.btn.btn--ghost.btn--small', { type: 'button' }, t('cloud.accept.none'));
  all.addEventListener('click', () => rows.forEach((r) => { if (!r.box.disabled) r.box.checked = true; }));
  none.addEventListener('click', () => rows.forEach((r) => { r.box.checked = false; }));
  const go = el('button.btn.btn--primary', { type: 'button' }, t('cloud.accept.go'));
  const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
  const msg = el('p.small.muted', t('cloud.accept.note'));
  dlg.append(el('div.dialog__body', headline('h3', t('cloud.accept.title')),
    el('label.rx-field', el('span.small', t('cloud.accept.target')), sel), name,
    el('div.row.rx-pick', el('strong.small', t('cloud.accept.slides')), el('span.fg-tools__grow'), all, none),
    el('ul.rx-rows', rows.map((r) => r.node)), msg, el('div.row.dialog__actions', cancel, go)));
  const done = () => { dlg.close(); dlg.remove(); };
  cancel.addEventListener('click', done);
  dlg.addEventListener('cancel', (e) => { e.preventDefault(); done(); });
  go.addEventListener('click', async () => {
    const project = sel.value || name.value.trim();
    if (!project) { name.focus(); ctx.toast(t('cloud.accept.need_project')); return; }
    const picked = rows.filter((r) => r.box.checked);
    if (!picked.length) { ctx.toast(t('cloud.accept.no_slide')); return; }
    const decisions = {};
    picked.forEach((r) => { if (r.dec) decisions[r.s.global_id] = r.dec.value; });
    go.disabled = true; go.textContent = t('cloud.accept.busy');
    try {
      const r = await api(`/api/received/${d.id}`, { action: 'accept', project, slides: picked.map((x) => x.s.global_id), decisions });
      done();
      const un = arr(r.unresolved).length;
      ctx.toast(t('cloud.accept.done', { slides: t('common.count.slides', { n: fmt.int(r.taken), count: r.taken }), project: r.project,
        unresolved: un ? t('cloud.accept.unresolved', { paths: t('cloud.count.paths', { n: fmt.int(un), count: un }) }) : '' }), 7000);
      ctx.refreshNav?.();
      reload();
    } catch (e) { go.disabled = false; go.textContent = t('cloud.accept.go'); ctx.toast(t('cloud.accept.not_accepted', { msg: e.message }), 7000); }
  });
  document.body.append(dlg);
  dlg.showModal?.();
}

// ---------------------------------------------------------------- Gesendet
export const gesendet = {
  render(root) {
    let alive = true;
    const list = el('div.tr-list');
    const info = el('p.small.muted');
    root.append(pageHead({ title: t('cloud.sent.title'), accent: t('cloud.sent.title'), lede: t('cloud.sent.lede') }), info, list);
    (async () => {
      try {
        const d = await api('/api/sent');
        if (!alive) return;
        info.textContent = d.count ? t('cloud.count.packages', { n: fmt.int(d.count), count: d.count }) : '';
        list.replaceChildren(...(arr(d.items).length ? d.items.map((p) => el('div.card.tr-item.rx-item',
          el('div.tr-main', el('div.tr-title', badge(p.transport === 'cloud' ? t('cloud.sent.via_cloud') : t('cloud.sent.via_file'), 'outline'), el('strong', p.title || p.package_id)),
            el('p.small', t('cloud.sent.item_meta', { recipients: arr(p.recipients).join(', ') || '–', when: when(p.sent_at), slides: t('common.count.slides', { n: fmt.int(p.slides ?? 0), count: p.slides ?? 0 }) })),
            p.path ? el('p.small.muted', p.path) : null))) : [emptyNote(t('cloud.sent.empty'))]));
      } catch (e) { info.textContent = t('common.error.not_loadable', { msg: e.message }); }
    })();
    return () => { alive = false; };
  },
};
