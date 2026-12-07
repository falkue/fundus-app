"""Projects: own display names for project slugs. The slug ('northwind', 'acme-dealerships') stays the identity in
tags, origin, exhibits and slide sets; the title is only what people see (portal, listings)."""
from __future__ import annotations

import json

from .i18n import UserError, UserLookupError
from .store import Store, slug as _slug

TITLE_MAX = 120


def titles(store: Store) -> dict[str, str]:
    """{slug: title} of all projects with an own name."""
    return dict(store.db.execute("SELECT slug, title FROM project").fetchall())


def known(store: Store) -> list[str]:
    """Every project slug Fundus knows: slide sets, exhibits, project tags, import origins, named projects and projects
    with assigned datasets (fundus.project_data)."""
    rows = store.db.execute(
        "SELECT project FROM exhibit_set UNION SELECT project FROM exhibit UNION "
        "SELECT value FROM tag WHERE facet = 'project' UNION SELECT project FROM origin WHERE project IS NOT NULL "
        "UNION SELECT slug FROM project UNION SELECT project FROM project_dataset").fetchall()
    return sorted({r[0] for r in rows if r[0] and r[0] != "_trash"})   # _trash: the hidden trash project (fundus.trash)


def list_projects(store: Store) -> list[dict]:
    t = titles(store)
    return [{"project": p, "title": t.get(p)} for p in known(store)]


def set_title(store: Store, project: str, title: str | None, actor: str = "cli") -> dict:
    """Give a project its own name; empty/None removes it (the slug is shown again). The slug never changes."""
    p = _slug(project or "")
    if not p or p not in known(store):
        raise UserLookupError("projects.unknown_project", project=project)
    new = " ".join((title or "").split()) or None
    if new and len(new) > TITLE_MAX:
        raise UserError("projects.title_too_long", max=TITLE_MAX)
    old = titles(store).get(p)
    if new == old:
        return {"project": p, "title": old, "changed": False}
    with store.batch(actor):
        if new:
            store.db.execute("INSERT INTO project(slug, title) VALUES (?, ?) ON CONFLICT(slug) DO UPDATE SET "
                             "title = excluded.title, updated_at = CURRENT_TIMESTAMP", (p, new))
        else:
            store.db.execute("DELETE FROM project WHERE slug = ?", (p,))
        store.log("project", p, "update", {"title": {"old": old, "new": new}})
    return {"project": p, "title": new, "changed": True}


# Order of the projects in the portal's sidebar (one setting for every device, stored in meta)
SORTS = ("name_asc", "name_desc", "created_desc", "created_asc")
SORT_KEY = "portal:project_sort"


def get_sort(store: Store) -> str:
    r = store.db.execute("SELECT value FROM meta WHERE key = ?", (SORT_KEY,)).fetchone()
    return r[0] if r and r[0] in SORTS else "name_asc"


def set_sort(store: Store, sort: str, actor: str = "cli") -> dict:
    if sort not in SORTS:
        raise UserError("projects.bad_sort", items=', '.join(SORTS))
    old = get_sort(store)
    with store.batch(actor):
        store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (SORT_KEY, sort))
        if sort != old:
            store.log("portal", "project_sort", "update", {"project_sort": {"old": old, "new": sort}})
    return {"project_sort": sort}


# Pinned projects at the top of the portal's sidebar (0.3), one list for every device, stored in meta as JSON
PINS_KEY = "portal:project_pins"
MAX_PINS = 12


def get_pins(store: Store) -> list[str]:
    r = store.db.execute("SELECT value FROM meta WHERE key = ?", (PINS_KEY,)).fetchone()
    try:
        v = json.loads(r[0]) if r else []
    except (TypeError, ValueError):
        v = []
    return [str(x) for x in v if isinstance(x, str)][:MAX_PINS]


def set_pins(store: Store, pins: list, actor: str = "cli") -> dict:
    if not isinstance(pins, list) or not all(isinstance(x, str) for x in pins):
        raise UserError("projects.pins_list")
    known_ = set(known(store))
    clean = list(dict.fromkeys(p for p in pins if p in known_))[:MAX_PINS]
    old = get_pins(store)
    with store.batch(actor):
        store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (PINS_KEY, json.dumps(clean)))
        if clean != old:
            store.log("portal", "project_pins", "update", {"project_pins": {"old": old, "new": clean}})
    return {"project_pins": clean}


# Favourite slide sets (0.3): shown at the top of the sidebar and of the iPhone app; one list for every device
FAV_SETS_KEY = "portal:set_favorites"


def get_set_favorites(store: Store) -> list[int]:
    r = store.db.execute("SELECT value FROM meta WHERE key = ?", (FAV_SETS_KEY,)).fetchone()
    try:
        v = json.loads(r[0]) if r else []
    except (TypeError, ValueError):
        v = []
    ids = [int(x) for x in v if isinstance(x, int) or (isinstance(x, str) and x.isdigit())]
    alive = {row[0] for row in store.db.execute("SELECT id FROM exhibit_set")} if ids else set()
    return [i for i in ids if i in alive]


def set_set_favorites(store: Store, ids: list, actor: str = "cli") -> dict:
    if not isinstance(ids, list):
        raise UserError("projects.favorites_list")
    want = []
    for x in ids:
        try:
            want.append(int(x))
        except (TypeError, ValueError):
            raise UserError("projects.not_a_set_id", x=x) from None
    known_ = {row[0] for row in store.db.execute("SELECT id FROM exhibit_set")}
    clean = list(dict.fromkeys(i for i in want if i in known_))[:50]
    old = get_set_favorites(store)
    with store.batch(actor):
        store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (FAV_SETS_KEY, json.dumps(clean)))
        if clean != old:
            store.log("portal", "set_favorites", "update", {"set_favorites": {"old": old, "new": clean}})
    return {"set_favorites": clean}


def created(store: Store) -> dict[str, str]:
    """{project: creation date}: its first slide (content date), else its first slide set (projects without slides)."""
    out = dict(store.db.execute("SELECT project, min(created_at) FROM exhibit_set GROUP BY project").fetchall())
    out.update({p: c for p, c in store.db.execute("SELECT project, min(created_at) FROM exhibit GROUP BY project") if c})
    return out
