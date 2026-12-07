#!/usr/bin/env node
/**
 * i18n guard of the Fundus portal (0.3.8 WP-I0, PLAN §3 „Wächter-Test“). Runs in pytest (tests/test_portal_i18n.py).
 *
 *   node tests/js/i18n_guard_test.mjs [--files a.js,b.js] [--until '<line start>'] [--strict] [--root portal]
 *
 * Checks
 *   1. Converted files – every JS file with the marker `// i18n: done` in its first 15 lines or right after its head
 *      comment (and every file given with --files) – contain no German-looking UI literal. Exceptions carry
 *      `// i18n-ignore: <reason>` on the same line; the reason is mandatory. index.html with `<!-- i18n: done -->`: every
 *      German text and title/aria-label/placeholder/content attribute has its data-i18n* attribute.
 *   2. Every literal key in t('…') / tn('…') / has('…') and every data-i18n* key in index.html exists in de.
 *   3. Every key of another language exists in de; same placeholders as de; plural objects have `other` and every
 *      CLDR category of the language (de, en: one + other); only zero/one/two/few/many/other.
 *   4. No key in two area files; every key starts with the area of its file; every language has the same area files and
 *      its index.js lists exactly them.
 *   5. Glossary (portal/js/i18n/glossary.json): a value of another language contains no `avoid` word of a term whose
 *      `match` hits the German value (no match: for every value).
 *   6. In converted files: no local name `t` where t is imported from i18n.js (shadowing); no 'de-CH', no localeCompare(…, 'de') (only lib/i18n.js and lib/fmt.js may), and no language
 *      switch in code (PLAN §3.0): `=== 'en'`, `=== 'de'`, `!== 'en'`, `? 'de' :` … outside lib/i18n.js.
 *   7. --strict (from WP-T): every file reachable from main.js carries the marker, and every de key has a value in every
 *      other language.
 * --until '<text>': with --files, only the lines before the first line that contains the text (split packages I9, I15).
 * Exit code 1 on any problem; prints one line per problem.
 */
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { join, relative, resolve, basename } from 'node:path';
import { pathToFileURL } from 'node:url';
import { lex, classify, walk, reachable } from './lib/i18n-lex.mjs';

const args = process.argv.slice(2);
const opt = (k) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : null; };
const ROOT = resolve(opt('--root') ?? join(import.meta.dirname, '..', '..', 'portal'));
const FILES = (opt('--files') ?? '').split(',').map((s) => s.trim()).filter(Boolean).map((f) => resolve(f));
const UNTIL = opt('--until');
const STRICT = args.includes('--strict');
const I18N = join(ROOT, 'js', 'i18n');
const SOURCE = 'de';
const problems = [];
const bad = (check, where, msg) => problems.push(`[${check}] ${where}: ${msg}`);
const rel = (f) => relative(process.cwd(), f);

