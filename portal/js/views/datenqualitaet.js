/**
 * Ansicht „Datenqualität“ (#datenqualitaet, erreichbar aus der Fundus-Statistik): Befunde des Aufräumens, die Falk
 * entscheidet (fundus/cleanup.py). Je Befund die Datensätze nebeneinander; der zu behaltende ist vorgewählt (geprüft vor
 * ungeprüft, in einer Reihe, älter) und lässt sich umstellen.
 * Wahrscheinliche Dubletten: Zusammenführen | Keine Dublette (wird nie wieder vorgeschlagen) | Später.
 * Reihen ohne Werte: Löschen | Behalten. Widersprüche: Als umstritten markieren | Ignorieren.
 * Daten: GET /api/cleanup?view=candidates&class=…&state=…; POST /api/cleanup {action:'decide', ids, decision, keep}.
 */
// i18n: done
import { el, pageHead, emptyNote, segmented, mark } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../lib/i18n.js';

const arr = (v) => (Array.isArray(v) ? v : []);
const KIND = { observation: t('datenarchiv.kind.observation'), document: t('datenarchiv.kind.document'), publisher: t('datenarchiv.kind.publisher'), series: t('datenarchiv.kind.series'), quote: t('common.kind.quote'),
  practice: t('datenarchiv.kind.practice'), fact: t('common.kind.fact'), forecast: t('common.kind.forecast'), study: t('common.kind.study') };
const FIELD = Object.fromEntries(['metric', 'value', 'value_text', 'unit', 'period', 'geo', 'category', 'population', 'status', 'series_id',
  'title', 'url', 'publisher_id', 'published', 'doi', 'kind', 'name', 'type', 'country', 'frequency', 'text', 'speaker', 'organisation',
  'what', 'statement', 'target_period', 'finding'].map((k) => [k, t(`datenarchiv.field.${k}`)]));
const STATUS_DE = { verified: t('datenarchiv.status.verified'), unverified: t('datenarchiv.status.unverified'), disputed: t('datenarchiv.status.disputed'), retracted: t('datenarchiv.status.retracted') };
const TABS = [{ value: 'probable', label: t('datenarchiv.quality.tab_probable') }, { value: 'contradiction', label: t('datenarchiv.quality.tab_contradiction') },
  { value: 'later', label: t('datenarchiv.quality.later') }, { value: 'rejected', label: t('datenarchiv.quality.not_duplicate') }];

async function api(body) {
  const r = await fetch('/api/cleanup', body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error ?? `HTTP ${r.status}`);
  return d;
}

