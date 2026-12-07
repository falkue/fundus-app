"""Storage-saving datasets (9 Nov 2026): keep the metadata, evict re-obtainable raw data, rehydrate on request.

    origin_of(store, d)                    'downloaded' | 'derived' | 'own' – set by hand or inferred (unsure → own)
    recipe_of(store, d) · has_recipe(r)    how to obtain the data again: download URLs, command/script, version, checksums
    evict_check(store, d)                  reasons why a dataset may NOT be evicted (empty list = allowed)
    evict(store, ref, …)                   write + verify a sample (≤ 1000 rows per table), record the recipe, then delete
                                           the stored originals and Parquet copies (optionally the registered source files /
                                           the reference folder). Refuses hard unless origin 'downloaded' and a recipe exists.
    rehydrate(store, ref, fetcher=None)    run the recipe, compare checksums: identical → restore the same version;
                                           different → a new version and a reported deviation (never silently overwritten)
    start_rehydrate(store, ref)            the same as a background process (CLI), status in meta 'rehydrate:<id>'
    candidates(store, min_gb)              read-only report: big datasets, origin, recipe, last real use, duplicate storage
    audit_paths(store, root)               read-only report: folders of Fundus-Data classified raw/derived/own/mixed by size

Evicted datasets keep everything but the data: title, descriptions, profiles, row/column counts, checksums (dataset_file
rows stay with evicted_at set), lineage, usage, links, citation, plus a sample in data/datasets/samples/. Preview is
served from the sample; query answers with a German notice how to request the data. Derived datasets built from an
evicted input are untouched (their own files stay); lineage marks the input as "ausgelagert, anforderbar".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import fundus.log
from fundus import i18n
from fundus.i18n import UserError, UserPermissionError, tr
from fundus.store import Store


class UserRuntimeError(i18n.CodedError, RuntimeError):
    """RuntimeError with a message code (fundus.i18n): text in the request's language, else as written."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        RuntimeError.__init__(self, self.text())


class UserFileNotFoundError(i18n.CodedError, FileNotFoundError):
    """FileNotFoundError with a message code (fundus.i18n): text in the request's language, else as written."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        FileNotFoundError.__init__(self, self.text())


log = fundus.log.get(__name__)

ORIGINS = ("downloaded", "derived", "own")
ORIGIN_LABELS = {"downloaded": i18n.lazy("dataset_storage.origin_label.downloaded"),
                 "derived": i18n.lazy("dataset_storage.origin_label.derived"), "own": i18n.lazy("dataset_storage.origin_label.own")}
SAMPLE_MAX = 1000
LAST_USE_TOOLS = ("preview", "query", "hypothesis", "path")      # real uses for the candidates report ('show' ignored)
DERIVED_PARTS = ("_analysen", "derived", "_derived", "analysen", "ergebnisse", "results")
KEEP_PARTS = ("_scripts", "scripts", "skripte")
RECIPE_KEYS = ("download_urls", "command", "note")              # editable part of dataset.recipe
DOWNLOAD_UA = "Fundus-dataset-fetch/1.0 (research archive)"
REHYDRATE_TIMEOUT = int(os.environ.get("FUNDUS_REHYDRATE_TIMEOUT", str(6 * 3600)))
FILE_URL = re.compile(r"\.(csv|tsv|txt|dat|xlsx|xlsm|json|jsonl|ndjson|parquet|gz|zip|pdf|xml)(\?.*)?$", re.I)
NOTICE = i18n.lazy("dataset_storage.evicted_notice")      # the full notices with it: datasets.notice.* (fundus/locales)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def data_root() -> Path:
    """Folder of the raw data collection (Fundus-Data) – duplicate storage and the --paths audit."""
    return Path(os.environ.get("FUNDUS_DATA_ROOT") or (Path.home() / "Projects" / "Software" / "Fundus-Data")).expanduser()


def _ds():
    from fundus import datasets
    return datasets


def _json(v, default):
    if not v:
        return default
    try:
        x = json.loads(v)
    except (TypeError, ValueError):
        return default
    return x if isinstance(x, type(default)) else default


# ------------------------------------------------------------------ origin
def _paths(store: Store, did: int) -> list[str]:
    out = [r[0] for r in store.db.execute("SELECT DISTINCT source_path FROM dataset_file WHERE dataset_id = ? AND source_path "
                                          "IS NOT NULL LIMIT 50", (did,))]
    out += [r[0] for r in store.db.execute("SELECT path FROM dataset_location WHERE dataset_id = ?", (did,))]
    return out


def _derived_path(p: str) -> bool:
    parts = [x.lower() for x in Path(p).parts]
    return any(x in DERIVED_PARTS for x in parts)


def infer_origin(store: Store, d) -> tuple[str, str]:
    """(origin, reason) from what the dataset carries. Order: lineage → derived folders → own publisher → internal
    without public URL → script without URL → public URL/publisher → own (when unsure: own, never evicted)."""
    from fundus import dataset_catalog as cat
    did = d["id"]
    if store.db.execute("SELECT 1 FROM dataset_input WHERE dataset_id = ? LIMIT 1", (did,)).fetchone():
        return "derived", tr("dataset_storage.reason.lineage")
    paths = _paths(store, did)
    hit = next((p for p in paths if _derived_path(p)), None)
    if hit:
        return "derived", tr("dataset_storage.reason.analysis_folder", path=hit)
    url = (d["url"] or "").strip()
    public_url = url.lower().startswith(("http://", "https://"))
    if d["publisher"] and cat.publisher_group(store, d["publisher"]) == cat.OWN_GROUP:
        return "own", tr("dataset_storage.reason.own_publisher")
    if d["visibility"] == "internal" and not public_url:
        return "own", tr("dataset_storage.reason.internal_no_url")
    if (d["script"] or "").strip() and not public_url and not d["publisher"]:
        return "derived", tr("dataset_storage.reason.script")
    if public_url or d["publisher"]:
        return "downloaded", tr("dataset_storage.reason.public_source")
    return "own", tr("dataset_storage.reason.no_source")


def origin_of(store: Store, d) -> dict:
    """{origin, source: 'set' | 'inferred', reason}."""
    o = d["origin"] if "origin" in d.keys() else None
    if o in ORIGINS:
        return {"origin": o, "source": "set", "reason": tr("dataset_storage.reason.set_by_hand")}
    o, why = infer_origin(store, d)
    return {"origin": o, "source": "inferred", "reason": why}


def check_origin(v) -> str | None:
    if v in (None, "", "inferred", "auto"):
        return None
    if v not in ORIGINS:
        raise UserError("dataset_storage.origin", origins=' | '.join(ORIGINS))
    return v


# ------------------------------------------------------------------ recipe
def recipe_of(store: Store, d) -> dict:
    """How to obtain the data again: the stored recipe (download_urls, command, note, expected checksums) completed from
    the dataset's fields (url, update_hint, script, retrieved_at, version source_url)."""
    r = _json(d["recipe"] if "recipe" in d.keys() else None, {})
    urls = [u for u in r.get("download_urls") or [] if u]
    pages = []
    for u in [d["url"]] + [x[0] for x in store.db.execute("SELECT source_url FROM dataset_version WHERE dataset_id = ? AND n = ?",
                                                          (d["id"], d["current_version"]))]:
        if u and str(u).lower().startswith(("http://", "https://")) and u not in urls and u not in pages:
            pages.append(u)
    hint = (d["update_hint"] or "").strip()
    for u in re.findall(r"https?://\S+", hint):
        u = u.rstrip(").,;")
        if u not in urls and u not in pages:
            pages.append(u)
    out = {"download_urls": urls, "source_urls": pages, "command": (r.get("command") or "").strip() or None,
           "script": (d["script"] or "").strip() or None, "update_hint": hint or None, "note": r.get("note"),
           "version": d["current_version"], "retrieved_at": d["retrieved_at"], "published": d["published"]}
    if r.get("expected"):
        out["expected"] = r["expected"]
    if r.get("evicted"):
        out["evicted"] = r["evicted"]
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def has_recipe(r: dict) -> bool:
    return bool(r.get("download_urls") or r.get("source_urls") or r.get("command") or r.get("script"))


