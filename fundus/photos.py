"""Media archive (photos and videos): selected field-research photos and videos (human-centred design work) for slides.

Photos are imported from folders (JPEG, PNG, TIFF, WebP, HEIC from iPhone/iPhoto, camera RAW), stored content-addressed
under data/photos/<sha[:2]>/<sha>.<ext> and get three derived JPEGs without any metadata (GPS never leaves the import):
thumb (480 px long edge, grid), view (1600 px, lightbox) and slide (2400 px, for exhibits). A JPEG/HEIC and a RAW of the
same shot (same folder and file stem) are one photo; the RAW is kept next to it.

Annotation: the local vision LLM (gemma4:26b in Ollama, never a cloud model – the photos show people)
describes each photo: captions (de/en), alt texts, a free interpretation and keywords in fixed dimensions (DIMS: setting,
activity, role, artefact, phase, method, mood) plus Fundus industry/region slugs and free keywords. LLM keywords are
proposals; Falk's own keywords and his confirmations/rejections always win and survive a re-annotation.

Rights: consent (yes/no/unknown), usage (internal/teaching/publication) and identifiable faces decide what a session may
use (`cleared`): purpose 'external' (client decks, publications) needs usage 'publication', 'teaching' needs teaching or
publication, 'internal' only excludes refused consent; teaching and external also need no identifiable faces or consent.

Videos (media 'video', ref 'video:<id>', same table and id space as photos; files and ffmpeg in fundus.videos): imported
from the same folders and from slide decks; a playable H.264 copy, a poster frame (thumb/view/slide JPEG) and a contact
sheet of four frames, which the local vision model annotates. Same picture rights as photos, plus the sound: audio
none | ambient (no understandable speech) | speech | unknown (treated as speech). A video may be played WITH sound for a
purpose only if its picture is cleared for it and its sound has no speech or consent is 'yes' (`sound_clearance`);
otherwise only without sound (the muted copy has no audio track at all). Live Photos (.mov next to a .heic/.jpg of the
same name) stay photos.

    import_paths(store, paths, survey=…, project=…)   import files/folders (dedupe by content, RAW pairs)
    annotate_pending(store, limit) · annotate_one(store, id)   LLM annotation; embed_pending(store) for semantic search
    search(store, text, dims=…, purpose=…)              lexical + semantic, filters, rights
    listing(store, …) · get(store, id) · update · set_tags · confirm · groups · record_use · remove
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import unicodedata
import urllib.request
from datetime import datetime
from pathlib import Path

import fundus.log
from fundus import config as _config, i18n, llm as _llmcfg
from fundus.i18n import UserError, UserLookupError, UserPermissionError, UserRuntimeError
from fundus.store import Store, slug as _slug

log = fundus.log.get(__name__)

PUBLIC_URL = _config.public_url()   # $FUNDUS_PUBLIC_URL, config file, the running server, else http://127.0.0.1:8010
LLM_TIMEOUT = 300
LLM_IMAGE_EDGE = 1024           # long edge of the JPEG sent to the LLM
MAX_FILE_BYTES = 300 * 1024 * 1024
DEFAULT_CREDIT = os.environ.get("FUNDUS_PHOTO_CREDIT", "Fundus")   # photo credit when a photo names none
# Falk, 28 Oct 2026: everything he uploads is cleared for public use – new photos and videos default to consent 'yes' and
# usage 'publication'; finer privacy and rights management comes step by step (the fields stay and can be changed).
DEFAULT_CONSENT, DEFAULT_USAGE = "yes", "publication"

IMAGE_EXT = {"jpg", "jpeg", "png", "tif", "tiff", "webp", "heic", "heif", "bmp", "gif"}
RAW_EXT = {"cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "dng", "raf", "orf", "rw2", "pef", "srw", "x3f", "erf",
           "3fr", "mef", "mos", "iiq", "rwl"}
SIZES = {"thumb": 480, "view": 1600, "slide": 2400}
FILE_RE = re.compile(r"([0-9a-f]{64})\.(thumb|view|slide|sheet)\.jpg|([0-9a-f]{64})\.orig\.([a-z0-9]{2,5})"
                     r"|([0-9a-f]{64})\.(video|mute)\.mp4")
CONSENT = ("yes", "no", "unknown")
USAGE = ("internal", "teaching", "publication")
FACES = ("yes", "no", "unknown")
PURPOSES = ("external", "teaching", "internal", "all")
AUDIO = ("none", "ambient", "speech", "unknown")
MEDIA = ("photo", "video")


class FileNotFoundUserError(i18n.CodedError, FileNotFoundError):
    """A FileNotFoundError with a stable code (0.3.8): the text comes from fundus/locales in the active language."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        FileNotFoundError.__init__(self, self.text())


# Controlled dimensions: slug -> value slugs (the LLM picks from these; anything else becomes a free keyword).
# Labels for people live in fundus/locales: photos.dim.<dim> and photos.dim.<dim>.<value> ('-' in a slug becomes
# '_' in the code) – see label() and dims().
DIMS: dict[str, dict] = {
    "setting": {"label": i18n.lazy("photos.dim.setting"), "values": (
        "hospital-ward", "clinic", "operating-room", "care-home", "home", "office", "factory-floor", "lab", "warehouse",
        "retail-store", "showroom", "hospitality", "public-space", "vehicle", "classroom", "workshop-room", "outdoor",
        "farm", "event")},
    "activity": {"label": i18n.lazy("photos.dim.activity"), "values": (
        "observation", "interview", "workshop", "co-creation", "prototyping", "user-test", "presentation",
        "routine-work", "workaround", "collaboration", "waiting", "handover", "documentation", "training", "purchase",
        "care", "maintenance", "sorting-clustering")},
    "role": {"label": i18n.lazy("photos.dim.role"), "values": (
        "patient", "relative", "nurse", "physician", "therapist", "worker", "technician", "engineer", "manager",
        "customer", "sales-staff", "student", "researcher", "designer", "facilitator", "citizen", "child", "senior")},
    "artefact": {"label": i18n.lazy("photos.dim.artefact"), "values": (
        "post-its", "whiteboard", "prototype", "paper-prototype", "persona", "journey-map", "sketch", "form", "screen",
        "smartphone", "machine", "tool", "medical-device", "product", "packaging", "signage", "workaround-object",
        "vehicle", "furniture", "lego-model")},
    "phase": {"label": i18n.lazy("photos.dim.phase"), "values": (
        "understand", "define", "ideate", "prototype", "test", "implement")},
    "method": {"label": i18n.lazy("photos.dim.method"), "values": (
        "contextual-inquiry", "shadowing", "interview", "co-creation", "design-workshop", "usability-test",
        "diary-study", "cultural-probe", "service-safari", "bodystorming", "role-play", "card-sorting", "brainstorming",
        "storyboard")},
    "mood": {"label": i18n.lazy("photos.dim.mood"), "values": (
        "focused", "improvised", "crowded", "calm", "stressful", "collaborative", "playful", "tired", "frustrated",
        "joyful", "formal", "informal", "clinical", "messy")},
}
OPEN_DIMS = ("industry", "region", "keyword")   # Fundus vocabulary (industry, region) and free keywords
ALL_DIMS = tuple(DIMS) + OPEN_DIMS


# ------------------------------------------------------------------ files
def files_dir(store: Store) -> Path:
    return Path(os.environ.get("FUNDUS_PHOTO_DIR") or (store.path.parent / "photos"))


def file_path(store: Store, sha: str, name: str) -> Path:
    """name: 'thumb.jpg' | 'view.jpg' | 'slide.jpg' | 'orig.<ext>'; videos also 'video.mp4' | 'mute.mp4' | 'sheet.jpg'."""
    return files_dir(store) / sha[:2] / f"{sha}.{name}"


def url(sha: str, size: str) -> str:
    return f"{PUBLIC_URL}/photos/{sha}.{size}.{'mp4' if size in ('video', 'mute') else 'jpg'}"


def ref_of(p) -> str:
    return f"{p['media'] if 'media' in p.keys() and p['media'] else 'photo'}:{p['id']}"


def _write(path: Path, data: bytes) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    tmp.replace(path)


def resolve_file(store: Store, name: str) -> tuple[Path, str, str]:
    """Requested file name -> (path, content type, download name or ''). Hash names only; the photo must exist."""
    m = FILE_RE.fullmatch(name or "")
    if not m:
        raise UserError("photos.bad_file_name")
    if m.group(1):
        sha, part = m.group(1), f"{m.group(2)}.jpg"
        row = store.db.execute("SELECT id, orig_name FROM photo WHERE sha = ?", (sha,)).fetchone()
        ctype, dl = "image/jpeg", ""
    elif m.group(5):
        sha, part = m.group(5), f"{m.group(6)}.mp4"
        row = store.db.execute("SELECT id, orig_name FROM photo WHERE sha = ? AND media = 'video'", (sha,)).fetchone()
        ctype, dl = "video/mp4", ""
    else:
        sha, ext = m.group(3), m.group(4)
        part = f"orig.{ext}"
        row = store.db.execute("SELECT id, orig_name FROM photo WHERE (sha = ? AND ext = ?) OR (raw_sha = ? AND raw_ext = ?)",
                               (sha, ext, sha, ext)).fetchone()
        ctype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif",
                 "tif": "image/tiff", "tiff": "image/tiff", "heic": "image/heic", "heif": "image/heif",
                 "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}.get(ext, "application/octet-stream")
        dl = f"{Path(row['orig_name']).stem if row and row['orig_name'] else sha[:12]}.{ext}" if row else ""
    if not row:
        raise UserLookupError("photos.not_found")
    p = file_path(store, sha, part)
    if part == "mute.mp4" and file_path(store, sha, "video.mp4").is_file():
        return p, ctype, dl                     # may not exist yet: ensure_mute() makes it
    if not p.is_file():
        raise UserLookupError("photos.not_found")
    return p, ctype, dl


