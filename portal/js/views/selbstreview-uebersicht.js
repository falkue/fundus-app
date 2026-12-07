/**
 * Übersicht und Abschluss eines Selbst-Reviews (0.3.6, Mockup 06, Taste O; nach der letzten Folie automatisch).
 * Zähler als Filter (Folien, Überarbeiten ohne Notiz – vorgewählt, Überarbeiten, Passt, Gestrichen, nicht durchgesehen,
 * Notizen, zum ganzen Satz), eine dichte Tabelle je Folie (Nr, Miniatur, Urteil, Notizen, erste Notiz, Status bei der
 * Session; gestrichen mit „Wiederherstellen“), die Notizen zum ganzen Satz oben. „Selbst-Review abschliessen“ ist nur
 * eine Endmarke – die Notizen sind längst sichtbar. Dazu „Auftrag für Session kopieren“ und „Als Markdown exportieren“.
 * Daten: GET /api/reviews/<id>/overview, POST /api/reviews/<id> {action: self_undo | close}.
 */
// i18n: done
import { el } from '../lib/dom.js';
import { t } from '../lib/i18n.js';
import { copyText } from './review-ui.js';
import { when, closeSelfReview } from './selbstreview-start.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const VERDICT = { ok: t('common.verdict.keep'), fix: t('common.verdict.revise'), cut: t('selbst.verdict.cut_done') };
const STATUS_TONE = { 'wartet auf dich': 'danger', 'in Arbeit': 'accent', offen: 'warning', gestrichen: 'outline', erledigt: 'outline' };   // i18n-ignore: server value (status words from the server)

