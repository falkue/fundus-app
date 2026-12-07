/**
 * Forschung › Hypothese (#forschung?h=<id>): one readable document, no tabs.
 * Head: back link, code and title, the statement, one muted meta line and – when needed – one muted note line
 * (newer data, incomplete plan …). Sections: Ergebnis · Interpretation · Plan vor der Auswertung (with deviations) ·
 * Daten · Verwandt · Technische Details (collapsed: method, scripts, checksum, source, result versions, change log).
 * The frozen plan has no edit controls; changes are recorded as deviations only.
 * Data: GET /api/research/hypotheses/<id>; POST {action: 'interpret' | 'deviate'}.
 */
// i18n: done
import { el } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t, tn } from '../lib/i18n.js';
import { arr, kids, api, put, VERDICT, STATUS, KIND, DIRECTION, PREREG_FIELDS, TIMING, md, linkify, refHref, when, day, num,
  seriesLabel, findHref, normHyp } from './forschung-lib.js';
import { intervalPlot } from './forschung-svg.js';
import { interpretationSection, relatedList, logList, defs } from './forschung-teile.js';
import { backLink } from './forschung-finding.js';

export function render(root, ctx, id, alive) {
  const doc = el('article.fo-doc');
  root.append(doc);
  let h = null;

  async function load() {
    put(doc, el('p.fo-muted', t('forschung.common.loading')));
    try {
      h = normHyp(await api(`/hypotheses/${encodeURIComponent(id)}`));
      if (!alive()) return;
      draw();
      document.title = t('forschung.doc.title', { code: h.code ?? t('forschung.type.hypothesis') });
    } catch (e) { put(doc, backLink(), el('p', e.status === 404 ? t('forschung.hyp.not_found', { id }) : t('common.error.not_loadable', { msg: e.message }))); }
  }

  function draw() {
    const notes = noteLine(h);
    put(doc,
      backLink(),
      el('header.fo-doc__head',
        el('p.fo-doc__code', h.code ?? t('forschung.type.hypothesis')),
        el('h1', h.title || h.statement || h.code),
        h.title && h.statement && h.statement !== h.title ? el('p.fo-doc__lead', ...linkify(h.statement)) : null,
        el('p.fo-muted', kids(h.series ? seriesLabel(h.series) : t('forschung.series.none'), KIND[h.kind], h.visibility === 'internal' ? t('common.visibility.internal') : h.visibility === 'public' ? t('common.visibility.public') : null,
          h.status && h.status !== 'result' ? STATUS[h.status] : null, h.created_at ? t('forschung.doc.recorded_on', { date: day(h.created_at) }) : null).join(' · ')),
        notes ? el('p.fo-note', notes) : null,
        h.derived_from_finding ? el('p.fo-muted', tn('forschung.hyp.derived_from', { link: el('a', { href: findHref(h.derived_from_finding.id ?? h.derived_from_finding) }, h.derived_from_finding.code ?? t('forschung.hyp.a_finding')) })) : null),
      section(t('forschung.label.result'), resultBody()),
      section(t('forschung.label.interpretation'), h.result ? interpretationSection({ interp: h.interpretation, ctx, verdict: h.result.verdict, readOnly: h.status === 'withdrawn',
        save: async (sections) => {
          const r = await api(`/hypotheses/${h.id}`, { action: 'interpret', interpretation: sections, result_id: h.result.id ?? null, author: 'Falk (Portal)' });   // i18n-ignore: server value
          if (r?.id) { h = normHyp(r); return h.interpretation; }
          return null;
        } }) : el('p.fo-muted', t('forschung.hyp.interp_follows'))),
      section(t('forschung.hyp.plan_section'), planBody()),
      section(t('forschung.hyp.data_section'), dataBody()),
      section(t('forschung.doc.related'), relatedList({ links: h.links, theories: h.theories, extra: slides() })),
      technical());
  }
  const section = (title, body) => el('section.fo-sec', el('h2', title), body);

  // ---------------------------------------------------------------- Ergebnis
  function resultBody() {
    const r = h.result;
    if (!r) return el('p.fo-muted', h.status === 'withdrawn' ? (h.withdrawn_reason ? t('forschung.hyp.withdrawn_reason', { reason: h.withdrawn_reason }) : t('forschung.hyp.withdrawn')) : t('forschung.hyp.no_result'));
    const sampleOnly = r.sample_run || r.sample;
    const hasCI = Number.isFinite(r.estimate) && Number.isFinite(r.ci_low) && Number.isFinite(r.ci_high);
    const rows = arr(r.estimates).length ? arr(r.estimates) : hasCI ? [{ label: t('forschung.hyp.estimate'), estimate: r.estimate, ci_low: r.ci_low, ci_high: r.ci_high }] : [];
    return el('div.fo-result',
      el('p.fo-result__verdict', tn(sampleOnly ? 'forschung.hyp.verdict_sample' : 'forschung.hyp.verdict', { verdict: el('strong', capital(VERDICT[r.verdict] ?? r.verdict)) })),
      r.effect ? el('p', ...linkify(r.effect)) : null,
      defs([[t('forschung.prereg.sample'), r.n_text ?? (r.n ? fmt.int(r.n) : null)],
        [t('forschung.hyp.interval'), hasCI ? (r.unit ? t('forschung.hyp.interval_unit', { lo: num(r.ci_low), hi: num(r.ci_high), unit: r.unit }) : t('forschung.hyp.interval_value', { lo: num(r.ci_low), hi: num(r.ci_high) })) : r.ci_text ?? null],
        [t('forschung.hyp.caveats'), r.caveats ?? null], [t('forschung.hyp.result_on'), r.at ? day(r.at) : null]]),
      rows.length ? intervalPlot(rows) : null);
  }

  // ---------------------------------------------------------------- Plan vor der Auswertung
  function planBody() {
    const pre = h.prereg;
    if (!pre) return el('p.fo-muted', h.result ? t('forschung.hyp.no_plan_result') : t('forschung.hyp.no_plan'));
    const val = (k) => {
      const v = pre[k];
      if (k === 'direction') return DIRECTION[v] ?? v;
      if (k === 'data' && Array.isArray(v)) return v.length ? v.map((x) => (typeof x === 'string' ? x : x.ref)).join(', ') : null;
      return v;
    };
    const rows = PREREG_FIELDS.filter(([k]) => k !== 'statement' && k !== 'data').map(([k, label]) => [label, val(k)]);
    const devs = arr(h.deviations).slice().sort((a, b) => String(a.at).localeCompare(String(b.at)));
    const label = (k) => PREREG_FIELDS.find(([f]) => f === k)?.[1] ?? k;
    const devBox = el('div.fo-devs',
      devs.length ? el('h3', t('forschung.hyp.deviations')) : null,
      devs.length ? el('ul.fo-list', devs.map((d) => el('li', el('span.fo-muted', `${day(d.at)} · ${label(d.field)} · ${TIMING[d.timing] ?? ''} `), el('br'),
        el('span', d.after ?? ''), d.reason ? el('span.fo-muted', ` – ${d.reason}`) : null))) : null);
    const frozen = !!pre.frozen_at;
    const addB = frozen && h.status !== 'withdrawn' ? el('button.btn', { type: 'button' }, t('forschung.hyp.add_deviation')) : null;
    addB?.addEventListener('click', () => { addB.replaceWith(deviationForm(() => draw())); });
    return el('div',
      defs(rows),
      el('p.fo-muted', frozen ? t('forschung.hyp.frozen_on', { when: when(pre.frozen_at) }) : t('forschung.hyp.draft')),
      devBox, addB);
  }

  function deviationForm(done) {
    const pre = h.prereg ?? {};
    const fields = PREREG_FIELDS.filter(([k]) => k !== 'statement');
    const sel = el('select.input', { 'aria-label': t('forschung.dev.field') }, fields.map(([k, l]) => el('option', { value: k }, l)));
    sel.value = 'measures';
    const latest = (k) => { const ds = arr(h.deviations).filter((d) => d.field === k); return ds.length ? ds[ds.length - 1].after : (k === 'data' ? arr(pre.data).map((x) => x.ref ?? x).join(', ') : pre[k]); };
    const after = el('textarea.input', { rows: 2, 'aria-label': t('forschung.dev.after'), placeholder: t('forschung.dev.after_placeholder') });
    const reason = el('textarea.input', { rows: 2, 'aria-label': t('forschung.dev.reason'), placeholder: t('forschung.dev.reason_placeholder') });
    const timing = el('select.input', { 'aria-label': t('forschung.dev.timing') }, Object.entries(TIMING).map(([v, l]) => el('option', { value: v }, l)));
    const msg = el('p.fo-muted', t('forschung.dev.hint'));
    const ok = el('button.btn.btn--primary', { type: 'button' }, t('forschung.dev.submit'));
    const cancel = el('button.btn', { type: 'button', on: { click: done } }, t('common.action.cancel'));
    ok.addEventListener('click', async () => {
      if (!after.value.trim() || !reason.value.trim()) { msg.textContent = t('forschung.dev.required'); return; }
      ok.disabled = true;
      try {
        const r = await api(`/hypotheses/${h.id}`, { action: 'deviate', field: sel.value, before: String(latest(sel.value) ?? ''), after: after.value.trim(), reason: reason.value.trim(), timing: timing.value, author: 'Falk (Portal)' });   // i18n-ignore: server value
        ctx.toast(t('forschung.dev.saved'));
        if (r?.id) h = normHyp(r); else { await load(); return; }
        done();
      } catch (e) { ok.disabled = false; msg.textContent = t('common.error.not_saved', { msg: e.message }); }
    });
    const row = (l, c) => el('label.fo-form__row', el('span', l), c);
    return el('div.fo-form', row(t('forschung.dev.field'), sel), row(t('forschung.dev.after'), after), row(t('forschung.dev.reason'), reason), row(t('forschung.dev.timing'), timing), msg, el('div.fo-form__bar', ok, cancel));
  }

  // ---------------------------------------------------------------- Daten, Folien
  function dataBody() {
    const inputs = arr(h.result?.inputs ?? h.prereg?.data).map((x) => (typeof x === 'string' ? { ref: x } : x)).filter((x) => x.ref);
    if (!inputs.length) return el('p.fo-muted', typeof h.prereg?.data === 'string' ? h.prereg.data : t('forschung.hyp.no_datasets'));
    return el('ul.fo-list', inputs.map((x) => el('li', refHref(x.ref) ? el('a', { href: refHref(x.ref) }, x.title ?? x.ref) : el('span', x.title ?? x.ref),
      x.version || x.stale ? el('span.fo-muted', ` · ${kids(x.version ? t('forschung.hyp.used_version', { v: x.version }) : null, x.stale ? t('forschung.hyp.current_version', { v: x.current_version }) : null).join(', ')}`) : null)));
  }
  function slides() {
    return arr(h.result?.outputs).filter((o) => o.kind === 'exhibit').map((o) => el('li', el('span.fo-muted', t('forschung.hyp.slide_prefix')),
      el('a', { href: `#folien?p=${encodeURIComponent(o.project ?? String(o.ref).split('/')[0])}` }, o.title ?? o.ref)));
  }

  // ---------------------------------------------------------------- Technische Details
  function technical() {
    const r = h.result;
    const pre = h.prereg;
    const rs = arr(h.results);
    return el('details.fo-tech', el('summary', t('forschung.doc.technical')),
      el('div.fo-tech__body',
        r?.method_doc ? el('div', el('h3', t('forschung.prereg.method')), md(r.method_doc)) : pre?.method ? el('div', el('h3', t('forschung.prereg.method')), el('p', pre.method)) : null,
        r?.robustness ? el('div', el('h3', t('forschung.hyp.robustness')), md(r.robustness)) : null,
        defs([
          [t('forschung.hyp.scripts'), arr(r?.scripts).length ? el('ul.fo-list', arr(r.scripts).map((s) => el('li', el('code', String(s.path ?? s).split('/').pop()), s.sha256 ? el('span.fo-muted', ` · SHA-256 ${s.sha256}`) : null))) : null],
          [t('forschung.hyp.run_log'), r?.run_log ?? null], [t('forschung.hyp.environment'), r?.environment ?? null],
          [t('forschung.hyp.plan_checksum'), pre?.sha256 ? (pre.sha_ok === false ? t('forschung.hyp.checksum_mismatch', { sha: pre.sha256 }) : `SHA-256 ${pre.sha256}`) : null],
          [t('forschung.doc.source'), kids(h.source, pre?.source && pre.source !== h.source ? pre.source : null).join(' · ') || null],
          [t('forschung.hyp.results'), rs.length > 1 ? el('ul.fo-list', rs.map((x) => el('li', `${day(x.at)} · ${VERDICT[x.verdict] ?? x.verdict}`, x.sample_run || x.sample ? el('span.fo-muted', t('forschung.hyp.sample_run_suffix')) : null,
            x === h.result ? el('span.fo-muted', t('forschung.hyp.current_suffix')) : null))) : null],
          [t('forschung.doc.identifier'), h.ref ?? `hypothesis:${h.id}`]]),
        el('div', el('h3', t('forschung.doc.history')), logList(h.log))));
  }

  load();
}

