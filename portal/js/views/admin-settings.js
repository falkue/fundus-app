/**
 * Verwaltung: Einstellungen (Reiter Lokales Modell, Gemini, Allgemein) und System – fundus/admin.py.
 * - GET /api/admin/settings: Felder je Gruppe mit Wert, Herkunft (Standard, Konfiguration, Umgebung = gesperrt) und
 *   bei API-Schlüsseln nur „hinterlegt ja/nein“ – der Schlüssel selbst kommt nie zurück.
 * - POST /api/admin/settings {changes}: nur geänderte Felder; leer = zurück zum Standard bzw. Schlüssel löschen.
 * - POST /api/admin/test/llm|gemini {draft}: testet die Werte im Formular (auch ungespeichert), ändert nichts.
 * - GET /api/admin/system: Version, Server, Datenbank, Speicher, Ordner, Zeitpläne, Bestände.
 * - GET /api/admin/logs?limit=30: die letzten Warnungen und Fehler des Servers (fundus/log.py) im Reiter System.
 */
// i18n: done
import { t } from '../lib/i18n.js';
import { el, card, badge, emptyNote, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { updateCard } from './update-ui.js';

async function api(path, body) {
  const r = await fetch(`/api/admin/${path}`, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

// Vorlagen für das Sprachmodell: füllen die Felder, gespeichert wird erst mit „Speichern“. Modellnamen beim Anbieter prüfen.
const PRESETS = [
  { id: 'vllm', label: t('admin.preset.vllm'), values: { llm_enabled: true, llm_api: 'openai', llm_url: 'http://127.0.0.1:8001/v1', llm_embed_url: 'http://127.0.0.1:8002/v1', llm_no_think: true } },
  { id: 'ollama', label: t('admin.preset.ollama'), values: { llm_enabled: true, llm_api: 'ollama', llm_url: 'http://localhost:11434', llm_embed_url: '', llm_no_think: false } },
  { id: 'lmstudio', label: t('admin.preset.lmstudio'), values: { llm_enabled: true, llm_api: 'openai', llm_url: 'http://localhost:1234/v1', llm_embed_url: '', llm_no_think: false } },
  { id: 'openai', label: t('admin.preset.openai'), values: { llm_enabled: true, llm_api: 'openai', llm_url: 'https://api.openai.com/v1', llm_embed_url: '', llm_no_think: false, llm_priority: '',
    llm_model_text: 'gpt-4.1-mini', llm_model_vision: 'gpt-4.1-mini', llm_model_embed: 'text-embedding-3-large' } },
  { id: 'other', label: t('admin.preset.other'), values: { llm_enabled: true, llm_api: 'openai', llm_no_think: false, llm_priority: '' } },
  { id: 'off', label: t('admin.preset.off'), values: { llm_enabled: false } },
];

/** true, wenn die Adresse nicht auf diesem Rechner, im lokalen Netz oder im Tailnet liegt. */
function isExternal(url) {
  try {
    const h = new URL(url).hostname.replace(/^\[|\]$/g, '');
    if (h === 'localhost' || h === '::1' || h.endsWith('.local') || h.endsWith('.ts.net') || !h.includes('.')) return false;
    const m = h.match(/^(\d+)\.(\d+)\.\d+\.\d+$/);
    if (!m) return true;
    const [a, b] = [Number(m[1]), Number(m[2])];
    return !(a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 100 && b >= 64 && b <= 127));
  } catch { return false; }
}

const ORIGIN = (f) => {
  if (f.locked) return badge(t('admin.origin.env', { name: f.origin.slice(4) }), 'warn');
  if (f.kind === 'secret') return f.is_set ? badge(t('admin.origin.set'), 'ok') : badge(t('admin.origin.not_set'));
  if (f.origin === 'default') return badge(t('admin.origin.default'));
  return badge(t('admin.origin.configured'), 'accent');
};

function restartNote(keys, labels) {
  if (!keys?.length) return null;
  return el('div.alert.alert--warn.ad-restart', el('strong', t('admin.restart.label')),
    t('admin.restart.text', { fields: keys.map((k) => labels[k] ?? k).join(', ') }));
}

/** Formular einer Gruppe (llm | gemini | general). Gibt die Aufräumfunktion zurück. */
export function renderSettings(root, ctx, groupId) {
  let alive = true;
  let data = null;
  let served = [];          // Modelle, die der Server beim letzten Test angeboten hat (Vorschläge)
  const box = el('div');
  root.append(box);

  async function load() {
    try {
      data = await api('settings');
      if (alive) draw();
    } catch (e) { box.replaceChildren(el('div.alert.alert--error', t('admin.settings.load_failed', { msg: e.message }))); }
  }

  function draw() {
    const g = data.groups.find((x) => x.id === groupId);
    const labels = Object.fromEntries(data.groups.flatMap((x) => x.fields.map((f) => [f.key, f.label])));
    const controls = new Map();   // key → {get(), initial, f}
    const save = el('button.btn.btn--primary', { type: 'submit', disabled: true }, t('common.action.save'));
    const reset = el('button.btn', { type: 'button', disabled: true }, t('admin.settings.discard'));
    const dirtyNote = el('span.small.muted.ad-dirty');
    const listId = `ad-models-${groupId}`;
    const datalist = el('datalist', { id: listId }, served.map((m) => el('option', { value: m })));

    function changes() {
      const out = {};
      controls.forEach((c, key) => { const v = c.get(); if (v !== c.initial) out[key] = v; });
      return out;
    }
    function refresh() {
      const n = Object.keys(changes()).length;
      save.disabled = n === 0; reset.disabled = n === 0;
      dirtyNote.textContent = n ? t('admin.settings.unsaved', { n, count: n }) : '';
      controls.forEach((c) => c.row.classList.toggle('is-dirty', c.get() !== c.initial));
    }

    const rows = g.fields.map((f) => {
      const id = `ad-${f.key}`;
      let input, get;
      const extra = [];
      if (f.kind === 'bool') {
        input = el('input', { type: 'checkbox', id, checked: !!f.value, role: 'switch', disabled: f.locked });
        get = () => input.checked;
      } else if (f.kind === 'select') {
        input = el('select.input', { id, disabled: f.locked }, f.options.map((o) => el('option', { value: o.value, selected: o.value === f.value }, o.label)));
        get = () => input.value;
      } else if (f.kind === 'secret') {
        input = el('input.input', { type: 'password', id, autocomplete: 'off', spellcheck: 'false', disabled: f.locked,
          placeholder: f.is_set ? t('admin.settings.secret_placeholder') : t('admin.origin.not_set') });
        let remove = false;
        get = () => (remove ? '' : (input.value.trim() ? input.value.trim() : null));
        if (f.is_set && !f.locked) {
          const del = el('button.btn.btn--small', { type: 'button' }, t('admin.settings.remove'));
          del.addEventListener('click', async () => {
            if (!await confirmDialog({ title: t('admin.settings.remove_title', { label: f.label }), text: t('admin.settings.remove_text'), confirmLabel: t('admin.settings.remove') })) return;
            remove = true; input.value = ''; input.disabled = true; input.placeholder = t('admin.settings.removed_on_save'); refresh();
          });
          extra.push(del);
        }
      } else {
        const attrs = { id, type: f.kind === 'int' ? 'number' : (f.kind === 'url' ? 'url' : 'text'), disabled: f.locked, spellcheck: 'false',
          value: f.value ?? '', placeholder: f.placeholder ?? (f.default != null && f.default !== '' ? String(f.default) : '') };
        if (f.kind === 'int') Object.assign(attrs, { min: f.min, max: f.max, step: 1 });
        if (f.models) attrs.list = listId;
        input = el(`input.input${f.kind === 'int' ? '.input--num' : ''}`, attrs);
        get = () => input.value.trim();
      }
      const initial = f.kind === 'secret' ? null : (f.kind === 'bool' ? !!f.value : (f.kind === 'select' ? f.value : String(f.value ?? '')));
      const warn = f.warn ? el('div.small.ad-warn', { hidden: true }, f.warn) : null;
      const path = f.path && f.value ? el('div.small', { class: f.exists ? 'small muted' : 'small ad-warn' }, f.exists ? t('admin.settings.file_exists') : t('admin.settings.file_missing')) : null;
      input.addEventListener('input', () => { if (warn) warn.hidden = get() === initial; refresh(); });
      input.addEventListener('change', () => { if (warn) warn.hidden = get() === initial; refresh(); });
      const row = el('div.ad-row', { class: `ad-row${f.locked ? ' is-locked' : ''}` },
        el('label.ad-label', { for: id }, el('span', f.label), f.restart ? el('span.ad-chip', { title: t('admin.settings.restart_chip_title') }, t('admin.settings.restart_chip')) : null),
        el('div.ad-ctl', el('div.ad-ctl__line', f.kind === 'bool' ? el('label.cl-switch', { for: id }, input, el('span', f.value ? t('admin.settings.on') : t('admin.settings.off'))) : input, ...extra),
          f.help ? el('div.small.muted', f.help) : null, path, warn),
        el('div.ad-origin', ORIGIN(f)));
      if (f.kind === 'bool') input.addEventListener('change', () => { input.nextElementSibling.textContent = input.checked ? t('admin.settings.on') : t('admin.settings.off'); });
      controls.set(f.key, { get, initial, f, row, input });
      return row;
    });

    // Sprachmodell: Vorlage wählen und Hinweis, wenn Inhalte an einen externen Dienst gehen
    let presetRow = null;
    const extWarn = el('div.alert.alert--warn.ad-ext', { hidden: true }, el('strong', t('admin.llm.external_label')),
      t('admin.llm.external_text'));
    if (groupId === 'llm') {
      const sel = el('select.input', { id: 'ad-preset' }, el('option', { value: '' }, t('admin.llm.preset_choose')), PRESETS.map((p) => el('option', { value: p.id }, p.label)));
      sel.addEventListener('change', () => {
        const p = PRESETS.find((x) => x.id === sel.value);
        if (!p) return;
        Object.entries(p.values).forEach(([k, v]) => {
          const c = controls.get(k);
          if (!c || c.f.locked) return;
          if (c.f.kind === 'bool') { c.input.checked = !!v; c.input.dispatchEvent(new Event('change')); }
          else { c.input.value = v; c.input.dispatchEvent(new Event('input')); }
        });
        if (p.id === 'openai' || p.id === 'other') controls.get(p.id === 'openai' ? 'llm_api_key' : 'llm_url')?.input.focus();
        ctx.toast(t('admin.llm.preset_applied'), 4000);
        sel.value = '';
      });
      presetRow = el('div.ad-row', el('label.ad-label', { for: 'ad-preset' }, el('span', t('admin.llm.preset'))),
        el('div.ad-ctl', el('div.ad-ctl__line', sel), el('div.small.muted', t('admin.llm.preset_hint'))),
        el('div.ad-origin'));
      const upd = () => {
        const on = controls.get('llm_enabled')?.get();
        extWarn.hidden = !on || ![controls.get('llm_url')?.get(), controls.get('llm_embed_url')?.get()].some((u) => u && isExternal(u));
      };
      ['llm_url', 'llm_embed_url', 'llm_enabled'].forEach((k) => { const c = controls.get(k); c?.input.addEventListener('input', upd); c?.input.addEventListener('change', upd); });
      upd();
    }

    const form = el('form.ad-form', { autocomplete: 'off' }, presetRow, extWarn, ...rows, datalist,
      el('div.row.ad-actions', save, reset, dirtyNote));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const ch = changes();
      if (!Object.keys(ch).length) return;
      save.disabled = true; save.textContent = t('admin.settings.saving');
      try {
        const r = await api('settings', { changes: ch });
        data = r;
        ctx.toast(r.changed.length ? t('admin.settings.saved', { fields: r.changed.map((k) => labels[k] ?? k).join(', ') }) : t('admin.settings.nothing_changed'), 4500);
        draw();
      } catch (err) { ctx.toast(t('common.error.not_saved', { msg: err.message }), 7000); save.disabled = false; save.textContent = t('common.action.save'); }
    });
    reset.addEventListener('click', () => draw());

    const tester = groupId === 'general' ? null : testPanel(groupId, () => changes(), (list) => {
      served = list;
      datalist.replaceChildren(...list.map((m) => el('option', { value: m })));
    });
    const files = el('p.small.muted.ad-files', t('admin.settings.files', { file: data.config_file,
      secrets: g.fields.some((f) => f.kind === 'secret') ? t('admin.settings.files_secrets', { file: data.secrets_file }) : '' }));
    box.replaceChildren(
      restartNote(data.restart_needed, labels) ?? '',
      el('div.ad-grid', card({ title: g.title, accent: g.title, sub: g.lede }, form, files), tester ?? ''));
  }

  load();
  return () => { alive = false; };
}

