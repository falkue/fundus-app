"""Who may set 'verified' (0.3).

Rule (Falk): Claude sessions never set sources or data points to 'verified' – independent checks do (people and Gemini in
reviews, fundus/reviews.py record_check) or Falk himself on the command line (`fundus verify KIND ID --note …`). The MCP
write paths (fundus_add, fundus_update) store such requests as 'unverified' and keep the session's note.

Before 0.3 sessions could: 387 of 540 verifications between 4 Nov and 2 Dec 2026 came from actor 'mcp'. Those rows stay as
they are; `session_verified` lists them (`fundus verified --by-session`) so Falk can decide what to do with them.
"""
from __future__ import annotations

from fundus import query as q
from fundus.i18n import UserError, UserLookupError, UserPermissionError
from fundus.store import ITEM_KINDS, Store

SESSION_ACTOR_SQL = "(c.actor = 'mcp' OR c.actor LIKE 'mcp:%')"
STATUS_KINDS = ITEM_KINDS          # the item tables with a status column


def is_session_actor(actor: str | None) -> bool:
    return bool(actor) and (actor == "mcp" or actor.startswith("mcp:"))


def set_verified(store: Store, kind: str, item_id, note: str, actor: str = "cli") -> dict:
    """Mark one item verified – only for the CLI (Falk) and independent checks; never call this from an MCP tool."""
    if is_session_actor(actor):
        raise UserPermissionError("verify.sessions_never_verify")
    if kind not in STATUS_KINDS:
        raise UserError("verify.bad_kind", items=', '.join(STATUS_KINDS))
    note = (note or "").strip()
    if not note:
        raise UserError("verify.note_required")
    row = store.db.execute(f"SELECT id, status, notes FROM {kind} WHERE id = ?", (int(item_id),)).fetchone()
    if row is None:
        raise UserLookupError("verify.not_found", kind=kind, item_id=item_id)
    notes = (f"{row['notes']} | " if row["notes"] else "") + f"Verified: {note}"
    with store.batch(actor):
        diff = store.update(kind, row["id"], {"status": "verified", "notes": notes})
        store.log(kind, row["id"], "verify", {"note": note})
    return {"kind": kind, "id": row["id"], "status": "verified", "was": row["status"], "changed": sorted(diff)}


def session_verified(store: Store, since: str | None = None, still_verified: bool = True, limit: int = 500) -> dict:
    """Items whose verification was written by a Claude session (changelog action 'verify' or an update to status
    'verified' with actor 'mcp' / 'mcp:<session>'), newest first. still_verified: only items that are verified now."""
    since_sql, args = ("AND c.ts >= ?", [since]) if since else ("", [])
    rows = store.db.execute(
        f"SELECT c.item_kind, c.item_id, max(c.ts) AS ts, c.actor, c.detail FROM changelog c "
        f"WHERE {SESSION_ACTOR_SQL} AND c.item_kind IN ({','.join('?' * len(STATUS_KINDS))}) "
        f"AND (c.action = 'verify' OR (c.action = 'update' AND c.detail LIKE '%\"new\": \"verified\"%')) {since_sql} "
        f"GROUP BY c.item_kind, c.item_id ORDER BY ts DESC", [*STATUS_KINDS, *args]).fetchall()
    items, by_actor, by_kind, only = [], {}, {}, 0
    for r in rows:
        cur = store.db.execute(f"SELECT * FROM {r['item_kind']} WHERE id = ?", (int(r["item_id"]),)).fetchone()
        if cur is None or (still_verified and cur["status"] != "verified"):
            continue
        # an independent check (people/Gemini) or the CLI confirmed it as well: not only a session's word
        indep = store.db.execute(
            "SELECT actor FROM changelog c WHERE item_kind = ? AND item_id = ? AND action = 'verify' "
            f"AND NOT {SESSION_ACTOR_SQL} LIMIT 1", (r["item_kind"], r["item_id"])).fetchone()
        by_actor[r["actor"]] = by_actor.get(r["actor"], 0) + 1
        by_kind[r["item_kind"]] = by_kind.get(r["item_kind"], 0) + 1
        only += 0 if indep else 1
        if len(items) < limit:
            lab = q._label(store, r["item_kind"], cur)
            items.append({"ref": f"{r['item_kind']}:{r['item_id']}", "label": lab.get("label") or lab.get("title"),
                          "status": cur["status"], "verified_at": r["ts"], "by": r["actor"],
                          "also_independent": indep[0] if indep else None})
    total = sum(by_kind.values())
    return {"total": total, "only_session": only,
            "by_actor": by_actor, "by_kind": by_kind, "items": items,
            "note": "unchanged – Falk decides (e.g. reset to unverified, or let a review check them)"}
