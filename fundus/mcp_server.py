"""Fundus MCP server (streamable HTTP, Tailnet only).

    python -m fundus.mcp_server [--db PATH] [--host HOST] [--port 8010] [--scheduler auto|on|off]
    fundus serve …               (the same; fundus/cli.py)

Host and port default to $FUNDUS_MCP_HOST/$FUNDUS_MCP_PORT, the config file (fundus/config.py) or 127.0.0.1:8010.
The in-process job scheduler (fundus/scheduler.py) starts unless the systemd timers do the jobs (see scheduler.enabled).

Every tool returns compact JSON text. Tool functions are plain module-level functions (fundus_*), so
they can be tested without the transport; `build_server()` registers them on an MCPServer.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import hashlib
import json
import os
import re
import shutil
import sqlite3
import functools
import threading
import time
import sys
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import fundus.log
from fundus import exhibits as ex
from fundus import forecasts as fc
from fundus import i18n
from fundus import modules
from fundus import projects
from fundus import query as q
from fundus import reviews as rv
from fundus import store as store_mod
from fundus.i18n import UserError, UserLookupError, UserPermissionError
from fundus.store import DEFAULT_DB, ITEM_KINDS, Store, slug

# `python -m fundus.mcp_server` runs this file as __main__; give it its package name as well, so the module files
# (fundus/modules/*.py import this module back at their first line) see this running instance instead of importing a
# second, half-finished copy of it.
if __name__ == "__main__" and __package__:
    import sys as _sys
    _sys.modules.setdefault("fundus.mcp_server", _sys.modules["__main__"])

log = fundus.log.get(__name__)

from fundus import config as _config  # noqa: E402

HOST = _config.server_host()       # $FUNDUS_MCP_HOST, config file, else 127.0.0.1 (Falk's unit passes --host)
PORT = _config.server_port()
ACTOR = "mcp"

INSTRUCTIONS = """Fundus is Falk's central evidence archive (figures, series, forecasts, studies, quotes, practices, facts – each with its source).
1. Look in Fundus FIRST: fundus_overview (what exists on an industry/topic), fundus_search (hybrid – ask in your own words, German or English; kind='exhibit' finds slides), fundus_series(action='find'), fundus_entity (organisation/person profile).
2. Use what is there and cite it with its source (publisher, title, URL, period); research only the gaps. fundus_update_targets(action='list') shows series/datasets due for a new edition.
3. Write EVERY new sourced figure, quote, study, practice or fact back with fundus_add (document with url + publisher; several with items=[…]). New series values go in with that series_id; after checking, fundus_update_targets(action='mark_checked', ref=…). Statements about the future are kind 'forecast' (target_period, value, unit, made_on), linked to a series when one will show the actual.
4. Tag industry, topic and region with slugs from fundus_vocab (action='add' only when nothing fits). New items are always 'unverified' – say what you checked in verification_note; only independent checks (people, Gemini) mark items verified – never do it yourself. fundus_add answers 'already exists: <ref>' instead of duplicating.
5. Slides (exhibits of the mck-exhibit skill): before building one, open an existing slide with fundus_exhibit (versions, decks, urls, generating script). render.sh / `fundus render` register slides and versions automatically. A NEW slide set: fundus_exhibit_set(action='create', …) first, then render into its folder. Locked slides/sets cannot change – never work around a lock, copy with fundus_exhibit_manage(action='copy', …); trash/move/archive/lock/favourites go through that same tool, only when Falk asks.
6. Every slide carries a verification stage (confidence 0-3). FINAL decks use slides with confidence >= 2; leave out doubtful ones or tell Falk which. Name ALL sources in the file with mck.page(..., sources=[…], fundus=[…]): no number without a source.
7. Feedback: fundus_feedback(project=…) gives the open points – work them in, re-render, close EVERY point with fundus_feedback_resolve (incorporated | answered | rejected | decision) and report. Reviews and Gemini loops: fundus_review. Deck order: fundus_exhibit_deck. Foliensuche: fundus_slide_search / fundus_slides.
8. Photos: before web search or image generation look in Falk's media archive: fundus_photo_search(question, purpose=…). Datasets: fundus_dataset_search before downloading. Research: fundus_research_search before stating a hypothesis or finding; everything stays internal unless Falk asks to publish. Portal: {PORTAL}. Guidance on demand: fundus_help – topics: index, add, datasets, research, slides, photos, cloud."""

# ---------------------------------------------------------------- calling session (0.3)
# Every MCP write records who made it in changelog.actor. The transport sets the caller per tool call (FundusMCP.call_tool):
# 'mcp:<session>' from the header X-Fundus-Session (or ?session= in the server URL), else 'mcp:<client name>' from the
# MCP initialize clientInfo, else plain 'mcp'. Tool functions called directly (tests, other processes importing this
# module) see no caller: actor 'mcp', and usage logs that only count real calls skip them (_via_transport).
_call = contextvars.ContextVar("fundus_mcp_call", default=None)
SESSION_HEADER = "x-fundus-session"
_LABEL_BAD = re.compile(r"[^\w .,:;()/&+#@-]+", re.UNICODE)


def session_label(value) -> str | None:
    """A session name as it may appear in the changelog: printable, single spaces, at most 80 characters."""
    if not value:
        return None
    v = _LABEL_BAD.sub(" ", str(value))
    v = " ".join(v.split())[:80].strip()
    return v or None


def actor_for(headers=None, query=None, client_name=None) -> str:
    """'mcp:<session>' (header X-Fundus-Session or query parameter session), 'mcp:<client name>', else 'mcp'."""
    label = None
    if headers is not None:
        try:
            label = session_label(headers.get(SESSION_HEADER))
        except Exception:      # noqa: BLE001 – odd header containers
            log.debug("session header unreadable", exc_info=True)
            label = None
    if not label and query is not None:
        try:
            label = session_label(query.get("session"))
        except Exception:      # noqa: BLE001
            log.debug("session query parameter unreadable", exc_info=True)
            label = None
    if not label:
        label = session_label(client_name)
    return f"{ACTOR}:{label}" if label else ACTOR


def _context_actor(context) -> str:
    """The actor for one MCP tool call, from its request context (HTTP request headers, initialize clientInfo)."""
    headers = query = client = None
    try:
        rc = context.request_context
        req = getattr(rc, "request", None)
        headers = getattr(req, "headers", None)
        query = getattr(req, "query_params", None)
        params = rc.session.client_params
        info = getattr(params, "clientInfo", None) or getattr(params, "client_info", None)
        client = getattr(info, "name", None)
    except Exception:          # noqa: BLE001 – no request context (direct calls, tests)
        log.debug("no request context for the actor", exc_info=True)
    return actor_for(headers, query, client)


def _actor() -> str:
    """Who is calling right now: the session of the current MCP tool call, else 'mcp'."""
    c = _call.get()
    return c["actor"] if c else ACTOR


def _session_name() -> str | None:
    """The bare session name of the current call (without 'mcp:'), e.g. for feedback claims."""
    a = _actor()
    return a.split(":", 1)[1] if ":" in a else None


def _via_transport() -> bool:
    """True inside a tool call that came through the MCP transport (not a direct import in another process)."""
    return _call.get() is not None


@contextlib.contextmanager
def mcp_call(actor: str = ACTOR):
    """Run code as if it were an MCP tool call by `actor` (the transport does this; tests use it)."""
    tok = _call.set({"actor": actor})
    try:
        yield
    finally:
        _call.reset(tok)


# ---------------------------------------------------------------- store access
_db_path = os.environ.get("FUNDUS_DB") or str(DEFAULT_DB)
_local = threading.local()
_lock = threading.RLock()          # SQLite allows one writer; tools run in worker threads


def configure(db_path) -> None:
    """Point the tools at another database (tests, scratch runs)."""
    global _db_path
    _db_path = str(db_path)
    _local.__dict__.clear()


def _store() -> Store:
    st = getattr(_local, "store", None)
    if st is None or getattr(_local, "path", None) != _db_path:
        st = Store(_db_path)
        st.actor = _actor()
        _local.store, _local.path = st, _db_path
    st._vocab = None                # another thread may have added vocabulary
    return st


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _run(fn, *a, **kw) -> str:
    with _lock:
        st = _store()
        st.actor = _actor()
        try:
            return _json(fn(st, *a, **kw))
        except (LookupError, PermissionError, ValueError, TypeError, sqlite3.Error) as e:
            st.db.rollback()
            return _json({"error": str(e.args[0]) if e.args else str(e)})


# ---------------------------------------------------------------- write helpers (shared, testable)
DOC_FIELDS = {"kind", "published", "doi", "journal", "authors", "language", "access", "is_vendor", "notes"}
SERIES_FIELDS = {"unit", "geo", "population", "frequency", "method", "comparability", "update_hint",
                 "next_expected", "last_checked", "notes"}


def _check_tags(st: Store, tags: dict | None, need_industry_topic=True) -> dict:
    tags = {k: [slug(x) for x in ([v] if isinstance(v, str) else list(v or [])) if x]
            for k, v in (tags or {}).items()}
    for facet in tags:
        if facet not in ("industry", "topic", "region"):
            raise UserError("mcp.unknown_tag_facet", facet=facet)
    if need_industry_topic and (not tags.get("industry") or not tags.get("topic")):
        raise UserError("mcp.tags_need_industry_topic")
    known = st.vocab_values()
    unknown = [f"{f}:{v}" for f, vs in tags.items() for v in vs if (f, v) not in known]
    if unknown:
        raise UserError("mcp.unknown_vocabulary", unknown=unknown)
    return tags


def _document(st: Store, doc: dict) -> int:
    doc = dict(doc)
    url = doc.pop("url", None)
    publisher = doc.pop("publisher", None)
    ptype = doc.pop("publisher_type", None)
    title = doc.pop("title", None)
    if publisher and ptype:
        st.publisher(publisher, type=ptype)
    if not title:   # CONTRACT: publisher + period, else URL host
        if publisher:
            title = f"{publisher} {doc.get('published') or ''}".strip()
        elif url:
            title = urlsplit(url if "://" in url else "https://" + url).netloc.removeprefix("www.")
        else:
            raise UserError("mcp.document_needs_title")
    unknown = set(doc) - DOC_FIELDS
    if unknown:
        raise UserError("mcp.unknown_document_fields", unknown=sorted(unknown), items=', '.join(sorted(DOC_FIELDS)))
    if "is_vendor" in doc:
        doc["is_vendor"] = 1 if doc["is_vendor"] else 0
    if doc.get("doi") and not doc.get("journal"):
        # the journal comes from the DOI record, not from the publisher name: a house like Elsevier has thousands
        meta = _crossref_once(st, doc["doi"])
        if meta and meta.get("journal"):
            doc["journal"] = meta["journal"]
    detail = store_mod.publisher_detail(publisher) if publisher else []
    if detail and not doc.get("doi") and not st.db.execute("SELECT 1 FROM publisher WHERE id = ?", (publisher,)).fetchone():
        # 'University of St.Gallen (master's thesis)': the bracket describes this document – keep it in its notes
        note = "Publisher detail: " + "; ".join(detail)
        if note not in (doc.get("notes") or ""):
            doc["notes"] = f"{doc['notes']} | {note}" if doc.get("notes") else note
    if doc.get("doi") and publisher and "(" in publisher:
        # "Elsevier (Long Range Planning)": the bracket names one journal, the publisher row stands for the house;
        # a new house is created without it (existing ones match on the same slug anyway)
        house = re.sub(r"\s*\(.*?\)", "", publisher).strip()
        if house and not st.db.execute("SELECT 1 FROM publisher WHERE id = ?", (publisher,)).fetchone():
            if not doc.get("journal"):
                doc["journal"] = publisher[len(house):].strip(" ()") or None
            publisher = house
    return st.document(title, url=url, publisher=publisher, **{k: v for k, v in doc.items() if v not in (None, "")})


def _crossref_once(st: Store, doi: str) -> dict | None:
    """Crossref lookup unless the document with this DOI already has a journal."""
    from fundus import crossref
    row = st.db.execute("SELECT journal FROM document WHERE lower(doi) = lower(?)", (doi,)).fetchone()
    if row and row["journal"]:
        return None
    return crossref.lookup(doi)


def _norm_text(v) -> str:
    return " ".join(str(v or "").lower().split())


def _series_conflict(st: Store, sid: str, name: str, unit, publisher) -> dict | None:
    """Existing definition of series `sid` if it differs from the given name/unit/publisher, else None."""
    row = st.db.execute("SELECT s.*, p.name AS pub FROM series s LEFT JOIN publisher p ON p.id = s.publisher_id "
                        "WHERE s.id = ?", (sid,)).fetchone()
    if row is None:
        return None
    diffs = []
    if name and _norm_text(name) != _norm_text(row["name"]):
        diffs.append("name")
    if unit and row["unit"] and _norm_text(unit) != _norm_text(row["unit"]):
        diffs.append("unit")
    if publisher and row["publisher_id"]:
        pslug = getattr(store_mod, "publisher_slug", slug)
        if publisher != row["publisher_id"] and pslug(publisher) != row["publisher_id"]:
            diffs.append("publisher")
    if not diffs:
        return None
    return {"differs_in": diffs, "existing": q._compact({"id": row["id"], "name": row["name"], "unit": row["unit"],
                                                       "publisher": row["pub"], "frequency": row["frequency"]})}


def _series_twin(st: Store, sid: str, name: str, unit=None, publisher=None, project=None) -> str | None:
    """Another series with the same definition (name folded; same unit and publisher where both are given), when `sid`
    itself does not exist yet – the write-time duplicate check for fundus_add_series (0.3)."""
    if not name or st.db.execute("SELECT 1 FROM series WHERE id = ?", (slug(sid, 120),)).fetchone():
        return None
    pslug = getattr(store_mod, "publisher_slug", slug)
    nu = store_mod.normalise_unit(unit) if unit else None
    for r in st.db.execute("SELECT id, name, unit, publisher_id FROM series WHERE lower(name) = lower(?) "
                           "OR lower(replace(name, ' ', '')) = lower(replace(?, ' ', ''))", (name.strip(), name.strip())):
        if _norm_text(r["name"]) != _norm_text(name):
            continue
        if nu and r["unit"] and _norm_text(nu) != _norm_text(r["unit"]):
            continue
        if publisher and r["publisher_id"] and publisher != r["publisher_id"] and pslug(publisher) != r["publisher_id"]:
            continue
        if not q.is_visible(st, "series", r, False, project):
            continue              # another project's internal series stays hidden
        return r["id"]
    return None


def _series(st: Store, s: dict, tags: dict | None = None) -> tuple[str, str | None]:
    """Create or attach a series. Returns (series_id, warning) – warning when an existing series with this id
    has a different definition (the item is still attached; check it is really the same metric)."""
    s = dict(s)
    sid, name = s.pop("id", None), s.pop("name", None)
    if not sid or not name:
        raise UserError("mcp.series_needs_id_name")
    publisher = s.pop("publisher", None)
    unknown = set(s) - SERIES_FIELDS
    if unknown:
        raise UserError("mcp.unknown_series_fields", unknown=sorted(unknown), items=', '.join(sorted(SERIES_FIELDS)))
    conflict = _series_conflict(st, slug(sid, 120), name, s.get("unit"), publisher)
    sid = st.series(sid, name, publisher=publisher, **{k: v for k, v in s.items() if v not in (None, "")})
    if tags:
        st.tag("series", sid, **tags)
    warning = None
    if conflict:
        warning = (f"series '{sid}' already exists with a different {', '.join(conflict['differs_in'])}: "
                   f"{_json(conflict['existing'])} – attached anyway; if it is not the same metric, use another series id")
    return sid, warning


def add_item(st: Store, kind: str, fields: dict, document: dict | None = None, tags: dict | None = None,
             project: str = "session", series: dict | None = None, verified: bool = False,
             verification_note: str | None = None, source_key: str | None = None, allow_verify: bool = False) -> dict:
    """Write one item. Sessions (MCP) never set 'verified' (allow_verify=False): a request is stored as unverified and the
    check note kept in notes. An item that already exists (same evidence, see Store.find_twin) is not inserted again:
    missing fields are filled and the answer says 'already exists'."""
    if kind not in ITEM_KINDS:
        raise UserError("mcp.bad_kind", items=', '.join(ITEM_KINDS))
    fields = {k: v for k, v in dict(fields or {}).items() if v not in (None, "")}
    for k in ("id", "created_at", "updated_at", "document_id"):
        fields.pop(k, None)   # document via `document`
    fields.pop("status", None)            # status is set by the verified flag only
    if verified and allow_verify and not (verification_note or "").strip():
        raise UserError("mcp.verified_needs_note")
    tags = _check_tags(st, tags)
    project = (project or "session").strip()
    warnings = []
    max_id = st.db.execute(f"SELECT coalesce(max(id), 0) FROM {kind}").fetchone()[0]
    with st.batch(_actor()):
        if document:
            fields["document_id"] = _document(st, document)
            if not document.get("url"):
                warnings.append("document has no url – add one so the figure can be checked")
        else:
            warnings.append("no document/source given – item stays unverified; add a document with url + publisher")
        if series:
            if kind not in ("observation", "forecast"):
                raise UserError("mcp.series_only_observations")
            fields["series_id"], w = _series(st, series, tags)
            if w:
                warnings.append(w)
        elif fields.get("series_id"):
            if not st.db.execute("SELECT 1 FROM series WHERE id = ?", (fields["series_id"],)).fetchone():
                raise UserError("mcp.series_missing", series_id=fields['series_id'])
        if verified and allow_verify and document:
            fields["status"] = "verified"
            fields["notes"] = (f"{fields['notes']} | " if fields.get("notes") else "") + f"Verified: {verification_note.strip()}"
        elif verified and allow_verify:
            warnings.append("verified ignored: an item without a document cannot be verified")
        elif verified or (verification_note or "").strip():
            # 0.3: sessions never verify – keep what the session checked as a note, independent checks decide
            if (verification_note or "").strip():
                fields["notes"] = ((f"{fields['notes']} | " if fields.get("notes") else "")
                                   + f"Session check (not an independent verification): {verification_note.strip()}")
            if verified:
                warnings.append(VERIFY_REFUSED)
        twin = st.find_twin(kind, fields)
        row = st.db.execute(f"SELECT * FROM {kind} WHERE id = ?", (twin,)).fetchone() if twin is not None else None
        if row is not None and not q.is_visible(st, kind, row, False, project):
            twin = None           # another project's internal item: never reveal or touch it
        if twin is not None:
            filled = [k for k, v in fields.items() if k in row.keys() and row[k] in (None, "") and k not in ("status", "visibility")]
            st._fill(kind, "id", twin, row, {k: v for k, v in fields.items() if k not in ("status", "visibility")})
            if tags:
                st.tag(kind, twin, **tags)
            if project:
                st.tag(kind, twin, project=[project])
            if filled:
                st.log(kind, twin, "update", {"filled": filled})
            return _existing_answer(st, kind, twin, fields, filled, warnings)
        key = source_key or hashlib.sha1(_json([kind, sorted(fields.items())]).encode()).hexdigest()[:16]
        item_id = st.add(kind, fields, tags=tags, origin=(project, "mcp", key))
        warnings.extend(st.warnings)
        if fields.get("status") == "verified":
            st.log(kind, item_id, "verify", {"note": verification_note})
    created = item_id > max_id
    label = fields.get(q.LABEL_COL[kind]) or ""
    dups = []
    if label:
        for r in q.search(st, label[:200], kind=kind, limit=6, include_internal=False, visible_project=project, match="any",
                          mode="lexical")["results"]:
            if r["id"] != item_id:
                r.pop("tags", None)
                dups.append(r)
    out = {"kind": kind, "id": item_id, "created": created,
           "status": st.db.execute(f"SELECT status FROM {kind} WHERE id = ?", (item_id,)).fetchone()[0]}
    if not created:
        out["note"] = "an identical item already existed; it was updated instead of duplicated"
    if fields.get("series_id"):
        out["series_id"] = fields["series_id"]
    if warnings:
        out["warnings"] = warnings
    out["possible_duplicates"] = dups[:5]
    return out


VERIFY_REFUSED = ("not set to verified: only independent checks (people and Gemini in reviews) or Falk on the command line "
                  "(fundus verify) mark items verified – stored as unverified; your check note is kept in notes")


def _existing_answer(st: Store, kind: str, item_id: int, fields: dict, filled: list, warnings: list) -> dict:
    out = {"kind": kind, "id": item_id, "created": False, "exists": f"{kind}:{item_id}",
           "status": st.db.execute(f"SELECT status FROM {kind} WHERE id = ?", (item_id,)).fetchone()[0],
           "note": f"already exists: {kind}:{item_id} – not inserted again"
                   + (f"; filled missing fields: {', '.join(filled)}" if filled else "")
                   + ". If it really is a different figure, make the difference explicit (period, category, population, unit)."}
    if fields.get("series_id"):
        out["series_id"] = fields["series_id"]
    if warnings:
        out["warnings"] = warnings
    return out


