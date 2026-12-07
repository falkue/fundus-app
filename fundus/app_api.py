"""Read API of the iPhone app (0.3.7, docs/v0.3.7/CONCEPT.md 5.1–5.4): pure functions on the Store.

Shapes are the contract with FundusKit (ios/FundusKit, fixtures under Tests/FundusKitTests/Fixtures): library, set
manifest, changes, hello. Every manifest and the library carry a stable `rev` = the first 16 hex characters of sha256 over
their canonical JSON without `rev`/`generated_at`, so any visible change (new version, new deck order, renaming,
archiving, verification stage) changes the rev and nothing else does. Revs of all sets are cached per process; the key
is a cheap stamp of the tables they depend on. The HTTP side (token, ETag/304, files) is fundus/modules/app.py.

Visible = slide sets outside the trash project with at least one slide that is not archived; internal slides are
included (Falk's device, scope 'all', like the portal's admin view). No import of fundus.mcp_server here."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from fundus import exhibits as ex
from fundus.i18n import UserError
from fundus.store import Store

API = 1
FEATURES_BASE = ["tier.w2400", "deck_labels", "favorites.write", "search"]
MAX_KNOWN = 500
LABEL_MAX = 24
BODY_MAX = 1000
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
IMAGE_TIERS = ("preview", "w2400", "full")
TRASH = ex.TRASH_PROJECT


# ------------------------------------------------------------------ helpers
def iso(ts: str | None) -> str | None:
    """SQLite or ISO time text -> ISO 8601 UTC with Z, seconds precision ('2026-12-03 02:28:00' -> '2026-12-03T02:28:00Z').
    Naive times are UTC (Fundus writes CURRENT_TIMESTAMP / exhibits._now()); unparseable text is returned unchanged."""
    if ts is None or ts == "":
        return None
    s = str(ts).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return s
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _max(*vals):
    vals = [v for v in vals if v]
    return max(vals) if vals else None


def canonical_rev(obj: dict) -> str:
    body = {k: v for k, v in obj.items() if k not in ("rev", "generated_at")}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _natural_key(s: str) -> list:
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", s or "")]


def _short_project(title: str) -> str:
    return re.sub(r"^\d{2}\s+", "", title or "")


def _shorten(text: str, limit: int = LABEL_MAX) -> str:
    """Cut at the last word end within `limit` characters (no ellipsis); a single longer word is cut hard."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit + 1].rfind(" ")
    out = t[:cut] if cut > 0 else t[:limit]
    return out.rstrip(" -–—·,;:/") or t[:limit]


def _columns(store: Store, table: str) -> set[str]:
    return {r[1] for r in store.db.execute(f"PRAGMA table_info({table})")}


def _deck_label(store: Store, row) -> tuple[str, bool]:
    """(short label, derived?) of an exhibit_sequence row: the stored label (S5), else the display title shortened."""
    if "short_label" in row.keys() and row["short_label"]:
        return row["short_label"], False
    from fundus import decks
    return _shorten(decks.display_title(store, row)), True


def _default_deck_id(rows) -> int | None:
    """The default deck of one set: the stored mark (S5), else the newest deck (rows come newest first)."""
    for r in rows:
        if "is_default" in r.keys() and r["is_default"]:
            return r["id"]
    return rows[0]["id"] if rows else None


def _decks_of(store: Store, set_ids: list[int]) -> dict[int, list]:
    """exhibit_sequence rows per set, newest first (updated_at, then id), each with its item count as `n_items`."""
    out: dict[int, list] = {}
    if not set_ids:
        return out
    marks = ",".join("?" * len(set_ids))
    for r in store.db.execute(f"SELECT q.*, (SELECT count(*) FROM exhibit_sequence_item i WHERE i.sequence_id = q.id) AS n_items "
                              f"FROM exhibit_sequence q WHERE q.set_id IN ({marks}) ORDER BY q.updated_at DESC, q.id DESC",
                              list(set_ids)):
        out.setdefault(r["set_id"], []).append(r)
    return out


def _deck_head(store: Store, row, default_id: int | None) -> dict:
    from fundus import decks
    label, derived = _deck_label(store, row)
    return {"id": row["id"], "name": row["name"], "title": decks.display_title(store, row), "short_label": label,
            "label_derived": derived, "default": row["id"] == default_id}