def ensure_mute(store: Store, sha: str) -> Path:
    """The copy of a video without sound (made on first request; seconds – the video track is only copied)."""
    from fundus import videos
    return videos.mute(file_path(store, sha, "video.mp4"), file_path(store, sha, "mute.mp4"))


# ------------------------------------------------------------------ reading images
_heif_ready = False


def _open(path: Path, data: bytes):
    """PIL image (upright, RGB) and its EXIF (dict-like or None) from any supported file."""
    global _heif_ready
    from PIL import Image, ImageOps
    ext = path.suffix.lower().lstrip(".")
    if ext in RAW_EXT:
        import rawpy
        with rawpy.imread(io.BytesIO(data)) as raw:
            rgb = raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
        exif = None
        try:                                          # many RAW formats are TIFF-based: PIL reads the EXIF
            with Image.open(io.BytesIO(data)) as probe:
                exif = probe.getexif()
        except Exception:
            log.debug("no EXIF readable from the RAW file", exc_info=True)
        return Image.fromarray(rgb), exif
    if ext in ("heic", "heif") and not _heif_ready:
        import pillow_heif
        pillow_heif.register_heif_opener()
        _heif_ready = True
    im = Image.open(io.BytesIO(data))
    exif = im.getexif()
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB",):
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
    return im, exif


def _exif_info(exif) -> dict:
    out = {}
    if not exif:
        return out
    try:
        sub = exif.get_ifd(0x8769)
    except Exception:
        log.debug("EXIF sub-IFD unreadable", exc_info=True)
        sub = {}
    when = sub.get(36867) or sub.get(36868) or exif.get(306)
    if when:
        m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", str(when))
        if m and m.group(1) != "0000":
            out["taken_at"] = "{}-{}-{} {}:{}:{}".format(*m.groups())
    cam = " ".join(str(exif.get(t) or "").strip("\x00 ") for t in (271, 272)).strip()
    if cam:
        make = str(exif.get(271) or "").strip("\x00 ")
        model = str(exif.get(272) or "").strip("\x00 ")
        out["camera"] = model if make and model.lower().startswith(make.lower().split()[0]) else cam
    return out


def _resized(im, edge: int):
    from PIL import Image
    w, h = im.size
    if max(w, h) <= edge:
        return im
    f = edge / max(w, h)
    return im.resize((max(1, round(w * f)), max(1, round(h * f))), Image.LANCZOS)


def _jpeg(im, quality: int = 86) -> bytes:
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality, optimize=True, progressive=True)   # no exif= → no metadata, no GPS
    return b.getvalue()


def dhash(im) -> str:
    g = im.convert("L").resize((9, 8))
    px = list(g.tobytes())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return f"{bits:016x}"


def hamming(a: str | None, b: str | None) -> int:
    if not a or not b:
        return 64
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def orientation(w: int, h: int) -> str:
    r = w / h if h else 1
    return "square" if 0.95 <= r <= 1.05 else ("landscape" if r > 1 else "portrait")


# ------------------------------------------------------------------ groups and folders
# A survey is one field study / import (flat). Albums are the folders of the Mediathek (3 Dec 2026): they nest through
# parent_id, a photo can lie in several folders (no home folder), deleting a folder never deletes photos. Folders received
# over Fundus Cloud (received_from set) are writable copies (0.3.5): the recipient may add, edit and use them; the sender's
# packages still follow the share and never overwrite own placements (fundus.media_share).
GROUP_KINDS = ("survey", "album")


def group_id(store: Store, ref: str | int | None, kind: str = "survey", create: dict | None = None) -> int | None:
    """Group by id or slug or title – for folders also a path 'Institut/Mitarbeitende'; with create={title, project, period,
    place, description} it is created if missing (for a folder path: every missing folder along the path)."""
    if ref in (None, ""):
        return None
    if isinstance(ref, int) or str(ref).isdigit():
        row = store.db.execute("SELECT id FROM photo_group WHERE id = ?", (int(ref),)).fetchone()
        if not row:
            raise UserLookupError("photos.group_not_found", ref=ref)
        return row[0]
    if kind == "album" and "/" in str(ref).strip("/"):
        return folder_path_id(store, str(ref), create=create is not None)
    s = _slug(str(ref))
    # when creating, only a group of the same kind counts (a folder named like a survey is a new folder)
    row = store.db.execute("SELECT id FROM photo_group WHERE (slug = ? OR title = ?)" + (" AND kind = ?" if create is not None else
                           " AND ? IS NOT NULL") + " ORDER BY (kind = ?) DESC, (parent_id IS NULL) DESC, id LIMIT 1",
                           (s, str(ref), kind, kind)).fetchone()
    if row:
        return row[0]
    if create is None:
        raise UserLookupError("photos.group_not_found_quoted", ref=ref)
    return create_group(store, kind, str(ref), **create)["id"]


def folder_path_id(store: Store, path: str, create: bool = False) -> int:
    """Folder by path of titles ('Institut/Mitarbeitende'), created along the way with create=True."""
    parent = None
    for part in [x.strip() for x in str(path).split("/") if x.strip()]:
        row = store.db.execute("SELECT id FROM photo_group WHERE kind = 'album' AND title = ? AND "
                               + ("parent_id IS NULL" if parent is None else "parent_id = ?") + " ORDER BY id LIMIT 1",
                               (part,) if parent is None else (part, parent)).fetchone()
        if row:
            parent = row[0]
        elif create:
            parent = create_group(store, "album", part, parent_id=parent)["id"]
        else:
            raise UserLookupError("photos.folder_not_found", path=path, part=part)
    if parent is None:
        raise UserError("photos.empty_folder_path")
    return parent


def _group(store: Store, gid: int):
    row = store.db.execute("SELECT * FROM photo_group WHERE id = ?", (int(gid),)).fetchone()
    if not row:
        raise UserLookupError("photos.group_not_found", ref=gid)
    return row


def _writable(store: Store, gid: int):
    """The folder row – a received folder is writable (0.3.5): the recipient may add, edit and use it."""
    return _group(store, gid)


def _team_of(store: Store, gid: int):
    """Team id of a folder (fundus.team_media) or None; a database without team tables still works."""
    try:
        from fundus import team_media
        return team_media.team_of_folder(store, gid)
    except Exception:
        return None


def subtree_ids(store: Store, gid: int) -> list[int]:
    """The folder and all folders below it."""
    return [r[0] for r in store.db.execute(
        "WITH RECURSIVE t(id) AS (SELECT ? UNION SELECT g.id FROM photo_group g JOIN t ON g.parent_id = t.id) SELECT id FROM t",
        (int(gid),))]


def folder_path(store: Store, gid: int) -> list[dict]:
    """Breadcrumb from the top folder down to this one: [{id, title}]."""
    out, seen, cur = [], set(), int(gid)
    while cur and cur not in seen:
        seen.add(cur)
        r = store.db.execute("SELECT id, title, parent_id FROM photo_group WHERE id = ?", (cur,)).fetchone()
        if not r:
            break
        out.append({"id": r["id"], "title": r["title"]})
        cur = r["parent_id"]
    return out[::-1]


def create_group(store: Store, kind: str, title: str, project: str | None = None, period: str | None = None,
                 place: str | None = None, description: str | None = None, parent_id: int | None = None,
                 _received: dict | None = None) -> dict:
    """New survey or folder (kind 'album'); parent_id nests a folder below another one."""
    if kind not in GROUP_KINDS:
        raise UserError("photos.kind_survey_album")
    title = (title or "").strip()
    if not title:
        raise UserError("photos.group_title")
    if parent_id not in (None, ""):
        if kind != "album":
            raise UserError("photos.only_folders_nest")
        par = _group(store, int(parent_id)) if _received else _writable(store, int(parent_id))
        if par["kind"] != "album":
            raise UserError("photos.folder_in_folder_not_survey")
        parent_id = par["id"]
    else:
        parent_id = None
    base = _slug(title) or kind
    s, n = base, 2
    while store.db.execute("SELECT 1 FROM photo_group WHERE slug = ?", (s,)).fetchone():
        s, n = f"{base}-{n}", n + 1
    rc = _received or {}
    cur = store.db.execute("INSERT INTO photo_group(kind, slug, title, project, period, place, description, parent_id, share_gid, "
                           "received_from, received_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (kind, s, title, project, period, place, description, parent_id, rc.get("share_gid"),
                            rc.get("received_from"), rc.get("received_at")))
    if not _received:                       # received folders are created inside the receive transaction
        store.db.commit()
    return {"id": cur.lastrowid, "slug": s, "kind": kind, "title": title, "parent_id": parent_id}