def update_recipe(store: Store, d, value) -> str | None:
    """New JSON for dataset.recipe: the editable keys from value (dict; None/{} clears them), expected checksums kept."""
    cur = _json(d["recipe"], {})
    if value in (None, "", {}):
        keep = {k: cur[k] for k in ("expected", "evicted") if k in cur}
        return json.dumps(keep, ensure_ascii=False) if keep else None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise UserError("dataset_storage.recipe_format") from None
    if not isinstance(value, dict) or set(value) - set(RECIPE_KEYS):
        raise UserError("dataset_storage.recipe_keys", keys=', '.join(RECIPE_KEYS))
    new = dict(cur)
    for k, v in value.items():
        if k == "download_urls":
            v = [str(u).strip() for u in (v if isinstance(v, list) else [v]) if str(u or "").strip()]
            if any(not u.lower().startswith(("http://", "https://")) for u in v):
                raise UserError("dataset_storage.recipe_urls")
        elif v is not None:
            v = str(v).strip() or None
        if v in (None, []):
            new.pop(k, None)
        else:
            new[k] = v
    return json.dumps(new, ensure_ascii=False) if new else None


# ------------------------------------------------------------------ samples
def samples_dir(store: Store) -> Path:
    return _ds().files_dir(store) / "samples"


def sample_path(store: Store, sha: str) -> Path:
    return samples_dir(store) / sha[:2] / f"{sha}.parquet"


def samples_of(store: Store, did: int) -> dict[int, dict]:
    return {r["file_id"]: {"sha": r["sha"], "rows": r["rows"], "bytes": r["bytes"], "path": str(sample_path(store, r["sha"]))}
            for r in store.db.execute("SELECT * FROM dataset_sample WHERE dataset_id = ?", (did,))}


def _write_sample(store: Store, f, work: Path) -> dict:
    """A verified sample of one table (≤ SAMPLE_MAX rows, reservoir sample, fixed seed) – stored content-addressed."""
    ds = _ds()
    src = ds.file_path(store, f["parquet_sha"], "parquet")
    if not src.is_file():
        raise UserFileNotFoundError("dataset_storage.parquet_missing", name=f['name'])
    con = ds._duck(store)
    tmp = work / f"s{f['id']}.parquet"
    try:
        n_all = con.execute(f"SELECT count(*) FROM read_parquet({ds._q(src)})").fetchone()[0]
        sql = (f"SELECT * FROM read_parquet({ds._q(src)})" if n_all <= SAMPLE_MAX else
               f"SELECT * FROM read_parquet({ds._q(src)}) USING SAMPLE reservoir({SAMPLE_MAX} ROWS) REPEATABLE (42)")
        con.execute(f"COPY ({sql}) TO {ds._q(tmp)} (FORMAT parquet, COMPRESSION zstd)")
        cols_src = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet({ds._q(src)})").fetchall()]
        cols_s = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet({ds._q(tmp)})").fetchall()]
        n_s = con.execute(f"SELECT count(*) FROM read_parquet({ds._q(tmp)})").fetchone()[0]
    finally:
        con.close()
    if cols_s != cols_src or n_s != min(n_all, SAMPLE_MAX):
        raise UserError("dataset_storage.sample_failed" if cols_s == cols_src else "dataset_storage.sample_failed_columns",
                        name=f['name'], rows=n_s)
    sha = ds._sha_file(tmp)
    dst = sample_path(store, sha)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copyfile(tmp, dst)
    if ds._sha_file(dst) != sha:                              # verify the stored copy before anything is deleted
        raise UserError("dataset_storage.sample_checksum", name=f['name'])
    return {"file_id": f["id"], "sha": sha, "rows": n_s, "bytes": dst.stat().st_size}


# ------------------------------------------------------------------ evict
def _evict_files(store: Store, d, all_versions: bool) -> list:
    if all_versions:
        return store.db.execute("SELECT * FROM dataset_file WHERE dataset_id = ? AND evicted_at IS NULL ORDER BY id", (d["id"],)).fetchall()
    return store.db.execute("SELECT * FROM dataset_file WHERE dataset_id = ? AND version = ? AND evicted_at IS NULL ORDER BY id",
                            (d["id"], d["current_version"])).fetchall()


