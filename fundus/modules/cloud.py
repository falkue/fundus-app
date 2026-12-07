"""Fundus Cloud module (0.3.1 WP-3): the MCP tool fundus_cloud with its implementation, the portal REST handlers
(/api/cloud/{sub}, /api/received, /api/sent) and the cloud helpers – share jobs, package receive and the poll thread
that checks the inbox while connected. Moved from fundus/mcp_server.py unchanged in behaviour; the helpers come from
fundus.mcp_server (`srv`). `on_start` starts the poll thread (mcp_server.main does this for an enabled cloud module)."""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from typing import Any

from fundus import i18n
from fundus import mcp_server as srv

from fundus.modules import Module, Route
from fundus.store import Store


# ---------------------------------------------------------------- cloud tool
def cloud_tool(st: Store, action: str = "status", refs: list[str] | None = None, recipients: list[str] | None = None,
               confirm_internal: bool = False) -> Any:
    from fundus import cloud
    cdir = cloud.cloud_dir(st)
    if action == "status":
        return cloud.status(cdir)
    if action == "inbox":
        polled = cloud.poll(st) if cloud.connected(cdir) else {"skipped": i18n.tr("mod_cloud.not_connected")}
        return {"poll": polled, **cloud.inbox(cdir, 50)}
    if action == "share":
        return cloud.share(st, refs or [], recipients or [], confirm_internal=bool(confirm_internal), actor=srv._actor())
    raise i18n.UserError("mod_cloud.cloud_action")


def fundus_cloud(action: str = "status", refs: list[str] | None = None, recipients: list[str] | None = None,
                 confirm_internal: bool = False) -> str:
    """Fundus Cloud: send slides end-to-end encrypted to the Fundus of another person – only on Falk's explicit
    instruction. action='status': connected?, email, fingerprint, contacts, counts. 'share': refs ('project:<p>',
    'set:<p>/<set>', 'exhibit:<id>') to recipients; internal slides need his confirmation – show him the list, then
    confirm_internal=true. 'inbox': pick up packages and list the log. Connecting needs Falk's password – never from
    a session. Details: fundus_help('cloud')"""
    from fundus import cloud
    st = Store(srv._db_path)
    st.actor = srv._actor()
    try:
        return srv._json(cloud_tool(st, action, refs=refs, recipients=recipients, confirm_internal=confirm_internal))
    except (LookupError, PermissionError, ValueError, TypeError, ImportError, cloud.CloudError, sqlite3.Error) as e:
        st.db.rollback()
        return srv._json({"error": str(e.args[0]) if e.args else str(e)})
    finally:
        st.close()


# ---------------------------------------------------------------- shared projects (fundus.team)
def _team_of(st: Store, project: str | None) -> str:
    """The team id of a shared project (team_db), or a clear error."""
    from fundus import team_db
    t = team_db.team_for_project(st, project) if project else None
    if not t:
        raise i18n.UserLookupError("mod_cloud.project_not_shared", project=project)
    return t["id"]


def team_tool(st: Store, action: str = "status", project: str | None = None, refs: list[str] | None = None,
              emails: list[str] | None = None, team: str | None = None, confirm: bool = False) -> dict:
    from fundus import team as tm, team_media
    actor = getattr(st, "actor", None) or srv._actor()
    if action == "status":
        return tm.status(st, project=project, team_id=team)
    if action == "invitations":
        return tm.invitations(st)
    if action == "create":
        return tm.create(st, project, emails or [], confirm_internal=confirm, actor=actor)
    if action == "invite":
        return tm.invite(st, team or _team_of(st, project), emails or [], actor=actor)
    if action == "accept":
        return tm.accept(st, team, project=project, actor=actor)
    if action == "decline":
        return tm.decline(st, team)
    if action == "members":
        return tm.members(st, team or _team_of(st, project))
    if action in ("checkout", "checkin", "release"):
        fn = {"checkout": tm.checkout, "checkin": tm.checkin, "release": tm.release}[action]
        results = []
        for ref in refs or []:
            try:
                results.append(fn(st, ref, actor=actor))
            except tm.LockedByTeam as e:
                results.append({"ref": ref, "status": "locked_by_team", "message": str(e)})
        return {"results": results}
    if action == "release_expired":
        return tm.release_expired(st, team or _team_of(st, project), refs=refs, confirm=confirm, actor=actor)
    if action == "sync":
        return tm.sync(st, team or (_team_of(st, project) if project else None), actor=actor)
    if action == "remove_member":
        return tm.remove_member(st, team or _team_of(st, project), (emails or [None])[0], confirm=confirm, actor=actor)
    if action == "media_folders":
        return team_media.folders(st, team or (_team_of(st, project) if project else None))
    if action == "media_share":
        results = []
        for ref in refs or []:
            results.append(team_media.share_folder(st, int(ref), team_id=team, project=project, actor=actor))
        return {"results": results}
    if action == "media_sync":
        return team_media.sync(st, team or (_team_of(st, project) if project else None), actor=actor)
    raise i18n.UserError("mod_cloud.team_action")


