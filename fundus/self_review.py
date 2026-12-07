"""Self-review (0.3.6): Falk reviews a slide set himself, one verdict per position.

A self-review is a review with mode='self': no people, no links, no Gemini, no expiry – it never freezes anything
(locks.review_locks asks for links). The verdicts live in review_self_progress (per position: ok | fix | cut, trash_id
for cut). 'ok' changes nothing; 'fix' leaves a marker (needs_owner_input in the inbox when it has no note); 'cut'
sends the slide to the trash immediately and records an answered feedback point ('gestrichen'). undo() restores the
slide and deletes the point and the verdict. Falk's verdicts never raise a verification stage.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fundus import exhibits as ex
from fundus import reviews as rv
from fundus import trash as tr
from fundus.i18n import UserError
from fundus.store import Store

SELF_ACTOR = "Falk (Selbst-Review)"
VERDICTS = ("ok", "fix", "cut")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _self(row) -> None:
    if row["mode"] != "self":
        raise UserError("self_review.self_only")


# ------------------------------------------------------------------ start / state
def start(store: Store, project: str, set_ref=None, deck=None, slides=None) -> dict:
    """The open self-review of the same scope (set | deck | slides) – created if there is none."""
    if not slides and not set_ref and not deck:
        raise UserError("self_review.scope_missing")
    project = ex._slug(project)
    scope, set_id, seq_id, ids = rv._slides_for(store, project, slides, set_ref, deck)
    for row in store.db.execute("SELECT * FROM review WHERE project = ? AND mode = 'self' AND status = 'open' ORDER BY id DESC",
                                (project,)).fetchall():
        if (row["scope"], row["set_id"], row["sequence_id"]) != (scope, set_id, seq_id):
            continue
        if scope != "selection":
            # a set or deck is the same scope even when its slides changed since (a slide cut in this review now
            # lies in the trash, new slides came in): the portal offers „fortsetzen“ for it, so start agrees
            return rv.get(store, row["id"])
        # marked slides: the same slides, not counting those this review has sent to the trash
        r_ids = tuple(r[0] for r in store.db.execute(
            "SELECT rs.exhibit_id FROM review_slide rs JOIN exhibit e ON e.id = rs.exhibit_id "
            "WHERE rs.review_id = ? AND e.project != '_trash' ORDER BY rs.position", (row["id"],)).fetchall())
        if set(ids) - set(_trashed(store, row["id"])) == set(r_ids):
            return rv.get(store, row["id"])
    return rv.create(store, project, slides=slides, set_ref=set_ref, deck=deck, mode="self")


def _trashed(store: Store, rid) -> list[int]:
    return [r[0] for r in store.db.execute(
        "SELECT rs.exhibit_id FROM review_slide rs JOIN exhibit e ON e.id = rs.exhibit_id "
        "WHERE rs.review_id = ? AND e.project = '_trash'", (rid,)).fetchall()]


def state(store: Store, rid) -> dict:
    row = rv._review_row(store, rid)
    _self(row)
    rows = store.db.execute("SELECT position, verdict, done_at FROM review_self_progress WHERE review_id = ? ORDER BY position",
                           (row["id"],)).fetchall()
    verdicts = {r["position"]: r["verdict"] for r in rows}
    notes = store.db.execute("SELECT count(*) FROM feedback WHERE review_id = ? AND source = 'owner' "
                             "AND coalesce(target_kind, '') != 'trash' AND status != 'withdrawn'", (row["id"],)).fetchone()[0]
    return {"pos": row["self_pos"], "verdicts": verdicts,
            "counts": {v: sum(1 for r in rows if r["verdict"] == v) for v in VERDICTS},
            "done": len(rows), "notes": notes,
            "last_at": max((r["done_at"] for r in rows if r["done_at"]), default=None)}


def set_pos(store: Store, rid, pos, actor: str = SELF_ACTOR) -> dict:
    row = rv._review_row(store, rid)
    _self(row)
    pos = int(pos)
    with store.batch(actor):
        store.db.execute("UPDATE review SET self_pos = ? WHERE id = ?", (pos, row["id"]))
        store.log("review", row["id"], "self_pos", {"position": pos})
    return state(store, row["id"])


def _slide_of(store: Store, rid, position):
    row = rv._review_row(store, rid)
    _self(row)
    pos = int(position)
    s = store.db.execute("SELECT position, exhibit_id, version FROM review_slide WHERE review_id = ? AND position = ?",
                         (row["id"], pos)).fetchone()
    if s is None:
        raise UserError("self_review.no_position", id=row['id'], pos=pos)
    return row, s


# ------------------------------------------------------------------ verdicts
def _cut_point(store: Store, review_id: int, exhibit_id: int, version: int, trash_id: int) -> int:
    now = _now()
    text = f"gestrichen: Papierkorb T-{trash_id}"
    cur = store.db.execute(
        "INSERT INTO feedback(review_id, exhibit_id, version, scope, source, reviewer_id, kind, target_kind, target_id, "
        "verdict, severity, weight, text, note, shape, external_id, status, resolution, resolved_by, resolved_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (review_id, exhibit_id, version, "slide", "owner", None, "comment", "trash", str(trash_id),
         None, None, None, text, None, None, None, "answered", text, SELF_ACTOR, now))
    return cur.lastrowid


def verdict(store: Store, rid, position, verdict: str, actor: str = SELF_ACTOR) -> dict:
    """Set one position's verdict. 'ok': nothing happens. 'fix': the marker only (a note is added separately).
    'cut': the slide goes to the trash immediately; an answered feedback point records the cut."""
    if verdict not in VERDICTS:
        raise UserError("self_review.bad_verdict", items=', '.join(VERDICTS))
    row, s = _slide_of(store, rid, position)
    trash_id = None
    feedback_id = None
    with store.batch(actor):
        if verdict == "cut":
            out = tr.trash_slides(store, [s["exhibit_id"]], actor=actor)
            trash_id = out["trashed"][0]["trash_id"]
            feedback_id = _cut_point(store, row["id"], s["exhibit_id"], s["version"], trash_id)
        store.db.execute(
            "INSERT INTO review_self_progress(review_id, position, exhibit_id, version, verdict, trash_id, done_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(review_id, position) DO UPDATE SET exhibit_id=excluded.exhibit_id, version=excluded.version, "
            "verdict=excluded.verdict, trash_id=excluded.trash_id, done_at=excluded.done_at",
            (row["id"], s["position"], s["exhibit_id"], s["version"], verdict, trash_id, _now()))
        store.log("review", row["id"], "self_verdict",
                  {"position": s["position"], "verdict": verdict,
                   **({"trash_id": trash_id} if trash_id else {})})
    res = {"review": row["id"], "position": s["position"], "verdict": verdict, **state(store, row["id"])}
    if feedback_id:
        res["feedback_id"] = feedback_id
        res["trash_id"] = trash_id
    return res


def undo(store: Store, rid, position, actor: str = SELF_ACTOR) -> dict:
    """Undo one verdict: at 'cut', restore the slide first; then delete the point and the verdict."""
    row, s = _slide_of(store, rid, position)
    with store.batch(actor):
        prog = store.db.execute("SELECT * FROM review_self_progress WHERE review_id = ? AND position = ?",
                                (row["id"], s["position"])).fetchone()
        if prog is None:
            raise UserError("self_review.no_verdict", id=row['id'], position=s['position'])
        if prog["verdict"] == "cut":
            if prog["trash_id"]:
                tr.restore(store, prog["trash_id"], actor=actor)
            for (fid,) in store.db.execute(
                    "SELECT id FROM feedback WHERE review_id = ? AND exhibit_id = ? AND target_kind = 'trash'",
                    (row["id"], s["exhibit_id"])).fetchall():
                store.db.execute("DELETE FROM feedback WHERE id = ?", (fid,))
        store.db.execute("DELETE FROM review_self_progress WHERE review_id = ? AND position = ?",
                         (row["id"], s["position"]))
        store.log("review", row["id"], "self_undo", {"position": s["position"], "verdict": prog["verdict"]})
    return {"review": row["id"], "position": s["position"], **state(store, row["id"])}


# ------------------------------------------------------------------ overview
def _overview_status(points, cut, needs_owner_input=False) -> str:
    if cut:
        return "gestrichen"
    if needs_owner_input:
        return "wartet auf dich"
    open_pts = [p for p in points if p["status"] in ("open", "in_progress", "decision")]
    if any(p["status"] == "in_progress" for p in points):
        return "in Arbeit"
    if points and all(p["status"] == "incorporated" for p in points):
        versions = [p["resolved_version"] for p in points if p["resolved_version"]]
        return f"eingearbeitet v{max(versions)}" if versions else "eingearbeitet"
    if points and not open_pts:
        return "erledigt"
    if open_pts:
        return "offen"
    return ""


def overview(store: Store, rid) -> dict:
    """The overview for the finish view: counts, one row per slide (verdict, note count, first note, session status),
    the set notes on top."""
    row = rv._review_row(store, rid)
    _self(row)
    slides = store.db.execute("SELECT rs.position, rs.exhibit_id, rs.version FROM review_slide rs "
                              "WHERE rs.review_id = ? ORDER BY rs.position", (row["id"],)).fetchall()
    progress = {r["position"]: r for r in store.db.execute(
        "SELECT * FROM review_self_progress WHERE review_id = ?", (row["id"],)).fetchall()}
    points_by_slide: dict[int, list] = {}
    # the 'gestrichen' point of a cut is a record, not a note; withdrawn notes are gone
    for p in store.db.execute("SELECT * FROM feedback WHERE review_id = ? AND scope = 'slide' AND status != 'withdrawn' "
                              "AND coalesce(target_kind, '') != 'trash' ORDER BY id", (row["id"],)).fetchall():
        points_by_slide.setdefault(p["exhibit_id"], []).append(p)
    set_rows = store.db.execute("SELECT * FROM feedback WHERE review_id = ? AND scope = 'set' AND status != 'withdrawn' "
                                "ORDER BY id", (row["id"],)).fetchall()
    names = rv._names(store)
    set_notes = [rv._fb_dict(store, r, names) for r in set_rows]
    counts = {"folien": len(slides), "ok": 0, "fix": 0, "cut": 0, "not_reviewed": 0,
              "fix_without_note": 0, "notes": 0, "set_notes": len(set_notes)}
    rows = []
    for s in slides:
        eid, position = s["exhibit_id"], s["position"]
        prog = progress.get(position)
        verdict = prog["verdict"] if prog else None
        points = points_by_slide.get(eid) or []
        counts["notes"] += len(points)
        if verdict is None:
            counts["not_reviewed"] += 1
        elif verdict == "ok":
            counts["ok"] += 1
        elif verdict == "fix":
            counts["fix"] += 1
            if not points:
                counts["fix_without_note"] += 1
        elif verdict == "cut":
            counts["cut"] += 1
        head = rv._slide_head(store, eid, position)
        cut = verdict == "cut"
        rows.append({"position": position, "exhibit_id": eid, "ref": head["ref"], "title": head["title"],
                     "kind": head["kind"], "preview": head.get("preview"), "png": head.get("png"),
                     "current_version": head["current_version"], "reviewed_version": s["version"],
                     "verdict": verdict, "notes": len(points),
                     "first_note": points[0]["text"] if points else None,
                     "status": _overview_status(points, cut, verdict == "fix" and not points),
                     "needs_owner_input": verdict == "fix" and not points,
                     "trash_id": int(prog["trash_id"]) if prog and prog["trash_id"] else None,
                     "done_at": prog["done_at"] if prog else None})
    return {"review": row["id"], "title": row["title"], "project": row["project"], "scope": row["scope"],
            "scope_label": rv.scope_label(store, row), "status": row["status"], "created_at": row["created_at"],
            "pos": row["self_pos"], "counts": counts, "rows": rows, "set_notes": set_notes}
