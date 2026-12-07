/**
 * Gemeinsame Projekte (0.3.5, fundus/team.py + REST /api/team/*): Dialog „Gemeinsam bearbeiten“ / „Mitglieder“.
 * Create: nur bestätigte Kontakte (confirmed && !key_changed && post_quantum) → POST /api/team/create;
 * interne Folien: Liste + zweites POST mit confirm_internal: true. Members: Rolle + Fingerabdruck,
 * Einladen (Eigentümerin), Entfernen, „Jetzt abgleichen“.
 * Hilfen für Folien, Heute und die Grossansicht: vorname / lockInfo / lockLine / lockBadgeText / fpMono.
 */
// i18n: done
import { el, headline, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn } from '../lib/i18n.js';
import { fpWords } from './cloud-ui.js';

const arr = (v) => (Array.isArray(v) ? v : []);

/** POST/GET /api/team/<path>; Fehler als Error(message) aus d.error. */
export async function teamApi(path, body) {
  const r = await fetch(`/api/team/${path}`, body === undefined
    ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  let d = null; try { d = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok || d?.error) throw new Error(d?.error ?? `HTTP ${r.status}`);
  return d;
}

/** „Sinu“ aus „sinu@example.com“ – Vorname aus der E-Mail. */
export const vorname = (email) => {
  const n = String(email ?? '').split('@')[0].trim();
  return n ? n.charAt(0).toUpperCase() + n.slice(1) : '?';
};

const isoParse = (s) => {
  if (!s) return null;
  const str = String(s);
  return new Date(/[zZ+]/.test(str) ? str : `${str.replace(' ', 'T')}Z`);
};

/** Lock-Zustand einer Folie (x.team.lock): mine/expired/email/since. */
export function lockInfo(x) {
  const tm = x?.team;
  if (!tm?.lock) return null;
  const l = tm.lock;
  const mine = !!l.mine;
  const expired = !!l.expired;
  const d = isoParse(l.since);
  return { mine, expired, email: l.email ?? null, since: d ? fmt.time(d) : '' };
}

/** Text der Sperre (gleiche Zeile für Kachel, Tabelle, Inspektor, Grossansicht und viewer.js). */
export function lockLine(x) {
  const i = lockInfo(x);
  if (!i) return null;
  if (i.expired) return t('heute.team.lock_expired');
  return i.mine ? t('heute.team.lock_mine') : t('heute.team.lock_other', { name: vorname(i.email), since: i.since });
}
export const lockBadgeText = lockLine;

/** Fingerabdruck als 6 Wörter, monospace (zum Vorlesen am Telefon). */
export function fpMono(fp) {
  return el('span.tm-fp', { title: t('heute.team.fp_title') },
    arr(String(fp ?? '').split(' ')).filter(Boolean).join(' '));
}

/** Kontakte (GET /api/cloud/contacts): bestätigt + ohne Schlüsselwechsel + post_quantum sind frei wählbar. */
async function loadContacts(err) {
  const r = await fetch('/api/cloud/contacts', { cache: 'no-store' });
  let d = null; try { d = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok || d?.error) throw new Error(d?.error ?? `HTTP ${r.status}`);
  return arr(d.contacts);
}
const contactState = (c) => {
  if (!c.confirmed) return { ok: false, why: t('heute.team.why_compare') };
  if (c.key_changed) return { ok: false, why: t('heute.team.why_key_changed') };
  if (!c.post_quantum) return { ok: false, why: t('heute.team.why_reconnect') };
  return { ok: true, why: '' };
};

/** Kontaktliste (Checkbox + E-Mail + Fingerabdruck/Begründung). Respektiert die 3 Regeln aus der Vorgabe. */
function contactPicker(err) {
  const selected = new Set();
  const list = el('ul.rv-people.cl-recips.tm-contacts');
  const hint = el('p.small.muted', t('heute.team.contacts_hint'));
  const render = (contacts) => {
    list.replaceChildren(...contacts.map((c) => {
      const st = contactState(c);
      const id = `tm-c-${c.email}`;
      const cb = el('input', { type: 'checkbox', id, checked: st.ok && selected.has(c.email), disabled: !st.ok, 'aria-label': c.email });
      cb.addEventListener('change', () => { if (cb.checked) selected.add(c.email); else selected.delete(c.email); });
      const name = el('label.rv-check', { for: id }, cb, el('span.small', c.email));
      const right = st.ok ? fpWords(c.fingerprint) : el('span.small.muted', st.why);
      return el('li.cl-recip.tm-contact', name, right);
    }));
    if (!contacts.length) list.replaceChildren(el('li.small.muted', t('heute.team.no_contacts')));
    hint.hidden = !contacts.length;
  };
  loadContacts(err).then(render).catch((e) => { err.textContent = t('heute.team.contacts_failed', { msg: e.message }); });
  const section = el('fieldset.rv-sec', el('legend', el('span.rv-check', t('heute.team.contacts'))), list, hint);
  return { node: section, selected: () => [...selected] };
}

/** Dialog „Gemeinsam bearbeiten“ (create) oder „Mitglieder“ (members).
 *  opts: { project, title, team: null | {id?, role?}, ctx: {toast} }. Ergebnis: das Ergebnis des Calls oder null. */
export function openTeamDialog(opts) {
  return new Promise((resolve) => {
    const ctx = opts?.ctx ?? null;
    const project = opts?.project ?? '';
    const title = opts?.title ?? project;
    const teamArg = opts?.team ?? null;
    const mode = teamArg ? 'members' : 'create';
    const dlg = el('dialog.dialog.rv-dialog.tm-dialog', { 'aria-label': mode === 'members' ? t('heute.team.team') : t('heute.team.share') });
    const body = el('div.dialog__body');
    const err = el('p.small.rv-err', { role: 'alert' });
    let result = null;
    const finish = () => { dlg.close(); dlg.remove(); resolve(result); };
    dlg.append(body);
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) finish(); });
    document.body.append(dlg);
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');

    if (mode === 'create') return drawCreate();
    return drawMembers();

    function drawCreate() {
      const head = el('div', headline('h3', t('heute.team.share'), t('heute.team.share_accent')),
        el('p.small.muted', t('heute.team.share_intro')));
      const picker = contactPicker(err);
      const internal = el('div.tm-internal', { hidden: true });
      const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
      const go = el('button.btn.btn--primary', { type: 'button' }, t('heute.team.share'));
      const confirmGo = el('button.btn.btn--primary', { type: 'button', hidden: true }, t('heute.team.share_anyway'));
      cancel.addEventListener('click', finish);

      const drawInternal = (rep) => {
        const items = arr(rep.internal);
        internal.replaceChildren(
          el('p.tm-internal__head', ...tn('heute.team.internal_head', { slides: el('strong', rep.internal_count === 1
            ? t('heute.team.internal_one', { n: fmt.int(rep.internal_count ?? items.length) })
            : t('heute.team.internal_many', { n: fmt.int(rep.internal_count ?? items.length) })) })),
          el('ul.tm-internal__list', items.slice(0, 40).map((x) => el('li', el('span', x.title || x.ref), el('span.small.muted', ` (${x.ref})`),
            arr(x.reasons).length ? el('span.small', ` – ${x.reasons.join('; ')}`) : null))),
          items.length > 40 ? el('p.small.muted', t('heute.team.and_more', { n: fmt.int(items.length - 40) })) : null,
          el('p.small.muted', t('heute.team.internal_confirm')));
        internal.hidden = false;
      };

      const success = (r) => {
        result = r;
        ctx?.toast?.(t('heute.team.shared_toast', { n: fmt.int(r.uploaded?.slides ?? 0), count: r.uploaded?.slides ?? 0 }));
        finish();
      };

      go.addEventListener('click', async () => {
        err.textContent = '';
        const emails = picker.selected();
        go.disabled = true;
        try {
          const r = await teamApi('create', { project, emails, confirm_internal: false });
          if (r.needs_confirmation) {
            drawInternal(r);
            confirmGo.hidden = false;
            go.disabled = false;
            go.textContent = t('heute.team.share');
            return;
          }
          success(r);
        } catch (e) {
          err.textContent = e.message;
          go.disabled = false;
        }
      });

      confirmGo.addEventListener('click', async () => {
        err.textContent = '';
        confirmGo.disabled = true;
        try {
          const r = await teamApi('create', { project, emails: picker.selected(), confirm_internal: true });
          success(r);
        } catch (e) {
          err.textContent = e.message;
          confirmGo.disabled = false;
          go.disabled = false;
        }
      });

      body.append(head, picker.node, internal, err, el('div.row.dialog__actions', cancel, go, confirmGo));
      go.focus();
      return null;
    }

    function drawMembers() {
      const head = el('div', headline('h3', t('heute.team.members'), t('heute.team.members')),
        el('p.small.muted', t('heute.team.members_intro', { title })));
      const membersBox = el('div.tm-members');
      const admin = el('div.tm-admin', { hidden: true });
      const note = el('p.small.muted');
      const cancel = el('button.btn', { type: 'button' }, t('common.action.close'));
      const syncBtn = el('button.btn', { type: 'button' }, t('heute.team.sync_now'));
      const inviteBtn = el('button.btn.btn--primary', { type: 'button' }, t('heute.team.invite_more'));
      const actions = el('div.row.dialog__actions');
      cancel.addEventListener('click', finish);
      syncBtn.disabled = true;
      inviteBtn.hidden = true;
      body.append(head, membersBox, note, admin, err, actions);
      actions.append(cancel, syncBtn, inviteBtn);

      let team = null;
      loadMembers().catch(() => {});

      async function loadMembers() {
        try {
          const st = await teamApi(`status?project=${encodeURIComponent(project)}`);
          team = arr(st.teams).find((tm) => tm.project === project) ?? arr(st.teams)[0] ?? null;
        } catch (e) {
          note.textContent = t('heute.team.team_failed', { msg: e.message });
          return;
        }
        if (!team) {
          note.textContent = t('heute.team.no_team');
          return;
        }
        await refresh(team);
      }

      async function refresh(tm) {
        membersBox.replaceChildren(el('p.small.muted', t('heute.team.members_loading')));
        try {
          const d = await teamApi(`members?team=${encodeURIComponent(tm.id)}`);
          const members = arr(d.members);
          const invited = arr(d.invited).filter((m) => !members.some((x) => x.uid === m.uid));
          const me = members.find((m) => m.you) ?? { email: null };
          const isOwner = !!me.email && d.owner === me.email;
          const rows = [
            el('div.tm-members__head', el('span.small.muted', t('heute.team.epoch_owner', { epoch: fmt.int(d.epoch ?? 1), owner: d.owner ?? '?' }))),
            el('ul.rv-people.cl-recips.tm-members__list',
              members.map((m) => memberRow(m, isOwner)), invited.map(invitedRow)),
            invited.length ? el('p.small.muted', t('heute.team.invites_open', { n: fmt.int(invited.length), count: invited.length })) : null,
          ].filter(Boolean);
          membersBox.replaceChildren(...rows);
          inviteBtn.hidden = !isOwner;
          syncBtn.disabled = false;
        } catch (e) {
          membersBox.replaceChildren(el('p.small.rv-err', t('heute.team.members_failed', { msg: e.message })));
        }

        function invitedRow(m) {
          return el('li.cl-recip.tm-member',
            el('div.cl-recip__main', el('strong', m.email), m.fingerprint ? fpWords(m.fingerprint) : null),
            el('span.small.muted', el('span.badge', t('heute.team.invited'))));
        }

        function memberRow(m, isOwner) {
          const you = m.you ? t('heute.team.you_suffix') : '';
          const isInvited = (m.state ?? 'active') === 'invited';
          const role = m.role === 'owner' ? t('heute.team.owner') : t('heute.team.member');
          const rm = isOwner && !m.you && !isInvited
            ? el('button.btn.btn--ghost.btn--small', { type: 'button', 'aria-label': t('heute.team.remove_aria', { email: m.email }) }, t('heute.team.remove_more'))
            : null;
          rm?.addEventListener('click', async () => {
            const ok = await confirmDialog({
              title: t('heute.team.remove_title'),
              text: t('heute.team.remove_text', { email: m.email }),
              confirmLabel: t('heute.team.remove'), cancelLabel: t('common.action.cancel'),
            });
            if (!ok) return;
            rm.disabled = true;
            try {
              await teamApi('remove_member', { team: tm.id, email: m.email, confirm: true });
              ctx?.toast?.(t('heute.team.removed', { email: m.email }));
              await refresh(tm);
            } catch (e) { err.textContent = e.message; rm.disabled = false; }
          });
          return el('li.cl-recip.tm-member',
            el('div.cl-recip__main', el('strong', m.email, you), m.fingerprint ? fpWords(m.fingerprint) : el('span.small.muted', t('heute.team.no_fp'))),
            el('span.small.muted', el('span.badge', isInvited ? t('heute.team.invited') : role)),
            rm);
        }
      }

      inviteBtn.addEventListener('click', async () => {
        admin.hidden = false;
        const picker = contactPicker(err);
        const add = el('button.btn.btn--primary', { type: 'button' }, t('heute.team.invite'));
        add.addEventListener('click', async () => {
          const emails = picker.selected();
          if (!emails.length) { err.textContent = t('heute.team.none_ticked'); return; }
          add.disabled = true; err.textContent = '';
          try {
            const r = await teamApi('invite', { team: team?.id ?? '', emails });
            const n = arr(r.invited).length;
            ctx?.toast?.(t('heute.team.invited_toast', { n: fmt.int(n), count: n }));
            admin.hidden = true;
            admin.replaceChildren();
            if (team) await refresh(team);
          } catch (e) { err.textContent = e.message; add.disabled = false; }
        });
        admin.replaceChildren(el('div.tm-invite', picker.node, add));
      });

      syncBtn.addEventListener('click', async () => {
        if (!team) return;
        syncBtn.disabled = true; err.textContent = '';
        try {
          const r = await teamApi('sync', { team: team.id });
          const n = arr(r.teams).reduce((s, t2) => s + arr(t2.applied).length + arr(t2.deleted).length, 0);
          ctx?.toast?.(t('heute.team.sync_done', { versions: t('common.count.versions', { n: fmt.int(n), count: n }) }));
          await refresh(team);
        } catch (e) { err.textContent = e.message; syncBtn.disabled = false; }
      });

      return null;
    }
  });
}