def evict_check(store: Store, d, all_versions: bool = False, delete_source: bool = False) -> list[str]:
    """Reasons why the dataset must not be evicted (German, empty = allowed)."""
    why = []
    o = origin_of(store, d)
    if o["origin"] != "downloaded":
        why.append(tr("dataset_storage.why.origin", origin=o["origin"], reason=o["reason"]))
    r = recipe_of(store, d)
    if not has_recipe(r):
        why.append(tr("dataset_storage.why.no_recipe"))
    if d["removed_at"]:
        why.append(tr("dataset_storage.why.deleted"))
    if d["evicted_at"]:
        why.append(tr("dataset_storage.why.already_evicted"))
    holding = d["holding"] or "stored"
    if holding == "reference" and not delete_source:
        why.append(tr("dataset_storage.why.reference"))
    if holding == "stored":
        versions = {r_[0] for r_ in store.db.execute("SELECT DISTINCT version FROM dataset_file WHERE dataset_id = ? AND evicted_at IS NULL",
                                                     (d["id"],))}
        if not versions:
            why.append(tr("dataset_storage.why.no_files"))
        elif not all_versions and (versions - {d["current_version"]} or d["table_scope"] == "merged"):
            why.append(tr("dataset_storage.why.older_versions"))
    return why


def _inside(p: Path, root: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def evict(store: Store, ref, delete_source: bool = False, all_versions: bool = False, dry_run: bool = False,
          actor: str = "cli") -> dict:
    """Evict a dataset's raw data (see module doc). dry_run: the plan only. delete_source: also delete the registered
    source files (only those whose checksum still matches) or, for a reference, its folder."""
    ds = _ds()
    d = ds._row(store, ref)
    why = evict_check(store, d, all_versions=all_versions, delete_source=delete_source)
    files = _evict_files(store, d, all_versions) if (d["holding"] or "stored") == "stored" else []
    ids = {f["id"] for f in files}
    keys: dict[tuple[str, str], int] = {}
    for f in files:
        keys[(f["sha"], f["ext"])] = f["bytes"] or 0
        if f["parquet_sha"]:
            keys[(f["parquet_sha"], "parquet")] = 0
    shared = set()
    for (sha, ext) in keys:              # content-addressed: never delete a file another (non-evicted) row still needs
        for r in store.db.execute("SELECT id FROM dataset_file WHERE ((sha = ? AND ext = ?) OR (parquet_sha = ? AND ? = 'parquet')) "
                                  "AND evicted_at IS NULL", (sha, ext, sha, ext)):
            if r[0] not in ids:
                shared.add((sha, ext))
                break
    sizes = {}
    for k in keys:
        p = ds.file_path(store, *k)
        sizes[k] = p.stat().st_size if p.is_file() else 0
    free = sum(v for k, v in sizes.items() if k not in shared)
    loc = None
    if (d["holding"] or "stored") == "reference":
        from fundus import dataset_catalog as cat
        loc = cat.location(store, d["id"], manifest=True)
    srcs = []
    if delete_source and files:
        for f in files:
            sp = Path(f["source_path"]) if f["source_path"] else None
            if sp and sp.is_file() and str(sp) not in {s["path"] for s in srcs}:
                srcs.append({"path": str(sp), "sha": f["sha"], "bytes": sp.stat().st_size})
    plan = {"dataset": d["id"], "ref": f"dataset:{d['id']}", "title": d["title"], "origin": origin_of(store, d),
            "recipe": recipe_of(store, d), "files": len(files), "tables": sum(f["role"] == "table" for f in files),
            "bytes_freed": free, "shared_kept": len(shared),
            **({"source_files": len(srcs), "source_bytes": sum(s["bytes"] for s in srcs)} if srcs else {}),
            **({"reference_path": loc and loc.get("path"), "reference_bytes": loc and loc.get("bytes")} if loc else {})}
    if why:
        raise UserPermissionError("dataset_storage.evict_refused", id=d["id"], reasons="; ".join(why))
    if dry_run:
        return {"dry_run": True, **plan}
    # 1. samples – written and verified before anything is deleted
    work = ds.files_dir(store) / "incoming" / f"evict-{d['id']}-{os.getpid()}-{datetime.now():%H%M%S%f}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        samples = [_write_sample(store, f, work) for f in files if f["role"] == "table" and f["parquet_sha"]]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    # 2. recipe with the expected checksums (originals and Parquet copies, or a reference's file listing)
    rec = _json(d["recipe"], {})
    rec["expected"] = {"version": d["current_version"], "retrieved_at": d["retrieved_at"],
                       "files": [{"file_id": f["id"], "version": f["version"], "role": f["role"], "name": f["name"],
                                  "table": f["table_name"], "sha": f["sha"], "ext": f["ext"], "bytes": f["bytes"],
                                  "parquet_sha": f["parquet_sha"], "rows": f["rows"], "source_path": f["source_path"]} for f in files]}
    if loc:
        rec["expected"]["location"] = {"path": loc.get("path"), "bytes": loc.get("bytes"), "files": loc.get("files"),
                                       "manifest": [m for m in loc.get("manifest") or [] if "bytes" in m]}
    now = _now()
    rec["evicted"] = {"at": now, "by": actor, "bytes_freed": free, "source_deleted": bool(delete_source)}
    with store.batch(actor):
        for s in samples:
            store.db.execute("INSERT OR REPLACE INTO dataset_sample(file_id, dataset_id, version, sha, rows, bytes, created_at) "
                             "VALUES (?,?,(SELECT version FROM dataset_file WHERE id = ?),?,?,?,?)",
                             (s["file_id"], d["id"], s["file_id"], s["sha"], s["rows"], s["bytes"], now))
        store.db.executemany("UPDATE dataset_file SET evicted_at = ? WHERE id = ?", [(now, i) for i in ids])
        store.db.execute("UPDATE dataset SET evicted_at = ?, recipe = ?, updated_at = ? WHERE id = ?",
                         (now, json.dumps(rec, ensure_ascii=False, default=str), now, d["id"]))
        if loc:
            store.db.execute("UPDATE dataset_location SET status = 'evicted', checked_at = ? WHERE dataset_id = ?", (now, d["id"]))
        store.log("dataset", d["id"], "evict", {"files": len(files), "samples": len(samples), "bytes_freed": free,
                                                "shared_kept": len(shared), "delete_source": bool(delete_source)})
    # 3. delete – only after the database says evicted (a crash leaves files that fixity/orphans report, never a hole)
    deleted = 0
    for k in keys:
        if k in shared:
            continue
        p = ds.file_path(store, *k)
        try:
            p.unlink()
            deleted += 1
        except FileNotFoundError:
            pass
    src_deleted, src_bytes = 0, 0
    for s in srcs:
        p = Path(s["path"])
        if p.is_file() and ds._sha_file(p) == s["sha"] and not store.db.execute(
                "SELECT 1 FROM dataset_file WHERE source_path = ? AND evicted_at IS NULL LIMIT 1", (s["path"],)).fetchone():
            p.unlink()
            src_deleted, src_bytes = src_deleted + 1, src_bytes + s["bytes"]
    ref_deleted = None
    if loc and delete_source and loc.get("path"):
        rp = Path(loc["path"])
        busy = [r[0] for r in store.db.execute(
            "SELECT DISTINCT f.dataset_id FROM dataset_file f JOIN dataset x ON x.id = f.dataset_id WHERE f.source_path LIKE ? "
            "AND f.evicted_at IS NULL AND x.removed_at IS NULL", (str(rp).rstrip("/") + "/%",))]
        busy += [r[0] for r in store.db.execute(
            "SELECT l.dataset_id FROM dataset_location l JOIN dataset x ON x.id = l.dataset_id WHERE l.dataset_id != ? AND "
            "(l.path = ? OR l.path LIKE ?) AND x.evicted_at IS NULL AND x.removed_at IS NULL", (d["id"], str(rp), str(rp).rstrip("/") + "/%"))]
        if busy:
            ref_deleted = f"kept: other datasets use files inside ({', '.join(f'dataset:{b}' for b in sorted(set(busy))[:5])})"
        elif rp.is_dir() and not rp.is_symlink():
            shutil.rmtree(rp)
            ref_deleted = str(rp)
        elif rp.is_file():
            rp.unlink()
            ref_deleted = str(rp)
    return {**plan, "evicted": True, "samples": len(samples), "files_deleted": deleted,
            **({"source_deleted": src_deleted, "source_bytes_deleted": src_bytes} if srcs else {}),
            **({"reference_deleted": ref_deleted} if loc else {})}


# ------------------------------------------------------------------ rehydrate
def _download(url: str, dst_dir: Path) -> Path:
    import urllib.request
    name = re.sub(r"[^\w.\-]+", "_", Path(url.split("?", 1)[0]).name) or "download"
    dst = dst_dir / name
    # generic client name: no personal details in requests to outside services; the same UA the fetch scripts use
    req = urllib.request.Request(url, headers={"User-Agent": DOWNLOAD_UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        head = r.read(512)
        if not url.lower().split("?", 1)[0].endswith((".html", ".htm")) and (
                "text/html" in ctype or head.lstrip()[:15].lower().startswith((b"<html", b"<!doctype html"))):
            # a WAF or error page served with status 200 (e.g. "Request Rejected") is no data file
            raise UserRuntimeError("dataset_storage.download_html", url=url)
        with open(dst, "wb") as f:
            f.write(head)
            shutil.copyfileobj(r, f, 1 << 22)
    return dst


def _unzip(p: Path, dst: Path) -> list[Path]:
    out = []
    with zipfile.ZipFile(p) as z:
        for m in z.infolist():
            if m.is_dir():
                continue
            target = (dst / m.filename).resolve()
            if not _inside(target, dst):              # zip slip
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as s, open(target, "wb") as f:
                shutil.copyfileobj(s, f, 1 << 22)
            out.append(target)
    return out


def recipe_command(recipe: dict) -> str | None:
    """The shell line a recipe would run (command, else script), or None when it only downloads URLs."""
    cmd = (recipe.get("command") or "").strip() or None
    script = (recipe.get("script") or "").strip() or None
    if not cmd and script:
        sp = Path(os.path.expanduser(script.split()[0]))
        if sp.is_file():
            cmd = (f"{sys.executable} {script}" if sp.suffix == ".py" else f"bash {script}") + ' "$FUNDUS_REHYDRATE_DIR"'
        elif not FILE_URL.search(script):
            cmd = script
    return cmd


def _approval_key(did: int) -> str:
    return f"recipe-approved:{did}"


def command_approved(store: Store, did: int, recipe: dict) -> bool:
    """Security review 6.12.2026: recipe commands and scripts can be edited over the portal and MCP, so they only run
    once approved in a terminal (`fundus datasets approve-recipe REF`) – the approval is the sha256 of the exact line."""
    cmd = recipe_command(recipe)
    if not cmd:
        return True
    r = store.db.execute("SELECT value FROM meta WHERE key = ?", (_approval_key(did),)).fetchone()
    return bool(r) and r[0] == hashlib.sha256(cmd.encode()).hexdigest()


def approve_command(store: Store, ref) -> dict:
    """Record the current recipe command of a dataset as approved (CLI only)."""
    d = _ds()._row(store, ref)
    cmd = recipe_command(recipe_of(store, d))
    if not cmd:
        return {"dataset": f"dataset:{d['id']}", "command": None, "approved": True, "note": "no command – downloads only"}
    store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_approval_key(d["id"]), hashlib.sha256(cmd.encode()).hexdigest()))
    store.db.commit()
    return {"dataset": f"dataset:{d['id']}", "command": cmd, "approved": True}


def default_fetch(recipe: dict, staging: Path, log=print) -> list[Path]:
    """Run the recipe into `staging`: the command (env FUNDUS_REHYDRATE_DIR = staging, cwd staging), else the script
    (a .py/.sh path or a shell line, same env), else the download URLs (direct file links among the source URLs).
    Zips are unpacked next to themselves. Returns every file in staging plus original source paths that exist again."""
    env = {**os.environ, "FUNDUS_REHYDRATE_DIR": str(staging)}
    cmd = recipe_command(recipe)
    if cmd and not recipe.get("_approved"):
        raise UserRuntimeError("dataset_storage.recipe_not_approved")
    if cmd:
        log(f"command: {cmd}")
        p = subprocess.run(["bash", "-lc", cmd], cwd=staging, env=env, timeout=REHYDRATE_TIMEOUT, capture_output=True, text=True)
        log((p.stdout or "")[-4000:])
        if p.returncode != 0:
            raise UserRuntimeError("dataset_storage.recipe_command_failed", returncode=p.returncode, stderr=(p.stderr or '')[-800:])
    else:
        urls = list(recipe.get("download_urls") or []) or [u for u in recipe.get("source_urls") or [] if FILE_URL.search(u)]
        if not urls:
            raise UserRuntimeError("dataset_storage.recipe_empty")
        for u in urls:
            log(f"download: {u}")
            _download(u, staging)
    for z in list(staging.rglob("*.zip")):
        try:
            _unzip(z, z.parent / z.stem)
        except zipfile.BadZipFile:
            pass
    found = [p for p in staging.rglob("*") if p.is_file()]
    for f in (recipe.get("expected") or {}).get("files") or []:
        sp = f.get("source_path")
        if sp and Path(sp).is_file() and not _inside(Path(sp), staging):
            found.append(Path(sp))
    return found


def _set_status(store: Store, did: int, status: dict) -> None:
    """meta 'rehydrate:<id>'; the log path of a background run is carried over."""
    prev = status_of(store, did) or {}
    if prev.get("log") and "log" not in status:
        status = {**status, "log": prev["log"]}
    try:
        store.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (f"rehydrate:{did}", json.dumps(status, ensure_ascii=False, default=str)))
        store.db.commit()
    except Exception:
        log.warning("could not save the rehydrate status", exc_info=True)