/** Test-Karte: prüft die Formularwerte (auch ungespeichert). */
function testPanel(groupId, draft, onServed) {
  const out = el('div.ad-test__out', emptyNote(groupId === 'llm'
    ? t('admin.test.hint_llm')
    : t('admin.test.hint_gemini')));
  const go = el('button.btn.btn--primary', { type: 'button' }, t('admin.test.run'));
  const vis = el('input', { type: 'checkbox', id: 'ad-test-vision' });
  const opts = groupId === 'llm' ? el('label.cl-switch', { for: 'ad-test-vision' }, vis, el('span', t('admin.test.with_vision'))) : null;
  go.addEventListener('click', async () => {
    go.disabled = true; go.textContent = t('admin.test.running_button');
    out.replaceChildren(el('p.small.muted', t('admin.test.running')));
    try {
      const r = await api(`test/${groupId}`, { draft: draft(), vision: vis.checked });
      if (r.served?.length) onServed(r.served);
      out.replaceChildren(
        el('div.ad-test__verdict', r.ok ? badge(t('admin.test.ok'), 'ok') : badge(t('admin.test.problem'), 'danger'),
          r.auth ? el('span.small.muted', t('admin.test.auth', { auth: r.auth })) : null),
        el('ul.ad-steps', (r.steps ?? []).map((s) => el('li.ad-step', { class: `ad-step ${s.ok ? 'is-ok' : 'is-bad'}` },
          el('span.ad-step__mark', { 'aria-label': s.ok ? t('admin.test.step_ok') : t('admin.test.step_failed') }, s.ok ? '✓' : '✕'),
          el('div.ad-step__main', el('strong', s.label), el('div.small', s.detail)),
          el('span.small.muted.ad-step__ms', s.ms >= 1000 ? `${(s.ms / 1000).toFixed(1)} s` : `${s.ms} ms`)))),
        (r.served?.length && groupId === 'llm') ? el('p.small.muted', t('admin.test.served', { models: r.served.join(', ') })) : null);
    } catch (e) { out.replaceChildren(el('div.alert.alert--error', t('admin.test.failed', { msg: e.message }))); }
    go.disabled = false; go.textContent = t('admin.test.run');
  });
  return card({ title: t('admin.test.title'), accent: t('admin.test.title'), tools: [] }, el('div.row.ad-actions', go, opts), out);
}

