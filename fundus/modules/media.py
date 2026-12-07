"""Media module (0.3.1 WP-3): the media archive (photos and videos) – the MCP tools fundus_photo_search /
fundus_photo (action='import' covers the old fundus_photo_import, which stays as a plain function) with their
implementation functions, the served photo files and the portal REST API (/photos/<name>, /api/photos…,
/api/photo-groups, /api/media-shares). The helpers come from fundus.mcp_server (`srv`), the background photo worker
and its wake event stay there (datasets are described by the same worker)."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from fundus import i18n
from fundus import mcp_server as srv

from fundus.modules import Module, Route
from fundus.store import Store


# ---------------------------------------------------------------- photo archive
def photo_search(st: Store, question: str = "", dims: dict | None = None, purpose: str = "external",
                 orientation: str | None = None, people: str | None = None, group: str | None = None,
                 min_width: int | None = None, limit: int = 12, media: str = "photo") -> Any:
    from fundus import photos
    res = photos.search(st, question, dims=dims, purpose=purpose, orientation=orientation, people=people, group=group,
                        min_width=min_width, limit=min(int(limit or 12), 50), media=media)
    for p in res["photos"]:
        p.pop("view_url", None)
    if res.get("hidden_by_rights"):
        res["note"] = (f"{res['hidden_by_rights']} more photos match but are not cleared for purpose '{purpose}' "
                       "(consent/usage/faces) – tell Falk if one of them is needed; he can clear it in the portal.")
    return res


def fundus_photo_search(question: str = "", dims: dict | None = None, purpose: str = "external",
                        orientation: str | None = None, people: str | None = None, group: str | None = None,
                        min_width: int | None = None, limit: int = 12, media: str = "photo") -> str:
    """Find photos (or videos: media='video' | 'all') in Falk's media archive BEFORE searching the web or generating
    images. question: what the photo should show, own words; dims: {dimension: [values]}; purpose: 'external' |
    'teaching' | 'internal' – only photos whose rights allow it come back; orientation, people, group, min_width,
    limit. Hits carry id, ref, caption, keywords, rights and urls. Details: fundus_help('photos')"""
    return srv._run(photo_search, question, dims=dims, purpose=purpose, orientation=orientation, people=people, group=group,
                min_width=min_width, limit=limit, media=media)


FOLDER_ACTIONS = ("folders", "folder_create", "folder_update", "folder_delete", "folder_add", "folder_remove",
                  "share_check", "share", "shares", "share_sync", "share_stop")


def photo_one(st: Store, ref: str = "", action: str = "get", exhibit: str | None = None, project: str | None = None,
              folder: str | None = None, title: str | None = None, parent: str | None = None, ids: list | None = None,
              recipients: list[str] | None = None, purpose: str = "internal", confirm_rights: bool = False) -> Any:
    from fundus import photos
    if ref == "dims" or action == "dims":
        return photos.dims(st)
    if action == "get":
        return photos.get(st, ref)
    if action == "use":
        return photos.record_use(st, ref, exhibit=exhibit, project=project)
    if action not in FOLDER_ACTIONS:
        raise i18n.UserError("mod_media.photo_action", actions=' | '.join(FOLDER_ACTIONS))
    from fundus import media_share as ms

    def fid(x, what="folder"):
        if x in (None, ""):
            raise i18n.UserError("mod_media.needs", action=action, what=what)
        return photos.group_id(st, x, "album")

    def pids():
        refs = list(ids or []) or ([ref] if ref else [])
        if not refs:
            raise i18n.UserError("mod_media.needs_ids", action=action)
        return [photos._row(st, r)["id"] for r in refs]
    if action == "folders":
        return {"folders": photos.folder_tree(st),
                "surveys": [g for g in photos.groups(st) if g["kind"] == "survey"]}
    if action == "folder_create":
        name = (title or folder or "").strip()
        if "/" in name and not parent:
            return photos.groups(st, photos.folder_path_id(st, name, create=True))[0]
        return photos.create_group(st, "album", name, parent_id=fid(parent, "parent") if parent else None)
    if action == "folder_update":
        ch = {}
        if title:
            ch["title"] = title
        if parent is not None:
            ch["parent_id"] = None if parent in ("", "/", "top") else fid(parent, "parent")
        return photos.update_group(st, fid(folder or ref), **ch)
    if action == "folder_delete":
        return photos.delete_group(st, fid(folder or ref))
    if action == "folder_add":
        return photos.add_to_group(st, fid(folder), pids())
    if action == "folder_remove":
        return photos.remove_from_group(st, fid(folder), pids())
    if action == "share_check":
        return ms.check(st, fid(folder or ref), purpose)
    if action == "share":
        res = ms.create(st, fid(folder or ref), recipients or [], purpose=purpose, confirm_rights=bool(confirm_rights), actor=srv.ACTOR)
        if not res.get("needs_confirmation"):
            res["sending"] = _media_sync_async(res["id"])
        return res
    if action == "shares":
        return {**ms.shares(st, folder or None), **ms.received(st)}
    if action == "share_sync":
        sid = int(ref or 0) if str(ref or "").isdigit() else None
        if sid is None:
            rows = ms.shares(st, folder or None)["shares"]
            if not rows:
                raise i18n.UserLookupError("mod_media.no_active_share")
            return {"sending": [_media_sync_async(r["id"]) for r in rows]}
        return {"sending": _media_sync_async(sid)}
    if action == "share_stop":
        return ms.stop(st, int(ref), actor=srv.ACTOR)


def _media_sync_async(sid: int) -> str:
    """Send a media share in the background (network): never inside the server lock."""
    from fundus import cloud
    from fundus.modules import cloud as _m_cloud
    if not cloud.connected(_m_cloud._cloud_dir()):
        return i18n.tr("mod_media.not_sent")

    def run():
        from fundus import media_share as ms
        try:
            _m_cloud._cloud_store_call(lambda st: ms.sync(st, sid))
        except Exception:      # noqa: BLE001 – the error stays on the share (last_error)
            srv.log.warning("background media share sync failed", exc_info=True)
    threading.Thread(target=run, name=f"media-share-{sid}", daemon=True).start()
    return i18n.tr("mod_media.sending")


def fundus_photo(ref: str = "", action: str = "get", exhibit: str | None = None, project: str | None = None,
                 folder: str | None = None, title: str | None = None, parent: str | None = None, ids: list[str] | None = None,
                 recipients: list[str] | None = None, purpose: str = "internal", confirm_rights: bool = False,
                 paths: list[str] | None = None, survey: str | None = None, period: str | None = None,
                 place: str | None = None, note: str | None = None, consent: str = "yes", usage: str = "publication",
                 album: str | None = None, annotate: bool = True) -> str:
    """One photo or video of the archive, the Mediathek folders, and imports. action='get' (ref 'photo:<id>' /
    'video:<id>'): captions, alt texts, keywords, rights, credit, folders, uses and the files. 'use' (exhibit,
    project): record that a slide uses the photo and name the returned credit in its sources. ref='dims': the
    keyword vocabulary. 'import' (paths, survey, project, period, place, title, note, folder, consent, usage,
    annotate): add photos/videos/decks – only when Falk asks; the local model annotates in the background. Folder
    actions: 'folders', 'folder_create'/'folder_update'/'folder_delete', 'folder_add'/'folder_remove'. Sharing
    (only on Falk's instruction): 'share_check', 'share' (+ recipients; restricted rights need confirm_rights=true
    after he confirms), 'shares', 'share_sync', 'share_stop'. Details: fundus_help('photos')"""
    if (action or "get").lower() == "import":
        if not paths:
            return srv._json({"error": "action='import' needs paths (files or folders on the Spark)"})
        return srv._run_own(photo_import, paths, survey=survey, project=project, period=period, place=place,
                            title=title, note=note, consent=consent, usage=usage, album=album, annotate=annotate,
                            folder=folder)
    return srv._run(photo_one, ref, action=action, exhibit=exhibit, project=project, folder=folder, title=title, parent=parent,
                ids=ids, recipients=recipients, purpose=purpose, confirm_rights=confirm_rights)


def photo_import(st: Store, paths: list[str], survey: str | None = None, project: str | None = None,
                 period: str | None = None, place: str | None = None, title: str | None = None, note: str | None = None,
                 consent: str = "yes", usage: str = "publication", album: str | None = None, annotate: bool = True,
                 folder: str | None = None) -> Any:
    from fundus import photos
    if isinstance(paths, str):
        paths = [paths]
    res = photos.import_paths(st, paths, survey=survey, project=project, period=period, place=place, title=title,
                              note=note, consent=consent, usage=usage, album=folder or album)
    if folder or album:
        fid = photos.group_id(st, folder or album, "album")
        res["folder"] = {"id": fid, "path": " / ".join(x["title"] for x in photos.folder_path(st, fid))}
    res["ids"] = res["ids"][:200]
    if annotate and res["imported"]:
        srv._photo_wake.set()
        res["annotation"] = ("queued: the local vision model describes and keywords the new photos in the background "
                             f"(about 20 s per photo; {len(photos.pending(st))} waiting). Falk reviews them in the portal: "
                             f"{srv.ex.PUBLIC_URL}/portal/#mediathek")
    return res


def fundus_photo_import(paths: list[str], survey: str | None = None, project: str | None = None,
                        period: str | None = None, place: str | None = None, title: str | None = None,
                        note: str | None = None, consent: str = "yes", usage: str = "publication",
                        album: str | None = None, annotate: bool = True, folder: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_photo(action='import', …)) Add photos and videos to
    the media archive – only when Falk asks for it. paths: files or folders on the Spark (JPEG, PNG, TIFF, WebP, HEIC,
    camera RAW; a JPEG/HEIC and RAW of the same shot become one photo; videos MP4, MOV, M4V, MKV, WebM, AVI, MTS … –
    a playable 1080p copy, poster and frames are made, which takes a while for long videos; a .mov next to a photo of
    the same name is a Live Photo and stays a photo) and slide decks or documents (.pptx, .docx, .key, .pdf), whose
    embedded pictures and videos are taken out (icons and logos skipped; charts, screenshots and logos that the
    vision model recognises as no photo are hidden automatically). Identical files are never stored twice. survey:
    the field study / source the photos belong to (created if new; with project, period, place) – pass it, it is the
    main grouping. title/note: context for all new photos (what they show, where they come from); the vision model
    uses it. consent/usage: default yes/publication (Falk, 28 Oct 2026: everything he uploads may be used publicly);
    pass other values only when Falk says so (pictures taken from the internet, e.g. portraits of staff on an
    institute website, are usually not Falk's: ask him and then pass usage='internal' or 'teaching'). folder: put the
    new media into a Mediathek folder – id, title or path 'Institut/Mitarbeitende' (missing folders are created;
    album is the old name). The files stay on the Spark; the local model (never a cloud model) annotates them in the
    background."""
    return srv._run_own(photo_import, paths, survey=survey, project=project, period=period, place=place, title=title, note=note,
                    consent=consent, usage=usage, album=album, annotate=annotate, folder=folder)


