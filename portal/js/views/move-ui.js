/**
 * Verschieben und Löschen von Folien, Foliensätzen und Projekten im Portal (fundus/trash.py).
 * moveDialog: Ziel wählen – für Folien ein Foliensatz (Projekt, dann Satz), für einen Foliensatz ein Projekt (auch ein
 * neues), für ein Projekt das Projekt, in das es übernommen wird. trashAsk: Bestätigung „in den Papierkorb“.
 * Ausführen: POST /api/exhibits/move {target, refs, to} bzw. POST /api/trash {action: 'trash', target, refs}.
 */
// i18n: done
import { el, headline, confirmDialog } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const pname = (p) => p.title || p.project;

async function post(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) throw new Error(d.error ?? `HTTP ${r.status}`);
  return d;
}

/**
 * mode 'slides' | 'set' | 'project'; projects: Übersicht (GET /api/exhibits).projects; from: {project, set}.
 * Ergebnis: Ziel als String ('project/set-slug' für Folien, Projekt-Kennung sonst) oder null.
 */
export function moveDialog({ mode, projects, from, what }) {
  return new Promise((resolve) => {
    const dlg = el('dialog.dialog.mv-dialog');
    const others = arr(projects).filter((p) => mode === 'slides' || p.project !== from.project);
    const psel = el('select.input', { 'aria-label': t('heute.move.project') }, others.map((p) => el('option', { value: p.project }, `${pname(p)}${p.title ? ` (${p.project})` : ''}`)),
      mode === 'set' ? el('option', { value: '__new' }, t('heute.move.new_project_option')) : null);
    psel.value = mode === 'slides' ? from.project : (others[0]?.project ?? '__new');
    const newp = el('input.input', { type: 'text', placeholder: t('heute.move.new_project_placeholder'), hidden: true, 'aria-label': t('heute.move.new_project') });
    const ssel = el('select.input', { 'aria-label': t('heute.move.set') });
    const fillSets = () => {
      const p = arr(projects).find((x) => x.project === psel.value);
      ssel.replaceChildren(...arr(p?.sets).map((s) => el('option', { value: s.slug, disabled: mode === 'slides' && p.project === from.project && String(s.id) === String(from.set) },
        `${s.title || s.slug}${s.is_default ? t('heute.move.main_set_suffix') : ''}${s.locked ? t('heute.move.locked_suffix') : ''}`)));
      const first = [...ssel.options].find((o) => !o.disabled);
      if (first) ssel.value = first.value;
    };
    psel.addEventListener('change', () => { newp.hidden = psel.value !== '__new'; if (mode === 'slides') fillSets(); });
    if (mode === 'slides') fillSets();
    newp.hidden = psel.value !== '__new';
    const ok = el('button.btn.btn--primary', { type: 'button' }, mode === 'project' ? t('heute.move.merge') : t('heute.move.move'));
    const no = el('button.btn', { type: 'button' }, t('common.action.cancel'));
    const title = { slides: t('heute.move.title_slides', { what }), set: t('heute.move.title_set'), project: t('heute.move.title_project') }[mode];
    const text = {
      slides: t('heute.move.text_slides'),
      set: t('heute.move.text_set'),
      project: t('heute.move.text_project'),
    }[mode];
    dlg.append(el('div.dialog__body', headline('h3', title), el('p.secondary', text),
      el('label.mv-row', el('span.label', mode === 'project' ? t('heute.move.merge_into') : t('heute.move.project')), psel, newp),
      mode === 'slides' ? el('label.mv-row', el('span.label', t('heute.move.set')), ssel) : null,
      el('div.row.dialog__actions', no, ok)));
    const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
    ok.addEventListener('click', () => {
      if (mode === 'slides') return ssel.value ? done(`${psel.value}/${ssel.value}`) : null;
      const p = psel.value === '__new' ? newp.value.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') : psel.value;
      return p ? done(p) : newp.focus();
    });
    no.addEventListener('click', () => done(null));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); done(null); });
    document.body.append(dlg);
    dlg.showModal();
    psel.focus();
  });
}

/** Bestätigen und in den Papierkorb legen; gibt die Antwort des Servers zurück oder null. */
export async function trashAsk(ctx, { target, refs, label }) {
  const many = target === 'slide' && refs.length > 1;
  const nv = { n: fmt.int(refs.length) };
  const title = { slide: many ? t('heute.trash.title_slides', nv) : t('heute.trash.title_slide'), set: t('heute.trash.title_set'), project: t('heute.trash.title_project') }[target];
  const text = { slide: t('heute.trash.text_slide', { label }), set: t('heute.trash.text_set', { label }), project: t('heute.trash.text_project', { label }) }[target];
  if (!await confirmDialog({ title, text, confirmLabel: t('heute.trash.confirm') })) return null;
  try {
    const r = await post('/api/trash', { action: 'trash', target, refs });
    ctx.toast({ slide: many ? t('heute.trash.done_slides', nv) : t('heute.trash.done_slide'), set: t('heute.trash.done_set'), project: t('heute.trash.done_project') }[target], 5000);
    ctx.refreshNav?.();
    return r;
  } catch (e) { ctx.toast(t('common.error.not_deleted', { msg: e.message }), 7000); return null; }
}

export async function moveRun(ctx, { target, refs, to }) {
  try {
    const r = await post('/api/exhibits/move', { target, refs, to });
    ctx.toast(target === 'slide' ? t('heute.move.done_slides', { n: fmt.int(arr(r.moved).length), count: arr(r.moved).length, to }) : t('heute.move.done', { to }), 5000);
    ctx.refreshNav?.();
    return r;
  } catch (e) { ctx.toast(t('heute.move.not_moved', { msg: e.message }), 7000); return null; }
}