// ---------------------------------------------------------------- System
export function renderSystem(root, ctx) {
  let alive = true;
  const upd = updateCard(ctx);           // Aktualisierung (0.3.8.3): eigene Karte, fragt selbst nach
  const box = el('div', el('p.small.muted', t('admin.system.loading')));
  root.append(upd.el, box);
  (async () => {
    try {
      const s = await api('system');
      let logsD = null;
      try { logsD = await api('logs?limit=30'); } catch { logsD = null; }   // the card shows its own note when it fails
      if (!alive) return;
      const v = s.version ?? {};
      const db = s.database ?? {};
      const disk = s.disk ?? {};
      const dl = (pairs) => el('dl.cl-dl', pairs.filter(Boolean).flatMap(([k, val]) => [el('dt', k), el('dd', val ?? '–')]));
      const freePct = disk.total ? Math.round((disk.free / disk.total) * 100) : null;
      const timers = s.timers ?? [];
      const counts = s.counts ?? {};
      box.replaceChildren(
        restartNote(s.restart_needed, {}) ?? '',
        el('div.cl-grid',
          card({ title: t('admin.system.server'), accent: t('admin.system.server'), tools: [el('a.btn.btn--small', { href: '#statistik' }, t('admin.system.stats_link'))] }, dl([
            [t('admin.system.version'), v.commit ? el('span', el('code', v.commit), t('admin.system.version_date', { date: v.date }), v.modified ? badge(t('admin.system.modified'), 'warn') : null, el('div.small.muted', v.subject)) : '–'],
            [t('admin.system.running_since'), t('admin.system.started', { started: s.started, pid: s.pid, python: s.python })],
            [t('admin.system.host'), s.host], [t('admin.system.listen'), s.listen],
            [t('admin.system.public_url'), el('a', { href: s.public_url }, s.public_url)],
          ])),
          card({ title: t('admin.system.db_title'), accent: t('admin.system.db_accent') }, dl([
            [t('admin.system.database'), el('span', el('code', db.path), ` · ${fmt.bytes(db.bytes)}${db.wal_bytes ? ` (+ ${fmt.bytes(db.wal_bytes)} WAL)` : ''}`)],
            [t('admin.system.backups'), db.backups ? t('admin.system.backups_value', { n: fmt.int(db.backups), count: db.backups, bytes: fmt.bytes(db.backup_bytes), last: db.last_backup }) : t('admin.system.no_backups')],
            [t('admin.system.free'), freePct != null ? t('admin.system.free_value', { free: fmt.bytes(disk.free), total: fmt.bytes(disk.total), pct: freePct }) : '–'],
            [t('admin.system.counts'), [['slides', (n, c) => t('admin.system.count_slides', { n, count: c })], ['items', (n, c) => t('admin.system.count_items', { n, count: c })],
              ['documents', (n, c) => t('admin.system.count_documents', { n, count: c })], ['datasets', (n, c) => t('admin.system.count_datasets', { n, count: c })],
              ['photos', (n, c) => t('admin.system.count_photos', { n, count: c })]]
              .filter(([k]) => counts[k] != null).map(([k, lbl]) => lbl(fmt.int(counts[k]), counts[k])).join(' · ')],
          ]))),
        el('div.cl-grid',
          card({ title: t('admin.system.folders_title'), accent: t('admin.system.folders_accent') }, dl(Object.entries({
            data: t('admin.system.folder_data'), projects_root: t('admin.system.folder_projects'), mck_skill: t('admin.system.folder_skill'), config_file: t('admin.system.folder_config'), secrets_file: t('admin.system.folder_secrets'),
          }).map(([k, lbl]) => [lbl, el('code', s.folders?.[k] ?? '–')]))),
          card({ title: t('admin.system.timers'), accent: t('admin.system.timers'), sub: t('admin.system.timers_sub') },
            timers.length ? el('table.ad-table', el('thead', el('tr', el('th', t('admin.system.th_job')), el('th', t('admin.system.th_last')), el('th', t('admin.system.th_next')))),
              el('tbody', timers.map((tm) => el('tr', el('td', el('code', (tm.service || tm.unit || '').replace(/\.service$/, ''))), el('td', tm.last ?? '–'), el('td', tm.next ?? '–')))))
              : emptyNote(t('admin.system.no_timers'))),
          card({ title: t('admin.system.logs_title'), accent: t('admin.system.logs_accent'), sub: t('admin.system.logs_sub') },
            logsD?.items?.length
              ? el('table.ad-table',
                  el('thead', el('tr', el('th', t('admin.system.th_time')), el('th', t('admin.system.th_level')), el('th', t('admin.system.th_area')), el('th', t('admin.system.th_message')))),
                  el('tbody', logsD.items.slice(0, 30).map((r) => el('tr',
                    el('td', el('code', r.ts)),
                    el('td', badge(r.level, r.level === 'ERROR' || r.level === 'CRITICAL' ? 'danger' : 'warn')),
                    el('td', el('code', r.logger)),
                    el('td', r.message, r.exc ? el('div.small.muted', el('code', r.exc)) : null)))))
              : emptyNote(logsD ? t('admin.system.no_warnings') : t('admin.system.logs_failed')))));
    } catch (e) { box.replaceChildren(el('div.alert.alert--error', t('admin.system.load_failed', { msg: e.message }))); }
  })();
  return () => { alive = false; upd.stop(); };
}
