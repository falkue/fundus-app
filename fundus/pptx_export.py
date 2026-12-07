"""PowerPoint export of ordered decks and slide sets (0.3.1 WP-5).

One .pptx slide per Fundus slide: the stored PNG of that version full-bleed on a 16:9 page (13.333 x 7.5 in, scaled
to fit and centred on white; a slide whose PNG is gone becomes a text slide with "(Bild fehlt)"). The speaker notes
carry title, so-what, the sources (the exhibit's source line plus its linked documents), the Fundus reference
('#<id> · project/set/slug · v<n>') and the verification stage. Core properties: the deck title (fundus.decks.
display_title) or the set title, author "Fundus".

Entry points: MCP fundus_exhibit_deck(action='pptx', …), GET /api/exhibits/export.pptx (the portal's Foliensatz
menu; builds into <data dir>/exports and returns the file as a download) and the CLI `fundus exhibits deck pptx …`
/ `fundus exhibits set pptx …`. Library: python-pptx (optional extra 'pptx')."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from fundus import decks as dk
from fundus import exhibits as ex
from fundus import i18n
from fundus import reviews as rv
from fundus.i18n import UserError
from fundus.store import Store

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
WIDTH_IN, HEIGHT_IN = 13.333, 7.5         # 16:9
VERSIONS = ("deck", "current", "verified")


def exports_dir(store: Store) -> Path:
    """<data dir>/exports – the folder next to the database where exports are built."""
    return store.path.parent / "exports"


def default_out(store: Store, *, deck=None, set_ref=None, project: str | None = None) -> Path:
    """<exports_dir>/<project>-<deck name or set slug>-<YYYYmmdd-HHMM>.pptx."""
    if deck:
        seq = dk.get_sequence(store, deck, project=project)
        proj, name = seq["project"], seq["name"]
    else:
        s = ex.resolve_set(store, set_ref, project)
        proj, name = s["project"], s["slug"]
    clean = lambda s: (re.sub(r"[^\w.,-]+", "-", str(s or "")).strip("-") or "export")
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return exports_dir(store) / f"{clean(proj)}-{clean(name)}-{stamp}.pptx"


def _items(store: Store, deck, set_ref, project: str | None) -> tuple[str, list[tuple]]:
    """(title for the core properties, [(deck version, exhibit id, set slug)]) in export order. Deck: the deck's own
    slide order with the version stored in it; set: its slides by slug (archived slides are left out, as in the
    portal)."""
    if deck:
        seq = dk.get_sequence(store, deck, project=project)
        title = dk.display_title(store, {**seq, "set_id": seq.get("set_id")})
        items = []
        for s in seq["slides"]:
            r = store.db.execute("SELECT s.slug FROM exhibit e JOIN exhibit_set s ON s.id = e.set_id WHERE e.id = ?",
                                 (s["id"],)).fetchone()
            items.append((s["version"], s["id"], r["slug"] if r else ""))
        return title, items
    s = ex.resolve_set(store, set_ref, project)
    rows = store.db.execute("SELECT e.id, s.slug set_slug FROM exhibit e JOIN exhibit_set s ON s.id = e.set_id "
                            "WHERE e.set_id = ? AND e.archived_at IS NULL ORDER BY e.slug", (s["id"],)).fetchall()
    title = " ".join(str(s["title"] or s["slug"]).split())
    return title, [(None, r["id"], r["set_slug"]) for r in rows]


def _version(store: Store, eid: int, deck_version: int | None, version: str, status: dict) -> int:
    """The version number this export shows for one slide."""
    current = store.db.execute("SELECT current_version FROM exhibit WHERE id = ?", (eid,)).fetchone()[0] or 1
    if version == "verified":
        return (status.get("verified") or {}).get("version") or current
    return deck_version if (version == "deck" and deck_version) else current


def _sources(store: Store, eid: int, sources_field: str | None) -> list[str]:
    """The source-line items (split at ' · ') plus the linked documents not already named in a line."""
    out = [x.strip(" ·;") for x in re.split(r"\s*·\s*", sources_field or "") if x.strip(" ·;")]
    have = " · ".join(out).casefold()
    for (title,) in store.db.execute("SELECT d.title FROM exhibit_link l JOIN document d ON d.id = CAST(l.target_id AS INTEGER) "
                                     "WHERE l.exhibit_id = ? AND l.target_kind = 'document' ORDER BY l.created_at", (eid,)):
        t = " ".join(str(title or "").split())
        if t and t.casefold() not in have and t not in out:
            out.append(t)
    return out


def _notes(store: Store, eid: int, row, set_slug: str, n: int, status: dict) -> str:
    parts = [row["title"] or row["slug"]]
    if row["so_what"]:
        parts += ["", row["so_what"]]
    srcs = _sources(store, eid, row["sources"])
    if srcs:
        parts += ["", i18n.tr("pptx_export.notes_sources"), *[f"- {s}" for s in srcs]]
    parts += ["", i18n.tr("pptx_export.notes_footer", id=eid, ref=f"{row['project']}/{set_slug}/{row['slug']}", n=n,
                          stage=status.get("label") or "—")]
    return "\n".join(parts)


def _stored_png(store: Store, eid: int, n: int) -> Path | None:
    """The stored PNG of one version, None when it is gone (the slide then becomes a text slide with '(Bild fehlt)')."""
    v = store.db.execute("SELECT png_sha FROM exhibit_version WHERE exhibit_id = ? AND n = ?", (eid, n)).fetchone()
    if v is None:
        return None
    p = ex.file_path(store, v["png_sha"], "png")
    return p if p.is_file() else None


def _place_picture(slide, png: Path, prs) -> None:
    """The image scaled to fit inside the slide keeping its aspect ratio, centred on the white page."""
    from PIL import Image
    from pptx.util import Emu
    sw, sh = prs.slide_width, prs.slide_height
    try:
        with Image.open(png) as im:
            iw, ih = im.size
    except OSError:
        iw = ih = 0
    if not iw or not ih:
        w, h, left, top = sw, sh, 0, 0
    else:
        scale = min(sw / iw, sh / ih)
        w, h = int(iw * scale), int(ih * scale)
        left, top = int((sw - w) / 2), int((sh - h) / 2)
    slide.shapes.add_picture(str(png), Emu(left), Emu(top), Emu(w), Emu(h))


def export(store: Store, *, deck=None, set_ref=None, project: str | None = None, out: Path, version: str = "deck",
           only_ready: bool = False) -> dict:
    """deck: ordered deck ref ('project/name' or id); set_ref: slide set ref – exactly one of both. version: 'deck'
    (the version stored in the deck item; for a set this is the current version), 'current', 'verified' (the pinned
    verified version where one exists, else the current one). only_ready: skip slides with verification confidence < 2
    and list them as skipped. Returns {path, slides, skipped, title}."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches
    if bool(deck) == bool(set_ref):
        raise UserError("pptx_export.give_deck_or_set")
    if version not in VERSIONS:
        raise UserError("pptx_export.bad_version", items=', '.join(VERSIONS))
    title, items = _items(store, deck, set_ref, project)
    stages = rv.slide_status(store, ids=[eid for _, eid, _ in items]) if items else {}
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(WIDTH_IN), Inches(HEIGHT_IN)
    blank = prs.slide_layouts[6]                      # no title placeholder: the slide is the image itself
    skipped, made = [], 0
    for deck_version, eid, set_slug in items:
        row = store.db.execute("SELECT * FROM exhibit WHERE id = ?", (eid,)).fetchone()
        status = stages.get(eid) or {}
        n = _version(store, eid, deck_version, version, status)
        if only_ready and (status.get("level") or 0) < 2:
            label = status.get("label")
            skipped.append({"id": eid, "title": row["title"] or row["slug"],
                            "reason": f"confidence {status.get('level') or 0} < 2" + (f" ({label})" if label else "")})
            continue
        slide = prs.slides.add_slide(blank)
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        png = _stored_png(store, eid, n)
        if png is not None:
            _place_picture(slide, png, prs)
        else:
            box = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(WIDTH_IN - 1), Inches(HEIGHT_IN - 1))
            box.text_frame.word_wrap = True
            box.text_frame.text = row["title"] or row["slug"]
            box.text_frame.add_paragraph().text = "(Bild fehlt)"
        slide.notes_slide.notes_text_frame.text = _notes(store, eid, row, set_slug, n, status)
        made += 1
    prs.core_properties.title = title
    prs.core_properties.author = "Fundus"
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    return {"path": str(out), "slides": made, "skipped": skipped, "title": title}