# ------------------------------------------------------------------ hello
def hello(store: Store, auth_state: str, device: dict | None, version: str, site: str) -> dict:
    features = list(FEATURES_BASE)
    if "speaker_notes" in _columns(store, "exhibit"):
        features.insert(2, "speaker_notes")
    out = {"api": API, "fundus": version, "server_time": _now(), "site": site, "auth": auth_state}
    if auth_state == "ok" and device:
        out["device"] = {"id": device["id"], "name": device["name"]}
    out["features"] = features
    return out


# ------------------------------------------------------------------ set manifest
_SLIDE_SQL = ("SELECT e.*, v.n AS v_n, v.png_sha AS v_png, v.width AS v_w, v.height AS v_h FROM exhibit e "
              "JOIN exhibit_version v ON v.exhibit_id = e.id AND v.n = e.current_version ")


def _slide(row, status: dict) -> dict:
    st = status.get(row["id"]) or {}
    keys = row.keys()
    body = row["body_text"]
    return {"id": row["id"], "slug": row["slug"], "kind": row["kind"], "title": row["title"], "so_what": row["so_what"],
            "notes": row["notes"], "sources": row["sources"],
            "speaker_notes": (row["speaker_notes"] or None) if "speaker_notes" in keys else None,
            "body_text": body[:BODY_MAX] if body else body, "version": row["v_n"], "img": row["v_png"],
            "w": row["v_w"], "h": row["v_h"], "confidence": st.get("level"), "review_stage": st.get("stage"),
            "updated_at": iso(row["updated_at"] or row["created_at"])}


def _manifest(store: Store, set_id: int, status: dict | None = None, titles: dict | None = None) -> dict:
    s = store.db.execute("SELECT * FROM exhibit_set WHERE id = ?", (set_id,)).fetchone()
    if not s or s["project"] == TRASH:
        raise LookupError("set_not_found")
    rows = store.db.execute(_SLIDE_SQL + "WHERE e.set_id = ? AND e.archived_at IS NULL AND e.project != ?",
                            (set_id, TRASH)).fetchall()
    if not rows:
        raise LookupError("set_not_found")
    own = {r["id"]: r for r in rows}
    deck_rows = _decks_of(store, [set_id]).get(set_id, [])
    default_id = _default_deck_id(deck_rows)
    items_by: dict[int, list] = {}
    if deck_rows:
        marks = ",".join("?" * len(deck_rows))
        for it in store.db.execute(
                f"SELECT i.sequence_id, i.position, i.exhibit_id, i.version, e.current_version, "
                f"v.n AS v_n, v.png_sha AS v_png, v.title AS v_title, "
                f"c.n AS c_n, c.png_sha AS c_png, c.title AS c_title "
                f"FROM exhibit_sequence_item i JOIN exhibit e ON e.id = i.exhibit_id "
                f"LEFT JOIN exhibit_version v ON v.exhibit_id = i.exhibit_id AND v.n = coalesce(i.version, e.current_version) "
                f"LEFT JOIN exhibit_version c ON c.exhibit_id = i.exhibit_id AND c.n = e.current_version "
                f"WHERE i.sequence_id IN ({marks}) AND e.project != ? ORDER BY i.sequence_id, i.position",
                [r["id"] for r in deck_rows] + [TRASH]):
            items_by.setdefault(it["sequence_id"], []).append(it)
    # slides that decks show but that are not live slides of this set (archived, or kept in another set)
    extra_ids = sorted({it["exhibit_id"] for its in items_by.values() for it in its} - set(own))
    extra = {}
    if extra_ids:
        marks = ",".join("?" * len(extra_ids))
        extra = {r["id"]: r for r in store.db.execute(_SLIDE_SQL + f"WHERE e.id IN ({marks})", extra_ids)}
    if status is None:
        from fundus import reviews
        status = reviews.slide_status(store, ids=list(own) + list(extra))
    slides = [_slide(r, status) for r in rows]
    for r in extra.values():
        d = _slide(r, status)
        if r["archived_at"]:
            d["archived"] = True
        slides.append(d)
    titles_now = {d["id"]: d["title"] for d in slides}
    decks_out = []
    for q in deck_rows:
        head = _deck_head(store, q, default_id)
        head["updated_at"] = iso(q["updated_at"])
        items = []
        for it in items_by.get(q["id"], []):
            if it["v_png"] is not None:
                n, png, title = it["v_n"], it["v_png"], it["v_title"]
            elif it["c_png"] is not None:          # pinned version no longer stored: the current one
                n, png, title = it["c_n"], it["c_png"], it["c_title"]
            else:
                continue
            d = {"pos": it["position"], "id": it["exhibit_id"], "version": n, "img": png}
            if title and it["exhibit_id"] in titles_now and title != titles_now[it["exhibit_id"]]:
                d["title"] = title
            items.append(d)
        head["items"] = items
        decks_out.append(head)
    order, seen = [], set()
    default_items = next((d["items"] for d in decks_out if d["id"] == default_id), [])
    for it in default_items:
        i = it["id"]
        if i not in seen and (i in own or (i in extra and not extra[i]["archived_at"])):
            order.append(i)
            seen.add(i)
    order += [r["id"] for r in sorted(rows, key=lambda r: (_natural_key(r["slug"]), r["id"])) if r["id"] not in seen]
    if titles is None:
        from fundus import projects
        titles = projects.titles(store)
    updated = _max(*(iso(r["updated_at"] or r["created_at"]) for r in rows), iso(s["updated_at"]))
    out = {"api": API, "generated_at": _now(), "rev": "",
           "set": {"id": s["id"], "project": s["project"], "project_title": titles.get(s["project"]) or s["project"],
                   "title": s["title"], "updated_at": updated},
           "slides": slides, "all": {"order": order}, "decks": decks_out}
    out["rev"] = canonical_rev(out)
    return out


