"""Mediathek folders in a team (Fundus 0.3.5, docs/v0.3.5/CONCEPT.md §11): a folder of the Mediathek belongs to a shared
project; every member adds pictures and they arrive at all the others automatically.

Same team, same project key and same post-quantum encryption as the slides (fundus.team). Register in Firestore:
    cloud_teams/<team>/folders/<folder gid>   the folder tree (gid = photo_group.share_gid, world-unique)
    cloud_teams/<team>/media/<media gid>      one entry per picture/video (gid derived from team + sha256)
No locks: pictures are added, not edited at the same time. Every change raises the head version by 1 (compare-and-set on
the document's updateTime); the newest head wins ("last change wins"). Version blobs are signed and encrypted by their
author like slide versions; version 1 of a picture carries the files (zip: entry.json + media/<sha>.*), later versions
only the description (entry.json, files stay in v1). Rights travel with every entry and are never widened at the
receiver (fundus.media_share._narrow). Removing a picture from a team folder marks the entry removed; the others take it
out of their team folder – the picture itself is never deleted.

Local mirror: team_item rows of kind 'folder' and 'media' (head_sha = hash of the description last sent/applied, so a
change is sent once and an applied version is not echoed back). The cloud poller calls sync() through team.poll.
Pictures larger than 50 MB (long videos) are not shared automatically (reported as 'too_big').
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from fundus import cloud, team, team_crypto as tc, team_db as tdb
from fundus import cloud_crypto as cc
from fundus import media_share as ms
from fundus import photos as ph
from fundus import i18n
from fundus.i18n import UserError, UserLookupError


# ---------------------------------------------------------------- helpers
def _media_gid(team_id: str, sha: str) -> str:
    return team._scoped_gid(team_id, "media", sha)


def _team_folders(store, team_id: str) -> dict[str, int]:
    """{folder gid: local photo_group id} of the team's folders that exist here."""
    gids = [i["gid"] for i in tdb.items(store, team_id, kind="folder") if i["local_state"] != "deleted"]
    if not gids:
        return {}
    rows = store.db.execute(f"SELECT share_gid, id FROM photo_group WHERE share_gid IN ({','.join('?' * len(gids))})", gids)
    return {r[0]: r[1] for r in rows}


def _folder_entry(store, gid_local: int, fgids: dict[int, str]) -> dict:
    r = store.db.execute("SELECT title, description, parent_id FROM photo_group WHERE id = ?", (gid_local,)).fetchone()
    return {"title": r["title"], "description": r["description"], "parent_gid": fgids.get(r["parent_id"])}


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _photo_entry(store, p, folder_gids: list[str]) -> dict:
    tags = store.db.execute("SELECT dim, value, source, state FROM photo_tag WHERE photo_id = ?", (p["id"],)).fetchall()
    e = ms._entry(store, p, folder_gids, tags)
    e.pop("meta_hash", None)
    return e


def _local_photos(store, folders: dict[str, int]) -> dict[str, tuple]:
    """{sha: (photo row, [folder gids])} of the pictures in the team's folders (not removed, not in the trash)."""
    if not folders:
        return {}
    by_local = {v: k for k, v in folders.items()}
    out: dict[str, tuple] = {}
    rows = store.db.execute(
        f"SELECT p.*, gi.group_id AS _g FROM photo_group_item gi JOIN photo p ON p.id = gi.photo_id WHERE gi.group_id IN "
        f"({','.join('?' * len(by_local))}) AND gi.removed_by_sender_at IS NULL", list(by_local)).fetchall()
    for r in rows:
        p, fl = out.get(r["sha"], (r, []))
        fl.append(by_local[r["_g"]])
        out[r["sha"]] = (p, fl)
    return out


# ---------------------------------------------------------------- binding a folder to a team
def share_folder(store, folder_id: int, team_id: str | None = None, project: str | None = None,
                 actor: str | None = None) -> dict:
    """Make a folder (with its subfolders) a team folder of the team that edits `project` (or team_id) and send it."""
    if not team_id:
        t = tdb.team_for_project(store, project or "")
        if not t:
            raise UserLookupError("team_media.project_not_shared", project=project)
        team_id = t["id"]
    g = ph._group(store, int(folder_id))
    if g["kind"] != "album":
        raise UserError("team_media.folders_only")
    for i in ph.subtree_ids(store, int(folder_id)):
        fg = ms.folder_gid(store, i)
        if not tdb.get_item(store, team_id, fg):
            tdb.upsert_item(store, team_id, fg, "folder", version=0, local_state="new")
    tdb.log_event(store, team_id, "sync", actor=team._actor(store, actor), detail={"team_folder": g["title"]})
    return {"team": team_id, "folder": int(folder_id), "sync": sync(store, team_id, actor=actor)}