# ---------------------------------------------------------------- photo files and portal API
async def photo_file(request):
    """GET /photos/<sha256>.thumb.jpg | .view.jpg | .slide.jpg | .orig.<ext> | .video.mp4 | .mute.mp4 | .sheet.jpg – photo files (derived JPEGs carry no
    metadata; originals as imported, as download)."""
    from fundus import photos
    from starlette.responses import FileResponse, PlainTextResponse
    try:
        with srv._lock:
            path, ctype, dl = photos.resolve_file(srv._store(), request.path_params.get("name", ""))
    except ValueError as e:
        return PlainTextResponse(str(e), status_code=400)
    except LookupError:
        return PlainTextResponse("not found", status_code=404)
    if path.name.endswith(".mute.mp4") and not path.exists():
        try:
            await asyncio.to_thread(photos.ensure_mute, Store(srv._db_path), path.name.split(".")[0])
        except Exception as e:
            return PlainTextResponse(f"no muted copy: {e}", status_code=500)
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
    return FileResponse(path, media_type=ctype, headers=headers, filename=dl or None)


def _photo_query(st: Store, qp) -> dict:
    from fundus import photos
    dims = {}
    if qp.get("dims"):
        dims = json.loads(qp.get("dims"))
        if not isinstance(dims, dict):
            raise i18n.UserError("mod_media.dims_object")
    return photos.search(st, qp.get("q") or "", dims=dims, purpose=qp.get("purpose") or "all", group=qp.get("group") or None,
                         status=qp.get("status") or None, orientation=qp.get("orientation") or None,
                         people=qp.get("people") or None, faces=qp.get("faces") or None, sort=qp.get("sort") or None,
                         limit=min(int(qp.get("limit") or 120), 500), offset=int(qp.get("offset") or 0),
                         removed=qp.get("removed") == "1", media=qp.get("media") or None, subfolders=qp.get("sub") != "0")