def set_manifest(store: Store, set_id: int) -> dict:
    """The manifest of one visible slide set (CONCEPT 5.4). LookupError('set_not_found') if unknown, in the trash or
    without a live slide."""
    return _manifest(store, int(set_id))


# ------------------------------------------------------------------ rev cache
_REV_CACHE: dict = {"key": None, "sets": {}}
_CACHE_LOCK = threading.Lock()


def _clear_cache() -> None:
    with _CACHE_LOCK:
        _REV_CACHE["key"], _REV_CACHE["sets"] = None, {}


def _one(store: Store, sql: str):
    try:
        r = store.db.execute(sql).fetchone()
        return tuple(r) if r is not None else None
    except sqlite3.Error:
        return None


def _stamp(store: Store) -> tuple:
    return (
        _one(store, "SELECT max(id) FROM changelog"),
        _one(store, "SELECT max(id) FROM exhibit_version"),
        _one(store, "SELECT max(updated_at), count(*), sum(archived_at IS NOT NULL), max(current_version), "
                    "sum(current_version), max(id) FROM exhibit"),
        _one(store, "SELECT max(updated_at), count(*) FROM exhibit_sequence"),
        _one(store, "SELECT count(*) FROM exhibit_sequence_item"),
        _one(store, "SELECT max(updated_at), count(*) FROM exhibit_set"),
        _one(store, "SELECT max(id) FROM feedback"),
        _one(store, "SELECT max(id) FROM item_check"),
        _one(store, "SELECT max(id) FROM review"),
        _one(store, "SELECT value FROM meta WHERE key = 'portal:set_favorites'"),
        _one(store, "SELECT count(*), max(rowid) FROM project"),
    )


def _visible_set_ids(store: Store) -> list[int]:
    return [r[0] for r in store.db.execute(
        "SELECT DISTINCT e.set_id FROM exhibit e JOIN exhibit_set s ON s.id = e.set_id "
        "WHERE e.archived_at IS NULL AND e.project != ? AND s.project != ?", (TRASH, TRASH))]


def _set_cache(store: Store) -> dict[int, dict]:
    """{set id: {rev, updated_at, cover}} of every visible set, recomputed only when the stamp changes."""
    key = (str(store.path), _stamp(store))
    with _CACHE_LOCK:
        if _REV_CACHE["key"] == key:
            return _REV_CACHE["sets"]
    from fundus import projects, reviews
    status = reviews.slide_status(store)                 # one pass for all slides instead of one per set
    titles = projects.titles(store)
    sets = {}
    for sid in _visible_set_ids(store):
        try:
            m = _manifest(store, sid, status=status, titles=titles)
        except LookupError:
            continue
        default = next((d for d in m["decks"] if d["default"]), None)
        imgs = {d["id"]: d["img"] for d in m["slides"]}
        first = default["items"][0]["id"] if default and default["items"] else (m["all"]["order"] or [None])[0]
        sets[sid] = {"rev": m["rev"], "updated_at": m["set"]["updated_at"], "cover": imgs.get(first)}
    with _CACHE_LOCK:
        _REV_CACHE["key"], _REV_CACHE["sets"] = key, sets
    return sets


def set_revs(store: Store) -> dict[int, str]:
    return {sid: v["rev"] for sid, v in _set_cache(store).items()}