def update_group(store: Store, gid: int, **changes) -> dict:
    """Rename or describe a group; parent_id moves a folder (None/'' = top level). Cycles are refused."""
    row = _writable(store, gid)
    allowed = {k: v for k, v in changes.items() if k in ("title", "project", "period", "place", "description", "kind", "parent_id")}
    if "kind" in allowed and allowed["kind"] not in GROUP_KINDS:
        raise UserError("photos.kind_short")
    if "title" in allowed and not (allowed["title"] or "").strip():
        raise UserError("photos.group_title")
    if "parent_id" in allowed:
        par = allowed["parent_id"]
        if par in (None, "", 0, "0"):
            allowed["parent_id"] = None
        else:
            if (allowed.get("kind") or row["kind"]) != "album":
                raise UserError("photos.only_folders_nest")
            p = _writable(store, int(par))
            if p["kind"] != "album":
                raise UserError("photos.folder_in_folder")
            if p["id"] in subtree_ids(store, row["id"]):
                raise UserError("photos.folder_into_itself")
            allowed["parent_id"] = p["id"]
    if allowed.get("kind") == "survey" and store.db.execute("SELECT 1 FROM photo_group WHERE parent_id = ?", (row["id"],)).fetchone():
        raise UserError("photos.folder_with_subfolders")
    if allowed:
        store.db.execute(f"UPDATE photo_group SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ?", (*allowed.values(), gid))
        store.db.commit()
    return groups(store, gid=gid)[0]


def delete_group(store: Store, gid: int) -> dict:
    """Removes the group – a folder together with its subfolders –, never the photos. A received folder: the recipient
    leaves the share (later packages are still picked up but no longer filed)."""
    row = _group(store, gid)
    ids = subtree_ids(store, row["id"])
    with store.db:
        store.db.execute(f"UPDATE media_received_share SET state = 'left', group_id = NULL WHERE group_id IN ({','.join('?' * len(ids))})", ids)
        n = store.db.execute(f"DELETE FROM photo_group WHERE id IN ({','.join('?' * len(ids))})", ids).rowcount
    return {"deleted": n, "folders": ids}


def add_to_group(store: Store, gid: int, ids: list[int]) -> dict:
    _writable(store, gid)
    store.db.executemany("INSERT OR IGNORE INTO photo_group_item(group_id, photo_id) VALUES (?, ?)", [(gid, int(i)) for i in ids])
    store.db.commit()
    return {"group": gid, "added": len(ids)}


def move_to_group(store: Store, src: int, dst: int, ids: list[int]) -> dict:
    """Move photos from one folder to another (add to dst, take out of src)."""
    add_to_group(store, dst, ids)
    remove_from_group(store, src, ids)
    return {"from": src, "to": dst, "moved": len(ids)}


def remove_from_group(store: Store, gid: int, ids: list[int]) -> dict:
    _writable(store, gid)
    store.db.executemany("DELETE FROM photo_group_item WHERE group_id = ? AND photo_id = ?", [(gid, int(i)) for i in ids])
    store.db.commit()
    return {"group": gid, "removed": len(ids)}


def groups(store: Store, gid: int | None = None) -> list[dict]:
    """Surveys and folders with counts: n (directly inside), n_total (with subfolders), removed (received folders: entries
    the sender removed), shared (active Fundus Cloud shares of this folder), received_from, team (the team this folder is
    bound to, 0.3.5). Read-only is gone: received folders are writable copies (0.3.5)."""
    q = ("SELECT g.*, (SELECT COUNT(*) FROM photo_group_item i JOIN photo p ON p.id = i.photo_id "
         "WHERE i.group_id = g.id AND p.removed_at IS NULL AND i.removed_by_sender_at IS NULL) AS n, "
         "(SELECT COUNT(*) FROM photo_group_item i WHERE i.group_id = g.id AND i.removed_by_sender_at IS NOT NULL) AS n_removed, "
         "(SELECT p.sha FROM photo_group_item i JOIN photo p ON p.id = i.photo_id WHERE i.group_id = g.id AND p.removed_at IS NULL "
         "AND i.removed_by_sender_at IS NULL ORDER BY p.taken_at LIMIT 1) AS cover FROM photo_group g")
    rows = store.db.execute(q + (" WHERE g.id = ?" if gid else " ORDER BY g.kind DESC, g.title COLLATE NOCASE"),
                            (gid,) if gid else ()).fetchall()
    if gid and not rows:
        raise UserLookupError("photos.group_not_found", ref=gid)
    shares: dict[int, list] = {}
    for r in store.db.execute("SELECT id, group_id, recipients, purpose, last_sent_at, last_error FROM media_share WHERE state = 'active'"):
        shares.setdefault(r["group_id"], []).append({"id": r["id"], "recipients": json.loads(r["recipients"] or "[]"),
                                                    "purpose": r["purpose"], "last_sent_at": r["last_sent_at"],
                                                    "last_error": r["last_error"]})
    # totals with subfolders: distinct photos in the subtree
    totals: dict[int, int] = {}
    if any(r["kind"] == "album" for r in rows):
        for r in store.db.execute(
                "WITH RECURSIVE t(root, id) AS (SELECT id, id FROM photo_group WHERE kind = 'album' "
                "UNION ALL SELECT t.root, g.id FROM photo_group g JOIN t ON g.parent_id = t.id) "
                "SELECT t.root, COUNT(DISTINCT i.photo_id) FROM t JOIN photo_group_item i ON i.group_id = t.id "
                "JOIN photo p ON p.id = i.photo_id WHERE p.removed_at IS NULL AND i.removed_by_sender_at IS NULL GROUP BY t.root"):
            totals[r[0]] = r[1]
    return [{**{k: r[k] for k in ("id", "kind", "slug", "title", "project", "period", "place", "description", "n", "parent_id",
                                   "received_from", "received_at")},
             "n_total": totals.get(r["id"], r["n"]), "n_removed": r["n_removed"], "readonly": False,
             "shared": shares.get(r["id"], []),
             "team": _team_of(store, r["id"]),
             "cover_url": url(r["cover"], "thumb") if r["cover"] else None} for r in rows]


def folder_tree(store: Store) -> list[dict]:
    """Folders as a tree: [{id, title, n, n_total, readonly, shared, team, children: […]}] (top level sorted by title)."""
    flat = [g for g in groups(store) if g["kind"] == "album"]
    by = {g["id"]: {**g, "children": []} for g in flat}
    roots = []
    for g in by.values():
        (by[g["parent_id"]]["children"] if g["parent_id"] in by else roots).append(g)
    return roots


# ------------------------------------------------------------------ import
CONTAINER_EXT = {"pptx", "potx", "docx", "key", "pdf"}   # documents whose embedded pictures are imported
MIN_EMBEDDED_EDGE = 400        # embedded pictures smaller than this (icons, logos, bullets) are skipped


def _expand(doc: Path, work: Path) -> list[tuple[Path, str]]:
    """Pictures embedded in a slide deck or document (PowerPoint/Word/Keynote media folder, PDF images), extracted into
    work/; returns (file, 'deck.pptx#media/image3.jpeg'). Small pictures (icons, logos) are left out."""
    import subprocess
    import zipfile
    from PIL import Image
    out = []
    work.mkdir(parents=True, exist_ok=True)
    if doc.suffix.lower() == ".pdf":
        subprocess.run(["pdfimages", "-all", str(doc), str(work / "img")], check=True, capture_output=True, timeout=600)
        cands = sorted(work.glob("img-*"))
        label = lambda f: f"{doc}#{f.name}"
    else:
        with zipfile.ZipFile(doc) as z:
            from fundus.videos import VIDEO_EXT
            names = [n for n in z.namelist() if re.search(r"(^|/)(media|Data)/[^/]+$", n)
                     and n.rsplit(".", 1)[-1].lower() in IMAGE_EXT | VIDEO_EXT]
            cands = []
            for i, n in enumerate(names):
                f = work / f"{i:04d}-{Path(n).name}"
                f.write_bytes(z.read(n))
                cands.append(f)
            mapping = dict(zip(cands, names))
        label = lambda f: f"{doc}#{mapping[f]}"
    for f in cands:
        if f.suffix.lower().lstrip(".") not in IMAGE_EXT:      # videos from the deck: always (probed at import)
            out.append((f, label(f)))
            continue
        try:
            with Image.open(f) as im:
                if max(im.size) < MIN_EMBEDDED_EDGE:
                    continue
        except Exception:
            log.debug("embedded image unreadable, skipped: %s", f.name, exc_info=True)
            if f.suffix.lower().lstrip(".") not in ("heic", "heif"):
                continue
        if f.suffix.lower().lstrip(".") in IMAGE_EXT:
            out.append((f, label(f)))
    return out


def _collect(store: Store, paths: list[str | Path], recursive: bool = True) -> list[tuple[Path, str]]:
    """(file, source label) for all image files under paths; slide decks/documents contribute their embedded pictures."""
    files = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            it = p.rglob("*") if recursive else p.glob("*")
            files += sorted(f for f in it if f.is_file() and not f.name.startswith("."))
        elif p.is_file():
            files.append(p)
        else:
            raise FileNotFoundUserError("photos.path_not_found", path=p)
    from fundus.videos import VIDEO_EXT
    out = []
    for f in files:
        ext = f.suffix.lower().lstrip(".")
        if ext in IMAGE_EXT | RAW_EXT | VIDEO_EXT:
            out.append((f, str(f)))
        elif ext in CONTAINER_EXT:
            work = files_dir(store) / "incoming" / hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:16]
            out += _expand(f, work)
    return out