async def photos_api(request):
    """GET /api/photos?q=&dims={"setting":[…]}&group=&status=new|annotated|confirmed|failed|unconfirmed&orientation=
    &people=none|some&faces=&purpose=all&sort=taken|imported&limit=&offset=&removed=1 – search/list (portal: all rights).
    GET /api/photos/meta – vocabulary with counts, groups, stats, state of the background annotation.
    GET /api/photos/<id> – one photo. POST /api/photos/<id> {title, note, place, taken_at, credit, consent, usage, faces,
    sharing, tags: {add, confirm, reject, remove}, action: confirm | reannotate | remove | restore}.
    POST /api/photos/bulk {ids, action: tag | confirm | reannotate | remove | restore | update | group_add | group_remove,
    tags, changes, group}."""
    import anyio
    from fundus import photos
    pid = request.path_params.get("pid")
    if request.method == "GET":
        if request.url.path.endswith("/meta"):
            return srv._api_call(request, lambda st: {"dims": photos.dims(st), "groups": photos.groups(st), "stats": photos.stats(st),
                                                   "worker": {**srv._photo_state, "pending": len(photos.pending(st))}})
        if pid is not None:
            return srv._api_call(request, photos.get, pid)
        def run():
            with srv._lock:
                return _photo_query(srv._store(), request.query_params)
        try:
            return srv._api_response(request, await anyio.to_thread.run_sync(run))
        except LookupError as e:
            return srv._api_error(request, e, 404)
        except (ValueError, TypeError, sqlite3.Error) as e:
            return srv._api_error(request, e, 400)
    body, err = await srv._json_body(request)
    if err:
        return err

    def one(st, pid):
        changes = {k: v for k, v in body.items() if k in photos.EDITABLE}
        out = photos.update(st, pid, changes) if changes else None
        t = body.get("tags") or {}
        if t:
            out = photos.set_tags(st, pid, add=t.get("add"), confirm=t.get("confirm"), reject=t.get("reject"), remove=t.get("remove"))
        act = body.get("action")
        if act == "confirm":
            photos.confirm(st, pid)
        elif act == "reannotate":
            photos.reannotate(st, pid)
            srv._photo_wake.set()
        elif act in ("remove", "restore"):
            photos.remove(st, [pid], restore=act == "restore")
        elif act:
            raise i18n.UserError("mod_media.one_action")
        return photos.get(st, pid)

    def bulk(st):
        ids = [int(i) for i in body.get("ids") or []]
        if not ids:
            raise i18n.UserError("mod_media.no_ids")
        act = body.get("action")
        if act == "tag":
            t = body.get("tags") or {}
            return photos.set_tags(st, ids, add=t.get("add"), confirm=t.get("confirm"), reject=t.get("reject"), remove=t.get("remove"))
        if act == "confirm":
            return photos.confirm(st, ids)
        if act == "reannotate":
            srv._photo_wake.set()
            return photos.reannotate(st, ids)
        if act in ("remove", "restore"):
            return photos.remove(st, ids, restore=act == "restore")
        if act == "update":
            for i in ids:
                photos.update(st, i, body.get("changes") or {})
            return {"updated": len(ids)}
        if act in ("group_add", "group_remove", "group_move"):
            g = body.get("group")
            gid = photos.create_group(st, g.get("kind", "album"), g["title"], parent_id=g.get("parent_id"))["id"] \
                if isinstance(g, dict) else int(g)
            if act == "group_move":
                return photos.move_to_group(st, int(body.get("from")), gid, ids)
            fn = photos.add_to_group if act == "group_add" else photos.remove_from_group
            return {**fn(st, gid, ids), "group": gid}
        raise i18n.UserError("mod_media.bulk_action")

    if request.url.path.endswith("/bulk"):
        return srv._api_call(request, bulk)
    return srv._api_call(request, one, pid)