def folders(store, team_id: str | None = None) -> dict:
    """Team folders here: [{team, gid, id, title, pictures}]."""
    out = []
    for t in tdb.list_teams(store, state="active"):
        if team_id and t["id"] != team_id:
            continue
        for fg, lid in _team_folders(store, t["id"]).items():
            r = store.db.execute("SELECT title, (SELECT count(*) FROM photo_group_item WHERE group_id = ? AND "
                                 "removed_by_sender_at IS NULL) FROM photo_group WHERE id = ?", (lid, lid)).fetchone()
            out.append({"team": t["id"], "project": t["project"], "gid": fg, "id": lid, "title": r[0], "pictures": r[1]})
    return {"folders": out}


def team_of_folder(store, folder_id: int) -> str | None:
    r = store.db.execute("SELECT share_gid FROM photo_group WHERE id = ?", (int(folder_id),)).fetchone()
    if not r or not r[0]:
        return None
    it = tdb.item_for_gid(store, r[0])
    return it["team"] if it and it["kind"] == "folder" and it["local_state"] != "deleted" else None


# ---------------------------------------------------------------- sync
def sync(store, team_id: str | None = None, actor: str | None = None) -> dict:
    """Pull the others' changes, then push mine – for one team or every active team."""
    res = {"teams": [], "errors": []}
    for t in tdb.list_teams(store, state="active"):
        if team_id and t["id"] != team_id:
            continue
        try:
            res["teams"].append(_sync_team(store, t, actor))
        except (cloud.CloudError, team.TeamError, PermissionError, LookupError, cc.CryptoError) as e:
            res["errors"].append({"team": t["id"], "error": str(e)})
    return res


def _sync_team(store, t: dict, actor) -> dict:
    team_id = t["id"]
    opener = team._open_team_owner_tolerant if t.get("role") == "owner" else team._open_team
    cdir, sess, ident, d, ut, keys, meta, peers = opener(store, team_id)
    epoch = int(d["epoch"])
    out = {"team": team_id, "pulled": [], "pushed": [], "removed": [], "too_big": [], "errors": []}
    with team._apply_ctx():
        _pull(store, sess, ident, team_id, keys, peers, out)
    _push(store, sess, ident, team_id, keys[epoch], epoch, out)
    return out


def _download(sess, team_id, gid, head, keys, peers, tmp: Path) -> tuple[Path, dict]:
    author = team._verify_head(team_id, gid, head, peers)
    ep = int(head["epoch"])
    if ep not in keys:
        raise team.TeamUserError("team_media.epoch_key_missing", ep=ep)
    enc, plain = tmp / f"{gid}.bin", tmp / f"{gid}.plain"
    sess.download(head["path"], enc)
    hdr = tc.decrypt_version(enc, plain, keys[ep], author, team=team_id, gid=gid, version=int(head["version"]), epoch=ep)
    return plain, hdr


