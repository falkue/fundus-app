"""UI tests of the portal self-review (0.3.6 WP-5, UX-CONCEPT §3 and §7.3) in headless Chromium (Playwright).

The module starts its own Fundus server on a free local port with a temporary database, projects folder and cloud
folder (FUNDUS_DB, FUNDUS_PROJECTS, FUNDUS_CLOUD_DIR in a pytest tmp dir) – never port 8010, never data/, no network,
no scheduler, Gemini, photo worker or cloud poller. Test slides are registered by a child process with the same
environment. Screenshots go to docs/v0.3.6/out/ui/.

    .venv/bin/python -m pytest -q -m ui tests/ui
"""
from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "v0.3.6" / "out" / "ui"
VERSION = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
N_SLIDES = 12

playwright_api = pytest.importorskip("playwright.sync_api")


# ------------------------------------------------------------------ test data and server
def slide_png(n: int) -> bytes:
    """A placeholder slide (1600×900): navy title bars, a bar chart with a highlighted bar and the slide number."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1600, 900), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([60, 50, 1100, 95], fill=(28, 45, 90))
    d.rectangle([60, 115, 950, 150], fill=(28, 45, 90))
    d.rectangle([60, 175, 700, 185], fill=(200, 205, 212))
    for i in range(6):
        h = 160 + ((n * 37 + i * 71) % 380)
        x = 160 + i * 220
        d.rectangle([x, 780 - h, x + 140, 780], fill=(28, 45, 90) if i == n % 6 else (154, 162, 175))
    d.line([120, 782, 1480, 782], fill=(140, 140, 140), width=3)
    d.rectangle([60, 830, 900, 842], fill=(200, 205, 212))
    d.text((1480, 840), str(n), fill=(28, 45, 90))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def slide_html(n: int) -> str:
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8"></head><body><div class="page">'
            f'<div class="eyebrow">Testprojekt · Exhibit {n}</div><h1>Testfolie {n}: Marktanteil wächst im Kernsegment</h1>'
            f'<div class="body"><p>Platzhalter für die UI-Tests.</p></div></div></body></html>')


REGISTER = r"""
import sys
from pathlib import Path
from fundus import Store, exhibits as ex
root = Path(sys.argv[1])
st = Store(sys.argv[2])
for p in sorted((root / "Contoso" / "exhibits").glob("*.png"), key=lambda p: int(p.stem.split("-")[1])):
    ex.register(st, p.with_suffix(".html"), p)
