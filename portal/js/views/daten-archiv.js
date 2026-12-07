/**
 * Datensätze › Archiv (#daten?tab=archiv): Bestandserhaltung – Prüfsummen (in Ordnung / fehlerhaft / ungeprüft, älteste
 * Prüfung, Fehlerliste), Lebenszyklus (ersetzt → Nachfolger, zurückgezogen, ruhend), Referenz-Datensätze (Rohdaten bleiben
 * an ihrem Ort: Pfad, Grösse, Zustand, letzte Prüfung), Speicher (grösste Datensätze, Anteil, Original und Parquet) und
 * „Referenz registrieren …“ (POST /api/datasets/reference).
 */
// i18n: done
import { el, svgEl, card, emptyNote, segmented, badge } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn } from '../lib/i18n.js';
import { arr, kids, api, loadCatalog, dropCatalog, sqlDate, VIS, FREQ, tip, hideTip, put } from './daten-lib.js';

const LOC = { ok: ['ok', t('datenarchiv.loc.ok')], missing: ['danger', t('datenarchiv.loc.missing')], changed: ['warn', t('datenarchiv.loc.changed')] };

export function render(root, ctx, alive) {
  const box = el('div.dk-arch', el('div.dk-skel', el('div.dk-skel__card'), el('div.dk-skel__card')));
  root.append(box);
  loadCatalog().then((cat) => {
    if (!alive()) return;
    const ds = arr(cat.datasets);
    const legacy = cat.legacy ? el('div.alert', t('datenarchiv.archive.legacy')) : null;
    put(box, ...kids(legacy, el('div.dk-arch__two', fixityCard(cat), lifecycleCard(cat, ds)), referencesCard(ctx, cat, ds, alive), storageCard(cat, ds), orphansCard(cat)));
  }).catch((e) => put(box, el('div.alert.alert--error', t('datenarchiv.error.catalog', { msg: e.message }))));
}

const dlink = (d, label) => el('a', { href: `#daten?d=${d?.slug ?? d?.id}` }, label ?? d?.title ?? '?');

