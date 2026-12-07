"""Data in projects (5 Nov 2026): datasets – tables, interview transcripts and other documents, texts with versions –
assigned to portal projects (the slide projects: exhibit.project / exhibit_set.project slugs).

A dataset can belong to several projects and a project can hold several datasets (table project_dataset). In the portal
the data shows under the project in the sidebar, always below its slide sets, and in a "Daten" section of the project
page. Assigning:
- never changes a dataset (not its visibility, not dataset.project – that stays a topic bucket);
- is allowed for a project without slides: the project then appears in the portal too (exhibits.gallery);
- makes an internal dataset visible to sessions that pass project=<that project> (datasets._visible), in the same
  spirit as dataset.project.
`folder` is reserved for folders of data inside a project (later); it is stored and returned, the portal ignores it.

Trash: trashing a project leaves its assignments untouched (datasets are never deleted with slides). While the project
is in the trash and has no slide sets, the portal does not list it; restoring brings it back with its data. Purging a
trashed project drops its assignments (the links only, never the datasets) unless the project has slide sets again.
Merging a project into another (trash.move_project) moves its assignments along.
"""
from __future__ import annotations

import json
from datetime import datetime

from fundus.i18n import UserError, UserLookupError
from fundus.store import Store, slug as _slug

TRASH = "_trash"


def _project(project) -> str:
    p = _slug(str(project or ""))
    if not p or p in (TRASH, "trash"):
        raise UserError("project_data.project_needed")
    return p


def _folder(folder) -> str | None:
    f = " ".join(str(folder).split()) if folder not in (None, "") else ""
    if len(f) > 120:
        raise UserError("project_data.folder_too_long")
    return f or None


def icon_of(act_type, tables: int, holding: str | None = None) -> str:
    """Portal icon hint: 'text' (a text with versions), 'table' (tabular data, also references) or 'document'
    (documents only – e.g. interview transcripts)."""
    if act_type:
        return "text"
    if tables or (holding or "stored") == "reference":
        return "table"
    return "document"


def assign(store: Store, dataset_ref, project, folder=None, position: int | None = None, actor: str = "cli") -> dict:
    """Assign a dataset to a project (again: updates folder/position). Returns {dataset, project, folder, position, changed}."""
    from fundus import datasets as ds
    d = ds._row(store, dataset_ref)
    if d["removed_at"]:
        raise UserError("project_data.dataset_deleted", id=d['id'])
    p, f = _project(project), _folder(folder)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with store.batch(actor):
        cur = store.db.execute("SELECT * FROM project_dataset WHERE project = ? AND dataset_id = ?", (p, d["id"])).fetchone()
        if cur is not None:
            upd = {}
            if folder is not None and f != cur["folder"]:
                upd["folder"] = f
            if position is not None and int(position) != cur["position"]:
                upd["position"] = int(position)
            if upd:
                store.db.execute(f"UPDATE project_dataset SET {', '.join(f'{k} = ?' for k in upd)} WHERE project = ? AND dataset_id = ?",
                                 (*upd.values(), p, d["id"]))
                store.log("dataset", d["id"], "assign", {"project": p, **upd})
            row = store.db.execute("SELECT * FROM project_dataset WHERE project = ? AND dataset_id = ?", (p, d["id"])).fetchone()
            return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "project": p, "folder": row["folder"],
                    "position": row["position"], "changed": bool(upd)}
        if position is None:
            position = (store.db.execute("SELECT max(position) FROM project_dataset WHERE project = ?", (p,)).fetchone()[0] or 0) + 1
        store.db.execute("INSERT INTO project_dataset(project, dataset_id, folder, position, added_at, added_by) VALUES (?,?,?,?,?,?)",
                         (p, d["id"], f, int(position), now, actor))
        store.log("dataset", d["id"], "assign", {"project": p, "folder": f})
    return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "project": p, "folder": f, "position": int(position), "changed": True}


def assign_many(store: Store, dataset_ref, projects, folder=None, actor: str = "cli") -> list[dict]:
    """assign() for one slug or a list of slugs (fundus_dataset_add(assign_project=…))."""
    ps = projects if isinstance(projects, (list, tuple)) else [projects]
    return [assign(store, dataset_ref, p, folder=folder, actor=actor) for p in ps if str(p or "").strip()]


def unassign(store: Store, dataset_ref, project, actor: str = "cli") -> dict:
    """Take a dataset out of a project (the dataset itself stays)."""
    from fundus import datasets as ds
    d = ds._row(store, dataset_ref)
    p = _project(project)
    with store.batch(actor):
        n = store.db.execute("DELETE FROM project_dataset WHERE project = ? AND dataset_id = ?", (p, d["id"])).rowcount
        if not n:
            raise UserLookupError("project_data.not_assigned", id=d['id'], project=p)
        store.log("dataset", d["id"], "unassign", {"project": p})
    return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "project": p, "unassigned": True}


def dataset_projects(store: Store, dataset_id: int, details: bool = False) -> list[dict]:
    """The projects a dataset is assigned to: [{project, title, folder}] (+ position, added_at with details)."""
    from fundus.projects import titles
    names = titles(store)
    out = []
    for r in store.db.execute("SELECT * FROM project_dataset WHERE dataset_id = ? ORDER BY project", (int(dataset_id),)):
        x = {"project": r["project"], "title": names.get(r["project"]), "folder": r["folder"]}
        if details:
            x.update(position=r["position"], added_at=r["added_at"], added_by=r["added_by"])
        out.append({k: v for k, v in x.items() if v not in (None, "")})
    return out