// ------------------------------------------------------------------ dictionaries
const langs = readdirSync(I18N, { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).sort();
const areaFiles = (l) => readdirSync(join(I18N, l)).filter((f) => f.endsWith('.js') && f !== 'index.js').map((f) => f.slice(0, -3)).sort();
const dicts = {};          // lang → {key: value}
const owner = {};          // lang → {key: area}
for (const l of langs) {
  dicts[l] = {}; owner[l] = {};
  for (const a of areaFiles(l)) {
    const file = join(I18N, l, `${a}.js`);
    const mod = await import(pathToFileURL(file).href);
    const d = mod.default ?? {};
    for (const [k, v] of Object.entries(d)) {
      if (owner[l][k]) bad(4, `${l}/${a}.js`, `key ${k} also in ${owner[l][k]}.js`);
      if (!k.startsWith(`${a}.`)) bad(4, `${l}/${a}.js`, `key ${k} does not start with the area '${a}.'`);
      if (!/^[a-z0-9_]+(\.[a-z0-9_]+){2,3}$/.test(k)) bad(4, `${l}/${a}.js`, `key ${k}: 3–4 parts of a–z, 0–9, _`);
      owner[l][k] = a; dicts[l][k] = v;
    }
  }
  const idx = readFileSync(join(I18N, l, 'index.js'), 'utf8').match(/AREAS\s*=\s*\[([\s\S]*?)\]/);
  const listed = idx ? [...idx[1].matchAll(/'([a-z0-9_]+)'/g)].map((m) => m[1]).sort() : [];
  if (JSON.stringify(listed) !== JSON.stringify(areaFiles(l))) bad(4, `${l}/index.js`, `AREAS ${listed.join(' ')} ≠ files ${areaFiles(l).join(' ')}`);
}
for (const l of langs) {
  if (l === SOURCE) continue;
  const miss = areaFiles(SOURCE).filter((a) => !areaFiles(l).includes(a));
  if (miss.length) bad(4, `${l}/`, `area files missing: ${miss.join(', ')}`);
}

// ------------------------------------------------------------------ check 3: languages against de
const PLURAL_CATS = ['zero', 'one', 'two', 'few', 'many', 'other'];
const LANGS_SRC = readFileSync(join(ROOT, 'js', 'lib', 'i18n.js'), 'utf8');
const localeOf = (l) => LANGS_SRC.match(new RegExp(`id:\\s*'${l}'[^}]*locale:\\s*'([^']+)'`))?.[1] ?? l;
const holes = (v) => {
  const vals = v && typeof v === 'object' ? Object.values(v) : [v];
  return [...new Set(vals.flatMap((s) => [...String(s).matchAll(/\{(\w+)\}/g)].map((m) => m[1])))].sort().join(',');
};
function checkValue(l, k, v) {
  if (typeof v === 'string') return;
  if (!v || typeof v !== 'object' || Array.isArray(v)) { bad(3, `${l}/${owner[l][k]}.js`, `${k}: value must be a string or a plural object`); return; }
  const extra = Object.keys(v).filter((c) => !PLURAL_CATS.includes(c));
  if (extra.length) bad(3, `${l}/${owner[l][k]}.js`, `${k}: unknown plural categories ${extra.join(', ')}`);
  const need = new Set(['other', ...new Intl.PluralRules(localeOf(l)).resolvedOptions().pluralCategories]);
  for (const c of need) if (typeof v[c] !== 'string') bad(3, `${l}/${owner[l][k]}.js`, `${k}: plural category '${c}' missing`);
}
for (const l of langs) {
  for (const [k, v] of Object.entries(dicts[l])) {
    checkValue(l, k, v);
    if (l === SOURCE) continue;
    if (!(k in dicts[SOURCE])) { bad(3, `${l}/${owner[l][k]}.js`, `key ${k} not in ${SOURCE}`); continue; }
    if (holes(v) !== holes(dicts[SOURCE][k])) bad(3, `${l}/${owner[l][k]}.js`, `${k}: placeholders {${holes(v)}} ≠ ${SOURCE} {${holes(dicts[SOURCE][k])}}`);
  }
}

// ------------------------------------------------------------------ check 5: glossary
const glossary = JSON.parse(readFileSync(join(I18N, 'glossary.json'), 'utf8'));
const textOf = (v) => (v && typeof v === 'object' ? Object.values(v).join(' ') : String(v ?? ''));
for (const term of glossary) {
  if (!term.avoid?.length) continue;
  const m = term.match ? new RegExp(term.match, 'i') : null;
  const avoid = term.avoid.map((w) => new RegExp(`(^|[^\\p{L}])${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}([^\\p{L}]|$)`, 'iu'));
  for (const l of langs) {
    if (l === SOURCE) continue;
    for (const [k, v] of Object.entries(dicts[l])) {
      if (m && !m.test(textOf(dicts[SOURCE][k]))) continue;
      const hit = term.avoid.find((w, i) => avoid[i].test(textOf(v)));
      if (hit) bad(5, `${l}/${owner[l][k]}.js`, `${k}: “${hit}” – glossary: ${term.de} = ${term.en}${term.note ? ` (${term.note})` : ''}`);
    }
  }
}

// ------------------------------------------------------------------ portal files
const jsFiles = [...walk(join(ROOT, 'js')), ...(existsSync(join(ROOT, 'stats', 'js')) ? walk(join(ROOT, 'stats', 'js')) : [])].map((f) => resolve(f));
const MARK = /^\s*\/\/\s*i18n:\s*done\b/;
/** Marker in the first 15 lines or within three lines after the head comment. */
function marked(src) {
  const lines = src.split('\n');
  if (lines.slice(0, 15).some((l) => MARK.test(l))) return true;
  let i = 0;
  if (/^\s*\/\*/.test(lines[0] ?? '')) { while (i < lines.length && !/\*\//.test(lines[i])) i++; i++; }
  else while (i < lines.length && /^\s*\/\//.test(lines[i])) i++;
  return lines.slice(i, i + 3).some((l) => MARK.test(l));
}
const LOCALE_EXEMPT = ['js/lib/i18n.js', 'js/lib/fmt.js'].map((p) => resolve(ROOT, p));
const LANGSWITCH = [/[!=]==?\s*['"](de|en)['"]/, /['"](de|en)['"]\s*[!=]==?/, /\?\s*['"](de|en)['"]\s*:/];

function checkFile(file, src) {
  let lines = src.split('\n');
  let limit = lines.length;
  if (UNTIL && FILES.includes(file)) { const i = lines.findIndex((l) => l.includes(UNTIL)); if (i >= 0) limit = i; }
  const where = (n) => `${rel(file)}:${n}`;
  // 1: German UI literals
  for (const tk of lex(src)) {
    if (tk.line > limit) continue;
    const c = classify(tk, src);
    if (!c || c.cls === 'en') continue;
    const line = lines[tk.line - 1] ?? '';
    if (/i18n-ignore:\s*\S/.test(line)) continue;
    bad(1, where(tk.line), /i18n-ignore/.test(line) ? `i18n-ignore without a reason: ${JSON.stringify(tk.text)}` : `German UI text ${JSON.stringify(tk.text)}`);
  }
  // 6: locales and language switches
  lines.slice(0, limit).forEach((l, i) => {
    const code = l.replace(/\/\/.*$/, '');
    if (/i18n-ignore:\s*\S/.test(l)) return;
    if (!LOCALE_EXEMPT.includes(file) && (/['"]de-CH['"]/.test(code) || /localeCompare\([^)]*['"]de['"]/.test(code))) bad(6, where(i + 1), `fixed locale – use fmt.* or i18n.collator: ${l.trim().slice(0, 100)}`);
    if (file !== resolve(ROOT, 'js/lib/i18n.js') && LANGSWITCH.some((re) => re.test(code))) bad(6, where(i + 1), `language switch in code (PLAN §3.0: languages are data): ${l.trim().slice(0, 100)}`);
  });
  // 6b: a file that imports t must not shadow it (a local `t` silently breaks every t('…') in its scope)
  if (/import\s*\{[^}]*\bt\b[^}]*\}\s*from\s*['"][^'"]*i18n\.js['"]/.test(src)) {
    lines.slice(0, limit).forEach((l, i) => {
      const code = l.replace(/\/\/.*$/, '');
      if (/\b(const|let|var)\s+t\s*=|\(\s*t\s*\)\s*=>|\bt\s*=>|\(\s*t\s*,|,\s*t\s*\)\s*=>|function\s*\w*\s*\(\s*t\b/.test(code)) bad(6, where(i + 1), `local name t shadows the translator t(): ${l.trim().slice(0, 100)}`);
    });
  }
}

const sources = new Map(jsFiles.map((f) => [f, readFileSync(f, 'utf8')]));
for (const f of FILES) if (!sources.has(f)) sources.set(f, readFileSync(f, 'utf8'));
const checked = [];
for (const [f, src] of sources) {
  if (FILES.length ? FILES.includes(f) : marked(src)) { checkFile(f, src); checked.push(f); }
}

// 2: keys used in code exist in de
const KEYCALL = /\b(t|tn|has)\(\s*$/;
for (const [f, src] of sources) {
  if (f.startsWith(I18N)) continue;
  for (const tk of lex(src)) {
    if (tk.kind !== 'str') continue;
    const ctx = src.slice(Math.max(0, tk.start - 12), tk.start);
    if (!KEYCALL.test(ctx)) continue;
    if (!/^[a-z0-9_]+(\.[a-z0-9_]+)+$/.test(tk.text)) continue;
    if (!(tk.text in dicts[SOURCE])) bad(2, `${rel(f)}:${tk.line}`, `key ${tk.text} not in ${SOURCE}`);
  }
}

// index.html: data-i18n keys exist (2); with the marker, German texts and attributes carry data-i18n* (1)
const htmlFile = join(ROOT, 'index.html');
if (existsSync(htmlFile)) {
  const html = readFileSync(htmlFile, 'utf8');
  for (const m of html.matchAll(/data-i18n(?:-[a-z-]+)?="([^"]+)"/g)) if (!(m[1] in dicts[SOURCE])) bad(2, `${rel(htmlFile)}`, `key ${m[1]} not in ${SOURCE}`);
  if (/<!--\s*i18n:\s*done\b/.test(html) && (!FILES.length || FILES.includes(resolve(htmlFile)))) {
    const body = html.replace(/<!--[\s\S]*?-->/g, '').replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<script[\s\S]*?<\/script>/g, '').replace(/<style[\s\S]*?<\/style>/g, '');
    for (const m of body.matchAll(/<([a-zA-Z][\w-]*)([^>]*)>([^<]*)/g)) {
      const [, tag, attrs, text] = m;
      const de = (s) => { const c = classify({ text: s, start: 0, holes: 0 }, ''); return c && c.cls !== 'en'; };
      for (const a of attrs.matchAll(/\b(title|aria-label|placeholder|content)="([^"]+)"/g)) {
        if (de(a[2]) && !new RegExp(`data-i18n-${a[1]}=`).test(attrs)) bad(1, rel(htmlFile), `<${tag} ${a[1]}="${a[2]}"> without data-i18n-${a[1]}`);
      }
      if (text.trim() && de(text.trim()) && !/data-i18n=/.test(attrs) && tag !== 'title') bad(1, rel(htmlFile), `<${tag}>${text.trim()} without data-i18n`);
      if (tag === 'title' && text.trim() && !/data-i18n=/.test(attrs)) bad(1, rel(htmlFile), '<title> without data-i18n');
    }
  }
}

// 7: strict
if (STRICT) {
  const live = reachable(join(ROOT, 'js', 'main.js'));
  for (const f of live) {
    if (f.startsWith(I18N)) continue;
    if (!marked(readFileSync(f, 'utf8'))) bad(7, rel(f), 'reachable from main.js but not marked // i18n: done');
  }
  for (const l of langs) {
    if (l === SOURCE) continue;
    const miss = Object.keys(dicts[SOURCE]).filter((k) => !(k in dicts[l]));
    if (miss.length) bad(7, `${l}/`, `${miss.length} keys without a value, e.g. ${miss.slice(0, 5).join(', ')}`);
  }
}

if (problems.length) {
  for (const p of problems) console.error(p);
  console.error(`\ni18n guard: ${problems.length} problem(s) in ${checked.length} checked file(s).`);
  process.exit(1);
}
console.log(`i18n guard: ok – ${checked.length} converted file(s), ${langs.length} languages, ${Object.keys(dicts[SOURCE]).length} keys${STRICT ? ' (strict)' : ''}.`);