const capital = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);

/** One muted line with the integrity notes in plain words (no boxes). */
function noteLine(h) {
  const out = [];
  for (const f of arr(h.flags)) {
    if (f.flag === 'data_newer_than_result') {
      const d = arr(f.detail);
      out.push(d.length === 1 ? t('forschung.flag.data_newer_one', { v: d[0].used, ref: d[0].ref }) : d.length ? t('forschung.flag.data_newer_many', { n: d.length }) : t('forschung.flag.data_newer'));
    } else if (f.flag === 'prereg_incomplete') {
      const d = arr(f.detail).map((k) => PREREG_FIELDS.find(([x]) => x === k)?.[1] ?? k);
      out.push(d.length ? t('forschung.flag.prereg_incomplete_fields', { fields: d.join(', ') }) : t('forschung.flag.prereg_incomplete'));
    } else if (f.flag === 'prereg_missing') out.push(t('forschung.flag.prereg_missing'));
    else if (f.flag === 'sample_only') out.push(t('forschung.flag.sample_only'));
    else if (f.flag === 'prereg_hash_mismatch') out.push(t('forschung.flag.prereg_hash_mismatch'));
    else if (f.flag === 'deviation_after_data') out.push(t('forschung.flag.deviation_after_data'));
    else if (f.flag === 'prereg_after_result') out.push(t('forschung.flag.prereg_after_result'));
    else if (f.flag === 'prereg_time_unknown') out.push(t('forschung.flag.prereg_time_unknown'));
  }
  return out.join(' · ');
}