export function render(root, ctx) {
  let alive = true;
  let tab = new URLSearchParams(location.hash.split('?')[1] ?? '').get('t') || 'probable';
  const list = el('div.dq-list');
  const info = el('p.small.muted');
  const tabs = segmented(TABS, tab, (v) => { tab = v; history.replaceState(null, '', `#datenqualitaet?t=${v}`); load(); }, t('common.label.choice'));
  root.append(pageHead({ title: t('datenarchiv.quality.title'), accent: t('datenarchiv.quality.title'),
    lede: t('datenarchiv.quality.lede'),
    tools: [el('a.btn', { href: '#statistik' }, t('datenarchiv.quality.back_stats'))] }));
  root.append(el('div.row.dq-bar', tabs.el, info), list);

  async function load() {
    info.textContent = t('datenarchiv.quality.loading');
    const p = new URLSearchParams({ view: 'candidates', limit: '100' });
    if (tab === 'later' || tab === 'rejected') p.set('state', tab); else { p.set('class', tab); p.set('state', 'open'); }
    try {
      const r = await fetch(`/api/cleanup?${p}`, { cache: 'no-store' }).then((x) => x.json());
      if (!alive) return;
      if (r.error) throw new Error(r.error);
      info.textContent = t('datenarchiv.quality.count', { n: fmt.int(r.total), count: r.total, first: r.total > arr(r.items).length ? t('datenarchiv.quality.count_first', { n: arr(r.items).length }) : '' });
      list.replaceChildren(...(arr(r.items).length ? arr(r.items).map(group)
        : [emptyNote(tab === 'probable' ? t('datenarchiv.quality.empty_probable') : tab === 'contradiction' ? t('datenarchiv.quality.empty_contradiction') : t('datenarchiv.quality.empty_other'))]));
    } catch (e) { info.textContent = t('common.error.not_loadable', { msg: e.message }); }
  }

  async function decide(g, decision, keep, box) {
    box.classList.add('dq-group--busy');
    try {
      const r = await api({ action: 'decide', ids: [g.id], decision, keep });
      if (r.job) await waitJob();
      ctx.toast({ merge: t('datenarchiv.toast.merged'), delete: t('datenarchiv.toast.deleted'), dispute: t('datenarchiv.toast.disputed'), reject: t('datenarchiv.toast.rejected'), later: t('datenarchiv.toast.later'), reopen: t('datenarchiv.toast.reopened') }[decision] ?? t('datenarchiv.toast.done'));
      box.remove();
      if (!list.children.length) load();
    } catch (e) { box.classList.remove('dq-group--busy'); ctx.toast(t('datenarchiv.toast.not_done', { msg: e.message }), 6000); }
  }
  async function waitJob() {
    for (;;) {
      const s = await api();
      const j = s.job ?? {};
      if (j.state === 'running') { await new Promise((ok) => setTimeout(ok, 700)); continue; }
      if (j.state === 'failed') throw new Error(j.error);
      if (j.result?.failed?.length) throw new Error(j.result.failed[0].error);
      return j.result;
    }
  }

  function group(g) {
    const box = el('section.card.dq-group', { 'aria-label': g.reason });
    const recs = arr(g.records);
    let keep = g.keep;
    const head = el('div.dq-head', el('span.badge', KIND[g.kind] ?? g.kind), el('strong', g.reason),
      g.class === 'contradiction' && g.detail?.values ? el('span.small.muted', t('datenarchiv.quality.values', { values: g.detail.values.map((v) => fmt.num1(v)).join(' / '), unit: g.detail.unit ?? '' })) : null);
    const fields = [...new Set(recs.flatMap((r) => Object.keys(r).filter((k) => FIELD[k])))];
    const radios = g.class === 'probable' && g.action !== 'delete' && recs.length > 1;
    const table = el('div.dq-table');
    table.style.setProperty('--dq-cols', String(Math.max(1, recs.length)));
    table.append(el('span.dq-cell.dq-cell--h', ''), ...recs.map((r) => {
      const lab = el('span.dq-cell.dq-cell--h', `${KIND[g.kind] ?? g.kind} ${r.id}`);
      if (radios) {
        const rb = el('input', { type: 'radio', name: `keep-${g.id}`, value: String(r.id), checked: String(r.id) === String(keep), 'aria-label': t('datenarchiv.quality.keep_aria', { id: r.id }) });
        rb.addEventListener('change', () => { keep = String(r.id); });
        lab.prepend(el('label.dq-keep', rb, t('datenarchiv.quality.keep_label')));
      }
      return lab;
    }));
    for (const f of fields) {
      const vals = recs.map((r) => (r[f] === undefined ? '' : String(r[f])));
      const differs = new Set(vals).size > 1;
      table.append(el('span.dq-cell.dq-cell--k', FIELD[f]), ...recs.map((r) => {
        const v = r[f];
        const txt = v === undefined || v === null ? '–' : f === 'status' ? (STATUS_DE[v] ?? v) : String(v);
        return el('span.dq-cell', { class: `dq-cell${differs ? ' dq-cell--diff' : ''}`, title: txt },
          f === 'url' && v ? el('a', { href: v, target: '_blank', rel: 'noopener' }, txt) : txt);
      }));
    }
    const more = [];
    if (recs.some((r) => r.document)) {
      table.append(el('span.dq-cell.dq-cell--k', t('datenarchiv.quality.source')), ...recs.map((r) => el('span.dq-cell', { title: r.document?.title ?? '' },
        r.document ? (r.document.url ? el('a', { href: r.document.url, target: '_blank', rel: 'noopener' }, r.document.title) : r.document.title) : '–')));
    }
    if (recs.some((r) => r.slides)) {
      table.append(el('span.dq-cell.dq-cell--k', t('datenarchiv.quality.on_slides')), ...recs.map((r) => el('span.dq-cell', r.slides ? `${r.slides}` : '–')));
      more.push(el('p.small.muted', mark('info'), t('datenarchiv.quality.slides_note')));
    }
    if (g.count > recs.length) more.push(el('p.small.muted', t('datenarchiv.quality.more', { n: g.count - recs.length })));
    const btn = (label, decision, primary) => {
      const b = el(primary ? 'button.btn.btn--primary' : 'button.btn', { type: 'button' }, label);
      b.addEventListener('click', () => decide(g, decision, decision === 'merge' ? keep : undefined, box));
      return b;
    };
    const actions = el('div.row.dq-actions');
    if (g.state === 'rejected' || g.state === 'later') actions.append(btn(t('datenarchiv.quality.reopen'), 'reopen', true));
    else if (g.class === 'contradiction') actions.append(btn(t('datenarchiv.quality.dispute'), 'dispute', true), btn(t('datenarchiv.quality.ignore'), 'reject'), btn(t('datenarchiv.quality.later'), 'later'));
    else if (g.action === 'delete') actions.append(btn(t('common.action.delete'), 'delete', true), btn(t('datenarchiv.quality.keep'), 'reject'), btn(t('datenarchiv.quality.later'), 'later'));
    else actions.append(btn(t('datenarchiv.quality.merge'), 'merge', true), btn(t('datenarchiv.quality.not_duplicate'), 'reject'), btn(t('datenarchiv.quality.later'), 'later'));
    box.append(head, el('div.dq-scroll', table), ...more, actions);
    return box;
  }

  load();
  return () => { alive = false; };
}
