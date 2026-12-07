"""i18n smoke of the portal (0.3.8 WP-I0, PLAN §8): every route of an area in German and English.

For each area (dictionary prefix, PLAN §7) × language the test opens the area's routes at 1440 × 900 and 1000 × 1300,
light and dark, with a fixed clock, and checks: no page or console errors, no debug fallback mark „⟦“, a page title. It
writes the screenshots to docs/v0.3.8/out/ui/<area>/<lang>-<route>-<width>-<theme>.png.

German must stay byte-identical (PLAN §1): the German screenshots are compared pixel by pixel with the reference images in
docs/v0.3.8/out/ui/_baseline/ (taken before WP-I0); more than 0.1 % differing pixels fail and leave a diff image next to
the screenshot. FUNDUS_UI_BASELINE=1 (re)writes the reference images instead of comparing. FUNDUS_UI_HIDE_NEW=1 hides what WP-I0 added to
the shell (the language row under Hell/Dunkel, and `hyphens: auto`) – used once to compare German against references taken before WP-I0;
the references were retaken after WP-I0, so later packages run without it.

Opt-in: the plain full suite skips it; it runs with `-m ui` (as below) or FUNDUS_UI_SMOKE=1.

    .venv/bin/python -m pytest -q -m ui tests/ui/test_i18n_smoke.py -k heute          # one area, both languages
    .venv/bin/python -m pytest -q -m ui tests/ui/test_i18n_smoke.py -k "folien and de"
    FUNDUS_UI_WIDTHS=1440 FUNDUS_UI_THEMES=light …                                      # fewer variants while working
    FUNDUS_UI_LANGS=en …                                                                # one language (-k en also hits folien-de)
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from portal_ui import portal_page

pytestmark = pytest.mark.ui

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "v0.3.8" / "out" / "ui"
BASE = OUT / "_baseline"
TOLERANCE = 0.001            # share of differing pixels (PLAN §8: 0.1 % for time stamps)
CHANNEL_NOISE = 24           # per-channel difference below this counts as anti-aliasing noise

VIEWPORTS = {1440: (1440, 900), 1000: (1000, 1300)}
WIDTHS = [int(w) for w in os.environ.get("FUNDUS_UI_WIDTHS", "1440,1000").split(",")]
THEMES = os.environ.get("FUNDUS_UI_THEMES", "light,dark").split(",")

# Routes per area: (name, hash, setup). Placeholders {set} {set2} {slide} {review} {dataset} come from the seeded server.
# setup: None, a dict of extra localStorage entries, or the name of an action run after loading (ACTIONS).
DETAIL_TABS = ["ueberblick", "spalten", "vorschau", "abfrage", "herkunft", "versionen", "verwendung", "dateien"]
ROUTES: dict[str, list[tuple]] = {
    "nav": [("shell", "#heute", None), ("shell-folien", "#folien?p=contoso&set={set}", None)],
    "common": [("confirm", "#heute", "confirm")],
    "palette": [("palette", "#heute", "palette"), ("palette-q", "#heute", "palette_q")],
    "fmt": [],
    "state": [],
    "kit": [("selbstreview", "#selbstreview?r={review}", None)],
    "heute": [("heute", "#heute", None)],
    "folien": [("projekt", "#folien?p=contoso", None), ("satz", "#folien?p=contoso&set={set}", None),
               ("tabelle", "#folien?p=contoso&set={set}", {"fundus-fg-view": "table"}),
               ("inspector", "#folien?p=contoso&set={set}&e={slide}", None)],
    "pruef": [("uebersicht", "#pruefungen", None), ("entscheiden", "#pruefungen?t=entscheiden", None),
              ("offen", "#pruefungen?t=offen", None), ("laufend", "#pruefungen?t=laufend", None),
              ("erledigt", "#pruefungen?t=erledigt", None)],
    "selbst": [("selbstreview", "#selbstreview?r={review}", None)],
    "review": [("suche", "#suche", None), ("suche-q", "#suche?q=Markt", None),
               ("dialog", "#folien?p=contoso&set={set}", "review_dialog"), ("angelegt", "#folien?p=contoso&set={set}", "review_created")],
    "belege": [("belege", "#belege", None), ("archiviert", "#lebenszyklus", None),
               ("gesperrt", "#lebenszyklus?t=gesperrt", None), ("papierkorb", "#lebenszyklus?t=papierkorb", None)],
    "medien": [("mediathek", "#mediathek", None)],
    "daten": [("katalog", "#daten", None)],
    "datendetail": [(f"detail-{t}", f"#daten?d={{dataset}}&t={t}", None) for t in DETAIL_TABS],
    "datenarchiv": [("abdeckung", "#daten?tab=abdeckung", None), ("archiv", "#daten?tab=archiv", None),
                    ("datenqualitaet", "#datenqualitaet", None)],
    "forschung": [("liste", "#forschung", None), ("uebersicht", "#forschung?view=uebersicht", None)],
    "admin": [("llm", "#verwaltung", None), ("gemini", "#verwaltung?t=gemini", None),
              ("allgemein", "#verwaltung?t=allgemein", None), ("geraete", "#verwaltung?t=geraete", None),
              ("system", "#verwaltung?t=system", None)],
    "cloud": [("erhalten", "#erhalten", None), ("gesendet", "#gesendet", None), ("cloud", "#verwaltung?t=cloud", None)],
    "stats": [("statistik", "#statistik", None)],
    "tour": [("willkommen", "#heute", "tour"), ("schritt", "#heute", "tour_step")],
}
AREAS = list(ROUTES)
# Routes that need data the base seed lacks (WP-T): served by portal_server_extra, never compared with reference images.
EXTRA_ROUTES: dict[str, list[tuple]] = {
    "pruef": [("detail", "#pruefungen?r={ext_review}", None), ("eingang-eigen", "#pruefungen?t=offen", "inbox_own")],
    # the inspector logs a use of the dataset – on the base server it would change the counts in Datensatz › Verwendung
    "daten": [("inspektor", "#daten?i={dataset_id}", None)],
    "cloud": [("erhalten-paket", "#erhalten", None), ("paket", "#erhalten?id={received}", None)],
    # WP-T part 2: Gemini card (detail above), own note of the self-review in the inbox, media library with synthetic
    # photos, coverage heatmap, reference dataset and data-quality findings
    "medien": [("fotos", "#mediathek", None), ("foto-gross", "#mediathek", "photo_open"),
               ("auswahl", "#mediathek", "photo_select"), ("hochladen", "#mediathek", "photo_upload")],
    "datenarchiv": [("abdeckung-daten", "#daten?tab=abdeckung", None), ("archiv-daten", "#daten?tab=archiv", None),
                    ("qualitaet-befunde", "#datenqualitaet", None), ("qualitaet-widerspruch", "#datenqualitaet?t=contradiction", None)],
}


def _palette(page, q=""):
    page.evaluate("(q) => window.fundusPalette(q)", q)
    page.wait_for_selector("dialog.pal[open]")
    page.wait_for_timeout(700)


def _module(page, path: str, call: str, wait: str):
    """Import a portal module next to main.js and call one of its exports (dialogs without a stable click path)."""
    page.evaluate("([p, c]) => { const s = document.querySelector('script[src*=\"main.js\"]').src;"
                  " return import(new URL(p, s).href).then((m) => { new Function('m', c)(m); }); }", [path, call])
    page.wait_for_selector(wait)
    page.wait_for_timeout(500)


def _tour(page, step: bool):
    page.evaluate("() => window.fundusWhatsNew()")
    page.wait_for_selector(".wn-pop")
    if step:
        page.click(".wn-pop .wn-btn--primary")
        page.wait_for_selector(".wn-pop:not(.wn-pop--center):not(.wn-pop--busy)")
    page.wait_for_timeout(600)


ACTIONS = {
    "palette": lambda page: _palette(page),
    # review dialog (Freigabe) and the card after creating a review (review-ui.js)
    "review_dialog": lambda page: _module(page, "views/review-ui.js",
                                          "m.openReviewDialog({ ctx: { toast() {} }, project: 'contoso', projectName: 'Contoso',"
                                          " set: { id: 1, name: '01 Marktüberblick' }, order: null, selection: [], mode: 'people' });",
                                          "dialog.rv-dialog[open]"),
    "review_created": lambda page: _module(page, "views/review-ui.js",
                                           "m.showCreated({ id: 1, title: 'Testprüfung', slides: 3, gemini: 'queued', gemini_model: 'gemini-test',"
                                           " reviewers: [{ name: 'Keller, Anna', link: 'https://example.org/r/abc' }] }, { toast() {} });",
                                           "dialog.rv-dialog[open]"),
    # media library (extra server): large view of the first photo, two photos selected, upload dialog
    "photo_open": lambda page: (page.click(".ph-tile"), page.wait_for_timeout(900)),
    "photo_select": lambda page: (page.click(".fg-tile-wrap:nth-child(1) .ph-tile", modifiers=["Control"]),
                                  page.click(".fg-tile-wrap:nth-child(2) .ph-tile", modifiers=["Control"]), page.wait_for_timeout(400)),
    "photo_upload": lambda page: (page.click("#view button.btn--primary"), page.wait_for_selector("dialog[open]"), page.wait_for_timeout(400)),
    # Prüfungen › Eingang › from: Falk (own notes of the self-review)
    "inbox_own": lambda page: (page.locator("#view .seg button", has_text=re.compile(r"^(Falk|You|Du|Ich)")).first.click(),
                               page.wait_for_timeout(600)),
    "tour": lambda page: _tour(page, False),
    "tour_step": lambda page: _tour(page, True),
    "palette_q": lambda page: _palette(page, "Markt"),
    # confirmDialog() without arguments: title, yes and cancel show their defaults
    "confirm": lambda page: (page.evaluate("() => { const s = document.querySelector('script[src*=\"main.js\"]').src;"
                                           " return import(new URL('lib/dom.js', s).href).then((m) => { m.confirmDialog({}); }); }"),
                             page.wait_for_selector("dialog.dialog[open]")),
}


# Values of the test machine that change from run to run (temporary folders, server port and process, sizes of the
# database, free disk space, systemd timers): replaced by fixed text, or covered by a mask (same box in both images).
NORMALISE = r"""
(masks) => {
  const subs = [[/\/tmp\/pytest-of-[\w.-]+\/pytest-\d+\/fundus-portal-ui\d*/g, '/tmp/fundus-portal-ui'],
                [/127\.0\.0\.1:\d+/g, '127.0.0.1:47810'], [/\b(Prozess|process|PID) \d+/gi, '$1 1000'],
                [/\b[0-9a-f]{32,64}\b/g, (m) => '0'.repeat(m.length)]];   // content hashes of stored files (Datensatz › Dateien)
  const fix = (s) => subs.reduce((a, [re, to]) => a.replace(re, to), s);
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const v = fix(n.nodeValue); if (v !== n.nodeValue) n.nodeValue = v; }
  document.querySelectorAll('input, textarea').forEach((i) => { const v = fix(i.value); if (v !== i.value) i.value = v; });
  // commit of the running code (Verwaltung › System): changes with every commit
  document.querySelectorAll('#view code').forEach((c) => {
    if (!/^[0-9a-f]{7,40}$/.test(c.textContent.trim())) return;
    // commit cell (hash, date, „lokal geändert“, subject of the last commit): fixed one-line content, then masked
    const cell = c.closest('dd, td') ?? c;
    cell.replaceChildren(document.createTextNode('commit'));
    cell.setAttribute('data-smoke-mask', '');
  });
  // systemd timers of the host (Verwaltung › System › Zeitpläne): order follows their next run – mask the whole table
  document.querySelectorAll('#view table').forEach((t) => {
    if ([...t.querySelectorAll('td')].some((td) => /^fundus-[a-z-]+$/.test(td.textContent.trim()))) t.setAttribute('data-smoke-mask', '');
  });
  const res = masks.map((m) => new RegExp(m));
  document.querySelectorAll('#view td, #view dd, #view span, #view div, #view p, #view code').forEach((e) => {
    if (e.children.length && !(/^(TD|DD)$/.test(e.tagName) && !e.querySelector('div, table, ul'))) return;
    if (res.some((re) => re.test(e.textContent))) e.setAttribute('data-smoke-mask', '');
  });
}
"""
MASKS = {"admin": [r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", r"\d\s?(kB|MB|GB|TB)\b", r"\(\d+ %\)"]}


def settle(page):
    page.wait_for_load_state("networkidle")
    # main.js (and with it lib/i18n.js and the dictionaries) has run: the palette registers itself on window
    page.wait_for_function("() => typeof window.fundusPalette === 'function'", timeout=15000)
    try:
        page.wait_for_function("() => !document.querySelector('#view .skeleton')", timeout=6000)
    except Exception:       # a view that keeps a skeleton (e.g. behind a dialog) still gets its screenshot
        pass
    page.wait_for_timeout(500)


def compare(shot: Path, ref: Path) -> tuple[float, Path | None]:
    """Share of differing pixels between two screenshots (1.0 if the sizes differ); writes <shot>-diff.png when > 0."""
    from PIL import Image, ImageChops
    a, b = Image.open(shot).convert("RGB"), Image.open(ref).convert("RGB")
    if a.size != b.size:
        return 1.0, None
    diff = ImageChops.difference(a, b)
    mask = diff.convert("L").point(lambda v: 255 if v >= CHANNEL_NOISE else 0)
    n = sum(1 for v in mask.getdata() if v)
    share = n / (a.size[0] * a.size[1])
    out = None
    if n:
        out = shot.with_name(shot.stem + "-diff.png")
        red = Image.new("RGB", a.size, (255, 0, 0))
        Image.composite(red, a.point(lambda v: v // 3 + 170), mask).save(out)
    return share, out


def shoot(server, browser, area: str, lang: str, routes: list[tuple], compare_de: bool = True) -> list[str]:
    """Open each route in every width × theme, write the screenshots, return the problems found."""
    ids = server.ids()
    baseline_mode = os.environ.get("FUNDUS_UI_BASELINE") == "1"
    out = BASE if baseline_mode else OUT / area
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    for name, hash_, setup in routes:
        if "{dataset" in hash_ and not ids["dataset"]:
            continue
        url = f"{server.base}/portal/{hash_.format(**ids)}"
        for w in WIDTHS:
            for theme in THEMES:
                ctx, page = portal_page(browser, *VIEWPORTS[w], theme=theme, lang=lang)
                try:
                    page.route("**/api/usage", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))
                    if isinstance(setup, dict):
                        ctx.add_init_script("try { " + "; ".join(f"localStorage.setItem({k!r}, {v!r})" for k, v in setup.items()) + " } catch (e) {}")
                    page.goto(url)
                    settle(page)
                    if isinstance(setup, str):
                        ACTIONS[setup](page)
                        page.wait_for_timeout(300)
                    if os.environ.get("FUNDUS_UI_HIDE_NEW") == "1":
                        page.add_style_tag(content=".sidebar__footrow--lang { display: none !important; } "
                                           ".small, .muted, p, .alert, .lede { hyphens: manual !important; -webkit-hyphens: manual !important; }")
                    page.evaluate(NORMALISE, MASKS.get(area, []))
                    fname = f"{area}-{name}-{w}-{theme}.png" if baseline_mode else f"{lang}-{name}-{w}-{theme}.png"
                    shot = out / fname
                    page.screenshot(path=str(shot), animations="disabled", caret="hide", mask=[page.locator("[data-smoke-mask]")])
                    label = f"{lang} {name} {w} {theme}"
                    if not page.title().strip():
                        problems.append(f"{label}: no page title")
                    if "⟦" in page.evaluate("() => document.body.innerText"):
                        problems.append(f"{label}: debug fallback mark ⟦ on the page")
                    if page.errors:
                        problems.append(f"{label}: errors {page.errors[:3]}")
                    if compare_de and lang == "de" and not baseline_mode:
                        ref = BASE / f"{area}-{name}-{w}-{theme}.png"
                        if ref.exists():
                            share, diff = compare(shot, ref)
                            if share > TOLERANCE:
                                problems.append(f"{label}: {share:.3%} pixels differ from the German reference ({diff})")
                finally:
                    ctx.close()
    return problems


def _lang_ok(lang: str):
    if lang not in os.environ.get("FUNDUS_UI_LANGS", "de,en").split(","):
        pytest.skip(f"FUNDUS_UI_LANGS excludes {lang}")


@pytest.mark.parametrize("lang", ["de", "en"])
@pytest.mark.parametrize("area", AREAS)
def test_area(portal_server, ui_browser, area, lang):   # opt-in: tests/ui/conftest.py skips it without -m ui
    _lang_ok(lang)
    routes = ROUTES[area]
    if not routes:
        pytest.skip(f"area {area} has no route of its own (covered by the routes of the views that use it)")
    if os.environ.get("FUNDUS_UI_BASELINE") == "1" and lang != "de":
        pytest.skip("reference images are German only")
    problems = shoot(portal_server, ui_browser, area, lang, routes)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("lang", ["de", "en"])
@pytest.mark.parametrize("area", list(EXTRA_ROUTES))
def test_area_extra(portal_server_extra, ui_browser, area, lang):
    """Routes with extra seed data (review with people, received package); no reference images (WP-T)."""
    _lang_ok(lang)
    if os.environ.get("FUNDUS_UI_BASELINE") == "1":
        pytest.skip("no reference images for the extra routes")
    problems = shoot(portal_server_extra, ui_browser, area, lang, EXTRA_ROUTES[area], compare_de=False)
    assert not problems, "\n".join(problems)