# ------------------------------------------------------------------ library
def library(store: Store) -> dict:
    from fundus import projects
    cache = _set_cache(store)
    ids = list(cache)
    rows = []
    if ids:
        marks = ",".join("?" * len(ids))
        rows = store.db.execute(
            f"SELECT s.id, s.project, s.slug, s.title, s.is_default, s.created_at, "
            f"(SELECT count(*) FROM exhibit e WHERE e.set_id = s.id AND e.archived_at IS NULL AND e.project != ?) AS n "
            f"FROM exhibit_set s WHERE s.id IN ({marks}) ORDER BY s.project, s.is_default DESC, s.created_at, s.id",
            [TRASH] + ids).fetchall()
    favs = projects.get_set_favorites(store)
    fav_set = set(favs)
    deck_rows = _decks_of(store, ids)
    sets_out, by_project = [], {}
    for r in rows:
        c = cache[r["id"]]
        drows = deck_rows.get(r["id"], [])
        default_id = _default_deck_id(drows)
        decks_out = []
        for q in drows:
            head = _deck_head(store, q, default_id)
            head["slides"] = q["n_items"]
            head["updated_at"] = iso(q["updated_at"])
            decks_out.append(head)
        sets_out.append({"id": r["id"], "project": r["project"], "slug": r["slug"], "title": r["title"], "slides": r["n"],
                         "updated_at": c["updated_at"], "rev": c["rev"], "favorite": r["id"] in fav_set,
                         "cover": c["cover"], "decks": decks_out})
        by_project.setdefault(r["project"], []).append(sets_out[-1])
    sort = projects.get_sort(store)
    titles = projects.titles(store)
    made = projects.created(store)
    names = list(by_project)
    if sort in ("name_asc", "name_desc"):
        names.sort(key=lambda p: ((titles.get(p) or p).casefold(), p), reverse=sort == "name_desc")
    else:
        names.sort(key=lambda p: (made.get(p) or "", p), reverse=sort == "created_desc")
    projects_out = []
    for i, p in enumerate(names):
        title = titles.get(p) or p
        projects_out.append({"id": p, "title": title, "short": _short_project(title), "position": i,
                             "sets": [s["id"] for s in by_project[p]],
                             "updated_at": _max(*(s["updated_at"] for s in by_project[p]))})
    order = {p: i for i, p in enumerate(names)}
    sets_out.sort(key=lambda s: order[s["project"]])        # stable: keeps the set order within a project
    out = {"api": API, "generated_at": _now(), "rev": "", "project_sort": sort,
           "favorites": [f for f in favs if f in cache], "projects": projects_out, "sets": sets_out}
    out["rev"] = canonical_rev(out)
    return out


# ------------------------------------------------------------------ changes
def changes(store: Store, known: dict, library_rev: str | None) -> dict:
    """What changed since the app's state: only differences (removed / changed with the new rev)."""
    if not isinstance(known, dict):
        raise ValueError("bad_request")
    if len(known) > MAX_KNOWN:
        raise ValueError("too_many")
    want = {}
    for k, v in known.items():
        if not isinstance(k, (str, int)) or isinstance(k, bool) or not re.fullmatch(r"\d{1,12}", str(k)):
            raise ValueError("bad_set_id")
        want[str(k)] = (int(k), v)
    cache = _set_cache(store)
    lib_rev = library(store)["rev"]
    sets = {}
    for k, (sid, rev) in want.items():
        c = cache.get(sid)
        if c is None:
            sets[k] = {"state": "removed"}
        elif c["rev"] != rev:
            sets[k] = {"state": "changed", "rev": c["rev"], "updated_at": c["updated_at"]}
    return {"api": API, "library_rev": lib_rev, "library_changed": library_rev != lib_rev, "sets": sets}


# ------------------------------------------------------------------ images
def image_file(store: Store, png_sha: str, tier: str) -> tuple[Path, str]:
    """(path, content type) of a slide image. Only hashes of stored slide versions outside the trash; the path is built
    from the validated hash alone (nothing from the request reaches the file system)."""
    if not isinstance(png_sha, str) or not SHA_RE.fullmatch(png_sha):
        raise ValueError("bad_hash")
    if tier not in IMAGE_TIERS:
        raise ValueError("bad_tier")
    hit = store.db.execute("SELECT 1 FROM exhibit_version v JOIN exhibit e ON e.id = v.exhibit_id "
                           "WHERE v.png_sha = ? AND e.project != ? LIMIT 1", (png_sha, TRASH)).fetchone()
    if not hit:
        raise LookupError("not_found")
    if tier == "preview":
        p = ex.file_path(store, png_sha, "preview.png")
        if not p.is_file():
            ex.make_preview(store, png_sha)
        ctype = "image/png"
    elif tier == "full":
        p, ctype = ex.file_path(store, png_sha, "png"), "image/png"
    else:
        from fundus import image_tiers
        p, ctype = image_tiers.ensure_tier(store, png_sha, "w2400"), "image/webp"
    if not p.is_file():
        raise LookupError("not_found")
    return p, ctype


