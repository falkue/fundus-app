/**
 * Ansicht „Mediathek“ (#mediathek, früher #fotos): Medienarchiv der Feldforschung – Fotos und Videos – für Folien und Grafiken (fundus/photos.py,
 * Videos: fundus/videos.py). Videos: Kachel mit ▶ und Dauer, in der Grossansicht abspielbar, Ton (ohne/Umgebung/Sprache).
 *
 * Links Suche und Filter (Erhebung/Album, Prüfstand, Freigabe, Personen, Format, Schlagworte je Dimension mit Anzahl),
 * rechts das Raster. Kacheln markieren → gemeinsam verschlagworten, bestätigen, in ein Album legen, Rechte setzen.
 * Grossansicht: Beschreibung und Interpretation des lokalen Modells (gemma4), Schlagworte als Chips – Vorschläge des
 * Modells gestrichelt mit ✓/✕, eigene durchgezogen –, Rechte (Einwilligung, Verwendung, Gesichter), Gruppen, Verwendung
 * in Folien, ähnliche Fotos. Prüfliste: neu beschriebene Fotos nacheinander, Enter = bestätigen und weiter.
 * Hochladen: Dateien, Ordner-Inhalte, Foliensätze/PDFs (deren Bilder) → POST /api/photos/upload.
 * Ordner (0.3): Baum in der Filterspalte (Unterordner, Anzahl mit Unterordnern, Menü ⋯: Unterordner, Umbenennen,
 * Verschieben, Verschicken, Löschen), Kacheln per Ziehen oder „In Ordner …“ einordnen, Pfad über dem Raster, Deep Link
 * #mediathek?f=<id>. Geteilte Ordner tragen ein Abzeichen; über Fundus Cloud erhaltene Ordner sind beschreibbare eigene
 * Kopien (0.3.5): Abzeichen „von <Absender>“, eigene Inhalte bleiben beim Empfänger; Team-Ordner tragen „Team“.
 * Daten: GET /api/photos, /api/photos/meta, /api/photos/<id>; POST /api/photos/<id>, /api/photos/bulk, /api/photo-groups,
 * /api/media-shares.
 */
// i18n: done
import { el, clear, pageHead, emptyNote, dl, segmented, badge, mark, icon, fullscreenToggle, dialogKeys, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, collator } from '../lib/i18n.js';
import { openMenu } from '../lib/menu.js';
import { openFolderShareDialog } from './cloud-ui.js';
import { teamApi } from './team-ui.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const kids = (...a) => a.filter((x) => x !== null && x !== undefined && x !== false);
const STATUS = { new: t('medien.status.new'), annotated: t('medien.status.annotated'), confirmed: t('medien.status.confirmed'), failed: t('medien.status.failed') };
const CLEARED = { external: ['ok', t('medien.cleared.external')], teaching: ['ok', t('medien.cleared.teaching')],
  internal: ['warn', t('medien.cleared.internal')], none: ['crit', t('medien.cleared.none')] };
const CONSENT = [{ value: 'unknown', label: t('medien.rights.unknown') }, { value: 'yes', label: t('medien.consent.yes') }, { value: 'no', label: t('medien.rights.none') }];
const USAGE = [{ value: 'internal', label: t('medien.usage.internal') }, { value: 'teaching', label: t('medien.usage.teaching') }, { value: 'publication', label: t('medien.usage.publication') }];
const FACES = [{ value: 'unknown', label: t('medien.rights.unknown') }, { value: 'no', label: t('medien.rights.none') }, { value: 'yes', label: t('medien.faces.yes') }];
const AUDIO = [{ value: 'unknown', label: t('medien.rights.unknown') }, { value: 'none', label: t('medien.audio.none') }, { value: 'ambient', label: t('medien.audio.ambient') }, { value: 'speech', label: t('medien.audio.speech') }];
const dur = (s) => { const sec = Math.round(s || 0); return sec >= 3600 ? `${Math.floor(sec / 3600)}:${String(Math.floor(sec % 3600 / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}` : `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`; };
const noun = (x) => (x?.media === 'video' ? t('medien.noun.video') : t('medien.noun.photo'));
const DIM_ORDER = ['setting', 'activity', 'role', 'artefact', 'phase', 'method', 'mood', 'industry', 'region', 'keyword'];
const SIZE_KEY = 'fundus-photo-tile';
const OPEN_KEY = 'fundus-media-open';
const DRAG_TYPE = 'application/x-fundus-media';
const PURPOSE_LABEL = { internal: t('medien.usage.internal'), teaching: t('medien.usage.teaching'), external: t('medien.purpose.external') };

async function api(path, body) {
  const r = await fetch(`/api${path}`, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error ?? `HTTP ${r.status}`);
  return d;
}
function hashParams() { return new URLSearchParams((location.hash.split('?')[1]) ?? ''); }

