"""Start page "Heute" of the portal (0.3): what waits for Falk, what the agents did, what needs attention.

One read-only call (`today`) behind GET /api/today:
- decisions: feedback points a session handed to Falk (status 'decision'), newest first, with slide head and preview;
- activity: change log of the last `hours` grouped by actor (session, render hook, importer, background job) with
  counts per kind of item, the projects touched and a few slides for thumbnails;
- attention: slides in decks changed since their check, open review points older than STALE_DAYS, series and datasets
  whose new edition is due.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import fundus.log
from fundus import i18n
from fundus import reviews as rv
from fundus.store import Store

log = fundus.log.get(__name__)

STALE_DAYS = 14
BACKGROUND = ("entities", "entities:cluster", "nightly:tidy", "importer:maintenance", "review-sync")
KIND_LABEL = {"exhibit": i18n.lazy("today.kind.exhibit"), "observation": i18n.lazy("today.kind.observation"),
              "fact": i18n.lazy("today.kind.fact"), "quote": i18n.lazy("today.kind.quote"), "study": i18n.lazy("today.kind.study"),
              "practice": i18n.lazy("today.kind.practice"), "forecast": i18n.lazy("today.kind.forecast"),
              "dataset": i18n.lazy("today.kind.dataset"), "hypothesis": i18n.lazy("today.kind.hypothesis"),
              "finding": i18n.lazy("today.kind.finding"), "document": i18n.lazy("today.kind.document"),
              "series": i18n.lazy("today.kind.series"), "exhibit_sequence": i18n.lazy("today.kind.exhibit_sequence"),
              "exhibit_set": i18n.lazy("today.kind.exhibit_set"), "entity": i18n.lazy("today.kind.entity")}


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _actor_label(actor: str | None) -> tuple[str, str]:
    """(label, group): group is 'session' | 'render' | 'import' | 'background' | 'portal'."""
    a = actor or "?"
    if a.startswith("mcp:"):
        return a[4:], "session"
    if a == "mcp":
        return i18n.tr("today.actor.sessions"), "session"
    if a == "exhibits:hook":
        return i18n.tr("today.actor.render_hook"), "render"
    if a.startswith("importer"):
        return a.replace("importer:", "Import: "), "import"
    if a in BACKGROUND or a.startswith("nightly") or a.startswith("entities"):
        return i18n.tr("today.actor.background"), "background"
    if a == "package":
        return "Fundus Cloud", "other"
    if a == "cli":
        return i18n.tr("today.actor.cli"), "other"
    if a in ("gemini", "review-app"):
        return ("Gemini" if a == "gemini" else i18n.tr("today.actor.review_app")), "other"
    if a in ("portal", "Falk (Portal)"):
        return i18n.tr("today.actor.portal"), "portal"
    return a, "session" if a.startswith("SPARK") else "other"


def activity(store: Store, since: str, limit_actors: int = 12) -> list[dict]:
    rows = store.db.execute("SELECT c.actor, c.item_kind, c.action, c.item_id, c.ts, "
                            "CASE WHEN c.item_kind = 'exhibit' THEN (SELECT project FROM exhibit e WHERE e.id = c.item_id) END AS project "
                            "FROM changelog c WHERE c.ts >= ? ORDER BY c.ts", (since,)).fetchall()
    groups: dict[str, dict] = {}
    for r in rows:
        label, group = _actor_label(r["actor"])
        g = groups.setdefault(label, {"actor": label, "group": group, "first": r["ts"], "last": r["ts"], "changes": 0,
                                      "kinds": {}, "projects": {}, "exhibits": []})
        g["last"] = r["ts"]
        g["changes"] += 1
        k = r["item_kind"]
        g["kinds"][k] = g["kinds"].get(k, 0) + 1
        if r["project"]:
            g["projects"][r["project"]] = g["projects"].get(r["project"], 0) + 1
        if k == "exhibit" and r["action"] in ("version", "insert") and len(g["exhibits"]) < 4:
            try:
                eid = int(r["item_id"])
            except (TypeError, ValueError):
                continue
            if eid not in g["exhibits"]:
                g["exhibits"].append(eid)
    out = []
    for g in groups.values():
        g["summary"] = [{"kind": k, "label": str(KIND_LABEL.get(k, k)), "n": n} for k, n in sorted(g["kinds"].items(), key=lambda x: -x[1])]
        g["projects"] = [p for p, _ in sorted(g["projects"].items(), key=lambda x: -x[1])][:4]
        thumbs = []
        for eid in g["exhibits"]:
            try:
                h = rv._slide_head(store, eid)
            except Exception:     # noqa: BLE001 – a deleted slide drops out
                log.debug("slide head unreadable, the slide drops out of today", exc_info=True)
                continue
            thumbs.append({k: h.get(k) for k in ("exhibit", "title", "preview", "png")})
        g["thumbs"] = thumbs
        del g["kinds"], g["exhibits"]
        out.append(g)
    order = {"session": 0, "portal": 1, "render": 2, "import": 3, "other": 4, "background": 5}
    out.sort(key=lambda g: (order.get(g["group"], 9), -g["changes"]))
    return out[:limit_actors]


def decisions(store: Store, limit: int = 30) -> list[dict]:
    res = rv.inbox(store, status="decision", limit=limit)
    out = []
    for s in res["slides"]:
        project = s["ref"].split("/", 1)[0]
        for d in s["items"]:
            out.append({"id": d["id"], "exhibit": s["exhibit"], "ref": s["ref"], "project": project, "title": s.get("title"),
                        "preview": s.get("preview") or s.get("png"), "version": d.get("version"), "current_version": s.get("current_version"),
                        "author": d.get("author"), "text": d.get("text"), "instruction": d.get("instruction"),
                        "resolution": d.get("resolution"), "created_at": d.get("created_at")})
    out.sort(key=lambda d: d.get("created_at") or "", reverse=True)
    return out


def attention(store: Store, today_: date | None = None) -> dict:
    today_ = today_ or date.today()
    cutoff = _utc(datetime.now(timezone.utc) - timedelta(days=STALE_DAYS))
    stale = store.db.execute("SELECT count(*) FROM feedback WHERE status IN ('open','in_progress') AND created_at < ?", (cutoff,)).fetchone()[0]
    in_decks = [r[0] for r in store.db.execute(
        "SELECT DISTINCT i.exhibit_id FROM exhibit_sequence_item i JOIN exhibit e ON e.id = i.exhibit_id "
        "WHERE e.archived_at IS NULL AND e.updated_at >= ?", (_utc(datetime.now(timezone.utc) - timedelta(days=60)),))]
    changed = []
    if in_decks:
        st = rv.slide_status(store, ids=in_decks)
        changed = [eid for eid, s in st.items() if (s or {}).get("stage") == "changed"]
    series_due = 0
    try:
        from fundus import query
        ut = query.update_targets(store, limit=100000)
        series_due = ut.get("total", len(ut.get("items") or ut.get("series") or []))
    except Exception:     # noqa: BLE001 – optional part of the page
        log.debug("update targets unavailable on the today page", exc_info=True)
    datasets_due = 0
    if store.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'dataset'").fetchone():
        datasets_due = store.db.execute("SELECT count(*) FROM dataset WHERE removed_at IS NULL AND next_expected IS NOT NULL "
                                        "AND next_expected < ?", (today_.isoformat(),)).fetchone()[0]
    return {"changed_in_decks": len(changed), "changed_ids": changed[:50], "stale_feedback": stale, "stale_days": STALE_DAYS,
            "series_due": series_due, "datasets_due": datasets_due}


def today(store: Store, hours: int = 24) -> dict:
    hours = max(1, min(int(hours), 24 * 14))
    since_dt = datetime.now(timezone.utc) - timedelta(hours=hours)
    since = _utc(since_dt)
    act = activity(store, since)
    versions = sum(next((x["n"] for x in g["summary"] if x["kind"] == "exhibit"), 0) for g in act)
    projects = {p for g in act if g["group"] != "background" for p in g["projects"]}
    dec = decisions(store)
    return {"since": since, "hours": hours, "decisions": dec, "activity": act, "attention": attention(store),
            "headline": {"versions": versions, "projects": len(projects), "decisions": len(dec),
                         "reviews_running": store.db.execute("SELECT count(*) FROM review WHERE gemini_state IN ('queued','running')").fetchone()[0],
                         "loops_waiting": store.db.execute("SELECT count(*) FROM review_loop WHERE state = 'waiting'").fetchone()[0]}}