# ------------------------------------------------------------------ search and favourites (WP-S4)
Q_MAX = 200
LIMIT_MAX = 100


def search(store: Store, q: str, limit: int = 30) -> dict:
    """Slide sets and projects by folded title words (every word must occur), slides by the slide search (without aspect
    grouping, so no language model), only what the app can open: visible sets, no archived or trashed slides. Each slide
    carries its positions in the decks of its set. ValueError('empty_query' | 'query_too_long')."""
    from fundus import projects, slide_search
    q = " ".join(str(q or "").split())
    if not q:
        raise ValueError("empty_query")
    if len(q) > Q_MAX:
        raise ValueError("query_too_long")
    limit = max(1, min(int(limit), LIMIT_MAX))
    words = ex._fold(q).split()

    def hit(*texts) -> bool:
        folded = [ex._fold(t or "") for t in texts]
        return all(any(w in f for f in folded) for w in words)

    visible = set(_visible_set_ids(store))
    sets_out, proj_slugs = [], set()
    if visible:
        marks = ",".join("?" * len(visible))
        rows = store.db.execute(f"SELECT id, project, title FROM exhibit_set WHERE id IN ({marks}) "
                                f"ORDER BY project, is_default DESC, created_at, id", sorted(visible)).fetchall()
        for r in rows:
            proj_slugs.add(r["project"])
            if len(sets_out) < limit and all(w in ex._fold(r["title"]) for w in words):
                sets_out.append({"id": r["id"], "title": r["title"], "project": r["project"]})
    titles = projects.titles(store)
    projects_out = []
    for slug in sorted(proj_slugs):
        title = titles.get(slug, slug) or slug
        if hit(title, slug):
            projects_out.append({"id": slug, "title": title})
    found = slide_search.search(store, q, limit=limit * 2, aspects=False, include_internal=True).get("slides", [])
    slides_out = []
    for b in found:
        if len(slides_out) >= limit:
            break
        e = store.db.execute(
            "SELECT e.id, e.set_id, e.title, e.project, e.archived_at, v.png_sha FROM exhibit e "
            "LEFT JOIN exhibit_version v ON v.exhibit_id = e.id AND v.n = e.current_version WHERE e.id = ?",
            (b.get("id"),)).fetchone()
        if not e or e["archived_at"] or e["project"] == TRASH or e["set_id"] not in visible:
            continue
        decks_out, seen = [], set()
        for d in store.db.execute(
                "SELECT q.*, i.position AS i_pos, (SELECT count(*) FROM exhibit_sequence_item j WHERE j.sequence_id = q.id) AS i_of "
                "FROM exhibit_sequence_item i JOIN exhibit_sequence q ON q.id = i.sequence_id "
                "WHERE i.exhibit_id = ? AND q.set_id = ? ORDER BY q.id, i.position", (e["id"], e["set_id"])):
            if d["id"] in seen:
                continue
            seen.add(d["id"])
            decks_out.append({"deck_id": d["id"], "pos": d["i_pos"], "of": d["i_of"],
                              "short_label": _deck_label(store, d)[0]})
        slides_out.append({"id": e["id"], "set_id": e["set_id"], "title": e["title"], "img": e["png_sha"],
                           "decks": decks_out})
    return {"api": API, "q": q, "sets": sets_out, "projects": projects_out, "slides": slides_out}


def set_favorite(store: Store, set_id: int, on: bool, actor: str) -> dict:
    """Mark or unmark one visible slide set as favourite (the portal's set star). The favourite list is written whole:
    an added set goes to the end, a set already marked is not added twice. LookupError('set_not_found')."""
    from fundus import projects
    if not isinstance(on, bool):
        raise UserError("app_api.favorite_bool")
    if isinstance(set_id, bool):
        raise LookupError("set_not_found")
    try:
        sid = int(set_id)
    except (TypeError, ValueError):
        raise LookupError("set_not_found") from None
    if sid not in set(_visible_set_ids(store)):
        raise LookupError("set_not_found")
    favs = projects.get_set_favorites(store)
    if on:
        new = favs if sid in favs else favs + [sid]
    else:
        new = [f for f in favs if f != sid]
    projects.set_set_favorites(store, new, actor=actor)
    return {"api": API, "favorites": projects.get_set_favorites(store)}
