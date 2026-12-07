"""Media folders shared over Fundus Cloud (3 Dec 2026): a folder of the Mediathek (with its subfolders) goes to other
Fundus installations, and later additions follow automatically – image sets shared in a team, so everybody uses the same
pictures. Design notes: docs/v0.3/MEDIA-FOLDERS.md.

A share is a subscription (table media_share: folder, recipients, purpose). `sync` compares the folder with what the
recipients already have (media_share_item: sha, state, metadata hash) and sends one or more incremental packages:
new media with their files, metadata-only updates (rights narrowed, captions, keywords, moves between subfolders) and
removal notes. The server's cloud poller calls `sync_due` (debounced: the folder must be quiet for DEBOUNCE_SECONDS, and
one share sends at most every MIN_INTERVAL_SECONDS), the portal and sessions can sync on demand.

Package (plain zip, encrypted and transported by fundus.cloud.send_file with header kind 'media'):
    manifest.json                  format 'fundus-media', share {gid, title, purpose, part, parts}, folders, items, removed
    media/<sha>.orig.<ext>         the original (videos: only up to MAX_ORIG_BYTES)
    media/<sha>.thumb|view|slide.jpg, media/<sha>.sheet.jpg, media/<sha>.video.mp4

Rights travel with every item and are never widened at the recipient: a new photo takes the sender's values, an existing
one keeps its own values but takes stricter sender values (photos.narrower). Received folders are writable copies
(0.3.5): the recipient may add, edit and use them; the sender's packages only narrow rights, mark removals and follow
folder moves – captions, titles and keywords of existing items are never overwritten, so nothing of the recipient's
own work comes back to the sender. Removals by the sender only mark the folder entry (removed_by_sender_at), they
never delete a photo. Only the local model ever describes media; nothing here sends media to a model.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fundus import i18n
from fundus import photos as ph
from fundus.i18n import UserError, UserLookupError, UserPermissionError
from fundus.store import Store

FORMAT = "fundus-media"
FORMAT_VERSION = 1
PURPOSES = ("internal", "teaching", "external")
MAX_PACKAGE_BYTES = int(os.environ.get("FUNDUS_MEDIA_PACKAGE_BYTES", str(1_800_000_000)))   # below the 2 GB cloud limit
MAX_ORIG_BYTES = 300 * 1024 * 1024        # larger video originals stay home (the 1080p copy travels)
DEBOUNCE_SECONDS = int(os.environ.get("FUNDUS_MEDIA_SYNC_DEBOUNCE", "600"))
MIN_INTERVAL_SECONDS = int(os.environ.get("FUNDUS_MEDIA_SYNC_INTERVAL", "1800"))
META_FIELDS = ("title", "note", "caption_de", "caption_en", "alt_de", "alt_en", "interpretation", "people_count", "taken_at",
               "place", "camera", "width", "height", "orientation", "dhash", "orig_name", "duration", "fps", "status", "annotation")
RIGHT_FIELDS = ("consent", "usage", "faces", "audio")
DERIVED = ("thumb.jpg", "view.jpg", "slide.jpg")
MEMBER = re.compile(r"media/([0-9a-f]{64})\.(thumb\.jpg|view\.jpg|slide\.jpg|sheet\.jpg|video\.mp4|orig\.[a-z0-9]{2,5})")
RESTRICT_LABELS = {r: i18n.lazy(f"media_share.restrict.{r}") for r in ("usage_internal", "usage_teaching", "people_no_consent",
                                                                       "consent_unknown", "speech_no_consent", "received")}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _age(ts: str | None) -> float:
    """Seconds since a UTC 'YYYY-MM-DD HH:MM:SS' timestamp (inf for none)."""
    if not ts:
        return float("inf")
    try:
        t = datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - t).total_seconds()


# ------------------------------------------------------------------ sender: what a folder holds
def folder_gid(store: Store, gid: int) -> str:
    """World-unique id of an own folder (uuid4, assigned on first share)."""
    r = store.db.execute("SELECT share_gid FROM photo_group WHERE id = ?", (int(gid),)).fetchone()
    if r is None:
        raise UserLookupError("media_share.folder_not_found", gid=gid)
    if r[0]:
        return r[0]
    store.db.execute("UPDATE photo_group SET share_gid = ? WHERE id = ? AND share_gid IS NULL", (str(uuid.uuid4()), int(gid)))
    store.db.commit()
    return store.db.execute("SELECT share_gid FROM photo_group WHERE id = ?", (int(gid),)).fetchone()[0]


def _shareable_folder(store: Store, gid: int):
    g = ph._group(store, gid)
    if g["kind"] != "album":
        raise UserError("media_share.folders_only")
    if g["received_from"]:
        raise UserPermissionError("media_share.received_no_reshare", title=g['title'], sender=g['received_from'])
    return g


def _folders(store: Store, root: int) -> list[dict]:
    """The folder tree below root (parents first) with world-unique ids."""
    ids = ph.subtree_ids(store, root)
    rows = {r["id"]: r for r in store.db.execute(f"SELECT id, parent_id, title, description FROM photo_group WHERE id IN "
                                                 f"({','.join('?' * len(ids))})", ids)}
    out = []
    for i in ids:                               # subtree_ids is breadth-first from the root: parents come first
        r = rows[i]
        out.append({"id": i, "gid": folder_gid(store, i), "parent_gid": None if i == root else folder_gid(store, r["parent_id"]),
                    "title": r["title"], "description": r["description"]})
    return out


def _rights(p) -> dict:
    return {**{k: p[k] for k in RIGHT_FIELDS}, "credit": p["credit"] or ph.DEFAULT_CREDIT}


def _entry(store: Store, p, folder_gids: list[str], tags: list) -> dict:
    meta = {k: p[k] for k in META_FIELDS}
    try:
        meta["annotation"] = json.loads(p["annotation"] or "{}")
    except ValueError:
        meta["annotation"] = {}
    e = {"sha": p["sha"], "media": p["media"] or "photo", "ext": p["ext"], "meta": meta, "rights": _rights(p),
         "folders": sorted(folder_gids),
         "tags": sorted([{"dim": t["dim"], "value": t["value"], "source": t["source"], "state": t["state"]}
                         for t in tags if t["state"] != "rejected"], key=lambda t: (t["dim"], t["value"]))}
    e["meta_hash"] = hashlib.sha256(json.dumps({k: e[k] for k in ("meta", "rights", "folders", "tags")}, sort_keys=True,
                                               ensure_ascii=False, default=str).encode()).hexdigest()
    return e


def members(store: Store, root: int, purpose: str = "internal") -> dict:
    """What the share of this folder holds now: {folders, items: {sha: entry}, excluded: n (not cleared for the purpose),
    refused: n (consent 'no' – never shared)}."""
    if purpose not in PURPOSES:
        raise UserError("media_share.purpose", purposes=PURPOSES)
    folders = _folders(store, root)
    gid_of = {f["id"]: f["gid"] for f in folders}
    ids = list(gid_of)
    q = (f"SELECT p.*, i.group_id AS fid FROM photo p JOIN photo_group_item i ON i.photo_id = p.id "
         f"WHERE i.group_id IN ({','.join('?' * len(ids))}) AND i.removed_by_sender_at IS NULL AND p.removed_at IS NULL")
    rows, where_in = {}, {}
    excluded, refused = set(), set()
    for r in store.db.execute(q + f" AND {ph.cleared_sql(purpose)}", ids):
        rows[r["sha"]] = r
        where_in.setdefault(r["sha"], set()).add(gid_of[r["fid"]])
    for r in store.db.execute(q, ids):
        if r["sha"] not in rows:
            (refused if r["consent"] == "no" else excluded).add(r["sha"])
    tags = ph._tag_rows(store, [r["id"] for r in rows.values()])
    items = {sha: _entry(store, r, list(where_in[sha]), tags[r["id"]]) for sha, r in rows.items()}
    for sha, e in items.items():
        e["_row"] = rows[sha]
    return {"folders": folders, "items": items, "excluded": len(excluded), "refused": len(refused)}


def _tree_hash(folders: list[dict]) -> str:
    return hashlib.sha256(json.dumps([{k: f[k] for k in ("gid", "parent_gid", "title", "description")} for f in folders],
                                     ensure_ascii=False).encode()).hexdigest()


def _restrictions(p) -> list[str]:
    out = []
    if p["usage"] == "internal":
        out.append("usage_internal")
    elif p["usage"] == "teaching":
        out.append("usage_teaching")
    if p["faces"] != "no" and p["consent"] != "yes":
        out.append("people_no_consent" if p["faces"] == "yes" else "consent_unknown")
    if (p["media"] or "photo") == "video" and p["audio"] in ("speech", "unknown") and p["consent"] != "yes":
        out.append("speech_no_consent")
    if p["received_from"]:
        out.append("received")
    return out


def check(store: Store, folder, purpose: str = "internal") -> dict:
    """Before sharing: how many media would go, which have restricted rights (they need confirm_rights), how many are not
    cleared for the purpose (stay home) and how many have refused consent (never shared)."""
    gid = ph.group_id(store, folder, "album")
    g = _shareable_folder(store, gid)
    m = members(store, gid, purpose)
    restricted = []
    for e in m["items"].values():
        rs = _restrictions(e["_row"])
        if rs:
            p = e["_row"]
            restricted.append({"ref": ph.ref_of(p), "title": p["title"] or p["caption_de"] or p["orig_name"], "reasons": rs,
                               "labels": [str(RESTRICT_LABELS[r]) for r in rs], "thumb_url": ph.url(p["sha"], "thumb")})
    size = sum(_files_size(store, e) for e in m["items"].values())
    return {"folder": {"id": g["id"], "title": g["title"], "path": " / ".join(x["title"] for x in ph.folder_path(store, gid))},
            "purpose": purpose, "count": len(m["items"]), "folders": len(m["folders"]), "bytes": size,
            "restricted": restricted, "restricted_count": len(restricted), "excluded_by_purpose": m["excluded"],
            "refused_consent": m["refused"]}


# ------------------------------------------------------------------ files of an item
def _files(store: Store, e: dict) -> dict[str, Path]:
    """Package member name -> local file for one item (originals of videos only up to MAX_ORIG_BYTES)."""
    sha, out = e["sha"], {}
    names = list(DERIVED) + (["sheet.jpg", "video.mp4"] if e["media"] == "video" else [])
    for n in names:
        p = ph.file_path(store, sha, n)
        if p.is_file():
            out[f"media/{sha}.{n}"] = p
    o = ph.file_path(store, sha, f"orig.{e['ext']}")
    if o.is_file() and (e["media"] != "video" or o.stat().st_size <= MAX_ORIG_BYTES):
        out[f"media/{sha}.orig.{e['ext']}"] = o
    return out


def _files_size(store: Store, e: dict) -> int:
    return sum(p.stat().st_size for p in _files(store, e).values())


# ------------------------------------------------------------------ shares (subscriptions)
def _share_row(store: Store, sid: int):
    r = store.db.execute("SELECT * FROM media_share WHERE id = ?", (int(sid),)).fetchone()
    if r is None:
        raise UserLookupError("media_share.share_not_found", sid=sid)
    return r


def _share_out(store: Store, r, with_pending: bool = False) -> dict:
    g = store.db.execute("SELECT id, title FROM photo_group WHERE id = ?", (r["group_id"],)).fetchone()
    out = {"id": r["id"], "folder": {"id": r["group_id"], "title": g["title"] if g else None,
                                     "path": " / ".join(x["title"] for x in ph.folder_path(store, r["group_id"]))},
           "recipients": json.loads(r["recipients"] or "[]"), "purpose": r["purpose"], "state": r["state"],
           "created_at": r["created_at"], "created_by": r["created_by"], "last_sent_at": r["last_sent_at"],
           "last_error": r["last_error"], "packages": r["packages"],
           "sent": store.db.execute("SELECT COUNT(*) FROM media_share_item WHERE share_id = ? AND state = 'sent'", (r["id"],)).fetchone()[0]}
    if with_pending and r["state"] == "active":
        try:
            pl = plan(store, r["id"])
            out["pending"] = {"new": len(pl["new"]), "changed": len(pl["changed"]), "removed": len(pl["removed"]),
                              "tree_changed": pl["tree_changed"]}
        except LookupError:
            out["pending"] = None
    return out


def shares(store: Store, folder=None, state: str | None = "active") -> dict:
    """Own shares (subscriptions) with what is waiting to go out."""
    q, a = "SELECT * FROM media_share WHERE 1", []
    if folder not in (None, ""):
        q += " AND group_id = ?"
        a.append(ph.group_id(store, folder, "album"))
    if state:
        q += " AND state = ?"
        a.append(state)
    return {"shares": [_share_out(store, r, with_pending=True) for r in store.db.execute(q + " ORDER BY id DESC", a)]}


def create(store: Store, folder, recipients: list[str], purpose: str = "internal", confirm_rights: bool = False,
           actor: str = "portal") -> dict:
    """Start sharing a folder with recipients (Fundus Cloud emails). Media with restricted rights need confirm_rights=True
    (otherwise returns needs_confirmation with the check). A second share of the same folder and purpose adds the
    recipients to the existing one. Sending happens in sync()."""
    if purpose not in PURPOSES:
        raise UserError("media_share.purpose", purposes=PURPOSES)
    emails = list(dict.fromkeys(str(e).strip().lower() for e in recipients or [] if str(e).strip()))
    if not emails:
        raise UserError("media_share.recipients_missing")
    rep = check(store, folder, purpose)
    if rep["restricted_count"] and not confirm_rights:
        return {"needs_confirmation": True, **rep}
    gid = rep["folder"]["id"]
    folder_gid(store, gid)
    old = store.db.execute("SELECT * FROM media_share WHERE group_id = ? AND purpose = ? AND state = 'active'", (gid, purpose)).fetchone()
    with store.batch(store.actor):
        if old:
            have = json.loads(old["recipients"] or "[]")
            added = [e for e in emails if e not in have]
            if added:
                # new recipients need everything: a separate share keeps the "already sent" state per recipient group
                sid = store.db.execute("INSERT INTO media_share(group_id, recipients, purpose, confirmed_rights, created_by) "
                                       "VALUES (?,?,?,?,?)", (gid, json.dumps(added), purpose, int(bool(confirm_rights)), actor)).lastrowid
            else:
                sid = old["id"]
        else:
            sid = store.db.execute("INSERT INTO media_share(group_id, recipients, purpose, confirmed_rights, created_by) VALUES (?,?,?,?,?)",
                                   (gid, json.dumps(emails), purpose, int(bool(confirm_rights)), actor)).lastrowid
        store.log("media_share", sid, "insert", {"folder": gid, "recipients": emails, "purpose": purpose})
    return {**_share_out(store, _share_row(store, sid), with_pending=True), "check": rep}


def stop(store: Store, sid: int, actor: str = "portal") -> dict:
    """Stop a share: nothing more is sent; the recipients keep what they have."""
    _share_row(store, sid)
    with store.batch(store.actor):
        store.db.execute("UPDATE media_share SET state = 'stopped' WHERE id = ?", (int(sid),))
        store.log("media_share", int(sid), "update", {"state": "stopped"})
    return _share_out(store, _share_row(store, sid))


def plan(store: Store, sid: int) -> dict:
    """What the next sync of a share would send: new (with files), changed (metadata only), removed, tree_changed."""
    r = _share_row(store, sid)
    m = members(store, r["group_id"], r["purpose"])
    sent = {x["sha"]: x for x in store.db.execute("SELECT sha, state, meta_hash FROM media_share_item WHERE share_id = ?", (r["id"],))}
    new = [s for s in m["items"] if s not in sent or sent[s]["state"] == "removed"]
    changed = [s for s, e in m["items"].items() if s in sent and sent[s]["state"] == "sent" and sent[s]["meta_hash"] != e["meta_hash"]]
    removed = [s for s, x in sent.items() if x["state"] == "sent" and s not in m["items"]]
    th = _tree_hash(m["folders"])
    return {"share": r, "members": m, "new": new, "changed": changed, "removed": removed, "tree_hash": th,
            "tree_changed": th != r["tree_hash"]}


def _last_change(store: Store, root: int) -> str | None:
    ids = ph.subtree_ids(store, root)
    ph_in = ",".join("?" * len(ids))
    r = store.db.execute(f"SELECT max(t) FROM (SELECT max(i.added_at) t FROM photo_group_item i WHERE i.group_id IN ({ph_in}) "
                         f"UNION ALL SELECT max(p.updated_at) FROM photo p JOIN photo_group_item i ON i.photo_id = p.id "
                         f"WHERE i.group_id IN ({ph_in}))", ids + ids).fetchone()
    return r[0] if r else None


def _manifest(store: Store, r, folders: list[dict], items: list[dict], removed: list[str], part: int, parts: int) -> dict:
    from fundus import package
    root = store.db.execute("SELECT title, description FROM photo_group WHERE id = ?", (r["group_id"],)).fetchone()
    return {"format": FORMAT, "format_version": FORMAT_VERSION, "package_id": str(uuid.uuid4()), "created_at": _now(),
            "sender": {"name": package.sender_name(store)},
            "title": root["title"],
            "share": {"gid": folder_gid(store, r["group_id"]), "title": root["title"], "purpose": r["purpose"], "part": part,
                      "parts": parts},
            "folders": [{k: f[k] for k in ("gid", "parent_gid", "title", "description")} for f in folders],
            "items": [{k: v for k, v in e.items() if not k.startswith("_")} for e in items], "removed": removed}


def build(store: Store, sid: int, out_dir, plan_: dict | None = None) -> list[dict]:
    """Write the packages for the pending changes of a share into out_dir: [{path, manifest, shas, removed}] (empty when
    nothing is pending). New media with files are split into parts below MAX_PACKAGE_BYTES; the first part also carries
    the metadata updates and removals."""
    pl = plan_ or plan(store, sid)
    r, m = pl["share"], pl["members"]
    if not (pl["new"] or pl["changed"] or pl["removed"] or pl["tree_changed"]):
        return []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    groups_, cur, cur_size = [], [], 0
    for sha in pl["new"]:
        e = m["items"][sha]
        size = _files_size(store, e)
        if cur and cur_size + size > MAX_PACKAGE_BYTES:
            groups_.append(cur)
            cur, cur_size = [], 0
        cur.append(sha)
        cur_size += size
    if cur or not groups_:
        groups_.append(cur)
    out = []
    for n, shas in enumerate(groups_, 1):
        items = [{**m["items"][s], "files": sorted(_files(store, m["items"][s]))} for s in shas]
        if n == 1:
            items += [{**m["items"][s], "files": []} for s in pl["changed"]]
        removed = pl["removed"] if n == 1 else []
        man = _manifest(store, r, m["folders"], items, removed, n, len(groups_))
        path = out_dir / f"media-{r['id']}-{n}.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as z:
            z.writestr("manifest.json", json.dumps(man, ensure_ascii=False, default=str))
            for e in items:
                for name, src in _files(store, m["items"][e["sha"]]).items() if e["files"] else ():
                    z.write(src, name)
        out.append({"path": str(path), "manifest": man, "shas": [e["sha"] for e in items], "removed": removed,
                    "hashes": {e["sha"]: e["meta_hash"] for e in items}})
    return out


def _cloud_send(store: Store, path: str, manifest: dict, recipients: list[str], progress=None) -> dict:
    from fundus import cloud
    return cloud.send_file(store, path, recipients, manifest.get("title"), len(manifest.get("items") or []), kind="media",
                           progress=progress)


def sync(store: Store, sid: int, send=None, progress=None) -> dict:
    """Send what is pending for one share now. send(path, manifest, recipients, progress) -> {package_id, …} – default:
    Fundus Cloud (fundus.cloud.send_file). The state advances per part, so an interrupted sync resumes where it stopped."""
    send = send or (lambda path, man, rec, prog=None: _cloud_send(store, path, man, rec, prog))
    r = _share_row(store, sid)
    if r["state"] != "active":
        raise UserError("media_share.share_ended")
    rec = json.loads(r["recipients"] or "[]")
    pl = plan(store, sid)
    res = {"share": r["id"], "new": len(pl["new"]), "changed": len(pl["changed"]), "removed": len(pl["removed"]),
           "tree_changed": pl["tree_changed"], "packages": []}
    with tempfile.TemporaryDirectory(prefix="fundus-media-") as tmp:
        try:
            for part in build(store, sid, tmp, pl):
                sent = send(part["path"], part["manifest"], rec, progress)
                with store.batch(store.actor):
                    store.db.executemany("INSERT INTO media_share_item(share_id, sha, state, meta_hash, sent_at) VALUES (?,?,'sent',?,?) "
                                         "ON CONFLICT(share_id, sha) DO UPDATE SET state = 'sent', meta_hash = excluded.meta_hash, "
                                         "sent_at = excluded.sent_at", [(r["id"], s, part["hashes"][s], _now()) for s in part["shas"]])
                    store.db.executemany("UPDATE media_share_item SET state = 'removed', sent_at = ? WHERE share_id = ? AND sha = ?",
                                         [(_now(), r["id"], s) for s in part["removed"]])
                    store.db.execute("UPDATE media_share SET last_sent_at = ?, last_package = ?, last_error = NULL, tree_hash = ?, "
                                     "packages = packages + 1 WHERE id = ?",
                                     (_now(), (sent or {}).get("package_id") or part["manifest"]["package_id"], pl["tree_hash"], r["id"]))
                    store.log("media_share", r["id"], "update", {"sent": len(part["shas"]), "removed": len(part["removed"]),
                                                                 "package": (sent or {}).get("package_id")})
                res["packages"].append({"package_id": (sent or {}).get("package_id"), "items": len(part["shas"]),
                                        "removed": len(part["removed"]), "bytes": os.path.getsize(part["path"])})
        except Exception as e:
            store.db.rollback()
            store.db.execute("UPDATE media_share SET last_error = ? WHERE id = ?", (f"{type(e).__name__}: {e}"[:500], r["id"]))
            store.db.commit()
            raise
    return res


def sync_due(store: Store, send=None, force: bool = False) -> dict:
    """Send pending changes of every active share whose folder has been quiet for DEBOUNCE_SECONDS and that has not sent in
    the last MIN_INTERVAL_SECONDS (force: now). Called by the server's cloud poller; errors stay on the share."""
    out = {"synced": [], "waiting": [], "errors": []}
    for r in store.db.execute("SELECT * FROM media_share WHERE state = 'active' ORDER BY id").fetchall():
        try:
            pl = plan(store, r["id"])
        except LookupError:
            continue
        if not (pl["new"] or pl["changed"] or pl["removed"] or pl["tree_changed"]):
            continue
        if not force and r["last_sent_at"] and (_age(_last_change(store, r["group_id"])) < DEBOUNCE_SECONDS
                                                or _age(r["last_sent_at"]) < MIN_INTERVAL_SECONDS):
            out["waiting"].append(r["id"])
            continue
        try:
            out["synced"].append(sync(store, r["id"], send=send))
        except Exception as e:      # noqa: BLE001 – one share must not stop the others
            out["errors"].append({"share": r["id"], "error": f"{type(e).__name__}: {e}"[:300]})
    return out