async function api(path, body) {
  const r = await fetch(path, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

/** Der Satz für eine Claude-Session (UX-CONCEPT §3.4). */
export function sessionOrder(r) {
  if (!r) return '';
  const what = r.scope_label ? ` (${r.scope_label})` : '';
  return `Schau dir das Feedback zum Selbst-Review ${r.id ?? r.review}${what} an und arbeite es ein: fundus_feedback(review=${r.id ?? r.review})`;   // i18n-ignore: session prompt
}

/** Markdown für die Ablage: Notizen zum Satz, dann je Folie Urteil, Notizen und Status. */
export function toMarkdown(ov) {
  const lines = [t('selbst.md.title', { id: ov.review, scope: ov.scope_label ?? ov.title }), '',
    t('selbst.md.summary', { project: ov.project, started: when(ov.created_at), slides: ov.counts.folien, ok: ov.counts.ok, fix: ov.counts.fix, cut: ov.counts.cut, none: ov.counts.not_reviewed }), ''];
  if (arr(ov.set_notes).length) {
    lines.push(t('selbst.md.set_heading'), '');
    ov.set_notes.forEach((d, i) => lines.push(`- S${i + 1} ${d.weight === 'suggestion' ? '◇' : '!'} ${d.text} _(${d.status})_`));
    lines.push('');
  }
  lines.push(t('selbst.md.slides_heading'), '', t('selbst.md.table_head'), '|---|---|---|---|---|---|');
  for (const r of arr(ov.rows)) {
    const esc = (v) => String(v ?? '').replace(/\|/g, '\\|').replace(/\n+/g, ' ');
    lines.push(`| ${r.position} | ${esc(r.title)} | ${VERDICT[r.verdict] ?? '–'} | ${r.notes || ''} | ${esc(r.first_note ?? (r.needs_owner_input ? t('selbst.overview.fix_without_note') : ''))} | ${esc(r.status)} |`);
  }
  return `${lines.join('\n')}\n`;
}

export function renderOverview(box, { rid, review, toast, onOpen, onBack, onChange }) {
  let alive = true;
  let ov = null;
  let filter = null;     // null = Standard (Überarbeiten ohne Notiz oben, sonst alle)
  let q = '';
  box.replaceChildren(el('p.sr-muted.sr-pad', t('selbst.overview.loading')));

  async function load() {
    try { ov = await api(`/api/reviews/${rid}/overview`); } catch (e) { box.replaceChildren(el('div.alert.alert--error', el('strong', t('selbst.overview.not_loadable')), e.message)); return; }
    if (!alive) return;
    if (filter === null) filter = ov.counts.fix_without_note ? 'attention' : 'all';
    draw();
  }

  const pass = (r) => {
    if (q && !`${r.first_note ?? ''} ${r.title ?? ''}`.toLowerCase().includes(q)) return false;
    switch (filter) {
      case 'fixnn': return r.verdict === 'fix' && r.needs_owner_input;
      case 'fix': return r.verdict === 'fix';
      case 'ok': return r.verdict === 'ok';
      case 'cut': return r.verdict === 'cut';
      case 'none': return !r.verdict;
      case 'notes': return r.notes > 0;
      default: return true;
    }
  };

  async function restore(r) {
    try {
      await api(`/api/reviews/${rid}`, { action: 'self_undo', position: r.position });
      toast(t('selbst.toast.slide_restored', { n: r.position }));
      await onChange?.();
      load();
    } catch (e) { toast(t('common.error.not_restored', { msg: e.message }), 6000); }
  }

  function draw() {
    const c = ov.counts;
    const chip = (id, n, label, dot = null) => {
      const on = filter === id || (id === 'fixnn' && filter === 'attention');
      const b = el('button.sr-chip', { type: 'button', 'aria-pressed': String(on), class: `sr-chip${on ? ' is-on' : ''}` },
        dot ? el('span', { class: `sr-dot sr-v--${dot}`, 'aria-hidden': 'true' }) : null, el('b', String(n)), ` ${label}`);
      b.addEventListener('click', () => { filter = on ? 'all' : id; draw(); });
      return b;
    };
    const search = el('input.input.sr-ov__q', { type: 'search', placeholder: t('selbst.overview.filter_placeholder'), 'aria-label': t('selbst.overview.filter_label'), value: q });
    search.addEventListener('input', () => { q = search.value.trim().toLowerCase(); drawTable(); });
    const chips = el('div.sr-ov__chips',
      chip('all', c.folien, t('selbst.overview.chip_slides')),
      c.fix_without_note ? chip('fixnn', c.fix_without_note, t('selbst.overview.fix_without_note'), 'fix') : null,
      chip('fix', c.fix, t('common.verdict.revise'), 'fix'), chip('ok', c.ok, t('common.verdict.keep'), 'ok'), chip('cut', c.cut, t('selbst.verdict.cut_done'), 'cut'),
      chip('none', c.not_reviewed, t('selbst.overview.not_reviewed')), chip('notes', c.notes, t('selbst.label.notes')),
      el('span.sr-chip.sr-chip--static', el('b', String(c.set_notes)), t('selbst.overview.chip_set_notes')),
      el('span.sr-grow'), search);
    const tableBox = el('div.sr-ov__table');
    const finish = el('button.btn.btn--primary', { type: 'button', disabled: ov.status === 'closed' }, ov.status === 'closed' ? t('selbst.close.closed') : t('selbst.close.action'));
    finish.title = t('selbst.close.title');
    finish.addEventListener('click', async () => {
      try { await closeSelfReview(rid); toast(t('selbst.close.done')); await onChange?.(); load(); }
      catch (e) { toast(t('selbst.close.failed', { msg: e.message }), 6000); }
    });
    const order = el('button.btn', { type: 'button' }, t('selbst.order.copy'));
    order.addEventListener('click', () => copyText(sessionOrder({ ...review, id: Number(rid), scope_label: ov.scope_label }), toast));
    const md = el('button.btn', { type: 'button' }, t('selbst.overview.export_md'));
    md.addEventListener('click', () => {
      const blob = new Blob([toMarkdown(ov)], { type: 'text/markdown;charset=utf-8' });
      const a = el('a', { href: URL.createObjectURL(blob), download: `selbst-review-${rid}.md` });
      document.body.append(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
    });
    const back = el('button.btn', { type: 'button' }, t('selbst.overview.back_to_slide', { n: ov.pos || 1 }));
    back.addEventListener('click', () => onBack?.());
    const scope = review?.scope === 'deck' ? t('selbst.overview.scope_deck', { name: ov.scope_label }) : review?.scope === 'set' ? t('selbst.overview.scope_set', { name: ov.scope_label }) : ov.scope_label;
    box.replaceChildren(
      el('div.sr-ov__head', el('h1', t('selbst.overview.title')),
        el('span.sr-muted', [scope, t('selbst.overview.started', { when: when(ov.created_at) }), ov.status === 'closed' ? t('selbst.overview.closed_state') : null, t('selbst.overview.visible')].filter(Boolean).join(' · '))),
      chips, tableBox,
      el('div.sr-ov__foot', finish, order, md, el('span.sr-grow'), back));
    drawTable();

    function drawTable() {
      let rows = arr(ov.rows).filter(pass);
      if (filter === 'attention') rows = [...rows.filter((r) => r.needs_owner_input), ...rows.filter((r) => !r.needs_owner_input)];
      const setLine = arr(ov.set_notes).length ? el('tr.sr-ov__grp', el('td', { colspan: '6' }, t('selbst.overview.set_row'),
        arr(ov.set_notes).map((d, i) => el('span.sr-ov__sn', `S${i + 1} ${d.text}`)))) : null;
      const tr = (r) => {
        const cut = r.verdict === 'cut';
        const note = cut ? el('span.sr-muted', t('selbst.overview.trashed_at', { when: when(r.done_at) }), (() => {
          const a = el('button.sr-link', { type: 'button' }, t('common.action.restore'));
          a.addEventListener('click', (e) => { e.stopPropagation(); restore(r); });
          return a;
        })()) : r.needs_owner_input ? t('selbst.overview.fix_needs_note') : !r.verdict && !r.notes ? el('span', t('selbst.overview.not_reviewed')) : (r.first_note ?? '');
        const row = el('tr', { class: `${cut ? 'is-cut' : ''}${r.needs_owner_input ? ' is-attn' : ''}`.trim() || null, tabindex: '0', title: t('selbst.overview.open_slide', { n: r.position }) },
          el('td.sr-ov__n', String(r.position)),
          el('td', el('img.sr-ov__img', { src: r.preview || '', alt: '', loading: 'lazy' })),
          el('td', r.verdict ? el('span.sr-ov__v', el('span', { class: `sr-dot sr-v--${r.verdict}`, 'aria-hidden': 'true' }), VERDICT[r.verdict]) : el('span.sr-muted', '–')),
          el('td.sr-ov__num', r.notes ? String(r.notes) : ''),
          el('td.sr-ov__note', note),
          el('td', r.status ? el('span.badge', { class: `badge badge--${r.status.startsWith('eingearbeitet') ? 'success' : STATUS_TONE[r.status] ?? 'outline'}` }, r.status) : ''));   // i18n-ignore: server value
        row.addEventListener('click', () => onOpen?.(r.position));
        row.addEventListener('keydown', (e) => { if (e.key === 'Enter') onOpen?.(r.position); });
        return row;
      };
      tableBox.replaceChildren(el('table.sr-ov__t',
        el('colgroup', el('col', { style: 'width:44px' }), el('col', { style: 'width:72px' }), el('col', { style: 'width:150px' }), el('col', { style: 'width:72px' }), el('col'), el('col', { style: 'width:150px' })),
        el('thead', el('tr', ['#', t('selbst.label.slide'), t('selbst.table.verdict'), t('selbst.label.notes'), t('selbst.table.first_note'), t('selbst.table.status')].map((h) => el('th', h)))),
        el('tbody', setLine, rows.map(tr), rows.length ? null : el('tr', el('td.sr-muted', { colspan: '6' }, t('selbst.overview.no_match'))))));
    }
  }

  load();
  return () => { alive = false; };
}
