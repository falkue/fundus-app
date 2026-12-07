/**
 * Ansicht „Verwaltung“ (#verwaltung, Zahnrad unten in der Seitenleiste): Reiter Lokales Modell, Gemini, Allgemein
 * (admin-settings.js, /api/admin/settings), Fundus Cloud (unten), Geräte der iPhone-App (devices-ui.js, /api/admin/devices)
 * und System (/api/admin/system). Reiter im Hash: ?t=llm.
 *
 * Fundus Cloud (fundus/cloud.py):
 * - Verbinden mit E-Mail und Passwort (gibt es das Konto, wird angemeldet, sonst angelegt). Die E-Mail wird nicht
 *   geprüft; das Passwort verlässt diesen Fundus nur als abgeleiteter Schlüssel (Argon2id), Google sieht es nie.
 * - Bei der Registrierung einmalig der Wiederherstellungscode; danach Fingerabdruck (6 Wörter) zum Vergleichen am Telefon.
 * - Kontakte mit Fingerabdruck und Schalter „bestätigt“; geänderte Schlüssel deutlich gewarnt (annehmen erst nach Prüfung).
 * - Pakete: gesendet und erhalten (lokales Protokoll), „Jetzt abholen“, Trennen.
 * Daten: /api/cloud/status | connect | disconnect | contacts | poll.
 */
