"""Shared helpers for the portal UI tests (0.3.8 WP-I0): an own Fundus server with seeded test data and a browser.

`portal_server` starts `fundus.mcp_server` on a free local port (never 8010) with a temporary database, projects folder
and cloud folder in a pytest tmp dir – never data/, no network, no scheduler, Gemini, photo worker or cloud poller. A child
process with the same environment seeds it: project „contoso“ with two slide sets and six slides, a self-review, feedback
points, one evidence item and one dataset. The data are deterministic (same titles, same order) so screenshots of two runs
compare pixel by pixel; timestamps are pinned to a fixed instant after seeding (see PIN_SQL), the browser clock too.

Older modules (test_selbstreview_ui.py, test_devices_ui.py) keep their own `server` fixtures.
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

ROOT = Path(__file__).resolve().parents[2]
VERSION = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
FIXED_NOW = "2026-12-06T10:00:00Z"          # browser clock (page.clock) and pinned database timestamps
PINNED_TS = "2026-12-06T09:00:00Z"          # an hour before FIXED_NOW: relative times read „vor 1 h“


def slide_png(n: int) -> bytes:
    """A placeholder slide (1600×900): navy title bars, a bar chart with a highlighted bar and the slide number."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1600, 900), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([60, 50, 1100, 95], fill=(28, 45, 90))
    d.rectangle([60, 115, 950, 150], fill=(28, 45, 90))
    for i in range(6):
        h = 160 + ((n * 37 + i * 71) % 380)
        x = 160 + i * 220
        d.rectangle([x, 780 - h, x + 140, 780], fill=(28, 45, 90) if i == n % 6 else (154, 162, 175))
    d.line([120, 782, 1480, 782], fill=(140, 140, 140), width=3)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


TITLES = ["Marktanteil wächst im Kernsegment", "Drei Treiber erklären das Wachstum", "Kosten sinken seit 2022",
          "Zwei Regionen tragen den Umsatz", "Neue Kunden kommen über Partner", "Die Marge bleibt stabil"]


def slide_html(n: int) -> str:
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Testfolie {n}</title></head><body><div class="page">'
            f'<div class="eyebrow">Testprojekt · Exhibit {n}</div><h1>{TITLES[(n - 1) % len(TITLES)]}</h1>'
            f'<div class="body"><p>Platzhalter für die UI-Tests.</p></div></div></body></html>')


SEED = r"""
import sys
from pathlib import Path
from fundus import Store, exhibits as ex, reviews as rv
root = Path(sys.argv[1])
st = Store(sys.argv[2])
csv = Path(sys.argv[3])
for sub in ("a", "b"):
    for p in sorted((root / "Contoso" / "exhibits" / sub).glob("*.png"), key=lambda p: int(p.stem.split("-")[1])):
        ex.register(st, p.with_suffix(".html"), p)
ex.create_set(st, "contoso", "02 Vertiefung", folders=["exhibits/b"])
default = st.db.execute("SELECT id FROM exhibit_set WHERE project = 'contoso' AND is_default = 1").fetchone()[0]
ex.rename_set(st, default, title="01 Marktüberblick")
ids = [r[0] for r in st.db.execute("SELECT id FROM exhibit WHERE project = 'contoso' ORDER BY id")]
rv.add_reviewer(st, "Keller, Anna")
rv.add(st, ids[0], "Die Achse braucht eine Einheit.", source="person", reviewer_ref="Keller, Anna")
rv.add(st, ids[1], "Quelle fehlt für die Zahl 2022.", source="owner")
rv.create(st, "contoso", slides=ids[:3], mode="self")
doc = st.document("Marktstudie Kaffeemühlen 2025", url="https://example.org/studie", publisher="Testverlag")
st.add("observation", {"metric": "Marktvolumen Kaffeemühlen Schweiz", "value": 120.5, "unit": "CHF Mio.", "period": "2025",
                       "document_id": doc})
try:
    from fundus import datasets as ds
    ds.add(st, [csv], title="Testumsätze nach Region", description="Kleiner Testdatensatz für die UI-Tests.",
           publisher="Testverlag", license="CC BY 4.0", project="contoso")
except Exception as e:      # datasets are optional for the smoke (extras missing): the routes still render
    print("dataset skipped:", e, file=sys.stderr)
st.close()
"""