// ---------------------------------------------------------------- Prüfsummen
function fixityCard(cat) {
  const f = cat.stats?.fixity;
  if (!f) return card({ title: t('datenarchiv.fixity.title_short'), accent: t('datenarchiv.fixity.title_short') }, emptyNote(t('datenarchiv.fixity.no_run')));
  const ok = f.ok ?? 0, bad = f.failed ?? 0, un = f.unchecked ?? 0;
  const tot = Math.max(1, ok + bad + un);
  const W = 600, H = 16;
  const seg = (x, w, cls, label) => (w > 0 ? svgEl('rect', { x, y: 0, width: Math.max(2, w), height: H, class: cls }, svgEl('title', {}, label)) : null);
  const wOk = (ok / tot) * W, wBad = (bad / tot) * W;
  const bar = svgEl('svg', { class: 'dk-fix__bar', viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', role: 'img', 'aria-label': t('datenarchiv.fixity.bar_aria', { ok, bad, un }) },
    seg(0, wOk, 'dk-fix--ok', t('datenarchiv.fixity.n_ok', { n: fmt.int(ok) })), seg(wOk, wBad, 'dk-fix--bad', t('datenarchiv.fixity.n_bad', { n: fmt.int(bad) })), seg(wOk + wBad, W - wOk - wBad, 'dk-fix--un', t('datenarchiv.fixity.n_un', { n: fmt.int(un) })));
  const fails = arr(f.failures);
  const byId = cat.byId;
  return card({ title: t('datenarchiv.fixity.title'), accent: t('datenarchiv.fixity.accent'),
    sub: t('datenarchiv.fixity.sub') },
  el('div.dk-fix__nums',
    el('span', el('span.dk-dot.dk-dot--ok'), tn('datenarchiv.fixity.n_ok', { n: el('strong', fmt.int(ok)) })),
    el('span', el('span.dk-dot.dk-dot--bad'), tn('datenarchiv.fixity.n_bad', { n: el('strong', fmt.int(bad)) })),
    el('span', el('span.dk-dot.dk-dot--un'), tn('datenarchiv.fixity.n_un', { n: el('strong', fmt.int(un)) }))),
  bar,
  el('p.small.muted', f.oldest_verified ? t('datenarchiv.fixity.oldest', { date: fmt.date(sqlDate(f.oldest_verified)), ago: fmt.ago(sqlDate(f.oldest_verified)) }) : t('datenarchiv.fixity.no_file_checked')),
  bad ? (fails.length ? el('ul.dk-fix__fails', fails.map((x) => {
    const id = Number(String(x.dataset ?? x.dataset_id ?? '').replace(/^dataset:/, ''));
    const ds = byId?.get(id);
    return el('li', badge(t('datenarchiv.fixity.bad'), 'danger'), ' ', dlink(ds ?? { id }, ds?.title ?? x.title ?? `dataset:${id}`),
      el('span.small.muted', ` · ${kids(x.file ?? x.name, x.version ? t('datenarchiv.fixity.version', { n: x.version }) : null, x.error, x.verified_at ? t('datenarchiv.label.checked_at', { when: fmt.dateTime(sqlDate(x.verified_at)) }) : null).join(' · ')}`));
  }))
    : el('p.small', t('datenarchiv.fixity.n_files_bad', { n: fmt.int(bad), count: bad }))) : ok ? el('p.small', badge(t('datenarchiv.fixity.all_ok'), 'ok'), t('datenarchiv.fixity.none_bad')) : null);
}

// ---------------------------------------------------------------- Lebenszyklus
function lifecycleCard(cat, ds) {
  const sup = ds.filter((d) => d.lifecycle === 'superseded');
  const wd = ds.filter((d) => d.lifecycle === 'withdrawn');
  const dor = ds.filter((d) => d.dormant).sort((a, b) => (b.bytes ?? 0) - (a.bytes ?? 0));
  const list = (items, row, empty) => (items.length ? el('ul.dk-life__list', items.map(row)) : el('p.small.muted', empty));
  const succ = (d) => cat.byId?.get(d.superseded_by);
  return card({ title: t('datenarchiv.lifecycle.title'), accent: t('datenarchiv.lifecycle.title'),
    sub: t('datenarchiv.lifecycle.sub') },
  el('div.dk-life',
    el('section', el('h4', tn('datenarchiv.lifecycle.superseded', { n: el('span.muted', String(sup.length)) })),
      list(sup, (d) => el('li', dlink(d), el('div.small.muted', '→ ', succ(d) ? dlink(succ(d), `${succ(d).ref} ${succ(d).title}`) : `dataset:${d.superseded_by ?? '?'}`)), t('datenarchiv.lifecycle.none'))),
    el('section', el('h4', tn('datenarchiv.lifecycle.withdrawn', { n: el('span.muted', String(wd.length)) })),
      list(wd, (d) => el('li', dlink(d), d.lifecycle_note ? el('div.small.muted', d.lifecycle_note) : null), t('datenarchiv.lifecycle.none'))),
    el('section', el('h4', tn('datenarchiv.lifecycle.dormant', { n: el('span.muted', String(dor.length)) })),
      list(dor.slice(0, 8), (d) => el('li', dlink(d), el('div.small.muted', kids(fmt.bytes(d.bytes), d.last_used ? t('datenarchiv.lifecycle.last_used', { ago: fmt.ago(sqlDate(d.last_used)) }) : t('datenarchiv.lifecycle.never_used')).join(' · '))), t('datenarchiv.lifecycle.none')),
      dor.length > 8 ? el('a.small', { href: '#daten?state=dormant' }, t('datenarchiv.lifecycle.all_in_catalogue', { n: dor.length })) : null)));
}

// ---------------------------------------------------------------- Referenzen
function referencesCard(ctx, cat, ds, alive) {
  const refs = ds.filter((d) => d.holding === 'reference');
  const add = el('button.btn', { type: 'button' }, t('datenarchiv.refs.register'));
  add.addEventListener('click', () => referenceDialog(ctx));
  const body = el('div');
  const c = card({ title: t('datenarchiv.refs.title'), accent: t('datenarchiv.refs.accent'), tools: [add],
    sub: t('datenarchiv.refs.sub') }, body);
  if (!refs.length) { body.append(emptyNote(t('datenarchiv.refs.empty'))); return c; }
  const row = (d, loc) => {
    const [tone, word] = LOC[loc?.status] ?? ['outline', loc ? (loc.status ?? t('datenarchiv.refs.unknown')) : t('datenarchiv.refs.loading')];
    return el('tr', el('td', dlink(d), el('div.small.muted', d.ref)),
      el('td.dk-path', { title: loc?.path ?? '' }, loc?.path ?? '–'),
      el('td.num', fmt.bytes(loc?.bytes ?? d.bytes_reference ?? d.bytes)), el('td.num', loc?.files != null ? fmt.int(loc.files) : '–'),
      el('td', badge(word, tone)), el('td.small', loc?.checked_at ? fmt.ago(sqlDate(loc.checked_at)) : '–'));
  };
  const tbody = el('tbody', refs.map((d) => row(d, d.location)));
  body.append(el('div.table-wrap', el('table.table.table--compact.dk-reftable',
    el('thead', el('tr', [t('datenarchiv.table.dataset'), t('datenarchiv.table.path'), t('datenarchiv.table.size'), t('datenarchiv.table.files'), t('datenarchiv.table.state'), t('datenarchiv.table.checked')].map((h, i) => el('th', { class: i === 2 || i === 3 ? 'num' : null }, h)))), tbody)));
  // Pfad und Zustand stehen im Steckbrief (location); der Katalog nennt sie nicht immer → nachladen (wenige Referenzen)
  const missing = refs.filter((d) => !d.location).slice(0, 40);
  if (missing.length) {
    Promise.all(missing.map((d) => api(`/${d.id}`).then((x) => [d.id, x.location ?? null]).catch(() => [d.id, null]))).then((locs) => {
      if (!alive()) return;
      const m = new Map(locs);
      put(tbody, ...refs.map((d) => row(d, d.location ?? m.get(d.id) ?? { status: null })));
    });
  }
  return c;
}

function referenceDialog(ctx) {
  const dlg = el('dialog.dialog.dk-refdlg');
  const inp = (ph, type = 'text') => el('input.input', { type, placeholder: ph });
  const f = {
    path: inp(t('datenarchiv.dialog.ph_path')), title: inp(t('datenarchiv.dialog.title')), publisher: inp(t('datenarchiv.dialog.ph_publisher')),
    source_title: inp(t('datenarchiv.dialog.source_title')), url: inp('https://…', 'url'), license: inp(t('datenarchiv.dialog.licence')), published: inp(t('datenarchiv.dialog.ph_published')),
    project: inp(t('datenarchiv.dialog.ph_project')), update_hint: inp(t('datenarchiv.dialog.ph_update_hint')), retrieved_at: inp('', 'date'), script: inp(t('datenarchiv.dialog.ph_script')),
  };
  const descr = el('textarea.input', { rows: 3, placeholder: t('datenarchiv.dialog.ph_description') });
  let visibility = 'public';
  const vis = segmented(VIS, visibility, (v) => { visibility = v; }, t('datenarchiv.dialog.visibility'));
  const freq = el('select.input', { 'aria-label': t('datenarchiv.dialog.frequency') }, FREQ.map(([v, l]) => el('option', { value: v }, l)));
  const msg = el('p.small.muted', t('datenarchiv.dialog.hint'));
  const ok = el('button.btn.btn--primary', { type: 'button' }, t('datenarchiv.dialog.submit'));
  const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
  const row = (label, c) => el('label.ph-uprow', el('span.label', label), c);
  dlg.append(el('div.dialog__body', el('h3', tn('datenarchiv.dialog.heading', { em: el('em', t('datenarchiv.dialog.heading_em')) })),
    row(t('datenarchiv.table.path'), f.path), row(t('datenarchiv.dialog.title'), f.title), row(t('datenarchiv.dialog.description'), descr),
    el('div.dk-refgrid', row(t('datenarchiv.dialog.publisher'), f.publisher), row(t('datenarchiv.dialog.source_title'), f.source_title), row(t('datenarchiv.dialog.url'), f.url), row(t('datenarchiv.dialog.licence'), f.license),
      row(t('datenarchiv.dialog.published'), f.published), row(t('datenarchiv.dialog.retrieved'), f.retrieved_at), row(t('datenarchiv.dialog.project'), f.project), row(t('datenarchiv.dialog.new_editions'), freq)),
    row(t('datenarchiv.dialog.script'), f.script), row(t('datenarchiv.dialog.update_hint'), f.update_hint), row(t('datenarchiv.dialog.visibility'), vis.el), msg, el('div.row.dialog__actions', cancel, ok)));
  const close = () => { dlg.close(); dlg.remove(); };
  cancel.addEventListener('click', close);
  ok.addEventListener('click', async () => {
    const path = f.path.value.trim();
    if (!path.startsWith('/') && !path.startsWith('~')) { msg.textContent = t('datenarchiv.dialog.need_path'); f.path.focus(); return; }
    if (!f.title.value.trim()) { msg.textContent = t('datenarchiv.dialog.need_title'); f.title.focus(); return; }
    const body = { path, description: descr.value.trim() || undefined, visibility, frequency: freq.value || undefined };
    for (const [k, i] of Object.entries(f)) if (k !== 'path' && i.value.trim()) body[k] = i.value.trim();
    ok.disabled = true; msg.textContent = t('datenarchiv.dialog.registering');
    try {
      const r = await api('/reference', body);
      dropCatalog();
      ctx.toast(t('datenarchiv.toast.registered'), 5000);
      close();
      location.hash = `#daten?d=${r.slug ?? r.id}`;
    } catch (e) { ok.disabled = false; msg.textContent = t('datenarchiv.dialog.not_registered', { msg: e.message }); }
  });
  document.body.append(dlg);
  dlg.showModal();
  f.path.focus();
}

// ---------------------------------------------------------------- Speicher
function storageCard(cat, ds) {
  const disk = (d) => d.bytes_disk ?? d.bytes ?? 0;
  const stored = ds.filter((d) => d.holding !== 'reference');
  const total = stored.reduce((a, d) => a + disk(d), 0);
  const top = [...stored].sort((a, b) => disk(b) - disk(a)).slice(0, 15);
  const topSum = top.reduce((a, d) => a + disk(d), 0);
  const s = cat.stats ?? {};
  if (!total) return card({ title: t('datenarchiv.storage.title_short'), accent: t('datenarchiv.storage.title_short') }, emptyNote(t('datenarchiv.storage.empty')));
  const max = disk(top[0]) || 1;
  const rows = top.map((d) => {
    const orig = Math.min(d.bytes ?? 0, disk(d));
    const pq = Math.max(0, disk(d) - orig);
    const W = 100;
    const bar = svgEl('svg', { class: 'dk-st__bar', viewBox: `0 0 ${W} 10`, preserveAspectRatio: 'none', 'aria-hidden': 'true' },
      svgEl('rect', { x: 0, y: 0, width: (orig / max) * W, height: 10, class: 'dk-st--orig' }),
      pq ? svgEl('rect', { x: (orig / max) * W, y: 0, width: (pq / max) * W, height: 10, class: 'dk-st--pq' }) : null);
    const r = el('a.dk-st__row', { href: `#daten?d=${d.slug}` },
      el('span.dk-st__title', { title: d.title }, d.title), el('span.dk-st__track', bar),
      el('span.dk-st__val', fmt.bytes(disk(d))), el('span.dk-st__pct', fmt.pct((disk(d) / total) * 100, 1)));
    r.addEventListener('mousemove', (e) => tip(e, [d.title, kids(t('datenarchiv.storage.tip_original', { size: fmt.bytes(orig) }), pq ? t('datenarchiv.storage.tip_parquet', { size: fmt.bytes(pq) }) : null).join(' · '), t('datenarchiv.storage.tip_share', { pct: fmt.pct((disk(d) / total) * 100, 1) })]));
    r.addEventListener('mouseleave', hideTip);
    return r;
  });
  const rest = stored.length - top.length;
  return card({ title: t('datenarchiv.storage.title'), accent: t('datenarchiv.storage.accent'),
    sub: t('datenarchiv.storage.sub', { total: fmt.bytes(total), split: s.bytes_parquet != null ? t('datenarchiv.storage.sub_split', { orig: fmt.bytes(s.bytes_original), pq: fmt.bytes(s.bytes_parquet) }) : '', refs: s.bytes_reference ? t('datenarchiv.storage.sub_refs', { size: fmt.bytes(s.bytes_reference) }) : '', top: t('datenarchiv.storage.sub_top', { n: top.length, count: top.length, pct: fmt.pct((topSum / total) * 100) }) }) },
  el('div.dk-st__legend.small', el('span', el('span.dk-sw.dk-st--orig'), t('datenarchiv.storage.original')), el('span', el('span.dk-sw.dk-st--pq'), t('datenarchiv.storage.parquet_copy')), el('span.muted', t('datenarchiv.storage.share'))),
  el('div.dk-st', rows),
  rest > 0 ? el('p.small.muted', t('datenarchiv.storage.rest', { n: fmt.int(rest), count: rest, size: fmt.bytes(total - topSum), pct: fmt.pct(((total - topSum) / total) * 100, 1) })) : null);
}

// ---------------------------------------------------------------- Verwaiste Dateien (nur Anzeige; Löschen nur im Terminal)
const ORPHAN = { file: t('datenarchiv.orphans.kind_file'), tmp: t('datenarchiv.orphans.kind_tmp'), incoming: t('datenarchiv.orphans.kind_incoming') };
function orphansCard(cat) {
  const o = cat.stats?.orphans;
  if (!o) return null;
  const list = arr(o.list);
  return card({ title: t('datenarchiv.orphans.title'), accent: t('datenarchiv.orphans.accent'),
    sub: t('datenarchiv.orphans.sub') },
  o.checked_at == null ? el('p.small.muted', t('datenarchiv.orphans.not_checked'))
    : el('p', el('strong', fmt.int(o.files)), t('datenarchiv.orphans.files_size', { count: o.files, size: fmt.bytes(o.bytes) }), el('span.small.muted', ` · ${t('datenarchiv.label.checked_at', { when: fmt.ago(sqlDate(o.checked_at)) })}`)),
  list.length ? el('div.table-wrap.ds-scroll', el('table.table.table--compact', el('thead', el('tr', el('th', t('datenarchiv.table.path')), el('th', t('datenarchiv.table.kind')), el('th.num', t('datenarchiv.table.size')), el('th', t('datenarchiv.table.modified')))),
    el('tbody', list.map((x) => el('tr', el('td.dk-path', x.path), el('td.small', ORPHAN[x.kind] ?? x.kind), el('td.num', fmt.bytes(x.bytes)),
      el('td.small', x.mtime ? fmt.date(typeof x.mtime === 'number' ? x.mtime * 1000 : sqlDate(x.mtime)) : '–')))))) : null);
}