# ------------------------------------------------------------------ recipient
def read_manifest(z: zipfile.ZipFile) -> dict:
    try:
        man = json.loads(z.read("manifest.json").decode("utf-8"))
    except KeyError:
        raise UserError("media_share.no_manifest")
    if man.get("format") != FORMAT:
        raise UserError("media_share.bad_format")
    if int(man.get("format_version") or 0) > FORMAT_VERSION:
        raise UserError("media_share.format_newer", version=man.get('format_version'))
    return man


def _received_folder(store: Store, sender: str, f: dict, parent_id: int | None, root_title: str | None, now: str) -> int:
    row = store.db.execute("SELECT id, title, parent_id FROM photo_group WHERE received_from = ? AND share_gid = ?",
                           (sender, f["gid"])).fetchone()
    title = root_title or f["title"]
    if row is None:
        return ph.create_group(store, "album", title, description=f.get("description"), parent_id=parent_id,
                               _received={"share_gid": f["gid"], "received_from": sender, "received_at": now})["id"]
    if row["title"] != title or row["parent_id"] != parent_id:
        store.db.execute("UPDATE photo_group SET title = ?, parent_id = ?, description = ? WHERE id = ?",
                         (title, parent_id, f.get("description"), row["id"]))
    return row["id"]


def _insert_photo(store: Store, e: dict, sender: str, now: str, confirmed: bool = True) -> int:
    """confirmed=False (sender's fingerprint not compared yet): the sender's rights and its 'confirmed' captions and tags
    are not trusted – consent unknown, usage internal, status new, tags proposed (photos.cleared_sql excludes it from
    teaching and external use)."""
    m, rt = e["meta"], e["rights"]
    if not confirmed:
        rt = {**rt, "consent": "unknown", "usage": "internal"}
    status = m.get("status") if confirmed and m.get("status") in ("annotated", "confirmed") else "new"
    cols = {"sha": e["sha"], "ext": e["ext"], "media": e["media"] if e["media"] in ph.MEDIA else "photo",
            "source_path": f"Fundus Cloud: {sender}", "received_from": sender, "received_at": now,
            "credit": rt.get("credit"), "status": status,
            **{k: m.get(k) for k in META_FIELDS if k not in ("status", "annotation")},
            "annotation": json.dumps(m.get("annotation") or {}, ensure_ascii=False)}
    for k, allowed in (("consent", ph.CONSENT), ("usage", ph.USAGE), ("faces", ph.FACES), ("audio", ph.AUDIO)):
        v = rt.get(k)
        # unknown values never widen anything: fall back to the narrowest value
        cols[k] = v if v in allowed else {"consent": "unknown", "usage": "internal", "faces": "yes", "audio": "unknown"}[k]
    if cols["orientation"] not in ("landscape", "portrait", "square"):
        cols["orientation"] = None
    cur = store.db.execute(f"INSERT INTO photo({', '.join(cols)}) VALUES ({','.join('?' * len(cols))})", list(cols.values()))
    pid = cur.lastrowid
    store.db.executemany("INSERT OR IGNORE INTO photo_tag(photo_id, dim, value, source, state) VALUES (?,?,?,?,?)",
                         [(pid, t["dim"], t["value"], t["source"] if t.get("source") in ("own", "llm") else "llm",
                           t["state"] if confirmed and t.get("state") in ("proposed", "confirmed") else "proposed")
                          for t in e.get("tags") or [] if t.get("dim") in ph.ALL_DIMS and t.get("value")])
    return pid


