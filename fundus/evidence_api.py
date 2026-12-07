"""Evidence table of the portal (0.3, view #belege): every item of the six evidence kinds in one list.

GET /api/evidence (fundus.mcp_server.evidence_api) calls `listing`, GET /api/evidence/<kind>/<id> calls `detail`,
GET /api/evidence?due=1 calls `due`, GET /api/evidence?format=csv calls `csv_text`.

The portal is the owner's view: internal items are included and marked (`visibility: internal`).

Status classes (derived, nothing is written):
  verified_independent  status 'verified' and at least one independent check 'ok' (item_check: people or Gemini)
  verified_session      status 'verified' without such a check (set by a session, an importer or the CLI)
  unverified | disputed | retracted   as stored

Speed: the list columns of all items (about 28k) are read once into memory and kept until the archive changes
(signature over change log, independent checks, slide links and tags); filtering, facets, sorting and paging then run
in Python (a few milliseconds). Text search uses query.search (hybrid: full text + semantic, lexical fallback) for the
ranking – capped at query.search's 200 hits – and applies the other filters to those hits.
"""
from __future__ import annotations

import csv
import io
import re
import threading

from fundus import i18n, query as q
from fundus.i18n import UserError
from fundus.store import Store

KINDS = ("observation", "fact", "quote", "study", "practice", "forecast")
STATUS_CLASSES = ("verified_independent", "verified_session", "unverified", "disputed", "retracted")
TAG_FACETS = ("industry", "topic", "region", "project")
SORTS = ("new", "relevance", "label", "value", "period", "source", "status", "slides", "kind")
MAX_LIMIT = 500
LABEL_CLIP = 400

# Per kind: label, sub line, value, value_text, unit, period, geo, own date (for the year facet).
_SELECT = {
    "observation": "x.metric, x.category, x.value, x.value_text, x.unit, x.period, x.geo, x.period",
    "forecast": ("x.statement, x.forecaster, x.value, CASE WHEN x.value IS NOT NULL THEN NULL "
                 "WHEN x.value_low IS NOT NULL AND x.value_high IS NOT NULL THEN printf('%g–%g', x.value_low, x.value_high) "
                 "WHEN x.value_low IS NOT NULL THEN printf('≥ %g', x.value_low) "
                 "WHEN x.value_high IS NOT NULL THEN printf('≤ %g', x.value_high) END, x.unit, x.target_period, x.geo, "
                 "coalesce(x.target_period, x.made_on)"),
    "study": "x.finding, x.design, NULL, NULL, NULL, NULL, x.region, NULL",
    "quote": ("x.text, trim(coalesce(x.speaker, '') || CASE WHEN x.organisation IS NOT NULL AND x.organisation != '' "
              "THEN coalesce(', ' || nullif(x.role, ''), '') || ' · ' || x.organisation ELSE coalesce(', ' || nullif(x.role, ''), '') END), "
              "NULL, NULL, NULL, x.said_on, NULL, x.said_on"),
    "practice": "x.what, x.organisation, NULL, NULL, NULL, x.year, x.country, x.year",
    "fact": "x.title, x.kind, NULL, NULL, NULL, x.date, x.geo, x.date",
}
_YEAR = re.compile(r"(19|20)\d\d")

_cache: dict[str, tuple] = {}
_cache_lock = threading.Lock()


# ------------------------------------------------------------------ base rows (cached)
def _signature(store: Store) -> tuple:
    db = store.db
    one = lambda sql: db.execute(sql).fetchone()[0]   # noqa: E731
    return (one("SELECT max(id) FROM changelog"), one("SELECT max(id) FROM item_check"),
            one("SELECT count(*) FROM exhibit_link"), one("SELECT count(*) FROM tag"),
            one("SELECT count(*) FROM exhibit WHERE project = '_trash'"),
            *(one(f"SELECT max(id) FROM {k}") for k in KINDS))


def _year(*vals) -> str | None:
    for v in vals:
        m = _YEAR.search(str(v or ""))
        if m:
            return m.group(0)
    return None