# Extra data for routes the base seed does not cover (WP-T): a review with people and a received package. Seeded into a
# server of its own (fixture portal_server_extra), so the base server – and the German reference images – stay unchanged.
EXTRA_SEED = r"""
import sys
from pathlib import Path
from fundus import Store, reviews as rv, package as pk
st = Store(sys.argv[1])
tmp = Path(sys.argv[2])
ids = [r[0] for r in st.db.execute("SELECT id FROM exhibit WHERE project = 'contoso' ORDER BY id")]
rv.create(st, "contoso", slides=ids[3:6], title="Externe Prüfung", people=["Keller, Anna"], actor="test")
out = pk.export(st, [str(i) for i in ids[:2]], tmp / "pkg", actor="test", include_skill=False)
pk.receive(st, out["path"], sender="Muster, Max")

# Gemini card: the review with people also had a finished Gemini pre-review (report written as run_review leaves it)
import json
rid = st.db.execute("SELECT id FROM review WHERE mode != 'self' ORDER BY id LIMIT 1").fetchone()[0]
rep = {"model": "gemini-test", "total": 3, "done": 3, "tokens": {"prompt": 48210, "output": 6120}, "searches": 7,
       "started_at": "2026-12-06T08:40:00Z", "finished_at": "2026-12-06T08:52:00Z",
       "deck": {"summary": "Die drei Folien bauen sauber aufeinander auf; die Kernaussage zur Marge fehlt im Titel.", "comments": 1},
       "slides": {str(ids[3]): {"position": 1, "summary": "Zahlen stimmen mit der Quelle überein.", "comments": 1, "checks": 4,
                                "numbers": {"sourced": 3, "derived": 1, "wrong": 0, "unverified": 0}, "missing_sources": 0,
                                "unreachable_sources": [], "verified_before": 1, "known_numbers": 2},
                  str(ids[4]): {"position": 2, "summary": "Eine Zahl ist nicht belegbar, die Quelle fehlt.", "comments": 2, "checks": 3,
                                "numbers": {"sourced": 1, "derived": 0, "wrong": 1, "unverified": 1}, "missing_sources": 1,
                                "claims": {"wrong": 0, "doubt": 1}, "unreachable_sources": ["https://example.org/alt"],
                                "verified_before": 0, "known_numbers": 0},
                  str(ids[5]): {"position": 3, "error": "Zeitüberschreitung beim Modell"}}}
st.db.execute("UPDATE review SET gemini_state = 'done', gemini_model = 'gemini-test', gemini_report = ? WHERE id = ?",
              (json.dumps(rep, ensure_ascii=False), rid))
st.db.commit()
rv.add(st, ids[4], "Die Zahl 38 % ist in der Quelle nicht zu finden.", source="ai", review_id=rid, weight="error")
rv.add(st, ids[3], "Titel nennt die Kernaussage nicht.", source="ai", review_id=rid, weight="suggestion")
# own note of the self-review (Prüfungen › Eingang shows it as „Deine Notiz“)
srid = st.db.execute("SELECT id FROM review WHERE mode = 'self' ORDER BY id LIMIT 1").fetchone()[0]
rv.add(st, ids[1], "Legende kürzen, die Farben erklären sich selbst.", source="owner", review_id=srid, weight="suggestion")

# media library: a few synthetic photos (generated here, never Falk's archive), described as the local model would
from PIL import Image, ImageDraw
from fundus import photos as ph
pics = tmp / "fotos"
pics.mkdir()
for n, (bg, fg) in enumerate([((214, 222, 235), (28, 45, 90)), ((235, 226, 210), (150, 90, 30)), ((220, 235, 222), (40, 110, 60)),
                              ((238, 220, 224), (140, 40, 60)), ((226, 226, 226), (70, 70, 70)), ((222, 230, 238), (30, 90, 130))], 1):
    im = Image.new("RGB", (1200, 800) if n % 3 else (800, 1100), bg)
    d = ImageDraw.Draw(im)
    for k in range(5):
        d.rectangle([80 + k * 190, 300 + (k * 53 * n) % 240, 220 + k * 190, im.height - 80], fill=fg)
    d.ellipse([im.width - 300, 60, im.width - 80, 280], fill=(250, 250, 250))
    im.save(pics / f"feld-{n}.png")
res = ph.import_paths(st, [pics], survey="Feldstudie Werkhalle 2026", project="contoso", period="2026-03", place="Winterthur")
CAP = ["Werkhalle mit Maschinen", "Workshop mit Post-its", "Prototyp auf dem Tisch", "Gespräch am Empfang", "Lager mit Regalen", "Team am Whiteboard"]
CAP_EN = ["Factory floor with machines", "Workshop with sticky notes", "Prototype on the table", "Conversation at reception",
          "Warehouse with shelves", "Team at the whiteboard"]
TAGS = [("factory-floor", "observation", "machine"), ("workshop-room", "workshop", "post-its"), ("lab", "prototyping", "prototype"),
        ("clinic", "interview", "form"), ("warehouse", "routine-work", "tool"), ("office", "collaboration", "whiteboard")]
for k, pid in enumerate(res["ids"]):
    s_, a_, r_ = TAGS[k % 6]
    ph.apply_annotation(st, pid, {"caption_de": CAP[k % 6], "caption_en": CAP_EN[k % 6], "alt_de": CAP[k % 6], "alt_en": CAP_EN[k % 6],
                                  "setting": [s_], "activity": [a_], "artefact": [r_], "mood": ["focused"], "keywords": ["feldstudie"],
                                  "faces_identifiable": k == 1, "people_count": k % 3, "kind": "photo", "quality": "good"}, "test-model")

# data catalogue: topics × regions (coverage heatmap), a reference dataset (archive) and duplicate findings (data quality)
from fundus import datasets as ds, dataset_catalog as dc, cleanup
first = st.db.execute("SELECT id FROM dataset ORDER BY id LIMIT 1").fetchone()
if first:
    ds.update(st, first[0], {"tags": {"topic": ["ai-adoption", "workforce"], "region": ["ch", "dach"]}})
    for n, (title, topics, regions) in enumerate([("KI-Nutzung in Unternehmen", ["ai-adoption", "genai"], ["de", "dach"]),
                                                  ("Beschäftigung nach Branche", ["workforce"], ["ch"]),
                                                  ("Kundenzufriedenheit Handel", ["customer-experience"], [])], 1):
        f = tmp / f"zusatz-{n}.csv"
        f.write_text("jahr,wert\n2024,1\n2025,2\n")
        r = ds.add(st, [f], title=title, description="Testdatensatz für die Abdeckung.", publisher="Testverlag", license="CC BY 4.0")
        ds.update(st, r["dataset"], {"tags": {"topic": topics, "region": regions}})
    ref = tmp / "referenz"
    ref.mkdir()
    (ref / "README.md").write_text("# Referenzordner\nNur für die UI-Tests.\n")
    (ref / "teil-1.csv").write_text("a,b\n1,2\n")
    dc.add_reference(st, ref, title="Grosser Referenzbestand", description="Nicht kopierter Ordner (Referenz).", publisher="Testverlag")
doc2 = st.document("Marktstudie Kaffeemühlen 2025", url="https://example.org/studie", publisher="Testverlag")
st.add("observation", {"metric": "Marktvolumen Schweizer Kaffeemühlen", "value": 120.5, "unit": "CHF Mio.", "period": "2025",
                       "document_id": doc2})
st.add("observation", {"metric": "Marktvolumen Kaffeemühlen Schweiz", "value": 131.0, "unit": "CHF Mio.", "period": "2025",
                       "document_id": doc2})
cleanup.analyze(st, actor="test")
st.close()
"""