def update_item(st: Store, kind: str, id, changes: dict, note: str | None = None, include_internal: bool = False,
                project: str | None = None, allow_verify: bool = False) -> dict:
    if kind == "dataset":                    # datasets have their own fields (fundus.datasets.EDITABLE); changes are logged
        from fundus import datasets
        d = datasets.get(st, id, include_internal=include_internal, project=project)
        out = datasets.update(st, d["id"], changes or {}, actor=_actor())
        if note:
            st.log("dataset", d["id"], "note", {"note": note})
            st.db.commit()
        return out
    allowed_kinds = ITEM_KINDS + ("series", "document", "dataset")
    if kind not in allowed_kinds:
        raise UserError("mcp.bad_kind", items=', '.join(allowed_kinds))
    changes = dict(changes or {})
    tags = changes.pop("tags", None)
    for k in ("id", "created_at", "updated_at", "url_key"):
        if k in changes:
            raise UserError("mcp.field_fixed", k=k)
    key = str(id) if kind == "series" else int(id)
    row = st.db.execute(f"SELECT * FROM {kind} WHERE id = ?", (key,)).fetchone()
    if row is None:
        raise UserLookupError("mcp.item_not_found", kind=kind, id=id)
    visible = (q.doc_visible(st, key, include_internal, project) if kind == "document"
               else q.is_visible(st, kind, row, include_internal, project))
    if not visible:
        raise UserPermissionError("mcp.item_internal", kind=kind, id=id)
    unknown = set(changes) - set(row.keys()) - ({"publisher"} if kind == "document" else set())
    if unknown:
        raise UserError("mcp.unknown_fields", kind=kind, unknown=sorted(unknown))
    if kind == "document" and "url" in changes:
        raise UserError("mcp.document_url_fixed")
    if kind == "document" and "publisher" in changes:
        # publishing house by name or id (an unknown name creates the publisher); the journal is its own field
        name = changes.pop("publisher")
        if not name:
            changes["publisher_id"] = None
        else:
            exists = st.db.execute("SELECT 1 FROM publisher WHERE id = ?", (name,)).fetchone()
            changes["publisher_id"] = name if exists else st.publisher(name)
    refused = None
    if changes.get("status") == "verified" and not allow_verify:
        changes.pop("status")            # 0.3: sessions never verify; the note stays as the session's check
        refused = VERIFY_REFUSED
        if note:
            note = f"Session check (not an independent verification): {note.strip()}"
    verifying = changes.get("status") == "verified" and row["status"] != "verified" if "status" in row.keys() else False
    if verifying and not (note or "").strip():
        raise UserError("mcp.verified_status_needs_note")
    if note and "notes" in row.keys() and "notes" not in changes:
        prefix = "Verified: " if verifying else ""
        changes["notes"] = (f"{row['notes']} | " if row["notes"] else "") + prefix + note.strip()
    with st.batch(_actor()):
        diff = st.update(kind, key, changes) if changes else {}
        if tags:
            st.tag(kind, key, **_check_tags(st, tags, need_industry_topic=False))
        if verifying:
            st.log(kind, key, "verify", {"note": note})
        elif note:
            st.log(kind, key, "note", {"note": note})
    out = {"kind": kind, "id": id, "changed": {k: v[1] for k, v in diff.items()}, "tags_added": tags or None}
    if refused:
        out["warnings"] = [refused]
        out["status"] = st.db.execute(f"SELECT status FROM {kind} WHERE id = ?", (key,)).fetchone()[0]
    return out


def mark_checked(st: Store, series_id: str, next_expected: str | None = None, update_hint: str | None = None,
                 note: str | None = None, checked_on: str | None = None) -> dict:
    if not st.db.execute("SELECT 1 FROM series WHERE id = ?", (series_id,)).fetchone():
        raise UserLookupError("mcp.series_not_found", series_id=series_id)
    changes = {"last_checked": checked_on or date.today().isoformat()}
    if next_expected:
        changes["next_expected"] = next_expected
    if update_hint:
        changes["update_hint"] = update_hint
    with st.batch(_actor()):
        st.update("series", series_id, changes)
        st.log("series", series_id, "check", {**changes, "note": note})
    return {"series_id": series_id, **changes}


def forecast_list(st: Store, state: str = "due", industry=None, topic=None, include_internal=False,
                  project=None, limit: int = 20) -> dict:
    fc.due(st, mark=True, actor=_actor())
    f, p = q._filters(st, "forecast", industry=industry, topic=topic, include_internal=include_internal, project=project)
    states = {"due": ("due",), "open": ("open", "due"), "resolved": ("hit", "partly", "miss", "unresolvable"),
              "all": fc.OUTCOMES}
    if state not in states:
        raise UserError("mcp.bad_forecast_state")
    f.append(f"x.outcome IN ({','.join('?' * len(states[state]))})")
    p += list(states[state])
    rows = st.db.execute(f"SELECT x.* FROM forecast x WHERE {' AND '.join(f)}", p).fetchall()
    rows = sorted(rows, key=lambda r: q._period_key(r["target_period"]))
    out = []
    for r in rows[:limit]:
        s = q.summary(st, "forecast", r, include_internal, project, with_tags=False)
        if r["outcome"] in ("open", "due"):
            prop = fc.evaluate(st, r)
            if prop:
                s["proposal"] = {k: v for k, v in prop.items() if k != "forecast_id"}
        elif r["resolution_note"]:
            s["resolution_note"] = q.clip(r["resolution_note"], 200)
        out.append(s)
    return {"state": state, "total": len(rows), "forecasts": out}


# ---------------------------------------------------------------- tools
def fundus_search(text: str = "", kind: str | None = None, industry: str | None = None, topic: str | None = None,
                  region: str | None = None, since: str | None = None, status: str | None = None, limit: int = 20,
                  include_internal: bool = False, project: str | None = None, mode: str = "hybrid",
                  entity: str | None = None) -> str:
    """Search everything in Fundus BEFORE researching yourself; fundus_get gives the full record. text: ask in your
    own words, any language (hybrid: full-text + multilingual semantic + entities); empty lists the newest items of
    the filters. mode: hybrid | lexical | semantic. kind: observation | forecast | study | quote | practice | fact |
    series | exhibit. Filters: industry/topic/region, since, status, limit, include_internal/project, entity.
    Details: fundus_help('add')"""
    return _run(q.search_logged, _actor(), text, mode=mode, kind=kind, industry=industry, topic=topic, region=region,
                since=since, status=status, limit=limit, include_internal=include_internal, project=project,
                entity=entity)


def get_item(st: Store, kind: str, id, include_internal: bool = False, project: str | None = None) -> dict:
    """One full record with the independent review checks attached (internal fundus_get path)."""
    out = q.get(st, kind, id, include_internal=include_internal, project=project)
    if kind in rv.CHECK_KINDS and isinstance(out, dict):
        v = rv.verification(st, kind, id)
        if v["stage"] != "unchecked" or v["doubt"]:
            out["checks"] = v   # independent checks (people, Gemini): verified 1, confirmed 2+, disputed
    return out


def get_many(st: Store, refs: list, include_internal: bool = False, project: str | None = None) -> dict:
    """Batch fundus_get: refs like 'observation:4871' – the full records that exist, the refs that do not
    (not found, hidden or malformed) under 'missing'."""
    items, missing = [], []
    for r in refs or []:
        s = str(r)
        kind, _, iid = s.partition(":")
        if not kind or not iid:
            missing.append(s)
            continue
        try:
            items.append(get_item(st, kind, iid, include_internal=include_internal, project=project))
        except (LookupError, PermissionError):
            missing.append(s)
    return {"items": items, "missing": missing}


def fundus_get(kind: str | None = None, id: str | int | None = None, include_internal: bool = False,
               project: str | None = None, refs: list[str] | None = None) -> str:
    """Full record of one item – or several with refs=['observation:4871', …] → {"items": […], "missing": […]}.
    kind: observation | forecast | study | quote | practice | fact | series | document | exhibit; id. The record: all
    fields, document + publisher, tags, origin, change history, `checks` (independent review checks); an observation
    includes its whole series; `related` links entities and revisions. Internal items need include_internal=true or
    their project. Details: fundus_help('add')"""
    if refs is not None:
        return _run(get_many, refs, include_internal=include_internal, project=project)
    if kind is None or id is None:
        return _json({"error": "fundus_get needs kind and id (or refs=['kind:id', …])"})
    return _run(get_item, kind, id, include_internal=include_internal, project=project)


def fundus_entity(name: str, include_internal: bool = False, project: str | None = None) -> str:
    """Profile of an organisation, person or product (any spelling or abbreviation: 'USZ', 'Universitätsspital
    Zürich', 'McKinsey'): canonical name, aliases, parent/children, number of linked items by kind, role (publisher,
    organisation, speaker, subject, via, mentioned) and project, top items per role, and the 10 entities sharing most
    items with it. Then fundus_search(entity=…) for everything linked to it. Details: fundus_help('add')"""
    return _run(q.entity_profile, name, include_internal=include_internal, project=project)


def series_add(st: Store, id: str, name: str, unit: str | None = None, publisher: str | None = None,
               frequency: str | None = None, geo: str | None = None, population: str | None = None,
               method: str | None = None, comparability: str | None = None, update_hint: str | None = None,
               next_expected: str | None = None, notes: str | None = None,
               tags: dict | None = None, project: str | None = None) -> dict:
    """Create (or fill empty fields of) a time series; an identical definition under another id is reported, not
    duplicated (the write-time duplicate check of fundus_add_series)."""
    t = _check_tags(st, tags, need_industry_topic=False) if tags else None
    twin = _series_twin(st, id, name, unit, publisher, project)
    if twin:
        return {"series_id": twin, "created": False, "exists": f"series:{twin}",
                "note": f"already exists: series '{twin}' has the same definition (name, unit, publisher) – use it "
                        f"(fields.series_id) instead of a new id"}
    with st.batch(_actor()):
        sid, warning = _series(st, {"id": id, "name": name, "unit": unit, "publisher": publisher, "frequency": frequency,
                                   "geo": geo, "population": population, "method": method, "comparability": comparability,
                                   "update_hint": update_hint, "next_expected": next_expected, "notes": notes}, t)
    similar = [s for s in q.find_series(st, name, limit=6, include_internal=False, visible_project=project)
               if s["id"] != sid]
    for s in similar:
        s.pop("tags", None)
    out = {"series_id": sid, "similar_series": similar[:5]}
    if warning:
        out["warning"] = warning
    return out


def fundus_series(action: str = "get", series_id: str | None = None, text: str | None = None, limit: int = 20,
                  id: str | None = None, name: str | None = None, unit: str | None = None, publisher: str | None = None,
                  frequency: str | None = None, geo: str | None = None, population: str | None = None,
                  method: str | None = None, comparability: str | None = None, update_hint: str | None = None,
                  next_expected: str | None = None, notes: str | None = None, tags: dict | None = None,
                  project: str | None = None, include_internal: bool = False) -> str:
    """A time series. action='get' (default), series_id: definition, unit, publisher, comparability, update hint,
    all observations (value + source) and linked forecasts. action='find', text (limit): by words in name, id,
    publisher, unit or tags. action='add': id, name, unit, publisher, frequency, update_hint, next_expected, notes,
    tags, project – create or fill (an identical definition under another id is reported). Details: fundus_help('add')"""
    a = (action or "get").lower()
    if a == "get":
        if not series_id:
            return _json({"error": "action='get' needs series_id"})
        return _run(q.series, series_id, include_internal=include_internal, project=project)
    if a == "find":
        query = text if text is not None else series_id
        if not query:
            return _json({"error": "action='find' needs text"})
        return _run(q.find_series, query, limit=limit, include_internal=include_internal, project=project)
    if a == "add":
        if not id or not name:
            return _json({"error": "action='add' needs id (slug) and name (the metric definition in words)"})
        return _run(series_add, id, name, unit=unit, publisher=publisher, frequency=frequency, geo=geo,
                    population=population, method=method, comparability=comparability, update_hint=update_hint,
                    next_expected=next_expected, notes=notes, tags=tags, project=project)
    return _json({"error": "action must be get, find or add"})


def fundus_find_series(text: str, limit: int = 20, include_internal: bool = False, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_series(action='find')) Find time series by words in
    their name, id, publisher, unit or tags. Returns id, name, unit, publisher, number of periods and first/last
    period. Check this before creating a new series."""
    return _run(q.find_series, text, limit=limit, include_internal=include_internal, project=project)


def fundus_overview(industry: str | None = None, topic: str | None = None, region: str | None = None,
                    include_internal: bool = False, project: str | None = None) -> str:
    """'What do we have on X?' in one call: counts per kind, breakdown by topic/industry, top series (most periods),
    open/due forecasts, series and datasets waiting for an update check, newest items. industry/topic/region narrow
    it; include_internal / project reveal internal items. Start every research task here. Details: fundus_help('add')"""
    return _run(q.overview, industry=industry, topic=topic, region=region, include_internal=include_internal,
                project=project)


def fundus_update_targets(action: str = "list", industry: str | None = None, topic: str | None = None,
                          older_than_days: int = 180, limit: int = 30, ref: str | None = None,
                          next_expected: str | None = None, update_hint: str | None = None, note: str | None = None) -> str:
    """action='list' (default): series and datasets whose new edition is due (next_expected passed, never checked, or
    older_than_days), with last period, frequency and update_hint. action='mark_checked', ref: a series was checked
    today (ref='dataset:N' for datasets), also when nothing new was found; next_expected, update_hint, note.
    Details: fundus_help('add')"""
    if (action or "list").lower() == "mark_checked":
        if not ref:
            return _json({"error": "action='mark_checked' needs ref (a series id or 'dataset:N')"})
        if str(ref).startswith("dataset:"):
            from fundus import datasets
            return _run(lambda st: datasets.mark_checked(st, ref, next_expected=next_expected, update_hint=update_hint,
                                                         note=note, actor=_actor()))
        return _run(mark_checked, ref, next_expected=next_expected, update_hint=update_hint, note=note)
    if (action or "list").lower() != "list":
        return _json({"error": "action must be list or mark_checked"})
    return _run(q.update_targets, industry=industry, topic=topic, older_than_days=older_than_days, limit=limit)


def fundus_mark_checked(series_id: str, next_expected: str | None = None, update_hint: str | None = None,
                        note: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_update_targets(action='mark_checked', ref=…)) Record
    that a series – or a dataset: series_id='dataset:N' – was checked for a new edition today (also when nothing new
    was found). next_expected: ISO month ('2027-03') when the next edition is expected; for a dataset without it a
    passed next_expected moves on by its cadence (annual +12 months …), and its linked tracker series are checked too.
    update_hint: where/how to look next time."""
    if str(series_id).startswith("dataset:"):
        from fundus import datasets
        return _run(lambda st: datasets.mark_checked(st, series_id, next_expected=next_expected, update_hint=update_hint,
                                                     note=note, actor=_actor()))
    return _run(mark_checked, series_id, next_expected=next_expected, update_hint=update_hint, note=note)


def fundus_forecasts(action: str = "list", state: str = "due", industry: str | None = None, topic: str | None = None,
                     include_internal: bool = False, project: str | None = None, limit: int = 20, id: int | None = None,
                     outcome: str | None = None, actual_value: float | None = None, observation_id: int | None = None,
                     note: str | None = None) -> str:
    """action='list' (default): forecasts to follow up – state: due | open | resolved | all; a linked series with a
    usable actual carries a 'proposal' – NOT applied until you confirm. action='resolve': id, outcome (hit | partly |
    miss | unresolvable, or open/due to reopen), actual_value or observation_id, note. Internal forecasts need
    include_internal=true or their project. Details: fundus_help('add')"""
    if (action or "list").lower() == "resolve":
        if id is None or not outcome:
            return _json({"error": "action='resolve' needs id and outcome (hit | partly | miss | unresolvable)"})
        return _run(fc.resolve, int(id), outcome, actual_value=actual_value, observation_id=observation_id, note=note,
                    actor=_actor(), include_internal=include_internal, project=project)
    if (action or "list").lower() != "list":
        return _json({"error": "action must be list or resolve"})
    return _run(forecast_list, state=state, industry=industry, topic=topic, include_internal=include_internal,
                project=project, limit=limit)


def fundus_resolve_forecast(id: int, outcome: str, actual_value: float | None = None,
                            observation_id: int | None = None, note: str | None = None,
                            include_internal: bool = False, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_forecasts(action='resolve', …)) Resolve a forecast
    against reality. outcome: hit | partly | miss | unresolvable (or open/due to reopen, which clears actual value,
    observation and note). observation_id: the observation holding the actual value (its value is used if actual_value
    is omitted). note: how it was judged and from which source. Internal forecasts need include_internal=true or
    their project."""
    return _run(fc.resolve, int(id), outcome, actual_value=actual_value, observation_id=observation_id, note=note,
                actor=_actor(), include_internal=include_internal, project=project)


ADD_ITEM_FIELDS = ("kind", "fields", "document", "tags", "project", "series", "verified", "verification_note",
                   "source_key")


def add_items_batch(st: Store, items: list) -> dict:
    """fundus_add(items=[…]): add each item with the same validation as a single call; a failing item does not stop
    the others. Max 100 items per call."""
    if not isinstance(items, list):
        raise UserError("mcp.items_not_objects")
    if len(items) > 100:
        raise UserError("mcp.too_many_items")
    results, added, duplicates, errors = [], 0, 0, 0
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            errors += 1
            results.append({"index": i, "ok": False, "error": "item must be an object with kind, fields, …"})
            continue
        kw = {k: it[k] for k in ADD_ITEM_FIELDS if k in it}
        unknown = sorted(set(it) - set(ADD_ITEM_FIELDS))
        if unknown:
            errors += 1
            results.append({"index": i, "ok": False, "error": f"unknown item fields {unknown}"})
            continue
        try:
            out = add_item(st, kw.get("kind"), kw.get("fields") or {}, document=kw.get("document"), tags=kw.get("tags"),
                           project=kw.get("project") or "session", series=kw.get("series"),
                           verified=bool(kw.get("verified", False)), verification_note=kw.get("verification_note"),
                           source_key=kw.get("source_key"))
        except (LookupError, PermissionError, ValueError, TypeError, sqlite3.Error) as e:
            st.db.rollback()
            errors += 1
            results.append({"index": i, "ok": False, "error": str(e.args[0]) if e.args else str(e)})
            continue
        duplicate = not out.get("created", True)
        if duplicate:
            duplicates += 1
        else:
            added += 1
        entry = {"index": i, "ok": True, "ref": f"{out['kind']}:{out['id']}"}
        if duplicate:
            entry["duplicate"] = True
        results.append(entry)
    return {"results": results, "added": added, "duplicates": duplicates, "errors": errors}


def fundus_add(kind: str | None = None, fields: dict[str, Any] | None = None, document: dict[str, Any] | None = None,
               tags: dict[str, list[str]] | None = None, project: str = "session",
               series: dict[str, Any] | None = None, verified: bool = False, verification_note: str | None = None,
               source_key: str | None = None, items: list[dict] | None = None) -> str:
    """Write ONE new sourced finding back to Fundus – or several with items (max 100; a failing item does not stop
    the others). kind: observation | forecast | study | quote | practice | fact; fields per kind (see the help
    topic); document: {title, url, publisher, …} – always give url + publisher; tags {industry, topic, region};
    project; series {id, name, …}; verification_note – sessions never mark items verified. An item that already
    exists is not inserted again. items=[…] answers {"results": [{index, ok, ref | error | duplicate}, …], "added",
    "duplicates", "errors"}. Details: fundus_help('add')"""
    if items is not None:
        return _run(add_items_batch, items)
    if kind is None or fields is None:
        return _json({"error": "fundus_add needs kind and fields (or items=[{kind, fields, …}, …])"})
    return _run(add_item, kind, fields, document=document, tags=tags, project=project, series=series,
                verified=verified, verification_note=verification_note, source_key=source_key)


def fundus_add_series(id: str, name: str, unit: str | None = None, publisher: str | None = None,
                      frequency: str | None = None, geo: str | None = None, population: str | None = None,
                      method: str | None = None, comparability: str | None = None, update_hint: str | None = None,
                      next_expected: str | None = None, notes: str | None = None,
                      tags: dict[str, list[str]] | None = None, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_series(action='add', …)) Create (or fill empty fields
    of) a time series: a metric measured repeatedly in a comparable way. id: slug like 'cdk-dealer-ai-adoption'; name:
    the metric definition in words; frequency: annual|semiannual|quarterly|monthly|irregular|once; update_hint: where
    to look for the next edition; next_expected: ISO month. Run fundus_find_series first. Returns the id, similar
    existing series, and a warning if a series with this id already exists with a different definition. project: your
    project (its internal series count as similar too)."""
    return _run(series_add, id, name, unit=unit, publisher=publisher, frequency=frequency, geo=geo,
                population=population, method=method, comparability=comparability, update_hint=update_hint,
                next_expected=next_expected, notes=notes, tags=tags, project=project)