def projects_map(store: Store) -> dict[int, list[dict]]:
    """{dataset_id: [{project, title, folder}]} for every assignment (catalog in bulk)."""
    from fundus.projects import titles
    names = titles(store)
    out: dict[int, list[dict]] = {}
    for r in store.db.execute("SELECT project, dataset_id, folder FROM project_dataset ORDER BY project"):
        out.setdefault(r["dataset_id"], []).append({k: v for k, v in {"project": r["project"], "title": names.get(r["project"]),
                                                                       "folder": r["folder"]}.items() if v not in (None, "")})
    return out


_SIDEBAR_SQL = (
    "SELECT pd.project, pd.folder, pd.position, d.id, d.slug, d.title, d.kind, d.act_type, d.visibility, d.holding, "
    "(SELECT count(*) FROM dataset_file f WHERE f.dataset_id = d.id AND f.version = d.current_version AND f.role = 'table') AS tables, "
    "(SELECT count(*) FROM dataset_file f WHERE f.dataset_id = d.id AND f.version = d.current_version AND f.role = 'document') AS documents "
    "FROM project_dataset pd JOIN dataset d ON d.id = pd.dataset_id WHERE d.removed_at IS NULL")


def _sidebar_item(r) -> dict:
    out = {"id": r["id"], "ref": f"dataset:{r['id']}", "slug": r["slug"], "title": r["title"],
           "kind": "text" if r["act_type"] else r["kind"] if r["kind"] != "data" else None,
           "icon": icon_of(r["act_type"], r["tables"], r["holding"]), "folder": r["folder"], "position": r["position"],
           "visibility": r["visibility"] if r["visibility"] == "internal" else None}
    return {k: v for k, v in out.items() if v not in (None, "")}


def _order(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda x: (x.get("position") is None, x.get("position") or 0, (x.get("title") or "").casefold()))


def sidebar(store: Store) -> dict[str, list[dict]]:
    """{project: [{id, ref, slug, title, kind, icon, folder, position, visibility}]} – the data of every project for the
    portal's sidebar (deleted datasets left out), ordered by position, then title."""
    out: dict[str, list[dict]] = {}
    for r in store.db.execute(_SIDEBAR_SQL):
        out.setdefault(r["project"], []).append(_sidebar_item(r))
    return {p: _order(v) for p, v in out.items()}


def project_datasets(store: Store, project, include_internal: bool = True) -> list[dict]:
    """The datasets of a project as briefs (datasets._brief: kind, text fields, rows, bytes, visibility, status,
    updated_at …) plus icon, documents (number of document files), folder and position; ordered by position, then title.
    Deleted datasets are left out. include_internal=False drops internal ones – but a dataset assigned to this project
    counts as visible to it, so this only matters for callers that pass another visibility rule."""
    from fundus import datasets as ds
    p = _slug(str(project or ""))
    out = []
    for r in store.db.execute(_SIDEBAR_SQL + " AND pd.project = ?", (p,)):
        d = ds._row(store, r["id"])
        b = ds._brief(store, d)
        b.update({"icon": icon_of(r["act_type"], r["tables"], r["holding"]), "documents_n": r["documents"],
                  **({"folder": r["folder"]} if r["folder"] else {}), "position": r["position"]})
        out.append(b)
    return _order(out)


def is_assigned(store: Store, dataset_id: int, project) -> bool:
    p = _slug(str(project or ""))
    return bool(p) and store.db.execute("SELECT 1 FROM project_dataset WHERE project = ? AND dataset_id = ?",
                                        (p, int(dataset_id))).fetchone() is not None


def trashed_projects(store: Store) -> set[str]:
    """Projects that are in the trash right now (an open trash entry of kind 'project')."""
    return {r[0] for r in store.db.execute("SELECT ref FROM trash WHERE kind = 'project' AND state = 'trashed'")}


def data_only_projects(store: Store) -> list[str]:
    """Projects that have assigned data but no slide sets and no slides (and are not in the trash)."""
    gone = trashed_projects(store)
    rows = store.db.execute("SELECT DISTINCT pd.project FROM project_dataset pd JOIN dataset d ON d.id = pd.dataset_id "
                            "WHERE d.removed_at IS NULL AND pd.project NOT IN (SELECT project FROM exhibit_set) "
                            "AND pd.project NOT IN (SELECT project FROM exhibit) ORDER BY pd.project").fetchall()
    return [r[0] for r in rows if r[0] not in gone and r[0] != TRASH]


def move_project(store: Store, project: str, to: str) -> int:
    """Merge: the assignments of `project` move to `to` (one already in `to` stays as it is). Inside a batch."""
    store.db.execute("UPDATE OR IGNORE project_dataset SET project = ? WHERE project = ?", (to, project))
    return store.db.execute("DELETE FROM project_dataset WHERE project = ?", (project,)).rowcount


def drop_purged_project(store: Store, project: str) -> int:
    """After a trashed project is purged: drop its assignments unless the project has slide sets again. Inside a batch."""
    if store.db.execute("SELECT 1 FROM exhibit_set WHERE project = ?", (project,)).fetchone():
        return 0
    ids = [r[0] for r in store.db.execute("SELECT dataset_id FROM project_dataset WHERE project = ?", (project,))]
    store.db.execute("DELETE FROM project_dataset WHERE project = ?", (project,))
    for did in ids:
        store.log("dataset", did, "unassign", {"project": project, "because": "project purged from the trash"})
    return len(ids)


def json_projects(v) -> list[str]:
    """assign_project as given by tools/CLI: 'slug', ['a', 'b'], 'a,b' or a JSON list."""
    if v in (None, "", []):
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    s = str(v).strip()
    if s.startswith("["):
        try:
            return [str(x).strip() for x in json.loads(s) if str(x).strip()]
        except ValueError:
            pass
    return [x.strip() for x in s.split(",") if x.strip()]