def status_of(store: Store, did: int) -> dict | None:
    r = store.db.execute("SELECT value FROM meta WHERE key = ?", (f"rehydrate:{did}",)).fetchone()
    return _json(r[0], {}) or None if r else None


def rehydrate(store: Store, ref, fetcher=None, actor: str = "cli", log=None) -> dict:
    """Obtain an evicted dataset again with its recipe and check the checksums. Identical originals → restored as the
    same version (Parquet copies rebuilt; a differing Parquet checksum is recorded, the data is the same). Otherwise the
    files become a NEW version and the deviation is reported – the evicted version is never overwritten."""
    ds = _ds()
    log = log or (lambda *_: None)
    d = ds._row(store, ref)
    if not d["evicted_at"] and not store.db.execute("SELECT 1 FROM dataset_file WHERE dataset_id = ? AND evicted_at IS NOT NULL "
                                                    "LIMIT 1", (d["id"],)).fetchone():
        raise UserError("dataset_storage.not_evicted", id=d['id'])
    rec = recipe_of(store, d)
    rec["_approved"] = command_approved(store, d["id"], rec)
    exp = (rec.get("expected") or {})
    expected = exp.get("files") or []
    started = _now()
    _set_status(store, d["id"], {"state": "running", "started": started, "pid": os.getpid()})
    staging = ds.files_dir(store) / "rehydrate" / f"{d['id']}-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        got = default_fetch(rec, staging, log) if fetcher is None else fetcher(rec, staging)
        got = [Path(p) for p in got if Path(p).is_file()]
        if not got and not exp.get("location"):
            raise UserRuntimeError("dataset_storage.recipe_no_files")
        if exp.get("location"):
            res = _rehydrate_reference(store, d, exp["location"], staging, got, actor)
        else:
            res = _rehydrate_stored(store, d, expected, got, actor, log)
        _set_status(store, d["id"], {"state": "done", "started": started, "finished": _now(), "result": res.get("result"),
                                     **({"deviation": res["deviation"]} if res.get("deviation") else {})})
        return res
    except Exception as e:
        _set_status(store, d["id"], {"state": "failed", "started": started, "finished": _now(), "error": f"{type(e).__name__}: {e}"[:800]})
        prev = store.actor
        store.actor = actor
        store.log("dataset", d["id"], "rehydrate", {"result": "failed", "error": str(e)[:500]})
        store.db.commit()
        store.actor = prev
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _rehydrate_stored(store: Store, d, expected: list, got: list[Path], actor: str, log) -> dict:
    ds = _ds()
    by_sha: dict[str, Path] = {}
    for p in got:
        by_sha.setdefault(ds._sha_file(p), p)
    want = [f for f in expected if f.get("file_id")]
    missing = [f for f in want if f["sha"] not in by_sha]
    if want and not missing:
        restored, pq_changed = 0, []
        now = _now()
        rows = {r["id"]: r for r in store.db.execute("SELECT * FROM dataset_file WHERE dataset_id = ? AND evicted_at IS NOT NULL", (d["id"],))}
        work = ds.files_dir(store) / "incoming" / f"rehyd-{d['id']}-{os.getpid()}-{datetime.now():%H%M%S%f}"
        work.mkdir(parents=True, exist_ok=True)
        updates = []
        try:
            for f in want:
                r = rows.get(f["file_id"])
                if r is None:
                    continue
                ds._store_file(store, by_sha[f["sha"]], f["sha"], f["ext"])
                restored += 1
                new_pq = None
                if r["role"] == "table" and r["parquet_sha"]:
                    stem = Path(r["name"]).stem
                    sub = work / str(r["id"])
                    sub.mkdir(exist_ok=True)
                    made = ds._to_parquet(store, ds.file_path(store, f["sha"], f["ext"]), f["ext"], sub, stem)
                    pick = next((pq for name, pq in made if name == (r["table_name"] or name)), made[0][1] if made else None)
                    if pick is None:
                        raise UserRuntimeError("dataset_storage.parquet_rebuild_failed", name=r['name'])
                    psha = ds._sha_file(pick)
                    ds._store_file(store, pick, psha, "parquet")
                    if psha != r["parquet_sha"]:
                        pq_changed.append({"file": r["name"], "table": r["table_name"], "old": r["parquet_sha"], "new": psha})
                        new_pq = psha
                updates.append((r["id"], new_pq))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        with store.batch(actor):
            for fid, new_pq in updates:
                if new_pq:
                    store.db.execute("UPDATE dataset_file SET parquet_sha = ?, evicted_at = NULL, verified_at = ?, verified_ok = 1 "
                                     "WHERE id = ?", (new_pq, now, fid))
                else:
                    store.db.execute("UPDATE dataset_file SET evicted_at = NULL, verified_at = ?, verified_ok = 1 WHERE id = ?", (now, fid))
            left = store.db.execute("SELECT 1 FROM dataset_file WHERE dataset_id = ? AND version = ? AND evicted_at IS NOT NULL LIMIT 1",
                                    (d["id"], d["current_version"])).fetchone()
            if not left:
                store.db.execute("UPDATE dataset SET evicted_at = NULL, updated_at = ? WHERE id = ?", (now, d["id"]))
            store.log("dataset", d["id"], "rehydrate", {"result": "identical", "files": restored,
                                                        **({"parquet_rebuilt_differs": pq_changed} if pq_changed else {})})
        return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "result": "identical", "version": d["current_version"],
                "files_restored": restored, **({"parquet_rebuilt_differs": pq_changed} if pq_changed else {})}
    # different: register what the recipe delivered as a new version, report the deviation
    known = {f["sha"] for f in want}
    new_files = [p for s, p in by_sha.items() if s not in known]
    use = [by_sha[f["sha"]] for f in want if f["sha"] in by_sha] + new_files
    use = [p for p in use if p.suffix.lower().lstrip(".") in ds.TABLE_EXT | ds.DOC_EXT and p.suffix.lower() != ".zip"]
    if not use:
        raise UserRuntimeError("dataset_storage.recipe_nothing_importable")
    dev = {"missing": [{"name": f["name"], "sha": f["sha"], "bytes": f.get("bytes")} for f in missing],
           "new_files": [p.name for p in new_files][:50], "matched": len(want) - len(missing)}
    res = ds.add(store, use, dataset=d["id"], actor=actor,
                 note=f"Wiederbeschafft mit dem Rezept am {_now()[:10]} – weicht von Version {d['current_version']} ab "
                      f"({len(missing)} Datei(en) mit anderer Prüfsumme oder fehlend)", retrieved_at=_now()[:10])
    prev = store.actor
    store.actor = actor
    store.log("dataset", d["id"], "rehydrate", {"result": "new_version", "version": res["version"], "deviation": dev})
    store.db.commit()
    store.actor = prev
    return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "result": "new_version", "version": res["version"],
            "previous_version": d["current_version"], "deviation": dev,
            "message": tr("dataset_storage.rehydrate_new_version", previous=d["current_version"], version=res["version"])}


