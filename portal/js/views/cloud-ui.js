/**
 * Fundus Cloud im Portal (fundus/cloud.py): Folien Ende-zu-Ende-verschlüsselt an das Fundus einer anderen Person senden.
 * Firebase ist nur Postfach und Adressbuch; Google sieht keine Inhalte.
 *
 * openShareDialog: Umfang (Auswahl, Foliensatz, Projekt) → Empfänger (E-Mail, nur registrierte; POST /api/cloud/lookup) →
 * Prüfung auf interne Folien (POST /api/cloud/share {action: check}) mit ausdrücklicher Bestätigung → Senden als Auftrag
 * (POST /api/cloud/share {action: start}, Fortschritt über GET /api/cloud/share?job=…).
 * openFolderShareDialog: Mediathek-Ordner als Abo teilen (POST /api/media-shares {action: check | create | sync | stop}).
 * Sprache (0.3.8): Texte aus cloud.*; die Fingerabdruck-Wörter kommen vom Server und werden nie übersetzt.
 */
// i18n: done
import { el, headline } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn } from '../lib/i18n.js';

const arr = (v) => (Array.isArray(v) ? v : []);

export async function cloudApi(sub, body) {
  const opt = body === undefined ? { cache: 'no-store' } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(`/api/cloud/${sub}`, opt);
  let d = null; try { d = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok || d?.error) throw new Error(d?.error ?? `HTTP ${r.status}`);
  return d;
}

const PHASE = { start: t('cloud.phase.start'), check: t('cloud.phase.check'), export: t('cloud.phase.export'), encrypt: t('cloud.phase.encrypt'),
  upload: t('cloud.phase.upload'), record: t('cloud.phase.record'), done: t('cloud.phase.done') };
const mb = (n) => (n >= 1e6 ? `${fmt.num1(n / 1e6)} MB` : `${fmt.int(Math.max(1, Math.round(n / 1e3)))} kB`);

/** Wörter des Fingerabdrucks als Chips (zum Vorlesen am Telefon). */
export function fpWords(fp) {
  return el('span.cl-fp', { title: t('cloud.fp.title') }, arr(String(fp ?? '').split(' ')).filter(Boolean).map((w) => el('span.cl-fp__w', w)));
}

/**
 * opts: { project, projectName, set: {id, name} | null, selection: [ids], ctx }
 * Ergebnis: das Ergebnis des Versands oder null (abgebrochen).
 */