st.close()
"""


def free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


class Server:
    def __init__(self, base: str, db: Path):
        self.base = base
        self.db = db

    def api(self, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json", "Origin": self.base})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    def slide_ids(self) -> list[int]:
        import sqlite3
        with sqlite3.connect(self.db) as c:
            return [r[0] for r in c.execute("SELECT id FROM exhibit WHERE project = 'contoso' ORDER BY id")]

    def set_id(self) -> int:
        import sqlite3
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT id FROM exhibit_set WHERE project = 'contoso' ORDER BY id LIMIT 1").fetchone()[0]

    def self_review(self, ids: list[int]) -> dict:
        return self.api("/api/reviews", {"mode": "self", "project": "contoso", "slides": ids})


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    base_dir = tmp_path_factory.mktemp("fundus-ui")
    projects = base_dir / "Projects"
    folder = projects / "Contoso" / "exhibits"
    folder.mkdir(parents=True)
    for n in range(1, N_SLIDES + 1):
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
    subprocess.run([sys.executable, "-c", REGISTER, str(projects), str(db)], cwd=ROOT, env=env, check=True, timeout=120)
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
        assert len(srv.slide_ids()) == N_SLIDES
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


# Fake visual viewport: panel.js listens on window.visualViewport at creation, so the replacement must exist before the
# portal script runs. window.__vvh (set by the test through page.evaluate) shrinks it like an on-screen keyboard.
FAKE_VV = """
(() => {
  const fake = new EventTarget();
  const g = (f) => ({ get: f, configurable: true });
  Object.defineProperties(fake, {
    height: g(() => window.__vvh ?? window.innerHeight), width: g(() => window.innerWidth),
    offsetTop: g(() => 0), offsetLeft: g(() => 0), pageTop: g(() => window.scrollY), pageLeft: g(() => window.scrollX),
    scale: g(() => 1),
  });
  Object.defineProperty(window, 'visualViewport', { configurable: true, get: () => fake });
})();
"""


def new_page(browser, w, h, theme="light", touch=False, fake_vv=False):
    ctx = browser.new_context(viewport={"width": w, "height": h}, color_scheme=theme, has_touch=touch,
                              device_scale_factor=1, locale="de-CH")
    ctx.add_init_script(f"try {{ localStorage.setItem('fundus-whatsnew-seen', '{VERSION}'); "
                        f"localStorage.setItem('fundus-theme', '{theme}'); }} catch (e) {{}}")
    if fake_vv:
        ctx.add_init_script(FAKE_VV)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors
    return ctx, page


def open_review(page, srv, rid, n_total, pos=1):
    page.goto(f"{srv.base}/portal/#selbstreview?r={rid}&n={pos}")
    wait_pos(page, pos, n_total)
    page.wait_for_function("() => { const i = document.querySelector('.sr-img'); return i && i.complete && i.naturalWidth > 0; }")
    page.wait_for_selector(".sr-main.rk-panel")
    page.wait_for_selector(".rk-field textarea")
    page.wait_for_timeout(250)


def wait_pos(page, pos, total):
    page.wait_for_function("(t) => document.querySelector('.sr-pos')?.textContent.trim() === t", arg=f"{pos} / {total}",
                           timeout=10000)


def verdicts(srv, rid) -> dict:
    return {int(k): v for k, v in (srv.api(f"/api/reviews/{rid}")["self"].get("verdicts") or {}).items()}


def shot(page, name):
    path = OUT / f"{name}.png"
    page.screenshot(path=str(path))
    return path


def blur(page):
    page.evaluate("() => document.activeElement?.blur?.()")


def project_of(srv, eid) -> str:
    import sqlite3
    with sqlite3.connect(srv.db) as c:
        return c.execute("SELECT project FROM exhibit WHERE id = ?", (eid,)).fetchone()[0]


# ------------------------------------------------------------------ start from „Prüfen ▾“
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_start_from_pruefen_menu(server, browser, theme):
    ctx, page = new_page(browser, 1440, 900, theme)
    try:
        sid = server.set_id()
        page.goto(f"{server.base}/portal/#folien?p=contoso&set={sid}")
        btn = page.locator("button[data-tour='pruefen']")
        btn.wait_for()
        page.wait_for_timeout(400)
        assert not page.locator(".fg-selbar").is_visible()     # no marked slides: no (empty) selection bar
        btn.click()
        item = page.get_by_text("Selbst-Review starten", exact=True)
        if theme == "dark":                   # the light run started it already: now it offers to continue
            item = page.get_by_text(re.compile(r"^Selbst-Review fortsetzen"))
        item.wait_for()
        shot(page, f"01-pruefen-menu-1440-{theme}")
        item.click()
        page.wait_for_function("() => location.hash.startsWith('#selbstreview?r=')")
        page.wait_for_selector(".sr-main.rk-panel")
        wait_pos(page, 1, N_SLIDES)
        assert page.locator(".sr-crumb b").inner_text().strip()
        shot(page, f"02-start-1440-{theme}")
        assert not page.errors, page.errors
    finally:
        ctx.close()


# ------------------------------------------------------------------ keys: J, Esc, 1, ⌘Z, 3 + Rückgängig
def test_keys_navigation_verdicts_undo_and_cut(server, browser):
    ids = server.slide_ids()[0:4]
    r = server.self_review(ids)
    rid = r["id"]
    ctx, page = new_page(browser, 1440, 900, "light")
    try:
        open_review(page, server, rid, 4)
        blur(page)
        # J moves on
        page.keyboard.press("j")
        wait_pos(page, 2, 4)
        assert "n=2" in page.evaluate("location.hash")
        # Esc stays in the mode
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert page.evaluate("location.hash").startswith("#selbstreview?r=")
        assert page.locator(".sr-bar").is_visible() and page.locator(".shell--focus").count() == 1
        wait_pos(page, 2, 4)
        # 1 sets „Passt“ and moves on
        page.keyboard.press("1")
        wait_pos(page, 3, 4)
        assert verdicts(server, rid) == {2: "ok"}
        page.wait_for_selector(".rk-toast:not(.rk-toast--out)")
        assert page.locator(".sr-th[data-pos='2'] .sr-v--ok").count() == 1
        # ⌘Z takes it back (and returns to that slide)
        page.keyboard.press("Meta+z")
        wait_pos(page, 2, 4)
        page.wait_for_function("() => !document.querySelector(\".sr-th[data-pos='2'] .sr-v--ok\")")
        assert verdicts(server, rid) == {}
        # 3 sends the slide to the trash and offers undo
        page.keyboard.press("3")
        wait_pos(page, 3, 4)
        assert verdicts(server, rid) == {2: "cut"}
        assert project_of(server, ids[1]) == "_trash"
        toast = page.locator(".rk-toast:not(.rk-toast--out)")
        toast.wait_for()
        assert "Papierkorb" in toast.inner_text() and toast.locator(".rk-toast__undo").is_visible()
        shot(page, "03-cut-undo-toast-1440-light")
        toast.locator(".rk-toast__undo").click()
        wait_pos(page, 2, 4)
        page.wait_for_function("() => !document.querySelector(\".sr-th[data-pos='2'] .sr-v--cut\")")
        assert verdicts(server, rid) == {}
        assert project_of(server, ids[1]) == "contoso"
        assert not page.errors, page.errors
    finally:
        ctx.close()


def test_ctrl_z_also_undoes(server, browser):
    ids = server.slide_ids()[4:6]
    rid = server.self_review(ids)["id"]
    ctx, page = new_page(browser, 1440, 900, "light")
    try:
        open_review(page, server, rid, 2)
        blur(page)
        page.keyboard.press("1")
        wait_pos(page, 2, 2)
        assert verdicts(server, rid) == {1: "ok"}
        page.keyboard.press("Control+z")
        wait_pos(page, 1, 2)
        assert verdicts(server, rid) == {}
    finally:
        ctx.close()


# ------------------------------------------------------------------ the note field grows up to its limit
@pytest.mark.parametrize("w,h,theme", [(1920, 1080, "light"), (1920, 1080, "dark"), (1440, 900, "light"), (1440, 900, "dark"),
                                       (1000, 1300, "light"), (1000, 1300, "dark")])
def test_field_grows_to_limit_and_stays_visible(server, browser, w, h, theme):
    """Side layout: the field grows with the text from 5 lines up to its limit (50 % of the column) and stops there.
    Dock layout: the field has its own column in the notes area and fills it up to the limit from the start (WP-3
    design, selbstreview.css); in both it never passes the limit and „Speichern“ stays inside the window."""
    ids = server.slide_ids()[6:9]
    rid = server.self_review(ids)["id"]
    ctx, page = new_page(browser, w, h, theme)
    try:
        open_review(page, server, rid, 3)
        blur(page)
        page.keyboard.press("n")
        ta = page.locator(".rk-field textarea")
        page.wait_for_function("() => document.activeElement?.matches('.rk-field textarea')")
        heights = []
        for lines in (1, 8, 30, 80):
            ta.fill("\n".join(f"Zeile {i + 1}: Die Achse braucht eine Einheit und die Quelle eine Jahreszahl." for i in range(lines)))
            page.wait_for_timeout(120)
            heights.append(ta.evaluate("(t) => t.getBoundingClientRect().height"))
        hmax = page.evaluate("() => parseFloat(getComputedStyle(document.querySelector('.rk-field')).getPropertyValue('--field-hmax')) || 0")
        assert hmax > 0
        mode = "side" if "rk-panel--side" in page.locator(".sr-main").get_attribute("class") else "dock"
        shot(page, f"04-field-full-{mode}-{w}-{theme}")
        assert heights[0] <= heights[1] <= heights[2] <= heights[3], heights
        if mode == "side":
            assert heights[1] > heights[0], f"field does not grow: {heights}"
        assert heights[3] <= hmax + 1, (heights, hmax)
        assert heights[3] == pytest.approx(hmax, abs=1), f"field never reaches its limit: {heights}, {hmax}"
        assert heights[3] == pytest.approx(heights[2], abs=1), f"field keeps growing past the limit: {heights}"
        # field and „Speichern“ stay inside the window
        save = page.locator(".rk-field__save")
        box = save.bounding_box()
        tbox = ta.bounding_box()
        assert box and 0 <= box["y"] and box["y"] + box["height"] <= h, (box, h)
        assert tbox and tbox["y"] >= 0 and tbox["y"] + tbox["height"] <= h, (tbox, h)
        assert save.is_visible()
        # the slide stays visible above it
        ibox = page.locator(".sr-img").bounding_box()
        assert ibox and ibox["height"] > 80 and ibox["y"] >= 0, ibox
        assert not page.errors, page.errors
    finally:
        page.evaluate("() => { try { Object.keys(localStorage).filter((k) => k.startsWith('fundus-review-draft')).forEach((k) => localStorage.removeItem(k)); } catch (e) {} }")
        ctx.close()


# ------------------------------------------------------------------ default layout
@pytest.mark.parametrize("w,h,mode", [(1440, 900, "dock"), (1920, 1080, "side")])
def test_default_layout(server, browser, w, h, mode):
    ids = server.slide_ids()[9:12]
    rid = server.self_review(ids)["id"]
    for theme in ("light", "dark"):
        ctx, page = new_page(browser, w, h, theme)
        try:
            open_review(page, server, rid, 3)
            main = page.locator(".sr-main")
            assert f"rk-panel--{mode}" in main.get_attribute("class")
            assert page.locator(".sr-lay[aria-pressed='true']").get_attribute("aria-label") == ("Notizen unten" if mode == "dock" else "Notizen rechts")
            shot(page, f"05-layout-{mode}-{w}-{theme}")
            assert not page.errors, page.errors
        finally:
            ctx.close()


# ------------------------------------------------------------------ on-screen keyboard (visualViewport smaller)
@pytest.mark.parametrize("w,h,kb", [(1000, 1300, 420), (1440, 900, 360), (1920, 1080, 420)])
def test_simulated_keyboard_keeps_save_visible(server, browser, w, h, kb):
    ids = server.slide_ids()[0:3]
    rid = server.self_review(ids)["id"]
    ctx, page = new_page(browser, w, h, "light", touch=True, fake_vv=True)
    try:
        open_review(page, server, rid, 3)
        blur(page)
        page.keyboard.press("n")
        ta = page.locator(".rk-field textarea")
        ta.fill("Quelle fehlt\nZweite Zeile\nDritte Zeile")
        vvh = page.evaluate("(kb) => { window.__vvh = window.innerHeight - kb; window.visualViewport.dispatchEvent(new Event('resize')); return window.__vvh; }", kb)
        page.wait_for_timeout(300)
        assert page.locator(".sr-notes.rk-notes--collapsed").count() == 1          # the list folds in
        save = page.locator(".rk-field__save")
        box = save.bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= vvh, f"Speichern hidden by the keyboard: {box}, visible height {vvh}"
        tbox = ta.bounding_box()
        assert tbox and tbox["y"] >= 0 and tbox["y"] + min(tbox["height"], 40) <= vvh, (tbox, vvh)
        shot(page, f"06-keyboard-{w}-light")
        # keyboard gone: list back
        page.evaluate("() => { window.__vvh = undefined; window.visualViewport.dispatchEvent(new Event('resize')); }")
        page.wait_for_timeout(200)
        assert page.locator(".sr-notes.rk-notes--collapsed").count() == 0
        assert not page.errors, page.errors
    finally:
        page.evaluate("() => { try { Object.keys(localStorage).filter((k) => k.startsWith('fundus-review-draft')).forEach((k) => localStorage.removeItem(k)); } catch (e) {} }")
        ctx.close()


# ------------------------------------------------------------------ finger and pencil (112c7d1)
def _touch_drag(cdp, x0, y0, x1, y1, steps=12):
    """A finger stroke at a human pace (≈ 60 Hz) that comes to rest before lifting – without the pause Chromium sees a
    fling, and the next tap only stops the fling instead of clicking (tap suppression)."""
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
    for i in range(1, steps + 1):
        time.sleep(0.016)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x0 + (x1 - x0) * i / steps, "y": y0 + (y1 - y0) * i / steps}]})
    time.sleep(0.15)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def _pen_drag(cdp, x0, y0, x1, y1, steps=10):
    base = {"pointerType": "pen", "button": "left"}
    cdp.send("Input.dispatchMouseEvent", {**base, "type": "mousePressed", "x": x0, "y": y0, "buttons": 1, "clickCount": 1})
    for i in range(1, steps + 1):
        cdp.send("Input.dispatchMouseEvent", {**base, "type": "mouseMoved", "x": x0 + (x1 - x0) * i / steps, "y": y0 + (y1 - y0) * i / steps, "buttons": 1})
    cdp.send("Input.dispatchMouseEvent", {**base, "type": "mouseReleased", "x": x1, "y": y1, "buttons": 0, "clickCount": 1})


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_touch_swipes_without_tool_and_draws_with_pen_tool(server, browser, theme):
    ids = server.slide_ids()[3:6]
    rid = server.self_review(ids)["id"]
    ctx, page = new_page(browser, 1000, 1300, theme, touch=True)
    try:
        open_review(page, server, rid, 3)
        cdp = ctx.new_cdp_session(page)
        ib = page.locator(".sr-img").bounding_box()
        cx, cy = ib["x"] + ib["width"] / 2, ib["y"] + ib["height"] / 2
        # no tool: a finger stroke across the slide does not draw – a horizontal swipe turns the page
        assert page.locator(".rk-frame--draw").count() == 0
        _touch_drag(cdp, cx + 150, cy, cx - 150, cy)
        wait_pos(page, 2, 3)
        page.wait_for_timeout(250)
        assert page.locator(".rk-frame .rk-draft").count() == 0 and page.locator(".rk-sk-bar").count() == 0
        assert page.locator(".sr-pending").count() == 0
        _touch_drag(cdp, cx - 150, cy + 20, cx + 150, cy + 20)         # and back
        wait_pos(page, 1, 3)
        # pen tool chosen: the finger draws, no page turn
        page.locator(".sr-tool[title^='Stift']").tap()
        page.wait_for_selector(".rk-frame--draw")
        _touch_drag(cdp, cx - 120, cy - 60, cx + 120, cy + 40)
        page.wait_for_selector(".rk-frame .rk-draft")
        page.wait_for_selector(".rk-sk-bar")
        wait_pos(page, 1, 3)
        _touch_drag(cdp, cx - 100, cy + 80, cx + 60, cy + 120)        # a second stroke in the same sketch
        assert page.locator(".rk-frame polyline.rk-draft").count() >= 2
        shot(page, f"07-touch-pen-sketch-1000-{theme}")
        page.locator(".rk-sk-btn--done").tap()
        page.wait_for_selector(".sr-pending")
        wait_pos(page, 1, 3)
        page.wait_for_function("() => document.activeElement?.matches('.rk-field textarea')")
        shot(page, f"08-touch-pen-done-1000-{theme}")
        # discard the pending sketch again (⌘Z) – no note was saved
        blur(page)
        page.keyboard.press("Meta+z")
        page.wait_for_function("() => !document.querySelector('.sr-pending')")
        fb = server.api(f"/api/feedback?review={rid}&status=all&source=owner")
        assert not [i for s in fb.get("slides", []) for i in s.get("items", []) if i.get("id")]
        assert not page.errors, page.errors
    finally:
        ctx.close()


def test_pencil_draws_without_tool(server, browser):
    ids = server.slide_ids()[6:8]
    rid = server.self_review(ids)["id"]
    ctx, page = new_page(browser, 1000, 1300, "light", touch=True)
    try:
        open_review(page, server, rid, 2)
        cdp = ctx.new_cdp_session(page)
        ib = page.locator(".sr-img").bounding_box()
        cx, cy = ib["x"] + ib["width"] / 2, ib["y"] + ib["height"] / 2
        assert page.locator(".rk-frame--draw").count() == 0
        _pen_drag(cdp, cx - 100, cy - 40, cx + 100, cy + 40)
        page.wait_for_selector(".rk-sk-bar")
        assert page.locator(".rk-frame polyline.rk-draft").count() >= 1
        wait_pos(page, 1, 2)
        # a mouse drag without tool does not draw
        page.locator(".rk-sk-btn--discard").click()
        page.wait_for_function("() => !document.querySelector('.rk-frame .rk-draft')")
        page.mouse.move(cx - 80, cy)
        page.mouse.down()
        page.mouse.move(cx + 80, cy + 30, steps=8)
        page.mouse.up()
        page.wait_for_timeout(200)
        assert page.locator(".rk-frame .rk-draft").count() == 0 and page.locator(".sr-pending").count() == 0
        assert not page.errors, page.errors
    finally:
        ctx.close()
