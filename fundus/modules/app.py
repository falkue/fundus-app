"""iPhone-app module (0.3.7 WP-S3): the read API /api/app/v1/* for the app „Fundus“ (docs/v0.3.7/CONCEPT.md 5.2–5.4).

Every route except `hello` requires a device token (`Authorization: Bearer fdk_…`, fundus/devices.py); without a valid
one it answers 401 with `WWW-Authenticate: Bearer`. JSON answers carry `Cache-Control: no-store`, errors are
`{"error": <English code>, "message": <text>}` (German; the language of X-Fundus-Lang when the app sends it). library and sets answer with `ETag: "<rev>"` and 304 on a matching
`If-None-Match`. Images are served only for hashes of stored slide versions outside the trash; the file path is built
from the validated hash alone. No CORS headers: the app is a native client, browsers of other origins get nothing.
The data functions live in fundus/app_api.py; this file only does HTTP."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import threading

from fundus import mcp_server as srv

from fundus import app_api, devices, i18n
from fundus.log import get as _get_log
from fundus.modules import Module, Route

log = _get_log(__name__)

IMG_RE = re.compile(r"^([0-9a-f]{64})\.(preview|w2400|full)$")
BODY_LIMIT = 256 * 1024
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
# Error codes of the app API (English, the contract with the app – never rename). Their texts for people live in
# fundus/locales/<lang>.json as app.<code>; the language is the request's X-Fundus-Lang header (default German), never
# the phone's Accept-Language, so an app without the header sees the same German texts as before 0.3.8.
CODES = ("bad_request", "bad_set_id", "too_many", "set_not_found", "not_found", "unsupported_media_type",
         "payload_too_large", "forbidden", "internal", "empty_query", "query_too_long", "scope_forbidden")
_VARS = {"too_many": lambda: {"max": app_api.MAX_KNOWN}, "query_too_long": lambda: {"max": app_api.Q_MAX}}


def message(code: str) -> str:
    """The text for an app error code in the active language (set from X-Fundus-Lang by the route wrapper)."""
    return i18n.tr(f"app.{code}", **_VARS.get(code, dict)()) if code in CODES else code


def _json(payload, status: int = 200, etag: str | None = None, headers: dict | None = None):
    from starlette.responses import JSONResponse
    h = dict(NO_STORE)
    if etag:
        h["ETag"] = f'"{etag}"'
    if headers:
        h.update(headers)
    return JSONResponse(payload, status_code=status, headers=h)


def _error(code: str, status: int, headers: dict | None = None):
    return _json({"error": code, "message": message(code)}, status, headers=headers)


def _auth_error(e: devices.AuthError):
    return _json({"error": e.code, "message": e.message}, 401, headers={"WWW-Authenticate": "Bearer"})


def _app_auth(request):
    """(device, None) or (None, 401 response). Runs in a worker thread (authenticate may write last_seen_at)."""
    try:
        with srv._lock:
            return devices.authenticate(srv._store(), request.headers.get("authorization")), None
    except devices.AuthError as e:
        return None, _auth_error(e)


def _not_modified(request, etag: str) -> bool:
    raw = request.headers.get("if-none-match")
    if not raw:
        return False
    for part in raw.split(","):
        tag = part.strip()
        if tag.startswith("W/"):
            tag = tag[2:]
        tag = tag.strip('"')
        if tag == "*" or tag == etag:
            return True
    return False


def _304(etag: str):
    from starlette.responses import Response
    return Response(status_code=304, headers={"ETag": f'"{etag}"', "Cache-Control": "no-store"})


async def _guarded(request, fn):
    """Authenticate, then run fn(store, device) under the store lock in a worker thread. Returns (result, None) or
    (None, response)."""
    from starlette.concurrency import run_in_threadpool

    def work():
        device, err = _app_auth(request)
        if err is not None:
            return None, err
        try:
            with srv._lock:
                return fn(srv._store(), device), None
        except LookupError as e:
            code = str(e.args[0]) if e.args else "not_found"
            return None, _error(code if code in CODES else "not_found", 404)
        except ValueError as e:
            code = str(e.args[0]) if e.args else "bad_request"
            return None, _error(code if code in CODES else "bad_request", 400)
        except sqlite3.Error:
            log.exception("app api: database error on %s", request.url.path)
            return None, _error("internal", 500)
    return await run_in_threadpool(work)


# ---------------------------------------------------------------- handlers
async def app_hello(request):
    """GET /api/app/v1/hello – without a token allowed (auth = missing); with a token it is checked (200 in any case)."""
    from starlette.concurrency import run_in_threadpool
    from fundus import config

    def work():
        header = request.headers.get("authorization")
        device, state = None, "missing"
        with srv._lock:
            st = srv._store()
            if header:
                try:
                    device, state = devices.authenticate(st, header), "ok"
                except devices.AuthError as e:
                    state = "revoked" if e.code == "token_revoked" else "missing" if e.code == "token_missing" else "invalid"
            return app_api.hello(st, state, device, srv._fundus_version(), config.site_label())
    return _json(await run_in_threadpool(work))


async def app_library(request):
    """GET /api/app/v1/library – the slide-set library (ETag = its rev, 304 on If-None-Match)."""
    data, err = await _guarded(request, lambda st, dev: app_api.library(st))
    if err is not None:
        return err
    if _not_modified(request, data["rev"]):
        return _304(data["rev"])
    return _json(data, etag=data["rev"])


async def app_set(request):
    """GET /api/app/v1/sets/{sid} – the manifest of one slide set (ETag = its rev, 304; 404 set_not_found)."""
    sid = request.path_params.get("sid")
    data, err = await _guarded(request, lambda st, dev: app_api.set_manifest(st, sid))
    if err is not None:
        return err
    if _not_modified(request, data["rev"]):
        return _304(data["rev"])
    return _json(data, etag=data["rev"])


async def _body(request):
    """The JSON object of an app POST: no foreign browser origin, application/json, at most BODY_LIMIT bytes."""
    if not srv._same_origin(request):
        return None, _error("forbidden", 403)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return None, _error("unsupported_media_type", 415)
    try:
        if int(request.headers.get("content-length") or 0) > BODY_LIMIT:
            return None, _error("payload_too_large", 413)
    except ValueError:
        return None, _error("bad_request", 400)
    raw = await request.body()
    if len(raw) > BODY_LIMIT:
        return None, _error("payload_too_large", 413)
    import json
    try:
        body = json.loads(raw or b"null")
    except ValueError:
        return None, _error("bad_request", 400)
    if not isinstance(body, dict):
        return None, _error("bad_request", 400)
    return body, None


async def app_changes(request):
    """POST /api/app/v1/changes {library_rev, known: {set id: rev}} – only the differences (removed / changed)."""
    from starlette.concurrency import run_in_threadpool
    _dev, err = await run_in_threadpool(_app_auth, request)       # the token first: no body parsing for strangers
    if err is not None:
        return err
    body, err = await _body(request)
    if err is not None:
        return err
    known, lib_rev = body.get("known", {}), body.get("library_rev")
    if not isinstance(known, dict) or not (lib_rev is None or isinstance(lib_rev, str)) \
            or not all(isinstance(v, str) for v in known.values()):
        return _error("bad_request", 400)
    data, err = await _guarded(request, lambda st, dev: app_api.changes(st, known, lib_rev))
    return err if err is not None else _json(data)


async def app_search(request):
    """GET /api/app/v1/search?q=…&limit=30 – sets, projects and slides for a query (400 empty_query / bad_request)."""
    q = request.query_params.get("q", "")
    raw_limit = request.query_params.get("limit", "30")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        limit = None
    if limit is None:
        from starlette.concurrency import run_in_threadpool
        _dev, err = await run_in_threadpool(_app_auth, request)     # the token first, as everywhere
        return err if err is not None else _error("bad_request", 400)
    data, err = await _guarded(request, lambda st, dev: app_api.search(st, q, limit))
    return err if err is not None else _json(data)


async def app_favorites(request):
    """POST /api/app/v1/favorites {set_id, favorite} – set or remove the favourite star of a slide set (devices with
    scope 'all' only; actor app:<device name>)."""
    from starlette.concurrency import run_in_threadpool
    dev, err = await run_in_threadpool(_app_auth, request)       # the token first: no body parsing for strangers
    if err is not None:
        return err
    body, err = await _body(request)
    if err is not None:
        return err
    sid, on = body.get("set_id"), body.get("favorite")
    if not isinstance(sid, int) or isinstance(sid, bool) or not isinstance(on, bool) or not 0 < sid < 10 ** 12:
        return _error("bad_request", 400)
    if dev.get("scope") != "all":
        return _json({"error": "forbidden", "message": message("scope_forbidden")}, 403)
    data, err = await _guarded(request, lambda st, d: app_api.set_favorite(st, sid, on, f"app:{d['name']}"))
    return err if err is not None else _json(data)


_DIGESTS: dict[tuple, str] = {}
_DIGEST_LOCK = threading.Lock()
_DIGEST_MAX = 50000


def _digest(path) -> str:
    """sha256 of the served bytes, cached per (path, mtime, size)."""
    s = path.stat()
    key = (str(path), s.st_mtime_ns, s.st_size)
    with _DIGEST_LOCK:
        hit = _DIGESTS.get(key)
    if hit:
        return hit
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    d = h.hexdigest()
    with _DIGEST_LOCK:
        if len(_DIGESTS) >= _DIGEST_MAX:
            _DIGESTS.clear()
        _DIGESTS[key] = d
    return d


async def app_img(request):
    """GET|HEAD /api/app/v1/img/<png_sha>.<preview|w2400|full> – slide images of stored versions (not in the trash).
    Long private cache, ETag and X-Content-SHA256 = sha256 of the bytes; not counted as a view."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import FileResponse
    name = request.path_params.get("name", "")
    m = IMG_RE.fullmatch(name or "")

    def fetch(st, dev):
        if not m:
            raise LookupError("not_found")
        path, ctype = app_api.image_file(st, m.group(1), m.group(2))
        return path, ctype

    res, err = await _guarded(request, fetch)
    if err is not None:
        return err
    path, ctype = res
    digest = await run_in_threadpool(_digest, path)
    return FileResponse(path, media_type=ctype, headers={
        "Cache-Control": "private, max-age=31536000, immutable", "ETag": f'"{digest}"', "X-Content-SHA256": digest,
        "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- module
def _routes() -> list[Route]:
    return [Route("/api/app/v1/hello", ("GET",), app_hello, "app_hello"),
            Route("/api/app/v1/library", ("GET",), app_library, "app_library"),
            Route("/api/app/v1/sets/{sid:int}", ("GET",), app_set, "app_set"),
            Route("/api/app/v1/changes", ("POST",), app_changes, "app_changes"),
            Route("/api/app/v1/search", ("GET",), app_search, "app_search"),
            Route("/api/app/v1/favorites", ("POST",), app_favorites, "app_favorites"),
            Route("/api/app/v1/img/{name}", ("GET", "HEAD"), app_img, "app_img")]


def _auto(store) -> bool:
    try:
        return store.db.execute("SELECT 1 FROM app_device WHERE revoked_at IS NULL LIMIT 1").fetchone() is not None
    except Exception:
        return False


MODULE = Module(name="app", label="iPhone-App", tools=lambda: [], routes=_routes, auto=_auto)
