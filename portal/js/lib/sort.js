/**
 * Reihenfolge der Projekte und – mit derselben Wahl – der Foliensätze (Präsentationen) in jedem Projekt (Falk, 20.11.2026):
 * A–Z, Z–A, neueste/älteste zuerst. Die Wahl speichert Fundus für alle Geräte (project_sort, /api/portal/settings).
 * Namen vergleichen numerisch, damit „02 …“ vor „10 …“ steht (Collator der aktiven Sprache, lib/i18n.js).
 */
// i18n: done
import { t, collator } from './i18n.js';

export const SORTS = ['name_asc', 'name_desc', 'created_desc', 'created_asc'].map((value) => ({ value, label: t(`common.sort.${value}`) }));

const nameOf = (x) => x.title || x.project || x.slug || '';
const byName = (a, b) => collator.compare(nameOf(a), nameOf(b));

/** Kopie von list (Projekte oder Foliensätze, je mit title und created_at) in der gewählten Reihenfolge. */
export function sortedBy(list, sort) {
  const out = [...list];
  if (sort === 'name_desc') out.sort((a, b) => byName(b, a));
  else if (sort === 'created_desc') out.sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? '') || byName(a, b));
  else if (sort === 'created_asc') out.sort((a, b) => (a.created_at ?? '￿').localeCompare(b.created_at ?? '￿') || byName(a, b));
  else out.sort(byName);
  return out;
}