def _load(store: Store) -> dict:
    db = store.db
    checked = {(k, i) for k, i in db.execute("SELECT DISTINCT target_kind, target_id FROM item_check WHERE verdict = 'ok'")}
    slides: dict[tuple, int] = {}
    for k, i, n in db.execute("SELECT el.target_kind, el.target_id, count(DISTINCT el.exhibit_id) FROM exhibit_link el "
                              "JOIN exhibit e ON e.id = el.exhibit_id WHERE el.role != 'mentions' AND e.project != '_trash' "
                              "GROUP BY 1, 2"):
        slides[(k, i)] = n
    tags: dict[tuple, dict] = {}
    for k, i, f, v in db.execute(f"SELECT item_kind, item_id, facet, value FROM tag WHERE item_kind IN ({','.join('?' * len(KINDS))})",
                                 KINDS):
        tags.setdefault((k, i), {}).setdefault(f, []).append(v)
    docs = {r[0]: r[1:] for r in db.execute("SELECT d.id, d.title, d.url, d.published, p.name FROM document d "
                                            "LEFT JOIN publisher p ON p.id = d.publisher_id")}
    rows = []
    for kind in KINDS:
        for r in db.execute(f"SELECT x.id, {_SELECT[kind]}, x.document_id, x.status, x.visibility, x.created_at FROM {kind} x"):
            (iid, label, sub, value, value_text, unit, period, geo, own_date, doc_id, status, vis, created) = r
            key = (kind, str(iid))
            d = docs.get(doc_id) or (None, None, None, None)
            if status == "verified":
                status = "verified_independent" if key in checked else "verified_session"
            rows.append({
                "kind": kind, "id": iid, "label": q.clip(label, LABEL_CLIP), "sub": q.clip(sub, 160) or None,
                "value": value, "value_text": value_text, "unit": unit, "period": period, "geo": geo,
                "year": _year(own_date, d[2]), "status": status, "visibility": vis, "created_at": created,
                "doc_id": doc_id, "doc_title": q.clip(d[0], 200), "url": d[1], "published": d[2], "publisher": d[3],
                "slides": slides.get(key, 0), "tags": tags.get(key, {}),
            })
    vocab = {(f, v): lbl for f, v, lbl in db.execute("SELECT facet, value, label FROM vocab")}
    vocab.update({("project", s): t for s, t in db.execute("SELECT slug, title FROM project")})
    return {"rows": rows, "vocab": vocab}


def base(store: Store) -> dict:
    """The cached list rows of all evidence items (rebuilt when the archive changed)."""
    sig = _signature(store)
    key = str(getattr(store, "path", id(store)))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig:
            return hit[1]
    data = _load(store)
    with _cache_lock:
        _cache[key] = (sig, data)
    return data


# ------------------------------------------------------------------ filters
def _as_list(v) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple, set)):
        out = []
        for x in v:
            out += _as_list(x)
        return out
    return [s.strip() for s in str(v).split(",") if s.strip()]


def parse_filters(params) -> dict:
    """Filters from query parameters (a Starlette QueryParams or a dict): kind, status, industry, topic, region, project
    (comma lists), year_from, year_to, used (1 | 0), visibility (public | internal), q, mode."""
    get = params.get
    f = {k: _as_list(get(k)) for k in ("kind", "status", *TAG_FACETS)}
    for k in f["kind"]:
        if k not in KINDS:
            raise UserError("evidence_api.unknown_kind", kind=k, kinds=', '.join(KINDS))
    for s in f["status"]:
        if s not in STATUS_CLASSES and s != "verified":
            raise UserError("evidence_api.unknown_status", status=s, statuses=', '.join(STATUS_CLASSES))
    f["year_from"] = (get("year_from") or "").strip() or None
    f["year_to"] = (get("year_to") or "").strip() or None
    used = (get("used") or "").strip()
    f["used"] = used if used in ("0", "1") else None
    vis = (get("visibility") or "").strip()
    f["visibility"] = vis if vis in ("public", "internal") else None
    f["q"] = (get("q") or "").strip()
    f["mode"] = (get("mode") or "hybrid").strip() or "hybrid"
    return f


def _expand(store: Store, facet: str, values: list[str]) -> set[str]:
    if facet == "project":
        return set(values)
    out: set[str] = set()
    for v in values:
        out.update(q.descendants(store, facet, v))
    return out