# Pin every timestamp-looking text column to one instant: two seeded runs then show the same dates and „vor …“ texts.
PIN_SQL = r"""
import sqlite3, sys, re
db = sqlite3.connect(sys.argv[1])
ts = sys.argv[2]
iso = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts%'").fetchall():
    try:
        cols = db.execute(f'PRAGMA table_info("{t}")').fetchall()
    except sqlite3.DatabaseError:
        continue
    for c in cols:
        name = c[1]
        if not re.search(r"(_at|_on|^ts|^at|time|^created|^updated|^modified|^changed)$", name):
            continue
        try:
            rows = db.execute(f'SELECT rowid, "{name}" FROM "{t}" WHERE typeof("{name}") = ?', ("text",)).fetchall()   # "text" would name feedback.text
        except sqlite3.DatabaseError:
            continue
        for rid, v in rows:
            if v and iso.match(v):
                nv = ts if ("T" in v) else ts.replace("T", " ").rstrip("Z")
                nv = nv if v.endswith("Z") or "+" in v[10:] else nv.rstrip("Z")
                db.execute(f'UPDATE "{t}" SET "{name}" = ? WHERE rowid = ?', (nv, rid))
db.commit()
db.close()
"""


def free_port(preferred: int | None = None) -> int:
    """A free local port; `preferred` first (the portal shows its own address, e.g. in „Claude Code verbinden“, so
    screenshots compare only with the same port)."""
    if preferred:
        with socket.socket() as sk:
            try:
                sk.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


