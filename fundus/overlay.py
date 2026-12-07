"""Overlay: the drawn shape of a feedback point, rendered on the slide PNG of its version (Pillow, Magenta with halo).

Cached under <data dir>/cache/overlay/<fid>-<sha>.png (sha of the shape + the source PNG). render() returns None when
the point has no shape, or the slide's PNG is missing – never invents pixels.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from fundus import exhibits as ex
from fundus.i18n import UserLookupError
from fundus.store import Store

MAGENTA = (209, 31, 110)           # --mark
HALO = (255, 255, 255)


def _cache_dir(store: Store) -> Path:
    d = Path(store.path.parent) / "cache" / "overlay"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sha(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()[:16]


def _pen_strokes(shape) -> list[list[float]]:
    if isinstance(shape.get("strokes"), list) and shape["strokes"]:
        return [s for s in shape["strokes"] if isinstance(s, list) and len(s) >= 2]
    pts = shape.get("pts")
    if isinstance(pts, list) and len(pts) >= 2:
        return [pts]
    return []


def _draw_shape(draw, shape, W, H, width):
    """Draw the shape on (halo pass then magenta pass). Nothing for unknown shapes – the overlay must never crash."""
    def line(points):
        if len(points) < 2:
            return
        draw.line(points, fill=HALO, width=width + 8, joint="curve")
        draw.line(points, fill=MAGENTA, width=width, joint="curve")

    if shape.get("tool") == "rect":
        x1, y1, x2, y2 = shape["x"] * W, shape["y"] * H, (shape["x"] + shape["w"]) * W, (shape["y"] + shape["h"]) * H
        draw.rectangle([x1, y1, x2, y2], outline=HALO, width=width + 8)
        draw.rectangle([x1, y1, x2, y2], outline=MAGENTA, width=width)
    elif shape.get("tool") == "ellipse":
        x1, y1, x2, y2 = shape["x"] * W, shape["y"] * H, (shape["x"] + shape["w"]) * W, (shape["y"] + shape["h"]) * H
        draw.ellipse([x1, y1, x2, y2], outline=HALO, width=width + 8)
        draw.ellipse([x1, y1, x2, y2], outline=MAGENTA, width=width)
    elif shape.get("tool") == "arrow":
        x1, y1, x2, y2 = shape["x1"] * W, shape["y1"] * H, shape["x2"] * W, shape["y2"] * H
        line([(x1, y1), (x2, y2)])
        ang = math.atan2(y2 - y1, x2 - x1)
        head = max(10, width * 3.2)
        for da in (2.6, -2.6):
            draw.line([(x2, y2), (x2 - head * math.cos(ang + da), y2 - head * math.sin(ang + da))],
                      fill=HALO, width=width + 8)
            draw.line([(x2, y2), (x2 - head * math.cos(ang + da), y2 - head * math.sin(ang + da))],
                      fill=MAGENTA, width=width)
    elif shape.get("tool") == "pen":
        for stroke in _pen_strokes(shape):
            pts = [(stroke[i] * W, stroke[i + 1] * H) for i in range(0, len(stroke) - 1, 2)]
            line(pts)
    elif shape.get("tool") == "text":
        x, y = shape["x"] * W, shape["y"] * H
        r = max(8, width * 2.4)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=HALO)
        draw.ellipse([x - r * 0.62, y - r * 0.62, x + r * 0.62, y + r * 0.62], fill=MAGENTA)


def render(store: Store, fid):
    """Render the overlay of feedback point `fid` on the PNG of its version; None when there is no shape or the PNG is gone."""
    row = store.db.execute("SELECT * FROM feedback WHERE id = ?", (int(fid),)).fetchone()
    if row is None:
        raise UserLookupError("overlay.feedback_not_found", fid=fid)
    if not row["shape"]:
        return None
    try:
        shape = json.loads(row["shape"])
    except ValueError:
        return None
    if not isinstance(shape, dict) or not shape.get("tool"):
        return None
    if not row["exhibit_id"]:
        return None
    ex_row = store.db.execute("SELECT * FROM exhibit WHERE id = ?", (row["exhibit_id"],)).fetchone()
    if ex_row is None:
        return None
    version = row["version"] if row["version"] else ex_row["current_version"]
    v = store.db.execute("SELECT * FROM exhibit_version WHERE exhibit_id = ? AND n = ?", (row["exhibit_id"], version)).fetchone()
    if v is None:
        v = store.db.execute("SELECT * FROM exhibit_version WHERE exhibit_id = ? AND n = ?", (row["exhibit_id"], ex_row["current_version"])).fetchone()
    if v is None:
        return None
    src = ex.file_path(store, v["png_sha"], "png")
    if not src.exists():
        return None
    payload = {"fid": int(fid), "shape": shape, "png_sha": v["png_sha"], "version": version}
    dst = _cache_dir(store) / f"{int(fid)}-{_sha(payload)}.png"
    if dst.exists():
        return dst
    try:
        from PIL import Image, ImageDraw
        im = Image.open(src).convert("RGBA")
        overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        W, H = im.size
        line_width = max(3, round(W * 0.007))
        _draw_shape(draw, shape, W, H, line_width)
        out = Image.alpha_composite(im, overlay).convert("RGB")
        out.save(dst)
    except Exception:
        return None
    return dst