def fundus_update(kind: str, id: str | int, changes: dict[str, Any], note: str | None = None,
                  include_internal: bool = False, project: str | None = None) -> str:
    """Change fields of an existing item, series, document or dataset: correct a value/period, {'status': 'disputed'},
    {'visibility': 'internal'}, a note, tags, series next_expected, document publisher/journal; kind='dataset':
    title, description, visibility, keywords, tags, cadence fields. Internal items need include_internal=true or
    their project. {'status': 'verified'} is not applied (sessions never verify). Details: fundus_help('add')"""
    return _run(update_item, kind, id, changes, note=note, include_internal=include_internal, project=project)


def vocab_add(st: Store, facet: str, value: str, label: str, parent: str | None = None,
              description: str | None = None) -> dict:
    """Register a missing tag value (the implementation behind fundus_add_vocab)."""
    if facet not in ("industry", "topic", "region"):
        raise UserError("mcp.bad_facet")
    with st.batch(_actor()):
        v = st.add_vocab(facet, value, label, parent=parent, description=description)
        st.log("vocab", f"{facet}:{v}", "insert", {"label": label, "parent": parent})
    return {"facet": facet, "value": v}


def fundus_vocab(action: str = "list", facet: str | None = None, include_internal: bool = False,
                 project: str | None = None, value: str | None = None, label: str | None = None,
                 parent: str | None = None, description: str | None = None) -> str:
    """The controlled tag vocabulary. action='list' (default), facet (industry | topic | region): values with parent
    and usage count – use only these slugs in tags. action='add': facet, value, label, parent, description –
    register a missing value, only when nothing fits. Details: fundus_help('add')"""
    if (action or "list").lower() == "add":
        if not facet or not value or not label:
            return _json({"error": "action='add' needs facet, value and label"})
        return _run(vocab_add, facet, value, label, parent=parent, description=description)
    if (action or "list").lower() != "list":
        return _json({"error": "action must be list or add"})
    return _run(q.vocab, facet, include_internal=include_internal, project=project)


def fundus_add_vocab(facet: str, value: str, label: str, parent: str | None = None,
                     description: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_vocab(action='add', …)) Register a missing tag value
    (facet: industry | topic | region). Only when nothing in fundus_vocab fits; give a parent where a broader value
    exists and a one-line description."""
    return _run(vocab_add, facet, value, label, parent=parent, description=description)


def exhibit_get(st: Store, id_or_slug, include_internal: bool = False, project: str | None = None, script: bool = True) -> dict:
    out = ex.get(st, id_or_slug, include_internal=include_internal, project=project, script=script)
    ex.record_view(st, out["id"], "mcp")
    fb = rv.open_counts(st)["exhibits"].get(out["id"])
    if fb:
        out["feedback_open"] = fb
    stage = rv.slide_status(st, ids=[out["id"]]).get(out["id"])
    if stage and stage.get("stage"):
        out["review_status"] = stage   # verification stage: no_sources | unchecked | open | changed | checked | confirmed
    log = rv.changelog(st, out["id"])
    if log:
        out["changelog"] = log[:20]
    return out


def fundus_exhibit(id_or_slug: str, include_internal: bool = False, project: str | None = None, script: bool = True) -> str:
    """One stored slide/chart (exhibit) with everything needed to reuse or adapt it. id_or_slug: exhibit id,
    'project/set/slug', 'project/slug' or a unique slug. Returns the slide set, metadata (action title, so-what,
    sources, status), urls of the current render, all versions, deck memberships, links to Fundus items,
    review_status (stage + confidence) and – script=true – the generating Python source. Adapt it, then render.
    Details: fundus_help('slides')"""
    return _run(exhibit_get, id_or_slug, include_internal=include_internal, project=project, script=script)


def exhibit_add(st: Store, html: str, png: str, script: str | None = None, project: str | None = None,
                deck: str | None = None, note: str = "", set: str | None = None) -> dict:
    if not html or not png:
        raise UserError("mcp.html_png_required")
    return ex.register(st, html, png, script=script, project=project, deck=deck, note=note or "", actor=_actor(), set_ref=set)


def fundus_exhibit_add(html: str, png: str, script: str | None = None, project: str | None = None,
                       deck: str | None = None, note: str = "", set: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='add', refs=[html, png, …]))
    Register a rendered slide/chart manually (normally render.sh or `fundus render` does this automatically). html,
    png, script: absolute paths ON THE SPARK (the HTML page, its rendered PNG, optionally the generating .py – found
    automatically in the project's skripte/ otherwise). project: slug (default: from the path, e.g.
    ~/Projects/Clients/26_Northwind → northwind); deck: deck name if it is a deck copy; set: slide set slug
    (default: the set whose folder contains the PNG, else the project's default set). Identical content is not stored
    twice (status duplicate/deck_copy); a changed PNG, HTML or script becomes a new version. Returns exhibit id, set,
    slug, version and status."""
    return _run(exhibit_add, html, png, script=script, project=project, deck=deck, note=note, set=set)


def exhibit_set(st: Store, action: str = "list", project: str | None = None, title: str | None = None,
                folders: list[str] | str | None = None, slug: str | None = None, note: str | None = None) -> Any:
    if isinstance(folders, str):
        folders = [folders]
    if action == "create":
        if not project or not title:
            raise UserError("mcp.set_create_needs")
        return ex.create_set(st, project, title, folders or [], slug=slug, note=note, actor=_actor())
    if action == "list":
        return {"sets": ex.list_sets(st, project)}
    if action == "show":
        ref = slug or title
        if not ref:
            raise UserError("mcp.set_show_needs")
        return ex.show_set(st, ref, project=project)
    if action == "rename":
        if not slug or not title:
            raise UserError("mcp.set_rename_needs")
        return ex.rename_set(st, slug, title=title, note=note, project=project, actor=_actor())
    raise UserError("mcp.set_bad_action")


def fundus_exhibit_set(action: str = "list", project: str | None = None, title: str | None = None,
                       folders: list[str] | None = None, slug: str | None = None, note: str | None = None) -> str:
    """Slide sets (Foliensätze) of a project; every project has a default set ('main'). action='create': project,
    title (the FULL human name, never a file name), folders=[project-relative folders], slug, note – slides already
    registered under those folders move in. 'list' [project] · 'show' project + slug (or 'project/set' or id) ·
    'rename' slug + title. When the user starts a NEW slide set, create it first and render into its folder.
    Details: fundus_help('slides')"""
    return _run(exhibit_set, action, project=project, title=title, folders=folders, slug=slug, note=note)


def exhibit_lock(st: Store, action: str = "status", set: str | None = None, exhibit: str | None = None,
                 project: str | None = None, note: str | None = None) -> Any:
    from fundus import locks
    if action == "lock":
        return locks.lock(st, set_ref=set, exhibit=exhibit, project=project, note=note, actor=_actor())
    if action == "status":
        if exhibit:
            row = ex._resolve(st, exhibit, include_internal=True, project=ex._slug(project) if project else None)
            return {"exhibit": row["id"], "locked": locks.exhibit_lock(st, row["id"])}
        if set:
            row = ex.resolve_set(st, set, project)
            return {"set": row["id"], "locked": locks.set_lock(st, row["id"])}
        return locks.states(st, project)
    if action == "history":
        return {"locks": locks.history(st, project)}
    if action == "unlock":
        raise UserPermissionError("mcp.unlock_falk_only")
    raise UserError("mcp.lock_bad_action")


def fundus_exhibit_lock(action: str = "status", set: str | None = None, exhibit: str | None = None,
                        project: str | None = None, note: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='lock'|'lock_status'|
    'lock_history', …)) Archive locks. action='lock' freezes a slide set (set: 'project/set', id, or slug + project)
    or a single slide (exhibit: id or 'project/set/slug'), with an optional note (e.g. 'gehalten am 3.11.2026'). A
    locked slide takes no new version (re-renders are refused with status 'locked'), cannot move to another set, and a
    locked set takes no new slides, folder or name changes or deck-order changes; reviews and feedback still work.
    action='status' (set | exhibit | project) and action='history' [project]. There is NO unlock for agents – only
    Falk unlocks, in the portal or the terminal. To continue working on a locked slide or set, copy it with
    fundus_exhibit_copy (the copy is free)."""
    return _run(exhibit_lock, action, set=set, exhibit=exhibit, project=project, note=note)


def exhibit_copy(st: Store, exhibit: str | None = None, set: str | None = None, to_set: str | None = None,
                 title: str | None = None, folder: str | None = None, slug: str | None = None, version: int | None = None,
                 project: str | None = None) -> Any:
    from fundus import locks
    if bool(exhibit) == bool(set):
        raise UserError("mcp.copy_give_exhibit_or_set")
    if exhibit:
        return locks.copy_exhibit(st, exhibit, to_set=to_set, slug=slug, folder=folder, version=version, project=project, actor=_actor())
    if not title or not folder:
        raise UserError("mcp.copy_set_needs_title_folder")
    return locks.copy_set(st, set, title, folder, slug=slug, project=project, actor=_actor())


def fundus_exhibit_copy(exhibit: str | None = None, set: str | None = None, to_set: str | None = None,
                        title: str | None = None, folder: str | None = None, slug: str | None = None,
                        version: int | None = None, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='copy', …)) Copy slides – the
    way to continue working on a locked (archived) slide or set; copies are never locked. One slide: exhibit (id or
    'project/set/slug'), to_set (target set; default its own set if not locked), optional slug (new name, needed in
    the same set), folder (project-relative; default the target set's folder) and version (default the current). Its
    HTML and PNG are written as <slug>.html/.png into the folder and registered; then edit and re-render that copy. A
    whole set: set ('project/set' or id), title and folder of the NEW set (optional slug) – all slides and the set's
    deck orders are copied. Unmodified copies share the verification stage with their originals."""
    return _run(exhibit_copy, exhibit=exhibit, set=set, to_set=to_set, title=title, folder=folder, slug=slug,
                version=version, project=project)


def exhibit_trash(st: Store, action: str = "list", target: str | None = None, refs: list[str] | None = None,
                  trash_id: int | None = None, project: str | None = None) -> Any:
    from fundus import trash
    if action == "list":
        return trash.listing(st)
    if action == "trash":
        if not target or not refs:
            raise UserError("mcp.trash_needs_target_refs")
        return trash.trash(st, target, refs, project=project, actor=_actor())
    if action == "restore":
        if trash_id is None:
            raise UserError("mcp.restore_needs_trash_id")
        return trash.restore(st, trash_id, actor=_actor())
    raise UserError("mcp.trash_bad_action")


def fundus_exhibit_trash(action: str = "list", target: str | None = None, refs: list[str] | None = None,
                         trash_id: int | None = None, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='trash'|'restore'|
    'trash_list', …)) Delete slides, slide sets or projects – always into the trash (Papierkorb), never for good: it
    is emptied after 30 days or by Falk in the portal. Only when Falk asks for it. action='trash' with target 'slide'
    (refs: slide ids or 'project/set/slug'), 'set' (refs: 'project/set' or set id) or 'project' (refs: project slugs
    – all its slides, sets and decks; its evidence such as data points stays). Trashed slides leave decks, saved
    searches and the search; a render of the same file is skipped while it is in the trash. action='list': the trash
    with trash ids and days left. action='restore' with trash_id: back to where it was. Archived (locked) slides/sets
    and slides under review cannot be deleted."""
    return _run(exhibit_trash, action=action, target=target, refs=refs, trash_id=trash_id, project=project)


def exhibit_archive(st: Store, action: str = "list", target: str = "slide", refs: list[str] | None = None,
                    query: str | None = None, project: str | None = None) -> Any:
    from fundus import archive
    if action == "list":
        return archive.listing(st, query, project, limit=100)
    if not refs:
        raise UserError("mcp.action_needs_refs", action=action)
    if action == "archive":
        return archive.archive(st, target, refs, project=project, actor=_actor())
    if action == "unarchive":
        return archive.unarchive(st, target, refs, project=project, actor=_actor())
    raise UserError("mcp.archive_bad_action")


def fundus_exhibit_archive(action: str = "list", target: str = "slide", refs: list[str] | None = None,
                           query: str | None = None, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='archive'|'unarchive'|
    'archive_list', …)) Archive of slides: an archived slide stays findable by everyone (fundus_search,
    fundus_slide_search, saved searches, fundus_exhibit, decks – hits carry `archived`) but is no longer listed in its
    project and slide set in the portal. Nothing else changes (versions, decks, verification). action='archive' or
    'unarchive' with target 'slide' (refs: slide ids or 'project/set/slug'), 'set' (refs: 'project/set' or id – all
    its slides) or 'project' (refs: project slugs – all its slides); only when Falk asks for it. action='list'
    (optional query words, project): the archived slides. Not the same as a lock (a lock freezes a slide against
    changes)."""
    return _run(exhibit_archive, action=action, target=target, refs=refs, query=query, project=project)


def exhibit_favorite(st: Store, action: str = "list", refs: list[str] | None = None, project: str | None = None,
                     set: str | None = None) -> Any:
    from fundus import favorites
    if action == "list":
        return favorites.listing(st, project, set)
    if not refs:
        raise UserError("mcp.action_needs_refs", action=action)
    if action in ("add", "mark"):
        return favorites.mark(st, refs, True, actor=_actor())
    if action in ("remove", "unmark"):
        return favorites.mark(st, refs, False, actor=_actor())
    raise UserError("mcp.favorite_bad_action")


def fundus_exhibit_favorite(action: str = "list", refs: list[str] | None = None, project: str | None = None,
                            set: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='favorite', refs, on=…) to mark
    or unmark, fundus_slides(['favorites']) or fundus_slide_search(favorites=True) to list) Favourite slides (a star;
    Falk sets it in the portal, sessions can set it too). action='add' or 'remove' with refs (slide ids or
    'project/set/slug') marks or unmarks them – set it when Falk calls a slide a favourite or asks you to; nothing
    else about the slide changes. action='list' (optional project, set): the favourites with stage and urls."""
    return _run(exhibit_favorite, action=action, refs=refs, project=project, set=set)


def fundus_exhibit_manage(action: str, refs: list[str] | None = None, target: str = "slide", to: str | None = None,
                          project: str | None = None, note: str | None = None, set: str | None = None,
                          slug: str | None = None, folder: str | None = None, version: int | None = None,
                          on: bool = True, title: str | None = None, deck: str | None = None,
                          query: str | None = None) -> str:
    """The lifecycle of slides, sets and projects – trash, move, archive, lock and favourites only when Falk asks.
    'copy': refs=[source]; target 'slide' (to=to_set, slug, folder, version) or 'set' (title=) – continue working on a locked
    slide or set; copies are never locked. 'move': target, refs, to. 'trash'/'restore'/'trash_list': into the trash
    (30 days; emptying is Falk's). 'archive'/'unarchive'/'archive_list': findable but not listed. 'lock' (set= or
    refs=[slide]) / 'lock_status' / 'lock_history' – NO unlock (only Falk). 'favorite': refs, on. 'add': refs=[html,
    png(, script)]. Details: fundus_help('slides')"""
    a = (action or "").lower()
    ref0 = (refs or [None])[0]

    def _copy(st: Store):
        if target == "set":
            source = ref0 or set
            if not source:
                raise UserError("mcp.copy_set_needs_set")
            src = ex.resolve_set(st, source, project)
            return locks.copy_set(st, source, title or src["title"], folder or "exhibits", slug=slug, project=project,
                                  actor=_actor())
        if not ref0:
            raise UserError("mcp.copy_give_slide")
        return locks.copy_exhibit(st, ref0, to_set=to, slug=slug, folder=folder, version=version, project=project,
                                  actor=_actor())

    if a == "copy":
        from fundus import locks
        return _run(_copy)
    if a == "move":
        return _run(exhibit_move, target=target, refs=refs or [], to=to or "", project=project)
    if a in ("trash", "restore", "trash_list"):
        tid = int(ref0) if a == "restore" and ref0 is not None else None
        return _run(exhibit_trash, action={"trash": "trash", "restore": "restore", "trash_list": "list"}[a],
                    target=target, refs=refs, trash_id=tid, project=project)
    if a in ("archive", "unarchive", "archive_list"):
        return _run(exhibit_archive, action={"archive": "archive", "unarchive": "unarchive",
                                             "archive_list": "list"}[a], target=target, refs=refs, query=query,
                    project=project)
    if a in ("lock", "lock_status", "lock_history", "unlock"):
        mapped = {"lock": "lock", "lock_status": "status", "lock_history": "history", "unlock": "unlock"}[a]
        return _run(exhibit_lock, mapped, set=set, exhibit=ref0, project=project, note=note)
    if a == "favorite":
        return _run(exhibit_favorite, "add" if on else "remove", refs=refs or [], project=project, set=set)
    if a == "add":
        if not refs or len(refs) < 2:
            return _json({"error": "action='add' needs refs=[html, png] (optionally [html, png, script])"})
        return _run(exhibit_add, refs[0], refs[1], script=refs[2] if len(refs) > 2 else None, project=project,
                    deck=deck, note=note or "", set=set)
    return _json({"error": "action must be copy, move, trash, restore, trash_list, archive, unarchive, archive_list, "
                           "lock, lock_status, lock_history, favorite or add"})


def dataset_add(st: Store, paths: list[str], title: str | None = None, description: str | None = None,
                source_title: str | None = None, publisher: str | None = None, url: str | None = None, license: str | None = None,
                published: str | None = None, project: str | None = None, visibility: str = "public", dataset: str | None = None,
                note: str | None = None, keywords: list[str] | None = None, frequency: str | None = None,
                next_expected: str | None = None, update_hint: str | None = None, kind: str | None = None,
                crosswalk: dict | None = None, code_systems: dict | None = None, inputs: list | None = None,
                table_scope: str | None = None, reference: bool = False, retrieved_at: str | None = None,
                script: str | None = None, text: bool = False, identifier: str | None = None, jurisdiction: str | None = None,
                act_type: str | None = None, issuer: str | None = None, valid_from: str | None = None,
                valid_to: str | None = None, version_label: str | None = None, published_at: str | None = None,
                source_url: str | None = None, assign_project=None, folder: str | None = None, sketch: str | None = None,
                origin: str | None = None, drop_source: bool = False) -> Any:
    from fundus import project_data
    targets = project_data.json_projects(assign_project)
    for p_ in targets:
        project_data._project(p_)              # a bad project slug fails before any file is copied
    res = _dataset_add_files(st, paths, title=title, description=description, source_title=source_title, publisher=publisher,
                             url=url, license=license, published=published, project=project, visibility=visibility,
                             dataset=dataset, note=note, keywords=keywords, frequency=frequency, next_expected=next_expected,
                             update_hint=update_hint, kind=kind, crosswalk=crosswalk, code_systems=code_systems, inputs=inputs,
                             table_scope=table_scope, reference=reference, retrieved_at=retrieved_at, script=script, text=text,
                             identifier=identifier, jurisdiction=jurisdiction, act_type=act_type, issuer=issuer,
                             valid_from=valid_from, valid_to=valid_to, version_label=version_label, published_at=published_at,
                             source_url=source_url, sketch=sketch, origin=origin, drop_source=drop_source)
    if targets:                               # shown in the portal under these projects, below their slide sets
        res["projects"] = [{k: a[k] for k in ("project", "folder") if a.get(k)}
                           for a in project_data.assign_many(st, res["dataset"], targets, folder=folder, actor=_actor())]
    return res


def _dataset_add_files(st: Store, paths, title=None, description=None, source_title=None, publisher=None, url=None, license=None,
                       published=None, project=None, visibility="public", dataset=None, note=None, keywords=None, frequency=None,
                       next_expected=None, update_hint=None, kind=None, crosswalk=None, code_systems=None, inputs=None,
                       table_scope=None, reference=False, retrieved_at=None, script=None, text=False, identifier=None,
                       jurisdiction=None, act_type=None, issuer=None, valid_from=None, valid_to=None, version_label=None,
                       published_at=None, source_url=None, sketch=None, origin=None, drop_source=False) -> dict:
    from fundus import datasets
    if reference:
        from fundus import dataset_catalog as cat
        ps = paths if isinstance(paths, list) else [paths]
        if len(ps) != 1:
            raise UserError("mcp.reference_one_path")
        if dataset:
            raise UserError("mcp.reference_no_version")
        res = cat.add_reference(st, ps[0], title=title, description=description, source_title=source_title, publisher=publisher,
                                url_=url, license=license, published=published, project=project, visibility=visibility,
                                frequency=frequency, next_expected=next_expected, update_hint=update_hint, note=note,
                                retrieved_at=retrieved_at, script=script, keywords=keywords, actor=_actor(), origin=origin)
        if (sketch or "").strip():   # before the background describer wakes
            st.db.execute("UPDATE dataset SET sketch = ? WHERE id = ?", (sketch.strip()[:4000], res["dataset"]))
            st.db.commit()
        _photo_wake.set()
        res["portal"] = f"{ex.PUBLIC_URL}/portal/#daten?d={res['slug']}"
        res["description"] = ("queued: the local model describes it from README/Markdown files and the file listing only "
                              "(never the data); the folder is checked nightly (fundus datasets locations)")
        return res
    res = datasets.add(st, paths if isinstance(paths, list) else [paths], title=title, description=description,
                       source_title=source_title, publisher=publisher, url_=url, license=license, published=published,
                       project=project, visibility=visibility, dataset=dataset, note=note, keywords=keywords,
                       frequency=frequency, next_expected=next_expected, update_hint=update_hint, actor=_actor(),
                       kind=kind, crosswalk=crosswalk, code_systems=code_systems, inputs=inputs, table_scope=table_scope,
                       retrieved_at=retrieved_at, script=script, text=text, identifier=identifier, jurisdiction=jurisdiction,
                       act_type=act_type, issuer=issuer, valid_from=valid_from, valid_to=valid_to, version_label=version_label,
                       published_at=published_at, source_url=source_url, sketch=sketch, origin=origin, drop_source=drop_source)
    _photo_wake.set()                         # the background worker describes it with the local model
    res["portal"] = f"{ex.PUBLIC_URL}/portal/#daten?d={res['slug']}"
    res["description"] = ("queued: the local model describes the text from its metadata, beginning (title, preamble) and headings "
                          "only – the text is not parsed or analysed" if res.get("text") else
                          "queued: the local model describes the documents from the file list and the beginning of a few of "
                          "them (capped, never the full texts)" if not res.get("tables") else
                          "queued: the local model writes a summary, keywords and column meanings in the background (~10-60 s)")
    return res


def fundus_dataset_add(paths: list[str], title: str | None = None, description: str | None = None,
                       source_title: str | None = None, publisher: str | None = None, url: str | None = None,
                       license: str | None = None, published: str | None = None, project: str | None = None,
                       visibility: str = "public", dataset: str | None = None, note: str | None = None,
                       keywords: list[str] | None = None, frequency: str | None = None, next_expected: str | None = None,
                       update_hint: str | None = None, kind: str | None = None, crosswalk: dict | None = None,
                       code_systems: dict | None = None, inputs: list | None = None, table_scope: str | None = None,
                       reference: bool = False, retrieved_at: str | None = None, script: str | None = None,
                       text: bool = False, identifier: str | None = None, jurisdiction: str | None = None,
                       act_type: str | None = None, issuer: str | None = None, valid_from: str | None = None,
                       valid_to: str | None = None, version_label: str | None = None, published_at: str | None = None,
                       source_url: str | None = None, assign_project: str | list[str] | None = None,
                       folder: str | None = None, sketch: str | None = None, origin: str | None = None,
                       drop_source: bool = False) -> str:
    """Store a dataset in Fundus – data files on the Spark: tables (CSV/TSV, Excel with every sheet, JSON/JSONL,
    Parquet; also many GB) and accompanying documents (codebook, method); each table gets a Parquet copy and a column
    profile, the local model describes it. Give title, description, source/publisher/url/license/published, project;
    non-public: visibility='internal'. dataset=<ref>: a NEW VERSION. Regularly published: frequency, next_expected,
    update_hint. reference=true: raw data that stays where it is. Details: fundus_help('datasets')"""
    return _run_own(dataset_add, paths, title=title, description=description, source_title=source_title, publisher=publisher,
                    url=url, license=license, published=published, project=project, visibility=visibility, dataset=dataset,
                    note=note, keywords=keywords, frequency=frequency, next_expected=next_expected, update_hint=update_hint,
                    kind=kind, crosswalk=crosswalk, code_systems=code_systems, inputs=inputs, table_scope=table_scope,
                    reference=reference, retrieved_at=retrieved_at, script=script, text=text, identifier=identifier,
                    jurisdiction=jurisdiction, act_type=act_type, issuer=issuer, valid_from=valid_from, valid_to=valid_to,
                    version_label=version_label, published_at=published_at, source_url=source_url,
                    assign_project=assign_project, folder=folder, sketch=sketch, origin=origin, drop_source=drop_source)


def fundus_dataset_search(question: str = "", project: str | None = None, include_internal: bool = False,
                          limit: int = 20, kind: str | None = None, code_system: str | None = None,
                          stale: bool = False, ai: bool = False, lifecycle: str | None = None,
                          jurisdiction: str | None = None, act_type: str | None = None) -> str:
    """Find datasets in Fundus before an analysis – BEFORE downloading elsewhere. question: what the data should
    contain (titles, descriptions, keywords, column meanings, code systems, source; empty = all). kind: 'data' |
    'crosswalk' | 'text'. project, code_system, stale=true, include_internal, lifecycle. ai=true: a question
    answered by the LOCAL model from the descriptions only (~1–2 min). Check a hit with fundus_dataset(ref).
    Details: fundus_help('datasets')"""
    from fundus import datasets, dataset_catalog as cat
    if ai:
        from fundus import dataset_ask
        return _run_own(lambda st: dataset_ask.ask(st, question, include_internal=include_internal, project=project,
                                                   visible_project=project, actor=_actor()))

    def run(st):
        res = datasets.search(st, question, project=project, include_internal=include_internal, limit=min(int(limit or 20), 100),
                              visible_project=project, kind=kind, code_system=code_system, stale=stale, lifecycle=lifecycle,
                              jurisdiction=jurisdiction, act_type=act_type)
        if question and _via_transport():
            cat.log_uses(st, [x["id"] for x in res["datasets"][:5]], "search_hit", actor=_actor(), project=project)
        return res
    return _run(run)


def crosswalk_run(st: Store, system_from: str | None = None, system_to: str | None = None,
                  codes: list[str] | str | None = None, at: str | None = None, limit: int = 500,
                  include_internal: bool = False, project: str | None = None) -> dict:
    """The implementation behind fundus_crosswalk and fundus_dataset(action='crosswalk')."""
    from fundus import datasets
    if not system_from and not system_to:
        return {"code_systems": datasets.code_system_registry(st, include_internal, project),
                "crosswalks": datasets.crosswalks(st, include_internal=include_internal, project=project)}
    if not (system_from and system_to):
        return {"crosswalks": datasets.crosswalks(st, system_from, system_to, include_internal, project)}
    return datasets.crosswalk_lookup(st, system_from, system_to, codes=codes, at=at, limit=min(int(limit or 500), 5000),
                                     include_internal=include_internal, project=project)


def fundus_crosswalk(system_from: str | None = None, system_to: str | None = None, codes: list[str] | str | None = None,
                     at: str | None = None, limit: int = 500, include_internal: bool = False, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_dataset(action='crosswalk', …)) Code crosswalks
    (industry, geography, size, AI technique … – datasets of kind 'crosswalk'). Without systems: the code systems
    Fundus knows (on dataset columns and in crosswalks) and all crosswalks. With system_from and system_to (e.g.
    'SIC-SEC', 'NAICS-2022'; spelling is forgiving): the mapping rows – codes (one or a list) narrows them, at (ISO
    date) keeps rows valid then. Each row: from_code/label, to_code/label, weight, relation (1:1, n:1, 1:n, m:n),
    quality, and the crosswalk dataset it comes from; a crosswalk stored the other way round is read backwards
    ('reverse'). No crosswalk yet: store one with fundus_dataset_add(kind='crosswalk', crosswalk={…})."""
    return _run_own(crosswalk_run, system_from=system_from, system_to=system_to, codes=codes, at=at, limit=limit,
                    include_internal=include_internal, project=project)