def fundus_team(action: str = "status", project: str | None = None, refs: list[str] | None = None,
                emails: list[str] | None = None, team: str | None = None, confirm: bool = False) -> str:
    """Shared projects (0.3.5) – several people with Fundus Cloud edit one project together, end-to-end encrypted.
    Normally a session needs no call: rendering a slide of a team project locks it automatically and checks it in
    after 10 quiet minutes. Actions: status (teams, members, locks; project or team) · invitations · create
    (project, emails; confirm=true only for internal slides) · invite (owner) · accept · decline · members ·
    checkout/checkin/release (refs -> {results: [...]}) · release_expired (preview without confirm) · sync ·
    remove_member (preview without confirm) · media_folders · media_share (only when Falk asks) · media_sync.
    release_expired and remove_member only on a person's explicit instruction (confirm=True); without confirm
    they only preview. create/invite/accept only when Falk asks. Details: fundus_help('team')"""
    from fundus import cloud, team as tm
    st = Store(srv._db_path)
    st.actor = srv._actor()
    try:
        return srv._json(team_tool(st, action, project=project, refs=refs, emails=emails, team=team, confirm=confirm))
    except (LookupError, PermissionError, ValueError, TypeError, ImportError, cloud.CloudError, tm.TeamError,
            sqlite3.Error) as e:
        st.db.rollback()
        return srv._json({"error": str(e.args[0]) if e.args else str(e)})
    finally:
        st.close()