async def photo_groups_api(request):
    """GET /api/photo-groups[?tree=1] (folders as a tree). POST /api/photo-groups {kind: survey|album, title, parent_id,
    project, period, place, description}; POST /api/photo-groups/<id> {action: update (title, parent_id: move, null = top
    level) | delete} (deleting a folder deletes its subfolders, never photos; received folders are writable copies, 0.3.5)."""
    from fundus import photos
    gid = request.path_params.get("gid")
    if request.method == "GET":
        if request.query_params.get("tree"):
            return srv._api_call(request, lambda st: {"folders": photos.folder_tree(st)})
        return srv._api_call(request, photos.groups)
    body, err = await srv._json_body(request)
    if err:
        return err
    if gid is None:
        return srv._api_call(request, lambda st: photos.create_group(st, body.get("kind") or "album", body.get("title") or "",
                                                                 **{k: body.get(k) for k in ("project", "period", "place", "description",
                                                                                             "parent_id")}))
    if body.get("action") == "delete":
        return srv._api_call(request, photos.delete_group, gid)
    return srv._api_call(request, lambda st: photos.update_group(st, gid, **{k: v for k, v in body.items() if k != "action"}))


async def media_shares_api(request):
    """Shared Mediathek folders (fundus.media_share) for the portal:
    GET /api/media-shares[?folder=<id>] – own shares (with what is pending) and shares received from others.
    POST /api/media-shares {action: check, folder, purpose} | {action: create, folder, recipients, purpose, confirm_rights}
    (then sent in the background) | {action: sync, share} (send now) | {action: stop, share}."""
    from fundus import media_share as ms
    if request.method == "GET":
        f = request.query_params.get("folder") or None
        return srv._api_call(request, lambda st: {**ms.shares(st, f), **ms.received(st)})
    body, err = await srv._json_body(request)
    if err:
        return err
    a = body.get("action")
    purpose = body.get("purpose") or "internal"
    if a == "check":
        return srv._api_call(request, lambda st: ms.check(st, body.get("folder"), purpose))
    if a == "create":
        def create(st):
            res = ms.create(st, body.get("folder"), [str(e) for e in body.get("recipients") or []], purpose=purpose,
                            confirm_rights=bool(body.get("confirm_rights")), actor="portal")
            if not res.get("needs_confirmation"):
                res["sending"] = _media_sync_async(res["id"])
            return res
        return srv._api_call(request, create)
    if a == "sync":
        return srv._api_call(request, lambda st: {"sending": _media_sync_async(int(body.get("share")))})
    if a == "stop":
        return srv._api_call(request, lambda st: ms.stop(st, int(body.get("share")), actor="portal"))
    return srv._api_fail(request, "mod_media.share_action", 400)