def _narrow(store: Store, p, rights: dict) -> list[str]:
    """Take stricter sender rights into an existing photo; never widen. Returns the fields that changed."""
    ch = {}
    for k in RIGHT_FIELDS:
        v = rights.get(k)
        if k == "audio" and (p["media"] or "photo") != "video":
            continue
        if v in ph.RESTRICT[k] and ph.RESTRICT[k][v] > ph.RESTRICT[k].get(p[k], 0):
            ch[k] = v
    if ch:
        store.db.execute(f"UPDATE photo SET {', '.join(f'{k} = ?' for k in ch)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (*ch.values(), p["id"]))
    return sorted(ch)


def receive(store: Store, path, sender: str | None = None, sender_fingerprint: str | None = None,
            confirmed: bool = True) -> dict:
    """Take in a media package (already decrypted): check every member, file the media into this share's writable copy folder
    ("<Titel> – von <Absender>"), dedupe by sha256, keep the sender's rights (never widen), mark removals.
    confirmed=False: the sender is not confirmed (Fundus Cloud contact without confirmed_at) – new media get consent
    'unknown', usage 'internal', status 'new' and only proposed tags, whatever the sender claims."""
    p = Path(os.path.expanduser(str(path)))
    now = _now()
    with zipfile.ZipFile(p) as z:
        man = read_manifest(z)
        names = set(z.namelist())
        bad = [n for n in names if n != "manifest.json" and not MEMBER.fullmatch(n)]
        if bad:
            raise UserError("media_share.unexpected_entries", entries=', '.join(sorted(bad)[:5]))
        sender = sender or (man.get("sender") or {}).get("name") or "unbekannt"
        share = man.get("share") or {}
        if not share.get("gid"):
            raise UserError("media_share.no_share_id")
        for n in names:                             # an original must match its hash
            m = MEMBER.fullmatch(n)
            if m and m.group(2).startswith("orig."):
                h = hashlib.sha256()
                with z.open(n) as f:
                    for chunk in iter(lambda: f.read(1 << 22), b""):
                        h.update(chunk)
                if h.hexdigest() != m.group(1):
                    raise UserError("media_share.damaged", name=n)
        rs = store.db.execute("SELECT * FROM media_received_share WHERE sender = ? AND share_gid = ?", (sender, share["gid"])).fetchone()
        res = {"sender": sender, "fingerprint": sender_fingerprint, "confirmed": bool(confirmed), "title": share.get("title"),
               "new": 0, "existing": 0,
               "updated": 0, "removed": 0, "missing": [], "narrowed": [], "folder": None, "received_id": None}
        if rs and rs["state"] == "left":
            store.db.execute("UPDATE media_received_share SET last_at = ?, packages = packages + 1 WHERE id = ?", (now, rs["id"]))
            store.db.commit()
            return {**res, "left": True, "received_id": rs["id"]}
        with store.batch(store.actor):
            # folders, parents first; the root carries "– von <sender>"
            fmap: dict[str, int] = {}
            for f in man.get("folders") or []:
                parent = fmap.get(f.get("parent_gid")) if f.get("parent_gid") else None
                root_title = f"{f['title']} – von {sender}" if f["gid"] == share["gid"] else None
                fmap[f["gid"]] = _received_folder(store, sender, f, parent, root_title, now)
            root = fmap.get(share["gid"])
            if root is None:
                raise UserError("media_share.no_root")
            if rs is None:
                rid = store.db.execute("INSERT INTO media_received_share(sender, share_gid, group_id, title, purpose, last_at, packages) "
                                       "VALUES (?,?,?,?,?,?,1)", (sender, share["gid"], root, share.get("title"), share.get("purpose"),
                                                                  now)).lastrowid
            else:
                rid = rs["id"]
                store.db.execute("UPDATE media_received_share SET group_id = ?, title = ?, purpose = ?, last_at = ?, packages = packages + 1 "
                                 "WHERE id = ?", (root, share.get("title"), share.get("purpose"), now, rid))
            share_folders = [r[0] for r in store.db.execute("SELECT id FROM photo_group WHERE received_from = ? AND share_gid IS NOT NULL",
                                                            (sender,))]
            share_folders = [i for i in share_folders if i in set(ph.subtree_ids(store, root))]
            for e in man.get("items") or []:
                sha = str(e.get("sha") or "")
                if not re.fullmatch(r"[0-9a-f]{64}", sha):
                    continue
                row = store.db.execute("SELECT * FROM photo WHERE sha = ? OR raw_sha = ?", (sha, sha)).fetchone()
                if row is None:
                    files = [n for n in e.get("files") or [] if n in names]
                    if not any(n.startswith(f"media/{sha}.thumb") for n in files):
                        res["missing"].append(sha)
                        continue
                    for n in files:
                        target = ph.file_path(store, sha, n.split(".", 1)[1])
                        if not target.exists():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            tmp = target.with_name(target.name + f".tmp{os.getpid()}")
                            with z.open(n) as src, open(tmp, "wb") as dst:
                                for chunk in iter(lambda: src.read(1 << 22), b""):
                                    dst.write(chunk)
                            os.chmod(tmp, 0o644)
                            tmp.replace(target)
                    pid = _insert_photo(store, e, sender, now, confirmed=confirmed)
                    want = {fmap[g] for g in e.get("folders") or [] if g in fmap}
                    for g in want:                      # filed like the sender's folder says
                        store.db.execute("INSERT INTO photo_group_item(group_id, photo_id) VALUES (?, ?) ON CONFLICT(group_id, photo_id) "
                                         "DO UPDATE SET removed_by_sender_at = NULL", (g, pid))
                    res["new"] += 1
                else:
                    pid = row["id"]
                    nar = _narrow(store, row, e.get("rights") or {})
                    if nar:
                        res["narrowed"].append({"ref": ph.ref_of(row), "fields": nar, "own": not row["received_from"]})
                    # The copy belongs to the recipient now: captions, titles and keywords are never overwritten.
                    # Rights narrowing and folder moves follow the sender; removal marks (below) stay as today.
                    cur = set()
                    if share_folders:
                        cur = {r[0] for r in store.db.execute(
                            "SELECT group_id FROM photo_group_item WHERE photo_id = ? AND removed_by_sender_at IS NULL "
                            f"AND group_id IN ({','.join('?' * len(share_folders))})", (pid, *share_folders))}
                    want = {fmap[g] for g in e.get("folders") or [] if g in fmap}
                    if cur:  # the photo is still in the folder(s) it was received into: follow the sender's moves
                        for g in want:
                            store.db.execute("INSERT INTO photo_group_item(group_id, photo_id) VALUES (?, ?) ON CONFLICT(group_id, photo_id) "
                                             "DO UPDATE SET removed_by_sender_at = NULL", (g, pid))
                        for g in set(share_folders) - want:       # moved between the sender's subfolders
                            store.db.execute("UPDATE photo_group_item SET removed_by_sender_at = ? WHERE group_id = ? AND photo_id = ? "
                                             "AND removed_by_sender_at IS NULL", (now, g, pid))
                    if row["received_from"] == sender:
                        res["updated"] += 1
                    else:
                        res["existing"] += 1
            for sha in man.get("removed") or []:
                row = store.db.execute("SELECT id FROM photo WHERE sha = ?", (str(sha),)).fetchone()
                if row and share_folders:
                    res["removed"] += store.db.execute(
                        f"UPDATE photo_group_item SET removed_by_sender_at = ? WHERE photo_id = ? AND removed_by_sender_at IS NULL "
                        f"AND group_id IN ({','.join('?' * len(share_folders))})", (now, row["id"], *share_folders)).rowcount
            store.log("media_received_share", rid, "update", {k: res[k] for k in ("new", "existing", "updated", "removed")}
                      | {"sender": sender, "package": man.get("package_id")})
        res.update(folder=root, received_id=rid)
        return res


def received(store: Store) -> dict:
    """Shares others send me (subscriptions), with their folder."""
    rows = store.db.execute("SELECT * FROM media_received_share ORDER BY coalesce(last_at, first_at) DESC").fetchall()
    return {"received": [dict(r) for r in rows]}
