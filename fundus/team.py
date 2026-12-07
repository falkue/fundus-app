"""Shared projects (Fundus 0.3.5, docs/v0.3.5/CONCEPT.md): several people with Fundus Cloud edit one project together.

Every member keeps their own Fundus (local-first). Firebase holds the register of the team (one entry per slide, deck and
set: head version, lock, encrypted metadata) and the encrypted versions; it sees opaque ids, sizes and lock times only.

- create(project, emails): project key for epoch 1, team document, every slide/deck/set as version 1, invitations.
- accept(team): open the project key from the invitation, add oneself to the members, load everything (sync).
- checkout(gid) → lock (atomic: Firestore rules + compare-and-set on updateTime) · heartbeat · checkin (upload the new
  version, raise the head by 1 and free the lock in one write) · release · release_expired (any member, only with
  confirm=True – agents only on a person's explicit instruction).
- sync(): new heads of the others are downloaded, verified (dual signature of the author, register head signature,
  header = register) and applied through the slide-package importer (fundus.package): update → new version of the same
  slide (global id), both changed → variant (copy), never overwritten.
- remove_member: new epoch with a new key for the remaining members; their locks become free.

Slide versions travel as single-slide packages (package.export without the skill), decks and sets as small JSON
documents. Local mirror: fundus.team_db (tables team, team_member, team_item, team_event). Project keys per epoch are kept
in <cloud dir>/teams/<team>.json (0600).
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fundus import cloud, team_crypto as tc, team_db as tdb
from fundus import cloud_crypto as cc
from fundus import pq_crypto as pq
from fundus import i18n
from fundus.i18n import UserError, UserLookupError, UserPermissionError

LOCK_MINUTES = 30            # a lock expires 30 minutes after the last heartbeat (Falk 5.12.2026)
LOCK_MAX_MINUTES = 120       # never more than 2 hours ahead
AUTO_CHECKIN_MINUTES = 10    # a checked-out slide without a new version for 10 minutes is checked in
HEARTBEAT_MINUTES = 5
MAX_VERSION_BYTES = 50 * 1024 * 1024


_applying = contextvars.ContextVar("fundus_team_applying", default=False)


def applying() -> bool:
    """True while sync places versions of others locally – the render/deck/trash hooks must not lock or check in then."""
    return _applying.get()


@contextlib.contextmanager
def _apply_ctx():
    tok = _applying.set(True)
    try:
        yield
    finally:
        _applying.reset(tok)


class TeamError(RuntimeError):
    """A team operation failed in a way the caller should show (German message)."""


class TeamUserError(i18n.CodedError, TeamError):
    """A TeamError with a stable code (0.3.8): the text comes from fundus/locales in the active language."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        TeamError.__init__(self, self.text())


class LockedByTeam(TeamUserError):
    def __init__(self, gid: str, email: str | None, since: str | None, expires: str | None):
        self.gid, self.email, self.since, self.expires = gid, email, since, expires
        if email:
            super().__init__("team.locked_by", email=email, since=_hm(since), expires=_hm(expires))
        else:
            super().__init__("team.locked_by_member", since=_hm(since), expires=_hm(expires))


# ---------------------------------------------------------------- helpers
def _utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _hm(ts) -> str:
    if not ts:
        return "?"
    try:
        d = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d.astimezone().strftime("%H:%M")
    except ValueError:
        return str(ts)


def _parse(ts) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def _expired(lock: dict | None) -> bool:
    exp = _parse((lock or {}).get("expires"))
    return bool(exp and exp < datetime.now(timezone.utc))


def _scoped_gid(team: str, kind: str, name: str) -> str:
    """Stable id of a deck or set inside a team (the slide id is exhibit.global_id)."""
    return kind[0] + hashlib.sha256(f"{team}|{kind}|{name}".encode()).hexdigest()[:31]


def _ctx(store):
    cdir = cloud.cloud_dir(store)
    sess, ident = cloud._require(cdir)
    if not pq.has_pq(ident):
        raise TeamUserError("team.cloud_not_pq")
    return cdir, sess, {**ident, "uid": sess.uid}


def _keys_path(cdir: Path, team: str) -> Path:
    return cdir / "teams" / f"{team}.json"


def _load_keys(cdir: Path, team: str) -> dict[int, bytes]:
    d = cloud._read_json(_keys_path(cdir, team)) or {}
    return {int(k): cc.unb64(v) for k, v in (d.get("epochs") or {}).items()}


def _save_keys(cdir: Path, team: str, keys: dict[int, bytes]) -> None:
    cc.write_private(_keys_path(cdir, team), {"team": team, "epochs": {str(k): cc.b64(v) for k, v in sorted(keys.items())}})


def _actor(store, actor: str | None) -> str:
    return actor or getattr(store, "actor", None) or "fundus"


class _Peers:
    """Public keys of team members by uid (own identity, else directory + local trust, key changes refused)."""

    def __init__(self, cdir, sess, ident, emails: dict[str, str]):
        self.cdir, self.sess, self.ident, self.emails, self.cache = cdir, sess, ident, emails, {}

    def pub(self, uid: str) -> dict:
        if uid == self.ident["uid"]:
            return {k: self.ident[k] for k in ("uid", "box_pk", "sign_pk", "kem_pk", "dsa_pk")}
        if uid in self.cache:
            return self.cache[uid]
        email = self.emails.get(uid)
        if not email:
            raise TeamUserError("team.member_unknown", uid=uid)
        c = self._contact(email)
        if c["uid"] != uid:
            raise TeamUserError("team.account_mismatch", email=email)
        self.cache[uid] = cloud.contact_pub(c)
        if not pq.has_pq(self.cache[uid]):
            raise TeamUserError("team.member_no_pq", email=email)
        return self.cache[uid]

    def _contact(self, email: str) -> dict:
        d = cloud._directory(self.sess, email)
        if not d:
            raise TeamUserError("team.no_account_anymore", email=email)
        c = cloud._trust(self.cdir, email, d)
        if c["key_changed_at"]:
            raise TeamUserError("team.key_changed", email=email, old=c['fingerprint'], new=c['new_fingerprint'])
        return c


# ---------------------------------------------------------------- team document
def _team_doc(sess, team: str) -> tuple[dict, str]:
    d, ut = sess.get_doc(f"cloud_teams/{team}")
    if d is None:
        raise UserLookupError("team.team_gone", team=team)
    return d, ut


def _team_meta(key: bytes, team: str, d: dict) -> dict:
    return tc.decrypt_meta(key, team, "team", d["meta_enc"])


def _open_team(store, team_id: str, need_member: bool = True):
    """(cdir, sess, ident, team doc, updateTime, keys {epoch: key}, meta, peers) with all epoch keys I can open, the
    member list verified against the owner's signature."""
    cdir, sess, ident = _ctx(store)
    d, ut = _team_doc(sess, team_id)
    if need_member and ident["uid"] not in (d.get("members") or []):
        raise UserPermissionError("team.not_member")
    keys = _load_keys(cdir, team_id)
    mine = (d.get("keys") or {}).get(ident["uid"]) or {}
    changed = False
    for ep, sealed in mine.items():
        if int(ep) not in keys:
            keys[int(ep)] = tc.open_project_key(sealed, ident, team_id, int(ep))
            changed = True
    if changed:
        _save_keys(cdir, team_id, keys)
    epoch = int(d.get("epoch") or 1)
    if epoch not in keys:
        raise TeamUserError("team.epoch_key_missing_current")
    meta = _team_meta(keys[epoch], team_id, d)
    owner = d["owner_uid"]
    signed = list(meta.get("signed_members") or [])
    # trusted members: signed by the owner AND still in the member list (who left is out; who joined but is not yet
    # confirmed by the owner's Fundus stays pending – their versions are not accepted until then)
    emails = {u: (meta.get("members") or {}).get(u, {}).get("email") for u in signed if u in (d.get("members") or [])}
    peers = _Peers(cdir, sess, ident, {**{owner: (meta.get("members") or {}).get(owner, {}).get("email")}, **emails})
    tc.verify_members(team_id, epoch, signed, peers.pub(owner), d.get("members_sig") or "")
    if owner not in signed:
        raise TeamUserError("team.members_no_owner")
    return cdir, sess, ident, d, ut, keys, meta, peers