def dataset_one(st: Store, ref: str, action: str = "get", sql: str | None = None, table: str | None = None,
                offset: int = 0, limit: int = 50, project: str | None = None, include_internal: bool = False,
                changes: dict | None = None, at: str | None = None, version: int | None = None,
                folder: str | None = None, confirm: bool = False, delete_source: bool = False,
                all_versions: bool = False) -> Any:
    from fundus import datasets, dataset_catalog as cat, dataset_texts as tx
    if action in ("assign", "unassign"):      # portal projects: the dataset shows under the project below its slide sets
        from fundus import project_data
        if not project:
            raise UserError("mcp.action_needs_project", action=action)
        out = (project_data.assign(st, ref, project, folder=folder, actor=_actor()) if action == "assign"
               else project_data.unassign(st, ref, project, actor=_actor()))
        out["projects"] = project_data.dataset_projects(st, out["dataset"])
        return out
    d = datasets.get(st, ref, include_internal=include_internal, project=project)
    def log(tool, detail=None):
        # only real MCP calls count as use: another process importing fundus_dataset (the Research-Dashboard timer:
        # ~20,000 'show' rows a day until 0.3) is not a session using the dataset
        if _via_transport():
            cat.log_use(st, d["id"], tool, actor=_actor(), project=project, detail=detail)
    if action == "get":
        log("show")
        return d
    if action == "update":
        if not changes:
            raise UserError("mcp.update_needs_changes", items=', '.join(sorted(datasets.EDITABLE)))
        out = datasets.update(st, ref, changes, actor=_actor())
        log("update", sorted(changes))
        return out
    if action == "preview":
        out = datasets.preview(st, ref, table=table, offset=offset, limit=limit)
        log("preview", {"table": out.get("table"), "offset": offset})
        return out
    if action == "query":
        if not sql:
            raise UserError("mcp.query_needs_sql")
        out = datasets.query(st, ref, sql, limit=limit or 500)
        log("query", sql[:300])
        return out
    if action == "at":
        if not at:
            raise UserError("mcp.at_needs_date")
        log("show", {"at": at})
        return tx.version_at(st, ref, at, include_internal=include_internal, project=project)
    if action == "version":
        if version is None or not changes:
            raise UserError("mcp.version_needs_changes", items=', '.join(tx.VERSION_FIELDS))
        out = tx.set_version(st, ref, int(version), changes, actor=_actor())
        log("update", {"version": version, "fields": sorted(changes)})
        return out
    if action == "redescribe":            # the local model writes summary, keywords, tags and column meanings again
        out = datasets.redescribe(st, d["id"])
        log("update", {"redescribe": True})
        _photo_wake.set()                 # the background worker picks it up within seconds
        return {**out, "note": "queued: the local model describes the dataset again (own description and sketch stay)"}
    if action in ("rehydrate", "request"):  # obtain evicted raw data again with the recipe (background process)
        from fundus import dataset_storage as dst
        out = dst.start_rehydrate(st, d["id"])
        log("update", {"rehydrate": True})
        return out
    if action == "evict":                 # evict re-obtainable raw data (origin downloaded + recipe); confirm=false: plan only
        from fundus import dataset_storage as dst
        out = dst.evict(st, d["id"], delete_source=delete_source, all_versions=all_versions, dry_run=not confirm, actor=_actor())
        if confirm:
            log("update", {"evict": True})
        return out
    raise UserError("mcp.dataset_bad_action")


def fundus_dataset(ref: str | None = None, action: str = "get", sql: str | None = None, table: str | None = None,
                   offset: int = 0, limit: int = 50, project: str | None = None, include_internal: bool = False,
                   changes: dict | None = None, at: str | None = None, version: int | None = None,
                   folder: str | None = None, confirm: bool = False, delete_source: bool = False,
                   all_versions: bool = False, system_from: str | None = None, system_to: str | None = None,
                   codes: list[str] | str | None = None) -> str:
    """One dataset (or the code crosswalks). action='get' (default): description, source, tables with every column
    and the local file paths (load directly: pandas.read_parquet / duckdb); also inputs, citation, lineage, uses.
    'preview' · 'query' (read-only SQL) · 'update' (changes dict) · 'at' · 'version' · 'assign'/'unassign' (portal
    project) · 'redescribe' · 'rehydrate'/'evict' (evict only on Falk's instruction). action='crosswalk':
    system_from + system_to (+ codes, at, limit) – mapping rows. Details: fundus_help('datasets')"""
    if (action or "get").lower() == "crosswalk":
        return _run_own(crosswalk_run, system_from=system_from, system_to=system_to, codes=codes, at=at, limit=limit,
                        include_internal=include_internal, project=project)
    if not ref:
        return _json({"error": "fundus_dataset needs ref (or action='crosswalk')"})
    return _run_own(dataset_one, ref, action=action, sql=sql, table=table, offset=offset, limit=limit, project=project,
                    include_internal=include_internal, changes=changes, at=at, version=version, folder=folder, confirm=confirm,
                    delete_source=delete_source, all_versions=all_versions)        # own connection: a long query must not block the other tools


def exhibit_move(st: Store, target: str, refs: list[str], to: str, project: str | None = None) -> Any:
    from fundus import trash
    return trash.move(st, target, refs, to, project=project, actor=_actor())


