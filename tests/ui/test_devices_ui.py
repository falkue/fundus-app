"""UI tests of the 0.3.7 portal parts (WP-S6) in headless Chromium (Playwright): Verwaltung → Geräte (create, one-time
token, revoke), the deck menu next to "Deck wählen" (short label, default deck) and the speaker note in the inspector.

Same isolation as tests/ui/test_selbstreview_ui.py: own server on a free local port with a temporary database and
projects folder – never port 8010, never data/, no network. Screenshots go to docs/v0.3.7/out/ui/.

    .venv/bin/python -m pytest -q -m ui tests/ui/test_devices_ui.py
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys

import pytest

from test_selbstreview_ui import (ROOT, Server, free_port, new_page, slide_html, slide_png)  # noqa: F401 (fixtures below)

pytestmark = pytest.mark.ui
playwright_api = pytest.importorskip("playwright.sync_api")
OUT = ROOT / "docs" / "v0.3.7" / "out" / "ui"
N = 4

SETUP = r"""
import sys
from pathlib import Path
from fundus import Store, exhibits as ex, decks
root = Path(sys.argv[1])
st = Store(sys.argv[2])
pngs = sorted((root / "Contoso" / "exhibits").glob("*.png"), key=lambda p: int(p.stem.split("-")[1]))
for p in pngs:
    ex.register(st, p.with_suffix(".html"), p)
decks.set_sequence(st, "contoso", "handout", [str(p) for p in pngs], title="Handout für die Teilnehmenden")
decks.set_sequence(st, "contoso", "lang", [str(p) for p in reversed(pngs)], title="Langfassung")
st.close()
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import os
    import time
    base_dir = tmp_path_factory.mktemp("fundus-ui-s6")
    projects = base_dir / "Projects"
    folder = projects / "Contoso" / "exhibits"
    folder.mkdir(parents=True)
    for n in range(1, N + 1):
        (folder / f"slide-{n}.html").write_text(slide_html(n))
        (folder / f"slide-{n}.png").write_bytes(slide_png(n))
    data = base_dir / "data"
    data.mkdir()
    db = data / "fundus.sqlite"
    cfg = base_dir / "config.json"
    cfg.write_text("{}")
    env = {**os.environ, "FUNDUS_DB": str(db), "FUNDUS_PROJECTS": str(projects), "FUNDUS_CLOUD_DIR": str(base_dir / "cloud"),
           "FUNDUS_CONFIG": str(cfg), "FUNDUS_SECRETS": str(base_dir / "secrets.json"), "FUNDUS_SCHEDULER": "0",
           "FUNDUS_GEMINI_RESUME": "0", "FUNDUS_PHOTO_ANNOTATE": "0", "FUNDUS_CLOUD_POLL": "0", "FUNDUS_NO_NET": "1",
           "FUNDUS_BIND_WAIT": "5"}
    for k in ("FUNDUS_PUBLIC_URL", "FUNDUS_ALLOWED_HOSTS", "FUNDUS_GEMINI_API_KEY", "FUNDUS_VERTEX_AUTH"):
        env.pop(k, None)
    subprocess.run([sys.executable, "-c", SETUP, str(projects), str(db)], cwd=ROOT, env=env, check=True, timeout=120)
    port = free_port()
    assert port != 8010
    log = open(base_dir / "server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "fundus.mcp_server", "--db", str(db), "--host", "127.0.0.1",
                             "--port", str(port), "--scheduler", "off"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    srv = Server(f"http://127.0.0.1:{port}", db)
    try:
        for _ in range(300):
            if proc.poll() is not None:
                raise RuntimeError(f"server ended: {(base_dir / 'server.log').read_text()[-2000:]}")
            try:
                srv.api("/api/health")
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not answer")
        yield srv
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="module")
def browser(ui_browser):
    """The session's headless Chromium (tests/ui/conftest.py): a second sync_playwright in the same process fails while the
    session one runs (`-m ui tests/ui` together with the i18n smoke)."""
    return ui_browser


@pytest.fixture(scope="module", autouse=True)
def out_dir():
    OUT.mkdir(parents=True, exist_ok=True)
    return OUT


def db_rows(srv, sql, *a):
    with sqlite3.connect(srv.db) as c:
        return c.execute(sql, a).fetchall()