def _predicates(store: Store, f: dict) -> dict:
    """{facet name: predicate(row)} – one per active filter, so facet counts can leave their own filter out."""
    preds = {}
    if f["kind"]:
        ks = set(f["kind"])
        preds["kind"] = lambda r: r["kind"] in ks
    if f["status"]:
        ss = set(f["status"])
        if "verified" in ss:
            ss |= {"verified_independent", "verified_session"}
        preds["status"] = lambda r: r["status"] in ss
    for facet in TAG_FACETS:
        if f[facet]:
            vals = _expand(store, facet, f[facet])
            preds[facet] = (lambda vs, fc: lambda r: any(v in vs for v in r["tags"].get(fc, ())))(vals, facet)
    if f["year_from"] or f["year_to"]:
        lo, hi = f["year_from"] or "0000", f["year_to"] or "9999"
        preds["year"] = lambda r: r["year"] is not None and lo <= r["year"] <= hi
    if f["used"]:
        want = f["used"] == "1"
        preds["used"] = lambda r: (r["slides"] > 0) == want
    if f["visibility"]:
        vis = f["visibility"]
        preds["visibility"] = lambda r: r["visibility"] == vis
    return preds


def _search_rank(store: Store, f: dict) -> tuple[dict, dict]:
    """{(kind, id): rank} of the text search plus info (mode, fallback, capped)."""
    kinds = f["kind"] or list(KINDS)
    kw = {facet: f[facet] or None for facet in ("industry", "topic", "region")}
    res = q.search(store, f["q"], kind=kinds, limit=200, include_internal=True, mode=f["mode"],
                   project=(f["project"][0] if len(f["project"]) == 1 else None), **kw)
    rank = {(r["kind"], r["id"]): i for i, r in enumerate(res["results"])}
    info = {"mode": res.get("mode"), "match": res.get("match")}
    if res.get("fallback"):
        info["fallback"] = res["fallback"]
    if res.get("more"):
        info["capped"] = True
    return rank, info


def _sort_key(sort: str, rank: dict | None):
    if sort == "relevance" and rank is not None:
        return lambda r: rank.get((r["kind"], r["id"]), 10 ** 9)
    if sort == "label":
        return lambda r: (r["label"] or "").lower()
    if sort == "value":
        return lambda r: (r["value"] is None, r["value"] if r["value"] is not None else 0)
    if sort == "period":
        return lambda r: (r["year"] or "", str(r["period"] or ""))
    if sort == "source":
        return lambda r: ((r["publisher"] or r["doc_title"] or "~").lower())
    if sort == "status":
        return lambda r: STATUS_CLASSES.index(r["status"]) if r["status"] in STATUS_CLASSES else 9
    if sort == "slides":
        return lambda r: r["slides"]
    if sort == "kind":
        return lambda r: KINDS.index(r["kind"])
    return lambda r: (r["created_at"] or "", r["id"])


def _filtered(store: Store, f: dict, sort: str | None, direction: str | None):
    data = base(store)
    rows = data["rows"]
    rank, info = (None, {})
    if f["q"]:
        rank, info = _search_rank(store, f)
        rows = [r for r in rows if (r["kind"], r["id"]) in rank]
    preds = _predicates(store, f)
    sort = sort if sort in SORTS else ("relevance" if rank is not None else "new")
    if sort == "relevance" and rank is None:
        sort = "new"
    desc = (direction or ("desc" if sort in ("new", "slides", "period", "value") else "asc")) == "desc"
    hits = [r for r in rows if all(p(r) for p in preds.values())]
    hits.sort(key=_sort_key(sort, rank), reverse=desc)
    return data, rows, preds, hits, sort, desc, info


# ------------------------------------------------------------------ facets
def _facets(data: dict, rows: list[dict], preds: dict) -> dict:
    vocab = data["vocab"]

    def pool(skip: str):
        ps = [p for k, p in preds.items() if k != skip]
        return [r for r in rows if all(p(r) for p in ps)]

    def counted(values) -> list[dict]:
        c: dict = {}
        for v in values:
            c[v] = c.get(v, 0) + 1
        return c

    out = {}
    c = counted(r["kind"] for r in pool("kind"))
    out["kind"] = [{"value": k, "n": c.get(k, 0)} for k in KINDS]
    c = counted(r["status"] for r in pool("status"))
    out["status"] = [{"value": s, "n": c.get(s, 0)} for s in STATUS_CLASSES]
    for facet in TAG_FACETS:
        c = counted(v for r in pool(facet) for v in r["tags"].get(facet, ()))
        top = sorted(c.items(), key=lambda x: (-x[1], x[0]))[:40]
        out[facet] = [{"value": v, "label": vocab.get((facet, v)) or v, "n": n} for v, n in top]
    c = counted(r["year"] for r in pool("year") if r["year"])
    out["year"] = [{"value": y, "n": n} for y, n in sorted(c.items(), reverse=True)]
    c = counted("1" if r["slides"] else "0" for r in pool("used"))
    out["used"] = [{"value": "1", "n": c.get("1", 0)}, {"value": "0", "n": c.get("0", 0)}]
    c = counted(r["visibility"] for r in pool("visibility"))
    out["visibility"] = [{"value": v, "n": c.get(v, 0)} for v in ("public", "internal")]
    return out


