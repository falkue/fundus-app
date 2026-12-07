"""Final screenshot pass of the bilingual portal (0.3.8 WP-T, PLAN §8, WP-T design point 4).

Every route of the i18n smoke (ROUTES and EXTRA_ROUTES of test_i18n_smoke.py) × {de, en} × {1440 × 900, 1000 × 1300} ×
{light, dark}: one screenshot each in docs/v0.3.8/out/ui/final/<area>/<lang>-<route>-<width>-<theme>.png, and two checks
on every page:

- **Overflow detector:** text that is cut off (overflow hidden/clip without an ellipsis), text that spills out of its box
  (block element, overflow visible, content wider than the box) and text that sticks out of the window on the right.
- **German text in English:** in the English pages no text node may equal a German UI text whose English differs
  (portal dictionaries portal/js/i18n/de|en and server texts fundus/locales/de|en.json, texts without placeholders,
  four characters or more). Archive content (slide titles, notes, names) is no dictionary value, so it does not count.

Findings are fixed (short forms `…_short`, `hyphens`, `min-width`) or listed with a reason in
docs/v0.3.8/out/ui/final/ALLOWED.md – one table row per accepted finding:

    | <area>-<route> (fnmatch, e.g. `daten-*` or `*`) | overflow-clip / overflow-spill / overflow-window / german | text or selector part | reason |

Every run writes docs/v0.3.8/out/ui/final/FINDINGS.md (all findings, accepted ones marked) for the person who looks at the
images. Opt-in like the smoke (≈ 15 min):

    .venv/bin/python -m pytest -q -m ui tests/ui/test_i18n_final.py
    .venv/bin/python -m pytest -q -m ui tests/ui/test_i18n_final.py -k "folien and en"
    FUNDUS_UI_WIDTHS=1440 FUNDUS_UI_THEMES=light …     # fewer variants while fixing
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portal_ui import portal_page
from test_i18n_smoke import ACTIONS, EXTRA_ROUTES, NORMALISE, MASKS, ROUTES, THEMES, VIEWPORTS, WIDTHS, settle

pytestmark = pytest.mark.ui

ROOT = Path(__file__).resolve().parents[2]
FINAL = ROOT / "docs" / "v0.3.8" / "out" / "ui" / "final"
ALLOWED_MD = FINAL / "ALLOWED.md"
NVM_NODE = Path.home() / ".nvm" / "versions" / "node" / "v24.22.1" / "bin" / "node"

DUMP = r"""
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';
const dir = process.argv[2];
const out = {};
for (const l of ['de', 'en']) out[l] = (await import(pathToFileURL(join(dir, l, 'index.js')).href)).default;
console.log(JSON.stringify(out));
"""


def _flat(v) -> list[str]:
    return [x for x in (v.values() if isinstance(v, dict) else [v]) if isinstance(x, str)]


def german_texts() -> list[str]:
    """German UI texts whose English differs (no placeholders, ≥ 4 characters, at least one letter)."""
    node = str(NVM_NODE) if NVM_NODE.exists() else shutil.which("node")
    pairs: list[tuple[object, object]] = []
    if node:
        js = FINAL.parent / "_dump_i18n.mjs"
        js.parent.mkdir(parents=True, exist_ok=True)
        js.write_text(DUMP)
        try:
            r = subprocess.run([node, str(js), str(ROOT / "portal" / "js" / "i18n")], capture_output=True, text=True, timeout=60)
            d = json.loads(r.stdout)
            pairs += [(v, d["en"].get(k)) for k, v in d["de"].items()]
        finally:
            js.unlink(missing_ok=True)
    de = json.loads((ROOT / "fundus" / "locales" / "de.json").read_text())
    en = json.loads((ROOT / "fundus" / "locales" / "en.json").read_text())
    pairs += [(v, en.get(k)) for k, v in de.items()]
    english = {x.strip().lower() for _, ev in pairs if ev is not None for x in _flat(ev)}   # “Filter”, “Region” are English too
    out = set()
    for dv, ev in pairs:
        if ev is None or dv == ev:
            continue
        for s in _flat(dv):
            s = s.strip()
            if len(s) >= 4 and "{" not in s and re.search(r"[A-Za-zÄÖÜäöü]", s) and s.lower() not in english:
                out.add(s)
    return sorted(out)


SCAN = r"""
([german, lang]) => {
  const found = [];
  const vw = document.documentElement.clientWidth;
  const desc = (e) => {
    const cls = [...e.classList].slice(0, 3).join('.');
    const txt = [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.nodeValue).join(' ').trim().replace(/\s+/g, ' ');
    return `${e.tagName.toLowerCase()}${cls ? '.' + cls : ''} “${txt.slice(0, 60)}”`;
  };
  const scroller = (e) => {
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o === 'auto' || o === 'scroll') return true;
    }
    return false;
  };
  for (const e of document.querySelectorAll('body *')) {
    if (e.closest('[data-smoke-mask], svg, script, style, .wn-scrim, [aria-hidden="true"]')) continue;
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.nodeValue.trim())) continue;
    const cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const r = e.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const wide = e.scrollWidth > e.clientWidth + 2 && e.clientWidth > 0;
    if (wide && /hidden|clip/.test(cs.overflowX) && cs.textOverflow !== 'ellipsis') found.push(['overflow-clip', desc(e)]);
    else if (wide && cs.overflowX === 'visible' && !/^inline/.test(cs.display) && !scroller(e)) found.push(['overflow-spill', desc(e)]);
    if (r.right > vw + 1 && !scroller(e)) found.push(['overflow-window', desc(e)]);
  }
  if (lang !== 'de') {
    const set = new Set(german);
    const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const p = n.parentElement;
      if (!p || p.closest('[translate="no"], script, style, [data-smoke-mask]')) continue;
      const v = n.nodeValue.trim();
      if (set.has(v)) found.push(['german', `${p.tagName.toLowerCase()} “${v.slice(0, 80)}”`]);
    }
    for (const a of ['title', 'aria-label', 'placeholder']) {
      for (const e of document.querySelectorAll(`[${a}]`)) {
        const v = (e.getAttribute(a) ?? '').trim();
        if (set.has(v)) found.push(['german', `@${a} “${v.slice(0, 80)}”`]);
      }
    }
  }
  return [...new Map(found.map((f) => [f.join('|'), f])).values()];
}
"""


def allowed() -> list[tuple[str, str, str]]:
    """Rows of ALLOWED.md: (route pattern, kind, text part)."""
    rows = []
    if ALLOWED_MD.exists():
        for line in ALLOWED_MD.read_text().splitlines():
            cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            if len(cells) >= 4 and cells[1] in ("overflow-clip", "overflow-spill", "overflow-window", "german"):
                rows.append((cells[0], cells[1], cells[2]))
    return rows


def is_allowed(rows, route: str, kind: str, what: str) -> bool:
    return any(fnmatch.fnmatch(route, pat) and kind == k and part in what for pat, k, part in rows)


@pytest.fixture(scope="module")
def german():
    return german_texts()


@pytest.fixture(scope="module")
def findings_log():
    log: list[str] = []
    yield log
    FINAL.mkdir(parents=True, exist_ok=True)
    (FINAL / "FINDINGS.md").write_text("# Funde des Screenshot-Durchgangs (tests/ui/test_i18n_final.py)\n\n"
                                       + ("\n".join(sorted(set(log))) if log else "Keine Funde.") + "\n")


CASES = [(area, False) for area in ROUTES if ROUTES[area]] + [(area, True) for area in EXTRA_ROUTES]


@pytest.mark.parametrize("lang", ["de", "en"])
@pytest.mark.parametrize("area,extra", CASES, ids=[f"{a}{'-extra' if x else ''}" for a, x in CASES])
def test_final(request, ui_browser, german, findings_log, area, extra, lang):
    if lang not in os.environ.get("FUNDUS_UI_LANGS", "de,en").split(","):
        pytest.skip(f"FUNDUS_UI_LANGS excludes {lang}")
    server = request.getfixturevalue("portal_server_extra" if extra else "portal_server_final")
    ids = server.ids()
    rows = allowed()
    out = FINAL / area
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    for name, hash_, setup in (EXTRA_ROUTES if extra else ROUTES)[area]:
        if "{dataset" in hash_ and not ids["dataset"]:
            continue
        route = f"{area}-{name}"
        for w in WIDTHS:
            for theme in THEMES:
                ctx, page = portal_page(ui_browser, *VIEWPORTS[w], theme=theme, lang=lang)
                try:
                    page.route("**/api/usage", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))
                    if isinstance(setup, dict):
                        ctx.add_init_script("try { " + "; ".join(f"localStorage.setItem({k!r}, {v!r})" for k, v in setup.items()) + " } catch (e) {}")
                    page.goto(f"{server.base}/portal/{hash_.format(**ids)}")
                    settle(page)
                    if isinstance(setup, str):
                        ACTIONS[setup](page)
                        page.wait_for_timeout(300)
                    page.evaluate(NORMALISE, MASKS.get(area, []))
                    page.screenshot(path=str(out / f"{lang}-{name}-{w}-{theme}.png"), animations="disabled", caret="hide",
                                    mask=[page.locator("[data-smoke-mask]")])
                    label = f"{lang} {route} {w} {theme}"
                    if page.errors:
                        problems.append(f"{label}: errors {page.errors[:3]}")
                    for kind, what in page.evaluate(SCAN, [german, lang]):
                        ok = is_allowed(rows, route, kind, what)
                        findings_log.append(f"- {'(erlaubt) ' if ok else ''}{label}: {kind} {what}")
                        if not ok:
                            problems.append(f"{label}: {kind} {what}")
                finally:
                    ctx.close()
    assert not problems, "\n".join(problems)