def _rehydrate_reference(store: Store, d, loc: dict, staging: Path, got: list[Path], actor: str) -> dict:
    """A reference comes back to its path: compare file names and sizes with the recorded listing."""
    target = Path(loc["path"])
    if not target.exists():
        if staging.exists() and any(staging.iterdir()):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(staging, target)
    if not target.exists():
        raise UserRuntimeError("dataset_storage.recipe_target_missing", target=target)
    from fundus import dataset_catalog as cat
    s = cat.scan(target)
    want = {m["name"]: m["bytes"] for m in loc.get("manifest") or []}
    have = {m["name"]: m.get("bytes") for m in s["manifest"] if "bytes" in m}
    diff = {"missing": sorted(set(want) - set(have))[:50], "changed": sorted(n for n in set(want) & set(have) if want[n] != have[n])[:50],
            "new_files": sorted(set(have) - set(want))[:50]}
    same = not any(diff.values())
    now = _now()
    with store.batch(actor):
        store.db.execute("UPDATE dataset_location SET bytes = ?, files = ?, newest_mtime = ?, manifest = ?, status = ?, checked_at = ? "
                         "WHERE dataset_id = ?", (s["bytes"], s["files"], s["newest_mtime"], json.dumps(s["manifest"], ensure_ascii=False),
                                                  "ok" if same else "changed", now, d["id"]))
        store.db.execute("UPDATE dataset SET evicted_at = NULL, updated_at = ? WHERE id = ?", (now, d["id"]))
        store.log("dataset", d["id"], "rehydrate", {"result": "identical" if same else "changed", **({} if same else {"deviation": diff})})
    return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "result": "identical" if same else "changed", "path": str(target),
            **({} if same else {"deviation": diff, "message": tr("dataset_storage.rehydrate_folder_changed")})}


