/**
 * KI-Einschätzung je Ansicht (aus interpretations.json, erzeugt von interpret.py auf Hero
 * mit lokalem Modell). Karte im Stil von Falks AiInsightCard: violetter Hauch, Tag,
 * Einschätzung, Handlungsfelder mit Prioritäts-Pill, Fusszeile mit Modell und Stand.
 * Fehlt die Datei oder die Ansicht → Karte „noch keine Einschätzung“ (oder gar nichts).
 */
// i18n: done
import { el, badge, headline } from '../lib/dom.js';
import * as fmt from '../lib/fmt.js';
import { t } from '../../../js/lib/i18n.js';

const PRIO = { hoch: [t('state.severity.high'), 'crit'], mittel: [t('state.severity.med'), 'warn'], niedrig: [t('state.severity.low'), 'unknown'] };
const CATEGORY_VIEW = { exposure: '#exposition', patch: '#patches', eol: '#patches', backup: '#sicherung', service: '#dienste', capacity: '#verlauf', hardware: '#landschaft', ai: '#ki' };

export function insightCard(viewId, interp, data, { quiet = false } = {}) {
  const v = interp?.views?.[viewId] ?? null;
  const c = el('section.ai-card', { 'aria-label': t('stats.insight.aria') });
  c.append(el('div.ai-card__tag', t('stats.insight.tag', { model: v?.model ?? interp?.model ?? t('stats.insight.local_model') })));
  if (!interp || !v) {
    if (quiet) return null;
    c.append(el('p.ai-card__text', t('stats.insight.none')));
    c.append(el('p', interp?.skipped ? t('stats.insight.skipped', { reason: interp.skipped }) : t('stats.insight.missing')));
    return c;
  }
  c.append(el('p.ai-card__text', v.assessment ?? t('stats.insight.no_assessment')));
  const actions = Array.isArray(v.actions) ? v.actions : [];
  if (actions.length) {
    c.append(el('div.ai-card__label', t('stats.insight.actions')));
    const ul = el('ul.ai-card__actions');
    // Handlungsfeld gilt als erledigt, wenn ALLE verwiesenen Befunde nicht mehr offen sind
    const open = new Set((data?.findings ?? []).map((x) => x.id));
    const isDone = (a) => { const r = (a.refs ?? []).filter(Boolean); return r.length > 0 && r.every((id) => !open.has(id)); };
    const sorted = [...actions].sort((x, y) => isDone(x) - isDone(y));
    for (const a of sorted) {
      const done = isDone(a);
      const [word, tone] = done ? [t('stats.insight.done'), 'ok'] : (PRIO[a.priority] ?? ['–', 'unknown']);
      const li = el(done ? 'li.ai-card__action.is-done' : 'li.ai-card__action');
      li.append(el('div.ai-card__action-head', badge(word, tone), el('strong', a.title ?? '–')));
      if (a.why) li.append(el('p.ai-card__why', a.why));
      const refs = (a.refs ?? []).filter(Boolean);
      if (refs.length) {
        const row = el('div.ai-card__refs');
        for (const id of refs) {
          const f = data?.findings?.find((x) => x.id === id);
          const solved = (data?.findingsResolved ?? []).find((x) => x.id === id);
          row.append(f
            ? el('a.ai-card__ref', { href: CATEGORY_VIEW[f.category] ?? '#lage', title: f.title }, f.title)
            : el('span.ai-card__ref.is-resolved', { title: t('stats.insight.resolved_title') }, t('stats.insight.resolved', { title: solved?.title ?? id })));
        }
        li.append(row);
      }
      ul.append(li);
    }
    c.append(ul);
  }
  const stale = isStale(interp, data);
  const foot = el('div.ai-card__foot',
    el('span', t('stats.insight.foot', { model: v.model ?? interp.model ?? t('stats.insight.model_unknown'), when: v.at ? fmt.ago(v.at) : interp.generated ? fmt.ago(interp.generated) : t('stats.pubtype.unknown') })),
    el('span', t('stats.insight.disclaimer')));
  const outdated = actions.some((a) => (a.refs ?? []).some((id) => id && !(data?.findings ?? []).some((x) => x.id === id)));
  if (stale || outdated) foot.append(el('span.ai-card__stale', outdated
    ? t('stats.insight.outdated')
    : t('stats.insight.stale', { date: fmt.dateTime(interp.basis) })));
  c.append(foot);
  return c;
}

function isStale(interp, data) {
  const basis = fmt.parseDate(interp?.basis), gen = fmt.parseDate(data?.generated);
  return !!(basis && gen && gen - basis > 3 * 3.6e6);
}
export { headline };