def fundus_exhibit_move(target: str, refs: list[str], to: str, project: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_exhibit_manage(action='move', target, refs, to))
    Move slides, slide sets or projects – only when Falk asks for it. target 'slide': refs (slide ids or
    'project/set/slug') into the set `to` ('project/set' or set id; any project). target 'set': refs ('project/set'
    or id) into the project `to`. target 'project': refs (project slugs) merged into the project `to` – their sets
    move over, their main set's slides join the target's main set. The files stay where they are: the next render of
    a moved slide adds a version to it at its new place. A name taken in the target gets a suffix (-2). Archived
    (locked) slides/sets and slides under review cannot be moved."""
    return _run(exhibit_move, target=target, refs=refs, to=to, project=project)


def exhibit_deck(st: Store, action: str = "set", project: str | None = None, name: str | None = None,
                 slides: list[str] | None = None, title: str | None = None, set: str | None = None, pdf: str | None = None,
                 version: str = "deck", only_ready: bool = False) -> Any:
    from fundus import decks
    if action == "pptx":
        from fundus import pptx_export as pe
        if not name:
            raise UserError("mcp.pptx_needs_name")
        if version not in pe.VERSIONS:
            raise UserError("mcp.bad_pptx_version", items=', '.join(pe.VERSIONS))
        seq = decks.get_sequence(st, name, project=project)
        out = pe.default_out(st, deck=seq["id"])
        res = pe.export(st, deck=seq["id"], out=out, version=version, only_ready=bool(only_ready))
        res["url"] = f"{ex.PUBLIC_URL}/api/exhibits/export.pptx?deck={seq['id']}&version={version}"
        return res
    if action == "set":
        if not project or not name or not slides:
            raise UserError("mcp.deck_set_needs")
        return decks.set_sequence(st, project, name, slides, title=title, set_ref=set, pdf=pdf, actor=_actor())
    if action == "list":
        return {"decks": decks.list_sequences(st, project)}
    if action == "show":
        if not name:
            raise UserError("mcp.deck_show_needs")
        return decks.get_sequence(st, name, project=project)
    if action == "pdf":
        if not pdf:
            raise UserError("mcp.deck_pdf_needs")
        out = decks.import_pdf(st, pdf, project=project, name=name, actor=_actor())
        if title and isinstance(out, dict) and out.get("id"):
            decks.rename_sequence(st, out["id"], title, actor=_actor())
            out["title"] = " ".join(title.split())
        return out
    if action == "rename":
        if not name or not title:
            raise UserError("mcp.deck_rename_needs")
        return decks.rename_sequence(st, name, title, project=project, actor=_actor())
    raise UserError("mcp.deck_bad_action")


def fundus_exhibit_deck(action: str = "set", project: str | None = None, name: str | None = None,
                        slides: list[str] | None = None, title: str | None = None, set: str | None = None,
                        pdf: str | None = None, version: str = "deck", only_ready: bool = False) -> str:
    """The slide ORDER of a deck – pass it whenever you assemble, reorder or streamline a deck. action='set':
    project, name, slides = the PNG paths on the Spark or exhibit refs in slide order, title = the FULL human name
    (never a file name), set, pdf; calling again replaces the order; from a deck script use mck.fundus_deck. 'list'
    [project] · 'show' name · 'pdf' pdf=<path> [title] · 'rename' name + title · 'pptx' (version, only_ready).
    Details: fundus_help('slides')"""
    return _run(exhibit_deck, action, project=project, name=name, slides=slides, title=title, set=set, pdf=pdf,
                version=version, only_ready=only_ready)


def review_tool(st: Store, action: str = "list", project: str | None = None, slides: list[str] | None = None,
                set: str | None = None, deck: str | None = None, title: str | None = None, people: list[str] | None = None,
                focus: list[str] | None = None, review: int | None = None, person: str | None = None,
                expires_days: int = rv.EXPIRES_DAYS, model: str | None = None, iterations: int | None = None,
                loop: int | None = None, refs: list[str] | None = None) -> Any:
    from fundus import review_loop as rl
    if refs and action in ("share", "gemini", "loop"):   # saved searches, sets, decks → the slides of one project
        from fundus import slide_search as ss
        got = ss.resolve_refs(st, refs)
        projs = sorted({s["project"] for s in got["slides"]})
        if project:
            project = ex._slug(project)
        elif len(projs) == 1:
            project = projs[0]
        else:
            raise UserError("mcp.review_several_projects", items=', '.join(projs))
        slides = [str(s["id"]) for s in got["slides"] if s["project"] == project]
        if not slides:
            raise UserError("mcp.no_slides_of_project", project=project, refs=refs)
        set = deck = None
    if action == "loop":
        if not project:
            raise UserError("mcp.loop_needs")
        out = rl.start(st, project, slides=slides, set_ref=set, deck=deck, iterations=iterations, focus=focus, model=model, by=_actor())
        if _IN_SERVER:
            rl.tick(st, _start_gemini)
        out = rl.status(st, out["loop"])
        out["note"] = (f"Gemini checks now; up to {out['max_rounds']} rounds. Ask fundus_review(action='loop_status', loop={out['loop']}) "
                       "– when it says your_turn, work in the errors (fundus_feedback → re-render → fundus_feedback_resolve for "
                       "every point); the next round starts by itself. It ends early once no slide needs changes.")
        return out
    if action == "loop_status":
        if _IN_SERVER:
            rl.tick(st, _start_gemini)
        return rl.status(st, loop, project=project)
    if action == "loop_stop":
        if loop is None:
            loop = rl.status(st, None, project=project)["loop"]
        return rl.stop(st, loop)
    if action in ("share", "gemini"):
        if not project:
            raise UserError("mcp.action_needs_slides", action=action)
        if action == "share" and not people:
            raise UserError("mcp.share_needs_people")
        out = rv.create(st, project, slides=slides, set_ref=set, deck=deck, title=title,
                        people=people if action == "share" else [], gemini=action == "gemini", focus=focus,
                        expires_days=expires_days, model=model, actor=_actor())
        if out.get("gemini"):
            _start_gemini(out["id"])
            out["note"] = ("Gemini checks the slides now (about 20-60 s per slide); the findings arrive in fundus_feedback. "
                           "Progress: fundus_review(action='show', review=…).")
        return out
    if action == "list":
        return {"reviews": rv.list_reviews(st, project)}
    if action == "people":
        return {"reviewers": rv.list_reviewers(st, include_ai=True)}
    if action == "models":
        from fundus import gemini as gm
        return gm.models()
    if review is None:
        raise UserError("mcp.action_needs_review", action=action)
    if action == "show":
        return rv.get(st, review)
    if action == "invite":
        return rv.invite(st, review, people or ([person] if person else []), actor=_actor())
    if action == "revoke":
        if not person:
            raise UserError("mcp.revoke_needs_person")
        return rv.revoke(st, review, person, actor=_actor())
    if action == "close":
        return rv.close(st, review, actor=_actor())
    if action == "purge":
        return rv.purge(st, review, actor=_actor())
    if action == "rerun":
        _start_gemini(int(review), retry=True)
        return {"review": int(review), "note": "Gemini checks the slides that failed or are missing again"}
    raise UserError("mcp.review_bad_action")


def fundus_review(action: str = "list", project: str | None = None, slides: list[str] | None = None,
                  set: str | None = None, deck: str | None = None, title: str | None = None,
                  people: list[str] | None = None, focus: list[str] | None = None, review: int | None = None,
                  person: str | None = None, expires_days: int = 30, model: str | None = None,
                  iterations: int | None = None, loop: int | None = None, refs: list[str] | None = None) -> str:
    """Release slides for review. action='share': project + slides | set | deck + people (names 'Name, Vorname') –
    people check by personal link. action='gemini': an AI check on Vertex AI. Also 'list' · 'show' · 'invite' ·
    'revoke' · 'close' · 'people' · 'models' · 'rerun'. Slides freeze at their current version; feedback arrives in
    fundus_feedback. action='loop': a Gemini check loop (iterations default 5, max 8) – work in the errors
    (fundus_feedback → re-render → fundus_feedback_resolve for every point); 'loop_status' (your_turn) · 'loop_stop'.
    Details: fundus_help('slides')"""
    return _run(review_tool, action, project=project, slides=slides, set=set, deck=deck, title=title, people=people,
                focus=focus, review=review, person=person, expires_days=expires_days, model=model, iterations=iterations,
                loop=loop, refs=refs)


def fundus_feedback(project: str | None = None, set: str | None = None, review: int | None = None,
                    exhibit: str | None = None, status: str = "open", claim: bool = True, by: str | None = None,
                    limit: int = 200, source: str | None = None) -> str:
    """The feedback inbox – points grouped per slide: ref, current version, urls, paths and every point (id, author, kind,
    severity, verdict, target, text, note, age_days). Each point also carries review_mode, slide_verdict, scope ('set' for
    a whole-set note), overlay_png/overlay_path and, for a fix without a note, a pseudo-point needs_owner_input
    ('Falk fragen'). Filter by project, set, review or exhibit; status: open | decision | done | all; source: owner | person | ai.
    claim=true marks them in progress. Details: fundus_help('slides')"""
    return _run(rv.inbox, project=project, set_ref=set, review=review, exhibit=exhibit, status=status,
                claim=claim and status == "open", by=by or _session_name(), limit=limit, source=source)


def fundus_feedback_resolve(ids: list[str], outcome: str, note: str = "", version: int | None = None,
                            by: str | None = None) -> str:
    """Close feedback points (ids like 'F-118'): outcome='incorporated' (note = what you changed; the slide needs a
    newer version than the reviewed one – render first or pass version) · 'answered' (nothing changed, note why) ·
    'rejected' (note the reason) · 'decision' (Falk decides) · 'as_proposed' (worked in exactly as proposed; slides
    without a newer version come back under 'skipped'). Details: fundus_help('slides')"""
    out = _run(rv.resolve, ids, outcome, note, version=version, by=by or _session_name(), actor=_actor())
    _loop_tick()          # the last open error of a loop round processed: the next round starts at once
    return out


def fundus_exhibit_link(exhibit: str, items: list[str], remove: bool = False) -> str:  # items may include 'dataset:N'
    """Link a slide to the Fundus items it shows so reviewers can check exactly these: items like 'observation:4871',
    'series:…' (data) or 'document:45' (source); remove=true drops links. New slides do this at render time with
    mck.page(..., fundus=[…]). Returns the sources and data points with their verification stage.
    Details: fundus_help('slides')"""
    return _run(rv.link_items, exhibit, items, remove=remove, actor=_actor())


def _slide_search(question, years=None, min_confidence=None, levels=None, project=None, kind=None, limit=40,
                  aspects=True, include_internal=False, visible_project=None, lang=None, favorites=False) -> dict:
    """Retrieval under the store lock; the aspect grouping by the local LLM (seconds) runs outside it."""
    from fundus import slide_search as ss
    with _lock:
        out = ss.search(_store(), question, years=years, min_confidence=min_confidence, levels=levels, project=project, kind=kind,
                        limit=limit, aspects=False, include_internal=include_internal, visible_project=visible_project,
                        favorites=favorites)
    if aspects and out["question"]:
        asp, unrelated, note = ss.group_aspects(out["question"], out["slides"], lang=lang)
        out["aspects"] = asp
        if unrelated:
            out["unrelated"] = unrelated
        if note:
            out["aspects_note"] = note
    return out


def fundus_slide_search(action: str = "search", question: str = "", year: str | None = None,
                        min_confidence: int | None = None, project: str | None = None, kind: str | None = None,
                        limit: int = 40, aspects: bool = True, include_internal: bool = False,
                        save_as: str | None = None, favorites: bool = False, ref: str | None = None) -> str:
    """Foliensuche – semantic search over SLIDES across all projects, grouped into aspects. action='search'
    (default): question (own words), year, min_confidence (2 = checked/confirmed – use for final decks), project,
    kind, limit, aspects, include_internal, save_as='Name' stores the result, favorites=True. action='saved_list' ·
    'saved_show' ref · 'saved_delete' ref. Details: fundus_help('slides')"""
    a = (action or "search").lower()
    if a in ("saved_list", "saved_show", "saved_delete"):
        from fundus import slide_search as ss
        if a == "saved_list":
            return _run(lambda st: {"saved_searches": ss.list_collections(st)})
        if not ref:
            return _json({"error": f"action='{a}' needs ref"})
        if a == "saved_show":
            return _run(lambda st: ss.get(st, ref))
        return _run(lambda st: ss.delete(st, ref))
    if a != "search":
        return _json({"error": "action must be search, saved_list, saved_show or saved_delete"})
    try:
        out = _slide_search(question, years=year, min_confidence=min_confidence, project=project, kind=kind, limit=limit,
                            aspects=aspects, include_internal=include_internal, visible_project=project, favorites=favorites)
        if save_as:
            from fundus import slide_search as ss
            with _lock:
                saved = ss.save(_store(), save_as, [s["id"] for s in out["slides"]], question=out["question"],
                                filters=out.get("filters"), aspects=out.get("aspects"), by=_actor())
            out["saved"] = {"ref": saved["ref"], "name": saved["name"], "slides": saved["count"]}
        return _json(out)
    except (LookupError, ValueError, TypeError, sqlite3.Error) as e:
        with _lock:
            _store().db.rollback()
        return _json({"error": str(e)})


def fundus_slides(refs: list[str], min_confidence: int | None = None, year: str | None = None,
                  include_internal: bool = False, project: str | None = None) -> str:
    """The slides of one or more references as ONE deduplicated list – use it when Falk says 'take the saved search X'
    or 'use set Y': refs like 'search:<slug>', 'set:<project>/<set>', 'deck:<project>/<deck>', 'favorites' or
    'favorites:<project>[/<set>]'. min_confidence (2 = checked/confirmed) and year apply to the union. Each slide:
    ref, project, title, stage, confidence, verified_version, urls and 'from'. Open one with fundus_exhibit.
    Details: fundus_help('slides')"""
    from fundus import slide_search as ss
    return _run(lambda st: ss.resolve_refs(st, refs, min_confidence=min_confidence, years=year,
                                           include_internal=include_internal, visible_project=project))


def fundus_saved_search(action: str = "list", ref: str | None = None, name: str | None = None, slides: list[str] | None = None,
                        add: list[str] | None = None, remove: list[str] | None = None, aspect: str | None = None,
                        note: str | None = None) -> str:
    """(plain function, not an MCP tool since 0.3.1 – use fundus_slide_search(action='search', save_as=…),
    'saved_list', 'saved_show' or 'saved_delete') Saved slide searches (named selections across projects).
    action='list' | 'get' ref | 'save' name + slides (exhibit refs/ids; to save a search result use
    fundus_slide_search(save_as=…)) | 'update' ref [name, note, add, remove, aspect for added slides] | 'rerun' ref
    (the saved question on today's slides: new candidates) | 'delete' ref. ref: 'search:<slug>', the slug, the name
    or the id."""
    from fundus import slide_search as ss
    if action == "list":
        return _run(lambda st: {"saved_searches": ss.list_collections(st)})
    if action == "save":
        return _run(lambda st: ss.save(st, name, slides or [], note=note, by=_actor()))
    if not ref:
        return _json({"error": f"{action} needs ref"})
    if action == "get":
        return _run(lambda st: ss.get(st, ref))
    if action == "update":
        return _run(lambda st: ss.update(st, ref, name=name, note=note, add=add, remove=remove, aspect=aspect))
    if action == "delete":
        return _run(lambda st: ss.delete(st, ref))
    if action == "rerun":
        with _lock:
            r = ss._coll(_store(), ref)
        return _json(ss.rerun(Store(_db_path), r["id"]))
    return _json({"error": "action must be list, get, save, update, rerun or delete"})


def fundus_help(topic: str = "index") -> str:
    """Long-form guidance on demand – call it when you need the detail behind a tool, not on every call. Returns
    plain text. topic: 'index' (default) · 'add' (writing evidence) · 'datasets' (registering, versions, texts,
    reference datasets, SQL, storage) · 'research' (hypotheses, pre-registration, results, findings) · 'slides'
    (exhibits, sets, decks, verification, final decks, sources, feedback, review loops, lifecycle) · 'photos'
    (search, rights, folders, sharing, import) · 'cloud' (Fundus Cloud) · 'team' (shared projects)."""
    from fundus.help_texts import HELP_TOPICS
    t = (topic or "index").strip().lower()
    if t not in HELP_TOPICS:
        return (f"unknown topic '{topic}' – available: {', '.join(HELP_TOPICS)}. "
                f"fundus_help('index') lists them.")
    return site_text(HELP_TOPICS[t])


_photo_wake = threading.Event()


def _run_own(fn, *a, **kw) -> str:
    """Like _run, but on an own connection without the server lock: long imports (decoding hundreds of photos) must not
    block the other tools. Every photo is committed on its own, so SQLite's writer lock is held only briefly."""
    st = Store(_db_path)
    st.actor = _actor()
    try:
        return _json(fn(st, *a, **kw))
    except (LookupError, PermissionError, ValueError, TypeError, FileNotFoundError, sqlite3.Error) as e:
        st.db.rollback()
        return _json({"error": str(e.args[0]) if e.args else str(e)})
    finally:
        st.close()


CORE_TOOLS = [fundus_search, fundus_get, fundus_entity, fundus_series, fundus_overview, fundus_update_targets,
         fundus_forecasts, fundus_add, fundus_update, fundus_vocab, fundus_help,
         fundus_exhibit, fundus_exhibit_manage, fundus_exhibit_set, fundus_exhibit_deck, fundus_exhibit_link,
         fundus_review, fundus_feedback, fundus_feedback_resolve,
         fundus_slide_search, fundus_slides,
         fundus_dataset_add, fundus_dataset_search, fundus_dataset]


def record_usage(tool: str) -> None:
    """Count one call per tool and day (for the dashboard); never lets a counting problem break a call."""
    with _lock:
        try:
            st = _store()
            st.db.execute("INSERT INTO usage(day, tool, calls) VALUES (date('now', 'localtime'), ?, 1) "
                          "ON CONFLICT(day, tool) DO UPDATE SET calls = calls + 1", (tool,))
            st.db.commit()
        except sqlite3.Error:
            pass


def _counted(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        record_usage(fn.__name__)
        return fn(*a, **kw)
    return wrapper


async def exhibit_file(request):
    """GET /exhibits/<sha256>.png | .preview.png | .w2400.webp | .html | .svg | .py – stored exhibit files, read-only. Only hash names
    pass (no paths); files of internal exhibits need ?project=<its project> (or include_internal=1)."""
    from starlette.responses import FileResponse, PlainTextResponse
    name = request.path_params.get("name", "")
    qp = request.query_params
    try:
        with _lock:
            st = _store()
            path, ctype, eid = ex.resolve_file(st, name, project=qp.get("project"),
                                               include_internal=qp.get("include_internal") in ("1", "true"))
            # the gallery's lightbox is browsing, not reuse: it does not count as a view (src=gallery)
            if not name.endswith((".preview.png", ".w2400.webp")) and request.method == "GET" and qp.get("src") != "gallery":
                ex.record_view(st, eid, "http")
    except ValueError as e:
        return PlainTextResponse(str(e), status_code=400)
    except PermissionError as e:
        return PlainTextResponse(str(e), status_code=403)
    except LookupError:
        return PlainTextResponse("not found", status_code=404)
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
    if ctype.startswith("text/html") or ctype.startswith("image/svg"):
        headers["Content-Security-Policy"] = "sandbox allow-scripts"
    return FileResponse(path, media_type=ctype, headers=headers)


# ---------------------------------------------------------------- Fundus portal (own web interface, same origin)
PORTAL_DIR = Path(__file__).resolve().parent.parent / "portal"


def _api_response(request, payload, status=200):
    from starlette.responses import JSONResponse
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _api_error(request, e: BaseException, status: int = 400, /, **extra):
    """Error answer of a portal route for exception `e` (0.3.8): {"error": text, "code": code} for a coded error
    (fundus.i18n.UserError …) with the text in the request's language, {"error": text} for any other exception as
    before. `extra` adds fields (e.g. status/by/since of a team lock)."""
    if isinstance(e, sqlite3.Error):    # security review 0.3.8 (N1): no SQL or file paths in answers, details to the log
        log.warning("database error on %s: %s", request.url.path, e)
        return _api_fail(request, "api.internal_error", max(status, 500))
    return _api_response(request, i18n.error_payload(e, i18n.request_language(request), **extra), status)


def _api_fail(request, code: str, status: int = 400, /, **vars):
    """Error answer for a literal message of a route: {"error": text in the request's language, "code": code}."""
    return _api_response(request, i18n.message_payload(code, i18n.request_language(request), **vars), status)


def _lang_route(handler, header_only: bool = False):
    """Wrap a route handler so it runs in the request's language (fundus.i18n.current_lang): every text rendered while
    answering – UserError messages, the settings schema, labels – uses it; worker threads inherit it (contextvars).
    MCP tools are not routes and keep their texts as written (fundus.i18n: source language). `header_only`: only
    X-Fundus-Lang counts (the iPhone app API)."""
    import functools
    import inspect
    if inspect.iscoroutinefunction(handler):
        @functools.wraps(handler)
        async def run(request):
            with i18n.use_lang(i18n.request_language(request, header_only=header_only)):
                return await handler(request)
    else:
        @functools.wraps(handler)
        def run(request):
            with i18n.use_lang(i18n.request_language(request, header_only=header_only)):
                return handler(request)
    return run


def _same_origin(request) -> bool:
    """Writes only from the portal itself: a browser sends Origin on every POST; it must be this server. Requests
    without Origin (curl, scripts in the Tailnet) pass – CSRF needs a browser."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    host = request.headers.get("host", "")
    return origin in (f"http://{host}", f"https://{host}")


async def _json_body(request):
    """Body of a portal write: same origin, application/json, a JSON object. Returns (body, None) or (None, error response)."""
    if not _same_origin(request):
        return None, _api_fail(request, "api.cross_origin", 403)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return None, _api_fail(request, "api.send_json", 415)
    try:
        body = await request.json()
    except ValueError:
        return None, _api_fail(request, "api.invalid_json", 400)
    if not isinstance(body, dict):
        return None, _api_fail(request, "api.invalid_body", 400)
    return body, None


async def deck_api(request):
    """POST /api/decks/{did} {"short_label"?: str | null, "default"?: bool} – short label (≤ 24 characters) and default
    deck mark of an ordered deck (0.3.7, shown by the iPhone app); at least one field. Answers the deck."""
    from fundus import decks
    body, err = await _json_body(request)
    if err:
        return err
    did = request.path_params["did"]
    has_label, has_default = "short_label" in body, "default" in body
    if not (has_label or has_default):
        return _api_fail(request, "api.deck_give_label_or_default", 400)
    label = body.get("short_label")
    if has_label and not (label is None or isinstance(label, str)):
        return _api_fail(request, "api.short_label_type", 400)
    if has_default and not isinstance(body.get("default"), bool):
        return _api_fail(request, "api.default_type", 400)

    def run(st):
        seq = decks.get_sequence(st, did)                # 404 before any change
        if has_default and not seq.get("set_id"):
            raise UserError("api.deck_no_set")
        if has_label and len(" ".join(str(label or "").split())) > decks.LABEL_MAX:
            raise UserError("api.short_label_too_long", max=decks.LABEL_MAX)
        if has_label:
            decks.set_label(st, did, label, actor="portal")
        if has_default:
            decks.set_default(st, did, body["default"], actor="portal")
        return decks.get_sequence(st, did)
    return _api_call(request, run)


async def exhibit_notes_api(request):
    """POST /api/exhibit-notes {"id": <slide id>, "speaker_notes": str | null} – speaker notes of one slide (0.3.7)."""
    body, err = await _json_body(request)
    if err:
        return err
    eid, text = body.get("id"), body.get("speaker_notes")
    if not isinstance(eid, int) or isinstance(eid, bool) or eid <= 0:
        return _api_fail(request, "api.id_slide", 400)
    if "speaker_notes" not in body or not (text is None or isinstance(text, str)):
        return _api_fail(request, "api.speaker_notes_type", 400)
    return _api_call(request, lambda st: ex.set_speaker_notes(st, str(eid), text, actor="portal"))


async def exhibit_sharing(request):
    """POST /api/exhibits/sharing {"project": p | "set": <set id> | "id": n, "sharing": "shared" | "project" | "inherit"}
    – visibility of the slides for other projects: per project (all slides without an own or set setting), per slide set
    (all its slides without an own setting) or per slide (override). Chain: slide > set > project > policy."""
    body, err = await _json_body(request)
    if err:
        return err
    sharing = body.get("sharing")
    sharing = None if sharing in ("inherit", None, "") else sharing
    try:
        with _lock:
            st = _store()
            if body.get("id") is not None:
                data = ex.set_sharing(st, str(body["id"]), sharing, actor="portal")
            elif body.get("set") is not None:
                if not str(body["set"]).isdigit():
                    return _api_fail(request, "api.set_id", 400)
                data = ex.set_set_sharing(st, str(body["set"]), sharing, actor="portal")
            elif body.get("project"):
                data = ex.set_project_sharing(st, str(body["project"]), sharing, actor="portal")
            else:
                return _api_fail(request, "api.give_project_set_id", 400)
    except PermissionError as e:
        return _api_error(request, e, 403)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    return _api_response(request, data)


async def names(request):
    """POST /api/names {"project": p, "title": t} | {"set": <set id>, "title": t} – own display names. Identities stay:
    the project slug and the set id/slug never change. An empty project title removes the name (the slug shows again);
    a slide set always keeps a title."""
    body, err = await _json_body(request)
    if err:
        return err
    title = body.get("title")
    if title is not None and not isinstance(title, str):
        return _api_fail(request, "api.title_type", 400)
    try:
        with _lock:
            st = _store()
            if body.get("set") is not None:
                if not str(body["set"]).isdigit():
                    return _api_fail(request, "api.set_id", 400)
                t = " ".join((title or "").split())
                if not t:
                    return _api_fail(request, "api.set_needs_title", 400)
                if len(t) > projects.TITLE_MAX:
                    return _api_fail(request, "api.title_too_long", 400, max=projects.TITLE_MAX)
                row = ex.resolve_set(st, str(body["set"]))
                if t == row["title"]:
                    data = {"project": row["project"], **ex.set_info(st, row), "changed": False}
                else:
                    data = {**ex.rename_set(st, str(body["set"]), title=t, actor="portal"), "changed": True}
            elif body.get("project"):
                data = projects.set_title(st, str(body["project"]), title, actor="portal")
            else:
                return _api_fail(request, "api.give_project_or_set", 400)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, PermissionError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    return _api_response(request, data)


_stats_cache: dict = {}


async def stats_api(request):
    """GET /api/stats – Fundus-Statistik fürs Portal (fundus.stats_export.build): Bestand, Folien, Nutzung, Betrieb.
    Eine Minute zwischengespeichert; gerechnet in einem Worker-Thread, damit der Server derweil antwortet."""
    from starlette.concurrency import run_in_threadpool
    from fundus import stats_export
    hit = _stats_cache.get("data")
    if hit and time.monotonic() - _stats_cache.get("at", 0) < 60:
        return _api_response(request, hit)

    def compute():
        with _lock:
            return stats_export.build(_store(), probe_mcp=False)
    try:
        data = json.loads(_json(await run_in_threadpool(compute)))
    except (sqlite3.Error, OSError, ValueError) as e:
        return _api_error(request, e, 500)
    _stats_cache.update(data=data, at=time.monotonic())
    return _api_response(request, data)


async def locks_api(request):
    """POST /api/locks {"action": "lock" | "unlock", "set": <set id> | "id": <exhibit id>, "note": …, "confirm": <slug>} –
    archive locks from the portal. Unlocking is Falk's explicit decision: only from the portal page in a browser (Origin
    header required) and with the slug of the set or slide typed back as confirm. GET: active locks and history
    (?project=); ?list=1 adds `items` (active locks with titles, project, slide count, preview – portal #lebenszyklus)."""
    from fundus import locks
    if request.method == "GET":
        with _lock:
            st = _store()
            p = request.query_params.get("project") or None
            data = {"active": locks.states(st, p), "history": locks.history(st, p)}
            if request.query_params.get("list") in ("1", "true"):
                data["items"] = locks.listing(st)
            return _api_response(request, data)
    body, err = await _json_body(request)
    if err:
        return err
    action = body.get("action")
    if action not in ("lock", "unlock"):
        return _api_fail(request, "api.lock_bad_action", 400)
    if (body.get("set") is None) == (body.get("id") is None):
        return _api_fail(request, "api.give_set_or_id", 400)
    ref = str(body.get("set") if body.get("set") is not None else body.get("id"))
    if not ref.isdigit():
        return _api_fail(request, "api.numeric_ids", 400)
    kw = {"set_ref": ref} if body.get("set") is not None else {"exhibit": ref}
    note = body.get("note") if isinstance(body.get("note"), str) else None
    try:
        with _lock:
            st = _store()
            if action == "lock":
                data = locks.lock(st, note=note, actor="portal", **kw)
            else:
                if request.headers.get("origin") is None:
                    return _api_fail(request, "api.unlock_portal_only", 403)
                want = ex.resolve_set(st, ref)["slug"] if "set_ref" in kw else st.db.execute(
                    "SELECT slug FROM exhibit WHERE id = ?", (int(ref),)).fetchone()
                want = want if isinstance(want, str) else (want[0] if want else None)
                if want is None:
                    return _api_fail(request, "api.not_found", 404)
                if str(body.get("confirm") or "").strip() != want:
                    return _api_fail(request, "api.type_to_confirm", 400, want=want)
                data = locks.unlock(st, note=note, actor="falk:portal", **kw)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, PermissionError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    return _api_response(request, data)


async def portal_settings(request):
    """POST /api/portal/settings {"project_sort": "name_asc" | "name_desc" | "created_desc" | "created_asc"} – order of
    the projects in the portal's sidebar, one setting for every device (GET: part of /api/exhibits)."""
    body, err = await _json_body(request)
    if err:
        return err
    try:
        with _lock:
            data = {}
            if "project_sort" in body:
                data.update(projects.set_sort(_store(), str(body.get("project_sort")), actor="portal"))
            if "project_pins" in body:
                data.update(projects.set_pins(_store(), body.get("project_pins"), actor="portal"))
            if "set_favorites" in body:
                data.update(projects.set_set_favorites(_store(), body.get("set_favorites"), actor="portal"))
            if not data:
                raise UserError("api.send_sort_pins_favorites")
    except (ValueError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    return _api_response(request, data)


async def today_api(request):
    """GET /api/today?hours=24 – start page "Heute": decisions waiting for Falk, agent activity grouped by actor,
    attention (slides in decks changed since their check, stale review points, due editions). Read-only."""
    from starlette.concurrency import run_in_threadpool
    from fundus import today
    try:
        hours = int(request.query_params.get("hours") or 24)
    except ValueError:
        hours = 24
    return await run_in_threadpool(_api_call, request, lambda st: today.today(st, hours=hours))


async def evidence_api(request):
    """Evidence table of the portal (#belege, fundus/evidence_api.py), read-only, internal items included and marked:
    GET /api/evidence?q=&mode=&kind=&status=&industry=&topic=&region=&project=&year_from=&year_to=&used=&visibility=
        &sort=&dir=&offset=&limit=   – one page with total and facets
    GET /api/evidence?…&format=csv  – every item of the filter as CSV
    GET /api/evidence?due=1         – series (and datasets) whose new edition is due
    GET /api/evidence/<kind>/<id>   – one item for the inspector (checks, slides, citation line)"""
    from starlette.concurrency import run_in_threadpool
    from fundus import evidence_api as eva
    qp = request.query_params
    kind, iid = request.path_params.get("kind"), request.path_params.get("iid")
    if kind:
        return await run_in_threadpool(_api_call, request, lambda st: eva.detail(st, kind, iid))
    if qp.get("due") in ("1", "true"):
        return await run_in_threadpool(_api_call, request, lambda st: eva.due(st))
    if qp.get("format") == "csv":
        from starlette.responses import Response

        def make():
            try:
                with _lock:
                    return eva.csv_text(_store(), qp, qp.get("sort") or None, qp.get("dir") or None), 200
            except (ValueError, sqlite3.Error) as e:
                return str(e), 400
        text, code = await run_in_threadpool(make)
        return Response(text, status_code=code, media_type="text/csv; charset=utf-8" if code == 200 else "text/plain",
                        headers={"Content-Disposition": 'attachment; filename="fundus-belege.csv"', "Cache-Control": "no-store"})

    def page(st):
        return eva.listing(st, qp, offset=int(qp.get("offset") or 0), limit=int(qp.get("limit") or 100),
                           sort=qp.get("sort") or None, direction=qp.get("dir") or None, facets=qp.get("facets") != "0")
    return await run_in_threadpool(_api_call, request, page)


async def admin_api(request):
    """Administration (portal #verwaltung, fundus/admin.py):
    GET  /api/admin/settings – every setting with origin (API keys only as set/not set) · /api/admin/system – overview
         /api/admin/logs?limit=100&level=WARNING – the recent WARNING+ records of this process (fundus/log.py RECENT)
    POST /api/admin/settings {changes: {key: value}} – save (empty value = default; for a key: delete)
         /api/admin/test/llm {draft, vision} · /api/admin/test/gemini {draft} – test the form's values without saving.
    Devices of the iPhone app (0.3.7, fundus/devices.py): GET /api/admin/devices – list without hashes ·
    POST /api/admin/devices {"action": "create", "name"} | {"action": "revoke", "id"} (same origin like every POST here)."""
    from starlette.concurrency import run_in_threadpool
    from fundus import admin
    sub = request.path_params.get("sub", "settings")
    if request.method == "GET":
        if sub == "settings":
            return _api_response(request, await run_in_threadpool(admin.view))
        if sub == "system":
            return await run_in_threadpool(_api_call, request, admin.system)
        if sub == "setup":
            return await run_in_threadpool(_api_call, request, admin.setup_state)
        if sub == "devices":
            from fundus import devices
            return await run_in_threadpool(_api_call, request, lambda st: {"items": devices.listing(st)})
        if sub == "update":
            from fundus import updater
            return _api_response(request, updater.render(await run_in_threadpool(updater.state)))
        if sub == "logs":
            qp = request.query_params
            try:
                limit = int(qp.get("limit") or 100)
            except (TypeError, ValueError):
                limit = 100
            return _api_response(request, {"items": fundus.log.recent(limit=min(max(limit, 1), 200),
                                                                     level=qp.get("level") or "WARNING")})
        return _api_fail(request, "api.not_found", 404)
    body, err = await _json_body(request)
    if err:
        return err
    draft = body.get("draft") if isinstance(body.get("draft"), dict) else {}
    try:
        if sub == "settings":
            changes = body.get("changes")
            return await run_in_threadpool(_api_call, request, lambda st: admin.save(changes, st))
        if sub == "devices":
            return await run_in_threadpool(_api_call, request, lambda st: _admin_devices(st, body, request))
        if sub == "update":
            return await _admin_update(request, body)
        if sub == "test/llm":
            return _api_response(request, await run_in_threadpool(admin.test_llm, draft, bool(body.get("vision"))))
        if sub == "test/gemini":
            return _api_response(request, await run_in_threadpool(admin.test_gemini, draft))
    except ValueError as e:
        return _api_error(request, e, 400)
    return _api_fail(request, "api.not_found", 404)


async def _admin_update(request, body: dict):
    """POST /api/admin/update {"action": "check"} – ask the git remote now · {"action": "install", "version": "0.3.8.3"}
    – start the updater for exactly the version the server's own check offers (fundus/updater.py). Install only from the
    portal page in a browser (Origin header required, like unlocking); the client chooses no tag, URL or path."""
    from starlette.concurrency import run_in_threadpool
    from fundus import updater
    action = body.get("action")
    if action == "check":
        await run_in_threadpool(updater.check_throttled)
        return _api_response(request, updater.render(await run_in_threadpool(updater.state)))
    if action == "install":
        if request.headers.get("origin") is None:
            return _api_fail(request, "api.update_portal_only", 403)
        if not updater.setting_on("update_install", "FUNDUS_UPDATE_INSTALL"):
            return _api_fail(request, "update.install_off", 403)
        host, port = _SERVER_ADDR
        res = await run_in_threadpool(updater.start_install, str(body.get("version") or ""), _db_path,
                                      updater.local_url(host, port))
        log.warning("update to %s started from the portal (restart: %s)", res["target"], res["restart_mode"])
        return _api_response(request, res)
    return _api_fail(request, "api.update_bad_action", 400)


def _admin_devices(st, body: dict, request) -> dict:
    """POST /api/admin/devices: {"action": "create", "name"} → the device with its token (shown once in the portal, never
    stored there) | {"action": "revoke", "id"}. The pairing link uses the address the portal was opened with."""
    from fundus import devices
    action = body.get("action")
    if action == "create":
        # behind `tailscale serve` (HTTPS for the iPhone app) the proxy sends X-Forwarded-Proto: https; the host itself has
        # already passed HostGuard, and a spoofed header only changes the link shown to the person who sent it
        proto = (request.headers.get("x-forwarded-proto") or "").lower()
        scheme = proto if proto in ("http", "https") else request.url.scheme
        base = f"{scheme}://{request.headers.get('host') or request.url.netloc}"
        return devices.create(st, body.get("name") or "", actor="portal", base_url=base)
    if action == "revoke":
        return devices.revoke(st, body.get("id"), actor="portal")
    raise UserError("api.devices_bad_action")


async def health_api(request):
    """GET /api/health[?refresh=1] – state of semantic search for the portal (sidebar dot, system tab): language model on/off
    and models, embedding endpoint probe (cached 60 s; refresh=1 probes now), searches and fallbacks of the last 24 h, last
    fallback with its reason in words (fundus/health.py; shape in docs/v0.3/API.md). `version` is the Fundus version of
    this server (pyproject.toml); the portal shows its "Was ist neu" tour when it changes (0.3.6)."""
    from starlette.concurrency import run_in_threadpool
    from fundus import health
    force = request.query_params.get("refresh") in ("1", "true")
    from fundus import updater
    return await run_in_threadpool(_api_call, request, lambda st: {**health.health(st, force=force), "version": _fundus_version(),
                                                                   "update": updater.offer()})


PORTAL_VIEW = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")


async def usage_api(request):
    """POST /api/usage {view: 'folien' | 'daten' | …} – the portal counts one view of a page (hash route) when the person
    opens it; polling and re-renders do not call this. Stored as usage(tool = 'portal:<view>') per day."""
    body, err = await _json_body(request)
    if err:
        return err
    view = str(body.get("view") or "").strip().lower()
    if not PORTAL_VIEW.match(view):
        return _api_fail(request, "api.bad_view", 400)
    record_usage(f"portal:{view}")
    return _api_response(request, {"ok": True, "view": view})


async def verified_api(request):
    """GET /api/verified/session?since=YYYY-MM-DD&limit= – items whose 'verified' came from a Claude session (before 0.3),
    for Falk to decide (fundus/verify.py session_verified). Read-only."""
    from fundus import verify
    qp = request.query_params
    return _api_call(request, lambda st: verify.session_verified(st, since=qp.get("since") or None,
                                                               limit=min(int(qp.get("limit") or 200), 2000)))


def _api_call(request, fn, *a, **kw):
    """Run a portal API call under the store lock and map errors to HTTP status codes. A write that collides with another
    process (CLI import, session) gets 'database is locked' at once in WAL mode even with a busy timeout – it is rolled back
    and retried twice before the portal sees an error (3 Nov 2026: emptying the trash failed while a dataset was added)."""
    try:
        with i18n.use_lang(i18n.request_language(request)):     # also when a handler is called without _lang_route
            for attempt in range(3):
                try:
                    with _lock:
                        data = fn(_store(), *a, **kw)
                    break
                except sqlite3.OperationalError as e:
                    if "locked" not in str(e).lower() or attempt == 2:
                        raise
                    _store().db.rollback()
                    log.info("database locked on %s, retrying: %s", request.url.path, e)
                    time.sleep(1.5 * (attempt + 1))
    except PermissionError as e:
        return _api_error(request, e, 403)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, TypeError, sqlite3.Error) as e:
        _store().db.rollback()
        msg = str(e.args[0]) if e.args else str(e)
        log.warning("%s %s → 400: %s: %s", request.method, request.url.path, type(e).__name__, msg[:300])
        return _api_error(request, e, 400)
    return _api_response(request, data)


async def slide_search_api(request):
    """GET /api/slide-search?q=…&years=2026,2025&levels=2,3&project=…&kind=…&aspects=0 – Foliensuche (portal: all slides)."""
    import anyio
    qp = request.query_params
    try:
        out = await anyio.to_thread.run_sync(lambda: _slide_search(
            qp.get("q") or "", years=qp.get("years") or None, levels=qp.get("levels") or None, project=qp.get("project") or None,
            kind=qp.get("kind") or None, limit=int(qp.get("limit") or 40), aspects=qp.get("aspects") != "0", include_internal=True,
            lang=qp.get("lang") or None, favorites=qp.get("favorites") in ("1", "true")))
    except (LookupError, ValueError, TypeError) as e:
        return _api_error(request, e, 400)
    return _api_response(request, out)


async def favorites_api(request):
    """GET /api/favorites?project=&set= – favourite slides. POST /api/favorites {refs, on: true|false} (fundus.favorites)."""
    from fundus import favorites
    if request.method == "GET":
        qp = request.query_params
        return _api_call(request, lambda st: favorites.listing(st, qp.get("project") or None, qp.get("set") or None))
    body, err = await _json_body(request)
    if err:
        return err
    return _api_call(request, lambda st: favorites.mark(st, body.get("refs") or [], bool(body.get("on", True)), actor="portal"))


async def collections_api(request):
    """GET /api/collections (saved searches + creation years) | /api/collections/<id>. POST /api/collections
    {name, question, filters, aspects, slides} saves; POST /api/collections/<id> {action: update | delete | rerun, …}."""
    from fundus import slide_search as ss
    cid = request.path_params.get("cid")
    if request.method == "GET":
        if cid:
            return _api_call(request, ss.get, cid)
        return _api_call(request, lambda st: {"saved_searches": ss.list_collections(st), "years": ss.years(st)})
    body, err = await _json_body(request)
    if err:
        return err
    if not cid:
        return _api_call(request, ss.save, body.get("name"), body.get("slides") or [], question=body.get("question"),
                         filters=body.get("filters"), aspects=body.get("aspects"), note=body.get("note"), by="portal")
    act = body.get("action")
    if act == "update":
        return _api_call(request, ss.update, cid, name=body.get("name"), note=body.get("note"), add=body.get("add"),
                         remove=body.get("remove"), aspect=body.get("aspect"))
    if act == "delete":
        return _api_call(request, ss.delete, cid)
    if act == "rerun":
        import anyio
        try:
            out = await anyio.to_thread.run_sync(lambda: ss.rerun(Store(_db_path), cid))
        except (LookupError, ValueError) as e:
            return _api_error(request, e, 400)
        return _api_response(request, out)
    return _api_fail(request, "api.feedback_bad_action", 400)


def _check_links_later(rid: int) -> None:
    threading.Thread(target=rv.check_review_links, args=(_db_path, rid), daemon=True, name=f"links-{rid}").start()


# Only the long-running server drives loops and runs Gemini checks in background threads. A short-lived process that
# imports this module (a session calling fundus_feedback_resolve from Python) would start a round and die with it –
# the review then stays 'running' forever (Northwind, 26.10.). There the server's ticker starts the round within 20 s.
_IN_SERVER = False


def _loop_tick() -> None:
    from fundus import review_loop as rl
    if not _IN_SERVER:
        return
    try:
        with _lock:
            rl.tick(_store(), _start_gemini)
            rv.pin_verified(_store())          # fix every version that reached 'checked' / 'confirmed'
    except Exception:
        log.warning("review loop tick failed", exc_info=True)


def _loop_ticker() -> None:
    """Drive the Gemini check loops (fundus_review action='loop') every 20 s."""
    while not _stopping.wait(20):
        _loop_tick()


def _start_gemini(rid: int, retry: bool = False) -> None:
    from fundus import gemini as gm
    # outside the server: a non-daemon thread, so the process waits for the check instead of killing it on exit
    gm.start(_db_path, rid, retry=retry, daemon=_IN_SERVER)


async def reviewers_api(request):
    """GET /api/reviewers – known people (Name, Vorname) for the picker. POST {name, org} adds one; {id, delete: true}
    hides a person and revokes their links."""
    if request.method == "GET":
        return _api_call(request, lambda st: {"reviewers": rv.list_reviewers(st)})
    body, err = await _json_body(request)
    if err:
        return err
    if body.get("delete"):
        return _api_call(request, rv.delete_reviewer, body.get("id"), actor="portal")
    return _api_call(request, rv.add_reviewer, str(body.get("name") or ""), org=body.get("org"), actor="portal")


async def reviews_api(request):
    """GET /api/reviews[?project=p] | /api/reviews/<id>. POST /api/reviews {project, slides | set | deck, title, people,
    gemini, focus, expires_days} creates a review (then checks its source links in the background);
    POST /api/reviews {mode:'self', project, slides | set | deck} returns the open self-review of the same scope or
    creates one; POST /api/reviews/<id> {action: invite | revoke | close | rerun | self_verdict | self_undo | self_pos, people | person}."""
    rid = request.path_params.get("rid")
    if request.method == "GET":
        if request.url.path.endswith("/models"):
            from fundus import gemini as gm
            return _api_call(request, lambda st: gm.models())
        if rid:
            return _api_call(request, rv.get, rid)
        from fundus import review_loop as rl
        return _api_call(request, lambda st: {"reviews": rv.list_reviews(st, request.query_params.get("project") or None),
                                              "reviewers": rv.list_reviewers(st),
                                              "loops": rl.list_loops(st, request.query_params.get("project") or None)})
    body, err = await _json_body(request)
    if err:
        return err
    if rid:
        act = body.get("action")
        if act == "invite":
            return _api_call(request, rv.invite, rid, body.get("people") or [], actor="portal")
        if act == "revoke":
            return _api_call(request, rv.revoke, rid, body.get("person"), actor="portal")
        if act == "close":
            return _api_call(request, rv.close, rid, actor="portal")
        if act == "purge":
            return _api_call(request, rv.purge, rid, actor="portal")
        if act == "rerun":
            _start_gemini(int(rid), retry=True)
            return _api_call(request, rv.get, rid)
        from fundus import self_review as sr
        if act == "self_verdict":
            return _api_call(request, sr.verdict, rid, body.get("position"), body.get("verdict"), actor="portal")
        if act == "self_undo":
            return _api_call(request, sr.undo, rid, body.get("position"), actor="portal")
        if act == "self_pos":
            return _api_call(request, sr.set_pos, rid, body.get("position"), actor="portal")
        return _api_fail(request, "api.review_bad_action", 400)
    if body.get("mode") == "self":
        from fundus import self_review as sr
        return _api_call(request, sr.start, str(body.get("project") or ""), set_ref=body.get("set"),
                         deck=body.get("deck"), slides=body.get("slides") or None)
    people = body.get("people") or []
    if not isinstance(people, list):
        return _api_fail(request, "api.people_list", 400)
    resp = _api_call(request, rv.create, str(body.get("project") or ""), slides=body.get("slides") or None,
                     set_ref=body.get("set"), deck=body.get("deck"), title=body.get("title"), people=people,
                     gemini=bool(body.get("gemini")), focus=body.get("focus"), expires_days=body.get("expires_days") or rv.EXPIRES_DAYS,
                     model=body.get("model") or None, actor="portal")
    if resp.status_code == 200:
        made = json.loads(resp.body)
        _check_links_later(made["id"])
        if made.get("gemini"):
            _start_gemini(made["id"])
    return resp


async def feedback_api(request):
    """GET /api/feedback?project&set&review&exhibit&status[&source=owner|person|ai][&limit=300, at most 3000] – the inbox grouped
    per slide (no claiming); GET /api/feedback/counts?project – open points per slide.
    POST {exhibit, text, severity, kind, shape, weight, review, scope} adds one of Falk's own points (scope 'slide' by
    default, scope 'set' – a note on the whole slide set; then exhibit is not needed and review is required).
    POST {id, action: 'reopen', instruction} reopens one (e.g. after a decision).
    POST {id, action: 'edit', text, shape?, weight?} – edit one of Falk's own open points.
    POST {id, action: 'withdraw'} – withdraw one of Falk's own open point.
    POST {ids: ['F-1', …], action: 'accept', note?} – bulk 'wie vorgeschlagen' (decision points back to open with the
    proposal as instruction, open points get it as instruction) → {accepted, skipped}.
    POST {ids, action: 'resolve', outcome, note, version?} – bulk close as Falk (outcome incorporated | answered | rejected |
    decision | as_proposed) → {resolved, outcome, versions | skipped}. Every point carries age_days and stale (> 14 days)."""
    qp = request.query_params
    if request.method == "GET":
        if request.url.path.endswith("/counts"):
            return _api_call(request, lambda st: {**rv.open_counts(st, qp.get("project") or None),
                                                  "status": rv.slide_status(st, qp.get("project") or None) if qp.get("project") else {}})
        return _api_call(request, rv.inbox, project=qp.get("project") or None, set_ref=qp.get("set") or None,
                         review=qp.get("review") or None, exhibit=qp.get("exhibit") or None, status=qp.get("status") or "open",
                         limit=min(int(qp.get("limit") or 300) if str(qp.get("limit") or "300").isdigit() else 300, 3000),
                         source=qp.get("source") or None)
    body, err = await _json_body(request)
    if err:
        return err
    if body.get("action") == "reopen":
        return _api_call(request, rv.reopen, body.get("id"), body.get("instruction"), actor="portal")
    if body.get("action") == "edit":
        return _api_call(request, rv.edit_own, body.get("id"), str(body.get("text") or ""),
                         shape=body.get("shape"), weight=body.get("weight"), actor="portal")
    if body.get("action") == "withdraw":
        return _api_call(request, rv.withdraw_own, body.get("id"), actor="portal")
    if body.get("action") == "accept":
        return _api_call(request, rv.accept_as_proposed, body.get("ids") or [], note=body.get("note"), actor="portal")
    if body.get("action") == "resolve":
        return _api_call(request, rv.resolve, body.get("ids") or [], body.get("outcome") or "", body.get("note") or "",
                         version=body.get("version"), by="Falk (Portal)", actor="portal")
    scope = body.get("scope") or "slide"
    return _api_call(request, rv.add, body.get("exhibit"), str(body.get("text") or ""), source="owner",
                     severity=body.get("severity") or None, version=body.get("version"),
                     kind=body.get("kind") or "comment", shape=body.get("shape"), weight=body.get("weight"),
                     scope=scope, review_id=body.get("review"), actor="portal")


async def review_overview_api(request):
    """GET /api/reviews/<id>/overview – the finish overview of a self-review: counts, per-slide rows (with preview),
    the set notes."""
    rid = request.path_params.get("rid")
    from fundus import self_review as sr
    return _api_call(request, sr.overview, rid)


async def feedback_overlay_api(request):
    """GET /api/feedback/<id>/overlay.png – the slide PNG of the feedback point's version with the drawn shape
    (Pillow, magenta with halo); 404 when there is no shape or the PNG is gone."""
    from starlette.responses import FileResponse
    from fundus import overlay as ov
    try:
        with _lock:
            p = ov.render(_store(), int(request.path_params.get("fid")))
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    if p is None:
        return _api_fail(request, "api.no_overlay", 404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=60"})


async def slide_review_api(request):
    """GET /api/slide-review/<exhibit> – what the portal shows next to a slide: sources and data points with verification
    stage and link check, all feedback on the slide (any status) and its change log."""
    ref = request.path_params.get("ref")
    return _api_call(request, lambda st: {**rv.slide_evidence(st, ref), "feedback": rv.inbox(st, exhibit=ref, status="all")["slides"],
                                          "changelog": rv.changelog(st, ref)})


PORTAL_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".woff2": "font/woff2", ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json",
                ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}


async def portal_file(request):
    """GET /portal/<path> – static files of the Fundus portal (portal/ in the repository); '/' and '/portal' lead here."""
    from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse
    rel = request.path_params.get("path", "")
    if request.url.path in ("/", "/portal"):
        return RedirectResponse("/portal/", status_code=307)
    target = (PORTAL_DIR / (rel or "index.html")).resolve()
    if PORTAL_DIR.resolve() not in target.parents or not target.is_file() or target.suffix not in PORTAL_TYPES:
        return PlainTextResponse("not found", status_code=404)
    return FileResponse(target, media_type=PORTAL_TYPES[target.suffix],
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


async def site_icon(request):
    """GET /favicon.ico and /apple-touch-icon*.png – browsers (Safari on iPad/iPhone) ask the site root for these."""
    from starlette.responses import FileResponse
    name = "favicon.ico" if request.url.path.endswith(".ico") else "apple-touch-icon.png"
    return FileResponse(PORTAL_DIR / "icons" / name, media_type=PORTAL_TYPES[Path(name).suffix],
                        headers={"Cache-Control": "public, max-age=604800"})


async def exhibit_api(request):
    """GET /api/exhibits[?project=p[&set=<id or slug>]] and /api/exhibits/<id | project/slug | project/set/slug> –
    read-only JSON for the web gallery/portal (admin view of the own archive: internal exhibits included; Tailnet only
    like the MCP endpoint)."""
    ref = request.path_params.get("ref")
    try:
        with _lock:
            st = _store()
            if ref:
                data = ex.get(st, ref, include_internal=True, script=False)
            else:
                data = ex.gallery(st, request.query_params.get("project") or None,
                                  set_ref=request.query_params.get("set") or None)
                if not request.query_params.get("project") and not request.query_params.get("set"):
                    from fundus import admin
                    data["modules"] = admin.modules(st)          # optional areas shown in the sidebar (0.3)
                    data["evidence_count"] = admin.evidence_count(st)
    except PermissionError as e:
        return _api_error(request, e, 403)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    return _api_response(request, data)


async def exhibit_pptx(request):
    """GET /api/exhibits/export.pptx?deck=<id>|set=<id>&version=deck|current|verified&only_ready=0|1 – build a deck
    or slide set as PowerPoint into <data dir>/exports and return it as a download (the portal's export, WP-5)."""
    from fundus import pptx_export as pe
    from starlette.responses import FileResponse
    qp = request.query_params
    deck, set_ref = qp.get("deck") or None, qp.get("set") or None
    if bool(deck) == bool(set_ref):
        return _api_fail(request, "api.give_deck_or_set", 400)
    version = qp.get("version") or "deck"
    if version not in pe.VERSIONS:
        return _api_fail(request, "api.bad_pptx_version", 400, items=', '.join(pe.VERSIONS))
    only_ready = (qp.get("only_ready") or "").lower() in ("1", "true", "yes")
    try:
        with _lock:
            st = _store()
            out = pe.default_out(st, deck=deck, set_ref=set_ref)
            res = pe.export(st, deck=deck, set_ref=set_ref, out=out, version=version, only_ready=only_ready)
    except (LookupError, PermissionError) as e:
        return _api_error(request, e, 404 if isinstance(e, LookupError) else 403)
    except (ValueError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    from urllib.parse import quote
    name = f"{res['title'][:120]}.pptx"
    ascii_name = name.encode("ascii", "replace").decode().replace('"', "")
    resp = FileResponse(out, media_type=pe.PPTX_MIME)
    resp.headers["content-disposition"] = (f"attachment; filename=\"{ascii_name}\"; "
                                           f"filename*=UTF-8''{quote(name)}")
    return resp


# ---------------------------------------------------------------- photo archive: files, portal API, background annotation
_photo_state = {"enabled": False, "current": None, "done": 0, "failed": 0, "last_error": None, "waiting_since": None}


def _photo_worker() -> None:
    """Annotate new photos one by one with the local vision model (own connection, never holds the store lock during the
    model call). Waits while Ollama is unreachable or over an optional FUNDUS_MAX_MODELS limit; wakes on imports (_photo_wake) or every minute."""
    from fundus import embed, photos
    _photo_state["enabled"] = True
    while True:
        _photo_wake.wait(60)
        _photo_wake.clear()
        try:
            st = Store(_db_path)
        except sqlite3.Error:
            continue
        try:
            while True:
                ids = photos.pending(st)
                if not ids:
                    break
                llm = photos.OllamaVision()
                try:
                    llm.check_capacity()
                except embed.EmbedUnavailable as e:
                    _photo_state.update(last_error=str(e), waiting_since=_photo_state["waiting_since"] or time.strftime("%H:%M"))
                    time.sleep(120)
                    continue
                _photo_state.update(current=ids[0], waiting_since=None)
                try:
                    photos.annotate_one(st, ids[0], llm)
                    _photo_state["done"] += 1
                except Exception as e:
                    _photo_state["failed"] += 1
                    _photo_state["last_error"] = f"photo {ids[0]}: {e}"[:300]
                _photo_state["current"] = None
                time.sleep(1)               # leave gaps for other users of the shared model
            photos.embed_pending(st)
            from fundus import datasets     # new datasets: described by the same local model, one by one
            for did in datasets.pending(st, retry_timeouts=True):
                try:
                    datasets.describe_one(st, did)
                except Exception as e:
                    _photo_state["last_error"] = f"dataset {did}: {e}"[:300]
                    try:   # visible in the portal ("Beschreibung fehlgeschlagen") instead of being retried silently each minute
                        st.db.rollback()
                        st.db.execute("UPDATE dataset SET status = 'failed', error = ? WHERE id = ? AND status = 'new'",
                                      (f"{type(e).__name__}: {e}"[:500], did))
                        st.db.commit()
                    except sqlite3.Error:
                        pass
                time.sleep(1)
        except Exception as e:              # never let the worker die
            _photo_state["last_error"] = str(e)[:300]
        finally:
            st.close()


async def trash_api(request):
    """GET /api/trash[?state=trashed|restored|purged] – the trash; ?group=op – grouped by deletion operation;
    ?slides=<trash ids, comma> – the slides of those entries. POST /api/trash {action: trash (target slide|set|project,
    refs) | restore (id, or ids: several) | purge (ids) | empty} – Falk in the portal; emptying deletes for good."""
    from fundus import trash
    if request.method == "GET":
        qp = request.query_params
        if qp.get("group") in ("op", "1"):
            return _api_call(request, trash.operations)
        if qp.get("slides"):
            return _api_call(request, lambda st: trash.op_slides(st, qp.get("slides")))
        return _api_call(request, lambda st: trash.listing(st, qp.get("state") or "trashed"))
    body, err = await _json_body(request)
    if err:
        return err
    a = body.get("action")
    if a == "trash":
        return _api_call(request, lambda st: trash.trash(st, body.get("target") or "", body.get("refs") or [],
                                                         project=body.get("project"), actor="portal"))
    if a == "restore" and isinstance(body.get("ids"), list):
        return _api_call(request, lambda st: trash.restore_many(st, body["ids"], actor="portal"))
    if a == "restore":
        return _api_call(request, lambda st: trash.restore(st, body.get("id"), actor="portal"))
    if a == "purge":
        return _api_call(request, lambda st: trash.purge(st, ids=body.get("ids") or [], actor="portal"))
    if a == "empty":
        return _api_call(request, lambda st: trash.purge(st, everything=True, actor="portal"))
    return _api_fail(request, "api.trash_bad_action", 400)


async def archive_api(request):
    """GET /api/archive?q=&project=&limit=&offset= – archived slides. POST /api/archive {action: archive | unarchive,
    target: slide | set | project, refs} (fundus.archive)."""
    from fundus import archive
    if request.method == "GET":
        qp = request.query_params
        return _api_call(request, lambda st: archive.listing(st, qp.get("q"), qp.get("project"), min(int(qp.get("limit") or 200), 500),
                                                             int(qp.get("offset") or 0)))
    body, err = await _json_body(request)
    if err:
        return err
    fn = {"archive": archive.archive, "unarchive": archive.unarchive}.get(body.get("action"))
    if fn is None:
        return _api_fail(request, "api.archive_bad_action", 400)
    return _api_call(request, lambda st: fn(st, body.get("target") or "slide", body.get("refs") or [], project=body.get("project"),
                                            actor="portal"))


def _own_call(request, fn, *a, **kw):
    """Like _api_call, on an own connection without the server lock (dataset previews and queries can take a while)."""
    st = Store(_db_path)
    try:
        return _api_response(request, fn(st, *a, **kw))
    except PermissionError as e:
        return _api_error(request, e, 403)
    except LookupError as e:
        return _api_error(request, e, 404)
    except (ValueError, TypeError, sqlite3.Error) as e:
        return _api_error(request, e, 400)
    finally:
        st.close()


def _portal_reference(st: Store, body: dict) -> Any:
    """POST /api/datasets/reference: register a folder/file on the Spark by path – it must exist and lie under the home
    directory of the user running Fundus (no other paths from a browser)."""
    from fundus import dataset_catalog as cat
    raw = str(body.get("path") or "").strip()
    if not raw:
        raise UserError("api.path_missing")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise UserError("api.path_not_absolute")
    p = p.resolve()
    home = Path.home().resolve()
    if p == home or home not in p.parents:
        raise UserError("api.path_outside_home", home=home)
    if not p.exists():
        raise UserError("api.path_not_found", p=p)
    fields = {k: (str(body[k]).strip() or None) if body.get(k) not in (None, "") else None
              for k in ("title", "description", "source_title", "publisher", "license", "published", "project", "frequency",
                        "next_expected", "update_hint", "note", "retrieved_at", "script")}
    res = cat.add_reference(st, p, url_=(str(body.get("url") or "").strip() or None), visibility=body.get("visibility") or "public",
                            actor="portal", **fields)
    _photo_wake.set()
    return res


async def datasets_api(request):
    """GET /api/datasets?q=&project=&removed=1 – list/search (portal: all, internal included). GET /api/datasets/catalog
    ?removed=0|1[&slim=1] – the catalog {stats, facets, datasets} (fundus.dataset_catalog; slim: list fields only). POST /api/datasets/reference {path,
    title, …} – register a folder/file under the home directory as a reference dataset. POST /api/datasets/ask
    {question, project} – free-text question answered by the local model (fundus.dataset_ask). GET /api/datasets/<id> –
    detail (with projects). POST /api/datasets/<id> {action: update (changes) | remove | restore | redescribe |
    assign | unassign (project, folder) – portal projects, answers with the detail}.
    GET /api/datasets/<id>/preview?table=&offset=&limit=&order=col:desc. POST /api/datasets/<id>/query {sql}."""
    from starlette.concurrency import run_in_threadpool
    from fundus import datasets
    did, sub = request.path_params.get("did"), request.path_params.get("sub")
    qp = request.query_params
    if did is None and request.method == "POST" and request.url.path.rstrip("/").endswith("/ask"):
        body, err = await _json_body(request)       # free-text question to the local model (1–2 min, own connection)
        if err:
            return err
        from fundus import dataset_ask
        return await run_in_threadpool(_own_call, request, lambda st: dataset_ask.ask(
            st, body.get("question") or "", include_internal=True, project=body.get("project") or None, actor="portal"))
    if did is None and request.url.path.rstrip("/").endswith("/catalog"):
        from fundus import dataset_catalog as cat
        if qp.get("slim") == "1":      # slim list: the shared connection (no Store set-up per call), ~0.3 s under the lock
            return await run_in_threadpool(_api_call, request, lambda st: cat.catalog(st, removed=qp.get("removed") == "1", slim_list=True))
        return await run_in_threadpool(_own_call, request, lambda st: cat.catalog(st, removed=qp.get("removed") == "1"))
    if did is None and request.method == "POST" and request.url.path.rstrip("/").endswith("/reference"):
        body, err = await _json_body(request)
        if err:
            return err
        return _api_call(request, lambda st: _portal_reference(st, body))
    if did is None and qp.get("ref"):
        return _api_call(request, datasets.get, qp.get("ref"))
    if did is None:
        return _api_call(request, lambda st: {**datasets.search(st, qp.get("q") or "", project=qp.get("project") or None,
                                                                 include_internal=True, removed=qp.get("removed") == "1",
                                                                 limit=min(int(qp.get("limit") or 200), 500)),
                                               "stats": datasets.stats(st)})
    from fundus import dataset_catalog as cat

    def logged(fn, tool, detail=None):
        def run(st):
            out = fn(st)
            cat.log_use(st, did, tool, actor="portal", detail=detail)
            return out
        return run
    if sub == "preview":
        return await run_in_threadpool(_own_call, request, logged(lambda st: datasets.preview(
            st, did, table=qp.get("table") or None, offset=int(qp.get("offset") or 0), limit=int(qp.get("limit") or 100),
            order=qp.get("order") or None), "preview", {"table": qp.get("table"), "offset": qp.get("offset")}))
    if request.method == "GET":
        return _api_call(request, logged(lambda st: datasets.get(st, did), "portal_view"))
    body, err = await _json_body(request)
    if err:
        return err
    if sub == "query":
        return await run_in_threadpool(_own_call, request, logged(lambda st: datasets.query(st, did, body.get("sql") or "", limit=500),
                                                                  "query", (body.get("sql") or "")[:300]))
    a = body.get("action")
    if a == "update":
        return _api_call(request, lambda st: datasets.update(st, did, body.get("changes") or {}, actor="portal"))
    if a in ("remove", "restore"):
        return _api_call(request, lambda st: datasets.remove(st, did, restore=a == "restore", actor="portal"))
    if a == "checked":
        return _api_call(request, lambda st: (datasets.mark_checked(st, did, next_expected=body.get("next_expected") or None,
                                                                    actor="portal"), datasets.get(st, did))[1])
    if a == "redescribe":
        r = _api_call(request, datasets.redescribe, did)
        _photo_wake.set()
        return r
    if a == "rehydrate":                       # „Datensatz anfordern“: recipe in a background process
        from fundus import dataset_storage as dst
        return _api_call(request, lambda st: {**dst.start_rehydrate(st, did), "dataset_detail": datasets.get(st, did)})
    if a in ("assign", "unassign"):
        from fundus import project_data

        def run(st):
            if a == "assign":
                project_data.assign(st, did, body.get("project"), folder=body.get("folder"), actor="portal")
            else:
                project_data.unassign(st, did, body.get("project"), actor="portal")
            return datasets.get(st, did)
        return _api_call(request, run)
    return _api_fail(request, "api.dataset_bad_action", 400)


async def dataset_upload(request):
    """POST /api/datasets/upload (multipart: files[], title, description, source_title, publisher, url, license, published,
    project, visibility, note, dataset = new version of) – the portal's upload."""
    import anyio
    from fundus import datasets
    if not _same_origin(request):
        return _api_fail(request, "api.cross_origin", 403)
    try:
        form = await request.form(max_files=500, max_fields=50, max_part_size=datasets.MAX_BYTES)
    except Exception as e:
        return _api_fail(request, "api.upload_failed", 400, e=e)
    with _lock:
        base = datasets.files_dir(_store()) / "incoming" / f"upload-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    base.mkdir(parents=True, exist_ok=True)
    n = 0
    try:
        for f in form.getlist("files"):
            if not getattr(f, "filename", None):
                continue
            name = Path(f.filename).name
            if not name or name.startswith("."):
                continue
            target = base / f"{n:04d}" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as out:
                await anyio.to_thread.run_sync(shutil.copyfileobj, f.file, out)
            n += 1
        if not n:
            return _api_fail(request, "api.no_files", 400)
        meta = {k: (form.get(k) or None) for k in ("title", "description", "source_title", "publisher", "license", "published",
                                                   "project", "note", "dataset",
                                                   # a new version of a text with versions (portal: "Neue Fassung …")
                                                   "valid_from", "valid_to", "version_label", "published_at", "source_url")}

        def run():
            st = Store(_db_path)
            try:
                return datasets.add(st, [base], url_=form.get("url") or None, visibility=form.get("visibility") or "public",
                                    actor="portal", **meta)
            finally:
                st.close()
        try:
            res = await anyio.to_thread.run_sync(run)
        except (ValueError, LookupError, FileNotFoundError, sqlite3.Error) as e:
            return _api_error(request, e, 400)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    _photo_wake.set()
    return _api_response(request, res)


async def dataset_file(request):
    """GET /datasets/<sha256>.<ext>[?name=…] – a stored dataset file (original, document or Parquet copy) as download."""
    from fundus import datasets
    from starlette.responses import FileResponse, PlainTextResponse
    try:
        with _lock:
            path, ctype = datasets.resolve_file(_store(), request.path_params.get("name", ""))
    except ValueError as e:
        return PlainTextResponse(str(e), status_code=400)
    except LookupError:
        return PlainTextResponse("not found", status_code=404)
    name = Path(request.query_params.get("name") or path.name).name
    return FileResponse(path, media_type=ctype, filename=name, headers={"X-Content-Type-Options": "nosniff"})


async def move_api(request):
    """POST /api/exhibits/move {target: slide|set|project, refs, to} – move slides into a set, a set into a project, or
    merge a project into another (fundus.trash.move)."""
    from fundus import trash
    body, err = await _json_body(request)
    if err:
        return err
    return _api_call(request, lambda st: trash.move(st, body.get("target") or "", body.get("refs") or [], body.get("to") or "",
                                                    project=body.get("project"), actor="portal"))


_cleanup_job: dict = {}                      # the one running clean-up job of the portal (apply/decide/undo/analyze)
_cleanup_guard = threading.Lock()


def _cleanup_thread(action: str, kw: dict) -> None:
    from fundus import cleanup
    st = Store(_db_path)                     # own connection, no server lock: a long run must not block the tools
    try:
        fn = {"analyze": cleanup.analyze, "apply": cleanup.apply, "decide": cleanup.decide, "undo": cleanup.undo}[action]
        res = fn(st, actor="portal", **kw)
        _cleanup_job.update(state="done", result=res, finished=time.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception as e:                   # the portal shows it
        _cleanup_job.update(state="failed", error=f"{type(e).__name__}: {e}", finished=time.strftime("%Y-%m-%d %H:%M:%S"))
    finally:
        st.close()
        _stats_cache.clear()                 # the statistics show the new score right away


async def cleanup_api(request):
    """Data hygiene for the statistics (fundus.cleanup).
    GET /api/cleanup → status (score, open findings per class, trend, recent runs, the running job);
    GET /api/cleanup?view=candidates&class=probable&state=open&limit=&offset= → findings with the records side by side;
    GET /api/cleanup?view=runs. POST {action: analyze | apply | undo (run) | decide (ids, decision, keep)} – runs in the
    background (one job at a time); poll GET for `job`."""
    from fundus import cleanup
    if request.method == "GET":
        qp = request.query_params
        view = qp.get("view") or "status"
        if view == "candidates":
            return _api_call(request, lambda st: cleanup.candidates(st, qp.get("class") or None, qp.get("state") or "open",
                                                                    min(int(qp.get("limit") or 50), 200),
                                                                    int(qp.get("offset") or 0)))
        if view == "runs":
            return _api_call(request, lambda st: {"runs": cleanup.runs(st, 50)})
        return _api_call(request, lambda st: {**cleanup.status(st), "job": dict(_cleanup_job)})
    body, err = await _json_body(request)
    if err:
        return err
    action = body.get("action")
    if action == "decide" and body.get("decision") in ("reject", "later", "reopen"):   # instant, no job
        _stats_cache.clear()
        return _api_call(request, lambda st: cleanup.decide(st, body.get("ids") or [], body["decision"], actor="portal"))
    kw = {}
    if action == "decide":
        kw = {"ids": body.get("ids") or [], "action": body.get("decision"), "keep": body.get("keep")}
    elif action == "undo":
        kw = {"run_id": int(body.get("run") or 0)}
    elif action not in ("analyze", "apply"):
        return _api_fail(request, "api.cleanup_bad_action", 400)
    with _cleanup_guard:
        if _cleanup_job.get("state") == "running":
            return _api_response(request, i18n.message_payload("api.cleanup_running", i18n.request_language(request))
                                 | {"job": dict(_cleanup_job)}, 409)
        _cleanup_job.clear()
        _cleanup_job.update(state="running", action=action, started=time.strftime("%Y-%m-%d %H:%M:%S"))
        threading.Thread(target=_cleanup_thread, args=(action, kw), name="cleanup", daemon=True).start()
    return _api_response(request, {"job": dict(_cleanup_job)}, 202)


def site_text(text: str) -> str:
    """Fill the install-specific placeholders of instructions and tool descriptions: {PORTAL} (portal URL of this
    install) and {FUNDUS_CLI} (this install's interpreter running the Fundus CLI)."""
    import sys
    py = sys.executable or "python"
    cli = f'"{py}" -m fundus.cli' if " " in py else f"{py} -m fundus.cli"
    return text.replace("{PORTAL}", f"{ex.PUBLIC_URL}/portal/").replace("{FUNDUS_CLI}", cli)


def _server_class():
    """MCPServer that records the calling session for every tool call (contextvar _call; see actor_for)."""
    from mcp.server.mcpserver import MCPServer

    class FundusMCP(MCPServer):
        async def call_tool(self, name, arguments, context=None):
            tok = _call.set({"actor": _context_actor(context), "tool": name})
            try:
                return await super().call_tool(name, arguments, context)
            finally:
                _call.reset(tok)
    return FundusMCP


def _fundus_version() -> str:
    """Version from pyproject.toml of this checkout (the editable install's metadata can be stale)."""
    import re as _re
    try:
        m = _re.search(r'^version = "([^"]+)"', (_config.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"), _re.M)
        return m.group(1) if m else "0.3"
    except OSError:
        return "0.3"


def _server_modules() -> list:
    """The modules whose tools and routes the server registers: every module not explicitly switched off ('off',
    fundus.modules.mode). 'on' and 'auto' stay registered – whether an 'auto' area has content decides only what the
    portal shows (fundus.modules.enabled / admin.modules), not what this installation serves."""
    return [mod for mod in modules.all_modules() if modules.mode(mod.name) != "off"]


def build_server():
    server = _server_class()(name="fundus", title="Fundus evidence archive", instructions=site_text(INSTRUCTIONS), version=_fundus_version())
    mods = _server_modules()
    for fn in [*CORE_TOOLS, *(t for mod in mods for t in mod.tools())]:
        if fn.__doc__:
            fn.__doc__ = site_text(fn.__doc__)
        server.add_tool(_counted(fn), structured_output=False)
    server.custom_route("/exhibits/{name}", methods=["GET", "HEAD"], name="exhibit_file", include_in_schema=False)(_lang_route(exhibit_file))
    server.custom_route("/api/exhibits", methods=["GET"], name="exhibit_api", include_in_schema=False)(_lang_route(exhibit_api))
    server.custom_route("/api/exhibits/sharing", methods=["POST"], name="exhibit_sharing", include_in_schema=False)(_lang_route(exhibit_sharing))
    server.custom_route("/api/exhibit-notes", methods=["POST"], name="exhibit_notes_api", include_in_schema=False)(_lang_route(exhibit_notes_api))
    server.custom_route("/api/decks/{did:int}", methods=["POST"], name="deck_api", include_in_schema=False)(_lang_route(deck_api))
    server.custom_route("/api/exhibits/move", methods=["POST"], name="move_api", include_in_schema=False)(_lang_route(move_api))
    server.custom_route("/api/exhibits/export.pptx", methods=["GET"], name="exhibit_pptx_export", include_in_schema=False)(_lang_route(exhibit_pptx))
    server.custom_route("/api/names", methods=["POST"], name="names", include_in_schema=False)(_lang_route(names))
    server.custom_route("/api/portal/settings", methods=["POST"], name="portal_settings", include_in_schema=False)(_lang_route(portal_settings))
    server.custom_route("/api/locks", methods=["GET", "POST"], name="locks_api", include_in_schema=False)(_lang_route(locks_api))
    server.custom_route("/api/stats", methods=["GET"], name="stats_api", include_in_schema=False)(_lang_route(stats_api))
    server.custom_route("/api/exhibits/{ref:path}", methods=["GET"], name="exhibit_api_one", include_in_schema=False)(_lang_route(exhibit_api))
    server.custom_route("/api/reviewers", methods=["GET", "POST"], name="reviewers_api", include_in_schema=False)(_lang_route(reviewers_api))
    server.custom_route("/api/reviews", methods=["GET", "POST"], name="reviews_api", include_in_schema=False)(_lang_route(reviews_api))
    server.custom_route("/api/reviews/models", methods=["GET"], name="review_models", include_in_schema=False)(_lang_route(reviews_api))
    server.custom_route("/api/reviews/{rid:int}", methods=["GET", "POST"], name="review_api", include_in_schema=False)(_lang_route(reviews_api))
    server.custom_route("/api/reviews/{rid:int}/overview", methods=["GET"], name="review_overview", include_in_schema=False)(_lang_route(review_overview_api))
    server.custom_route("/api/feedback", methods=["GET", "POST"], name="feedback_api", include_in_schema=False)(_lang_route(feedback_api))
    server.custom_route("/api/feedback/counts", methods=["GET"], name="feedback_counts", include_in_schema=False)(_lang_route(feedback_api))
    server.custom_route("/api/feedback/{fid:int}/overlay.png", methods=["GET"], name="feedback_overlay", include_in_schema=False)(_lang_route(feedback_overlay_api))
    server.custom_route("/api/slide-search", methods=["GET"], name="slide_search", include_in_schema=False)(_lang_route(slide_search_api))
    server.custom_route("/api/collections", methods=["GET", "POST"], name="collections_api", include_in_schema=False)(_lang_route(collections_api))
    server.custom_route("/api/collections/{cid:int}", methods=["GET", "POST"], name="collection_api", include_in_schema=False)(_lang_route(collections_api))
    server.custom_route("/api/slide-review/{ref:path}", methods=["GET"], name="slide_review", include_in_schema=False)(_lang_route(slide_review_api))
    server.custom_route("/api/cleanup", methods=["GET", "POST"], name="cleanup_api", include_in_schema=False)(_lang_route(cleanup_api))
    server.custom_route("/api/trash", methods=["GET", "POST"], name="trash_api", include_in_schema=False)(_lang_route(trash_api))
    server.custom_route("/api/archive", methods=["GET", "POST"], name="archive_api", include_in_schema=False)(_lang_route(archive_api))
    server.custom_route("/api/favorites", methods=["GET", "POST"], name="favorites_api", include_in_schema=False)(_lang_route(favorites_api))
    server.custom_route("/api/datasets", methods=["GET"], name="datasets_api", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/api/datasets/upload", methods=["POST"], name="dataset_upload", include_in_schema=False)(_lang_route(dataset_upload))
    server.custom_route("/api/datasets/ask", methods=["POST"], name="dataset_ask", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/api/datasets/catalog", methods=["GET"], name="dataset_catalog", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/api/datasets/reference", methods=["POST"], name="dataset_reference", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/api/datasets/{did:int}", methods=["GET", "POST"], name="dataset_api", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/api/datasets/{did:int}/{sub}", methods=["GET", "POST"], name="dataset_sub", include_in_schema=False)(_lang_route(datasets_api))
    server.custom_route("/datasets/{name}", methods=["GET"], name="dataset_file", include_in_schema=False)(_lang_route(dataset_file))
    server.custom_route("/api/today", methods=["GET"], name="today_api", include_in_schema=False)(_lang_route(today_api))
    server.custom_route("/api/evidence", methods=["GET"], name="evidence_api", include_in_schema=False)(_lang_route(evidence_api))
    server.custom_route("/api/evidence/{kind}/{iid:int}", methods=["GET"], name="evidence_one", include_in_schema=False)(_lang_route(evidence_api))
    server.custom_route("/api/admin/{sub:path}", methods=["GET", "POST"], name="admin_api", include_in_schema=False)(_lang_route(admin_api))
    server.custom_route("/api/health", methods=["GET"], name="health_api", include_in_schema=False)(_lang_route(health_api))
    server.custom_route("/api/usage", methods=["POST"], name="usage_api", include_in_schema=False)(_lang_route(usage_api))
    server.custom_route("/api/verified/session", methods=["GET"], name="verified_api", include_in_schema=False)(_lang_route(verified_api))
    for route in [r for mod in mods for r in mod.routes()]:      # routes of the modules this installation serves
        server.custom_route(route.path, methods=list(route.methods), name=route.name, include_in_schema=False)(
            _lang_route(route.handler, header_only=route.path.startswith("/api/app/")))   # app: header only, codes stay
    for path in ("/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png",
                 "/apple-touch-icon-{size}.png", "/apple-touch-icon-{size}-precomposed.png"):
        server.custom_route(path, methods=["GET", "HEAD"], name=f"icon{path}", include_in_schema=False)(_lang_route(site_icon))
    for path in ("/", "/portal", "/portal/{path:path}"):
        server.custom_route(path, methods=["GET", "HEAD"], name=f"portal{path}", include_in_schema=False)(_lang_route(portal_file))
    return server


def transport_security(host: str = HOST, port: int = PORT, probe_tailscale: bool = True):
    """DNS-rebinding protection: the Host headers of this machine (bind address, host name, Tailscale name and IPs,
    localhost, config allowed_hosts) – derived at start instead of a fixed list."""
    from mcp.server.transport_security import TransportSecuritySettings
    hosts = list(dict.fromkeys([f"{host}:{port}", *_config.allowed_hosts(host, port, probe_tailscale)]))
    origins = [f"{scheme}://{h}" for h in hosts for scheme in ("http", "https")]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)


# ---------------------------------------------------------------- start and stop (0.3)
# Journal Oct–Nov 2026: 'could not bind' loops right after boot (the Tailscale address did not exist yet: 4 Nov 62×,
# 26 Nov 21×) and SIGKILL on every stop (uvicorn waited forever for the open MCP streams to close, systemd killed it
# after 90 s). Now: wait for the address before binding, a bounded graceful shutdown, a clean exit.
GRACEFUL_SECONDS = float(os.environ.get("FUNDUS_GRACEFUL_SECONDS", "5"))
_stopping = threading.Event()
_SERVER_ADDR: tuple = ("127.0.0.1", 8010)     # bind address of the running server (main), for the updater's health check


def wait_for_address(host: str, port: int, timeout: float = 120.0, step: float = 2.0) -> bool:
    """Wait until host:port can be bound (address assigned – Tailscale comes up after the user manager – and the port
    free, e.g. the previous process still stopping). True when bindable; False after `timeout` (the caller tries anyway)."""
    import errno
    import socket
    deadline = time.monotonic() + max(0.0, timeout)
    said = False
    while True:
        fam = socket.AF_INET6 if ":" in host else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # as uvicorn does: TIME_WAIT is no obstacle
            s.bind((host, port))
            return True
        except OSError as e:
            if e.errno not in (errno.EADDRNOTAVAIL, errno.EADDRINUSE) or time.monotonic() >= deadline:
                return e.errno not in (errno.EADDRNOTAVAIL, errno.EADDRINUSE)
            if not said:
                why = "address not assigned yet" if e.errno == errno.EADDRNOTAVAIL else "port still in use"
                print(f"fundus: waiting for {host}:{port} ({why})", flush=True)
                said = True
        finally:
            s.close()
        time.sleep(step)


class HostGuard:
    """ASGI wrapper for the whole app (security review 6.12.2026): the MCP SDK's DNS-rebinding check covered only /mcp, so a
    web page that rebinds its own name to this server could use the portal API as "same origin". Every HTTP request must
    carry an allowed Host header (421 otherwise). Responses also get frame protection (no framing by other sites) and a
    same-origin referrer policy; the portal itself may still frame its own slide previews."""

    def __init__(self, app, hosts: list[str]):
        self.app = app
        exact, prefixes = set(), []
        for h in hosts:
            h = h.lower()
            if h.endswith(":*"):
                prefixes.append(h[:-1])                    # "127.0.0.1:*" → any port
            else:
                exact.add(h)
                name = h.rsplit(":", 1)[0]
                if name.endswith(".ts.net"):
                    exact.add(name)                        # tailscale serve (HTTPS on 443) keeps the bare name
        self.exact, self.prefixes = exact, tuple(prefixes)

    def allowed(self, host: str) -> bool:
        host = (host or "").lower()
        return host in self.exact or (bool(self.prefixes) and host.startswith(self.prefixes))

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        host = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"host"), "")
        if not self.allowed(host):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            body = b'{"error":"bad_host","message":"Host not allowed"}'
            await send({"type": "http.response.start", "status": 421,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            return await send({"type": "http.response.body", "body": body})

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                headers = list(msg.get("headers", []))
                names = {k.lower() for k, _ in headers}
                headers.append((b"content-security-policy", b"frame-ancestors 'self'"))   # enforced next to any own CSP
                if b"x-frame-options" not in names:
                    headers.append((b"x-frame-options", b"SAMEORIGIN"))
                if b"referrer-policy" not in names:
                    headers.append((b"referrer-policy", b"same-origin"))
                msg = {**msg, "headers": headers}
            await send(msg)
        return await self.app(scope, receive, send_with_headers)


def serve(server, host: str, port: int) -> int:
    """Run the streamable-HTTP app with uvicorn (instead of MCPServer.run): SO_REUSEADDR (uvicorn's own socket), a graceful
    shutdown limited to GRACEFUL_SECONDS (open MCP streams and the portal's long requests are cut after that), SIGTERM /
    SIGINT handled by uvicorn (after the graceful stop uvicorn re-raises the signal, so the process ends as 'killed by
    SIGTERM' – a clean stop for systemd – within about GRACEFUL_SECONDS). Returns the exit code otherwise: 0, or 3 when the
    socket could not be bound."""
    import uvicorn
    security = transport_security(host, port)
    app = server.streamable_http_app(streamable_http_path="/mcp", transport_security=security, host=host)
    app = HostGuard(app, security.allowed_hosts)
    config = uvicorn.Config(app, host=host, port=port, log_level=server.settings.log_level.lower(),
                            timeout_graceful_shutdown=GRACEFUL_SECONDS)
    _quiet_polling_access_log()
    userver = uvicorn.Server(config)
    try:
        userver.run()
    except SystemExit as e:            # uvicorn exits with 3 when it cannot bind
        return int(e.code or 0) if isinstance(e.code, int) else 1
    return 0 if userver.started else 3


# The portal's sidebar asks these every 60 s (portal/js/main.js refreshNav + the version check of index.html): polling, not
# use. Their access-log lines are dropped, so log-based usage counts (and the journal) only show real requests (0.3).
POLL_PATHS = frozenset({"/api/exhibits", "/api/feedback/counts", "/api/collections", "/api/trash", "/api/archive",
                        "/api/received", "/api/research", "/api/health", "/portal/index.html", "/portal/",
                        "/api/app/v1/library"})
POLL_POST_PATHS = frozenset({"/api/app/v1/changes"})     # the iPhone app's sync check (0.3.7)


def is_polling(method: str, path: str) -> bool:
    """A sidebar/status poll of the portal (GET of one of POLL_PATHS, any query string) or the app's sync check."""
    p = path.split("?", 1)[0]
    return (method in ("GET", "HEAD") and p in POLL_PATHS) or (method == "POST" and p in POLL_POST_PATHS)


def _quiet_polling_access_log() -> None:
    import logging

    class _NoPolling(logging.Filter):
        def filter(self, record):
            args = record.args if isinstance(record.args, tuple) else ()
            if len(args) >= 3 and isinstance(args[1], str) and isinstance(args[2], str):
                return not (is_polling(args[1], args[2]) and str(args[4] if len(args) > 4 else "").startswith(("2", "3")))
            return True
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _NoPolling) for f in log.filters):
        log.addFilter(_NoPolling())


def _shutdown(sched=None) -> None:
    """Stop the background work before exiting: loops stop ticking, the scheduler starts no new job."""
    _stopping.set()
    _photo_wake.set()
    if sched is not None:
        try:
            sched.stop()
        except Exception:      # noqa: BLE001 – exiting anyway
            log.debug("scheduler did not stop cleanly on exit", exc_info=True)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Fundus MCP server (streamable HTTP)")
    ap.add_argument("--db", help=f"database (default $FUNDUS_DB or {DEFAULT_DB})")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--scheduler", choices=("auto", "on", "off"), default="auto",
                    help="in-process job scheduler (import, embed, tidy, snapshot): auto = on unless the systemd timers "
                         "are installed; $FUNDUS_SCHEDULER=1/0 overrides auto")
    a = ap.parse_args(argv)
    if a.db:
        configure(a.db)
    fundus.log.setup("fundus-mcp", logfile=Path(_db_path).parent / "logs" / "fundus.log")
    # public URL of this install (config/env, else the bind address) for links; server.json tells CLI processes
    url = _config.announce_server(a.host, a.port, Path(_db_path).parent)
    from fundus import datasets as _ds, photos as _ph
    ex.PUBLIC_URL = _ph.PUBLIC_URL = _ds.PUBLIC_URL = url
    if not wait_for_address(a.host, a.port, float(os.environ.get("FUNDUS_BIND_WAIT", "120"))):
        print(f"fundus: {a.host}:{a.port} still not bindable – trying anyway (systemd restarts on failure)", flush=True)
    from fundus import scheduler
    on, why = scheduler.enabled({"on": True, "off": False}.get(a.scheduler))
    sched = scheduler.start(_db_path) if on else None
    print(f"fundus: {url}/portal/ - scheduler {'on' if on else 'off'} ({why})", flush=True)
    global _IN_SERVER, _SERVER_ADDR
    _IN_SERVER = True
    _SERVER_ADDR = (a.host, a.port)
    if os.environ.get("FUNDUS_UPDATE_THREAD", "1") == "1":     # daily look for a new release (0.3.8.3, fundus/updater.py)
        from fundus import updater
        threading.Thread(target=updater.daily_loop, args=(_stopping,), daemon=True, name="update-check").start()
    if os.environ.get("FUNDUS_GEMINI_RESUME", "1") == "1":
        from fundus import gemini as gm
        t = threading.Timer(5, gm.resume, args=(_db_path,))   # Gemini checks interrupted by a restart
        t.daemon = True            # a failed start must not wait for it (it kept dead processes alive before 0.3)
        t.start()
        threading.Thread(target=_loop_ticker, daemon=True, name="loop-ticker").start()
    if os.environ.get("FUNDUS_PHOTO_ANNOTATE", "1") == "1":
        threading.Thread(target=_photo_worker, daemon=True, name="photo-worker").start()
    if os.environ.get("FUNDUS_CLOUD_POLL", "1") == "1":
        for mod in modules.enabled_modules(_store()):     # the cloud poller belongs to the cloud module (fundus/modules/cloud.py)
            if mod.on_start:
                mod.on_start()
    code = serve(build_server(), a.host, a.port)
    _shutdown(sched)
    print(f"fundus: stopped (exit {code})", flush=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)             # daemon threads (photo worker, Gemini checks) must not hold the process: systemd waits otherwise


# ---------------------------------------------------------------- modules (0.3.1 WP-3): research, media, cloud
# At the very end of the file (after everything is defined): the module files import this module back at their first
# line, which is cycle-safe only once it is fully loaded.
from fundus.modules import research as _m_research, media as _m_media, cloud as _m_cloud   # noqa: E402

# backwards-compatible names (tests, CLI and other code use mcp_server.fundus_hypothesis …)
fundus_hypothesis = _m_research.fundus_hypothesis
fundus_finding = _m_research.fundus_finding
fundus_research_search = _m_research.fundus_research_search
fundus_research_series = _m_research.fundus_research_series
fundus_photo_search = _m_media.fundus_photo_search
fundus_photo = _m_media.fundus_photo
fundus_photo_import = _m_media.fundus_photo_import
fundus_cloud = _m_cloud.fundus_cloud
fundus_team = _m_cloud.fundus_team
research_api = _m_research.research_api
photo_file = _m_media.photo_file
photos_api = _m_media.photos_api
photo_upload = _m_media.photo_upload
photo_groups_api = _m_media.photo_groups_api
media_shares_api = _m_media.media_shares_api
cloud_api = _m_cloud.cloud_api
received_api = _m_cloud.received_api
sent_api = _m_cloud.sent_api

ALL_TOOLS = CORE_TOOLS + [* _m_research.MODULE.tools(), *_m_media.MODULE.tools(), *_m_cloud.MODULE.tools()]
TOOLS = ALL_TOOLS        # keep the old name for code that lists every tool


if __name__ == "__main__":
    main()
