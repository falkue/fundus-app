/**
 * Karte „Aktualisierung“ im Reiter Verwaltung → System (0.3.8.3, fundus/updater.py).
 * - GET /api/admin/update: letzte Prüfung (installierte und angebotene Version, „Was ist neu“, Hinderungsgründe) und
 *   die letzte Installation mit ihren Schritten.
 * - POST /api/admin/update {action: 'check'}: jetzt prüfen · {action: 'install', version}: genau die angebotene Version
 *   installieren (der Server wählt den Tag selbst; ohne Origin-Kopf lehnt er ab).
 * Während der Installation startet der Server neu: Die Karte fragt weiter nach, bis /api/health die neue Version meldet,
 * und lädt dann die Seite neu.
 */
// i18n: done
import { t } from '../lib/i18n.js';
import { el, card, badge, emptyNote, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';

async function api(body) {
  const r = await fetch('/api/admin/update', body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

const STEP_MARK = { done: ['✓', 'ok'], running: ['…', 'accent'], failed: ['✗', 'danger'], skipped: ['–', ''], pending: ['○', ''] };
const when = (s) => (s ? fmt.dateTime(s) : '–');

/** Die Karte; gibt {el, stop} zurück (stop beendet das Nachfragen). */
export function updateCard(ctx) {
  const box = el('div.ad-update', el('p.small.muted', t('admin.update.loading')));
  let alive = true;
  let timer = null;
  const later = (fn, ms) => { clearTimeout(timer); if (alive) timer = setTimeout(fn, ms); };

  async function waitForServer(target) {
    // der Server ist während des Neustarts weg: /api/health abfragen, bis er mit der neuen Version antwortet
    try {
      const r = await fetch('/api/health', { cache: 'no-store' });
      const h = r.ok ? await r.json() : null;
      if (h && h.version === target) { location.reload(); return; }
      if (h) { load(); return; }             // zurück, aber noch alt: Status zeigt Erfolg oder Rückweg
    } catch { /* noch weg */ }
    later(() => waitForServer(target), 2000);
  }

  async function load() {
    let s;
    try { s = await api(); } catch (e) {
      if (box.dataset.running) { box.replaceChildren(el('div.alert', t('admin.update.restarting'))); later(() => waitForServer(box.dataset.running), 2000); return; }
      box.replaceChildren(el('div.alert.alert--error', t('admin.update.load_failed', { msg: e.message })));
      return;
    }
    if (!alive) return;
    if (box.dataset.running && s.install?.state === 'done') { location.reload(); return; }   // neue Version: neues Portal laden
    draw(s);
    if (s.install?.state === 'running') { box.dataset.running = s.install.target; later(load, 2000); }
    else delete box.dataset.running;
  }

  async function checkNow(btn) {
    btn.disabled = true;
    try { draw(await api({ action: 'check' })); } catch (e) { ctx.toast(t('admin.update.check_failed', { msg: e.message }), 6000); }
    btn.disabled = false;
  }

  async function install(version) {
    const ok = await confirmDialog({ title: t('admin.update.confirm_title', { version }), text: t('admin.update.confirm_text'),
      confirmLabel: t('admin.update.install') });
    if (!ok) return;
    try {
      await api({ action: 'install', version });
      box.dataset.running = version;
      ctx.toast(t('admin.update.started', { version }));
      load();
    } catch (e) { ctx.toast(t('admin.update.start_failed', { msg: e.message }), 8000); }
  }

  function steps(inst) {
    return el('ol.ad-update__steps', (inst.steps ?? []).map((s) => {
      const [mark, tone] = STEP_MARK[s.state] ?? STEP_MARK.pending;
      return el('li', badge(mark, tone), ' ', s.label ?? s.id, s.note && s.state === 'failed' ? el('div.small.muted', s.note) : null);
    }));
  }

  function installState(inst) {
    if (!inst?.state) return null;
    if (inst.state === 'running') return el('div.ad-update__run', el('p', el('strong', t('admin.update.running', { version: inst.target }))), steps(inst));
    if (inst.state === 'done') return el('div.alert.alert--ok', t('admin.update.done', { version: inst.target, when: when(inst.finished_at) }));
    if (inst.state === 'restart_needed') return el('div.alert.alert--warn', t('admin.update.restart_needed', { version: inst.target }));
    const text = inst.state === 'rolled_back' ? t('admin.update.rolled_back', { version: inst.target, from: inst.from ?? '–' })
      : t('admin.update.failed', { version: inst.target ?? '–' });
    return el('div.alert.alert--error', el('strong', text), inst.error_text ? el('div', inst.error_text) : null,
      inst.backup ? el('div.small', t('admin.update.backup', { path: inst.backup })) : null,
      inst.log ? el('div.small', t('admin.update.log', { path: inst.log })) : null, steps(inst));
  }

  function draw(s) {
    const c = s.check ?? {};
    const inst = s.install ?? {};
    const running = inst.state === 'running';
    const dl = el('dl.cl-dl',
      el('dt', t('admin.update.installed')), el('dd', s.installed ?? c.installed ?? '–'),
      el('dt', t('admin.update.last_check')), el('dd', when(c.checked_at)),
      el('dt', t('admin.update.source')), el('dd', c.source ? el('code', c.source) : '–'));
    const parts = [dl];
    if (!s.check_on) parts.push(el('p.small.muted', t('admin.update.check_off')));
    if (c.error_text) parts.push(el('div.alert.alert--warn', c.error_text));
    if (c.available && !running) {
      const blocked = c.blocked_text ?? [];
      parts.push(el('div.ad-update__offer',
        el('p', el('strong', t('admin.update.available', { version: c.latest }))),
        c.changelog ? el('details', { open: true }, el('summary', t('admin.update.whats_new')), el('pre.ad-update__notes', c.changelog)) : null,
        blocked.length ? el('ul.ad-update__blocked', blocked.map((b) => el('li', b)))
          : el('button.btn.btn--primary', { type: 'button', on: { click: () => install(c.latest) } }, t('admin.update.install_version', { version: c.latest }))));
    } else if (c.checked_at && !c.error && !c.available && !(c.blocked ?? []).length) {
      parts.push(el('p', badge(t('admin.update.up_to_date'), 'ok')));
    } else if ((c.blocked ?? []).includes('update.not_git')) {
      parts.push(emptyNote((c.blocked_text ?? [])[0]));
    }
    const st = installState(inst);
    if (st) parts.push(st);
    const btn = el('button.btn.btn--small', { type: 'button', disabled: running }, t('admin.update.check_now'));
    btn.addEventListener('click', () => checkNow(btn));
    box.replaceChildren(card({ title: t('admin.update.title'), accent: t('admin.update.title'), sub: t('admin.update.sub'), tools: [btn] }, ...parts));
  }

  load();
  return { el: box, stop: () => { alive = false; clearTimeout(timer); } };
}
