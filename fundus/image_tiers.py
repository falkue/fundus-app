"""Image tiers of slide PNGs (0.3.7, docs/v0.3.7/CONCEPT.md 5.5).

Next to the stored original (`<sha>.png`, 3840 px) and the portal preview (`<sha>.preview.png`, 640 px) a slide gets a
viewer tier `<sha>.w2400.webp`: 2400 px wide WebP (quality 90, method 6) for the iPhone app and offline use. It is made on
the first request (`ensure_tier`, also via `/exhibits/<sha>.w2400.webp`) or ahead of time with `fundus exhibits tiers`
(`backfill`). Files are written atomically through a temp file next to the target, like `exhibits.put_file`."""
from __future__ import annotations

import os
from pathlib import Path

from fundus import exhibits as ex
from fundus.i18n import UserError, UserLookupError
from fundus.store import Store

TIERS: dict[str, tuple[int, str]] = {"w2400": (2400, "webp")}   # tier -> (max width, format)


def tier_ext(tier: str) -> str:
    """'w2400' -> 'w2400.webp'."""
    if tier not in TIERS:
        raise UserError("image_tiers.unknown_tier", tier=repr(tier), items=', '.join(TIERS))
    return f"{tier}.{TIERS[tier][1]}"


def tier_path(store: Store, png_sha: str, tier: str) -> Path:
    return ex.file_path(store, png_sha, tier_ext(tier))


def ensure_tier(store: Store, png_sha: str, tier: str) -> Path:
    """Path of the tier file of a stored PNG; made once (never upscaled). ValueError unknown tier, LookupError no PNG."""
    out = tier_path(store, png_sha, tier)
    if out.is_file():
        return out
    src = ex.file_path(store, png_sha, "png")
    if not src.is_file():
        raise UserLookupError("image_tiers.png_not_found")
    from PIL import Image
    width, fmt = TIERS[tier]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + f".tmp{os.getpid()}")
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")
            if im.width > width:
                im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
            im.save(tmp, fmt.upper(), quality=90, method=6)
        os.chmod(tmp, 0o644)
        tmp.replace(out)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return out


def _candidates(store: Store, project: str | None, favorites: bool) -> list[str]:
    cur = ("SELECT DISTINCT v.png_sha FROM exhibit e JOIN exhibit_version v ON v.exhibit_id = e.id AND v.n = e.current_version "
           "WHERE e.archived_at IS NULL AND e.project != ?")
    args: list = [ex.TRASH_PROJECT]
    if project:
        cur += " AND e.project = ?"
        args.append(project)
    if not favorites:
        return [r[0] for r in store.db.execute(cur, args)]
    from fundus import projects
    sets = projects.get_set_favorites(store)
    if not sets:
        return []
    marks = ",".join("?" * len(sets))
    shas = [r[0] for r in store.db.execute(cur + f" AND e.set_id IN ({marks})", args + sets)]
    deck = (f"SELECT DISTINCT v.png_sha FROM exhibit_sequence s JOIN exhibit_sequence_item i ON i.sequence_id = s.id "
            f"JOIN exhibit e ON e.id = i.exhibit_id "
            f"JOIN exhibit_version v ON v.exhibit_id = i.exhibit_id AND v.n = coalesce(i.version, e.current_version) "
            f"WHERE s.set_id IN ({marks}) AND e.project != ?")
    dargs: list = list(sets) + [ex.TRASH_PROJECT]
    if project:
        deck += " AND e.project = ?"
        dargs.append(project)
    shas += [r[0] for r in store.db.execute(deck, dargs)]
    return list(dict.fromkeys(shas))


def backfill(store: Store, project: str | None = None, favorites: bool = False, dry_run: bool = False) -> dict:
    """Make the w2400 tier ahead of time: current versions of live slides (outside the trash), optionally of one project
    and/or only of the favourite slide sets (plus the pinned versions of their decks). dry_run counts without writing."""
    res = {"candidates": 0, "made": 0, "skipped": 0, "missing": 0, "bytes": 0, "dry_run": bool(dry_run)}
    for sha in _candidates(store, project, favorites):
        res["candidates"] += 1
        if tier_path(store, sha, "w2400").is_file():
            res["skipped"] += 1
            continue
        if dry_run:
            if ex.file_path(store, sha, "png").is_file():
                res["made"] += 1
            else:
                res["missing"] += 1
            continue
        try:
            p = ensure_tier(store, sha, "w2400")
        except LookupError:
            res["missing"] += 1
            continue
        res["made"] += 1
        res["bytes"] += p.stat().st_size
    return res