def _member_pub_for_invite(cdir, sess, email: str) -> dict:
    d = cloud._directory(sess, email)
    if not d:
        raise UserLookupError("team.no_account", email=email)
    c = cloud._trust(cdir, email, d)
    if c["key_changed_at"]:
        raise UserPermissionError("team.key_changed_invite", email=email)
    if not c["confirmed_at"]:
        raise UserPermissionError("team.not_confirmed", email=email)
    pub = cloud.contact_pub(c)
    if not pq.has_pq(pub):
        raise UserPermissionError("team.invitee_no_pq", email=email)
    return {**pub, "email": email, "fingerprint": c["fingerprint"]}


def _event(sess, store, team: str, kind: str, gid=None, actor=None, detail=None, ident=None) -> None:
    """Event in the cloud (for the others' "Heute") and in the local mirror. Cloud failures are not fatal."""
    try:
        sess.put(f"cloud_teams/{team}/events/{cc.b64(hashlib.sha256(f'{team}{kind}{gid}{_utc()}{id(detail)}'.encode()).digest())[:20].replace('/', '_').replace('+', '-')}",
                 {"kind": kind if kind in ("checkin", "lock", "release", "delete", "member", "media") else "member",
                  "gid": gid, "uid": sess.uid, "at": _utc()}, must_exist=False)
    except cloud.CloudError:
        pass
    tdb.log_event(store, team, kind if kind in ("checkin", "lock", "release", "delete", "member", "sync", "conflict", "invite")
                  else "sync", gid=gid, uid=sess.uid, email=(ident or {}).get("email"), actor=actor, detail=detail)


# ---------------------------------------------------------------- version payloads
def _slide_rows(store, project: str) -> list:
    from fundus import exhibits as ex
    return store.db.execute("SELECT * FROM exhibit WHERE project = ? AND project != ? AND archived_at IS NULL ORDER BY id",
                            (project, ex.TRASH_PROJECT)).fetchall()


def _content_hash(store, eid: int) -> str | None:
    from fundus import package
    r = store.db.execute("SELECT v.html_sha, v.png_sha FROM exhibit e JOIN exhibit_version v ON v.exhibit_id = e.id "
                         "AND v.n = e.current_version WHERE e.id = ?", (eid,)).fetchone()
    return package.chash(r) if r else None


def _slide_payload(store, eid: int, out: Path) -> dict:
    from fundus import package
    res = package.export(store, [f"exhibit:{eid}"], str(out), actor="team", include_skill=False)
    s = (res.get("manifest") or {}).get("slides") or [{}]
    return {"title": s[0].get("title"), "slug": s[0].get("slug"), "set": s[0].get("set")}


def _set_payload(store, set_row) -> dict:
    return {"slug": set_row["slug"], "title": set_row["title"]}


def _deck_payload(store, deck_row) -> dict:
    gids = []
    from fundus import package
    for r in store.db.execute("SELECT exhibit_id FROM exhibit_sequence_item WHERE sequence_id = ? ORDER BY position",
                              (deck_row["id"],)):
        gids.append(package.global_id(store, r[0]))
    return {"name": deck_row["name"], "title": deck_row["title"], "slides": gids}


