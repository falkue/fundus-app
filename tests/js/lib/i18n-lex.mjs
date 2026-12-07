/**
 * Lexer and classifier for German UI strings in the Fundus portal (0.3.8 WP-I0). Shared by the inventory
 * (docs/v0.3.8/tools/i18n-inventory.mjs), the guard (tests/js/i18n_guard_test.mjs) and tools/i18n-status.mjs.
 *
 * lex(src)            → [{kind:'str'|'tpl', text, line, start, end, holes}] (comments skipped, regex literals skipped)
 * classify(tok, src)  → null | {cls:'sentence'|'label'|'en', words}
 * walk(dir)           → every .js below dir (without vendor/ and the dictionaries i18n/)
 * reachable(entry)    → Set of absolute paths reachable from entry (static, re-export and dynamic imports)
 * scanJs(file) / scanHtml(file) → per-file rows and counts (as the inventory prints them)
 */
import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';

// ------------------------------------------------------------------ lexer
/** Returns [{kind:'str'|'tpl', text, line, start, end, holes}] for one JS source. */
export function lex(src) {
  const out = [];
  let i = 0, line = 1, lastSig = '';   // last significant char/word (for regex detection)
  const n = src.length;
  // a '/' starts a regex literal after an operator, an opening bracket or a keyword (else it divides)
  const regexAfter = (sig) => sig === '' || /[(,=:[!&|?{};+\-*%<>~^]$/.test(sig) || /\b(return|typeof|case|of|in|else|do|void|delete|throw|new)$/.test(sig);
  const regexOK = () => regexAfter(lastSig);
  function skipRegex() {
    i++; let cls = false;
    while (i < n && (src[i] !== '/' || cls)) { if (src[i] === '\\') i++; else if (src[i] === '[') cls = true; else if (src[i] === ']') cls = false; else if (src[i] === '\n') break; i++; }
    i++; while (/[a-z]/i.test(src[i] ?? '')) i++;
  }
  function readStr(q) {
    const start = i, l0 = line; i++;
    let s = '';
    while (i < n && src[i] !== q) {
      if (src[i] === '\\') { s += src[i + 1] === 'n' ? '\n' : src[i + 1]; i += 2; continue; }
      if (src[i] === '\n') line++;
      s += src[i++];
    }
    i++;
    out.push({ kind: 'str', text: s, line: l0, start, end: i, holes: 0 });
  }
  function readTpl() {
    const start = i, l0 = line; i++;
    let s = '', holes = 0;
    while (i < n && src[i] !== '`') {
      if (src[i] === '\\') { s += src[i + 1]; i += 2; continue; }
      if (src[i] === '$' && src[i + 1] === '{') {
        holes++; s += '{…}'; i += 2;
        let depth = 1, sig = '{';
        // nested code: strings/templates inside are lexed too (they are UI strings of their own); regex literals and
        // comments are skipped like at the top level (WP-T: a regex such as /[{}']/ in a hole used to derail the lexer)
        while (i < n && depth > 0) {
          const c = src[i];
          if (c === '/' && src[i + 1] === '/') { while (i < n && src[i] !== '\n') i++; continue; }
          if (c === '/' && src[i + 1] === '*') { const e = src.indexOf('*/', i + 2); const end = e < 0 ? n : e + 2; line += (src.slice(i, end).match(/\n/g) ?? []).length; i = end; continue; }
          if (c === '{') depth++;
          else if (c === '}') { depth--; if (depth === 0) break; }
          if (c === "'" || c === '"') { readStr(c); sig = 'x'; continue; }
          if (c === '`') { readTpl(); sig = 'x'; continue; }
          if (c === '/' && regexAfter(sig)) { skipRegex(); sig = 'x'; continue; }
          if (c === '\n') { line++; i++; continue; }
          if (/\s/.test(c)) { i++; continue; }
          if (/[A-Za-z_$]/.test(c)) { let w = ''; while (i < n && /[\w$]/.test(src[i])) w += src[i++]; sig = w; continue; }
          sig = c; i++;
        }
        i++;
        continue;
      }
      if (src[i] === '\n') line++;
      s += src[i++];
    }
    i++;
    out.push({ kind: 'tpl', text: s, line: l0, start, end: i, holes });
  }
  while (i < n) {
    const c = src[i];
    if (c === '\n') { line++; i++; continue; }
    if (c === '/' && src[i + 1] === '/') { while (i < n && src[i] !== '\n') i++; continue; }
    if (c === '/' && src[i + 1] === '*') { const e = src.indexOf('*/', i + 2); const end = e < 0 ? n : e + 2; line += (src.slice(i, end).match(/\n/g) ?? []).length; i = end; continue; }
    if (c === "'" || c === '"') { readStr(c); lastSig = 'x'; continue; }
    if (c === '`') { readTpl(); lastSig = 'x'; continue; }
    if (c === '/' && regexOK()) { skipRegex(); lastSig = 'x'; continue; }
    if (/\s/.test(c)) { i++; continue; }
    if (/[A-Za-z_$]/.test(c)) { let w = ''; while (i < n && /[\w$]/.test(src[i])) w += src[i++]; lastSig = w; continue; }
    lastSig = c; i++;
  }
  return out;
}

// ------------------------------------------------------------------ classification
const DE_WORDS = new Set(('der die das den dem des ein eine einen einem einer und oder nicht kein keine keinen noch schon nur mit ohne für von vom zum zur im ins ist sind wird werden wurde hat haben '
  + 'auf aus bei nach über unter vor seit bis alle alles jetzt hier dort neu neue neuen bitte gibt mehr weniger erst dann wenn als wie was wer wo sich sie du dich dein deine '
  + 'eigene eigenen ganze ganzen lässt lassen zurück weiter fertig gerade beim am an').split(' '));
const DE_LOWER_LABELS = new Set(('offen erledigt alle keine neu aus an ja nein heute gestern morgen läuft wartet gesendet erhalten abgeholt abgelaufen fehlgeschlagen '
  + 'geprüft bestätigt ungeprüft verifiziert strittig eingearbeitet beantwortet zurückgewiesen gestrichen intern öffentlich privat gesperrt archiviert '
  + 'verbunden getrennt bereit fehler abbrechen speichern löschen schliessen öffnen bearbeiten senden passt überarbeiten streichen fraglich falsch korrekt '
  + 'belegt abgeleitet aktuell unbekannt hoch mittel niedrig kritisch achtung').split(' '));
const PRODUCTS = new Set(['Fundus', 'Gemini', 'Claude', 'Firebase', 'Zotero', 'Ollama', 'Vertex', 'OpenCode', 'PowerPoint', 'Inkling', 'Qwen', 'Google',
  'PDF', 'PNG', 'HTML', 'CSV', 'JSON', 'SQL', 'SVG', 'URL', 'API', 'MCP', 'CLI', 'DOI', 'ID', 'OK', 'Auto', 'Tailscale', 'Parquet', 'DuckDB', 'Excel', 'WebP', 'HEIC', 'RAW', 'Spark', 'Deck', 'Decks']);
const TOKENS = new Set(['POST', 'GET', 'PUT', 'DELETE', 'Content-Type', 'Escape', 'Esc', 'Enter', 'Tab', 'ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End',
  'Backspace', 'Delete', 'PageUp', 'PageDown', 'Shift', 'Meta', 'Control', 'Alt', 'Infinity', 'NaN', 'Z', 'UTC']);

/** Context before a literal (same line, up to 60 chars). */
const ctxOf = (src, start) => src.slice(Math.max(0, src.lastIndexOf('\n', start - 1) + 1, start - 60), start);

export function classify(tok, src) {
  const t = tok.text.replace(/\{…\}/g, ' ').trim();
  if (!/[A-Za-zÄÖÜäöü]/.test(t)) return null;
  const ctx = ctxOf(src, tok.start);
  if (/(\bfrom|\bimport\(|\bimport)\s*$/.test(ctx)) return null;
  if (/(querySelector(All)?|closest|matches|matchMedia|getElementById|addEventListener|removeEventListener|getItem|setItem|removeItem|setAttribute|getAttribute|createElement(NS)?|classList\.\w+|dataset\.\w+|fetch|new URL|URLSearchParams|\.get|\.has|\.set|\.delete)\(\s*$/.test(ctx)) return null;
  if (/(===|!==|==|!=)\s*$/.test(ctx) || /\bcase\s*$/.test(ctx)) return null;
  if (/\bel\(\s*$|\bsvgEl\(\s*$/.test(ctx) && /^[a-z0-9]*([.#][\w-]+)*$/.test(t)) return null;
  const raw = tok.text;
  if (/^([a-z][a-z0-9]*)?([.#][\w-]+)+$/.test(raw)) return null;                         // selector / el spec
  if (/^(\/|#|https?:|data:|mailto:|\.\/|\.\.\/)/.test(raw.trim())) return null;            // paths, routes, urls
  if (/^[\w$.\-:\/@]*$/.test(raw) && !/[A-ZÄÖÜäöüß]/.test(raw) && !DE_LOWER_LABELS.has(raw)) return null;   // ids, keys, classes
  if (/var\(--|^\s*[\w-]+\s*:\s*[^;]+;|px\b.*px\b|^M[\d .,-]+/.test(raw)) return null;      // css, svg paths
  if (TOKENS.has(raw) || PRODUCTS.has(raw.trim())) return null;
  if (/^[A-Z0-9_]+$/.test(raw)) return null;                                                // CONSTANTS, short codes
  if (/^[a-z]+([A-Z][a-z]+)+$/.test(raw)) return null;                                      // camelCase identifiers
  const words = t.split(/\s+/).filter((w) => /[A-Za-zÄÖÜäöüß]/.test(w));
  const lowerWords = words.map((w) => w.toLowerCase().replace(/[^a-zäöüß-]/g, ''));
  const umlaut = /[äöüÄÖÜß„“]/.test(t);
  const fn = lowerWords.some((w) => DE_WORDS.has(w));
  const caps = words.filter((w) => /^[A-ZÄÖÜ][a-zäöüß]/.test(w)).length;
  if (words.length >= 2) {
    const english = /\b(the|and|of|to|is|are|with|for|not|this|that|must|only|from)\b/.test(t) && !umlaut && !fn;
    if (english) return { cls: 'en', words: words.length };
    if (umlaut || fn || caps >= 1) return { cls: 'sentence', words: words.length };
    return null;
  }
  const w = words[0] ?? '';
  if (umlaut || DE_LOWER_LABELS.has(w.toLowerCase().replace(/[^a-zäöüß]/g, '')) || /^[A-ZÄÖÜ][a-zäöüß-]{2,}[.:…]?$/.test(w)) return { cls: 'label', words: 1 };
  return null;
}

// ------------------------------------------------------------------ files
export function walk(dir) {
  const out = [];
  for (const f of readdirSync(dir)) {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) { if (!/^(vendor|i18n)$/.test(f)) out.push(...walk(p)); }   // dictionaries hold German on purpose
    else if (f.endsWith('.js')) out.push(p);
  }
  return out;
}

export function scanJs(file) {
  const src = readFileSync(file, 'utf8');
  const toks = lex(src);
  const rows = [];
  const lines = src.split('\n');
  for (const tk of toks) {
    const c = classify(tk, src);
    if (!c) continue;
    if (/i18n-ignore/.test(lines[tk.line - 1] ?? '')) continue;   // marked exception (session prompt, server value …)
    rows.push({ ...tk, ...c });
  }
  const ui = rows.filter((r) => r.cls === 'sentence' || r.cls === 'label');
  return {
    file, lines: src.split('\n').length, rows,
    sentences: ui.filter((r) => r.cls === 'sentence').length,
    labels: ui.filter((r) => r.cls === 'label').length,
    english: rows.filter((r) => r.cls === 'en').length,
    holes: ui.filter((r) => r.holes > 0).length,
    plurals: (src.match(/===\s*1\s*\?\s*['"`]/g) ?? []).length + (src.match(/plural\(/g) ?? []).length,
    locales: (src.match(/'de-CH'|"de-CH"|localeCompare\([^)]*'de'/g) ?? []).length,
    concat: (src.match(/['"`]\s*\+\s*[\w.(]|[\w)\]]\s*\+\s*['"`][^'"`]*[A-Za-zäöü]/g) ?? []).length,
    words: ui.reduce((s, r) => s + r.words, 0),
  };
}

export function scanHtml(file) {
  const src = readFileSync(file, 'utf8').replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<script[\s\S]*?<\/script>/g, '');
  const rows = [];
  for (const m of src.matchAll(/\b(title|aria-label|placeholder|content)="([^"]+)"/g)) {
    const c = classify({ text: m[2], start: 0, holes: 0 }, '');
    if (c && c.cls !== 'en') rows.push({ text: m[2], ...c, line: src.slice(0, m.index).split('\n').length, holes: 0 });
  }
  for (const m of src.matchAll(/>([^<>]*[A-Za-zÄÖÜäöü][^<>]*)</g)) {
    const t = m[1].trim(); if (!t) continue;
    const c = classify({ text: t, start: 0, holes: 0 }, '');
    if (c && c.cls !== 'en') rows.push({ text: t, ...c, line: src.slice(0, m.index).split('\n').length, holes: 0 });
  }
  return { file, lines: src.split('\n').length, rows, sentences: rows.filter((r) => r.cls === 'sentence').length,
    labels: rows.filter((r) => r.cls === 'label').length, english: 0, holes: 0, plurals: 0, locales: 0, concat: 0, words: rows.reduce((s, r) => s + r.words, 0) };
}

/** Modules reachable from portal/js/main.js (static, re-export and dynamic imports): only these reach the screen. */
export function reachable(entry) {
  const seen = new Set(), todo = [resolve(entry)];
  while (todo.length) {
    const f = todo.pop();
    if (seen.has(f) || !existsSync(f)) continue;
    seen.add(f);
    const src = readFileSync(f, 'utf8');
    for (const m of src.matchAll(/(?:\bimport\s*(?:[\w*{}\s,$]+\s*from\s*)?|\bexport\s*[\w*{}\s,$]+\s*from\s*|\bimport\s*\(\s*)['"]([^'"]+)['"]/g))
      if (m[1].startsWith('.')) todo.push(resolve(dirname(f), m[1].split('?')[0]));
  }
  return seen;
}