def _pull(store, sess, ident, team_id, keys, peers, out) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="team-media-"))
    try:
        # folders first, parents before children (a parent may arrive in the same round)
        fdocs = sess.list(f"cloud_teams/{team_id}/folders")
        pending = [x for x in fdocs if int((x.get("head") or {}).get("version") or 0) > int((tdb.get_item(store, team_id, x["_id"]) or {}).get("version") or 0)]
        for _ in range(len(pending) + 1):
            if not pending:
                break
            rest = []
            for doc in pending:
                try:
                    if not _apply_folder(store, sess, team_id, doc, keys, peers, tmp, out):
                        rest.append(doc)
                except (cc.CryptoError, team.TeamError, ValueError, LookupError, cloud.CloudError) as e:
                    out["errors"].append({"gid": doc["_id"], "error": str(e)})
            if len(rest) == len(pending):
                for doc in rest:
                    out["errors"].append({"gid": doc["_id"], "error": i18n.tr("team_media.parent_missing")})
                break
            pending = rest
        folders_ = _team_folders(store, team_id)
        for doc in sess.list(f"cloud_teams/{team_id}/media"):
            gid = doc["_id"]
            it = tdb.get_item(store, team_id, gid)
            hv = int((doc.get("head") or {}).get("version") or 0)
            if it and hv <= int(it["version"] or 0):
                continue
            try:
                _apply_media(store, sess, ident, team_id, doc, keys, peers, folders_, tmp, out)
            except (cc.CryptoError, team.TeamError, ValueError, LookupError, cloud.CloudError, zipfile.BadZipFile) as e:
                out["errors"].append({"gid": gid, "error": str(e)})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _apply_folder(store, sess, team_id, doc, keys, peers, tmp, out) -> bool:
    gid, head = doc["_id"], doc["head"]
    plain, hdr = _download(sess, team_id, gid, head, keys, peers, tmp)
    if hdr.get("kind") != "folder":
        raise cc.CryptoUserError("team_media.kind_mismatch")
    e = json.loads(plain.read_text(encoding="utf-8"))
    parent = None
    if e.get("parent_gid"):
        parent = store.db.execute("SELECT id FROM photo_group WHERE share_gid = ?", (e["parent_gid"],)).fetchone()
        if parent is None:
            return False                         # parent not here yet: next pass
        parent = parent[0]
    row = store.db.execute("SELECT id FROM photo_group WHERE share_gid = ?", (gid,)).fetchone()
    removed = bool(doc.get("removed"))
    with store.batch(store.actor):
        if row is None and not removed:
            lid = ph.create_group(store, "album", e.get("title") or "Team-Ordner", description=e.get("description"),
                                  parent_id=parent)["id"]
            store.db.execute("UPDATE photo_group SET share_gid = ? WHERE id = ?", (gid, lid))
        elif row is not None:
            store.db.execute("UPDATE photo_group SET title = ?, description = ?, parent_id = ? WHERE id = ?",
                             (e.get("title") or "Team-Ordner", e.get("description"), parent, row[0]))
    tdb.upsert_item(store, team_id, gid, "folder", version=int(head["version"]), head_sha=_hash(e),
                    head_author=head["author_uid"], local_state="deleted" if removed else "clean", synced_at=tdb.now())
    out["pulled"].append({"gid": gid, "kind": "folder", "title": e.get("title")})
    return True


def _write_member(z: zipfile.ZipFile, name: str, sha: str, store) -> None:
    target = ph.file_path(store, sha, name.split(".", 1)[1])
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".tmp{os.getpid()}")
    with z.open(name) as src, open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 22)
    os.chmod(tmp, 0o644)
    tmp.replace(target)


def _take_files(store, zpath: Path, sha: str) -> list[str]:
    with zipfile.ZipFile(zpath) as z:
        names = [n for n in z.namelist() if n != "entry.json"]
        bad = [n for n in names if not (ms.MEMBER.fullmatch(n) and ms.MEMBER.fullmatch(n).group(1) == sha)]
        if bad:
            raise UserError("team_media.unexpected_files", files=', '.join(bad[:3]))
        for n in names:
            if ms.MEMBER.fullmatch(n).group(2).startswith("orig."):
                h = hashlib.sha256()
                with z.open(n) as f:
                    for chunk in iter(lambda: f.read(1 << 22), b""):
                        h.update(chunk)
                if h.hexdigest() != sha:
                    raise UserError("team_media.damaged", name=n)
        if not any(".thumb." in n for n in names):
            raise UserError("team_media.no_preview")
        for n in names:
            _write_member(z, n, sha, store)
        return names