export function openShareDialog(opts) {
  return new Promise((resolve) => {
    const { ctx } = opts;
    const dlg = el('dialog.dialog.rv-dialog.cl-dialog', { 'aria-label': t('cloud.share.title') });
    let result = null;
    const finish = () => { clearInterval(timer); dlg.close(); dlg.remove(); resolve(result); };
    let timer = null;

    const scopes = [
      opts.selection.length ? { v: 'selection', l: t('cloud.share.scope_selection', { n: fmt.int(opts.selection.length), count: opts.selection.length }),
        refs: opts.selection.map((id) => `exhibit:${id}`) } : null,
      opts.set ? { v: 'set', l: t('cloud.share.scope_set', { name: opts.set.name }), refs: [`set:${opts.project}/${opts.set.id}`] } : null,
      { v: 'project', l: t('cloud.share.scope_project', { name: opts.projectName }), refs: [`project:${opts.project}`] },
    ].filter(Boolean);
    let scope = scopes[0];
    const scopeBox = el('div.rv-radios', { role: 'radiogroup', 'aria-label': t('cloud.share.scope') }, scopes.map((s) => {
      const id = `cl-scope-${s.v}`;
      const r = el('input', { type: 'radio', name: 'cl-scope', id, value: s.v, checked: s === scope });
      r.addEventListener('change', () => { scope = s; resetCheck(); });
      return el('label.rv-radio', { for: id }, r, s.l);
    }));

    // Empfänger
    const recips = [];          // {email, fingerprint, confirmed, key_changed}
    const list = el('ul.rv-people.cl-recips');
    const who = el('input.input', { type: 'email', id: 'cl-who', placeholder: t('cloud.recip.placeholder'), autocomplete: 'off' });
    const addBtn = el('button.btn.btn--small', { type: 'button' }, t('cloud.recip.add'));
    const drawRecips = () => list.replaceChildren(...recips.map((p, i) => {
      const rm = el('button.btn.btn--ghost.btn--small', { type: 'button', 'aria-label': t('cloud.recip.remove', { email: p.email }) }, '✕');
      rm.addEventListener('click', () => { recips.splice(i, 1); drawRecips(); });
      return el('li.cl-recip', el('div.cl-recip__main', el('strong', p.email), fpWords(p.fingerprint)),
        el('span', { class: `badge ${p.key_changed ? 'badge--danger' : p.confirmed ? 'badge--ok' : ''}` },
          p.key_changed ? t('cloud.recip.key_changed') : p.confirmed ? t('cloud.recip.confirmed') : t('cloud.recip.unconfirmed')), rm);
    }));
    const addRecip = async () => {
      const v = who.value.trim().toLowerCase();
      if (!v) return;
      if (recips.some((p) => p.email === v)) { who.value = ''; return; }
      addBtn.disabled = true; err.textContent = '';
      try {
        const d = await cloudApi('lookup', { emails: [v] });
        const r = arr(d.recipients)[0] ?? {};
        if (r.self) err.textContent = t('cloud.recip.self');
        else if (!r.registered) err.textContent = r.error ? r.error : t('cloud.recip.no_account_long', { email: v });
        else if (r.key_changed) err.textContent = t('cloud.recip.key_changed_long', { email: v });
        else { recips.push(r); who.value = ''; drawRecips(); }
      } catch (e) { err.textContent = t('cloud.recip.lookup_failed', { msg: e.message }); }
      addBtn.disabled = false; who.focus();
    };
    addBtn.addEventListener('click', addRecip);
    who.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addRecip(); } });

    // Interne Folien
    const internalBox = el('div.cl-internal', { hidden: true });
    const confirmIn = el('input', { type: 'checkbox', id: 'cl-confirm' });
    let checked = null;   // {internal_count, internal}
    function resetCheck() { checked = null; internalBox.hidden = true; confirmIn.checked = false; go.textContent = t('cloud.share.check_and_send'); }

    const prog = el('div.cl-progress', { hidden: true, role: 'status' });
    const bar = el('progress.cl-bar', { max: 1, value: 0 });
    const phase = el('span.small');
    prog.append(phase, bar);
    const err = el('p.small.rv-err', { role: 'alert' });
    const cancel = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const go = el('button.btn.btn--primary', { type: 'button' }, t('cloud.share.check_and_send'));
    cancel.addEventListener('click', finish);

    function showInternal(c) {
      const items = arr(c.internal);
      internalBox.replaceChildren(
        el('p.cl-internal__head', tn('cloud.share.internal_head', { head: el('strong', t('cloud.share.internal_count', { n: fmt.int(c.internal_count), count: c.internal_count })) })),
        el('ul.cl-internal__list', items.slice(0, 40).map((x) => el('li', el('span', x.title || x.ref), el('span.small.muted', ` (${x.ref})`),
          arr(x.reasons).length ? el('span.small', ` – ${x.reasons.join('; ')}`) : null))),
        items.length > 40 ? el('p.small.muted', t('cloud.list.and_more', { n: fmt.int(items.length - 40) })) : null,
        el('label.rv-check.cl-confirm', { for: 'cl-confirm' }, confirmIn, t('cloud.share.internal_confirm')));
      internalBox.hidden = false;
    }

    async function poll(job) {
      try {
        const j = await cloudApi(`share?job=${encodeURIComponent(job)}`);
        phase.textContent = `${PHASE[j.phase] ?? j.phase}${j.phase === 'upload' && j.total ? t('cloud.share.upload_of', { done: mb(j.done), total: mb(j.total) }) : ''}`;
        bar.value = j.total ? j.done / j.total : (j.state === 'done' ? 1 : 0);
        if (j.state === 'running') return;
        clearInterval(timer);
        if (j.state === 'error') { err.textContent = t('cloud.share.not_sent', { msg: j.error }); go.disabled = false; cancel.disabled = false; return; }
        if (j.state === 'confirm') { checked = j.result; showInternal(checked); go.disabled = false; cancel.disabled = false; prog.hidden = true; return; }
        result = j.result;
        showDone(j.result);
      } catch (e) { clearInterval(timer); err.textContent = t('cloud.share.status_unknown', { msg: e.message }); go.disabled = false; cancel.disabled = false; }
    }

    function showDone(r) {
      const body = dlg.querySelector('.dialog__body');
      const close = el('button.btn.btn--primary', { type: 'button' }, t('common.action.close'));
      close.addEventListener('click', finish);
      body.replaceChildren(headline('h3', t('cloud.done.title'), t('cloud.done.title')),
        el('p', t('cloud.done.summary', { title: r.title ?? t('cloud.done.package'), slides: Number.isFinite(r.slides) ? t('cloud.done.slides', { n: fmt.int(r.slides), count: r.slides }) : '', size: mb(r.size ?? 0), date: fmt.date(r.expires) })),
        el('ul.rv-people.cl-recips', arr(r.recipients).map((p) => el('li.cl-recip', el('div.cl-recip__main', el('strong', p.email), fpWords(p.fingerprint)),
          el('span', { class: `badge ${p.confirmed ? 'badge--ok' : ''}` }, p.confirmed ? t('cloud.recip.confirmed') : t('cloud.recip.unconfirmed'))))),
        r.internal_count ? el('p.small', t('cloud.done.internal', { n: fmt.int(r.internal_count), count: r.internal_count })) : null,
        el('p.small.muted', t('cloud.done.pickup')),
        el('div.row.dialog__actions', close));
      ctx?.toast?.(t('cloud.done.toast'));
    }

    go.addEventListener('click', async () => {
      err.textContent = '';
      if (who.value.trim()) await addRecip();
      if (!recips.length) { err.textContent = t('cloud.recip.none'); return; }
      go.disabled = true;
      try {
        if (!checked) {
          checked = await cloudApi('share', { action: 'check', refs: scope.refs });
          if (checked.internal_count) { showInternal(checked); go.disabled = false; go.textContent = t('cloud.share.send'); return; }
        }
        if (checked.internal_count && !confirmIn.checked) { err.textContent = t('cloud.share.confirm_first'); go.disabled = false; return; }
        cancel.disabled = true; prog.hidden = false; phase.textContent = PHASE.start;
        const j = await cloudApi('share', { action: 'start', refs: scope.refs, recipients: recips.map((p) => p.email), confirm_internal: !!checked.internal_count && confirmIn.checked });
        timer = setInterval(() => poll(j.job), 700);
      } catch (e) { err.textContent = e.message; go.disabled = false; cancel.disabled = false; }
    });

    dlg.append(el('div.dialog__body',
      headline('h3', t('cloud.share.title'), t('cloud.share.title_accent')),
      el('p.small.muted', t('cloud.share.intro')),
      el('span.label', t('cloud.share.scope')), scopeBox,
      el('fieldset.rv-sec', el('legend', el('span.rv-check', t('cloud.recip.legend'))),
        el('div.row.rv-who', who, addBtn), list,
        el('p.small.muted', t('cloud.recip.hint'))),
      internalBox, prog, err,
      el('div.row.dialog__actions', cancel, go)));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); if (!cancel.disabled) finish(); });
    document.body.append(dlg);
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
    cloudApi('status').then((s) => {
      if (!s.connected) {
        err.textContent = t('cloud.share.not_connected');
        go.disabled = true; who.disabled = true; addBtn.disabled = true;
      }
    }).catch(() => {});
    who.focus();
  });
}

