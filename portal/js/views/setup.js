/**
 * „Erste Schritte“ (0.3) auf der Startseite: solange bei einer neuen Installation etwas fehlt, eine Checkliste mit fünf
 * Schritten (GET /api/admin/setup): Name, Claude Code verbinden (MCP-Befehl zum Kopieren, Häkchen beim ersten Aufruf),
 * Sprachmodell (ohne / lokal / extern), Gemini (optional), erste Inhalte. Ausblendbar (merkt sich der Browser).
 */
// i18n: done
import { el } from '../lib/dom.js';
import { t } from '../lib/i18n.js';

const KEY = 'fundus-setup-hidden';

export async function setupCard(box, ctx) {
  let st;
  try {
    const r = await fetch('/api/admin/setup', { cache: 'no-store' });
    if (!r.ok) return;
    st = await r.json();
  } catch { return; }
  let hidden = false;
  try { hidden = localStorage.getItem(KEY) === '1'; } catch { /* privat */ }
  if (st.complete || hidden) return;
  const hide = el('button.btn.btn--ghost.btn--small', { type: 'button' }, t('heute.setup.hide'));
  hide.addEventListener('click', () => { try { localStorage.setItem(KEY, '1'); } catch { /* privat */ } box.replaceChildren(); });
  const pct = Math.round((st.done / st.total) * 100);
  const rows = st.steps.map((s, i) => {
    const mark = el('span.su-mark', { class: `su-mark${s.done ? ' su-mark--done' : ''}`, 'aria-label': s.done ? t('heute.setup.done') : t('common.status.open') }, s.done ? '✓' : String(i + 1));
    let action = null;
    if (s.command) {
      const copy = el('button.btn.btn--small', { type: 'button' }, t('common.action.copy'));
      copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(s.command); ctx.toast(t('heute.setup.command_copied')); } catch { ctx.toast(t('heute.setup.copy_failed')); } });
      action = el('div.su-cmd', el('code', s.command), copy);
    } else if (s.href && !s.done) {
      action = el('a.btn.btn--small', { href: s.href }, s.optional ? t('heute.setup.set_up_or_skip') : t('heute.setup.set_up'));
    } else if (s.id === 'content' && !s.done) {
      action = el('span.small.muted', t('heute.setup.content_hint'));
    }
    return el('div.su-row', { class: `su-row${s.done ? ' su-row--done' : ''}` }, mark, el('div.su-label', s.label, s.optional ? el('span.small.muted', t('heute.setup.optional')) : null), action);
  });
  box.replaceChildren(el('section.su-card',
    el('div.su-head', el('h2', t('heute.setup.title')), el('span.small.muted', t('heute.setup.progress', { done: st.done, total: st.total })), hide),
    el('div.su-bar', el('div', { style: { width: `${pct}%` } })), ...rows));
}