# ------------------------------------------------------------------ list
def _public(r: dict) -> dict:
    out = {k: r[k] for k in ("kind", "id", "label", "sub", "value", "value_text", "unit", "period", "geo", "year", "status",
                             "visibility", "slides", "created_at") if r[k] not in (None, "")}
    out["ref"] = f"{r['kind']}:{r['id']}"
    out["slides"] = r["slides"]
    src = {"title": r["doc_title"], "publisher": r["publisher"], "url": r["url"], "published": r["published"], "doc_id": r["doc_id"]}
    src = {k: v for k, v in src.items() if v not in (None, "")}
    if src:
        out["source"] = src
    return out


def slide_refs(store: Store, kind: str, item_id, limit: int = 5) -> list[dict]:
    """Slides showing an item (exhibit_link, not in the trash): id, ref, title, project."""
    rows = store.db.execute(
        "SELECT DISTINCT e.id, e.project, e.slug, e.title FROM exhibit_link el JOIN exhibit e ON e.id = el.exhibit_id "
        "WHERE el.target_kind = ? AND el.target_id = ? AND el.role != 'mentions' AND e.project != '_trash' "
        "ORDER BY e.updated_at DESC LIMIT ?", (kind, str(item_id), limit)).fetchall()
    return [{"id": r["id"], "ref": f"{r['project']}/{r['slug']}", "project": r["project"], "title": q.clip(r["title"], 160)}
            for r in rows]


def listing(store: Store, params, offset: int = 0, limit: int = 100, sort: str | None = None,
            direction: str | None = None, facets: bool = True) -> dict:
    """One page of evidence items with total, facets (counts leave their own filter out) and search info."""
    f = parse_filters(params)
    limit = max(1, min(int(limit or 100), MAX_LIMIT))
    offset = max(0, int(offset or 0))
    data, rows, preds, hits, sort, desc, info = _filtered(store, f, sort, direction)
    page = [_public(r) for r in hits[offset:offset + limit]]
    for it in page:
        if it["slides"]:
            it["slide_refs"] = slide_refs(store, it["kind"], it["id"], 3)
    out = {"total": len(hits), "all": len(data["rows"]), "offset": offset, "limit": limit, "sort": sort,
           "dir": "desc" if desc else "asc", "items": page}
    if f["q"]:
        out["query"] = f["q"]
        out.update(info)
    if facets:
        out["facets"] = _facets(data, rows, preds)
    return out


CSV_COLUMNS = tuple((k, i18n.lazy(f"evidence_api.csv.{k}")) for k in (     # header texts in the request's language
    "ref", "kind", "label", "sub", "value", "value_text", "unit", "period", "geo", "year", "doc_title", "publisher", "published",
    "url", "status", "visibility", "slides"))


def csv_text(store: Store, params, sort: str | None = None, direction: str | None = None) -> str:
    """All items of the current filter as CSV (semicolon, UTF-8 with BOM – opens in Excel with German settings)."""
    f = parse_filters(params)
    _, _, _, hits, *_ = _filtered(store, f, sort, direction)
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow([str(h) for _, h in CSV_COLUMNS])
    for r in hits:
        w.writerow([f"{r['kind']}:{r['id']}" if k == "ref" else ("" if r.get(k) is None else r[k]) for k, _ in CSV_COLUMNS])
    return buf.getvalue()