// ---------------------------------------------------------------- Mediathek-Ordner verschicken (0.3.5, fundus/media_share.py)
async function mediaApi(body) {
  const r = await fetch('/api/media-shares', body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  let d = null; try { d = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok || d?.error) throw new Error(d?.error ?? `HTTP ${r.status}`);
  return d;
}

const MEDIA_PURPOSE = [
  { v: 'internal', l: t('cloud.purpose.internal'), hint: t('cloud.purpose.internal_hint') },
  { v: 'teaching', l: t('cloud.purpose.teaching'), hint: t('cloud.purpose.teaching_hint') },
  { v: 'external', l: t('cloud.purpose.external'), hint: t('cloud.purpose.external_hint') },
];

/**
 * Ordner der Mediathek über Fundus Cloud verschicken – als Abo: der Ordner mit Unterordnern geht an die Empfänger,
 * die darin eine eigene, beschreibbare Kopie bekommen (0.3.5); später hinzugefügte Bilder, eingeschränkte Rechte und
 * Entfernungen folgen von selbst (nach etwa 10 Minuten Ruhe im Ordner). Was die Empfänger bei sich ändern, kommt nicht
 * zurück. opts: { folder: {id, title}, path, ctx }. Ergebnis: true, wenn sich etwas geändert hat.
 */
export function openFolderShareDialog(opts) {
  return new Promise((resolve) => {
    const { ctx, folder } = opts;
    let changed = false;
    const dlg = el('dialog.dialog.rv-dialog.cl-dialog.mf-share', { 'aria-label': t('cloud.folder.title') });
    const finish = () => { dlg.close(); dlg.remove(); resolve(changed); };
    const err = el('p.small.rv-err', { role: 'alert' });
    const existing = el('div.mf-shares');
    const drawExisting = async () => {
      try {
        const d = await cloudApiGet(`/api/media-shares?folder=${encodeURIComponent(folder.id)}`);
        const rows = arr(d.shares);
        existing.replaceChildren(...(rows.length ? [el('span.label', t('cloud.folder.existing')), el('ul.rv-people.cl-recips', rows.map((s) => {
          const p = s.pending ?? {};
          const waiting = (p.new ?? 0) + (p.changed ?? 0) + (p.removed ?? 0);
          const now = el('button.btn.btn--small', { type: 'button' }, t('cloud.folder.send_now'));
          now.disabled = !waiting && !p.tree_changed;
          now.addEventListener('click', async () => { try { const r = await mediaApi({ action: 'sync', share: s.id }); ctx?.toast?.(r.sending); changed = true; } catch (e) { err.textContent = e.message; } });
          const stop = el('button.btn.btn--ghost.btn--small', { type: 'button' }, t('cloud.folder.stop'));
          stop.addEventListener('click', async () => { try { await mediaApi({ action: 'stop', share: s.id }); changed = true; drawExisting(); } catch (e) { err.textContent = e.message; } });
          return el('li.cl-recip', el('div.cl-recip__main', el('strong', s.recipients.join(', ')),
            el('span.small.muted', t('cloud.folder.share_line', { purpose: MEDIA_PURPOSE.find((x) => x.v === s.purpose)?.l ?? s.purpose, n: fmt.int(s.sent), count: s.sent, last: s.last_sent_at ? t('cloud.folder.last_sent', { when: fmt.dateTime(`${s.last_sent_at.replace(' ', 'T')}Z`) }) : t('cloud.folder.never_sent'), waiting: waiting ? t('cloud.folder.waiting', { n: fmt.int(waiting), count: waiting }) : '' })),
            s.last_error ? el('span.small.rv-err', s.last_error) : null), now, stop);
        }))] : []));
      } catch (e) { existing.replaceChildren(el('p.small.muted', t('cloud.folder.shares_failed', { msg: e.message }))); }
    };

    let purpose = 'internal';
    const pBox = el('div.rv-radios', { role: 'radiogroup', 'aria-label': t('cloud.folder.purpose') }, MEDIA_PURPOSE.map((p) => {
      const id = `mf-p-${p.v}`;
      const r = el('input', { type: 'radio', name: 'mf-purpose', id, value: p.v, checked: p.v === purpose });
      r.addEventListener('change', () => { purpose = p.v; checked = null; runCheck(); });
      return el('label.rv-radio', { for: id }, r, p.l, el('span.small.muted', ` – ${p.hint}`));
    }));

    const recips = [];
    const list = el('ul.rv-people.cl-recips');
    const who = el('input.input', { type: 'email', placeholder: t('cloud.recip.placeholder'), autocomplete: 'off', 'aria-label': t('cloud.recip.legend') });
    const addBtn = el('button.btn.btn--small', { type: 'button' }, t('cloud.recip.add'));
    const drawRecips = () => list.replaceChildren(...recips.map((p, i) => {
      const rm = el('button.btn.btn--ghost.btn--small', { type: 'button', 'aria-label': t('cloud.recip.remove', { email: p.email }) }, '✕');
      rm.addEventListener('click', () => { recips.splice(i, 1); drawRecips(); });
      return el('li.cl-recip', el('div.cl-recip__main', el('strong', p.email), fpWords(p.fingerprint)),
        el('span', { class: `badge ${p.confirmed ? 'badge--ok' : ''}` }, p.confirmed ? t('cloud.recip.confirmed') : t('cloud.recip.unconfirmed')), rm);
    }));
    const addRecip = async () => {
      const v = who.value.trim().toLowerCase();
      if (!v || recips.some((p) => p.email === v)) { who.value = ''; return; }
      addBtn.disabled = true; err.textContent = '';
      try {
        const d = await cloudApi('lookup', { emails: [v] });
        const r = arr(d.recipients)[0] ?? {};
        if (r.self) err.textContent = t('cloud.recip.self');
        else if (!r.registered) err.textContent = r.error ? r.error : t('cloud.recip.no_account', { email: v });
        else if (r.key_changed) err.textContent = t('cloud.recip.key_changed_short', { email: v });
        else { recips.push(r); who.value = ''; drawRecips(); }
      } catch (e) { err.textContent = t('cloud.recip.lookup_failed', { msg: e.message }); }
      addBtn.disabled = false; who.focus();
    };
    addBtn.addEventListener('click', addRecip);
    who.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addRecip(); } });

    const summary = el('div.mf-check', { role: 'status' });
    const confirmIn = el('input', { type: 'checkbox', id: 'mf-confirm' });
    let checked = null;
    async function runCheck() {
      summary.replaceChildren(el('p.small.muted', t('cloud.folder.checking')));
      try {
        checked = await mediaApi({ action: 'check', folder: folder.id, purpose });
        const c = checked;
        const items = arr(c.restricted);
        confirmIn.checked = false;
        summary.replaceChildren(
          el('p.small', tn('cloud.folder.check_summary', { media: el('strong', t('cloud.folder.media_count', { n: fmt.int(c.count), count: c.count })), folders: t('cloud.folder.folder_count', { n: fmt.int(c.folders), count: c.folders }), size: mb(c.bytes ?? 0) }),
            c.excluded_by_purpose ? t('cloud.folder.excluded', { n: fmt.int(c.excluded_by_purpose), count: c.excluded_by_purpose }) : '',
            c.refused_consent ? t('cloud.folder.refused', { n: fmt.int(c.refused_consent), count: c.refused_consent }) : ''),
          items.length ? el('div.cl-internal',
            el('p.cl-internal__head', tn('cloud.folder.restricted_head', { head: el('strong', t('cloud.folder.restricted_count', { n: fmt.int(items.length), count: items.length })) })),
            el('ul.cl-internal__list', items.slice(0, 30).map((x) => el('li', el('span', x.title || x.ref), el('span.small.muted', ` (${x.ref})`), el('span.small', ` – ${arr(x.labels).join('; ')}`)))),
            items.length > 30 ? el('p.small.muted', t('cloud.list.and_more', { n: fmt.int(items.length - 30) })) : null,
            el('label.rv-check.cl-confirm', { for: 'mf-confirm' }, confirmIn, t('cloud.folder.restricted_confirm'))) : null);
      } catch (e) { summary.replaceChildren(el('p.small.rv-err', e.message)); }
    }

    const cancel = el('button.btn', { type: 'button' }, t('common.action.close'));
    const go = el('button.btn.btn--primary', { type: 'button' }, t('cloud.folder.send'));
    cancel.addEventListener('click', finish);
    go.addEventListener('click', async () => {
      err.textContent = '';
      if (who.value.trim()) await addRecip();
      if (!recips.length) { err.textContent = t('cloud.recip.none'); return; }
      if (!checked) await runCheck();
      if (checked?.restricted_count && !confirmIn.checked) { err.textContent = t('cloud.folder.confirm_first'); return; }
      go.disabled = true;
      try {
        const r = await mediaApi({ action: 'create', folder: folder.id, purpose, recipients: recips.map((p) => p.email), confirm_rights: !!checked?.restricted_count });
        if (r.needs_confirmation) { checked = r; await runCheck(); go.disabled = false; return; }
        changed = true;
        recips.splice(0); drawRecips();
        ctx?.toast?.(t('cloud.folder.sent_toast', { msg: r.sending }));
        await drawExisting();
      } catch (e) { err.textContent = e.message; }
      go.disabled = false;
    });

    dlg.append(el('div.dialog__body',
      headline('h3', t('cloud.folder.title'), t('cloud.share.title_accent')),
      el('p.small', tn('cloud.folder.with_subfolders', { folder: el('strong', opts.path || folder.title) })),
      el('p.small.muted', t('cloud.folder.intro')),
      existing,
      el('span.label', t('cloud.folder.purpose')), pBox,
      el('fieldset.rv-sec', el('legend', el('span.rv-check', t('cloud.recip.legend'))), el('div.row.rv-who', who, addBtn), list),
      summary, err,
      el('div.row.dialog__actions', cancel, go)));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(); });
    document.body.append(dlg);
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
    drawExisting();
    runCheck();
    cloudApi('status').then((s) => {
      if (!s.connected) err.textContent = t('cloud.folder.not_connected');
    }).catch(() => {});
    who.focus();
  });
}

async function cloudApiGet(url) {
  const r = await fetch(url, { cache: 'no-store' });
  let d = null; try { d = await r.json(); } catch { /* kein JSON */ }
  if (!r.ok || d?.error) throw new Error(d?.error ?? `HTTP ${r.status}`);
  return d;
}