def start_rehydrate(store: Store, ref) -> dict:
    """Run rehydrate as a background CLI process (downloads and conversions can take hours). Status: meta
    'rehydrate:<id>' – shown by fundus_dataset(ref) as `rehydrate`."""
    ds = _ds()
    d = ds._row(store, ref)
    st = status_of(store, d["id"]) or {}
    fresh = st.get("started") and (datetime.now() - datetime.strptime(st["started"], "%Y-%m-%d %H:%M:%S")).total_seconds() < 60
    if st.get("state") == "running" and ((st.get("pid") and _alive(st["pid"])) or (not st.get("pid") and fresh)):
        return {"dataset": d["id"], "already_running": True, **st}
    if not d["evicted_at"]:
        raise UserError("dataset_storage.not_evicted", id=d['id'])
    logdir = ds.files_dir(store) / "rehydrate"
    logdir.mkdir(parents=True, exist_ok=True)
    logf = logdir / f"{d['id']}-{datetime.now():%Y%m%d-%H%M%S}.log"
    _set_status(store, d["id"], {"state": "running", "started": _now(), "log": str(logf)})
    with open(logf, "ab") as out:
        p = subprocess.Popen([sys.executable, "-m", "fundus.cli", "--db", str(store.path), "datasets", "rehydrate", f"dataset:{d['id']}"],
                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                             cwd=str(Path(__file__).resolve().parent.parent))
    return {"dataset": d["id"], "ref": f"dataset:{d['id']}", "started": True, "pid": p.pid, "log": str(logf),
            "note": tr("dataset_storage.rehydrate_started")}


def _alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


# ------------------------------------------------------------------ display helpers (datasets.get / _brief / lineage)
def detail(store: Store, d) -> dict:
    """Storage fields for datasets.get: origin, recipe, eviction, samples, rehydrate status."""
    o = origin_of(store, d)
    r = recipe_of(store, d)
    out = {"origin": o["origin"], "origin_source": o["source"], "origin_reason": o["reason"],
           "recipe": {k: v for k, v in r.items() if k != "expected"}, "recipe_ok": has_recipe(r)}
    if r.get("expected"):
        out["recipe"]["expected_checksums"] = len(r["expected"].get("files") or []) or (r["expected"].get("location") or {}).get("files")
    if d["evicted_at"]:
        out["evicted_at"] = d["evicted_at"]
    else:
        why = evict_check(store, d)
        out["evictable"] = not why
        if why:
            out["not_evictable"] = why
    st = status_of(store, d["id"])
    if st:
        out["rehydrate"] = st
    return out


def evicted_inputs(store: Store, ids) -> set[int]:
    ids = list(ids)
    if not ids:
        return set()
    return {r[0] for r in store.db.execute(f"SELECT id FROM dataset WHERE evicted_at IS NOT NULL AND id IN ({','.join('?' * len(ids))})", ids)}


# ------------------------------------------------------------------ reports (read-only)
def _gb(b) -> float:
    return round((b or 0) / 1024 ** 3, 2)


