"""Local team store (Fundus 0.3.5): pure SQLite helpers over the team tables.

Times are ISO UTC strings (datetime.now(timezone.utc).isoformat(timespec="seconds")); rows are dicts.
No network, no crypto, no Firebase: the cloud sync comes later (WP-C).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from fundus.i18n import UserError
from fundus.store import Store

NOW_FMT = "seconds"

ITEM_KINDS = ("slide", "deck", "set", "folder", "media")
ITEM_STATES = ("clean", "checked_out", "draft", "conflict", "new", "deleted")
EVENT_KINDS = ("checkin", "lock", "release", "delete", "member", "sync", "conflict", "invite")
TEAM_SET_FIELDS = ("project", "epoch", "state", "role", "synced_at")
ITEM_FIELDS = ("version", "head_sha", "head_author", "lock_uid", "lock_email", "lock_since",
               "lock_expires", "local_state", "last_local_change", "new_from", "synced_at")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec=NOW_FMT)


def _rows(rows) -> list[dict]:
    return [dict(r) for r in rows]


def _check_fields(fields: dict, allowed: tuple[str, ...], where: str) -> None:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise UserError("team_db.unknown_fields", where=where, fields=', '.join(sorted(unknown)),
                        allowed=', '.join(allowed))


def _check_kind(kind, allowed, what):
    if kind not in allowed:
        raise UserError("team_db.invalid_value", what=what, kind=repr(kind), allowed=', '.join(allowed))


def add_team(store: Store, team_id: str, project: str, owner_uid: str, *, role: str,
             state: str = "active", epoch: int = 1,
             invited_by: str | None = None, inviter_fingerprint: str | None = None) -> dict:
    store.db.execute(
        "INSERT INTO team(id, project, owner_uid, epoch, state, role, invited_by, inviter_fingerprint, created, synced_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
        (team_id, project, owner_uid, epoch, state, role, invited_by, inviter_fingerprint, now()))
    store.db.commit()
    return get_team(store, team_id)


def get_team(store: Store, team_id: str) -> dict | None:
    row = store.db.execute("SELECT * FROM team WHERE id = ?", (team_id,)).fetchone()
    return dict(row) if row else None


def team_for_project(store: Store, project: str) -> dict | None:
    row = store.db.execute("SELECT * FROM team WHERE project = ? AND state = 'active'",
                           (project,)).fetchone()
    return dict(row) if row else None


def list_teams(store: Store, state: str | None = None) -> list[dict]:
    sql = "SELECT * FROM team"
    args: list = []
    if state is not None:
        sql += " WHERE state = ?"
        args.append(state)
    sql += " ORDER BY created DESC, id DESC"
    return _rows(store.db.execute(sql, args).fetchall())


def set_team(store: Store, team_id: str, **fields) -> None:
    _check_fields(fields, TEAM_SET_FIELDS, "set_team")
    if not fields:
        return
    set_sql = ", ".join(f"{k} = ?" for k in fields)
    store.db.execute(f"UPDATE team SET {set_sql} WHERE id = ?", (*fields.values(), team_id))
    store.db.commit()


def upsert_member(store: Store, team_id: str, uid: str, email: str, *, fingerprint: str | None = None,
                  role: str = "member", state: str = "active") -> None:
    row = store.db.execute("SELECT * FROM team_member WHERE team = ? AND uid = ?",
                           (team_id, uid)).fetchone()
    if row:
        if fingerprint is not None:
            store.db.execute("UPDATE team_member SET email = ?, fingerprint = ?, role = ?, state = ? "
                             "WHERE team = ? AND uid = ?",
                             (email, fingerprint, role, state, team_id, uid))
        else:
            store.db.execute("UPDATE team_member SET email = ?, role = ?, state = ? "
                             "WHERE team = ? AND uid = ?",
                             (email, role, state, team_id, uid))
    else:
        store.db.execute("INSERT INTO team_member(team, uid, email, fingerprint, role, state, joined) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (team_id, uid, email, fingerprint, role, state, now()))
    store.db.commit()


def members(store: Store, team_id: str, include_removed: bool = False) -> list[dict]:
    sql = "SELECT * FROM team_member WHERE team = ?"
    if not include_removed:
        sql += " AND state != 'removed'"
    sql += " ORDER BY CASE role WHEN 'owner' THEN 0 ELSE 1 END, email ASC"
    return _rows(store.db.execute(sql, (team_id,)).fetchall())


def upsert_item(store: Store, team_id: str, gid: str, kind: str, **fields) -> dict:
    _check_kind(kind, ITEM_KINDS, "Eintrags-Kind")
    _check_fields(fields, ITEM_FIELDS, "upsert_item")
    if "local_state" in fields:
        _check_kind(fields["local_state"], ITEM_STATES, "local_state")
    row = store.db.execute("SELECT * FROM team_item WHERE team = ? AND gid = ?",
                           (team_id, gid)).fetchone()
    if row:
        cols = ["kind"] + list(fields)
        set_sql = ", ".join(f"{k} = ?" for k in cols)
        store.db.execute(f"UPDATE team_item SET {set_sql} WHERE team = ? AND gid = ?",
                         (kind, *fields.values(), team_id, gid))
    else:
        cols = ["team", "gid", "kind"] + list(fields)
        placeholders = ", ".join("?" for _ in cols)
        store.db.execute(f"INSERT INTO team_item({', '.join(cols)}) VALUES ({placeholders})",
                         (team_id, gid, kind, *fields.values()))
    store.db.commit()
    return get_item(store, team_id, gid)


def get_item(store: Store, team_id: str, gid: str) -> dict | None:
    row = store.db.execute("SELECT * FROM team_item WHERE team = ? AND gid = ?",
                           (team_id, gid)).fetchone()
    return dict(row) if row else None


def items(store: Store, team_id: str, *, kind: str | None = None, local_state: str | None = None,
          locked: bool | None = None) -> list[dict]:
    if kind is not None:
        _check_kind(kind, ITEM_KINDS, "Eintrags-Kind")
    if local_state is not None:
        _check_kind(local_state, ITEM_STATES, "local_state")
    sql = "SELECT * FROM team_item WHERE team = ?"
    args: list = [team_id]
    if kind is not None:
        sql += " AND kind = ?"
        args.append(kind)
    if local_state is not None:
        sql += " AND local_state = ?"
        args.append(local_state)
    if locked is True:
        sql += " AND lock_uid IS NOT NULL"
    elif locked is False:
        sql += " AND lock_uid IS NULL"
    sql += " ORDER BY gid ASC"
    return _rows(store.db.execute(sql, args).fetchall())


def item_for_gid(store: Store, gid: str) -> dict | None:
    row = store.db.execute(
        "SELECT i.* FROM team_item i JOIN team t ON t.id = i.team "
        "WHERE i.gid = ? AND t.state = 'active' LIMIT 1",
        (gid,)).fetchone()
    return dict(row) if row else None


def set_lock(store: Store, team_id: str, gid: str, uid: str, email: str, since: str, expires: str) -> None:
    store.db.execute("UPDATE team_item SET lock_uid = ?, lock_email = ?, lock_since = ?, lock_expires = ? "
                     "WHERE team = ? AND gid = ?",
                     (uid, email, since, expires, team_id, gid))
    store.db.commit()


def clear_lock(store: Store, team_id: str, gid: str) -> None:
    store.db.execute("UPDATE team_item SET lock_uid = NULL, lock_email = NULL, lock_since = NULL, lock_expires = NULL "
                     "WHERE team = ? AND gid = ?",
                     (team_id, gid))
    store.db.commit()


def log_event(store: Store, team_id: str, kind: str, *, gid: str | None = None, uid: str | None = None,
              email: str | None = None, actor: str | None = None, detail: dict | None = None) -> int:
    _check_kind(kind, EVENT_KINDS, "Ereignis-Kind")
    cur = store.db.execute(
        "INSERT INTO team_event(team, kind, gid, uid, email, actor, detail, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (team_id, kind, gid, uid, email, actor, json.dumps(detail) if detail is not None else None, now()))
    store.db.commit()
    return cur.lastrowid


def events(store: Store, team_id: str | None = None, since: str | None = None,
           limit: int = 100) -> list[dict]:
    sql = "SELECT * FROM team_event WHERE 1=1"
    args: list = []
    if team_id is not None:
        sql += " AND team = ?"
        args.append(team_id)
    if since is not None:
        sql += " AND at >= ?"
        args.append(since)
    sql += " ORDER BY at DESC, id DESC LIMIT ?"
    args.append(limit)
    out = []
    for row in store.db.execute(sql, args).fetchall():
        d = dict(row)
        d["detail"] = json.loads(d["detail"]) if d["detail"] else None
        out.append(d)
    return out


def lock_summary(store: Store, team_id: str, my_uid: str) -> dict:
    rows = store.db.execute(
        "SELECT lock_uid, lock_email, lock_expires FROM team_item WHERE team = ? AND lock_uid IS NOT NULL",
        (team_id,)).fetchall()
    cur = now()
    by: dict[str, int] = {}
    for r in rows:
        by[r["lock_email"]] = by.get(r["lock_email"], 0) + 1
    return {"locked": len(rows),
            "mine": sum(1 for r in rows if r["lock_uid"] == my_uid),
            "expired": sum(1 for r in rows if r["lock_expires"] and r["lock_expires"] < cur),
            "by": by}
