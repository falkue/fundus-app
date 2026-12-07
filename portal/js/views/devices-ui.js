/**
 * Verwaltung → Reiter „Geräte“ (#verwaltung?t=geraete, 0.3.7): Geräte der iPhone-App anlegen, auflisten, widerrufen.
 *
 * Daten (fundus/devices.py über /api/admin/devices, gleiche Herkunft wie alle Portal-Schreibzugriffe):
 * - GET  /api/admin/devices → {items: [{id, name, scope, created_at, last_seen_at, revoked_at, status}]} (ohne Schlüssel)
 * - POST /api/admin/devices {action: 'create', name} → {id, name, scope, token, pair_path}
 * - POST /api/admin/devices {action: 'revoke', id}   → das Gerät mit status 'revoked'
 *
 * Regel „Schlüssel nur einmal, nie gespeichert“: Das Token steht nur in der Antwort auf „create“. Der Ergebnis-Dialog
 * zeigt es einmal an und wird beim Schliessen (Fertig, Esc, Klick daneben) aus dem DOM entfernt; die Variable wird
 * geleert. Nie in localStorage/sessionStorage, URL/Hash, console.* oder ein title-Attribut. Den Kopplungslink baut der
 * Server (pair_path, mit der Adresse, unter der das Portal geöffnet ist) – hier wird er nicht zusammengesetzt.
 */
// i18n: done
import { t } from '../lib/i18n.js';
import { el, card, emptyNote, badge, confirmDialog, dataTable } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';

const NAME_MAX = 80;

/** Zeiten vom Server: „YYYY-MM-DD HH:MM:SS“ in UTC oder ISO mit Zone. */
const when = (s) => { if (!s) return '–'; const str = String(s); return fmt.dateTime(str.includes(' ') ? `${str.replace(' ', 'T')}Z` : str); };

async function devicesApi(body) {
  const opt = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' };
  const r = await fetch('/api/admin/devices', opt);
  let data = null; try { data = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok) throw new Error(data?.message ?? data?.error ?? `HTTP ${r.status}`);
  return data;
}

function showModal(dlg) {
  document.body.append(dlg);
  if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
}

export function renderDevices(root, ctx) {
  let alive = true;
  const box = el('div');
  root.append(box);

  async function load() {
    let items;
    try { items = (await devicesApi()).items ?? []; } catch (e) {
      if (alive) box.replaceChildren(emptyNote(t('admin.devices.load_failed', { msg: e.message })));
      return;
    }
    if (!alive) return;
    const add = el('button.btn.btn--primary.btn--small', { type: 'button', 'data-tour': 'geraete-add' }, t('admin.devices.add_button'));
    add.addEventListener('click', () => askName());
    const cols = [
      { label: t('admin.devices.name'), render: (d) => el('strong', d.name) },
      { label: t('admin.devices.col_created'), render: (d) => when(d.created_at) },
      { label: t('admin.devices.col_last_seen'), render: (d) => (d.last_seen_at ? when(d.last_seen_at) : t('admin.time.never')) },
      { label: t('admin.devices.col_status'), render: (d) => (d.status === 'revoked'
        ? el('span', badge(t('admin.devices.revoked'), 'danger'), el('span.small.muted', ` ${when(d.revoked_at)}`)) : badge(t('admin.devices.active'), 'ok')) },
      { label: '', render: (d) => (d.status === 'revoked' ? '' : revokeButton(d)) },
    ];
    const active = items.filter((d) => d.status !== 'revoked').length;
    box.replaceChildren(card({ title: t('admin.devices.title'), accent: t('admin.devices.accent'), tools: [add], cls: 'dv-card' },
      el('p.small', t('admin.devices.intro')),
      el('p.small.muted', t('admin.devices.summary', { active: fmt.int(active), revoked: fmt.int(items.length - active) })),
      dataTable(cols, items, { compact: true, empty: t('admin.devices.empty') })));
  }

  function revokeButton(d) {
    const b = el('button.btn.btn--small', { type: 'button', 'data-tour': 'geraete-revoke' }, t('admin.devices.revoke'));
    b.addEventListener('click', async () => {
      if (!await confirmDialog({ title: t('admin.devices.revoke_title'), text: t('admin.devices.revoke_text', { name: d.name }), confirmLabel: t('admin.devices.revoke') })) return;
      b.disabled = true;
      try { await devicesApi({ action: 'revoke', id: d.id }); ctx.toast(t('admin.devices.revoked_toast', { name: d.name })); } catch (e) { ctx.toast(t('admin.devices.not_revoked', { msg: e.message }), 6000); }
      load();
    });
    return b;
  }

  function askName() {
    const dlg = el('dialog.dialog.dv-dialog', { 'aria-label': t('admin.devices.add_title') });
    const name = el('input.input', { type: 'text', id: 'dv-name', maxlength: String(NAME_MAX), placeholder: t('admin.devices.name_placeholder'), autocomplete: 'off' });
    const err = el('p.small.rv-err', { role: 'alert' });
    const go = el('button.btn.btn--primary', { type: 'submit' }, t('admin.devices.create'));
    const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const form = el('form.dialog__body',
      el('h3', t('admin.devices.add_title')),
      el('label.cl-field', { for: 'dv-name' }, el('span.label', t('admin.devices.name')), name),
      el('p.small.muted', t('admin.devices.name_hint')),
      err, el('div.row.dialog__actions', cancel, go));
    const close = () => { dlg.close(); dlg.remove(); };
    cancel.addEventListener('click', close);
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const n = name.value.trim();
      err.textContent = '';
      if (!n) { err.textContent = t('admin.devices.name_missing'); return; }
      go.disabled = true; go.textContent = t('admin.devices.creating');
      try {
        const res = await devicesApi({ action: 'create', name: n });
        close();
        showToken(res);
        load();
      } catch (e2) { err.textContent = e2.message; go.disabled = false; go.textContent = t('admin.devices.create'); }
    });
    dlg.append(form);
    showModal(dlg);
    name.focus();
  }

  /** Einmalige Anzeige des Schlüssels. `res` wird nach dem Schliessen geleert, der Dialog entfernt. */
  function showToken(created) {
    let res = created;
    const dlg = el('dialog.dialog.dv-dialog', { 'aria-label': t('admin.devices.token_aria') });
    const copy = el('button.btn', { type: 'button' }, t('common.action.copy'));
    const copied = el('span.small.muted', { 'aria-live': 'polite' });
    const done = el('button.btn.btn--primary', { type: 'button' }, t('admin.dialog.done'));
    const link = el('a.btn', { href: res.pair_path }, t('admin.devices.open_app'));
    copy.addEventListener('click', async () => {
      if (!res) return;
      try { await navigator.clipboard.writeText(res.token); copied.textContent = t('admin.devices.copied'); } catch { copied.textContent = t('admin.toast.copy_failed'); }
    });
    const close = () => { res = null; if (dlg.open) dlg.close(); dlg.remove(); };
    done.addEventListener('click', close);
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
    dlg.append(el('div.dialog__body',
      el('h3', t('admin.devices.created_title', { name: res.name })),
      el('p.small', t('admin.devices.token_label')),
      el('code.cl-code.dv-token', res.token),
      el('div.row', copy, link, copied),
      el('p.small', el('strong', t('admin.devices.only_now')), t('admin.devices.open_hint')),
      el('div.row.dialog__actions', done)));
    showModal(dlg);
  }

  load();
  return () => { alive = false; };
}