async def team_api(request):
    """Shared projects (fundus.team) for the portal.
    GET  /api/team/status?project=&team= · /api/team/invitations · /api/team/members?team= ·
         /api/team/events?team=&limit= · /api/team/media_folders?team=
    POST /api/team/create {project, emails, confirm_internal} · /api/team/accept {team, project} ·
         /api/team/decline {team} · /api/team/invite {team, emails} ·
         /api/team/checkout|checkin|release {refs} · /api/team/release_expired {team, refs, confirm} ·
         /api/team/remove_member {team, email, confirm} · /api/team/sync {team} ·
         /api/team/media_share {folder, team | project} · /api/team/media_sync {team}."""
    from starlette.concurrency import run_in_threadpool
    from fundus import cloud, team as tm, team_db
    sub = request.path_params.get("sub", "status")

    async def run(fn):
        return await run_in_threadpool(_cloud_call, request, _cloud_store_call, lambda st: fn(st))

    try:
        if request.method == "GET":
            if sub == "status":
                return await run(lambda st: team_tool(st, "status",
                                                      project=request.query_params.get("project") or None,
                                                      team=request.query_params.get("team") or None))
            if sub == "invitations":
                return await run(lambda st: team_tool(st, "invitations"))
            if sub == "members":
                team_id = request.query_params.get("team")
                if not team_id:
                    return srv._api_fail(request, "mod_cloud.team_missing", 400)
                return await run(lambda st: team_tool(st, "members", team=team_id))
            if sub == "events":
                team_id = request.query_params.get("team")
                if not team_id:
                    return srv._api_fail(request, "mod_cloud.team_missing", 400)
                try:
                    limit = int(request.query_params.get("limit", "100"))
                except ValueError:
                    return srv._api_fail(request, "mod_cloud.limit_number", 400)
                return await run(lambda st: {"events": team_db.events(st, team_id, limit=limit)})
            if sub == "media_folders":
                return await run(lambda st: team_tool(st, "media_folders",
                                                      team=request.query_params.get("team") or None))
            return srv._api_fail(request, "mod_cloud.not_found", 404)
        body, err = await srv._json_body(request)
        if err:
            return err
        if sub == "create":
            emails = body.get("emails") or []
            if not isinstance(emails, list):
                return srv._api_fail(request, "mod_cloud.emails_list", 400)
            return await run(lambda st: team_tool(st, "create", project=str(body.get("project") or ""),
                                                  emails=[str(e) for e in emails],
                                                  confirm=bool(body.get("confirm_internal"))))
        if sub == "accept":
            return await run(lambda st: team_tool(st, "accept", team=str(body.get("team") or ""),
                                                  project=body.get("project")))
        if sub == "decline":
            return await run(lambda st: team_tool(st, "decline", team=str(body.get("team") or "")))
        if sub == "invite":
            emails = body.get("emails") or []
            if not isinstance(emails, list):
                return srv._api_fail(request, "mod_cloud.emails_list", 400)
            return await run(lambda st: team_tool(st, "invite", team=str(body.get("team") or "") or None,
                                                  emails=[str(e) for e in emails]))
        if sub in ("checkout", "checkin", "release"):
            refs = body.get("refs")
            if not isinstance(refs, list) or not refs:
                return srv._api_fail(request, "mod_cloud.refs_list", 400)
            fn = {"checkout": tm.checkout, "checkin": tm.checkin, "release": tm.release}[sub]
            return await run(lambda st: {"results": [fn(st, str(r)) for r in refs]})
        if sub == "release_expired":
            refs = body.get("refs")
            if refs is not None and not isinstance(refs, list):
                return srv._api_fail(request, "mod_cloud.refs_list", 400)
            return await run(lambda st: team_tool(st, "release_expired", team=str(body.get("team") or "") or None,
                                                  refs=[str(r) for r in refs] if refs else None,
                                                  confirm=bool(body.get("confirm"))))
        if sub == "remove_member":
            return await run(lambda st: team_tool(st, "remove_member", team=str(body.get("team") or "") or None,
                                                  emails=[str(body["email"])] if body.get("email") else None,
                                                  confirm=bool(body.get("confirm"))))
        if sub == "sync":
            return await run(lambda st: team_tool(st, "sync", team=str(body.get("team") or "") or None))
        if sub == "media_share":
            if body.get("folder") is None:
                return srv._api_fail(request, "mod_cloud.folder_missing", 400)
            return await run(lambda st: team_tool(st, "media_share", team=str(body.get("team") or "") or None,
                                                  project=body.get("project"), refs=[str(body["folder"])]))
        if sub == "media_sync":
            return await run(lambda st: team_tool(st, "media_sync", team=str(body.get("team") or "") or None))
        return srv._api_fail(request, "mod_cloud.not_found", 404)
    except tm.LockedByTeam as e:
        return srv._api_error(request, e, 409, status="locked_by_team", by=e.email, since=e.since)
    except tm.TeamError as e:
        return srv._api_error(request, e, 400)


# ---------------------------------------------------------------- Fundus Cloud REST (fundus/cloud.py, fundus/package.py)
_cloud_jobs: dict[str, dict] = {}


def _cloud_dir():
    from fundus import cloud
    return cloud.cloud_dir(srv._db_path)


def _cloud_call(request, fn, *a, **kw):
    """Run a Fundus Cloud call (network, Argon2) – in a worker thread via run_in_threadpool – and map errors to codes."""
    from fundus import cloud, cloud_crypto as cc
    try:
        return srv._api_response(request, fn(*a, **kw))
    except PermissionError as e:
        return srv._api_error(request, e, 403)
    except LookupError as e:
        return srv._api_error(request, e, 404)
    except (ValueError, TypeError, cc.CryptoError, sqlite3.Error) as e:
        return srv._api_error(request, e, 400)
    except ImportError as e:
        if getattr(e, "name", None):
            return srv._api_fail(request, "mod_cloud.packages_missing_name", 501, name=e.name)
        return srv._api_fail(request, "mod_cloud.packages_missing", 501)
    except cloud.CloudError as e:
        return srv._api_error(request, e, 502)


def _cloud_store_call(fn):
    st = Store(srv._db_path)
    st.actor = "portal"
    try:
        return fn(st)
    finally:
        st.close()


def _cloud_share_job(job: dict, refs, recipients, confirm_internal: bool, lang: str | None = None) -> None:
    with i18n.use_lang(lang):           # the language of the portal request that started the job (texts only)
        _cloud_share_job_run(job, refs, recipients, confirm_internal)