def _apply_media(store, sess, ident, team_id, doc, keys, peers, folders_, tmp, out) -> None:
    gid, head = doc["_id"], doc["head"]
    plain, hdr = _download(sess, team_id, gid, head, keys, peers, tmp)
    if hdr.get("kind") != "media":
        raise cc.CryptoUserError("team_media.kind_mismatch")
    files_zip = None
    if zipfile.is_zipfile(plain):
        files_zip = plain
        with zipfile.ZipFile(plain) as z:
            e = json.loads(z.read("entry.json").decode("utf-8"))
    else:
        e = json.loads(plain.read_text(encoding="utf-8"))
    sha = str(e.get("sha") or "")
    if len(sha) != 64 or _media_gid(team_id, sha) != gid:
        raise cc.CryptoUserError("team_media.id_mismatch")
    email = peers.emails.get(head["author_uid"]) or ("du" if head["author_uid"] == ident["uid"] else "?")
    row = store.db.execute("SELECT * FROM photo WHERE sha = ? OR raw_sha = ?", (sha, sha)).fetchone()
    removed = bool(doc.get("removed"))
    now = ms._now()
    if row is None and removed:
        tdb.upsert_item(store, team_id, gid, "media", version=int(head["version"]), local_state="deleted", synced_at=tdb.now())
        return
    if row is None:
        if files_zip is None:                    # files are in version 1, signed by whoever added the picture
            enc, files_zip = tmp / f"{gid}-v1.bin", tmp / f"{gid}-v1.plain"
            sess.download(f"cloud_teams/{team_id}/{gid}/v1.bin", enc)
            h1 = tc.read_version_header(enc)[0]   # epoch and author are covered by the signature checked next
            ep1 = int(h1.get("epoch") or 0)
            if ep1 not in keys:
                raise team.TeamUserError("team_media.epoch_key_missing", ep=ep1)
            tc.decrypt_version(enc, files_zip, keys[ep1], peers.pub(str(h1.get("author_uid"))), team=team_id, gid=gid,
                               version=1, epoch=ep1)
            if not zipfile.is_zipfile(files_zip):
                raise cc.CryptoUserError("team_media.first_version_empty")
        _take_files(store, files_zip, sha)
    here = sorted(g for g in e.get("folders") or [] if g in folders_)
    fl = [folders_[g] for g in here]
    with store.batch(store.actor):
        if row is None:
            pid = ms._insert_photo(store, e, email, now)
            out["pulled"].append({"gid": gid, "kind": "media", "sha": sha[:12], "from": email, "new": True})
        else:
            pid = row["id"]
            ms._narrow(store, row, e.get("rights") or {})
            m = e.get("meta") or {}
            store.db.execute("UPDATE photo SET title = coalesce(?, title), note = coalesce(?, note), caption_de = coalesce(?, caption_de), "
                             "caption_en = coalesce(?, caption_en), alt_de = coalesce(?, alt_de), alt_en = coalesce(?, alt_en), "
                             "place = coalesce(?, place) WHERE id = ?",
                             (m.get("title"), m.get("note"), m.get("caption_de"), m.get("caption_en"), m.get("alt_de"),
                              m.get("alt_en"), m.get("place"), pid))
            store.db.executemany("INSERT OR IGNORE INTO photo_tag(photo_id, dim, value, source, state) VALUES (?,?,?,?,?)",
                                 [(pid, t["dim"], t["value"], t["source"] if t.get("source") in ("own", "llm") else "llm",
                                   t["state"] if t.get("state") in ("proposed", "confirmed") else "proposed")
                                  for t in e.get("tags") or [] if t.get("dim") in ph.ALL_DIMS and t.get("value")])
            out["pulled"].append({"gid": gid, "kind": "media", "sha": sha[:12], "from": email, "new": False})
        team_local = list(folders_.values())
        if removed:
            if team_local:
                store.db.execute(f"DELETE FROM photo_group_item WHERE photo_id = ? AND group_id IN ({','.join('?' * len(team_local))})",
                                 (pid, *team_local))
            out["removed"].append(gid)
        else:
            for g in fl:
                store.db.execute("INSERT INTO photo_group_item(group_id, photo_id) VALUES (?, ?) ON CONFLICT(group_id, photo_id) "
                                 "DO UPDATE SET removed_by_sender_at = NULL", (g, pid))
            for g in set(team_local) - set(fl):  # moved between team folders
                store.db.execute("DELETE FROM photo_group_item WHERE group_id = ? AND photo_id = ?", (g, pid))
    # what I have now is what the register says: remember its hash so the next push does not send it back
    p = store.db.execute("SELECT * FROM photo WHERE id = ?", (pid,)).fetchone()
    mine = _photo_entry(store, p, here)
    tdb.upsert_item(store, team_id, gid, "media", version=int(head["version"]), head_sha=None if removed else _hash(mine),
                    head_author=head["author_uid"], local_state="deleted" if removed else "clean",
                    new_from=None if head["author_uid"] == ident["uid"] else email, synced_at=tdb.now())


def _cas_write(sess, path: str, doc: dict, data: dict, mask: list[str], ut: str | None) -> bool:
    try:
        if doc is None:
            sess.put(path, data, must_exist=False)
        else:
            sess.put(path, data, mask=mask, update_time=ut)
        return True
    except cloud.HttpError as e:
        if e.code in (400, 409, 412):            # someone else was faster: the next round pulls first
            return False
        raise