def import_paths(store: Store, paths: list[str | Path], survey: str | None = None, project: str | None = None,
                 period: str | None = None, place: str | None = None, consent: str = DEFAULT_CONSENT, usage: str = DEFAULT_USAGE,
                 credit: str | None = None, album: str | None = None, recursive: bool = True,
                 title: str | None = None, note: str | None = None, progress=None) -> dict:
    """Import image files and folders. Identical files are skipped (content hash); a JPEG/HEIC and a RAW with the same
    stem in one folder become one photo. survey: field study the photos come from (created if new, with project, period,
    place). consent/usage: defaults for all new photos (change per photo later). Slide decks and documents (.pptx, .docx,
    .key, .pdf) contribute their embedded pictures (not icons/logos below 400 px; the LLM hides graphics that are not
    photos). title/note: for all new photos (e.g. where they come from). Returns counts and the new ids."""
    if consent not in CONSENT or usage not in USAGE:
        raise UserError("photos.consent_usage", consent=CONSENT, usage=USAGE)
    from fundus.videos import VIDEO_EXT
    files = _collect(store, paths, recursive)
    shots: dict[tuple[str, str], dict] = {}
    for f, src in files:
        key = (str(f.parent), f.stem.lower())
        ext = f.suffix.lower().lstrip(".")
        kind = "raw" if ext in RAW_EXT else "video" if ext in VIDEO_EXT else "img"
        shots.setdefault(key, {}).setdefault(kind, f)
        shots[key].setdefault("src", src)
    gid = group_id(store, survey, "survey", create={"project": project, "period": period, "place": place}) if survey else None
    aid = group_id(store, album, "album", create={"project": project}) if album else None
    if aid:
        _writable(store, aid)
    res = {"files": len(files), "imported": 0, "duplicates": 0, "failed": [], "ids": [], "survey": gid}
    for n, shot in enumerate(shots.values(), 1):
        main = shot.get("img") or shot.get("raw") or shot.get("video")   # a .mov next to a photo = Live Photo: the photo
        raw = shot.get("raw") if shot.get("img") else None
        try:
            if main is shot.get("video"):
                pid, new = _import_video(store, main, project=project, place=place, consent=consent, usage=usage,
                                         credit=credit, source=shot["src"], title=title, note=note)
            else:
                pid, new = _import_one(store, main, raw, project=project, place=place, consent=consent, usage=usage,
                                       credit=credit, source=shot["src"],
                                       title=title, note=note)
        except Exception as e:      # one broken file must not stop an import of hundreds
            res["failed"].append({"file": str(main), "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        for g in (gid, aid):
            if g:
                store.db.execute("INSERT OR IGNORE INTO photo_group_item(group_id, photo_id) VALUES (?, ?)", (g, pid))
        store.db.commit()
        res["imported" if new else "duplicates"] += 1
        res["ids"].append(pid)
        if progress:
            progress(n, len(shots), main)
    return res


def _import_one(store: Store, main: Path, raw: Path | None, **meta) -> tuple[int, bool]:
    if main.stat().st_size > MAX_FILE_BYTES:
        raise UserError("photos.file_too_large", mb=MAX_FILE_BYTES // 2**20)
    data = main.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    row = store.db.execute("SELECT id FROM photo WHERE sha = ? OR raw_sha = ?", (sha, sha)).fetchone()
    if row:
        if row[0] and store.db.execute("SELECT removed_at FROM photo WHERE id = ?", (row[0],)).fetchone()[0]:
            store.db.execute("UPDATE photo SET removed_at = NULL WHERE id = ?", (row[0],))   # imported again: back
        return row[0], False
    ext = main.suffix.lower().lstrip(".")
    ext = "jpg" if ext == "jpeg" else ext
    im, exif = _open(main, data)
    info = _exif_info(exif)
    raw_sha = raw_ext = None
    if raw is not None:
        rdata = raw.read_bytes()
        raw_sha, raw_ext = hashlib.sha256(rdata).hexdigest(), raw.suffix.lower().lstrip(".")
        _write(file_path(store, raw_sha, f"orig.{raw_ext}"), rdata)
        if not info.get("taken_at"):
            try:
                info = {**_exif_info(_open(raw, rdata)[1]), **info}
            except Exception:
                log.debug("RAW EXIF retry failed, keeping the main EXIF", exc_info=True)
    _write(file_path(store, sha, f"orig.{ext}"), data)
    for size, edge in SIZES.items():
        _write(file_path(store, sha, f"{size}.jpg"), _jpeg(_resized(im, edge), 82 if size == "thumb" else 86))
    w, h = im.size
    taken = info.get("taken_at") or datetime.fromtimestamp(main.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    cur = store.db.execute(
        "INSERT INTO photo(sha, ext, raw_sha, raw_ext, orig_name, source_path, width, height, orientation, taken_at, camera,"
        " place, dhash, consent, usage, credit, title, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sha, ext, raw_sha, raw_ext, main.name, meta.get("source") or str(main), w, h, orientation(w, h), taken, info.get("camera"),
         meta.get("place"), dhash(im), meta["consent"], meta["usage"], meta.get("credit"), meta.get("title"), meta.get("note")))
    return cur.lastrowid, True


def _import_video(store: Store, main: Path, **meta) -> tuple[int, bool]:
    """One video: original, playable copy, poster JPEGs and contact sheet; probe data into the row."""
    from fundus import videos
    if not videos.available():
        raise UserRuntimeError("photos.no_ffmpeg")
    if main.stat().st_size > videos.MAX_VIDEO_BYTES:
        raise UserError("photos.video_too_large", gb=videos.MAX_VIDEO_BYTES // 2**30)
    sha = videos.sha_file(main)
    row = store.db.execute("SELECT id, removed_at FROM photo WHERE sha = ?", (sha,)).fetchone()
    if row:
        if row["removed_at"]:
            store.db.execute("UPDATE photo SET removed_at = NULL WHERE id = ?", (row["id"],))
        return row["id"], False
    info = videos.probe(main)
    ext = main.suffix.lower().lstrip(".")
    orig = file_path(store, sha, f"orig.{ext}")
    if not orig.exists():
        orig.parent.mkdir(parents=True, exist_ok=True)
        tmp = orig.with_name(orig.name + f".tmp{os.getpid()}")
        shutil.copyfile(main, tmp)
        os.chmod(tmp, 0o644)
        tmp.replace(orig)
    video = videos.transcode(orig, file_path(store, sha, "video.mp4"), sound=True)
    im = videos.frame(video, videos.poster_time(info["duration"]))
    for size, edge in SIZES.items():
        _write(file_path(store, sha, f"{size}.jpg"), _jpeg(_resized(im, edge), 82 if size == "thumb" else 86))
    _write(file_path(store, sha, "sheet.jpg"), _jpeg(videos.contact_sheet(video, info["duration"]), 85))
    w, h = info["width"] or im.width, info["height"] or im.height
    taken = _iso_local(info.get("created")) or datetime.fromtimestamp(main.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    cur = store.db.execute(
        "INSERT INTO photo(sha, ext, orig_name, source_path, width, height, orientation, taken_at, camera, place, dhash,"
        " consent, usage, credit, title, note, media, duration, fps, audio) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'video',?,?,?)",
        (sha, ext, main.name, meta.get("source") or str(main), w, h, orientation(w, h), taken, info.get("camera"),
         meta.get("place"), dhash(im), meta["consent"], meta["usage"], meta.get("credit"), meta.get("title"), meta.get("note"),
         info["duration"], info["fps"], "unknown" if info["has_audio"] else "none"))
    return cur.lastrowid, True


def _iso_local(v: str | None) -> str | None:
    """'2025-05-14T10:20:00.000000Z' / '2025-05-14T12:20:00+0200' -> local 'YYYY-MM-DD HH:MM:SS'."""
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00").replace(" ", "T"))
        return (d.astimezone() if d.tzinfo else d).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", v)
        return f"{m.group(1)} {m.group(2)}" if m else None


# ------------------------------------------------------------------ annotation (local vision LLM)
class OllamaVision:
    """The configured vision model (llm_model_vision) with one image, JSON answer: Ollama /api/chat (respects an optional
    FUNDUS_MAX_MODELS limit, fundus.embed) or an OpenAI-compatible /v1/chat/completions with an image part."""

    def __init__(self, model: str | None = None, url: str | None = None):
        s = _llmcfg.settings()
        self.model = model or s["model_vision"]
        self.url = (url or s["url"]).rstrip("/")
        self.api = s["api"]

    def check_capacity(self) -> None:
        from fundus import embed
        _llmcfg.require()
        if embed.MAX_LOADED_MODELS <= 0 or self.api != "ollama":
            return
        loaded = embed.OllamaEmbedder(url=self.url).loaded_models()
        if not embed.capacity_ok(loaded, self.model):
            raise embed.EmbedUnavailable(f"ollama busy: {', '.join(loaded)} loaded; not loading {self.model} (FUNDUS_MAX_MODELS={embed.MAX_LOADED_MODELS})")

    def describe(self, prompt: str, jpeg: bytes) -> dict:
        from fundus.entities import LLM_KEEP_ALIVE, LLM_NUM_CTX
        s = _llmcfg.require()
        if self.api == "openai":
            msgs = [{"role": "user", "content": [{"type": "text", "text": prompt}, _llmcfg.openai_image_part(jpeg)]}]
            return _llmcfg.openai_chat_json(self.model, msgs, None, 2048, LLM_TIMEOUT, {**s, "url": self.url})
        body ={"model": self.model, "format": "json", "stream": False, "think": False, "keep_alive": LLM_KEEP_ALIVE,
                "options": {"temperature": 0, "num_ctx": LLM_NUM_CTX, "num_predict": 2048},   # same context as the warm
                # gemma4 (no second copy); the cap ends a looping answer (a description is ~600 tokens)
                "messages": [{"role": "user", "content": prompt, "images": [base64.b64encode(jpeg).decode()]}]}
        req = urllib.request.Request(self.url + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as r:
            data = json.loads(r.read())
        return json.loads(data["message"]["content"])


_llm_override = None


def set_llm(llm) -> None:
    """Tests: replace the vision LLM (object with describe(prompt, jpeg) -> dict); None restores Ollama."""
    global _llm_override
    _llm_override = llm


def _llm():
    return _llm_override if _llm_override is not None else OllamaVision()


def _vocab_lines(store: Store) -> str:
    lines = [f"{d}: {', '.join(spec['values'])}" for d, spec in DIMS.items()]
    for facet in ("industry", "region"):
        vals = sorted(v for f, v in store.vocab_values() if f == facet)
        if facet == "region":
            vals = [v for v in vals if len(v) > 2 or v in ("ch", "de", "at", "us", "uk", "cn", "jp", "in", "fr", "it")]
        lines.append(f"{facet}: {', '.join(vals)}")
    return "\n".join(lines)


PROMPT = """You annotate a photo for a research photo archive of human-centred design field work (observations, interviews,
workshops, prototypes, work places in hospitals, factories, shops, homes). The archive is searched when slides need photos.
Describe only what is visible; never guess names or identities of people. Roles are what people visibly do.

Context given by the photographer (trust it over your guesses):
{context}

Answer with one JSON object:
{{"caption_en": "2-3 factual sentences", "caption_de": "the same in German",
 "alt_en": "alt text, max 120 characters", "alt_de": "Alternativtext, höchstens 120 Zeichen",
 "interpretation": "3-5 sentences in English: what the scene says about the people, their work and needs, tensions, workarounds and design opportunities - a researcher's reading, marked as interpretation",
 "setting": [], "activity": [], "role": [], "artefact": [], "phase": [], "method": [], "mood": [], "industry": [], "region": [],
 "keywords": ["5-12 short English keywords not covered above"],
 "people_count": 0, "faces_identifiable": false, "text_visible": ["readable text in the image"],
 "copy_space": "none|left|right|top|bottom (calm area for slide text)", "quality": "good|ok|poor",
 "kind": "photo|illustration|diagram|screenshot|logo|other (photo = a real camera photograph)"}}
For the list fields use ONLY these values (zero to three per field, most fitting first; empty if nothing fits; region only if clearly recognisable):
{vocab}"""

VIDEO_NOTE = """THIS IS A VIDEO, not a single photo: the image is a contact sheet of four frames of one video ({duration} long), in
time order left to right, top to bottom. Describe the video as a whole – the scene and what happens over time – never the
grid itself. Captions start with "Video:". people_count = the most people visible in one frame; faces_identifiable = true
if any frame shows an identifiable face; kind = "photo" for real camera footage, "screenshot" for a screen recording,
"illustration" for an animation.

"""


def _context(store: Store, p) -> str:
    parts = []
    for g in store.db.execute("SELECT g.kind, g.title, g.project, g.period, g.place, g.description FROM photo_group g "
                              "JOIN photo_group_item i ON i.group_id = g.id WHERE i.photo_id = ?", (p["id"],)):
        parts.append(f"{'Field study' if g['kind'] == 'survey' else 'Album'}: {g['title']}"
                     + "".join(f"; {k}: {g[k]}" for k in ("project", "period", "place", "description") if g[k]))
    for k, lab in (("title", "Title"), ("note", "Photographer's note"), ("place", "Place"), ("taken_at", "Taken")):
        if p[k]:
            parts.append(f"{lab}: {p[k]}")
    own = [f"{t['dim']}={t['value']}" for t in store.db.execute(
        "SELECT dim, value FROM photo_tag WHERE photo_id = ? AND source = 'own' AND state = 'confirmed'", (p["id"],))]
    if own:
        parts.append("Keywords set by the photographer: " + ", ".join(own))
    return "\n".join(parts) or "(none)"


def annotate_one(store: Store, pid: int, llm=None) -> dict:
    """Annotate one photo with the vision LLM. The LLM call runs without holding anything; writing is one short step."""
    p = store.db.execute("SELECT * FROM photo WHERE id = ?", (pid,)).fetchone()
    if not p:
        raise UserLookupError("photos.photo_not_found", ref=pid)
    from PIL import Image
    is_video = p["media"] == "video"
    with Image.open(file_path(store, p["sha"], "sheet.jpg" if is_video else "view.jpg")) as im:
        jpeg = _jpeg(_resized(im.convert("RGB"), LLM_IMAGE_EDGE), 85)
    prompt = PROMPT.format(context=_context(store, p), vocab=_vocab_lines(store))
    if is_video:
        from fundus.videos import duration_label
        prompt = VIDEO_NOTE.format(duration=duration_label(p["duration"]) or "?") + prompt
    llm = llm or _llm()
    try:
        ans = llm.describe(prompt, jpeg)
        if not isinstance(ans, dict):
            raise UserError("photos.answer_not_object")
    except Exception as e:
        store.db.execute("UPDATE photo SET status = CASE WHEN status = 'new' THEN 'failed' ELSE status END, error = ?,"
                         " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (f"{type(e).__name__}: {e}"[:300], pid))
        store.db.commit()
        raise
    return apply_annotation(store, pid, ans, getattr(llm, "model", "llm"))


def _clean(v, n: int = 600) -> str | None:
    if not isinstance(v, str):
        return None
    v = " ".join(v.split())
    return v[:n] or None


def _norm_value(v: str) -> str:
    return _slug(str(v))[:60]


def apply_annotation(store: Store, pid: int, ans: dict, model: str) -> dict:
    known = store.vocab_values()
    tags: list[tuple[str, str]] = []
    for d, spec in DIMS.items():
        for v in (ans.get(d) or [])[:3] if isinstance(ans.get(d), list) else []:
            s = _norm_value(v)
            tags.append((d, s) if s in spec["values"] else ("keyword", s))
    for facet in ("industry", "region"):
        for v in (ans.get(facet) or [])[:3] if isinstance(ans.get(facet), list) else []:
            s = _norm_value(v)
            if (facet, s) in known:
                tags.append((facet, s))
    for v in (ans.get("keywords") or [])[:15] if isinstance(ans.get("keywords"), list) else []:
        s = _norm_value(v)
        if s:
            tags.append(("keyword", s))
    tags = list(dict.fromkeys(t for t in tags if t[1]))
    p = store.db.execute("SELECT faces, annotation FROM photo WHERE id = ?", (pid,)).fetchone()
    prev = json.loads(p["annotation"] or "{}")
    faces = p["faces"]
    if prev.get("faces_by") != "own" and isinstance(ans.get("faces_identifiable"), bool):
        faces = "yes" if ans["faces_identifiable"] else "no"
    people = ans.get("people_count") if isinstance(ans.get("people_count"), int) and ans["people_count"] >= 0 else None
    extra = {"model": model, "at": datetime.now().isoformat(timespec="seconds"), "faces_by": prev.get("faces_by", "llm"),
             "text_visible": [t for t in (ans.get("text_visible") or []) if isinstance(t, str)][:10]
             if isinstance(ans.get("text_visible"), list) else [],
             "copy_space": ans.get("copy_space") if ans.get("copy_space") in ("none", "left", "right", "top", "bottom") else None,
             "quality": ans.get("quality") if ans.get("quality") in ("good", "ok", "poor") else None,
             "kind": ans.get("kind") if ans.get("kind") in ("photo", "illustration", "diagram", "screenshot", "logo", "other") else None}
    src = store.db.execute("SELECT source_path FROM photo WHERE id = ?", (pid,)).fetchone()[0] or ""
    # pictures taken out of slide decks are often charts, logos or screenshots: those are hidden, not archived as photos
    not_photo = "#" in src and extra["kind"] not in (None, "photo")
    with store.db:
        store.db.execute("DELETE FROM photo_tag WHERE photo_id = ? AND source = 'llm' AND state = 'proposed'", (pid,))
        store.db.executemany("INSERT OR IGNORE INTO photo_tag(photo_id, dim, value, source, state) VALUES (?, ?, ?, 'llm', 'proposed')",
                             [(pid, d, v) for d, v in tags])
        store.db.execute(
            "UPDATE photo SET caption_de = ?, caption_en = ?, alt_de = ?, alt_en = ?, interpretation = ?, people_count = ?,"
            " faces = ?, annotation = ?, annotated_at = CURRENT_TIMESTAMP, error = NULL,"
            " status = CASE WHEN status = 'confirmed' THEN 'confirmed' ELSE 'annotated' END, updated_at = CURRENT_TIMESTAMP"
            " WHERE id = ?",
            (_clean(ans.get("caption_de")), _clean(ans.get("caption_en")), _clean(ans.get("alt_de"), 160),
             _clean(ans.get("alt_en"), 160), _clean(ans.get("interpretation"), 1500), people, faces, json.dumps(extra), pid))
        if not_photo:
            store.db.execute("UPDATE photo SET removed_at = CURRENT_TIMESTAMP, error = ? WHERE id = ?",
                             (f"kein Foto ({extra['kind']}) – aus einem Foliensatz, ausgeblendet", pid))
    store.db.execute("DELETE FROM photo_vec WHERE photo_id = ?", (pid,))
    store.db.commit()
    return {"id": pid, "tags": len(tags), "faces": faces, "people_count": people, "hidden": not_photo}


def pending(store: Store, retry_failed: bool = False) -> list[int]:
    states = ("new", "failed") if retry_failed else ("new",)
    return [r[0] for r in store.db.execute(
        f"SELECT id FROM photo WHERE removed_at IS NULL AND status IN ({','.join('?' * len(states))}) ORDER BY id", states)]


def annotate_pending(store: Store, limit: int | None = None, retry_failed: bool = False, llm=None, progress=None) -> dict:
    llm = llm or _llm()
    if hasattr(llm, "check_capacity"):
        llm.check_capacity()
    ids = pending(store, retry_failed)[:limit] if limit else pending(store, retry_failed)
    done, failed = 0, []
    for n, pid in enumerate(ids, 1):
        try:
            annotate_one(store, pid, llm)
            done += 1
        except Exception as e:
            failed.append({"id": pid, "error": f"{type(e).__name__}: {e}"[:200]})
        if progress:
            progress(n, len(ids), pid)
    emb = embed_pending(store)
    return {"annotated": done, "failed": failed, "left": len(pending(store)), "embedded": emb}


# ------------------------------------------------------------------ texts and semantic search
def _tag_rows(store: Store, ids: list[int]) -> dict[int, list]:
    out: dict[int, list] = {i: [] for i in ids}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        for r in store.db.execute(f"SELECT photo_id, dim, value, source, state FROM photo_tag WHERE photo_id IN "
                                  f"({','.join('?' * len(chunk))}) ORDER BY dim, source DESC, value", chunk):
            out[r["photo_id"]].append(r)
    return out


def label(dim: str, value: str, lang: str | None = None) -> str:
    """Label of a keyword: controlled values from fundus/locales in `lang` (default: the request's language, German outside
    a request); other values as written, hyphens as spaces."""
    spec = DIMS.get(dim)
    if spec and value in spec["values"]:
        return i18n.tr(f"photos.dim.{dim}.{value.replace('-', '_')}", lang)
    return value.replace("-", " ")


def photo_text(store: Store, p, tags: list) -> str:
    """Text for search and embedding: title, note, captions, interpretation, keywords (both languages), groups."""
    # both languages on purpose: the search and embedding text must not depend on the language of a request
    words = [label(t["dim"], t["value"], "en") + " / " + label(t["dim"], t["value"], "de")
             for t in tags if t["state"] != "rejected"]
    grp = [r[0] for r in store.db.execute("SELECT g.title FROM photo_group g JOIN photo_group_item i ON i.group_id = g.id "
                                          "WHERE i.photo_id = ?", (p["id"],))]
    return "\n".join(x for x in ("Video" if p["media"] == "video" else None, p["title"], p["note"], p["caption_en"],
                                 p["caption_de"], p["interpretation"], "; ".join(words), "; ".join(grp), p["place"]) if x)


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", t)


def embed_pending(store: Store, embedder=None) -> int:
    """Embed descriptions of annotated photos without a current vector (needs the Ollama embedding model; skipped if busy)."""
    import numpy as np
    from fundus import embed
    space = embed.active_space(store) or embed.default_space()
    try:
        emb = embedder or embed.embedder_for(space)
        if hasattr(emb, "check_capacity"):
            emb.check_capacity()
    except Exception:
        log.debug("no embedding space available, nothing embedded", exc_info=True)
        return 0
    rows = store.db.execute("SELECT p.* FROM photo p LEFT JOIN photo_vec v ON v.photo_id = p.id "
                            "WHERE p.removed_at IS NULL AND p.status IN ('annotated','confirmed') AND v.photo_id IS NULL").fetchall()
    if not rows:
        return 0
    tags = _tag_rows(store, [r["id"] for r in rows])
    texts = [photo_text(store, r, tags[r["id"]])[:2000] for r in rows]
    n = 0
    embed_err = None
    for i in range(0, len(rows), 16):
        try:
            vecs = emb.embed_documents(texts[i:i + 16])
        except Exception as e:      # the loop may hold thousands of photos: collect the first error, log once after it
            embed_err = e
            break
        for r, t, v in zip(rows[i:i + 16], texts[i:i + 16], vecs):
            store.db.execute("INSERT OR REPLACE INTO photo_vec(photo_id, model, dim, text_hash, vec) VALUES (?,?,?,?,?)",
                             (r["id"], space.model, len(v), hashlib.sha1(t.encode()).hexdigest(), np.asarray(v, np.float32).tobytes()))
            n += 1
        store.db.commit()
    if embed_err is not None:
        log.warning("photo embedding stopped after %d of %d, first: %s", n, len(rows), embed_err, exc_info=True)
    return n


def _semantic(store: Store, text: str, embedder=None) -> dict[int, float]:
    import numpy as np
    from fundus import embed
    space = embed.active_space(store) or embed.default_space()
    rows = store.db.execute("SELECT photo_id, vec FROM photo_vec WHERE model = ?", (space.model,)).fetchall()
    if not rows or not text.strip():
        return {}
    try:
        q = np.asarray((embedder or embed.embedder_for(space)).embed_query(text), np.float32)
    except Exception:
        log.debug("semantic photo query failed, results stay unranked", exc_info=True)
        return {}
    m = np.stack([np.frombuffer(r["vec"], np.float32) for r in rows])
    if m.shape[1] != q.shape[0]:
        return {}
    sims = m @ q / (np.linalg.norm(m, axis=1) * (np.linalg.norm(q) or 1) + 1e-9)
    return {r["photo_id"]: float(s) for r, s in zip(rows, sims)}


# ------------------------------------------------------------------ rights
def cleared_sql(purpose: str) -> str:
    """SQL condition on photo p: may a session use the photo for this purpose?"""
    if purpose not in PURPOSES:
        raise UserError("photos.purpose", purposes=PURPOSES)
    if purpose == "all":
        return "1"
    people_ok = "(p.consent = 'yes' OR p.faces = 'no')"
    if purpose == "internal":
        return "p.consent != 'no'"
    if purpose == "teaching":
        return f"p.consent != 'no' AND p.usage IN ('teaching','publication') AND {people_ok}"
    return f"p.consent != 'no' AND p.usage = 'publication' AND {people_ok}"


def sound_clearance(p) -> str:
    """Widest purpose a video may be played WITH its sound for: speech (or unknown sound) of people needs consent 'yes',
    otherwise the sound is internal only. Photos and silent videos: as clearance()."""
    c = clearance(p)
    if (p["media"] if "media" in p.keys() else "photo") != "video" or p["audio"] in ("none", "ambient") or p["consent"] == "yes":
        return c
    return "internal" if c != "none" else "none"


def clearance(p) -> str:
    """Widest purpose a photo (or a video's picture) is cleared for: external | teaching | internal | none."""
    if p["consent"] == "no":
        return "none"
    people_ok = p["consent"] == "yes" or p["faces"] == "no"
    if p["usage"] == "publication" and people_ok:
        return "external"
    if p["usage"] in ("teaching", "publication") and people_ok:
        return "teaching"
    return "internal"


# ------------------------------------------------------------------ listing, search, detail
def _caption(p) -> str | None:
    """The caption in the language of the request (portal), then the fallback chain; German outside a request."""
    for lang in dict.fromkeys((i18n.current_lang(), *i18n.FALLBACK)):
        v = p[f"caption_{lang}"] if f"caption_{lang}" in p.keys() else None
        if v:
            return v
    return None


def _summary(store: Store, p, tags: list, detail: bool = False) -> dict:
    out = {"id": p["id"], "ref": ref_of(p), "title": p["title"], "caption": _caption(p),
           "caption_en": p["caption_en"], "alt_en": p["alt_en"], "taken_at": p["taken_at"], "width": p["width"],
           "height": p["height"], "orientation": p["orientation"], "people_count": p["people_count"], "faces": p["faces"],
           "consent": p["consent"], "usage": p["usage"], "cleared_for": clearance(p), "status": p["status"],
           "thumb_url": url(p["sha"], "thumb"), "view_url": url(p["sha"], "view"), "slide_url": url(p["sha"], "slide"),
           "media": p["media"] or "photo", "received_from": p["received_from"],
           "tags": [{"dim": t["dim"], "value": t["value"], "label": label(t["dim"], t["value"]), "source": t["source"],
                     "state": t["state"]} for t in tags if detail or t["state"] != "rejected"]}
    if p["media"] == "video":
        out.update({"duration": p["duration"], "audio": p["audio"], "sound_cleared_for": sound_clearance(p),
                    "video_url": url(p["sha"], "video")})
        if p["audio"] != "none":
            out["mute_url"] = url(p["sha"], "mute")
    if detail:
        ann = json.loads(p["annotation"] or "{}")
        out.update({"note": p["note"], "place": p["place"], "camera": p["camera"], "orig_name": p["orig_name"],
                    "source_path": p["source_path"], "caption_de": p["caption_de"], "alt_de": p["alt_de"],
                    "interpretation": p["interpretation"], "credit": p["credit"] or DEFAULT_CREDIT, "sharing": p["sharing"],
                    "received_at": p["received_at"],
                    "annotation": ann, "annotated_at": p["annotated_at"], "error": p["error"], "imported_at": p["imported_at"],
                    "slide_path": str(file_path(store, p["sha"], "slide.jpg")),
                    **({"video_path": str(file_path(store, p["sha"], "video.mp4")), "fps": p["fps"],
                        "sheet_url": url(p["sha"], "sheet")} if p["media"] == "video" else {}),
                    "original_url": f"{PUBLIC_URL}/photos/{p['sha']}.orig.{p['ext']}",
                    "raw_url": f"{PUBLIC_URL}/photos/{p['raw_sha']}.orig.{p['raw_ext']}" if p["raw_sha"] else None,
                    "groups": [{**dict(r), "readonly": False, "removed_by_sender": bool(r["removed_by_sender_at"]),
                                "team": _team_of(store, r["id"]),
                                "path": " / ".join(x["title"] for x in folder_path(store, r["id"]))} for r in store.db.execute(
                        "SELECT g.id, g.kind, g.slug, g.title, g.received_from, i.removed_by_sender_at FROM photo_group g "
                        "JOIN photo_group_item i ON i.group_id = g.id WHERE i.photo_id = ? ORDER BY g.kind DESC, g.title", (p["id"],))],
                    "uses": [dict(r) for r in store.db.execute(
                        "SELECT u.exhibit_id, u.ref, u.project, u.used_at, e.title FROM photo_use u LEFT JOIN exhibit e "
                        "ON e.id = u.exhibit_id WHERE u.photo_id = ? ORDER BY u.used_at DESC", (p["id"],))],
                    "similar": [{"id": r["id"], "thumb_url": url(r["sha"], "thumb")} for r in similar(store, p)]})
    return out


def similar(store: Store, p, max_dist: int = 6, limit: int = 8) -> list:
    """Near-duplicates (bursts, re-exports) by difference hash."""
    rows = store.db.execute("SELECT id, sha, dhash FROM photo WHERE id != ? AND removed_at IS NULL AND dhash IS NOT NULL",
                            (p["id"],)).fetchall()
    near = sorted((hamming(p["dhash"], r["dhash"]), r["id"], r) for r in rows)
    return [r for d, _, r in near if d <= max_dist][:limit]


def _filter_sql(dims: dict | None, group: int | None, status: str | None, purpose: str, orientation_: str | None,
                people: str | None, faces: str | None, min_width: int | None, removed: bool = False,
                media: str | None = None) -> tuple[str, list]:
    where, args = ["p.removed_at IS NOT NULL" if removed else "p.removed_at IS NULL", cleared_sql(purpose)], []
    if media in MEDIA:
        where.append("p.media = ?")
        args.append(media)
    elif media not in (None, "", "all"):
        raise UserError("photos.media")
    for d, vals in (dims or {}).items():
        vals = [vals] if isinstance(vals, str) else list(vals or [])
        if not vals:
            continue
        if d not in ALL_DIMS:
            raise UserError("photos.unknown_dim", dim=d, dims=', '.join(ALL_DIMS))
        where.append(f"EXISTS (SELECT 1 FROM photo_tag t WHERE t.photo_id = p.id AND t.dim = ? AND t.state != 'rejected' "
                     f"AND t.value IN ({','.join('?' * len(vals))}))")
        args += [d, *[_norm_value(v) for v in vals]]
    if group:
        ids = group if isinstance(group, (list, tuple)) else [group]
        where.append("EXISTS (SELECT 1 FROM photo_group_item i WHERE i.photo_id = p.id AND i.removed_by_sender_at IS NULL "
                     f"AND i.group_id IN ({','.join('?' * len(ids))}))")
        args += list(ids)
    if status == "unconfirmed":
        where.append("p.status IN ('new','annotated','failed')")
    elif status:
        where.append("p.status = ?")
        args.append(status)
    if orientation_:
        where.append("p.orientation = ?")
        args.append(orientation_)
    if people == "none":
        where.append("COALESCE(p.people_count, 0) = 0 AND p.faces != 'yes'")
    elif people == "some":
        where.append("(p.people_count > 0 OR p.faces = 'yes')")
    if faces in FACES:
        where.append("p.faces = ?")
        args.append(faces)
    if min_width:
        where.append("MAX(p.width, p.height) >= ?")
        args.append(int(min_width))
    return " AND ".join(where), args


def search(store: Store, text: str = "", dims: dict | None = None, purpose: str = "external", group: str | int | None = None,
           status: str | None = None, orientation: str | None = None, people: str | None = None, faces: str | None = None,
           min_width: int | None = None, limit: int = 24, offset: int = 0, sort: str | None = None,
           semantic: bool = True, embedder=None, removed: bool = False, media: str | None = None,
           subfolders: bool = True) -> dict:
    """Find photos. text: own words (German or English) – matched against captions, interpretation, keywords, notes and
    groups, plus meaning (embedding) when available. dims: {dimension: [values]} (all dimensions must match, any value
    within one). group: survey or folder (id, slug, title or folder path 'A/B'); a folder includes its subfolders
    unless subfolders=False. media: photo | video | all (default all). purpose: external | teaching | internal | all – only photos cleared for it. Returns total, photos,
    facet counts, and how many more would match with a lower clearance (`hidden_by_rights`)."""
    gid = group_id(store, group, "album") if group not in (None, "") else None
    if gid and subfolders:
        gid = subtree_ids(store, gid)
    where, args = _filter_sql(dims, gid, status, purpose, orientation, people, faces, min_width, removed, media)
    rows = store.db.execute(f"SELECT p.* FROM photo p WHERE {where}", args).fetchall()
    ids = [r["id"] for r in rows]
    tags = _tag_rows(store, ids)
    text = (text or "").strip()
    scores: dict[int, float] = {}
    if text:
        toks = [t for t in _fold(text).split() if len(t) > 1]
        lex = {}
        for r in rows:
            body = " " + _fold(photo_text(store, r, tags[r["id"]])) + " "
            hit = sum(1 for t in toks if f" {t}" in body)
            if hit:
                lex[r["id"]] = hit / len(toks) + (0.5 if f" {_fold(text).strip()} " in body else 0)
        sem = _semantic(store, text, embedder) if semantic else {}
        ranked_l = sorted(lex, key=lambda i: -lex[i])
        ranked_s = sorted((i for i in sem if i in tags), key=lambda i: -sem[i])
        for rank, i in enumerate(ranked_l):
            scores[i] = scores.get(i, 0) + 1 / (60 + rank)
        cut = 0.45 if lex else 0.35          # semantic-only hits need some similarity
        for rank, i in enumerate(ranked_s):
            if sem[i] >= cut or i in lex:
                scores[i] = scores.get(i, 0) + 1 / (60 + rank)
        rows = [r for r in rows if r["id"] in scores]
        rows.sort(key=lambda r: -scores[r["id"]])
    else:
        key = {"taken": lambda r: r["taken_at"] or "", "imported": lambda r: r["imported_at"] or ""}.get(sort or "taken")
        rows.sort(key=key, reverse=(sort == "imported"))
    facets: dict[str, dict[str, int]] = {}
    for r in rows:
        for t in tags[r["id"]]:
            if t["state"] != "rejected":
                facets.setdefault(t["dim"], {}).setdefault(t["value"], 0)
                facets[t["dim"]][t["value"]] += 1
    hidden = 0
    if purpose != "all":
        w2, a2 = _filter_sql(dims, gid, status, "all", orientation, people, faces, min_width, removed, media)
        total_all = store.db.execute(f"SELECT COUNT(*) FROM photo p WHERE {w2}", a2).fetchone()[0]
        hidden = max(0, total_all - len(ids)) if not text else None
    page = rows[offset:offset + limit]
    return {"total": len(rows), "photos": [_summary(store, r, tags[r["id"]]) for r in page],
            "facets": {d: dict(sorted(v.items(), key=lambda kv: -kv[1])) for d, v in facets.items()},
            "purpose": purpose, "hidden_by_rights": hidden}


def _row(store: Store, ref) -> "sqlite3.Row":
    s = str(ref)
    m = re.fullmatch(r"(?:photo:|video:)?(\d+)", s.strip())
    row = store.db.execute("SELECT * FROM photo WHERE id = ?", (int(m.group(1)),)).fetchone() if m else \
        store.db.execute("SELECT * FROM photo WHERE sha = ?", (s,)).fetchone()
    if not row:
        raise UserLookupError("photos.photo_not_found", ref=ref)
    return row


def get(store: Store, ref) -> dict:
    p = _row(store, ref)
    return _summary(store, p, _tag_rows(store, [p["id"]])[p["id"]], detail=True)


EDITABLE = {"title", "note", "place", "taken_at", "credit", "consent", "usage", "faces", "sharing", "audio"}
# How restrictive a rights value is (higher = narrower). Rights of photos received over Fundus Cloud may only be narrowed.
RESTRICT = {"consent": {"yes": 0, "unknown": 1, "no": 2}, "usage": {"publication": 0, "teaching": 1, "internal": 2},
            "faces": {"no": 0, "unknown": 1, "yes": 2}, "audio": {"none": 0, "ambient": 1, "unknown": 2, "speech": 2}}


def narrower(field: str, a: str | None, b: str | None) -> str | None:
    """The more restrictive of two rights values (None counts as absent)."""
    if a is None or b is None:
        return a if b is None else b
    r = RESTRICT[field]
    return a if r.get(a, 0) >= r.get(b, 0) else b


def update(store: Store, ref, changes: dict, _sender: bool = False) -> dict:
    """Edit own fields and rights. Photos received over Fundus Cloud: rights only narrower, credit stays."""
    p = _row(store, ref)
    ch = {k: (v.strip() if isinstance(v, str) else v) or None for k, v in changes.items() if k in EDITABLE}
    bad = set(changes) - EDITABLE
    if bad:
        raise UserError("photos.not_editable", fields=sorted(bad), editable=sorted(EDITABLE))
    if "audio" in ch and p["media"] != "video":
        raise UserError("photos.audio_video_only")
    for k, allowed in (("consent", CONSENT), ("usage", USAGE), ("faces", FACES), ("sharing", ("private", "team")), ("audio", AUDIO)):
        if k in ch:
            if ch[k] not in allowed:
                raise UserError("photos.field_values", field=k, allowed=allowed)
    if p["received_from"] and not _sender:
        wider = [k for k in RESTRICT if k in ch and ch[k] != p[k] and narrower(k, ch[k], p[k]) == p[k]]
        if wider:
            raise UserPermissionError("photos.rights_narrow_only", sender=p['received_from'], fields=', '.join(wider))
        if "credit" in ch and ch["credit"] != p["credit"]:
            raise UserPermissionError("photos.credit_fixed")
    if not ch:
        return get(store, p["id"])
    with store.db:
        store.db.execute(f"UPDATE photo SET {', '.join(f'{k} = ?' for k in ch)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (*ch.values(), p["id"]))
        if "faces" in ch:
            ann = json.loads(p["annotation"] or "{}")
            ann["faces_by"] = "own"
            store.db.execute("UPDATE photo SET annotation = ? WHERE id = ?", (json.dumps(ann), p["id"]))
        if ch.keys() & {"title", "note", "place"}:
            store.db.execute("DELETE FROM photo_vec WHERE photo_id = ?", (p["id"],))
    return get(store, p["id"])


def _tag_pairs(items) -> list[tuple[str, str]]:
    out = []
    for it in items or []:
        if isinstance(it, dict):
            d, v = it.get("dim"), it.get("value")
        elif isinstance(it, (list, tuple)) and len(it) == 2:
            d, v = it
        elif isinstance(it, str) and ":" in it:
            d, v = it.split(":", 1)
        else:
            raise UserError("photos.tag_format", tag=it)
        d, v = str(d).strip(), _norm_value(v)
        if d not in ALL_DIMS:
            raise UserError("photos.unknown_dim", dim=d, dims=', '.join(ALL_DIMS))
        if v:
            out.append((d, v))
    return out


def set_tags(store: Store, ids, add=None, confirm=None, reject=None, remove=None) -> dict:
    """Own keywords: add (own, confirmed; replaces a proposal), confirm/reject LLM proposals, remove own keywords.
    ids: one photo or a list (bulk). Industry/region values must be Fundus vocabulary; other open values are free."""
    ids = [_row(store, i)["id"] for i in (ids if isinstance(ids, (list, tuple)) else [ids])]
    known = store.vocab_values()
    add_p = _tag_pairs(add)
    for d, v in add_p:
        if d in ("industry", "region") and (d, v) not in known:
            raise UserError("photos.not_in_vocab", dim=d, value=v)
    with store.db:
        for pid in ids:
            for d, v in add_p:
                store.db.execute("INSERT INTO photo_tag(photo_id, dim, value, source, state) VALUES (?, ?, ?, 'own', 'confirmed') "
                                 "ON CONFLICT(photo_id, dim, value) DO UPDATE SET source = 'own', state = 'confirmed'", (pid, d, v))
            for d, v in _tag_pairs(confirm):
                store.db.execute("UPDATE photo_tag SET state = 'confirmed' WHERE photo_id = ? AND dim = ? AND value = ?", (pid, d, v))
            for d, v in _tag_pairs(reject):
                store.db.execute("UPDATE photo_tag SET state = 'rejected' WHERE photo_id = ? AND dim = ? AND value = ? AND source = 'llm'",
                                 (pid, d, v))
                store.db.execute("DELETE FROM photo_tag WHERE photo_id = ? AND dim = ? AND value = ? AND source = 'own'", (pid, d, v))
            for d, v in _tag_pairs(remove):
                store.db.execute("DELETE FROM photo_tag WHERE photo_id = ? AND dim = ? AND value = ? AND source = 'own'", (pid, d, v))
            store.db.execute("DELETE FROM photo_vec WHERE photo_id = ?", (pid,))
            store.db.execute("UPDATE photo SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (pid,))
    return get(store, ids[0]) if len(ids) == 1 else {"updated": len(ids)}


def confirm(store: Store, ids) -> dict:
    """Falk has looked at the photo: open proposals become confirmed, status 'confirmed'."""
    ids = [_row(store, i)["id"] for i in (ids if isinstance(ids, (list, tuple)) else [ids])]
    with store.db:
        for pid in ids:
            store.db.execute("UPDATE photo_tag SET state = 'confirmed' WHERE photo_id = ? AND state = 'proposed'", (pid,))
            store.db.execute("UPDATE photo SET status = 'confirmed', updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status != 'new'", (pid,))
    return {"confirmed": len(ids)}


def reannotate(store: Store, ids) -> dict:
    """Queue photos for a new annotation (own keywords, confirmations and rejections stay)."""
    ids = [_row(store, i)["id"] for i in (ids if isinstance(ids, (list, tuple)) else [ids])]
    with store.db:
        store.db.executemany("UPDATE photo SET status = 'new', error = NULL WHERE id = ?", [(i,) for i in ids])
    return {"queued": len(ids)}


def remove(store: Store, ids, restore: bool = False) -> dict:
    """Hide photos (files stay until `purge`); restore=True brings them back."""
    ids = [_row(store, i)["id"] for i in (ids if isinstance(ids, (list, tuple)) else [ids])]
    with store.db:
        store.db.executemany(f"UPDATE photo SET removed_at = {'NULL' if restore else 'CURRENT_TIMESTAMP'} WHERE id = ?",
                             [(i,) for i in ids])
    return {"restored" if restore else "removed": len(ids)}


def record_use(store: Store, ref, exhibit: str | int | None = None, project: str | None = None) -> dict:
    """Note that a slide uses the photo (exhibit id or 'project/set/slug'; unknown refs are kept as text)."""
    p = _row(store, ref)
    eid = None
    if exhibit not in (None, ""):
        try:
            from fundus import exhibits as ex
            eid = ex.get(store, str(exhibit), include_internal=True, script=False)["id"]
        except Exception:
            log.debug("unknown exhibit reference kept as text", exc_info=True)
            eid = None
    store.db.execute("INSERT INTO photo_use(photo_id, exhibit_id, ref, project) VALUES (?, ?, ?, ?)",
                     (p["id"], eid, str(exhibit) if exhibit not in (None, "") else None, project))
    store.db.commit()
    return {"photo": p["id"], "ref": ref_of(p), "exhibit": eid,
            "credit": f"{'Video' if p['media'] == 'video' else 'Photo'}: {p['credit'] or DEFAULT_CREDIT}"}


def dims(store: Store) -> dict:
    """Vocabulary for the portal and sessions: controlled dimensions with labels, Fundus industry/region, counts."""
    counts: dict[tuple[str, str], int] = {}
    for r in store.db.execute("SELECT t.dim, t.value, COUNT(*) FROM photo_tag t JOIN photo p ON p.id = t.photo_id "
                              "WHERE t.state != 'rejected' AND p.removed_at IS NULL GROUP BY t.dim, t.value"):
        counts[(r[0], r[1])] = r[2]
    out = {d: {"label": str(spec["label"]), "values": [{"value": v, "label": label(d, v), "en": label(d, v, "en"),
                                                       "n": counts.get((d, v), 0)} for v in spec["values"]]}
           for d, spec in DIMS.items()}
    vlabels = {(r["facet"], r["value"]): r["label"] for r in store.db.execute(
        "SELECT facet, value, label FROM vocab WHERE facet IN ('industry','region')")}
    for d, lab in (("industry", i18n.tr("photos.dim.industry")), ("region", i18n.tr("photos.dim.region"))):
        vals = sorted({v for (f, v) in vlabels if f == d})
        out[d] = {"label": lab, "open": True, "values": [{"value": v, "label": vlabels[(d, v)] or v, "n": counts.get((d, v), 0)}
                                                          for v in vals if counts.get((d, v)) or d == "industry"]}
    out["keyword"] = {"label": i18n.tr("photos.dim.keyword"), "open": True, "values": sorted(
        [{"value": v, "label": v.replace("-", " "), "n": n} for (d, v), n in counts.items() if d == "keyword"],
        key=lambda x: (-x["n"], x["value"]))}
    return out


def stats(store: Store) -> dict:
    r = store.db.execute(
        "SELECT COUNT(*) n, SUM(status='new') new, SUM(status='annotated') annotated, SUM(status='confirmed') confirmed,"
        " SUM(status='failed') failed, SUM(faces='yes') faces, SUM(consent='yes') consent, SUM(media='video') videos"
        " FROM photo WHERE removed_at IS NULL"
    ).fetchone()
    cl = {"external": 0, "teaching": 0, "internal": 0, "none": 0}
    for p in store.db.execute("SELECT consent, usage, faces FROM photo WHERE removed_at IS NULL"):
        cl[clearance(p)] += 1
    return {**{k: r[k] or 0 for k in r.keys()}, "cleared": cl,
            "groups": store.db.execute("SELECT COUNT(*) FROM photo_group").fetchone()[0],
            "uses": store.db.execute("SELECT COUNT(*) FROM photo_use").fetchone()[0]}
