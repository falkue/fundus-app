/**
 * Wörterbuch English (British English, Glossar: ../glossary.json): führt die Bereichsdateien zusammen (PLAN §2.2).
 * Jeder Bereich gehört einem Arbeitspaket (PLAN §7) und hat in jeder Sprache eine Datei gleichen Namens. Die Bereiche
 * werden mit dem ?v= dieser Datei geladen (lib/i18n.js hängt das ?v= von main.js an), damit ein Release den Cache erneuert.
 * Ein Schlüssel in zwei Bereichen ist ein Fehler (Konsole; der Wächter-Test tests/js/i18n_guard_test.mjs prüft das auch).
 */
// i18n: done
export const AREAS = ['common', 'nav', 'palette', 'fmt', 'state', 'kit', 'heute', 'folien', 'pruef', 'selbst', 'review', 'belege',
  'medien', 'daten', 'datendetail', 'datenarchiv', 'forschung', 'admin', 'cloud', 'stats', 'tour'];

const v = new URL(import.meta.url).search;
const mods = await Promise.all(AREAS.map((a) => import(new URL(`./${a}.js${v}`, import.meta.url).href)));
const dict = {};
mods.forEach((m, i) => {
  for (const [k, val] of Object.entries(m.default ?? {})) {
    if (Object.prototype.hasOwnProperty.call(dict, k)) console.error(`i18n en: duplicate key ${k} (${AREAS[i]})`);
    dict[k] = val;
  }
});
export default dict;