def _push_entry(store, sess, ident, team_id, key, epoch, gid, kind, payload: Path, entry_hash: str, removed: bool,
                tmp: Path, out, extra_meta: dict | None = None) -> None:
    path = f"cloud_teams/{team_id}/{kind if kind == 'media' else 'folders'}/{gid}"
    doc, ut = sess.get_doc(path)
    v = int((doc or {}).get("head", {}).get("version") or 0) + 1
    it = tdb.get_item(store, team_id, gid)
    if doc and int(doc["head"]["version"]) > int((it or {}).get("version") or 0):
        return                                   # a newer head of someone else: pull it first (next round)
    up = team._upload_version(sess, ident, key, team_id, gid, v, epoch, kind, payload, tmp)
    meta_enc = tc.encrypt_meta(key, team_id, gid, {"v": v, **(extra_meta or {})})
    if doc is None:
        data = {"kind": kind, "head": up["head"], "removed": False, "meta_enc": meta_enc, "created_by": ident["uid"]}
    else:
        data = {"head": up["head"], "removed": removed, "meta_enc": meta_enc}
    if not _cas_write(sess, path, doc, data, ["head", "removed", "meta_enc"], ut):
        return
    tdb.upsert_item(store, team_id, gid, kind, version=v, head_sha=entry_hash, head_author=ident["uid"],
                    local_state="deleted" if removed else "clean", synced_at=tdb.now())
    out["removed" if removed else "pushed"].append({"gid": gid, "kind": kind, "version": v})


def _push(store, sess, ident, team_id, key, epoch, out) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="team-media-up-"))
    try:
        folders_ = _team_folders(store, team_id)
        fgids = {v: k for k, v in folders_.items()}
        # parents first: a folder whose parent is in the team
        for fg, lid in sorted(folders_.items(), key=lambda kv: len(ph.subtree_ids(store, kv[1])), reverse=True):
            e = _folder_entry(store, lid, fgids)
            it = tdb.get_item(store, team_id, fg)
            if it and it.get("head_sha") == _hash(e) and int(it["version"] or 0) > 0:
                continue
            f = tmp / f"{fg}.json"
            team._write_json(f, e)
            try:
                _push_entry(store, sess, ident, team_id, key, epoch, fg, "folder", f, _hash(e), False, tmp, out)
            except (team.TeamError, cloud.CloudError) as ex:
                out["errors"].append({"gid": fg, "error": str(ex)})
        local = _local_photos(store, folders_)
        seen = set()
        for sha, (p, fl) in local.items():
            gid = _media_gid(team_id, sha)
            seen.add(gid)
            e = _photo_entry(store, p, sorted(fl))
            h = _hash(e)
            it = tdb.get_item(store, team_id, gid)
            if it and it.get("head_sha") == h and it["local_state"] != "deleted":
                continue
            try:
                if not it or not int(it["version"] or 0):
                    files = ms._files(store, e)
                    if sum(x.stat().st_size for x in files.values()) > team.MAX_VERSION_BYTES - 1_000_000:
                        out["too_big"].append(sha[:12])
                        continue
                    z = tmp / f"{gid}.zip"
                    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
                        zf.writestr("entry.json", json.dumps(e, ensure_ascii=False, sort_keys=True, default=str))
                        for name, src in files.items():
                            zf.write(src, name)
                    _push_entry(store, sess, ident, team_id, key, epoch, gid, "media", z, h, False, tmp, out)
                else:                            # description only; the files stay in version 1
                    f = tmp / f"{gid}.json"
                    team._write_json(f, e)
                    _push_entry(store, sess, ident, team_id, key, epoch, gid, "media", f, h, False, tmp, out)
            except (team.TeamError, cloud.CloudError) as ex:
                out["errors"].append({"gid": gid, "error": str(ex)})
        # pictures taken out of the team folders here: mark removed (once)
        for it in tdb.items(store, team_id, kind="media"):
            if it["gid"] in seen or it["local_state"] == "deleted" or not int(it["version"] or 0):
                continue
            sha = _sha_of(store, team_id, it["gid"])
            if not sha:
                continue
            f = tmp / f"{it['gid']}.json"
            team._write_json(f, {"sha": sha, "removed": True})
            try:
                _push_entry(store, sess, ident, team_id, key, epoch, it["gid"], "media", f, "", True, tmp, out)
            except (team.TeamError, cloud.CloudError) as ex:
                out["errors"].append({"gid": it["gid"], "error": str(ex)})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _sha_of(store, team_id: str, gid: str) -> str | None:
    """The picture behind a media gid (gids are derived from team + sha256)."""
    for (sha,) in store.db.execute("SELECT sha FROM photo"):
        if _media_gid(team_id, sha) == gid:
            return sha
    return None