async def photo_upload(request):
    """POST /api/photos/upload (multipart: files[], survey, project, period, place, consent, usage, note) – the portal's
    upload; files land in data/photos/incoming/ and are imported like a folder (decks/PDFs: their pictures and videos;
    videos are transcoded before the answer comes)."""
    import anyio
    import shutil
    from fundus import photos
    if not srv._same_origin(request):
        return srv._api_fail(request, "mod_media.cross_origin", 403)
    try:
        from fundus.videos import MAX_VIDEO_BYTES
        form = await request.form(max_files=2000, max_fields=50, max_part_size=max(photos.MAX_FILE_BYTES, MAX_VIDEO_BYTES))
    except Exception as e:
        return srv._api_fail(request, "mod_media.upload_failed", 400, error=e)
    with srv._lock:
        base = photos.files_dir(srv._store()) / "incoming" / f"upload-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    base.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in form.getlist("files"):
        if not hasattr(f, "filename") or not f.filename:
            continue
        name = Path(f.filename).name.replace("/", "_")
        if not name or name.startswith("."):
            continue
        target = base / f"{n:04d}" / name             # own folder per file: same names from different folders stay apart
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            await anyio.to_thread.run_sync(shutil.copyfileobj, f.file, out)
        n += 1
    if not n:
        return srv._api_fail(request, "mod_media.no_files", 400)
    meta = {k: (form.get(k) or None) for k in ("survey", "project", "period", "place", "note", "album")}

    def run():                                  # own connection, no server lock (see _run_own)
        st = Store(srv._db_path)
        try:
            return photos.import_paths(st, [base], consent=form.get("consent") or photos.DEFAULT_CONSENT,
                                       usage=form.get("usage") or photos.DEFAULT_USAGE, **meta)
        finally:
            st.close()
    try:
        res = await anyio.to_thread.run_sync(run)
    except (ValueError, LookupError, sqlite3.Error) as e:
        return srv._api_error(request, e, 400)
    srv._photo_wake.set()
    return srv._api_response(request, res)