SIZES = [(1440, 900), (1000, 800)]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("w,h", SIZES)
def test_devices_tab(server, browser, w, h, theme):
    ctx, page = new_page(browser, w, h, theme)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.base)
    name = f"Test-iPhone {w} {theme}"
    page.goto(f"{server.base}/portal/#verwaltung?t=geraete")
    page.wait_for_selector("text=iPhone-App: Geräte")
    page.click("button:has-text('Gerät hinzufügen')")
    page.fill("#dv-name", name)
    page.screenshot(path=str(OUT / f"s6-devices-add-{w}-{theme}.png"))
    page.click("dialog button:has-text('Anlegen')")
    tok = page.wait_for_selector("code.dv-token")
    token = tok.inner_text().strip()
    assert len(token) >= 20
    href = page.get_attribute("dialog a:has-text('In der App öffnen')", "href")
    from urllib.parse import quote
    assert href == f"fundus://pair?u={quote(server.base, safe='')}&t={quote(token, safe='')}"
    page.click("dialog button:has-text('Kopieren')")
    page.wait_for_selector("dialog >> text=Kopiert")
    page.screenshot(path=str(OUT / f"s6-devices-token-{w}-{theme}.png"))
    # the token is never kept: not in storage, URL, title; gone from the DOM after "Fertig"
    leaks = page.evaluate("""(t) => [JSON.stringify(localStorage).includes(t), JSON.stringify(sessionStorage).includes(t),
        location.href.includes(t), document.title.includes(t)]""", token)
    assert leaks == [False, False, False, False]
    page.click("dialog button:has-text('Fertig')")
    page.wait_for_selector("code.dv-token", state="detached")
    assert token not in page.content()
    row = page.locator("tr", has_text=name)
    row.wait_for()
    assert row.locator(".badge").inner_text() == "aktiv"
    page.screenshot(path=str(OUT / f"s6-devices-list-{w}-{theme}.png"))
    row.locator("button:has-text('Widerrufen')").click()
    page.click("dialog button:has-text('Widerrufen')")
    page.locator("tr", has_text=name).locator(".badge", has_text="widerrufen").wait_for()
    assert db_rows(server, "SELECT revoked_at IS NOT NULL FROM app_device WHERE name = ?", name) == [(1,)]
    assert page.errors == []
    ctx.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("w,h", SIZES)
def test_deck_menu_and_notes(server, browser, w, h, theme):
    ctx, page = new_page(browser, w, h, theme)
    page.goto(f"{server.base}/portal/#folien?p=contoso")
    page.wait_for_selector("select[aria-label='Deck wählen']")
    page.select_option("select[aria-label='Deck wählen']", label=[o for o in page.eval_on_selector_all(
        "select[aria-label='Deck wählen'] option", "os => os.map(o => o.textContent)") if o.startswith("Handout")][0])
    # short label
    page.click("button.fg-deckmenu")
    page.click(".ctx-menu >> text=Kurzname")
    page.fill("#fg-deck-label", "Handout")
    assert page.inner_text(".fg-deckdlg__count") == "7 / 24"
    page.screenshot(path=str(OUT / f"s6-deck-label-{w}-{theme}.png"))
    page.click("dialog button:has-text('Speichern')")
    page.wait_for_selector("#fg-deck-label", state="detached")
    # default deck
    page.click("button.fg-deckmenu")
    page.click(".ctx-menu >> text=Als Standard-Deck")
    page.wait_for_function("() => [...document.querySelectorAll(\"select[aria-label='Deck wählen'] option\")].some(o => o.textContent.includes('· Standard'))")
    rows = db_rows(server, "SELECT name, short_label, is_default FROM exhibit_sequence ORDER BY name")
    assert ("handout", "Handout", 1) in rows
    # speaker note in the inspector
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press("j")
    page.keyboard.press("i")
    ta = page.wait_for_selector(".fg-insp__notes-ta")
    note = f"Hier zuerst die Frage stellen ({w} {theme})."
    ta.fill(note)
    page.click(".fg-insp__title")   # blur saves
    page.wait_for_selector(".fg-insp__notes >> text=Gespeichert")
    assert (note,) in db_rows(server, "SELECT speaker_notes FROM exhibit WHERE speaker_notes IS NOT NULL")
    page.locator(".fg-insp__notes").scroll_into_view_if_needed()
    page.screenshot(path=str(OUT / f"s6-inspector-notes-{w}-{theme}.png"))
    # undo for the next run: clear the note and the default mark
    ta.fill("")
    page.click(".fg-insp__title")
    page.wait_for_selector(".fg-insp__notes >> text=Gespeichert")
    assert db_rows(server, "SELECT count(*) FROM exhibit WHERE speaker_notes IS NOT NULL") == [(0,)]
    server.api(f"/api/decks/{db_rows(server, 'SELECT id FROM exhibit_sequence WHERE name = ?', 'handout')[0][0]}", {"default": False, "short_label": None})
    assert page.errors == []
    ctx.close()
