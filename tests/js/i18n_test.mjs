/**
 * Unit tests of the portal i18n core (0.3.8 WP-I0, PLAN §8): resolveLang, chain, t with placeholders, plural (de/en,
 * 0/1/2/1000, zero), tn with nodes, fallback to de, missing keys, debug marks, the dictionaries, the early snippet in
 * index.html, and the formatters of lib/fmt.js in the chosen language (German byte-identical to before 0.3.8).
 *
 *   node tests/js/i18n_test.mjs            # German active (localStorage fundus-lang = de)
 *   node tests/js/i18n_test.mjs --lang en  # English active
 * No DOM needed: tn() treats objects as nodes.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const LANG = process.argv.includes('--lang') ? process.argv[process.argv.indexOf('--lang') + 1] : 'de';
const mem = { 'fundus-lang': LANG };
Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
  getItem: (k) => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = String(v); }, removeItem: (k) => { delete mem[k]; } } });

const PORTAL = join(import.meta.dirname, '..', '..', 'portal');
const i18n = await import(pathToFileURL(join(PORTAL, 'js', 'lib', 'i18n.js')).href);
const fmt = await import(pathToFileURL(join(PORTAL, 'js', 'lib', 'fmt.js')).href);
const state = await import(pathToFileURL(join(PORTAL, 'js', 'lib', 'state.js')).href);
const sort = await import(pathToFileURL(join(PORTAL, 'js', 'lib', 'sort.js')).href);
const de = (await import(pathToFileURL(join(PORTAL, 'js', 'i18n', 'de', 'index.js')).href)).default;
const en = (await import(pathToFileURL(join(PORTAL, 'js', 'i18n', 'en', 'index.js')).href)).default;

let passed = 0, failed = 0;
function check(name, cond, extra) {
  if (cond) passed++;
  else { failed++; console.error(`  FAIL ${name}${extra !== undefined ? ` – ${extra}` : ''}`); }
}
const eq = (a, b, name) => check(name, JSON.stringify(a) === JSON.stringify(b), `${JSON.stringify(a)} !== ${JSON.stringify(b)}`);

// ------------------------------------------------------------------ resolveLang / chain
eq(i18n.resolveLang('auto', ['de-CH']), 'de', "['de-CH'] → de");
eq(i18n.resolveLang('auto', ['fr-CH', 'de']), 'de', "['fr-CH','de'] → de");
eq(i18n.resolveLang('auto', ['en-US']), 'en', "['en-US'] → en");
eq(i18n.resolveLang('auto', []), 'en', '[] → en');
eq(i18n.resolveLang('auto', ['de-AT', 'en']), 'de', 'de-AT → de (prefix)');
eq(i18n.resolveLang('auto', ['pt-BR', 'fr']), 'en', 'unknown languages → en');
eq(i18n.resolveLang('de', ['en-US']), 'de', 'explicit choice wins');
eq(i18n.resolveLang('xx', ['de-CH']), 'de', 'unknown choice → auto');
eq(i18n.chainFor('de'), ['de'], 'chain de');
eq(i18n.chainFor('en'), ['en', 'de'], 'chain en → de');
eq(i18n.chainFor('fr'), ['fr', 'en', 'de'], 'chain fr → en → de');
eq(i18n.lang, LANG, `active language ${LANG}`);
eq(i18n.locale, LANG === 'de' ? 'de-CH' : 'en-GB', 'locale');
check('collator numeric', i18n.collator.compare('02 A', '10 A') < 0);

// ------------------------------------------------------------------ createTranslator
const warnings = [];
const mk = (chain, opts = {}) => i18n.createTranslator(chain, { warn: (m) => warnings.push(m), ...opts });
const D = { id: 'de', locale: 'de-CH', dict: {
  'x.a.hello': 'Hallo {name}', 'x.a.slides': { one: '{n} Folie', other: '{n} Folien' },
  'x.a.zero': { zero: 'keine Folien', one: '{n} Folie', other: '{n} Folien' }, 'x.a.only_de': 'nur deutsch',
  'x.a.link': 'Siehe {link} und {b}.' } };
const E = { id: 'en', locale: 'en-GB', dict: { 'x.a.hello': 'Hello {name}', 'x.a.slides': { one: '{n} slide', other: '{n} slides' },
  'x.a.zero': { zero: 'no slides', one: '{n} slide', other: '{n} slides' }, 'x.a.link': 'See {link} and {b}.' } };
const tde = mk([D]);
const ten = mk([E, D]);
eq(tde.t('x.a.hello', { name: 'Falk' }), 'Hallo Falk', 'placeholder de');
eq(ten.t('x.a.hello', { name: 'Falk' }), 'Hello Falk', 'placeholder en');
eq(tde.t('x.a.hello'), 'Hallo {name}', 'missing var stays');
for (const [n, d, e] of [[0, '0 Folien', '0 slides'], [1, '1 Folie', '1 slide'], [2, '2 Folien', '2 slides'], [1000, '1000 Folien', '1000 slides']]) {
  eq(tde.t('x.a.slides', { n }), d, `plural de ${n}`);
  eq(ten.t('x.a.slides', { n }), e, `plural en ${n}`);
}
eq(tde.t('x.a.slides', { n: '1’000', count: 1000 }), '1’000 Folien', 'count selects, n is shown');
eq(tde.t('x.a.slides', { n: '1', count: 1 }), '1 Folie', 'formatted n with count 1');
eq(tde.t('x.a.zero', { n: 0 }), 'keine Folien', 'zero de');
eq(ten.t('x.a.zero', { n: 0 }), 'no slides', 'zero en');
eq(ten.t('x.a.zero', { n: 1 }), '1 slide', 'zero object, one');
eq(ten.t('x.a.only_de'), 'nur deutsch', 'fallback to de');
eq(mk([E, D], { debug: true }).t('x.a.only_de'), '⟦de⟧ nur deutsch', 'debug marks fallback');
eq(ten.t('x.a.nope'), 'x.a.nope', 'missing key → key');
ten.t('x.a.nope');
eq(warnings.filter((w) => w.includes('x.a.nope')).length, 1, 'missing key warns once');
eq(mk([E, D], { debug: true }).t('x.a.nope2'), '⟦?⟧ x.a.nope2', 'debug marks missing');
check('has', ten.has('x.a.only_de') && !ten.has('x.a.nope'));
const node = { nodeType: 1, tag: 'a' }, bold = { nodeType: 1, tag: 'b' };
eq(tde.tn('x.a.link', { link: node, b: bold }), ['Siehe ', node, ' und ', bold, '.'], 'tn with nodes');
eq(ten.tn('x.a.link', { link: 'L', b: 2 }), ['See ', 'L', ' and ', '2', '.'], 'tn with text');
eq(tde.tn('x.a.hello', {}), ['Hallo ', '{name}'], 'tn missing var stays');
const pl = mk([{ id: 'pl', locale: 'pl', dict: { 'x.a.f': { one: '{n} plik', few: '{n} pliki', many: '{n} plików', other: '{n} pliku' } } }]);
eq([1, 2, 5, 22, 1.5].map((n) => pl.t('x.a.f', { n })), ['1 plik', '2 pliki', '5 plików', '22 pliki', '1.5 pliku'], 'CLDR categories (Polish)');

// ------------------------------------------------------------------ real dictionaries
check('de has keys', Object.keys(de).length > 200, Object.keys(de).length);
check('every en key in de', Object.keys(en).every((k) => k in de), Object.keys(en).filter((k) => !(k in de)).join(','));
const all = i18n.createTranslator([{ id: 'en', locale: 'en-GB', dict: en }, { id: 'de', locale: 'de-CH', dict: de }]);
const allDe = i18n.createTranslator([{ id: 'de', locale: 'de-CH', dict: de }]);
eq(allDe.t('common.count.slides', { n: 1 }), '1 Folie', 'common.count.slides de 1');
eq(allDe.t('common.count.slides', { n: 3 }), '3 Folien', 'common.count.slides de 3');
eq(all.t('common.count.slides', { n: 1 }), '1 slide', 'common.count.slides en 1');
eq(all.t('common.count.sets', { n: 2 }), '2 slide sets', 'common.count.sets en');
eq(allDe.t('nav.status.connected', { slides: allDe.t('nav.status.slides', { n: 6 }), projects: allDe.t('nav.status.projects', { n: 1 }) }),
  'verbunden · 6 Folien in 1 Projekten', 'status line de byte-identical');
eq(all.t('nav.status.connected', { slides: all.t('nav.status.slides', { n: 1 }), projects: all.t('nav.status.projects', { n: 1 }) }),
  'connected · 1 slide in 1 project', 'status line en');
eq(all.t('palette.action.continue', { scope: 'X' }).endsWith(': X'), true, 'palette title ends in ": {scope}" (palette.js relies on it)');

// ------------------------------------------------------------------ the early snippet in index.html = LANGS
const html = readFileSync(join(PORTAL, 'index.html'), 'utf8');
const snip = html.match(/var L = \{([^}]*)\}/);
check('snippet found', !!snip);
const snipLangs = Object.fromEntries([...(snip?.[1] ?? '').matchAll(/(\w+):\s*\['([^']+)',\s*'(ltr|rtl)'\]/g)].map((m) => [m[1], [m[2], m[3]]]));
eq(snipLangs, Object.fromEntries(i18n.LANGS.map((l) => [l.id, [l.locale, l.dir]])), 'index.html snippet lists the same languages as LANGS');
check('snippet falls back to en', /id = id \|\| 'en'/.test(html));

// ------------------------------------------------------------------ formatters in the active language
const now = Date.parse('2026-12-06T10:00:00Z');
const at = (sec) => new Date(now - sec * 1000).toISOString();
const D1 = 86400;
const nf = (n) => new Intl.NumberFormat(LANG === 'de' ? 'de-CH' : 'en-GB').format(n);   // grouping sign depends on the ICU build (’ or ')
const EXPECT = {
  de: {
    ago: [[30, 'vor weniger als 1 min'], [300, 'vor 5 min'], [3 * 3600, 'vor 3 h'], [30 * 3600, 'vor 30 h'], [3 * D1, 'vor 3 Tagen'],
      [90 * D1, 'vor 3 Monaten'], [3 * 365 * D1, 'vor 3 Jahren'], [-1500, 'in 25 min'], [-3 * D1, 'in 3 Tagen']],
    duration: [[82 * D1, '82 Tage'], [D1 + 3600, '1 Tag 1 h'], [3 * 3600 + 12 * 60, '3 h 12 min'], [600, '10 min']],
    hours: [[18.3, '18.3 h'], [150, '6.3 Tage'], [0.6, '36 min'], [24, '24 h']],
    days: [[-1237, `seit ${nf(1237)} Tagen`], [0, 'heute'], [955, 'in 955 Tagen']],
    short: [[20, 'vor 0 Min.'], [300, 'vor 5 Min.'], [3 * 3600, 'vor 3 Std.'], [3 * D1, 'vor 3 Tagen']],
    justNow: 'gerade eben', int: nf(1234), date: '06.12.2026', states: ['läuft', 'Achtung', 'Kritisch', 'Absichtlich aus', 'Keine Daten'],
    sorts: ['A–Z', 'Z–A', 'Neueste zuerst', 'Älteste zuerst'],
  },
  en: {
    ago: [[30, 'less than 1 min ago'], [300, '5 min ago'], [3 * 3600, '3 h ago'], [3 * D1, '3 days ago'], [-1500, 'in 25 min']],
    duration: [[82 * D1, '82 days'], [D1 + 3600, '1 day 1 h']],
    hours: [[150, '6.3 days']],
    days: [[-1237, '1,237 days ago'], [0, 'today'], [955, 'in 955 days']],
    short: [[300, '5 min ago'], [3 * D1, '3 days ago']],
    justNow: 'just now', int: '1,234', date: '06/12/2026', states: ['running', 'Attention', 'Critical', 'Off on purpose', 'No data'],
    sorts: ['A–Z', 'Z–A', 'Newest first', 'Oldest first'],
  },
}[LANG];
for (const [s, want] of EXPECT.ago) eq(fmt.ago(at(s), now), want, `fmt.ago ${s}s`);
for (const [s, want] of EXPECT.duration) eq(fmt.duration(s), want, `fmt.duration ${s}`);
for (const [h, want] of EXPECT.hours) eq(fmt.hours(h), want, `fmt.hours ${h}`);
for (const [d, want] of EXPECT.days) eq(fmt.days(d), want, `fmt.days ${d}`);
for (const [s, want] of EXPECT.short) eq(fmt.agoShort(at(s).replace('T', ' ').replace(/\.\d+Z$/, ''), { now }), want, `fmt.agoShort ${s}s`);
eq(fmt.agoShort(at(20), { now, justNow: true }), EXPECT.justNow, 'agoShort justNow');
eq(fmt.agoShort('2026-12-06T09:00:00+00:00', { now }), fmt.agoShort('2026-12-06 09:00:00', { now }), 'agoShort with and without zone');
eq(fmt.agoShort(null), '', 'agoShort empty');
eq(fmt.int(1234), EXPECT.int, 'fmt.int');
eq(fmt.date('2026-12-06T10:00:00Z'), EXPECT.date, 'fmt.date');
eq(fmt.dateLocal('2026-12-06T10:00:00Z', { day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'UTC' }), EXPECT.date, 'fmt.dateLocal');
eq(fmt.timeLocal('2026-12-06T10:05:00Z', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }), '10:05', 'fmt.timeLocal 24 h');
eq(['ok', 'warn', 'crit', 'off', 'unknown'].map((s) => state.word(s)), EXPECT.states, 'state words');
eq(sort.SORTS.map((o) => o.label), EXPECT.sorts, 'sort labels');
eq(sort.sortedBy([{ title: '10 B' }, { title: '02 A' }, { title: 'Äpfel' }], 'name_asc').map((x) => x.title), ['02 A', '10 B', 'Äpfel'], 'sortedBy numeric');

console.log(`${passed} ok, ${failed} fehlgeschlagen (${LANG})`);
process.exit(failed ? 1 : 0);