def _cloud_share_job_run(job: dict, refs, recipients, confirm_internal: bool) -> None:
    from fundus import cloud

    def progress(phase, done, total):
        job.update(phase=phase, done=done, total=total)
    try:
        res = _cloud_store_call(lambda st: cloud.share(st, refs, recipients, confirm_internal=confirm_internal,
                                                       actor="portal", progress=progress))
        job.update(state="confirm" if res.get("needs_confirmation") else "done", result=res, phase="done")
    except Exception as e:     # noqa: BLE001 – reported to the portal
        job.update(state="error", error=str(e.args[0]) if e.args else type(e).__name__)
    job["finished"] = time.time()


async def cloud_api(request):
    """Fundus Cloud for the portal (Verwaltung, Teilen):
    GET  /api/cloud/status · /api/cloud/contacts · /api/cloud/poll (local package log) · /api/cloud/share?job=<id>
    POST /api/cloud/connect {email, password} · /api/cloud/disconnect · /api/cloud/contacts {email, action}
         /api/cloud/lookup {emails} · /api/cloud/share {action: check, refs} | {action: start, refs, recipients,
         confirm_internal} (runs as a job; poll GET ?job=) · /api/cloud/poll (pick up now)."""
    from starlette.concurrency import run_in_threadpool
    from fundus import cloud
    sub = request.path_params.get("sub", "status")
    cdir = _cloud_dir()
    if request.method == "GET":
        if sub == "status":
            return await run_in_threadpool(_cloud_call, request, cloud.status, cdir)
        if sub == "contacts":
            return await run_in_threadpool(_cloud_call, request, cloud.contacts, cdir)
        if sub == "poll":
            return await run_in_threadpool(_cloud_call, request, cloud.inbox, cdir)
        if sub == "share":
            job = _cloud_jobs.get(request.query_params.get("job") or "")
            if not job:
                return srv._api_fail(request, "mod_cloud.no_such_job", 404)
            return srv._api_response(request, job)
        return srv._api_fail(request, "mod_cloud.not_found", 404)
    body, err = await srv._json_body(request)
    if err:
        return err
    if sub == "connect":
        return await run_in_threadpool(_cloud_call, request, cloud.connect, cdir, str(body.get("email") or ""),
                                       str(body.get("password") or ""))
    if sub == "disconnect":
        return await run_in_threadpool(_cloud_call, request, cloud.disconnect, cdir)
    if sub == "contacts":
        return await run_in_threadpool(_cloud_call, request, cloud.set_contact, cdir, str(body.get("email") or ""),
                                       str(body.get("action") or ""))
    if sub == "lookup":
        emails = body.get("emails") or []
        if not isinstance(emails, list):
            return srv._api_fail(request, "mod_cloud.emails_list", 400)
        return await run_in_threadpool(_cloud_call, request, cloud.lookup, cdir, [str(e) for e in emails][:50])
    if sub == "poll":
        return await run_in_threadpool(_cloud_call, request, _cloud_store_call, cloud.poll)
    if sub == "share":
        refs = [str(r) for r in (body.get("refs") or [])]
        if body.get("action") == "check":
            return await run_in_threadpool(_cloud_call, request, _cloud_store_call, lambda st: cloud.check_share(st, refs))
        if body.get("action") != "start":
            return srv._api_fail(request, "mod_cloud.share_action", 400)
        for k in [k for k, j in _cloud_jobs.items() if j.get("finished") and time.time() - j["finished"] > 3600]:
            _cloud_jobs.pop(k, None)
        jid = hashlib.sha1(f"{time.time()}{refs}".encode()).hexdigest()[:12]
        job = _cloud_jobs[jid] = {"job": jid, "state": "running", "phase": "start", "done": 0, "total": 0, "started": time.time()}
        threading.Thread(target=_cloud_share_job, name=f"cloud-share-{jid}", daemon=True,
                         args=(job, refs, [str(e) for e in (body.get("recipients") or [])], bool(body.get("confirm_internal")),
                               i18n.request_lang())).start()
        return srv._api_response(request, job)
    return srv._api_fail(request, "mod_cloud.not_found", 404)