def candidates(store: Store, min_gb: float = 5) -> dict:
    """Datasets with ≥ min_gb stored (originals + Parquet copies on disk, all versions, plus referenced folders): origin,
    recipe, last real use (preview/query/hypothesis/path, not 'show'), source files still in Fundus-Data (duplicate
    storage) and why a dataset is not evictable. Read-only."""
    ds = _ds()
    root = data_root()
    q = store.db.execute
    locs = {r[0]: r[1] for r in q("SELECT dataset_id, coalesce(bytes, 0) FROM dataset_location")}
    tools = ",".join(f"'{t}'" for t in LAST_USE_TOOLS)
    last = dict(q(f"SELECT dataset_id, max(ts) FROM dataset_use WHERE tool IN ({tools}) GROUP BY dataset_id").fetchall())
    used_by = dict(q("SELECT i.input_id, count(*) FROM dataset_input i JOIN dataset d ON d.id = i.dataset_id AND i.version = "
                     "d.current_version WHERE d.removed_at IS NULL GROUP BY i.input_id").fetchall())
    slides = {int(k): n for k, n in q("SELECT target_id, count(*) FROM exhibit_link WHERE target_kind = 'dataset' GROUP BY target_id")
              if str(k).isdigit()}
    out = []
    for d in q("SELECT * FROM dataset WHERE removed_at IS NULL").fetchall():
        seen, stored, dup, dup_files = set(), 0, 0, 0
        for f in q("SELECT sha, ext, parquet_sha, source_path, evicted_at FROM dataset_file WHERE dataset_id = ?", (d["id"],)):
            for k in ((f["sha"], f["ext"]), (f["parquet_sha"], "parquet")):
                if k[0] and k not in seen and not f["evicted_at"]:
                    seen.add(k)
                    p = ds.file_path(store, *k)
                    try:
                        stored += p.stat().st_size
                    except OSError:
                        pass
            sp = f["source_path"]
            if sp and sp.startswith(str(root)):
                try:
                    dup += os.stat(sp).st_size
                    dup_files += 1
                except OSError:
                    pass
        ref_b = locs.get(d["id"], 0) if (d["holding"] or "stored") == "reference" and not d["evicted_at"] else 0
        total = stored + ref_b
        if total < min_gb * 1024 ** 3:
            continue
        o = origin_of(store, d)
        r = recipe_of(store, d)
        why = evict_check(store, d, all_versions=True, delete_source=(d["holding"] or "stored") == "reference")
        hyp = q("SELECT (SELECT count(*) FROM hypothesis_result WHERE inputs LIKE ?) + (SELECT count(*) FROM hypothesis_prereg "
                "WHERE data LIKE ?)", (f'%"dataset:{d["id"]}"%',) * 2).fetchone()[0]
        out.append({"ref": f"dataset:{d['id']}", "title": d["title"], "holding": "evicted" if d["evicted_at"] else d["holding"] or "stored",
                    "gb_total": _gb(total), "gb_stored": _gb(stored), "gb_reference": _gb(ref_b),
                    "origin": o["origin"], "origin_source": o["source"], "origin_reason": o["reason"],
                    "visibility": d["visibility"], "recipe": has_recipe(r),
                    "recipe_via": [k for k in ("download_urls", "source_urls", "command", "script") if r.get(k)],
                    "last_real_use": last.get(d["id"]), "used_by_n": used_by.get(d["id"], 0), "slides_n": slides.get(d["id"], 0),
                    "hypotheses_n": hyp, "versions": d["current_version"],
                    "source_in_fundus_data_gb": _gb(dup), "source_in_fundus_data_files": dup_files,
                    "evictable": not why, "why_not": why})
    out.sort(key=lambda x: -x["gb_total"])
    return {"min_gb": min_gb, "generated": _now(), "data_root": str(root), "datasets": len(out),
            "gb_total": round(sum(x["gb_total"] for x in out), 1),
            "gb_evictable": round(sum(x["gb_stored"] + x["gb_reference"] for x in out if x["evictable"]), 1),
            "gb_duplicate_in_fundus_data": round(sum(x["source_in_fundus_data_gb"] for x in out), 1), "items": out}


def _du(root: Path, depth: int = 2) -> dict[str, int]:
    """{path: bytes} for root and its folders down to `depth` (du -sb; apparent size is close enough for an audit)."""
    p = subprocess.run(["du", "-b", "--max-depth", str(depth), str(root)], capture_output=True, text=True)
    out = {}
    for line in p.stdout.splitlines():
        b, _, path = line.partition("\t")
        if b.isdigit():
            out[path] = int(b)
    return out


def audit_paths(store: Store, root: Path | None = None, depth: int = 2, sizes: dict[str, int] | None = None) -> dict:
    """Folders of Fundus-Data (two levels) with their size, classified by the registered datasets whose source paths or
    reference locations lie inside: raw-downloaded | derived | own | mixed | unregistered; folder names _analysen /
    derived → derived, _scripts → keep. Read-only (du)."""
    root = Path(root or data_root()).expanduser()
    if not root.is_dir():
        raise UserFileNotFoundError("dataset_storage.not_found_path", path=root)
    sizes = sizes if sizes is not None else _du(root, depth)
    q = store.db.execute
    regs: list[tuple[str, int, str, bool]] = []   # (path, dataset id, origin, stored in Fundus too)
    origins: dict[int, str] = {}
    rows = {d["id"]: d for d in q("SELECT * FROM dataset WHERE removed_at IS NULL")}
    for did, d in rows.items():
        origins[did] = origin_of(store, d)["origin"]
    for did, sp in q("SELECT DISTINCT dataset_id, source_path FROM dataset_file WHERE source_path LIKE ?", (str(root) + "/%",)):
        if did in rows:
            regs.append((sp, did, origins[did], not rows[did]["evicted_at"]))
    for did, lp in q("SELECT dataset_id, path FROM dataset_location WHERE path LIKE ? OR path = ?", (str(root) + "/%", str(root))):
        if did in rows:
            regs.append((lp, did, origins[did], False))
    items = []
    for path, b in sorted(sizes.items()):
        rel = os.path.relpath(path, root)
        if rel == ".":
            continue
        lvl = rel.count("/") + 1
        name = Path(path).name.lower()
        parts = [x.lower() for x in Path(rel).parts]
        inside = [(sp, did, o, st) for sp, did, o, st in regs if sp == path or sp.startswith(path.rstrip("/") + "/")
                  or path.startswith(sp.rstrip("/") + "/")]
        os_ = sorted({o for _, _, o, _ in inside})
        if any(x in DERIVED_PARTS for x in parts):
            cls = "derived"
        elif any(x in KEEP_PARTS for x in parts):
            cls = "keep"
        elif not inside:
            cls = "unregistered"
        elif len(os_) > 1:
            cls = "mixed"
        else:
            cls = {"downloaded": "raw-downloaded", "derived": "derived", "own": "own"}[os_[0]]
        ids = sorted({did for _, did, _, _ in inside})
        dup_ids = sorted({did for _, did, _, st in inside if st})
        items.append({"path": rel, "level": lvl, "gb": _gb(b), "bytes": b, "class": cls, "origins": os_, "datasets_n": len(ids),
                      "datasets": [f"dataset:{i}" for i in ids[:8]], "also_stored_in_fundus": [f"dataset:{i}" for i in dup_ids[:8]],
                      "keep": cls in ("derived", "keep", "own", "mixed", "unregistered")})
    top = sorted((x for x in items if x["level"] == 1), key=lambda x: -x["bytes"])
    by_class: dict[str, float] = {}
    for x in top:
        by_class[x["class"]] = round(by_class.get(x["class"], 0) + x["gb"], 2)
    return {"root": str(root), "generated": _now(), "gb_total": _gb(sizes.get(str(root), sum(x["bytes"] for x in top))),
            "gb_by_class_top_level": by_class, "folders": sorted(items, key=lambda x: (-x["bytes"]))}