# ------------------------------------------------------------------ detail
def citation(item: dict) -> str:
    """One source line: Publisher (Year): Title. URL, locator."""
    doc = item.get("document") or {}
    pub = (doc.get("publisher") or {}).get("name") if isinstance(doc.get("publisher"), dict) else doc.get("publisher")
    year = _year(doc.get("published"))
    head = f"{pub} ({year})" if pub and year else (pub or (f"({year})" if year else ""))
    parts = [p for p in (head, doc.get("title")) if p]
    line = ": ".join(parts) if parts else i18n.tr("evidence_api.no_source")
    if doc.get("url"):
        line += f"{'' if line[-1] in '.?!' else '.'} {doc['url']}"
    if item.get("locator"):
        line += f", {item['locator']}"
    return line


def _value_text(item: dict) -> str:
    v = item.get("value")
    if v is None:
        return item.get("value_text") or ""
    s = f"{v:g}" if isinstance(v, float) else str(v)
    unit = item.get("unit") or ""
    return f"{s} {unit}".strip() if unit not in ("%", "percent") else f"{s} %"


def copy_text(item: dict) -> str:
    """'Zitat kopieren': the statement with its value and the source line."""
    kind = item["kind"]
    cite = citation(item)
    if kind == "quote":
        who = ", ".join(x for x in (item.get("speaker"), item.get("role"), item.get("organisation")) if x)
        if who:
            return i18n.tr("evidence_api.copy_quote_by", text=item.get("text", ""), who=who.rstrip(" ."), cite=cite)
        return i18n.tr("evidence_api.copy_quote", text=item.get("text", ""), cite=cite)
    label = item.get(q.LABEL_COL[kind]) or ""
    val = _value_text(item)
    ctx = ", ".join(x for x in (item.get("period") or item.get("target_period"), item.get("geo")) if x)
    s = label + (f": {val}" if val else "") + (f" ({ctx})" if ctx else "")
    return i18n.tr("evidence_api.copy_statement", statement=s.rstrip(" ."), cite=cite)


def detail(store: Store, kind: str, item_id) -> dict:
    """One item for the inspector: all fields (query.get), status class, independent checks, slides, citation lines."""
    if kind not in KINDS:
        raise UserError("evidence_api.unknown_kind", kind=kind, kinds=', '.join(KINDS))
    item = q.get(store, kind, item_id, include_internal=True, with_related=False)
    if item.get("kind") != kind:          # a fact's own 'kind' column (regulation, tool …) overwrote the item kind
        item["fact_kind"], item["kind"] = item.get("kind"), kind
    iid = item["id"]
    checks = [dict(r) for r in store.db.execute(
        "SELECT c.verdict, c.note, c.evidence, c.created_at, r.kind AS reviewer_kind, "
        "trim(r.first_name || ' ' || r.last_name) AS reviewer FROM item_check c LEFT JOIN reviewer r ON r.id = c.reviewer_id "
        "WHERE c.target_kind = ? AND c.target_id = ? ORDER BY c.id DESC LIMIT 20", (kind, str(iid)))]
    status = item.get("status")
    if status == "verified":
        status = "verified_independent" if any(c["verdict"] == "ok" for c in checks) else "verified_session"
    from fundus import exhibits as ex
    slides = []
    for s in slide_refs(store, kind, iid, 30):
        row = store.db.execute("SELECT * FROM exhibit WHERE id = ?", (s["id"],)).fetchone()
        sf = ex.summary_fields(store, row) if row is not None else {}
        slides.append({**s, **{k: sf[k] for k in ("preview_url", "review_stage", "confidence", "set", "set_title", "version")
                               if sf.get(k) is not None}})
    total = store.db.execute(
        "SELECT count(DISTINCT el.exhibit_id) FROM exhibit_link el JOIN exhibit e ON e.id = el.exhibit_id "
        "WHERE el.target_kind = ? AND el.target_id = ? AND el.role != 'mentions' AND e.project != '_trash'",
        (kind, str(iid))).fetchone()[0]
    return {**item, "ref": f"{kind}:{iid}", "status_class": status, "checks": checks, "slides": slides, "slides_total": total,
            "citation": citation(item), "copy_text": copy_text(item)}


# ------------------------------------------------------------------ due editions
def due(store: Store, limit: int = 500) -> dict:
    """Series whose new edition is due (query.update_targets), for the view #belege?due=1."""
    return q.update_targets(store, limit=limit, include_internal=True)