async def received_api(request):
    """Slide packages from other Fundus installations (fundus.package). GET /api/received – list · /api/received/<id> –
    the original as it arrived, with the plan (what accepting would do) and, after an accept, the own copies ·
    /api/received/<id>/file/<sha>.<ext> – a file of the original (hash names only; HTML sandboxed).
    POST /api/received/<id> {action: accept (project, slides, decisions) | reject | install_skill (force) | plan}."""
    from starlette.responses import FileResponse, PlainTextResponse
    from fundus import package as pk
    rid = request.path_params.get("rid")
    if request.method == "GET":
        name = request.path_params.get("name")
        if name is not None:
            try:
                with srv._lock:
                    path, ctype = pk.received_file(srv._store(), rid, name)
            except ValueError as e:
                return PlainTextResponse(str(e), status_code=400)
            except LookupError:
                return PlainTextResponse("not found", status_code=404)
            headers = {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
            if ctype.startswith("text/html") or ctype.startswith("image/svg"):
                headers["Content-Security-Policy"] = "sandbox allow-scripts"     # someone else's HTML: never our origin
            return FileResponse(path, media_type=ctype, headers=headers)
        if rid is None:
            return srv._api_call(request, pk.received_list)
        return srv._api_call(request, pk.detail, rid)
    body, err = await srv._json_body(request)
    if err:
        return err
    a = body.get("action")
    if a == "accept":
        return srv._api_call(request, lambda st: pk.accept(st, rid, body.get("project") or "", slides=body.get("slides") or None,
                                                       decisions=body.get("decisions") or None, actor="portal"))
    if a == "reject":
        return srv._api_call(request, lambda st: pk.reject(st, rid, actor="portal"))
    if a == "install_skill":   # security review 6.12.2026: the skill contains scripts that run later – terminal only
        return srv._api_response(request, {"error": "install_skill_terminal_only",
                                           "message": i18n.tr("mod_cloud.install_skill_terminal_only", rid=rid)}, 403)
    if a == "plan":
        return srv._api_call(request, pk.plan, rid)
    return srv._api_fail(request, "mod_cloud.received_action", 400)


async def sent_api(request):
    """GET /api/sent – packages sent or exported for sending (fundus.package.record_sent)."""
    from fundus import package as pk
    return srv._api_call(request, pk.sent_list)


def _cloud_poller() -> None:
    """Check the Fundus Cloud inbox every few minutes while connected (only in the long-running server)."""
    from fundus import cloud
    while not srv._stopping.wait(cloud.POLL_SECONDS):
        cdir = _cloud_dir()
        if not cloud.connected(cdir):
            continue
        try:
            _cloud_store_call(cloud.poll)
            from fundus import media_share
            _cloud_store_call(media_share.sync_due)     # shared Mediathek folders: send what was added meanwhile
            from fundus import team
            _cloud_store_call(team.poll)                # shared projects: invitations, new versions, auto check-in
        except Exception as e:     # noqa: BLE001 – keep polling
            try:
                cloud._meta(cdir, "last_error", f"{type(e).__name__}: {e}"[:500])
            except Exception:      # noqa: BLE001
                srv.log.debug("could not record the cloud polling error", exc_info=True)


def _start_poller() -> None:
    """Module.on_start: the cloud poll thread, as mcp_server.main started it before 0.3.1."""
    threading.Thread(target=_cloud_poller, daemon=True, name="cloud-poller").start()


# ---------------------------------------------------------------- module registration
def _auto(store) -> bool:
    """'auto': this Fundus is connected to Fundus Cloud (the same check as admin.modules did in 0.3)."""
    from fundus import cloud
    cdir = cloud.cloud_dir(store)
    return ((cdir / "cloud.sqlite").exists() or any(cdir.glob("*.json"))) if cdir.exists() else False


MODULE = Module(name="cloud", label="Fundus Cloud",
                tools=lambda: [fundus_cloud, fundus_team],
                routes=lambda: [
                    Route(path="/api/cloud/{sub}", methods=("GET", "POST"), handler=cloud_api, name="cloud_api"),
                    Route(path="/api/team/{sub}", methods=("GET", "POST"), handler=team_api, name="team_api"),
                    Route(path="/api/received", methods=("GET",), handler=received_api, name="received_api"),
                    Route(path="/api/received/{rid:int}", methods=("GET", "POST"), handler=received_api, name="received_one"),
                    Route(path="/api/received/{rid:int}/file/{name}", methods=("GET", "HEAD"), handler=received_api,
                          name="received_file"),
                    Route(path="/api/sent", methods=("GET",), handler=sent_api, name="sent_api"),
                ],
                auto=_auto, on_start=_start_poller)