def table(rows: list[dict], cols: list[tuple[str, str, int]]) -> str:
    """A small Markdown table: cols = [(key, header, max width)]."""
    def cell(v, w):
        s = ", ".join(map(str, v)) if isinstance(v, list) else ("ja" if v is True else "nein" if v is False else "" if v is None else str(v))
        s = s.replace("|", "/").replace("\n", " ")
        return s if len(s) <= w else s[: w - 1] + "…"
    head = "| " + " | ".join(h for _, h, _ in cols) + " |"
    sep = "|" + "|".join("---" for _ in cols) + "|"
    return "\n".join([head, sep] + ["| " + " | ".join(cell(r.get(k), w) for k, _, w in cols) + " |" for r in rows])


# ------------------------------------------------------------------ ingest: drop the staging source (datensparsam)
def drop_sources(store: Store, did: int, version: int, origin: str | None) -> dict:
    """After an import: delete the source files of a version – only for origin 'downloaded', only files whose stored
    original re-hashes to its sha and (tables) whose Parquet copy opens. Never files inside the dataset folder."""
    from fundus import dataset_catalog as cat
    ds = _ds()
    if origin != "downloaded":
        raise UserPermissionError("dataset_storage.drop_source_downloaded")
    gone, kept = [], []
    for f in store.db.execute("SELECT * FROM dataset_file WHERE dataset_id = ? AND version = ?", (did, version)):
        sp = Path(f["source_path"]) if f["source_path"] else None
        if not sp or not sp.is_file() or _inside(sp, ds.files_dir(store)):
            continue
        stored = ds.file_path(store, f["sha"], f["ext"])
        ok = stored.is_file() and ds._sha_file(stored) == f["sha"] and ds._sha_file(sp) == f["sha"]
        if ok and f["role"] == "table" and f["parquet_sha"]:
            ok = cat._parquet_ok(ds.file_path(store, f["parquet_sha"], "parquet"))
        if ok:
            sp.unlink()
            gone.append(str(sp))
        else:
            kept.append(str(sp))
    if gone:
        prev = store.actor
        store.actor = "cli"
        store.log("dataset", did, "drop_source", {"version": version, "deleted": len(gone), "kept": len(kept)})
        store.db.commit()
        store.actor = prev
    return {"deleted": gone, **({"kept": kept} if kept else {})}


# ------------------------------------------------------------------ duplicate storage: source copies → links
def link_sources(store: Store, apply: bool = False, ids: list[int] | None = None, root: Path | None = None) -> dict:
    """Source files in Fundus-Data that Fundus also stores itself (same sha) are duplicates (21 Nov 2026, Falk). Replace
    each by a symlink to the stored copy, so scripts that read the old path keep working and the space is freed once.
    Only origin 'downloaded', only regular files whose own sha AND the stored copy's sha equal the recorded sha; the
    stored copy is made read-only first, so a script writing to the old path fails instead of changing the archive.
    Default is a dry run (sizes only, no hashing); apply=True verifies and links."""
    ds = _ds()
    root = Path(root or data_root())
    q = "SELECT f.*, d.id AS did FROM dataset_file f JOIN dataset d ON d.id = f.dataset_id WHERE f.evicted_at IS NULL " \
        "AND f.source_path LIKE ? AND d.removed_at IS NULL"
    args: list = [str(root) + "/%"]
    if ids:
        q += f" AND d.id IN ({','.join('?' * len(ids))})"
        args += list(ids)
    origin_ok: dict[int, bool] = {}
    seen: set[str] = set()
    per: dict[int, dict] = {}
    errors: list[str] = []
    for f in store.db.execute(q, args).fetchall():
        sp = Path(f["source_path"])
        if str(sp) in seen or sp.is_symlink() or not sp.is_file():
            continue
        seen.add(str(sp))
        if f["did"] not in origin_ok:
            d = store.db.execute("SELECT * FROM dataset WHERE id = ?", (f["did"],)).fetchone()
            origin_ok[f["did"]] = origin_of(store, d)["origin"] == "downloaded"
        if not origin_ok[f["did"]]:
            continue
        stored = ds.file_path(store, f["sha"], f["ext"])
        size = sp.stat().st_size
        if not stored.is_file() or stored.stat().st_size != size or _inside(sp, ds.files_dir(store)):
            continue
        row = per.setdefault(f["did"], {"ref": f"dataset:{f['did']}", "files": 0, "bytes": 0, "linked": 0, "skipped": 0})
        row["files"] += 1
        row["bytes"] += size
        if not apply:
            continue
        tmp = sp.with_name(f".{sp.name}.fundus-link")
        try:
            if ds._sha_file(sp) != f["sha"] or ds._sha_file(stored) != f["sha"]:
                row["skipped"] += 1
                continue
            stored.chmod(0o444)
            if tmp.exists() or tmp.is_symlink():
                tmp.unlink()
            tmp.symlink_to(stored.resolve())
            os.replace(tmp, sp)                   # atomic: the path is never missing
            row["linked"] += 1
        except OSError as e:                      # e.g. a read-only folder: keep the file, report it
            row["skipped"] += 1
            errors.append(f"{sp}: {e.strerror or e}")
            if tmp.is_symlink():
                tmp.unlink(missing_ok=True)
    if apply:
        prev = store.actor
        store.actor = "cli"
        for did, row in per.items():
            if row["linked"]:
                store.log("dataset", did, "link_source", {"linked": row["linked"], "skipped": row["skipped"], "bytes": row["bytes"]})
        store.db.commit()
        store.actor = prev
    items = sorted(per.values(), key=lambda r: -r["bytes"])
    return {"apply": apply, "datasets": len(items), "files": sum(r["files"] for r in items),
            "gb": _gb(sum(r["bytes"] for r in items)), "linked": sum(r["linked"] for r in items),
            "skipped": sum(r["skipped"] for r in items), **({"errors": errors[:50], "errors_n": len(errors)} if errors else {}),
            "items": items}