# ---------------------------------------------------------------- module registration
def _count(store, sql: str) -> int:
    try:
        return int(store.db.execute(sql).fetchone()[0] or 0)
    except Exception:     # noqa: BLE001 – optional tables
        return 0


def _auto(store) -> bool:
    """'auto': at least one photo is in the archive (the same SQL as admin.modules did in 0.3)."""
    return _count(store, "SELECT count(*) FROM photo") > 0


MODULE = Module(name="media", label="Mediathek",
                tools=lambda: [fundus_photo_search, fundus_photo],
                routes=lambda: [
                    Route(path="/photos/{name}", methods=("GET", "HEAD"), handler=photo_file, name="photo_file"),
                    Route(path="/api/photos", methods=("GET",), handler=photos_api, name="photos_api"),
                    Route(path="/api/photos/meta", methods=("GET",), handler=photos_api, name="photos_meta"),
                    Route(path="/api/photos/upload", methods=("POST",), handler=photo_upload, name="photo_upload"),
                    Route(path="/api/photos/bulk", methods=("POST",), handler=photos_api, name="photos_bulk"),
                    Route(path="/api/photos/{pid:int}", methods=("GET", "POST"), handler=photos_api, name="photo_api"),
                    Route(path="/api/photo-groups", methods=("GET", "POST"), handler=photo_groups_api, name="photo_groups"),
                    Route(path="/api/photo-groups/{gid:int}", methods=("POST",), handler=photo_groups_api, name="photo_group"),
                    Route(path="/api/media-shares", methods=("GET", "POST"), handler=media_shares_api, name="media_shares"),
                ],
                auto=_auto)