// i18n: done
import { t, tn } from '../lib/i18n.js';
import { el, pageHead, card, emptyNote, badge, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { cloudApi, fpWords } from './cloud-ui.js';
import { renderSettings, renderSystem } from './admin-settings.js';
import { renderDevices } from './devices-ui.js';
import { segmented } from '../lib/dom.js';
import { openWhatsNew, fetchVersion } from '../lib/whatsnew.js';

const TABS = [
  { value: 'llm', label: t('admin.tabs.llm'), group: 'llm' },
  { value: 'gemini', label: t('admin.tabs.gemini'), group: 'gemini' },
  { value: 'allgemein', label: t('admin.tabs.general'), group: 'general' },
  { value: 'cloud', label: t('admin.tabs.cloud') },
  { value: 'geraete', label: t('admin.tabs.devices') },
  { value: 'system', label: t('admin.tabs.system') },
];

export function render(root, ctx) {
  const q = new URLSearchParams(location.hash.split('?')[1] ?? '');
  const tab = TABS.find((x) => x.value === q.get('t')) ?? TABS[0];
  const tabs = segmented(TABS.map(({ value, label }) => ({ value, label })), tab.value,
    (v) => { location.hash = v === TABS[0].value ? '#verwaltung' : `#verwaltung?t=${v}`; }, t('admin.tabs.aria'));
  tabs.el.classList.add('dk-tabs');
  // „Was ist neu?“ (0.3.6): die Tour der laufenden Version wieder öffnen
  const wn = el('button.btn.btn--ghost.btn--small', { type: 'button', title: t('admin.whatsnew.title') }, t('admin.whatsnew.button'));
  wn.addEventListener('click', () => openWhatsNew().then((ok) => { if (!ok) ctx.toast(t('admin.whatsnew.no_tour')); }));
  fetchVersion().then((ver) => { if (ver && wn.isConnected) wn.textContent = t('admin.whatsnew.button_ver', { ver }); });
  root.append(pageHead({ title: t('admin.page.title'), accent: t('admin.page.title'),
    lede: t('admin.page.lede') }), el('div.ad-whatsnew', wn), tabs.el);
  const body = el('div.ad-body');
  root.append(body);
  if (tab.group) return renderSettings(body, ctx, tab.group);
  if (tab.value === 'system') return renderSystem(body, ctx);
  if (tab.value === 'geraete') return renderDevices(body, ctx);
  return renderCloud(body, ctx);
}

const arr = (v) => (Array.isArray(v) ? v : []);
/** Zeiten vom Server: „YYYY-MM-DD HH:MM:SS“ in UTC oder ISO mit Zone. */
const when = (s) => { if (!s) return '–'; const str = String(s); return fmt.dateTime(str.includes(' ') ? `${str.replace(' ', 'T')}Z` : str); };
const STATE = { uploading: [t('admin.pkg_state.uploading'), ''], sent: [t('admin.pkg_state.sent'), ''], delivered: [t('admin.pkg_state.delivered'), 'ok'], expired: [t('admin.pkg_state.expired'), 'warn'],
  failed: [t('admin.pkg_state.failed'), 'danger'], received: [t('admin.pkg_state.received'), 'ok'], held_key: [t('admin.pkg_state.held_key'), 'danger'],
  held_unconfirmed: [t('admin.pkg_state.held_unconfirmed'), 'warn'], pending: [t('admin.pkg_state.pending'), ''] };

function renderCloud(root, ctx) {
  let alive = true;
  const statusCard = el('div');
  const contactsCard = el('div');
  const packagesCard = el('div');
  root.append(el('p.small.muted.ad-lede', t('admin.cloud.lede')),
    el('div.cl-grid', statusCard, contactsCard), packagesCard);

  let st = null;
  async function load() {
    try {
      st = await cloudApi('status');
      if (!alive) return;
      drawStatus();
      if (st.connected) { loadContacts(); loadPackages(); } else { contactsCard.replaceChildren(); packagesCard.replaceChildren(); }
    } catch (e) { statusCard.replaceChildren(el('div.alert.alert--error', t('admin.cloud.status_failed', { msg: e.message }))); }
  }

  function drawStatus() {
    if (!st.connected) { statusCard.replaceChildren(connectForm()); return; }
    const pollBtn = el('button.btn', { type: 'button' }, t('admin.cloud.poll_now'));
    const off = el('button.btn', { type: 'button' }, t('admin.cloud.disconnect'));
    pollBtn.addEventListener('click', async () => {
      pollBtn.disabled = true;
      try {
        const r = await cloudApi('poll', {});
        const n = arr(r.received).length, h = arr(r.held).length, e = arr(r.errors).length;
        ctx.toast(r.busy ? t('admin.cloud.poll_busy') : t('admin.cloud.poll_result', { received: t('admin.cloud.poll_received', { n: fmt.int(n), count: n }),
          held: h ? t('admin.cloud.poll_held', { n: h, count: h }) : '', errors: e ? t('admin.cloud.poll_errors', { n: e, count: e }) : '' }), 5000);
        load();
      } catch (e) { ctx.toast(t('admin.cloud.poll_failed', { msg: e.message }), 6000); }
      pollBtn.disabled = false;
    });
    off.addEventListener('click', async () => {
      if (!await confirmDialog({ title: t('admin.cloud.disconnect_title'), text: t('admin.cloud.disconnect_text'), confirmLabel: t('admin.cloud.disconnect') })) return;
      try { await cloudApi('disconnect', {}); ctx.toast(t('admin.cloud.disconnected')); load(); } catch (e) { ctx.toast(t('admin.cloud.not_disconnected', { msg: e.message }), 6000); }
    });
    const p = st.packages ?? {};
    const inN = (p.in_received ?? 0), outN = (p.out_sent ?? 0) + (p.out_delivered ?? 0);
    statusCard.replaceChildren(card({ title: t('admin.cloud.title'), accent: t('admin.cloud.accent'), tools: [badge(t('common.conn.connected'), 'ok')] },
      el('dl.cl-dl',
        el('dt', t('admin.cloud.account')), el('dd', el('strong', st.email)),
        el('dt', t('admin.cloud.encryption')), el('dd', st.post_quantum
          ? [badge(t('admin.cloud.pq'), 'ok'), el('p.small.muted', t('admin.cloud.pq_hint'))]
          : [badge(t('admin.cloud.classic'), 'warn'), el('p.small.muted', t('admin.cloud.classic_hint'))]),
        el('dt', t('admin.cloud.fingerprint')), el('dd', fpWords(st.fingerprint), el('p.small.muted', t('admin.cloud.fingerprint_hint'))),
        el('dt', t('admin.cloud.mailbox')), el('dd', t('admin.cloud.mailbox_stats', { in: fmt.int(inN), out: fmt.int(outN), n: fmt.int(Math.round((st.poll_seconds ?? 180) / 60)), count: Math.round((st.poll_seconds ?? 180) / 60) }),
          el('br'), el('span.small.muted', t('admin.cloud.last_poll', { when: st.last_poll ? when(st.last_poll) : t('admin.time.never') }))),
        st.last_error ? el('dt', t('admin.cloud.error')) : null, st.last_error ? el('dd.cl-err', st.last_error) : null,
        st.key_changes ? el('dt', t('admin.cloud.warning')) : null,
        st.key_changes ? el('dd.cl-err', t('admin.cloud.key_changes', { n: fmt.int(st.key_changes), count: st.key_changes })) : null),
      el('div.row.cl-actions', pollBtn, off)));
  }

  function connectForm() {
    const email = el('input.input', { type: 'email', id: 'cl-email', autocomplete: 'username', placeholder: t('admin.connect.email_placeholder') });
    const pw = el('input.input', { type: 'password', id: 'cl-pw', autocomplete: 'current-password', placeholder: t('admin.connect.pw_placeholder') });
    const err = el('p.small.rv-err', { role: 'alert' });
    const go = el('button.btn.btn--primary', { type: 'submit' }, t('admin.connect.button'));
    const form = el('form.cl-form', el('label.cl-field', { for: 'cl-email' }, el('span.label', t('admin.connect.email')), email),
      el('label.cl-field', { for: 'cl-pw' }, el('span.label', t('admin.connect.password')), pw), err, el('div.row.cl-actions', go));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      err.textContent = '';
      if (!email.value.includes('@')) { err.textContent = t('admin.connect.email_invalid'); return; }
      if (pw.value.length < 10) { err.textContent = t('admin.connect.pw_short'); return; }
      go.disabled = true; go.textContent = t('admin.connect.connecting');
      try {
        const r = await cloudApi('connect', { email: email.value.trim(), password: pw.value });
        pw.value = '';
        if (r.recovery_code) await showRecovery(r);
        ctx.toast(r.created ? t('admin.connect.created') : t('admin.connect.connected'));
        load();
      } catch (e2) { err.textContent = e2.message; go.disabled = false; go.textContent = t('admin.connect.button'); }
    });
    return card({ title: t('admin.cloud.title'), accent: t('admin.cloud.accent'), tools: [badge(t('common.conn.not_connected'))] },
      el('p.small', t('admin.connect.intro')),
      el('p.small.muted', t('admin.connect.second_machine')),
      form);
  }

  function showRecovery(r) {
    return new Promise((resolve) => {
      const dlg = el('dialog.dialog.cl-recovery', { 'aria-label': t('admin.recovery.title') });
      const ok = el('input', { type: 'checkbox', id: 'cl-rc-ok' });
      const done = el('button.btn.btn--primary', { type: 'button', disabled: true }, t('admin.dialog.done'));
      const copy = el('button.btn', { type: 'button' }, t('common.action.copy'));
      ok.addEventListener('change', () => { done.disabled = !ok.checked; });
      copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(r.recovery_code); ctx.toast(t('admin.toast.copied')); } catch { ctx.toast(t('admin.toast.copy_failed')); } });
      done.addEventListener('click', () => { dlg.close(); dlg.remove(); resolve(); });
      dlg.addEventListener('cancel', (e) => e.preventDefault());
      dlg.append(el('div.dialog__body',
        el('h3', t('admin.recovery.title')),
        el('p.small', t('admin.recovery.hint')),
        el('code.cl-code', r.recovery_code), el('div.row', copy),
        el('p.small', tn('admin.recovery.fingerprint', { words: fpWords(r.fingerprint) })),
        el('label.rv-check', { for: 'cl-rc-ok' }, ok, t('admin.recovery.saved_check')),
        el('div.row.dialog__actions', done)));
      document.body.append(dlg);
      if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
    });
  }

  async function loadContacts() {
    try {
      const d = await cloudApi('contacts');
      if (!alive) return;
      const rows = arr(d.contacts);
      contactsCard.replaceChildren(card({ title: t('admin.contacts.title'), accent: t('admin.contacts.title'), sub: t('admin.contacts.sub') },
        rows.length ? el('ul.cl-contacts', rows.map(contactRow)) : emptyNote(t('admin.contacts.empty'))));
    } catch (e) { contactsCard.replaceChildren(el('div.alert.alert--error', t('admin.contacts.load_failed', { msg: e.message }))); }
  }

  function contactRow(c) {
    const id = `cl-c-${c.email.replace(/[^a-z0-9]/gi, '-')}`;
    const tog = el('input', { type: 'checkbox', id, checked: c.confirmed, disabled: c.key_changed, role: 'switch' });
    tog.addEventListener('change', async () => {
      try { await cloudApi('contacts', { email: c.email, action: tog.checked ? 'confirm' : 'unconfirm' }); ctx.toast(tog.checked ? t('admin.contacts.confirmed_toast', { email: c.email }) : t('admin.contacts.unconfirmed_toast', { email: c.email })); loadContacts(); }
      catch (e) { tog.checked = !tog.checked; ctx.toast(e.message, 6000); }
    });
    const warn = c.key_changed ? (() => {
      const acc = el('button.btn.btn--small', { type: 'button' }, t('admin.contacts.accept_key'));
      acc.addEventListener('click', async () => {
        if (!await confirmDialog({ title: t('admin.contacts.accept_title'), text: t('admin.contacts.accept_text', { email: c.email, fp: c.new_fingerprint }), confirmLabel: t('admin.contacts.accept') })) return;
        try { await cloudApi('contacts', { email: c.email, action: 'accept_key' }); ctx.toast(t('admin.contacts.key_accepted')); load(); }
        catch (e) { ctx.toast(e.message, 6000); }
      });
      return el('div.alert.alert--error.cl-keywarn', el('div', el('strong', t('admin.contacts.key_changed')),
        t('admin.contacts.key_changed_text', { email: c.email }),
        el('div.small', tn('admin.contacts.new_fp', { words: fpWords(c.new_fingerprint) })), acc));
    })() : null;
    return el('li.cl-contact', el('div.cl-contact__main', el('strong', c.email), fpWords(c.fingerprint),
      el('span.small.muted', t('admin.contacts.since', { when: when(c.first_seen), confirmed: c.confirmed_at ? t('admin.contacts.confirmed_at', { when: when(c.confirmed_at) }) : '' })), warn),
    el('label.cl-switch', { for: id }, tog, el('span', t('admin.contacts.confirmed_label'))));
  }

  async function loadPackages() {
    try {
      const d = await cloudApi('poll');
      if (!alive) return;
      const rows = arr(d.packages);
      packagesCard.replaceChildren(card({ title: t('admin.packages.title'), accent: t('admin.packages.title'), sub: t('admin.packages.sub') },
        rows.length ? el('ul.cl-packages', rows.map((p) => {
          const [label, tone] = STATE[p.state] ?? [p.state, ''];
          const peer = p.direction === 'out' ? t('admin.packages.to', { peer: arr(p.peer).join(', ') || '–' }) : t('admin.packages.from', { peer: p.peer });
          return el('li.cl-pkg', el('span.cl-pkg__dir', { 'aria-label': p.direction === 'out' ? t('admin.packages.dir_out') : t('admin.packages.dir_in') }, p.direction === 'out' ? '↑' : '↓'),
            el('div.cl-pkg__main', el('strong', p.title || t('admin.packages.untitled')), el('span.small', ` ${peer}`),
              el('div.small.muted', `${when(p.updated)}${p.size ? ` · ${fmt.bytes(p.size)}` : ''}${Number.isFinite(p.slides) ? t('admin.packages.slides', { n: fmt.int(p.slides), count: p.slides }) : ''}`),
              p.error ? el('div.small.cl-err', p.error) : null),
            p.direction === 'in' && p.state === 'received' && p.confirmed === false ? badge(t('admin.packages.sender_unconfirmed'), 'warn') : null,
            badge(label, tone || undefined));
        })) : emptyNote(t('admin.packages.empty'))));
    } catch (e) { packagesCard.replaceChildren(el('div.alert.alert--error', t('admin.packages.load_failed', { msg: e.message }))); }
  }

  load();
  return () => { alive = false; };
}