export function render(root, ctx) {
  let alive = true;
  const hp = hashParams();
  const st = {
    q: hp.get('q') ?? '', group: hp.get('f') ?? hp.get('g') ?? '', status: hp.get('s') ?? '', purpose: 'all', people: '', orientation: '', media: hp.get('m') ?? '',
    dims: {}, sort: 'taken', photos: [], total: 0, facets: {}, meta: null, sel: new Set(), last: null,
  };
  try { st.dims = JSON.parse(hp.get('d') || '{}'); } catch { st.dims = {}; }
  const setHash = () => {
    const p = new URLSearchParams();
    if (st.q) p.set('q', st.q);
    if (st.group) p.set(groupById(st.group)?.kind === 'survey' ? 'g' : 'f', st.group);
    if (st.status) p.set('s', st.status);
    if (st.media) p.set('m', st.media);
    if (Object.keys(st.dims).length) p.set('d', JSON.stringify(st.dims));
    const h = `#mediathek${p.toString() ? `?${p}` : ''}`;
    if (location.hash !== h) history.replaceState(null, '', h);
  };

  const info = el('p.small.muted.ph-info');
  const worker = el('p.small.ph-worker');
  const grid = el('div.fg-grid.ph-grid', { role: 'list' });
  const crumb = el('nav.mf-crumb', { 'aria-label': t('medien.folder.path_label'), hidden: true });
  const groupById = (id) => arr(st.meta?.groups).find((g) => String(g.id) === String(id));
  const openSet = (() => { try { return new Set(JSON.parse(localStorage.getItem(OPEN_KEY) || '[]').map(String)); } catch { return new Set(); } })();
  const saveOpen = () => { try { localStorage.setItem(OPEN_KEY, JSON.stringify([...openSet])); } catch { /* privat */ } };
  const selbar = el('div.ph-selbar', { hidden: true });
  const filters = el('aside.ph-filters', { 'aria-label': t('medien.filters.label') });
  const reviewBtn = el('button.btn', { type: 'button' }, t('medien.review.button'));
  const upBtn = el('button.btn.btn--primary', { type: 'button' }, t('medien.upload.button'));
  const size = el('input.ph-size', { type: 'range', min: '120', max: '420', step: '10', 'aria-label': t('medien.size.label') });
  const tilePx = (() => { try { return Number(localStorage.getItem(SIZE_KEY)) || 210; } catch { return 210; } })();
  size.value = String(tilePx);
  const applySize = () => { grid.style.setProperty('--fg-tile', `${size.value}px`); try { localStorage.setItem(SIZE_KEY, size.value); } catch { /* privat */ } };
  size.addEventListener('input', applySize); applySize();

  root.append(pageHead({ title: t('medien.page.title'), accent: t('medien.page.title'), lede: t('medien.page.lede'),
    tools: [reviewBtn, upBtn] }));
  root.append(el('div.ph-layout', filters, el('div.ph-main', el('div.ph-top', info, el('span.fg-tools__grow'), el('label.small.muted.ph-size-l', t('medien.size.prefix'), size)), crumb, worker, selbar, grid)));

  reviewBtn.addEventListener('click', () => { st.status = 'annotated'; st.sort = 'imported'; load().then(() => { if (st.photos.length) openLightbox(0, true); else ctx.toast(t('medien.toast.nothing_to_review')); }); });
  upBtn.addEventListener('click', () => uploadDialog());

  // ---------------------------------------------------------------- Daten
  let seq = 0;
  async function load() {
    const my = ++seq;
    setHash();
    const p = new URLSearchParams({ purpose: st.purpose, limit: '500', sort: st.sort });
    if (st.q) p.set('q', st.q);
    if (st.group) p.set('group', st.group);
    if (st.status) p.set('status', st.status);
    if (st.people) p.set('people', st.people);
    if (st.orientation) p.set('orientation', st.orientation);
    if (st.media) p.set('media', st.media);
    if (Object.keys(st.dims).length) p.set('dims', JSON.stringify(st.dims));
    info.textContent = t('medien.info.loading');
    try {
      const [r, meta] = await Promise.all([api(`/photos?${p}`), api('/photos/meta')]);
      if (my !== seq || !alive) return;
      st.photos = arr(r.photos); st.total = r.total; st.facets = r.facets ?? {}; st.meta = meta;
      for (const id of [...st.sel]) if (!st.photos.some((x) => x.id === id)) st.sel.delete(id);
      draw();
    } catch (e) { if (my === seq) info.textContent = t('medien.info.load_failed', { msg: e.message }); }
  }

  function draw() {
    const m = st.meta ?? {};
    const s = m.stats ?? {};
    info.textContent = t('medien.info.count', { shown: fmt.int(st.total), n: fmt.int(s.n ?? 0), count: s.n ?? 0,
      videos: s.videos ? t('medien.info.videos', { n: fmt.int(s.videos), count: s.videos }) : '',
      first: st.total > st.photos.length ? t('medien.info.first', { n: st.photos.length, count: st.photos.length }) : '' });
    const w = m.worker ?? {};
    worker.replaceChildren(...kids(
      w.pending ? el('span', mark(w.waiting_since ? 'warn' : 'ok'), w.waiting_since
        ? t('medien.worker.waiting', { n: fmt.int(w.pending), count: w.pending, since: w.waiting_since })
        : t('medien.worker.busy', { n: fmt.int(w.pending), count: w.pending })) : null,
      s.annotated ? el('span', t('medien.worker.annotated', { n: fmt.int(s.annotated), count: s.annotated })) : null,
      s.failed ? el('span', mark('crit'), t('medien.worker.failed', { n: fmt.int(s.failed), count: s.failed })) : null));
    reviewBtn.textContent = s.annotated ? t('medien.review.button_count', { n: fmt.int(s.annotated) }) : t('medien.review.button');
    drawFilters();
    drawCrumb();
    drawSelbar();
    clear(grid);
    if (!st.photos.length) {
      grid.append(emptyNote(s.n ? t('medien.empty.no_match') : t('medien.empty.none')));
      return;
    }
    st.photos.forEach((x, i) => grid.append(tile(x, i)));
  }

  function tile(x, i) {
    const sel = st.sel.has(x.id);
    const btn = el('button.fg-tile.ph-tile', { type: 'button', draggable: 'true', 'aria-label': x.title || x.caption || t('medien.tile.label', { noun: noun(x), id: x.id }) });
    btn.addEventListener('dragstart', (e) => {
      const ids = st.sel.has(x.id) ? [...st.sel] : [x.id];
      e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids));
      e.dataTransfer.setData('text/plain', ids.map((i) => `photo:${i}`).join(' '));
      e.dataTransfer.effectAllowed = 'copyMove';
      document.body.classList.add('mf-dragging');
    });
    btn.addEventListener('dragend', () => document.body.classList.remove('mf-dragging'));
    const fig = el('span.fg-tile__img.ph-tile__img', el('img', { src: x.thumb_url, alt: '', loading: 'lazy', decoding: 'async' }));
    if (x.media === 'video') fig.append(el('span.ph-play', { title: x.audio === 'none' ? t('medien.tile.video_mute', { dur: dur(x.duration) }) : t('medien.tile.video', { dur: dur(x.duration) }) }, `▶ ${dur(x.duration)}`));
    if (x.status !== 'confirmed') fig.append(el('span.ph-dot', { class: `ph-dot ph-dot--${x.status}`, title: STATUS[x.status] }));
    if (x.faces === 'yes') fig.append(el('span.ph-face', { title: x.consent === 'yes' ? t('medien.tile.faces_consent') : t('medien.tile.faces') }, x.consent === 'yes' ? '☺✓' : '☺'));
    btn.append(fig, el('span.fg-tile__title.ph-tile__cap', x.title || x.caption || (x.status === 'new' ? t('medien.tile.describing') : '–')));
    btn.addEventListener('click', (e) => { if (e.shiftKey || e.metaKey || e.ctrlKey) { toggleSel(x.id, i, e.shiftKey); return; } openLightbox(i, false); });
    const box = el('input.fg-check__box', { type: 'checkbox', checked: sel, 'aria-label': t('medien.tile.select') });
    box.addEventListener('click', (e) => toggleSel(x.id, i, e.shiftKey, box.checked));
    return el('div.fg-tile-wrap', { role: 'listitem', class: sel ? 'fg-tile-wrap fg-tile-wrap--sel' : 'fg-tile-wrap' },
      btn, el('label.fg-check', { title: t('medien.tile.select_title') }, box));
  }
  function toggleSel(id, i, range, on = !st.sel.has(id)) {
    if (range && st.last !== null) {
      const [a, b] = [Math.min(st.last, i), Math.max(st.last, i)];
      for (let k = a; k <= b; k++) { if (on) st.sel.add(st.photos[k].id); else st.sel.delete(st.photos[k].id); }
    } else if (on) st.sel.add(id); else st.sel.delete(id);
    st.last = i;
    draw();
  }

  // ---------------------------------------------------------------- Filter
  function drawFilters() {
    const m = st.meta ?? {};
    const q = el('input.input.ph-q', { type: 'search', placeholder: t('medien.filters.search_placeholder'), value: st.q, 'aria-label': t('medien.filters.search_label') });
    let tmr;
    q.addEventListener('input', () => { clearTimeout(tmr); tmr = setTimeout(() => { st.q = q.value.trim(); load(); }, 350); });
    const groups = arr(m.groups);
    const surveys = groups.filter((g) => g.kind === 'survey');
    const gsel = el('select.input', { 'aria-label': t('medien.label.survey') },
      el('option', { value: '' }, t('medien.filters.all_surveys')),
      surveys.map((g) => el('option', { value: String(g.id) }, `${g.title} (${g.n})`)));
    gsel.value = groupById(st.group)?.kind === 'survey' ? st.group : '';
    gsel.addEventListener('change', () => { st.group = gsel.value; load(); });
    const tree = folderTree(groups);
    const stat = segmented([{ value: '', label: t('medien.filters.all') }, { value: 'unconfirmed', label: t('medien.filters.unconfirmed') }, { value: 'confirmed', label: t('medien.filters.confirmed') }],
      st.status === 'annotated' ? 'unconfirmed' : st.status, (v) => { st.status = v; st.sort = 'taken'; load(); }, t('medien.label.stage'));
    const purpose = el('select.input', { 'aria-label': t('medien.label.clearance') },
      [['all', t('medien.filters.purpose_all')], ['external', t('medien.filters.purpose_external')], ['teaching', t('medien.filters.purpose_teaching')], ['internal', t('medien.filters.purpose_internal')]].map(([v, l]) => el('option', { value: v }, l)));
    purpose.value = st.purpose;
    purpose.addEventListener('change', () => { st.purpose = purpose.value; load(); });
    const people = segmented([{ value: '', label: t('medien.filters.all') }, { value: 'none', label: t('medien.filters.no_people') }, { value: 'some', label: t('medien.filters.with_people') }], st.people, (v) => { st.people = v; load(); }, t('medien.label.people'));
    const ori = segmented([{ value: '', label: t('medien.filters.all') }, { value: 'landscape', label: t('medien.filters.landscape') }, { value: 'portrait', label: t('medien.filters.portrait') }], st.orientation, (v) => { st.orientation = v; load(); }, t('medien.label.format'));
    const media = segmented([{ value: '', label: t('medien.filters.all') }, { value: 'photo', label: t('medien.filters.photos') }, { value: 'video', label: t('medien.filters.videos') }], st.media, (v) => { st.media = v; load(); }, t('medien.label.medium'));
    const active = Object.entries(st.dims).flatMap(([d, vs]) => vs.map((v) => [d, v]));
    const dims = m.dims ?? {};
    const facetBlocks = DIM_ORDER.filter((d) => st.facets[d] || st.dims[d]).map((d) => {
      const counts = st.facets[d] ?? {};
      const vals = Object.keys(counts);
      for (const v of st.dims[d] ?? []) if (!vals.includes(v)) vals.push(v);
      const lab = (v) => arr(dims[d]?.values).find((o) => o.value === v)?.label ?? v.replace(/-/g, ' ');
      const box = el('details.ph-facet', { open: d !== 'keyword' || (st.dims[d] ?? []).length > 0 },
        el('summary', dims[d]?.label ?? d),
        el('div.ph-chips', vals.slice(0, d === 'keyword' ? 40 : 30).map((v) => {
          const on = (st.dims[d] ?? []).includes(v);
          const b = el('button.ph-chip', { type: 'button', 'aria-pressed': String(on), class: `ph-chip${on ? ' ph-chip--on' : ''}` }, lab(v), el('span.ph-chip__n', String(counts[v] ?? 0)));
          b.addEventListener('click', () => {
            const cur = new Set(st.dims[d] ?? []);
            if (cur.has(v)) cur.delete(v); else cur.add(v);
            if (cur.size) st.dims[d] = [...cur]; else delete st.dims[d];
            load();
          });
          return b;
        })));
      return box;
    });
    const reset = active.length ? el('button.btn.btn--small', { type: 'button' }, t('medien.filters.reset', { n: active.length })) : null;
    reset?.addEventListener('click', () => { st.dims = {}; load(); });
    filters.replaceChildren(q, tree, el('span.label', t('medien.label.survey')), gsel, el('span.label', t('medien.label.medium')), media.el, el('span.label', t('medien.label.stage')), stat.el, el('span.label', t('medien.label.clearance')), purpose,
      el('span.label', t('medien.label.people')), people.el, el('span.label', t('medien.label.format')), ori.el, ...kids(reset), ...facetBlocks);
    if (document.activeElement?.classList?.contains('ph-q')) q.focus();
  }

  // ---------------------------------------------------------------- Ordner
  function folderTree(groups) {
    const folders = groups.filter((g) => g.kind === 'album');
    const kidsOf = new Map();
    for (const g of folders) {
      const k = folders.some((p) => p.id === g.parent_id) ? g.parent_id : null;
      if (!kidsOf.has(k)) kidsOf.set(k, []);
      kidsOf.get(k).push(g);
    }
    for (const a of kidsOf.values()) a.sort((x, y) => collator.compare(x.title, y.title));
    // the selected folder's ancestors stay open
    let cur = groupById(st.group);
    while (cur?.parent_id) { openSet.add(String(cur.parent_id)); cur = groupById(cur.parent_id); }
    const box = el('div.mf-tree', { role: 'tree', 'aria-label': t('medien.label.folders') });
    const add = el('button.btn.btn--ghost.btn--small.mf-add', { type: 'button', title: t('medien.folder.new'), 'aria-label': t('medien.folder.new') }, t('medien.folder.add'));
    add.addEventListener('click', () => createFolder(null));
    const allRow = el('button.mf-row.mf-row--all', { type: 'button', role: 'treeitem', 'aria-selected': String(!st.group) },
      el('span.mf-caret'), el('span.mf-name', t('medien.folder.all')), el('span.mf-n', fmt.int(st.meta?.stats?.n ?? 0)));
    allRow.addEventListener('click', () => { st.group = ''; load(); });
    box.append(el('div.mf-head', el('span.label', t('medien.label.folders')), add), allRow);
    const row = (g, depth) => {
      const children = kidsOf.get(g.id) ?? [];
      const open = openSet.has(String(g.id));
      const on = String(g.id) === String(st.group);
      const caret = el('button.mf-caret', { type: 'button', tabindex: '-1', 'aria-label': open ? t('medien.folder.collapse') : t('medien.folder.expand'), hidden: !children.length }, open ? '▾' : '▸');
      caret.addEventListener('click', (e) => { e.stopPropagation(); if (open) openSet.delete(String(g.id)); else openSet.add(String(g.id)); saveOpen(); drawFilters(); });
      const more = el('button.mf-more', { type: 'button', title: t('medien.folder.actions'), 'aria-label': t('medien.folder.actions_for', { name: g.title }) }, '⋯');
      more.addEventListener('click', (e) => { e.stopPropagation(); openFolderActions(more, g); });
      const shared = arr(g.shared);
      const r = el('div.mf-row', { role: 'treeitem', tabindex: '0', 'aria-selected': String(on), 'aria-expanded': children.length ? String(open) : null,
        class: `mf-row${on ? ' is-on' : ''}`, style: `--mf-depth:${depth}`, title: g.received_from ? t('medien.folder.received_title', { from: g.received_from }) : g.title },
      caret, el('span.mf-ic', { 'aria-hidden': 'true' }, '▢'), el('span.mf-name', g.title),
      g.team ? el('span.mf-badge', { title: t('medien.folder.team_title') }, t('medien.folder.team_badge')) : null,
      g.received_from ? el('span.mf-badge', { title: t('medien.folder.received_copy', { from: g.received_from }) }, t('medien.folder.from', { from: g.received_from })) : null,
      shared.length ? el('span.mf-badge', { title: shared.some((x) => x.last_error) ? t('medien.folder.shared_with_failed', { names: shared.flatMap((x) => x.recipients).join(', ') }) : t('medien.folder.shared_with', { names: shared.flatMap((x) => x.recipients).join(', ') }),
        class: `mf-badge${shared.some((x) => x.last_error) ? ' mf-badge--err' : ''}` }, t('medien.folder.shared')) : null,
      el('span.mf-n', fmt.int(g.n_total ?? g.n)), more);
      r.addEventListener('click', () => { st.group = String(g.id); load(); });
      r.addEventListener('keydown', (e) => {
        if (e.target !== r) return;
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); st.group = String(g.id); load(); }
        if (e.key === 'ArrowRight' && children.length && !open) { openSet.add(String(g.id)); saveOpen(); drawFilters(); }
        if (e.key === 'ArrowLeft' && open) { openSet.delete(String(g.id)); saveOpen(); drawFilters(); }
      });
      r.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes(DRAG_TYPE)) { e.preventDefault(); r.classList.add('is-drop'); } });
      r.addEventListener('dragleave', () => r.classList.remove('is-drop'));
      r.addEventListener('drop', (e) => {
        r.classList.remove('is-drop');
        let ids = [];
        try { ids = JSON.parse(e.dataTransfer.getData(DRAG_TYPE) || '[]'); } catch { ids = []; }
        if (!ids.length) return;
        e.preventDefault();
        const from = groupById(st.group);
        const move = e.altKey && from && from.kind === 'album' && from.id !== g.id;
        bulk(move ? { action: 'group_move', from: from.id, group: g.id } : { action: 'group_add', group: g.id }, ids,
          move ? t('medien.toast.moved_to', { n: ids.length, name: g.title }) : t('medien.toast.put_in', { n: ids.length, name: g.title }));
      });
      box.append(r);
      if (open) children.forEach((c) => row(c, depth + 1));
    };
    (kidsOf.get(null) ?? []).forEach((g) => row(g, 0));
    if (!folders.length) box.append(el('p.small.muted.mf-empty', t('medien.folder.empty')));
    return box;
  }

  function folderPath(id) {
    const out = [];
    let g = groupById(id);
    const seen = new Set();
    while (g && !seen.has(g.id)) { seen.add(g.id); out.unshift(g); g = groupById(g.parent_id); }
    return out;
  }

  function drawCrumb() {
    const g = groupById(st.group);
    crumb.hidden = !g;
    if (!g) { crumb.replaceChildren(); return; }
    const home = el('button.mf-crumb__seg', { type: 'button' }, t('medien.page.title'));
    home.addEventListener('click', () => { st.group = ''; load(); });
    const segs = [home];
    if (g.kind === 'survey') segs.push(el('span.mf-crumb__sep', '/'), el('span.mf-crumb__seg.is-on', t('medien.crumb.survey', { name: g.title })));
    else folderPath(g.id).forEach((x, i, all) => {
      segs.push(el('span.mf-crumb__sep', '/'));
      if (i === all.length - 1) segs.push(el('span.mf-crumb__seg.is-on', x.title));
      else { const b = el('button.mf-crumb__seg', { type: 'button' }, x.title); b.addEventListener('click', () => { st.group = String(x.id); load(); }); segs.push(b); }
    });
    const tools = [];
    if (g.kind === 'album') {
      if (g.received_from) tools.push(el('span.badge', { title: t('medien.folder.received_copy', { from: g.received_from }) }, t('medien.folder.from', { from: g.received_from })));
      if (g.team) tools.push(el('span.badge', { title: t('medien.folder.team_title') }, t('medien.folder.team_badge')));
      if (g.n_removed) tools.push(el('span.small.muted', t('medien.crumb.removed', { n: fmt.int(g.n_removed), count: g.n_removed })));
      const via = folderPath(g.id).slice(0, -1).reverse().find((x) => arr(x.shared).length);
      if (via && !arr(g.shared).length) tools.push(el('span.badge', { title: t('medien.crumb.via_title') }, t('medien.crumb.via', { name: via.title })));
      for (const sh of arr(g.shared)) tools.push(el('span', { class: `badge ${sh.last_error ? 'badge--danger' : 'badge--ok'}`, title: sh.last_error ?? (sh.last_sent_at ? t('medien.crumb.last_sent', { at: sh.last_sent_at }) : t('medien.crumb.not_sent')) },
        t('medien.crumb.shared', { purpose: PURPOSE_LABEL[sh.purpose] ?? sh.purpose, names: sh.recipients.join(', ') })));
      const sub = el('button.btn.btn--small', { type: 'button' }, t('medien.folder.add_sub'));
      sub.addEventListener('click', () => createFolder(g));
      tools.push(sub);
      if (!g.received_from) {
        const share = el('button.btn.btn--small', { type: 'button' }, arr(g.shared).length ? t('medien.folder.share_settings') : t('medien.folder.send'));
        share.addEventListener('click', () => shareFolder(g));
        tools.push(share);
      }
      const more = el('button.btn.btn--small', { type: 'button', 'aria-label': t('medien.folder.actions') }, '⋯');
      more.addEventListener('click', () => openFolderActions(more, g));
      tools.push(more);
    }
    crumb.replaceChildren(el('span.mf-crumb__path', ...segs), el('span.fg-tools__grow'), ...tools);
  }

  function folderActions(g, teams) {
    const shared = arr(g.shared).length;
    const menu = [
      [t('common.action.open'), () => { st.group = String(g.id); load(); }],
      [t('medien.folder.new_sub'), () => createFolder(g)],
      [t('common.action.rename'), () => renameFolder(g)],
      [t('medien.folder.move_to'), () => moveFolder(g)],
      ['—'],
    ];
    if (!g.received_from) {
      menu.push([shared ? t('medien.folder.send_cloud') : t('medien.folder.send'), () => shareFolder(g)]);
      if (teams.length) menu.push(['—']);
    }
    if (teams.length) menu.push([t('medien.team.menu'), () => teamEditDialog(g, teams)]);
    menu.push(['—']);
    if (g.received_from) menu.push([t('medien.folder.unsubscribe_menu'), () => deleteFolder(g), true]);
    else menu.push([t('medien.folder.delete_menu'), () => deleteFolder(g), true]);
    return menu;
  }

  async function openFolderActions(more, g) {
    let teams = [];
    try {
      const st = await teamApi('status');
      teams = arr(st?.teams).filter((tm) => tm && tm.project);
    } catch { /* ohne Team-Liste wird die Team-Kachel nicht angeboten */ }
    openMenu(more, folderActions(g, teams));
  }

  /** Kleiner Dialog „Im Team bearbeiten …“: Projekt des Teams wählen → POST /api/team/media_share {folder, project}. */
  async function teamEditDialog(g, teams) {
    teams = teams ?? [];
    if (!teams.length) {
      try { const st = await teamApi('status'); teams = arr(st?.teams).filter((tm) => tm && tm.project); } catch { teams = []; }
      if (!teams.length) { ctx.toast(t('medien.team.no_project')); return; }
    }
    const dlg = el('dialog.dialog.mf-team', { 'aria-label': t('medien.team.title') });
    const err = el('p.small.rv-err', { role: 'alert' });
    let project = teams[0].project;
    const list = el('div.rv-radios', { role: 'radiogroup', 'aria-label': t('medien.team.project_label') }, teams.map((tm, i) => {
      const id = `mf-team-${i}`;
      const r = el('input', { type: 'radio', name: 'mf-team-project', id, checked: i === 0 });
      r.addEventListener('change', () => { project = tm.project; });
      return el('label.rv-radio', { for: id }, r, el('span', tm.project), el('span.small.muted', t('medien.team.members', { n: arr(tm.members).length })));
    }));
    const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const go = el('button.btn.btn--primary', { type: 'button' }, t('medien.team.title'));
    const finish = () => { dlg.close(); dlg.remove(); };
    cancel.addEventListener('click', finish);
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(); });
    go.addEventListener('click', async () => {
      err.textContent = '';
      go.disabled = true;
      try {
        await teamApi('media_share', { folder: g.id, project });
        ctx.toast(t('medien.team.done', { name: g.title, project }));
        finish();
        await load();
      } catch (e) { err.textContent = e.message; go.disabled = false; }
    });
    dlg.append(el('div.dialog__body',
      el('h3', t('medien.team.title')),
      el('p.small.muted', t('medien.team.text', { name: g.title })),
      list, err,
      el('div.row.dialog__actions', cancel, go)));
    document.body.append(dlg);
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
  }

  async function groupApi(path, body, msg) {
    try { const d = await api(path, body); if (msg) ctx.toast(msg); await load(); return d; } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); return null; }
  }
  async function createFolder(parent) {
    const title = await askText(parent ? t('medien.folder.sub_in', { name: parent.title }) : t('medien.folder.new'), t('medien.folder.name'), '');
    if (!title) return;
    const d = await groupApi('/photo-groups', { kind: 'album', title, parent_id: parent?.id ?? null }, t('medien.toast.folder_created', { name: title }));
    if (d && parent) { openSet.add(String(parent.id)); saveOpen(); drawFilters(); }
  }
  async function renameFolder(g) {
    const title = await askText(t('medien.folder.rename_title'), t('medien.folder.name'), g.title);
    if (title && title !== g.title) groupApi(`/photo-groups/${g.id}`, { action: 'update', title }, t('medien.toast.renamed'));
  }
  async function moveFolder(g) {
    const banned = new Set();
    const walk = (id) => { banned.add(id); arr(st.meta?.groups).filter((x) => x.parent_id === id).forEach((x) => walk(x.id)); };
    walk(g.id);
    const target = await pickFolder(t('medien.folder.move_title', { name: g.title }), (x) => !banned.has(x.id), true);
    if (target === undefined) return;
    groupApi(`/photo-groups/${g.id}`, { action: 'update', parent_id: target }, t('medien.toast.moved'));
  }
  async function deleteFolder(g) {
    const subs = arr(st.meta?.groups).filter((x) => x.parent_id === g.id).length;
    const ok = await confirmDialog({
      title: g.received_from ? t('medien.confirm.unsubscribe_title', { name: g.title }) : t('medien.confirm.delete_title', { name: g.title }),
      text: g.received_from ? t('medien.confirm.unsubscribe_text')
        : subs ? (arr(g.shared).length ? t('medien.confirm.delete_text_subs_shared') : t('medien.confirm.delete_text_subs'))
          : (arr(g.shared).length ? t('medien.confirm.delete_text_shared') : t('medien.confirm.delete_text')),
      confirmLabel: g.received_from ? t('medien.confirm.unsubscribe') : t('common.action.delete'),
    });
    if (!ok) return;
    if (String(st.group) === String(g.id)) st.group = g.parent_id ? String(g.parent_id) : '';
    groupApi(`/photo-groups/${g.id}`, { action: 'delete' }, g.received_from ? t('medien.toast.unsubscribed') : t('medien.toast.folder_deleted'));
  }
  async function shareFolder(g) {
    const r = await openFolderShareDialog({ folder: g, path: folderPath(g.id).map((x) => x.title).join(' / '), ctx });
    if (r) load();
  }
  async function bulk(body, ids, msg) {
    try { await api('/photos/bulk', { ids, ...body }); ctx.toast(msg); await load(); } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); }
  }

  /** Kleiner Eingabedialog (statt prompt()). */
  function askText(title, label, value) {
    return new Promise((resolve) => {
      const dlg = el('dialog.dialog.mf-ask');
      const inp = el('input.input', { type: 'text', value: value ?? '', 'aria-label': label, placeholder: label });
      const ok = el('button.btn.btn--primary', { type: 'button' }, 'OK');
      const no = el('button.btn', { type: 'button' }, t('common.action.cancel'));
      const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
      ok.addEventListener('click', () => done(inp.value.trim() || null));
      no.addEventListener('click', () => done(null));
      inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); done(inp.value.trim() || null); } });
      dlg.addEventListener('cancel', (e) => { e.preventDefault(); done(null); });
      dlg.append(el('div.dialog__body', el('h3', title), el('label.ph-uprow', el('span.label', label), inp), el('div.row.dialog__actions', no, ok)));
      document.body.append(dlg);
      dlg.showModal();
      inp.select();
    });
  }

  /** Ordner wählen: Liste mit Einrückung; allowTop: „oberste Ebene“ (null). undefined = abgebrochen. */
  function pickFolder(title, allow, allowTop) {
    return new Promise((resolve) => {
      const dlg = el('dialog.dialog.mf-pick');
      const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
      const list = el('div.mf-picklist', { role: 'listbox' });
      if (allowTop) { const b = el('button.mf-pick', { type: 'button' }, t('medien.folder.top_level')); b.addEventListener('click', () => done(null)); list.append(b); }
      for (const [g, depth] of foldersFlat()) {
        const b = el('button.mf-pick', { type: 'button', disabled: !allow(g), style: `--mf-depth:${depth}` }, g.title);
        b.addEventListener('click', () => done(g.id));
        list.append(b);
      }
      const no = el('button.btn', { type: 'button' }, t('common.action.cancel'));
      no.addEventListener('click', () => done(undefined));
      dlg.addEventListener('cancel', (e) => { e.preventDefault(); done(undefined); });
      dlg.append(el('div.dialog__body', el('h3', title), list, el('div.row.dialog__actions', no)));
      document.body.append(dlg);
      dlg.showModal();
    });
  }

  /** Alle Ordner in Baumreihenfolge: [[g, Tiefe], …]. */
  function foldersFlat() {
    const folders = arr(st.meta?.groups).filter((g) => g.kind === 'album');
    const ids = new Set(folders.map((g) => g.id));
    const out = [];
    const walk = (pid, depth) => folders.filter((g) => (ids.has(g.parent_id) ? g.parent_id : null) === pid)
      .sort((a, b) => collator.compare(a.title, b.title))
      .forEach((g) => { out.push([g, depth]); walk(g.id, depth + 1); });
    walk(null, 0);
    return out;
  }

  // ---------------------------------------------------------------- Mehrfachauswahl
  function drawSelbar() {
    const n = st.sel.size;
    selbar.hidden = !n;
    if (!n) { selbar.replaceChildren(); return; }
    const ids = [...st.sel];
    const run = async (body, msg) => {
      try { await api('/photos/bulk', { ids, ...body }); ctx.toast(msg); await load(); } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); }
    };
    const addTag = tagInput(async (d, v) => run({ action: 'tag', tags: { add: [{ dim: d, value: v }] } }, t('medien.toast.tag_set', { n })));
    const confirmB = el('button.btn', { type: 'button' }, t('medien.sel.confirm'));
    confirmB.addEventListener('click', () => run({ action: 'confirm' }, t('medien.toast.confirmed', { n })));
    const cur = groupById(st.group);
    const album = el('select.input', { 'aria-label': t('medien.sel.to_folder') }, el('option', { value: '' }, t('medien.sel.to_folder_option')),
      el('optgroup', { label: t('medien.label.folders') }, foldersFlat().map(([g, depth]) => el('option', { value: String(g.id) }, `${'\u2003'.repeat(depth)}${g.title}`))),
      el('option', { value: 'new' }, t('medien.sel.new_folder')),
      arr(st.meta?.groups).some((g) => g.kind === 'survey') ? el('optgroup', { label: t('medien.label.survey') }, arr(st.meta?.groups).filter((g) => g.kind === 'survey').map((g) => el('option', { value: String(g.id) }, g.title))) : null);
    album.addEventListener('change', async () => {
      if (album.value === 'new') {
        const title = await askText(t('medien.folder.new'), t('medien.folder.name'), '');
        if (title) await run({ action: 'group_add', group: { kind: 'album', title } }, t('medien.toast.folder_created_with', { name: title, n }));
      } else if (album.value) await run({ action: 'group_add', group: Number(album.value) }, t('medien.toast.put_in_sel', { n, name: groupById(album.value)?.title ?? t('medien.sel.folder_fallback') }));
      album.value = '';
    });
    const hasSub = cur && arr(st.meta?.groups).some((g) => g.parent_id === cur.id);
    const out = cur && cur.kind === 'album' && !hasSub ? el('button.btn', { type: 'button', title: t('medien.sel.remove_title') }, t('medien.sel.remove')) : null;
    out?.addEventListener('click', () => run({ action: 'group_remove', group: cur.id }, t('medien.toast.removed_from', { n, name: cur.title })));
    const rights = el('select.input', { 'aria-label': t('medien.sel.rights') }, el('option', { value: '' }, t('medien.sel.rights_option')),
      el('optgroup', { label: t('medien.label.consent') }, CONSENT.map((o) => el('option', { value: `consent:${o.value}` }, t('medien.sel.consent_opt', { label: o.label })))),
      el('optgroup', { label: t('medien.label.usage') }, USAGE.map((o) => el('option', { value: `usage:${o.value}` }, t('medien.sel.usage_opt', { label: o.label })))));
    rights.addEventListener('change', async () => {
      const [k, v] = rights.value.split(':');
      if (k) await run({ action: 'update', changes: { [k]: v } }, t('medien.toast.rights_set', { n }));
      rights.value = '';
    });
    const again = el('button.btn', { type: 'button' }, t('medien.action.reannotate'));
    again.addEventListener('click', () => run({ action: 'reannotate' }, t('medien.toast.queued', { n })));
    const hide = el('button.btn', { type: 'button' }, t('medien.action.hide'));
    hide.addEventListener('click', async () => {
      if (await confirmDialog({ title: t('medien.confirm.hide_many_title', { n }), text: t('medien.confirm.hide_many_text'), confirmLabel: t('medien.action.hide') }))
        run({ action: 'remove' }, t('medien.toast.hidden_many', { n }));
    });
    const none = el('button.btn.btn--small', { type: 'button' }, t('medien.sel.clear'));
    none.addEventListener('click', () => { st.sel.clear(); draw(); });
    const all = el('button.btn.btn--small', { type: 'button' }, t('medien.sel.all'));
    all.addEventListener('click', () => { st.photos.forEach((x) => st.sel.add(x.id)); draw(); });
    selbar.replaceChildren(...kids(el('strong', t('medien.sel.count', { n })), all, none, addTag, confirmB, album, out, rights, again, hide));
  }

  /** Feld „Schlagwort hinzufügen“: Dimension wählen, Wert tippen (Vorschläge aus dem Vokabular). */
  function tagInput(onAdd) {
    const dims = st.meta?.dims ?? {};
    const dsel = el('select.input.ph-tag__dim', { 'aria-label': t('medien.tag.dimension') }, DIM_ORDER.map((d) => el('option', { value: d }, dims[d]?.label ?? d)));
    dsel.value = 'keyword';
    const listId = `ph-dl-${Math.random().toString(36).slice(2)}`;
    const list = el('datalist', { id: listId });
    const fill = () => list.replaceChildren(...arr(dims[dsel.value]?.values).map((o) => el('option', { value: o.label }, o.value)));
    fill();
    dsel.addEventListener('change', fill);
    const inp = el('input.input.ph-tag__val', { type: 'text', placeholder: t('medien.tag.placeholder'), list: listId, 'aria-label': t('medien.tag.placeholder') });
    const go = el('button.btn', { type: 'button' }, '+');
    const submit = () => {
      const raw = inp.value.trim();
      if (!raw) return;
      const hit = arr(dims[dsel.value]?.values).find((o) => o.label.toLowerCase() === raw.toLowerCase() || o.value === raw);
      if (!hit && dims[dsel.value] && !dims[dsel.value].open) { ctx.toast(t('medien.toast.tag_unknown', { raw, dim: dims[dsel.value].label }), 5000); return; }
      onAdd(dsel.value, hit?.value ?? raw);
      inp.value = '';
    };
    go.addEventListener('click', submit);
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
    return el('span.ph-tag', dsel, inp, list, go);
  }

  // ---------------------------------------------------------------- Grossansicht
  function openLightbox(start, review) {
    document.querySelector('dialog.fg-lightbox')?.remove();
    let i = start;
    let changed = false;
    const list = st.photos;
    const dlg = el('dialog.fg-lightbox.ph-lightbox', { 'aria-label': t('medien.lightbox.label') });
    const img = el('img.fg-lb__img', { alt: '' });
    const vid = el('video.fg-lb__img.ph-video', { controls: true, playsinline: true, preload: 'metadata', hidden: true });
    const side = el('div.fg-lb__side');
    const prev = el('button.btn.fg-lb__nav', { type: 'button', 'aria-label': t('medien.lightbox.prev') }, '←');
    const next = el('button.btn.fg-lb__nav', { type: 'button', 'aria-label': t('medien.lightbox.next') }, '→');
    const close = el('button.btn.fg-lb__close', { type: 'button', 'aria-label': t('common.action.close') }, '✕');
    const pos = el('span.small.muted');
    const fs = fullscreenToggle(dlg, 'fg-lightbox--full');
    const frame = el('div.fg-lb__frame', img, vid);
    fs.corner(frame, img);
    dlg.append(el('div.fg-lb', el('div.fg-lb__bar', prev, pos, next, review ? el('span.badge', t('medien.review.button')) : null, el('span.fg-tools__grow'), fs, close),
      el('div.fg-lb__main', el('div.fg-lb__stage', frame), side)));
    let my = 0;

    async function save(body, msg) {
      const x = list[i];
      try {
        const d = await api(`/photos/${x.id}`, body);
        changed = true;
        Object.assign(x, { title: d.title, caption: d.caption, status: d.status, consent: d.consent, usage: d.usage, faces: d.faces, cleared_for: d.cleared_for });
        if (msg) ctx.toast(msg);
        showDetail(d);
        return d;
      } catch (e) { ctx.toast(t('common.error.not_saved', { msg: e.message }), 5000); return null; }
    }

    function show() {
      const x = list[i];
      pos.textContent = `${i + 1} / ${list.length}`;
      prev.disabled = i === 0; next.disabled = i === list.length - 1;
      vid.pause();
      if (x.media === 'video') {
        img.hidden = true; vid.hidden = false; vid.poster = x.view_url; vid.src = x.video_url;
      } else {
        vid.hidden = true; vid.removeAttribute('src'); vid.load(); img.hidden = false;
        img.src = x.view_url; img.alt = x.alt_en || x.caption || '';
      }
      side.replaceChildren(el('p.small.muted', t('medien.lightbox.loading')));
      const k = ++my;
      api(`/photos/${x.id}`).then((d) => { if (k === my) showDetail(d); }).catch((e) => side.replaceChildren(el('p.small', t('common.error.not_loadable', { msg: e.message }))));
    }

    function showDetail(d) {
      const byDim = {};
      for (const tg of arr(d.tags)) (byDim[tg.dim] ??= []).push(tg);
      const rejected = arr(d.tags).filter((tg) => tg.state === 'rejected');
      const chips = DIM_ORDER.filter((dm) => arr(byDim[dm]).some((tg) => tg.state !== 'rejected')).map((dm) => el('div.ph-dimrow',
        el('span.ph-dimrow__label', st.meta?.dims?.[dm]?.label ?? dm),
        el('span.ph-chips', arr(byDim[dm]).filter((tg) => tg.state !== 'rejected').map((tg) => {
          const proposed = tg.state === 'proposed';
          const c = el('span.ph-tagchip', { class: `ph-tagchip ph-tagchip--${proposed ? 'proposed' : tg.source}`,
            title: proposed ? t('medien.tag.proposed') : tg.source === 'own' ? t('medien.tag.own') : t('medien.tag.accepted') }, tg.label);
          if (proposed) {
            const ok = el('button.ph-tagchip__b', { type: 'button', 'aria-label': t('medien.tag.confirm_label', { label: tg.label }), title: t('medien.tag.confirm') }, '✓');
            ok.addEventListener('click', () => save({ tags: { confirm: [{ dim: tg.dim, value: tg.value }] } }));
            c.append(ok);
          }
          const no = el('button.ph-tagchip__b', { type: 'button', 'aria-label': t('medien.tag.remove_label', { label: tg.label }), title: proposed || tg.source === 'llm' ? t('medien.tag.reject') : t('medien.tag.remove') }, '✕');
          no.addEventListener('click', () => save({ tags: { reject: [{ dim: tg.dim, value: tg.value }] } }));
          c.append(no);
          return c;
        }))));
      const ann = d.annotation ?? {};
      const cl = CLEARED[d.cleared_for] ?? ['unknown', d.cleared_for];
      const rightsSeg = (opts, val, key, label) => segmented(opts, val, (v) => save({ [key]: v }, t('medien.toast.saved')), label).el;
      const field = (key, label, multi) => {
        const f = el(multi ? 'textarea.input.ph-field' : 'input.input.ph-field', { 'aria-label': label, placeholder: label, rows: multi ? 3 : undefined });
        f.value = d[key] ?? '';
        f.addEventListener('change', () => save({ [key]: f.value }, t('medien.toast.field_saved', { label })));
        return f;
      };
      const actions = el('div.row.fg-lb__links');
      const conf = el('button.btn.btn--primary', { type: 'button', title: 'Enter' }, review ? t('medien.lightbox.confirm_next') : d.status === 'confirmed' ? t('medien.lightbox.confirmed') : t('medien.lightbox.confirm'));
      conf.disabled = d.status === 'new';
      conf.addEventListener('click', confirmAndNext);
      const again = el('button.btn', { type: 'button' }, t('medien.action.reannotate'));
      again.addEventListener('click', () => save({ action: 'reannotate' }, t('medien.toast.requeued')));
      const hide = el('button.btn', { type: 'button' }, t('medien.action.hide'));
      hide.addEventListener('click', async () => {
        if (await confirmDialog({ title: t('medien.confirm.hide_title'), text: t('medien.confirm.hide_text'), confirmLabel: t('medien.action.hide') })) {
          await save({ action: 'remove' }, t('medien.toast.hidden')); dlg.close();
        }
      });
      actions.append(conf, again, el('a.btn', { href: d.original_url, download: '' }, t('medien.lightbox.original')),
        d.media === 'video' ? el('a.btn', { href: d.video_url, download: '' }, 'MP4 (1080p)') : null, d.raw_url ? el('a.btn', { href: d.raw_url, download: '' }, 'RAW') : null, hide);
      const textBlock = (label, text, extra) => (text ? el('div.ph-text', el('span.label', label), el('p.small', text), extra ?? null) : null);
      side.replaceChildren(...kids(
        el('div.ph-titlebar', field('title', t('medien.field.title')), el('span.small.muted', d.ref ?? `photo:${d.id}`)),
        el('p.small', mark(d.status === 'confirmed' ? 'ok' : d.status === 'failed' ? 'crit' : 'warn'), ` ${STATUS[d.status] ?? d.status}`,
          d.error ? el('span.muted', ` – ${d.error}`) : null),
        textBlock(t('medien.field.caption'), d.caption),
        textBlock(t('medien.field.interpretation'), d.interpretation),
        el('div.ph-text', el('span.label', t('medien.field.note')), field('note', t('medien.field.note_placeholder'), true)),
        el('div.ph-tags', el('span.label', t('medien.field.tags')), ...chips,
          tagInput((dm, v) => save({ tags: { add: [{ dim: dm, value: v }] } })),
          rejected.length ? el('details.small.muted', el('summary', t('medien.tag.rejected_count', { n: rejected.length })), rejected.map((tg) => {
            const b = el('button.ph-chip', { type: 'button', title: t('medien.tag.restore') }, `${tg.label} ↺`);
            b.addEventListener('click', () => save({ tags: { confirm: [{ dim: tg.dim, value: tg.value }] } }));
            return b;
          })) : null),
        el('div.fg-lb__share.ph-rights', el('span.label', t('medien.field.rights')),
          el('p.small', mark(cl[0]), ` ${cl[1]}`),
          el('span.small.muted', t('medien.rights.consent_hint')), rightsSeg(CONSENT, d.consent, 'consent', t('medien.label.consent')),
          el('span.small.muted', t('medien.rights.usage_hint')), rightsSeg(USAGE, d.usage, 'usage', t('medien.label.usage')),
          el('span.small.muted', d.annotation?.faces_by === 'llm' && d.faces !== 'unknown' ? t('medien.rights.faces_llm') : t('medien.rights.faces')), rightsSeg(FACES, d.faces, 'faces', t('medien.label.faces')),
          d.media === 'video' ? el('span.small.muted', t('medien.rights.audio_hint')) : null,
          d.media === 'video' ? rightsSeg(AUDIO, d.audio, 'audio', t('medien.label.audio')) : null,
          d.media === 'video' && d.sound_cleared_for !== d.cleared_for ? el('p.small', mark('warn'), t('medien.rights.sound_limited', { what: CLEARED[d.sound_cleared_for]?.[1] ?? d.sound_cleared_for })) : null),
        d.received_from ? el('p.small', mark('warn'), d.received_at ? t('medien.rights.received_at', { from: d.received_from, date: fmt.date(d.received_at.replace(' ', 'T')) }) : t('medien.rights.received', { from: d.received_from })) : null,
        el('div.ph-groups', el('span.label', t('medien.field.groups')), el('div.ph-chips', arr(d.groups).filter((g) => !g.removed_by_sender).map((g) => {
          const c = el('span.ph-tagchip.ph-tagchip--own', { title: g.received_from ? t('medien.folder.received_copy', { from: g.received_from }) : '' }, g.kind === 'survey' ? t('medien.crumb.survey', { name: g.path || g.title }) : `${g.path || g.title}`);
          const x = el('button.ph-tagchip__b', { type: 'button', title: t('medien.groups.remove_title'), 'aria-label': t('medien.groups.remove_label', { name: g.title }) }, '✕');
          x.addEventListener('click', async () => { try { await api('/photos/bulk', { ids: [d.id], action: 'group_remove', group: g.id }); changed = true; st.meta = await api('/photos/meta'); show(); } catch (e) { ctx.toast(e.message, 5000); } });
          c.append(x);
          return c;
        }), groupPicker(d))),
        dl([[t('medien.meta.taken'), d.taken_at ? fmt.dateTime(d.taken_at.replace(' ', 'T')) : null], [t('medien.meta.place'), field('place', t('medien.meta.place'))], [t('medien.meta.camera'), d.camera ?? null],
          [t('medien.meta.duration'), d.media === 'video' ? `${dur(d.duration)}${d.fps ? ` · ${d.fps} fps` : ''}` : null],
          [t('medien.meta.size'), `${d.width} × ${d.height} px`], [t('medien.meta.copy_space'), ann.copy_space && ann.copy_space !== 'none' ? { left: t('medien.copy_space.left'), right: t('medien.copy_space.right'), top: t('medien.copy_space.top'), bottom: t('medien.copy_space.bottom') }[ann.copy_space] : t('medien.copy_space.hardly')],
          [t('medien.meta.text_visible'), arr(ann.text_visible).join(' · ') || null], [t('medien.meta.credit'), field('credit', t('medien.meta.credit'))],
          [t('medien.meta.file'), d.orig_name ?? null], [t('medien.meta.origin'), d.source_path ?? null],
          [t('medien.meta.annotated'), d.annotated_at ? `${fmt.dateTime(d.annotated_at.replace(' ', 'T'))} · ${ann.model ?? ''}` : null]]),
        arr(d.uses).length ? el('div.ph-text', el('span.label', t('medien.field.uses')), el('ul.small', arr(d.uses).map((u) => el('li', u.title || u.ref || t('medien.uses.slide', { id: u.exhibit_id }), u.project ? ` (${u.project})` : '', ` · ${fmt.date(u.used_at?.replace(' ', 'T'))}`)))) : null,
        arr(d.similar).length ? el('div.ph-text', el('span.label', t('medien.field.similar')), el('div.ph-similar', arr(d.similar).map((s) => {
          const b = el('button.ph-sim', { type: 'button', title: `photo:${s.id}` }, el('img', { src: s.thumb_url, alt: '' }));
          b.addEventListener('click', () => { const j = list.findIndex((y) => y.id === s.id); if (j >= 0) { i = j; show(); } else ctx.toast(t('medien.toast.not_in_selection')); });
          return b;
        }))) : null,
        actions));
    }

    function groupPicker(d) {
      const have = new Set(arr(d.groups).map((g) => g.id));
      const sel = el('select.input.ph-gsel', { 'aria-label': t('medien.sel.to_folder') }, el('option', { value: '' }, t('medien.folder.add')),
        foldersFlat().filter(([g]) => !have.has(g.id)).map(([g, depth]) => el('option', { value: String(g.id) }, `${'\u2003'.repeat(depth)}${g.title}`)),
        el('option', { value: 'new' }, t('medien.sel.new_folder')));
      sel.addEventListener('change', async () => {
        let group = sel.value === 'new' ? null : Number(sel.value);
        if (sel.value === 'new') { const name = await askText(t('medien.folder.new'), t('medien.folder.name'), ''); if (!name) { sel.value = ''; return; } group = { kind: 'album', title: name }; }
        try { await api('/photos/bulk', { ids: [d.id], action: 'group_add', group }); changed = true; st.meta = await api('/photos/meta'); show(); } catch (e) { ctx.toast(e.message, 5000); }
      });
      return sel;
    }

    async function confirmAndNext() {
      const x = list[i];
      if (x.status === 'new') return;
      const d = await save({ action: 'confirm' });
      if (!d) return;
      if (review || i < list.length - 1) { if (i < list.length - 1) { i += 1; show(); } else { ctx.toast(t('medien.toast.review_done')); dlg.close(); } }
    }

    const go = (k) => { const j = i + k; if (j >= 0 && j < list.length) { i = j; show(); } };
    prev.addEventListener('click', () => go(-1));
    next.addEventListener('click', () => go(1));
    close.addEventListener('click', () => dlg.close());
    dlg.addEventListener('close', () => { vid.pause(); dlg.remove(); if (changed && alive) load(); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
    dialogKeys(dlg, (e) => {   // am Dokument: auch wenn Safari den Fokus aus dem Dialog nimmt
      if (e.target.closest?.('.seg, input, textarea, select, video, [contenteditable]') || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
      if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
      if (e.key === 'Enter' && !e.target.closest('button, a')) { e.preventDefault(); confirmAndNext(); }
    });
    let touch = null;
    frame.parentElement.addEventListener('touchstart', (e) => { touch = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() } : null; }, { passive: true });
    frame.parentElement.addEventListener('touchmove', (e) => { if (e.touches.length > 1) touch = null; }, { passive: true });
    frame.parentElement.addEventListener('touchend', (e) => {
      if (!touch || window.visualViewport?.scale > 1.05) { touch = null; return; }
      const tc = e.changedTouches[0], dx = tc.clientX - touch.x, dy = tc.clientY - touch.y;
      if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy) && Date.now() - touch.t < 800) go(dx < 0 ? 1 : -1);
      touch = null;
    }, { passive: true });
    document.body.append(dlg);
    dlg.showModal();
    show();
    close.focus();
  }

  // ---------------------------------------------------------------- Hochladen
  function uploadDialog() {
    const dlg = el('dialog.dialog.ph-upload');
    const files = el('input', { type: 'file', multiple: true, accept: 'image/*,video/*,.heic,.heif,.dng,.cr2,.cr3,.nef,.arw,.raf,.orf,.rw2,.pef,.srw,.mov,.mp4,.m4v,.mkv,.mts,.m2ts,.avi,.webm,.pptx,.docx,.key,.pdf' });
    const groups = arr(st.meta?.groups).filter((g) => g.kind === 'survey');
    const survey = el('input.input', { type: 'text', list: 'ph-surveys', placeholder: t('medien.upload.survey_placeholder') });
    const sl = el('datalist', { id: 'ph-surveys' }, groups.map((g) => el('option', { value: g.title })));
    const project = el('input.input', { type: 'text', placeholder: t('medien.upload.project_placeholder') });
    const period = el('input.input', { type: 'text', placeholder: t('medien.upload.period_placeholder') });
    const place = el('input.input', { type: 'text', placeholder: t('medien.upload.place_placeholder') });
    const note = el('textarea.input', { rows: 2, placeholder: t('medien.upload.note_placeholder') });
    let consent = 'yes', usage = 'publication';   // Falk, 28.10.2026: alles Hochgeladene darf öffentlich verwendet werden
    const cSeg = segmented(CONSENT, consent, (v) => { consent = v; }, t('medien.label.consent'));
    const uSeg = segmented(USAGE, usage, (v) => { usage = v; }, t('medien.label.usage'));
    const bar = el('progress.ph-progress', { max: 100, value: 0, hidden: true });
    const msg = el('p.small.muted', t('medien.upload.hint'));
    const ok = el('button.btn.btn--primary', { type: 'button' }, t('medien.upload.submit'));
    const cancel = el('button.btn', { type: 'button' }, t('common.action.close'));
    const row = (label, ...c) => el('label.ph-uprow', el('span.label', label), ...c);
    dlg.append(el('div.dialog__body', el('h3', t('medien.upload.title')), row(t('medien.upload.files'), files), row(t('medien.upload.survey'), survey, sl),
      el('div.ph-upgrid', row(t('medien.upload.project'), project), row(t('medien.upload.period'), period), row(t('medien.meta.place'), place)), row(t('medien.upload.note'), note),
      row(t('medien.upload.consent'), cSeg.el), row(t('medien.rights.usage_hint'), uSeg.el), msg, bar, el('div.row.dialog__actions', cancel, ok)));
    cancel.addEventListener('click', () => { dlg.close(); dlg.remove(); });
    ok.addEventListener('click', () => {
      if (!files.files.length) { msg.textContent = t('medien.upload.no_files'); return; }
      const fd = new FormData();
      for (const f of files.files) fd.append('files', f, f.name);
      for (const [k, v] of [['survey', survey.value], ['project', project.value], ['period', period.value], ['place', place.value], ['note', note.value], ['consent', consent], ['usage', usage]])
        if (v?.trim()) fd.append(k, v.trim());
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/photos/upload');
      bar.hidden = false; ok.disabled = true;
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) { bar.value = Math.round((e.loaded / e.total) * 100); msg.textContent = t('medien.upload.progress', { pct: bar.value }); } };
      xhr.upload.onload = () => { msg.textContent = t('medien.upload.processing'); };
      xhr.onload = () => {
        ok.disabled = false;
        let d = {};
        try { d = JSON.parse(xhr.responseText); } catch { /* leer */ }
        if (xhr.status !== 200) { msg.textContent = t('common.error.failed', { msg: d.error ?? xhr.status }); return; }
        msg.textContent = t('medien.upload.result', { imported: d.imported, duplicates: d.duplicates,
          failed: d.failed?.length ? t('medien.upload.result_failed', { n: d.failed.length, files: d.failed.map((f) => f.file.split('/').pop()).join(', ') }) : '',
          next: d.imported ? t('medien.upload.result_next') : '' });
        if (d.survey) st.group = String(d.survey);
        load();
      };
      xhr.onerror = () => { ok.disabled = false; msg.textContent = t('medien.upload.conn_failed'); };
      xhr.send(fd);
    });
    document.body.append(dlg);
    dlg.showModal();
  }

  load();
  // solange das Modell arbeitet: Stand alle 20 s nachladen (nur wenn keine Grossansicht offen ist)
  const timer = setInterval(() => {
    if (!alive || document.querySelector('dialog[open]') || document.hidden) return;
    if (st.meta?.worker?.pending) load();
  }, 20000);
  return () => { alive = false; clearInterval(timer); document.querySelector('dialog.fg-lightbox')?.remove(); };
}