SMOKE_PORT = 47810


class PortalServer:
    def __init__(self, base: str, db: Path):
        self.base = base
        self.db = db

    def api(self, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json", "Origin": self.base})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    def q(self, sql: str, args=()):
        import sqlite3
        with sqlite3.connect(self.db) as c:
            return c.execute(sql, args).fetchall()

    def ids(self) -> dict:
        """Ids for route placeholders: {set} first set, {set2} second, {slide} first slide, {review} self-review, {dataset}
        (slug) and {dataset_id}; on the extra server also {ext_review} (review with people) and {received} (package)."""
        sets = [r[0] for r in self.q("SELECT id FROM exhibit_set WHERE project = 'contoso' ORDER BY id")]
        slides = [r[0] for r in self.q("SELECT id FROM exhibit WHERE project = 'contoso' ORDER BY id")]
        rev = self.q("SELECT id FROM review WHERE mode = 'self' ORDER BY id LIMIT 1")
        try:
            ds = self.q("SELECT slug, id FROM dataset ORDER BY id LIMIT 1")
        except Exception:
            ds = []
        ext = self.q("SELECT id FROM review WHERE mode != 'self' ORDER BY id LIMIT 1")
        try:
            rec = self.q("SELECT id FROM received_package ORDER BY id LIMIT 1")
        except Exception:
            rec = []
        return {"set": sets[0] if sets else "", "set2": sets[1] if len(sets) > 1 else "", "slide": slides[0] if slides else "",
                "review": rev[0][0] if rev else "", "dataset": ds[0][0] if ds else "", "dataset_id": ds[0][1] if ds else "",
                "ext_review": ext[0][0] if ext else "", "received": rec[0][0] if rec else ""}


def portal_page(browser, w=1440, h=900, theme="light", lang=None, debug=False, clock=True):
    """A page with a fixed theme, language preference (localStorage fundus-lang; None = no entry) and clock. Collects
    page errors and console errors in page.errors."""
    ctx = browser.new_context(viewport={"width": w, "height": h}, color_scheme=theme, device_scale_factor=1, locale="de-CH",
                              timezone_id="Europe/Zurich")
    init = [f"localStorage.setItem('fundus-whatsnew-seen', '{VERSION}')", f"localStorage.setItem('fundus-theme', '{theme}')"]
    if lang:
        init.append(f"localStorage.setItem('fundus-lang', '{lang}')")
    if debug:
        init.append("localStorage.setItem('fundus-i18n-debug', '1')")
    ctx.add_init_script("try { " + "; ".join(init) + "; } catch (e) {}")
    page = ctx.new_page()
    if clock:
        page.clock.install(time=FIXED_NOW)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    # resource errors (a 502 of the model check, a missing thumbnail) are the server's business, not the page's
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.errors = errors
    return ctx, page