def _write_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def _upload_version(sess, ident, key: bytes, team: str, gid: str, version: int, epoch: int, kind: str, plain: Path,
                    tmp: Path, extra: dict | None = None) -> dict:
    if plain.stat().st_size > MAX_VERSION_BYTES:
        raise TeamUserError("team.version_too_large", size=plain.stat().st_size // 1_000_000)
    enc = tmp / f"{gid}-v{version}.bin"
    hdr = tc.encrypt_version(plain, enc, key, ident, team=team, gid=gid, version=version, epoch=epoch, kind=kind, extra=extra)
    path = f"cloud_teams/{team}/{gid}/v{version}.bin"
    sess.upload(path, enc)
    head = {"version": version, "path": path, "size": enc.stat().st_size, "epoch": epoch, "author_uid": ident["uid"],
            "at": _utc(), "kind": kind}
    head["sig"] = tc.sign_head(team, gid, {**head, "at": _iso(head["at"])}, ident)
    return {"head": head, "header": hdr}


def _verify_head(team: str, gid: str, head: dict, peers: _Peers) -> dict:
    author = peers.pub(head["author_uid"])
    tc.verify_head(team, gid, {**head, "at": _iso(head.get("at"))}, author)
    return author


# ---------------------------------------------------------------- create / invite / accept
def create(store, project: str, invite_emails=(), confirm_internal: bool = False, actor: str | None = None) -> dict:
    """Start working together on a project: team in the cloud, every slide, set and deck as version 1, invitations to
    confirmed contacts. Internal slides need confirm_internal=True (otherwise returns needs_confirmation with the list)."""
    from fundus import exhibits as ex, package, projects
    project = ex._slug(project or "")
    if not project or project not in projects.known(store):
        raise UserLookupError("team.no_project", project=project)
    if tdb.team_for_project(store, project):
        raise UserError("team.already_shared", project=project)
    cdir, sess, ident = _ctx(store)
    invitees = [_member_pub_for_invite(cdir, sess, cc.norm_email(e)) for e in dict.fromkeys(invite_emails or [])]
    rep = package.internal_report(store, [f"project:{project}"])
    if rep.get("count") and not confirm_internal:
        return {"needs_confirmation": True, "internal": rep.get("internal", []), "internal_count": rep.get("count")}
    team = tc.new_team_id()
    key = tc.new_project_key()
    title = (store.db.execute("SELECT title FROM project WHERE slug = ?", (project,)).fetchone() or [None])[0] or project
    meta = {"title": title, "project": project,
            "members": {ident["uid"]: {"email": ident["email"], "fingerprint": cloud.shown_fingerprints(ident)["fingerprint"],
                                       "role": "owner"}},
            "signed_members": [ident["uid"]]}
    sess.put(f"cloud_teams/{team}", {
        "owner_uid": ident["uid"], "members": [ident["uid"]], "epoch": 1, "created": _utc(),
        "keys": {ident["uid"]: {"1": tc.seal_project_key(key, ident, team, 1)}},
        "meta_enc": tc.encrypt_meta(key, team, "team", meta),
        "members_sig": tc.sign_members(team, 1, [ident["uid"]], ident)}, must_exist=False)
    _save_keys(cdir, team, {1: key})
    tdb.add_team(store, team, project, ident["uid"], role="owner")
    tdb.upsert_member(store, team, ident["uid"], ident["email"], fingerprint=meta["members"][ident["uid"]]["fingerprint"],
                      role="owner")
    up = _upload_all(store, sess, ident, team, key, project, actor)
    invited = [invite_one(store, sess, ident, team, {1: key}, 1, title, p) for p in invitees]
    _event(sess, store, team, "member", actor=_actor(store, actor), detail={"created": project, "invited": [i["email"] for i in invited]},
           ident=ident)
    return {"team": team, "project": project, "title": title, "uploaded": up, "invited": invited,
            "internal_count": rep.get("count") or 0}


def _upload_all(store, sess, ident, team, key, project, actor) -> dict:
    """Initial upload: every slide, set and deck of the project as version 1."""
    from fundus import package
    n = {"slides": 0, "sets": 0, "decks": 0}
    tmp = Path(tempfile.mkdtemp(prefix="team-up-"))
    try:
        for st in store.db.execute("SELECT * FROM exhibit_set WHERE project = ?", (project,)).fetchall():
            gid = _scoped_gid(team, "set", st["slug"])
            _new_item(store, sess, ident, team, key, 1, gid, "set", tmp, json_obj=_set_payload(store, st))
            n["sets"] += 1
        for row in _slide_rows(store, project):
            gid = package.global_id(store, row["id"])
            _new_item(store, sess, ident, team, key, 1, gid, "slide", tmp, eid=row["id"])
            n["slides"] += 1
        for dk in store.db.execute("SELECT * FROM exhibit_sequence WHERE project = ?", (project,)).fetchall():
            gid = _scoped_gid(team, "deck", dk["name"])
            _new_item(store, sess, ident, team, key, 1, gid, "deck", tmp, json_obj=_deck_payload(store, dk))
            n["decks"] += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return n


def _new_item(store, sess, ident, team, key, epoch, gid, kind, tmp: Path, eid: int | None = None, json_obj: dict | None = None):
    plain = tmp / f"{gid}.plain"
    if kind == "slide":
        meta = _slide_payload(store, eid, plain)
        content = _content_hash(store, eid)
    else:
        _write_json(plain, json_obj)
        meta = {k: json_obj.get(k) for k in ("slug", "title", "name")}
        content = hashlib.sha256(plain.read_bytes()).hexdigest()
    up = _upload_version(sess, ident, key, team, gid, 1, epoch, kind, plain, tmp, extra={"content_hash": content})
    sess.put(f"cloud_teams/{team}/items/{gid}", {
        "kind": kind, "head": up["head"], "lock": None, "deleted": False,
        "meta_enc": tc.encrypt_meta(key, team, gid, {**meta, "content_hash": content}), "created_by": ident["uid"]},
        must_exist=False)
    tdb.upsert_item(store, team, gid, kind, version=1, head_sha=content, head_author=ident["uid"], local_state="clean",
                    synced_at=tdb.now())


def invite_one(store, sess, ident, team: str, keys: dict[int, bytes], epoch: int, title: str, p: dict) -> dict:
    """Invitation for one confirmed contact p (from _member_pub_for_invite): every epoch key sealed for them."""
    sealed = {str(ep): tc.seal_project_key(k, p, team, ep) for ep, k in sorted(keys.items())}
    sess.put(f"cloud_team_invites/{team}_{p['uid']}", {
        "team": team, "from_uid": ident["uid"], "from_email": ident["email"], "to_uid": p["uid"], "to_email": p["email"],
        "epoch": epoch, "sealed": sealed, "sig": tc.sign_invite(team, ident, p["uid"], epoch, title),
        "created": _utc(), "state": "open"}, must_exist=False)
    tdb.upsert_member(store, team, p["uid"], p["email"], fingerprint=p["fingerprint"], state="invited")
    tdb.log_event(store, team, "invite", uid=p["uid"], email=p["email"], actor="owner")
    return {"email": p["email"], "uid": p["uid"], "fingerprint": p["fingerprint"]}


def invite(store, team_id: str, emails, actor: str | None = None) -> dict:
    """Invite further confirmed contacts (owner only). New members get every epoch key."""
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team(store, team_id)
    if d["owner_uid"] != ident["uid"]:
        raise UserPermissionError("team.owner_invites")
    out = []
    for e in dict.fromkeys(emails or []):
        p = _member_pub_for_invite(cdir, sess, cc.norm_email(e))
        if p["uid"] in d.get("members", []):
            out.append({"email": p["email"], "already_member": True})
            continue
        out.append(invite_one(store, sess, ident, team_id, keys, int(d["epoch"]), meta.get("title"), p))
    _event(sess, store, team_id, "member", actor=_actor(store, actor), detail={"invited": [o["email"] for o in out]}, ident=ident)
    return {"team": team_id, "invited": out}


def invitations(store) -> dict:
    """Open invitations for me (verified: signed by the inviting owner, whose key is known and unchanged)."""
    cdir, sess, ident = _ctx(store)
    out = []
    for inv in sess.query("cloud_team_invites", "to_uid", "EQUAL", ident["uid"]):
        if inv.get("state") != "open":
            continue
        item = {"team": inv["team"], "from": inv.get("from_email"), "created": _iso(inv.get("created"))}
        try:
            peers = _Peers(cdir, sess, ident, {inv["from_uid"]: cc.norm_email(inv["from_email"])})
            owner = peers.pub(inv["from_uid"])
            ep = int(inv["epoch"])
            key = tc.open_project_key(inv["sealed"][str(ep)], ident, inv["team"], ep)
            d, _ = _team_doc(sess, inv["team"])
            meta = _team_meta(key, inv["team"], d)
            tc.verify_invite(inv["team"], owner, ident["uid"], ep, meta.get("title"), inv["sig"])
            c = peers._contact(cc.norm_email(inv["from_email"]))
            item.update(title=meta.get("title"), fingerprint=c["fingerprint"], confirmed=bool(c["confirmed_at"]),
                        members=sorted(m.get("email") for m in (meta.get("members") or {}).values()))
            if not tdb.get_team(store, inv["team"]):
                tdb.add_team(store, inv["team"], f"team-{inv['team'][:8].lower()}", inv["from_uid"], role="member",
                             state="invited", invited_by=inv["from_email"], inviter_fingerprint=c["fingerprint"])
        except (cc.CryptoError, TeamError, LookupError, KeyError, ValueError) as e:
            item["error"] = i18n.tr("team.invitation_invalid", error=e)
        out.append(item)
    return {"invitations": out}


def accept(store, team_id: str, project: str | None = None, actor: str | None = None) -> dict:
    """Join: open every epoch key of the invitation, add myself to the members, load all slides into a local project
    (default: the project name of the inviting person, made unique)."""
    from fundus import exhibits as ex, projects
    cdir, sess, ident = _ctx(store)
    inv, _ = sess.get_doc(f"cloud_team_invites/{team_id}_{ident['uid']}")
    if not inv or inv.get("state") != "open":
        raise UserLookupError("team.no_open_invitation")
    peers = _Peers(cdir, sess, ident, {inv["from_uid"]: cc.norm_email(inv["from_email"])})
    owner = peers.pub(inv["from_uid"])
    keys = {int(ep): tc.open_project_key(s, ident, team_id, int(ep)) for ep, s in inv["sealed"].items()}
    d, ut = _team_doc(sess, team_id)
    epoch = int(d["epoch"])
    if epoch not in keys or int(inv["epoch"]) != epoch:
        raise TeamUserError("team.invitation_outdated")
    meta = _team_meta(keys[epoch], team_id, d)
    tc.verify_invite(team_id, owner, ident["uid"], epoch, meta.get("title"), inv["sig"])
    if d["owner_uid"] != inv["from_uid"]:
        raise TeamUserError("team.invitation_not_owner")
    tc.verify_members(team_id, epoch, meta.get("signed_members") or [], owner, d.get("members_sig") or "")
    if ident["uid"] not in d.get("members", []):
        new_keys = {**(d.get("keys") or {}), ident["uid"]: dict(inv["sealed"])}
        sess.put(f"cloud_teams/{team_id}", {"members": list(d["members"]) + [ident["uid"]], "keys": new_keys},
                 mask=["members", "keys"], update_time=ut)
    sess.put(f"cloud_team_invites/{team_id}_{ident['uid']}", {"state": "accepted"}, mask=["state"])
    _save_keys(cdir, team_id, keys)
    base = ex._slug(project or meta.get("project") or meta.get("title") or "team")
    slug, n = base, 1
    while slug in projects.known(store) and (project is None or slug != ex._slug(project)):
        n += 1
        slug = f"{base}-{n}"
    row = tdb.get_team(store, team_id)
    if row:
        tdb.set_team(store, team_id, project=slug, state="active", role="member")
    else:
        tdb.add_team(store, team_id, slug, d["owner_uid"], role="member", invited_by=inv["from_email"])
    if slug not in projects.known(store):       # a new local project with the team's title
        with store.batch(_actor(store, actor)):
            store.db.execute("INSERT OR IGNORE INTO project(slug, title) VALUES (?, ?)", (slug, meta.get("title") or slug))
            store.log("project", slug, "insert", {"team": team_id})
    for u, m in (meta.get("members") or {}).items():
        tdb.upsert_member(store, team_id, u, m.get("email") or "?", fingerprint=m.get("fingerprint"),
                          role="owner" if u == d["owner_uid"] else "member")
    tdb.upsert_member(store, team_id, ident["uid"], ident["email"],
                      fingerprint=cloud.shown_fingerprints(ident)["fingerprint"])
    _event(sess, store, team_id, "member", actor=_actor(store, actor), detail={"joined": ident["email"]}, ident=ident)
    res = sync(store, team_id, actor=actor)
    return {"team": team_id, "project": slug, "title": meta.get("title"), "sync": res}


def decline(store, team_id: str) -> dict:
    cdir, sess, ident = _ctx(store)
    sess.put(f"cloud_team_invites/{team_id}_{ident['uid']}", {"state": "declined"}, mask=["state"])
    if tdb.get_team(store, team_id):
        tdb.set_team(store, team_id, state="declined")
    return {"team": team_id, "declined": True}


def members(store, team_id: str) -> dict:
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team(store, team_id)
    _refresh_member_meta(store, sess, ident, team_id, d, ut, keys, meta)
    return {"team": team_id, "epoch": d["epoch"], "owner": (meta["members"].get(d["owner_uid"]) or {}).get("email"),
            "members": [{"uid": u, **m, "you": u == ident["uid"]} for u, m in sorted(
                (meta.get("members") or {}).items(), key=lambda x: (x[0] != d["owner_uid"], x[1].get("email") or ""))],
            "invited": [m for m in tdb.members(store, team_id) if m["state"] == "invited"]}


def _refresh_member_meta(store, sess, ident, team_id, d, ut, keys, meta) -> None:
    """Owner: members that joined (in the cloud member list, invited by me) get their email/fingerprint into the encrypted
    metadata and the signed member list; members that left drop out. Called by the owner's poller/sync."""
    if d["owner_uid"] != ident["uid"]:
        return
    cur = list(d.get("members") or [])
    if list(meta.get("signed_members") or []) == cur and all(u in (meta.get("members") or {}) for u in cur):
        return
    known = {m["uid"]: m for m in tdb.members(store, team_id, include_removed=True)}
    keep = []
    for u in cur:
        if u in (meta.get("members") or {}):
            keep.append(u)
        elif u in known:                         # joined after my invitation
            meta.setdefault("members", {})[u] = {"email": known[u]["email"], "fingerprint": known[u].get("fingerprint"),
                                                 "role": "member"}
            tdb.upsert_member(store, team_id, u, known[u]["email"], fingerprint=known[u].get("fingerprint"), state="active")
            keep.append(u)
    for u in list((meta.get("members") or {}).keys()):
        if u not in cur:
            meta["members"].pop(u, None)
    meta["signed_members"] = keep
    ep = int(d["epoch"])
    sess.put(f"cloud_teams/{team_id}", {"meta_enc": tc.encrypt_meta(keys[ep], team_id, "team", meta),
                                        "members_sig": tc.sign_members(team_id, ep, keep, ident)},
             mask=["meta_enc", "members_sig"], update_time=ut)


def _open_team_owner_tolerant(store, team_id: str):
    """Like _open_team, but the owner may open a team whose member list is not yet re-signed after a join."""
    cdir, sess, ident = _ctx(store)
    d, ut = _team_doc(sess, team_id)
    if d.get("owner_uid") == ident["uid"]:
        keys = _load_keys(cdir, team_id)
        meta = _team_meta(keys[int(d["epoch"])], team_id, d)
        _refresh_member_meta(store, sess, ident, team_id, d, ut, keys, meta)
    return _open_team(store, team_id)


def remove_member(store, team_id: str, email: str, confirm: bool = False, actor: str | None = None) -> dict:
    """Owner only, only on a person's explicit instruction (confirm=True; otherwise a preview). New epoch with a new key
    for the remaining members; the removed person's locks become free; what they loaded stays with them."""
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team_owner_tolerant(store, team_id)
    if d["owner_uid"] != ident["uid"]:
        raise UserPermissionError("team.owner_removes")
    email = cc.norm_email(email)
    uid = next((u for u, m in (meta.get("members") or {}).items() if cc.norm_email(m.get("email") or "x@x") == email), None)
    if not uid or uid not in d.get("members", []):
        raise UserLookupError("team.not_a_member", email=email)
    if uid == ident["uid"]:
        raise UserError("team.owner_cannot_leave")
    locks = [i["gid"] for i in tdb.items(store, team_id) if i.get("lock_uid") == uid]
    if not confirm:
        return {"preview": True, "team": team_id, "remove": email, "new_epoch": int(d["epoch"]) + 1, "their_locks": len(locks),
                "note": i18n.tr("team.remove_confirm_note")}
    ep = int(d["epoch"]) + 1
    key = tc.new_project_key()
    remaining = [u for u in d["members"] if u != uid]
    new_keys = {u: dict((d.get("keys") or {}).get(u) or {}) for u in remaining}
    for u in remaining:
        if u in peers.emails or u == ident["uid"]:
            new_keys[u][str(ep)] = tc.seal_project_key(key, peers.pub(u), team_id, ep)
    meta["members"].pop(uid, None)
    meta["signed_members"] = [u for u in remaining if u in meta["members"]]
    sess.put(f"cloud_teams/{team_id}", {"members": remaining, "epoch": ep, "keys": new_keys,
                                        "meta_enc": tc.encrypt_meta(key, team_id, "team", meta),
                                        "members_sig": tc.sign_members(team_id, ep, meta["signed_members"], ident)},
             mask=["members", "epoch", "keys", "meta_enc", "members_sig"], update_time=ut)
    keys[ep] = key
    _save_keys(cdir, team_id, keys)
    tdb.set_team(store, team_id, epoch=ep)
    tdb.upsert_member(store, team_id, uid, email, state="removed")
    try:        # the old invitation goes too (a later invitation can be written fresh; the rules read only open ones)
        sess.delete(f"cloud_team_invites/{team_id}_{uid}")
    except cloud.CloudError:
        pass
    freed = 0
    for g in locks:
        try:
            _put_lock(sess, team_id, g, None)
            tdb.clear_lock(store, team_id, g)
            freed += 1
        except cloud.CloudError:
            pass
    _event(sess, store, team_id, "member", actor=_actor(store, actor), detail={"removed": email, "epoch": ep}, ident=ident)
    return {"team": team_id, "removed": email, "epoch": ep, "freed_locks": freed}


# ---------------------------------------------------------------- locks
def _put_lock(sess, team: str, gid: str, lock: dict | None, update_time: str | None = None) -> None:
    sess.put(f"cloud_teams/{team}/items/{gid}", {"lock": lock}, mask=["lock"], update_time=update_time)


def _item_for(store, gid: str) -> dict:
    it = tdb.item_for_gid(store, gid)
    if not it:
        raise UserLookupError("team.gid_not_shared", gid=gid)
    return it


def _gid_of(store, ref) -> str:
    """A slide ref (id, project/slug, exhibit:N) or a global id → global id."""
    from fundus import exhibits as ex, package
    s = str(ref)
    if tdb.item_for_gid(store, s):
        return s
    row = ex._resolve(store, s.removeprefix("exhibit:"), include_internal=True)
    return package.global_id(store, row["id"])


def checkout(store, ref, actor: str | None = None) -> dict:
    """Lock a slide/deck/set for me (atomic). Pulls a newer head first, so nobody works on an old state."""
    gid = _gid_of(store, ref)
    it = _item_for(store, gid)
    team = it["team"]
    if it["local_state"] == "new":
        return {"gid": gid, "status": "new", "note": i18n.tr("team.new_slide_note")}
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team(store, team)
    doc, dut = sess.get_doc(f"cloud_teams/{team}/items/{gid}")
    if doc is None:
        tdb.upsert_item(store, team, gid, it["kind"], local_state="new")
        return {"gid": gid, "status": "new"}
    lock = doc.get("lock")
    if lock and lock.get("uid") == ident["uid"] and not _expired(lock):
        return heartbeat(store, gid) | {"status": "already_mine"}
    if lock and not _expired(lock) and lock.get("uid") in d.get("members", []):
        tdb.set_lock(store, team, gid, lock["uid"], lock.get("email"), _iso(lock.get("since")), _iso(lock.get("expires")))
        raise LockedByTeam(gid, lock.get("email"), _iso(lock.get("since")), _iso(lock.get("expires")))
    if int((doc.get("head") or {}).get("version") or 0) > int(it["version"] or 0) and it["local_state"] == "clean":
        _apply_item(store, sess, ident, team, gid, doc, keys, peers, actor)
    now = _utc()
    new = {"uid": ident["uid"], "email": ident["email"], "since": now, "expires": now + timedelta(minutes=LOCK_MINUTES)}
    try:
        _put_lock(sess, team, gid, new, update_time=dut)
    except cloud.HttpError as e:
        if e.code in (400, 403, 409, 412):        # FAILED_PRECONDITION / PERMISSION_DENIED: someone was faster
            doc2, _ = sess.get_doc(f"cloud_teams/{team}/items/{gid}")
            l2 = (doc2 or {}).get("lock") or {}
            raise LockedByTeam(gid, l2.get("email"), _iso(l2.get("since")), _iso(l2.get("expires"))) from None
        raise
    tdb.set_lock(store, team, gid, ident["uid"], ident["email"], _iso(new["since"]), _iso(new["expires"]))
    tdb.upsert_item(store, team, gid, it["kind"], local_state="checked_out")
    _event(sess, store, team, "lock", gid=gid, actor=_actor(store, actor), ident=ident)
    return {"gid": gid, "team": team, "status": "checked_out", "expires": _iso(new["expires"])}


def heartbeat(store, ref) -> dict:
    """Extend my lock by 30 minutes (same since)."""
    gid = _gid_of(store, ref)
    it = _item_for(store, gid)
    cdir, sess, ident = _ctx(store)
    doc, dut = sess.get_doc(f"cloud_teams/{it['team']}/items/{gid}")
    lock = (doc or {}).get("lock")
    if not lock or lock.get("uid") != ident["uid"]:
        tdb.upsert_item(store, it["team"], gid, it["kind"], local_state="draft" if it["local_state"] == "checked_out" else it["local_state"])
        raise TeamUserError("team.lock_lost")
    exp = _utc() + timedelta(minutes=LOCK_MINUTES)
    new = {**lock, "expires": exp}
    _put_lock(sess, it["team"], gid, new, update_time=dut)
    tdb.set_lock(store, it["team"], gid, ident["uid"], ident["email"], _iso(lock.get("since")), _iso(exp))
    return {"gid": gid, "expires": _iso(exp)}


def release(store, ref, actor: str | None = None) -> dict:
    """Free my lock without a new version."""
    gid = _gid_of(store, ref)
    it = _item_for(store, gid)
    cdir, sess, ident = _ctx(store)
    doc, dut = sess.get_doc(f"cloud_teams/{it['team']}/items/{gid}")
    lock = (doc or {}).get("lock")
    if lock and lock.get("uid") == ident["uid"]:
        _put_lock(sess, it["team"], gid, None, update_time=dut)
        _event(sess, store, it["team"], "release", gid=gid, actor=_actor(store, actor), ident=ident)
    tdb.clear_lock(store, it["team"], gid)
    if it["local_state"] == "checked_out":
        tdb.upsert_item(store, it["team"], gid, it["kind"], local_state="clean")
    return {"gid": gid, "released": True}


def release_expired(store, team_id: str, refs=None, confirm: bool = False, actor: str | None = None) -> dict:
    """Expired locks of others (or of removed members): without confirm=True only the list. Agents call this only on a
    person's explicit instruction; every release is logged with the actor."""
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team(store, team_id)
    want = {_gid_of(store, r) for r in refs} if refs else None
    found = []
    for doc in sess.list(f"cloud_teams/{team_id}/items"):
        lock = doc.get("lock")
        if not lock or lock.get("uid") == ident["uid"]:
            continue
        if not (_expired(lock) or lock.get("uid") not in d.get("members", [])):
            continue
        if want is not None and doc["_id"] not in want:
            continue
        found.append({"gid": doc["_id"], "by": lock.get("email"), "since": _iso(lock.get("since")),
                      "expired": _iso(lock.get("expires"))})
    if not confirm:
        return {"team": team_id, "expired": found, "preview": True,
                "note": i18n.tr("team.release_expired_note")}
    done = []
    for f in found:
        try:
            _put_lock(sess, team_id, f["gid"], None)
            tdb.clear_lock(store, team_id, f["gid"])
            _event(sess, store, team_id, "release", gid=f["gid"], actor=_actor(store, actor),
                   detail={"expired_lock_of": f["by"]}, ident=ident)
            done.append(f)
        except cloud.CloudError as e:
            f["error"] = str(e)
    return {"team": team_id, "released": done}


# ---------------------------------------------------------------- check in
def checkin(store, ref, actor: str | None = None) -> dict:
    """Upload the current local version, raise the head by 1 and free the lock in one write. A new slide becomes a new
    register entry. A draft whose head changed meanwhile goes in as a copy ("– Fassung <Name>"), never over the other's."""
    from fundus import exhibits as ex
    gid = _gid_of(store, ref)
    it = _item_for(store, gid)
    team = it["team"]
    cdir, sess, ident, d, ut, keys, meta, peers = _open_team(store, team)
    epoch = int(d["epoch"])
    key = keys[epoch]
    doc, dut = sess.get_doc(f"cloud_teams/{team}/items/{gid}")
    tmp = Path(tempfile.mkdtemp(prefix="team-in-"))
    try:
        eid = _local_id(store, it)
        if doc is None:                          # new item
            if it["kind"] == "slide":
                if eid is None:
                    raise UserLookupError("team.slide_not_local")
                _new_item(store, sess, ident, team, key, epoch, gid, "slide", tmp, eid=eid)
            else:
                _new_item(store, sess, ident, team, key, epoch, gid, it["kind"], tmp, json_obj=_local_json(store, it))
            _event(sess, store, team, "checkin", gid=gid, actor=_actor(store, actor), detail={"version": 1, "new": True}, ident=ident)
            return {"gid": gid, "status": "checked_in", "version": 1, "new": True}
        head = doc.get("head") or {}
        lock = doc.get("lock")
        mine = bool(lock and lock.get("uid") == ident["uid"])
        content = _content_hash(store, eid) if it["kind"] == "slide" else None
        if not mine:
            if int(head.get("version") or 0) != int(it["version"] or 0):
                return _checkin_as_copy(store, it, eid, actor, ident) if it["kind"] == "slide" else \
                    {"gid": gid, "status": "conflict", "note": i18n.tr("team.head_changed_note")}
            if lock and not _expired(lock) and lock.get("uid") in d.get("members", []):
                raise LockedByTeam(gid, lock.get("email"), _iso(lock.get("since")), _iso(lock.get("expires")))
            checkout(store, gid, actor=actor)    # free and unchanged: take the lock, then check in
            doc, dut = sess.get_doc(f"cloud_teams/{team}/items/{gid}")
            head = doc.get("head") or {}
        if it["kind"] == "slide" and content and content == it.get("head_sha"):
            release(store, gid, actor=actor)
            return {"gid": gid, "status": "unchanged", "version": int(head.get("version") or 0)}
        plain = tmp / f"{gid}.plain"
        if it["kind"] == "slide":
            m = _slide_payload(store, eid, plain)
        else:
            obj = _local_json(store, it)
            _write_json(plain, obj)
            m = {k: obj.get(k) for k in ("slug", "title", "name")}
            content = hashlib.sha256(plain.read_bytes()).hexdigest()
            if content == it.get("head_sha"):
                release(store, gid, actor=actor)
                return {"gid": gid, "status": "unchanged", "version": int(head.get("version") or 0)}
        v = int(head.get("version") or 0) + 1
        up = _upload_version(sess, ident, key, team, gid, v, epoch, it["kind"], plain, tmp, extra={"content_hash": content})
        try:
            sess.put(f"cloud_teams/{team}/items/{gid}", {
                "head": up["head"], "lock": None, "meta_enc": tc.encrypt_meta(key, team, gid, {**m, "content_hash": content})},
                mask=["head", "lock", "meta_enc"], update_time=dut)
        except cloud.HttpError:
            try:
                sess.remove(up["head"]["path"])
            except cloud.CloudError:
                pass
            raise
        tdb.upsert_item(store, team, gid, it["kind"], version=v, head_sha=content, head_author=ident["uid"],
                        local_state="clean", synced_at=tdb.now())
        tdb.clear_lock(store, team, gid)
        _event(sess, store, team, "checkin", gid=gid, actor=_actor(store, actor), detail={"version": v}, ident=ident)
        return {"gid": gid, "status": "checked_in", "version": v}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _checkin_as_copy(store, it, eid, actor, ident) -> dict:
    from fundus import locks, package
    name = (ident.get("email") or "").split("@")[0] or "Kopie"
    row = store.db.execute("SELECT slug FROM exhibit WHERE id = ?", (eid,)).fetchone()
    cp = locks.copy_exhibit(store, eid, slug=f"{row['slug']}-fassung-{ex_slug(name)}", actor=_actor(store, actor))
    new_eid = cp.get("exhibit_id")
    new_gid = package.global_id(store, new_eid)
    tdb.upsert_item(store, it["team"], new_gid, "slide", local_state="new")
    res = checkin(store, new_gid, actor=actor)
    tdb.upsert_item(store, it["team"], it["gid"], "slide", local_state="clean")
    tdb.log_event(store, it["team"], "conflict", gid=it["gid"], actor=_actor(store, actor),
                  detail={"copy": new_gid, "note": "Entwurf als Kopie eingecheckt (Kopf hatte sich geändert)"})
    return {"gid": it["gid"], "status": "conflict_copy", "copy_gid": new_gid, "copy_exhibit_id": new_eid, "copy": res}


def ex_slug(s: str) -> str:
    from fundus import exhibits as ex
    return ex._slug(s)


def delete(store, ref, actor: str | None = None) -> dict:
    """Mark a register entry deleted (needs the lock; the others move the slide into their trash)."""
    gid = _gid_of(store, ref)
    it = _item_for(store, gid)
    co = checkout(store, gid, actor=actor)
    if co.get("status") == "new":
        tdb.upsert_item(store, it["team"], gid, it["kind"], local_state="deleted")
        return {"gid": gid, "deleted": True, "local_only": True}
    cdir, sess, ident = _ctx(store)
    doc, dut = sess.get_doc(f"cloud_teams/{it['team']}/items/{gid}")
    sess.put(f"cloud_teams/{it['team']}/items/{gid}", {"deleted": True, "lock": None}, mask=["deleted", "lock"], update_time=dut)
    tdb.upsert_item(store, it["team"], gid, it["kind"], local_state="deleted")
    tdb.clear_lock(store, it["team"], gid)
    _event(sess, store, it["team"], "delete", gid=gid, actor=_actor(store, actor), ident=ident)
    return {"gid": gid, "deleted": True}


# ---------------------------------------------------------------- local lookups
def _local_id(store, it) -> int | None:
    from fundus import package
    if it["kind"] == "slide":
        row = package.match(store, it["gid"])
        return row["id"] if row else None
    return None


def _team_project(store, team: str) -> str:
    t = tdb.get_team(store, team)
    if not t:
        raise UserLookupError("team.team_unknown_here", team=team)
    return t["project"]


def _local_json(store, it) -> dict:
    project = _team_project(store, it["team"])
    if it["kind"] == "set":
        for st in store.db.execute("SELECT * FROM exhibit_set WHERE project = ?", (project,)):
            if _scoped_gid(it["team"], "set", st["slug"]) == it["gid"]:
                return _set_payload(store, st)
    if it["kind"] == "deck":
        for dk in store.db.execute("SELECT * FROM exhibit_sequence WHERE project = ?", (project,)):
            if _scoped_gid(it["team"], "deck", dk["name"]) == it["gid"]:
                return _deck_payload(store, dk)
    raise UserLookupError("team.item_not_local", kind=it['kind'], gid=it['gid'])


# ---------------------------------------------------------------- sync
def sync(store, team_id: str | None = None, actor: str | None = None) -> dict:
    """Pull new heads of the others for one team or all active teams; update lock states; apply deletions."""
    teams = [tdb.get_team(store, team_id)] if team_id else tdb.list_teams(store, state="active")
    out = {"teams": [], "errors": []}
    for t in teams:
        if not t or t["state"] != "active":
            continue
        try:
            out["teams"].append(_sync_team(store, t, actor))
        except (cloud.CloudError, cc.CryptoError, TeamError, LookupError, PermissionError) as e:
            out["errors"].append({"team": t["id"], "error": str(e)})
    return out


def _sync_team(store, t: dict, actor) -> dict:
    team = t["id"]
    opener = _open_team_owner_tolerant if t.get("role") == "owner" else _open_team
    cdir, sess, ident, d, ut, keys, meta, peers = opener(store, team)
    res = {"team": team, "project": t["project"], "applied": [], "deleted": [], "locks": 0, "errors": []}
    if int(d["epoch"]) != int(t["epoch"]):
        tdb.set_team(store, team, epoch=int(d["epoch"]))
    for u, m in (meta.get("members") or {}).items():
        tdb.upsert_member(store, team, u, m.get("email") or "?", fingerprint=m.get("fingerprint"),
                          role="owner" if u == d["owner_uid"] else "member")
    docs = sess.list(f"cloud_teams/{team}/items")
    order = {"set": 0, "slide": 1, "deck": 2}
    for doc in sorted(docs, key=lambda x: order.get(x.get("kind"), 3)):
        gid = doc["_id"]
        it = tdb.get_item(store, team, gid)
        lock = doc.get("lock")
        try:
            if lock:
                tdb.set_lock(store, team, gid, lock.get("uid"), lock.get("email"), _iso(lock.get("since")), _iso(lock.get("expires")))
                res["locks"] += 1
            elif it and it.get("lock_uid"):
                tdb.clear_lock(store, team, gid)
                if it["local_state"] == "checked_out":
                    tdb.upsert_item(store, team, gid, it["kind"], local_state="draft")
            if doc.get("deleted"):
                if not it or it["local_state"] != "deleted":
                    _apply_delete(store, team, gid, doc.get("kind"), actor)
                    res["deleted"].append(gid)
                continue
            hv = int((doc.get("head") or {}).get("version") or 0)
            if not it or hv > int(it["version"] or 0):
                r = _apply_item(store, sess, ident, team, gid, doc, keys, peers, actor)
                res["applied"].append(r)
        except (cc.CryptoError, TeamError, ValueError, LookupError) as e:
            res["errors"].append({"gid": gid, "error": str(e)})
    tdb.set_team(store, team, synced_at=tdb.now())
    if res["applied"] or res["deleted"]:
        tdb.log_event(store, team, "sync", actor=_actor(store, actor) if actor else "poller",
                      detail={"applied": len(res["applied"]), "deleted": len(res["deleted"])})
    return res


def _apply_delete(store, team, gid, kind, actor) -> None:
    from fundus import package, trash
    if kind == "slide":
        row = package.match(store, gid)
        if row:
            with _apply_ctx():
                trash.trash_slides(store, [row["id"]], actor=_actor(store, actor))
    tdb.upsert_item(store, team, gid, kind or "slide", local_state="deleted")


def _apply_item(store, sess, ident, team, gid, doc, keys, peers, actor) -> dict:
    """Download, verify and apply the head version of one register entry."""
    head = doc["head"]
    kind = doc.get("kind")
    author = _verify_head(team, gid, head, peers)
    ep = int(head["epoch"])
    if ep not in keys:
        raise TeamUserError("team.epoch_key_missing", ep=ep)
    tmp = Path(tempfile.mkdtemp(prefix="team-sync-"))
    try:
        enc, plain = tmp / "v.bin", tmp / "v.plain"
        sess.download(head["path"], enc)
        hdr = tc.decrypt_version(enc, plain, keys[ep], author, team=team, gid=gid, version=int(head["version"]), epoch=ep)
        if hdr.get("kind") != kind:
            raise cc.CryptoUserError("team.kind_mismatch")
        content = hdr.get("content_hash")
        it = tdb.get_item(store, team, gid)
        local_state = (it or {}).get("local_state") or "clean"
        email = peers.emails.get(head["author_uid"]) or ("du" if head["author_uid"] == ident["uid"] else "?")
        project = _team_project(store, team)
        out = {"gid": gid, "kind": kind, "version": int(head["version"]), "from": email}
        with _apply_ctx():
            if kind == "slide":
                out.update(_apply_slide(store, team, gid, plain, project, email, actor, local_state, content))
            elif kind == "set":
                out.update(_apply_set(store, project, json.loads(plain.read_text(encoding="utf-8")), actor))
            elif kind == "deck":
                out.update(_apply_deck(store, team, project, json.loads(plain.read_text(encoding="utf-8")), actor))
        mine = head["author_uid"] == ident["uid"]
        tdb.upsert_item(store, team, gid, kind, version=int(head["version"]), head_sha=content, head_author=head["author_uid"],
                        local_state="clean" if local_state in ("clean", "new") or out.get("case") != "conflict" else local_state,
                        new_from=None if mine else email, synced_at=tdb.now())
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _apply_slide(store, team, gid, plain: Path, project: str, email: str, actor, local_state: str, content) -> dict:
    """Through the package importer: new → slide in the team project (same global id); update → new version of the own
    slide; both changed (my draft) → the received version as a variant, my draft stays."""
    from fundus import package
    zpath = plain.with_suffix(".zip")
    plain.rename(zpath)
    rec = package.receive(store, str(zpath), sender=f"{email} (Team)")
    rid = rec["received_id"]
    pl = package.plan(store, rid)
    cases = {s["global_id"]: s["case"] for s in pl["slides"]}
    case = cases.get(gid)
    decisions = {}
    if case in ("conflict",) and local_state not in ("checked_out", "draft"):
        decisions[gid] = "new_version"          # my side is clean: the register head wins (no local edit to protect)
    set_cache = _set_cache(store, team, project, rid)
    if set_cache:
        _seed_set_cache(store, rid, set_cache)
    rep = package.accept(store, rid, project, decisions=decisions, actor=_actor(store, actor) if actor else "team")
    row = next((s for s in rep["slides"] if s["global_id"] == gid), {})
    return {"case": case, "action": row.get("action"), "exhibit_id": row.get("exhibit_id")}


def _set_cache(store, team: str, project: str, rid: int) -> dict:
    """{sender set key: local set id} – slides land in the local set with the same slug as in the sender's project."""
    from fundus import package
    _, man = package._row(store, rid)
    out = {}
    for s in man.get("sets") or []:
        r = store.db.execute("SELECT id FROM exhibit_set WHERE project = ? AND slug = ?", (project, s["slug"])).fetchone()
        if r:
            out[s["key"]] = r[0]
    return out


def _seed_set_cache(store, rid: int, cache: dict) -> None:
    prev = store.db.execute("SELECT result FROM received_package WHERE id = ?", (rid,)).fetchone()
    res = json.loads(prev[0]) if prev and prev[0] else {}
    res["sets"] = {**(res.get("sets") or {}), **cache}
    store.db.execute("UPDATE received_package SET result = ? WHERE id = ?", (json.dumps(res, ensure_ascii=False), rid))
    store.db.commit()


def _apply_set(store, project: str, obj: dict, actor) -> dict:
    from fundus import exhibits as ex
    with store.batch(_actor(store, actor)):
        ex.ensure_default_set(store, project)
    r = store.db.execute("SELECT id, title FROM exhibit_set WHERE project = ? AND slug = ?", (project, obj["slug"])).fetchone()
    if r is None:
        try:
            made = ex.create_set(store, project, obj.get("title") or obj["slug"], slug=obj["slug"], actor=_actor(store, actor))
            return {"set_id": made["id"], "created": True}
        except ValueError:                       # e.g. the default set came into being with the project
            r = store.db.execute("SELECT id, title FROM exhibit_set WHERE project = ? AND slug = ?", (project, obj["slug"])).fetchone()
            if r is None:
                raise
    if obj.get("title") and obj["title"] != r["title"]:
        store.db.execute("UPDATE exhibit_set SET title = ? WHERE id = ?", (obj["title"], r["id"]))
        store.db.commit()
    return {"set_id": r["id"]}


def _apply_deck(store, team: str, project: str, obj: dict, actor) -> dict:
    from fundus import decks, package
    ids = []
    for g in obj.get("slides") or []:
        row = package.match(store, g)
        if row:
            ids.append(row["id"])
    if not ids:
        return {"deck": obj.get("name"), "skipped": i18n.tr("team.no_slides_here")}
    refs = [str(i) for i in ids]
    res = decks.set_sequence(store, project, obj["name"], refs, title=obj.get("title"), register=False,
                             actor=_actor(store, actor) if actor else "team")
    return {"deck": obj["name"], "slides": len(ids), "missing": res.get("missing")}


# ---------------------------------------------------------------- automation (render hook, poller)
def team_of_exhibit(store, eid: int) -> dict | None:
    row = store.db.execute("SELECT project FROM exhibit WHERE id = ?", (eid,)).fetchone()
    return tdb.team_for_project(store, row["project"]) if row else None


def ensure_checkout(store, eid: int, actor: str | None = None) -> dict:
    """Before a new version of a team slide is registered: take (or keep) my lock. Returns {ok: True, status} or
    {ok: False, status: 'locked_by_team', message}. Without a connection the version becomes a local draft."""
    from fundus import package
    t = team_of_exhibit(store, eid)
    if not t:
        return {"ok": True, "status": "no_team"}
    gid = package.global_id(store, eid)
    it = tdb.get_item(store, t["id"], gid)
    if it is None:
        tdb.upsert_item(store, t["id"], gid, "slide", local_state="new")
        return {"ok": True, "status": "new", "gid": gid}
    if it["local_state"] in ("new", "draft"):
        return {"ok": True, "status": it["local_state"], "gid": gid}
    try:
        if it["local_state"] == "checked_out" and it.get("lock_uid"):
            exp = _parse(it.get("lock_expires"))
            if exp and exp - datetime.now(timezone.utc) < timedelta(minutes=LOCK_MINUTES - HEARTBEAT_MINUTES):
                heartbeat(store, gid)
            return {"ok": True, "status": "checked_out", "gid": gid}
        r = checkout(store, gid, actor=actor)
        return {"ok": True, "status": r["status"], "gid": gid}
    except LockedByTeam as e:
        return {"ok": False, "status": "locked_by_team", "gid": gid, "by": e.email, "since": e.since, "message": str(e)}
    except (cloud.CloudError, OSError) as e:
        tdb.upsert_item(store, t["id"], gid, "slide", local_state="draft")
        return {"ok": True, "status": "draft", "gid": gid, "message": f"offline – Version bleibt Entwurf ({e})"}


def touched(store, eid: int) -> None:
    """A new local version of a team slide was registered (heartbeat base for the auto check-in)."""
    from fundus import package
    t = team_of_exhibit(store, eid)
    if t:
        gid = package.global_id(store, eid)
        it = tdb.get_item(store, t["id"], gid)
        tdb.upsert_item(store, t["id"], gid, "slide", last_local_change=tdb.now(),
                        local_state=(it or {}).get("local_state") or "new")


def auto_checkin_due(store, actor: str = "poller", now: datetime | None = None) -> dict:
    """Check in my checked-out slides without a new version for 10 minutes, and new/draft slides; heartbeat the others."""
    now = now or datetime.now(timezone.utc)
    out = {"checked_in": [], "heartbeat": [], "errors": []}
    for t in tdb.list_teams(store, state="active"):
        for it in tdb.items(store, t["id"]):
            if it["local_state"] not in ("checked_out", "new", "draft"):
                continue
            last = _parse(it.get("last_local_change"))
            quiet = last is None or now - last >= timedelta(minutes=AUTO_CHECKIN_MINUTES)
            try:
                if quiet or it["local_state"] in ("new", "draft"):
                    if it["kind"] == "slide" and it["local_state"] == "new" and _local_id(store, it) is None:
                        continue
                    out["checked_in"].append(checkin(store, it["gid"], actor=actor))
                else:
                    out["heartbeat"].append(heartbeat(store, it["gid"]))
            except (TeamError, cloud.CloudError, LookupError, cc.CryptoError) as e:
                out["errors"].append({"gid": it["gid"], "error": str(e)})
    return out


def hook_before_version(store, eid: int, actor: str | None = None) -> dict | None:
    """exhibits.register, before a new version of an existing slide: None = go on; a dict = refuse with this result."""
    if applying() or not tdb_ready(store):
        return None
    r = ensure_checkout(store, eid, actor=actor)
    return None if r.get("ok") else r


def hook_after_version(store, eid: int) -> None:
    """exhibits.register, after a new slide or version was written."""
    if applying() or not tdb_ready(store):
        return
    try:
        touched(store, eid)
    except Exception:           # noqa: BLE001 – the render must never fail because of the team mirror
        pass


def hook_trashed(store, eids, actor: str | None = None) -> None:
    """trash.trash_slides: team slides deleted locally are marked deleted in the register (needs the lock)."""
    if applying() or not tdb_ready(store):
        return
    from fundus import package
    for eid in eids:
        t = team_of_exhibit(store, eid)
        if not t:
            continue
        try:
            delete(store, pk_gid(store, eid), actor=actor)
        except (TeamError, cloud.CloudError, LookupError) as e:
            tdb.log_event(store, t["id"], "conflict", gid=None, actor=_actor(store, actor),
                          detail={"trash_not_shared": eid, "error": str(e)})


def pk_gid(store, eid: int) -> str:
    from fundus import package
    return package.global_id(store, eid)


def tdb_ready(store) -> bool:
    """The team tables exist (database migrated to v3) and this Fundus is in at least one team."""
    try:
        return bool(store.db.execute("SELECT 1 FROM team WHERE state = 'active' LIMIT 1").fetchone())
    except Exception:           # noqa: BLE001 – older database
        return False


def deck_changed(store, project: str, name: str, actor: str | None = None) -> dict | None:
    """A deck order of a team project was saved (decks.set_sequence): check the deck item out and in."""
    if applying() or not tdb_ready(store):
        return None
    t = tdb.team_for_project(store, project)
    if not t:
        return None
    gid = _scoped_gid(t["id"], "deck", name)
    if not tdb.get_item(store, t["id"], gid):
        tdb.upsert_item(store, t["id"], gid, "deck", local_state="new")
    try:
        return checkin(store, gid, actor=actor)
    except (TeamError, cloud.CloudError) as e:
        tdb.upsert_item(store, t["id"], gid, "deck", local_state="draft")
        return {"gid": gid, "status": "draft", "error": str(e)}


def poll(store) -> dict:
    """Called by the cloud poller every 3 minutes: invitations, sync, auto check-in."""
    out = {}
    try:
        out["invitations"] = len(invitations(store)["invitations"])
    except (cloud.CloudError, TeamError) as e:
        out["invitations_error"] = str(e)
    out["sync"] = sync(store, actor="poller")
    out["auto"] = auto_checkin_due(store)
    from fundus import team_media                # Mediathek folders of the teams (no locks)
    out["media"] = team_media.sync(store, actor="poller")
    return out


# ---------------------------------------------------------------- portal data (no network)
def project_roles(store) -> dict[str, str]:
    if not tdb_ready(store):
        return {}
    return {t["project"]: t["role"] for t in tdb.list_teams(store, state="active")}


def gallery_info(store, project: str, items: list[dict]) -> dict | None:
    """Team block of the gallery and it["team"] per slide: {state, lock: {email, since, expires, mine, expired}, new_from,
    version}. Local mirror only (the poller keeps it current)."""
    if not tdb_ready(store):
        return None
    t = tdb.team_for_project(store, project)
    if not t:
        return None
    me = (cloud._identity(cloud.cloud_dir(store)) or {}).get("uid") or ""
    by_eid = {r[0]: r[1] for r in store.db.execute("SELECT id, global_id FROM exhibit WHERE project = ? AND global_id IS NOT NULL",
                                                   (project,))}
    its = {i["gid"]: i for i in tdb.items(store, t["id"], kind="slide")}
    now = datetime.now(timezone.utc)
    for it in items:
        i = its.get(by_eid.get(it["id"]))
        if not i:
            continue
        lock = None
        if i.get("lock_uid"):
            exp = _parse(i.get("lock_expires"))
            lock = {"email": i.get("lock_email"), "since": i.get("lock_since"), "expires": i.get("lock_expires"),
                    "mine": i["lock_uid"] == me, "expired": bool(exp and exp < now)}
        it["team"] = {"gid": i["gid"], "state": i["local_state"], "lock": lock, "new_from": i.get("new_from"),
                      "version": i.get("version")}
    return {"id": t["id"], "role": t["role"], "synced_at": t.get("synced_at"),
            "members": [{"email": m["email"], "role": m["role"], "state": m["state"]} for m in tdb.members(store, t["id"])],
            "locks": tdb.lock_summary(store, t["id"], me)}


def seen(store, refs) -> dict:
    """The portal showed the new version: clear the "neu von …" mark."""
    n = 0
    for r in refs or []:
        it = tdb.item_for_gid(store, _gid_of(store, r))
        if it and it.get("new_from"):
            tdb.upsert_item(store, it["team"], it["gid"], it["kind"], new_from=None)
            n += 1
    return {"cleared": n}


# ---------------------------------------------------------------- status
def status(store, project: str | None = None, team_id: str | None = None) -> dict:
    """Local view: teams, members, items with lock state (no network)."""
    teams = [tdb.get_team(store, team_id)] if team_id else (
        [tdb.team_for_project(store, project)] if project else tdb.list_teams(store))
    me = (cloud._identity(cloud.cloud_dir(store)) or {}).get("uid")
    out = []
    for t in teams:
        if not t:
            continue
        items = tdb.items(store, t["id"])
        out.append({**t, "members": tdb.members(store, t["id"]),
                    "locks": tdb.lock_summary(store, t["id"], me or ""),
                    "items": {k: sum(1 for i in items if i["kind"] == k) for k in ("slide", "deck", "set")},
                    "pending": [i["gid"] for i in items if i["local_state"] in ("checked_out", "new", "draft", "conflict")],
                    "new_versions": sum(1 for i in items if i.get("new_from"))})
    return {"teams": out}
