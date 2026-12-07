"""Numbered database migrations, tracked in `PRAGMA user_version`.

Opening a Store runs the pending migrations exactly once, after an automatic backup of the database
(file only, `backup-before-migration-v{cur}-to-v{LATEST}-<timestamp>.sqlite` next to it). A database
written by a NEWER Fundus is refused with a clear error.

**Every future schema change is a new migration** with the next number:
- new column of an existing table: `ALTER TABLE` guarded by a column check, idempotent (safe when the
  column already exists);
- new table: add it to `schema.sql` (CREATE … IF NOT EXISTS) AND add a migration that runs the CREATE
  (e.g. by `executescript` of schema.sql or the single table), so databases created before get it too;
- never change an already numbered migration – append a new one.

Seed data (vocab, regions, publisher aliases) is NOT a migration: it stays in `Store._init_full` after
`migrate()`.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fundus import i18n


class UserRuntimeError(i18n.CodedError, RuntimeError):
    """RuntimeError with a message code (fundus.i18n): text in the request's language, else as written."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        RuntimeError.__init__(self, self.text())


LATEST = 7          # bump with every new migration


@dataclass(frozen=True)
class Migration:
    version: int            # 1, 2, 3 … (contiguous)
    name: str               # short English slug, e.g. "baseline-0.3.0"
    apply: Callable[[sqlite3.Connection], None]   # must be idempotent (safe on a database that already has the change)


_SCHEMA_SQL = Path(__file__).parent / "schema.sql"

# Columns added to the exhibit tables after their first release (additive migrations: name -> SQL type/default).
EXHIBIT_COLUMNS: dict[str, dict[str, str]] = {
    # per-slide override of the sharing: NULL = follow project/global, 'shared' = all projects, 'project' = own project
    "exhibit": {"sharing": "TEXT CHECK (sharing IN ('shared','project'))",
                # archive (fundus.archive): findable everywhere, not listed in its project/set
                "archived_at": "TEXT", "archived_by": "TEXT",
                # favourites (fundus.favorites, 1 Nov 2026): marked by Falk in the portal or by a session via MCP
                "favorite_at": "TEXT", "favorite_by": "TEXT",
                # world-unique id for slide packages (fundus.package, Nov 2026): uuid4, assigned on first export
                "global_id": "TEXT"},
    "exhibit_version": {},
    # journal / container title of an article (from Crossref by DOI), separate from the publishing house (31 Oct 2026)
    "document": {"journal": "TEXT", "zotero_key": "TEXT"},
    # media archive: videos next to photos (28 Oct 2026)
    # update reminders for datasets (31 Oct 2026)
    "dataset": {"frequency": "TEXT CHECK (frequency IN ('annual','semiannual','quarterly','monthly','irregular','once'))",
                "next_expected": "TEXT", "update_hint": "TEXT", "last_checked": "TEXT",
                # linked data (1 Nov 2026): crosswalk datasets, column code systems, tables across versions
                "kind": "TEXT NOT NULL DEFAULT 'data' CHECK (kind IN ('data','crosswalk'))", "crosswalk": "TEXT",
                "code_systems": "TEXT",
                "table_scope": "TEXT NOT NULL DEFAULT 'version' CHECK (table_scope IN ('version','merged'))",
                # catalog & archive (3 Nov 2026): lifecycle, reference datasets, provenance
                "lifecycle": "TEXT NOT NULL DEFAULT 'active' CHECK (lifecycle IN ('active','superseded','withdrawn'))",
                "superseded_by": "INTEGER", "lifecycle_note": "TEXT", "lifecycle_at": "TEXT",
                "holding": "TEXT NOT NULL DEFAULT 'stored' CHECK (holding IN ('stored','reference'))",
                "retrieved_at": "TEXT", "script": "TEXT", "sketch": "TEXT",
                # texts with versions (3 Nov 2026, fundus.dataset_texts): a dataset is a text when act_type is set.
                # Not a new value of `kind`: widening that CHECK would mean rebuilding the dataset table (four tables
                # reference it); an added column is a plain ALTER TABLE.
                "identifier": "TEXT", "jurisdiction": "TEXT",
                "act_type": "TEXT CHECK (act_type IN ('law','regulation','directive','ordinance','guideline','standard',"
                            "'terms','policy','other'))",
                "issuer": "TEXT",
                # storage-saving datasets (9 Nov 2026, fundus.dataset_storage): origin, recipe, eviction
                "origin": "TEXT CHECK (origin IN ('downloaded','derived','own'))", "recipe": "TEXT", "evicted_at": "TEXT"},
    # validity of a text's versions (3 Nov 2026)
    "dataset_version": {"valid_from": "TEXT", "valid_to": "TEXT", "version_label": "TEXT", "published_at": "TEXT",
                        "source_url": "TEXT"},
    # column count cache and fixity of dataset files (3 Nov 2026)
    "dataset_file": {"columns_n": "INTEGER", "verified_at": "TEXT", "verified_ok": "INTEGER", "evicted_at": "TEXT"},
    # research registry (3 Nov 2026): an identical result is marked, never deleted
    "hypothesis_result": {"duplicate_of": "INTEGER"},
    # Zotero item key of a document (20 Nov 2026): slide sources from `zrag cite` carry it
    "photo": {"media": "TEXT NOT NULL DEFAULT 'photo' CHECK (media IN ('photo','video'))", "duration": "REAL", "fps": "REAL",
              "audio": "TEXT NOT NULL DEFAULT 'none' CHECK (audio IN ('none','ambient','speech','unknown'))",
              # media folders shared over Fundus Cloud (3 Dec 2026, fundus.media_share): who sent a received photo
              "received_from": "TEXT", "received_at": "TEXT"},
    # media folders (3 Dec 2026): albums nest (parent_id); shared folders carry a world-unique id, received ones the sender
    "photo_group": {"parent_id": "INTEGER", "share_gid": "TEXT", "received_from": "TEXT", "received_at": "TEXT"},
    # a received folder keeps the entry when the sender removes the photo – marked, never deleted
    "photo_group_item": {"removed_by_sender_at": "TEXT"}}

DEFAULT_SET = ("main", "Hauptfoliensatz")   # slug, title of the default slide set every project gets


# ---------------------------------------------------------------- migration helpers (moved from fundus/store.py)
def _columns(db: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def _migrate_exhibits(db: sqlite3.Connection) -> None:
    for table, cols in EXHIBIT_COLUMNS.items():
        have = set(_columns(db, table))
        for name, decl in cols.items():
            if name not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _rebuild_exhibit_with_sets(db: sqlite3.Connection, ddl: str) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    slug_, title = DEFAULT_SET
    before = db.execute("SELECT count(*), coalesce(sum(id), 0) FROM exhibit").fetchone()
    projects = [r[0] for r in db.execute("SELECT DISTINCT project FROM exhibit ORDER BY project")]
    for p in projects:
        db.execute("INSERT OR IGNORE INTO exhibit_set(project, slug, title, is_default, created_at, updated_at) "
                   "VALUES (?, ?, ?, 1, ?, ?)", (p, slug_, title, now, now))
        sid = db.execute("SELECT id FROM exhibit_set WHERE project = ? AND is_default = 1", (p,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO exhibit_set_folder(set_id, project, folder) VALUES (?, ?, '')", (sid, p))
    db.execute("DROP TABLE IF EXISTS exhibit_new")
    db.execute(ddl)
    old_cols = _columns(db, "exhibit")
    new_cols = {c for c in _columns(db, "exhibit_new")}
    missing = [c for c in old_cols if c not in new_cols]
    if missing:
        raise UserRuntimeError("migrations.exhibit_columns_missing", columns=missing)
    cols = ", ".join(old_cols)
    db.execute(f"INSERT INTO exhibit_new({cols}, set_id) SELECT {cols}, (SELECT s.id FROM exhibit_set s WHERE "
               f"s.project = exhibit.project AND s.is_default = 1) FROM exhibit")
    after = db.execute("SELECT count(*), coalesce(sum(id), 0) FROM exhibit_new").fetchone()
    if tuple(after) != tuple(before):
        raise UserRuntimeError("migrations.exhibit_rows_lost", before=tuple(before), after=tuple(after))
    db.execute("DROP TABLE exhibit")
    db.execute("ALTER TABLE exhibit_new RENAME TO exhibit")
    for t in ("exhibit", "exhibit_version", "exhibit_deck", "exhibit_link", "exhibit_set_folder"):
        bad = db.execute(f"PRAGMA foreign_key_check({t})").fetchall()
        if bad:
            raise UserRuntimeError("migrations.exhibit_fk_failed", table=t, n=len(bad))
    db.execute("INSERT INTO changelog(item_kind, item_id, action, detail, actor) VALUES ('exhibit_set', '*', "
               "'migrate', ?, 'migration')", (json.dumps({"default_sets": projects, "exhibits": before[0]}),))


def _migrate_exhibit_sets(db: sqlite3.Connection) -> None:
    """Slide sets: identity of an exhibit becomes project + set + slug. Databases created before get one default set
    per project (slug 'main', folder ''), all exhibits go into it, and the exhibit table is rebuilt with set_id NOT
    NULL and UNIQUE(project, set_id, slug) – ids, all columns and all rows pointing at exhibits stay as they are.
    One short transaction (BEGIN IMMEDIATE, other writers wait); foreign keys are off during the rebuild only so that
    dropping the old table does not cascade into versions/decks/links (the SQLite table-rebuild procedure)."""
    if "set_id" in set(_columns(db, "exhibit")):
        db.execute("CREATE INDEX IF NOT EXISTS ix_exhibit_set ON exhibit(set_id)")
        return
    m = re.search(r"CREATE TABLE IF NOT EXISTS exhibit \((.*?)\n\);", _SCHEMA_SQL.read_text(), re.S)
    if not m or "set_id" not in m.group(1):
        raise UserRuntimeError("migrations.exhibit_definition_missing")
    ddl = "CREATE TABLE exhibit_new (" + m.group(1) + "\n)"
    db.commit()
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            if "set_id" not in set(_columns(db, "exhibit")):   # nobody else did it
                _rebuild_exhibit_with_sets(db, ddl)
            db.execute("CREATE INDEX IF NOT EXISTS ix_exhibit_set ON exhibit(set_id)")
            db.commit()
        except Exception:
            db.rollback()
            raise
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def _migrate_entity_link(db: sqlite3.Connection) -> None:
    """entity_link may link exhibits (slides) too: widen the item_kind CHECK of databases created before (table rebuild,
    one transaction; other connections simply see the new schema)."""
    r = db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'entity_link'").fetchone()
    if not r or "'exhibit'" in r[0]:
        return
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        sql = db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'entity_link'").fetchone()[0]
        if "'exhibit'" not in sql:
            new = sql.replace("'fact','series')", "'fact','series','exhibit')", 1)
            new = re.sub(r"CREATE TABLE\s+\"?entity_link\"?", "CREATE TABLE entity_link_new", new, count=1)
            if "'exhibit'" not in new:
                raise UserRuntimeError("migrations.entity_link_schema")
            db.execute(new)
            db.execute("INSERT INTO entity_link_new SELECT * FROM entity_link")
            db.execute("DROP TABLE entity_link")
            db.execute("ALTER TABLE entity_link_new RENAME TO entity_link")
            db.execute("CREATE INDEX IF NOT EXISTS ix_entity_link_item ON entity_link(item_kind, item_id)")
        db.commit()
    except Exception:
        db.rollback()
        raise


def _baseline_030(db: sqlite3.Connection) -> None:
    """Migration 1: everything the old Store._init_full did for schema – schema.sql, the additive column checks,
    the exhibit/exhibit_set/entity_link migrations, the indexes and the dataset_file.columns_n backfill.
    Idempotent: on a database that already has the change nothing happens."""
    db.executescript(_SCHEMA_SQL.read_text())
    if "merged" not in set(_columns(db, "origin")):
        db.execute("ALTER TABLE origin ADD COLUMN merged INTEGER NOT NULL DEFAULT 0")
    cols = set(_columns(db, "review"))
    for col in ("gemini_model", "gemini_report", "remote_secret", "remote_state"):
        if col not in cols:
            db.execute(f"ALTER TABLE review ADD COLUMN {col} TEXT")
    if "finished_at" not in set(_columns(db, "review_access")):
        db.execute("ALTER TABLE review_access ADD COLUMN finished_at TEXT")
    if "completed_at" not in cols:
        db.execute("ALTER TABLE review ADD COLUMN completed_at TEXT")
    ic = set(_columns(db, "item_check"))
    if "exhibit_id" not in ic:
        db.execute("ALTER TABLE item_check ADD COLUMN exhibit_id INTEGER")
    if "aspect" not in ic:
        db.execute("ALTER TABLE item_check ADD COLUMN aspect TEXT NOT NULL DEFAULT 'usage'")
    if "weight" not in set(_columns(db, "feedback")):
        db.execute("ALTER TABLE feedback ADD COLUMN weight TEXT")
    if "remote_state" not in set(_columns(db, "feedback")):
        db.execute("ALTER TABLE feedback ADD COLUMN remote_state TEXT")
    _migrate_exhibits(db)
    _migrate_exhibit_sets(db)
    # column counts of dataset tables, cached from the profiles once (catalog without parsing 190 MB of JSON)
    db.execute("UPDATE dataset_file SET columns_n = coalesce(json_array_length(profile, '$.columns'), 0) "
               "WHERE role = 'table' AND columns_n IS NULL AND profile IS NOT NULL AND json_valid(profile)")
    # covering index for the dataset catalog (fundus.dataset_catalog.FILE_COLS): no profile blobs read
    db.execute("CREATE INDEX IF NOT EXISTS ix_dataset_file_catalog ON dataset_file(dataset_id, version, role, rows, "
               "columns_n, bytes, sha, ext, parquet_sha, verified_at, verified_ok, name, table_name)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_exhibit_global ON exhibit(global_id)")   # after the column migration
    db.execute("CREATE INDEX IF NOT EXISTS ix_photo_group_parent ON photo_group(parent_id)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_photo_group_share ON photo_group(share_gid)")
    _migrate_entity_link(db)


def _schema_refresh(db: sqlite3.Connection) -> None:
    """Migration 2: schema.sql again (CREATE … IF NOT EXISTS) – new tables added to schema.sql later are picked up
    also by databases created before."""
    db.executescript(_SCHEMA_SQL.read_text())


def _teams_035(db: sqlite3.Connection) -> None:
    """Migration 3: the local team tables (0.3.5) – the team part of schema.sql. Idempotent, like migration 2."""
    db.executescript(_SCHEMA_SQL.read_text())


def _self_review_036(db: sqlite3.Connection) -> None:
    """Migration 4 (0.3.6, self-review): review.mode/self_pos (additive), table review_self_progress, and a rebuild of
    feedback – exhibit_id may be NULL for a note on the whole set (scope 'set'), new column scope, status 'withdrawn'.
    The rebuild keeps ids and all rows; foreign keys are off only during the rebuild so that dropping the old table does
    not touch item_check.feedback_id (SQLite table-rebuild procedure). Idempotent."""
    cols = set(_columns(db, "review"))
    if "mode" not in cols:
        db.execute("ALTER TABLE review ADD COLUMN mode TEXT NOT NULL DEFAULT 'external' CHECK (mode IN ('external','self'))")
    if "self_pos" not in cols:
        db.execute("ALTER TABLE review ADD COLUMN self_pos INTEGER")
    m = re.search(r"(CREATE TABLE IF NOT EXISTS review_self_progress \(.*?\n\);)", _SCHEMA_SQL.read_text(), re.S)
    if not m:
        raise UserRuntimeError("migrations.review_self_progress_missing")
    db.execute(m.group(1))
    if "scope" in set(_columns(db, "feedback")):
        return
    m = re.search(r"CREATE TABLE IF NOT EXISTS feedback \((.*?)\n\);", _SCHEMA_SQL.read_text(), re.S)
    if not m or "scope" not in m.group(1):
        raise UserRuntimeError("migrations.feedback_definition_missing")
    old = _columns(db, "feedback")
    db.commit()
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            if "scope" not in set(_columns(db, "feedback")):
                db.execute("CREATE TABLE feedback_new (" + m.group(1) + "\n)")
                cl = ", ".join(old)
                db.execute(f"INSERT INTO feedback_new ({cl}) SELECT {cl} FROM feedback")
                n_old = db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
                n_new = db.execute("SELECT COUNT(*) FROM feedback_new").fetchone()[0]
                if n_old != n_new:
                    raise UserRuntimeError("migrations.feedback_rows_lost", old=n_old, new=n_new)
                db.execute("DROP TABLE feedback")
                db.execute("ALTER TABLE feedback_new RENAME TO feedback")
                db.execute("CREATE INDEX IF NOT EXISTS ix_feedback_exhibit ON feedback(exhibit_id, status)")
                db.execute("CREATE INDEX IF NOT EXISTS ix_feedback_status ON feedback(status)")
                bad = db.execute("PRAGMA foreign_key_check(feedback)").fetchall()
                if bad:
                    raise UserRuntimeError("migrations.feedback_fk_failed", n=len(bad))
            db.commit()
        except Exception:
            db.rollback()
            raise
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def _app_device_037(db: sqlite3.Connection) -> None:
    """Migration 5 (0.3.7, iPhone app): table app_device for device tokens (fundus/devices.py). Idempotent."""
    m = re.search(r"(CREATE TABLE IF NOT EXISTS app_device \(.*?\n\);)", _SCHEMA_SQL.read_text(), re.S)
    if not m:
        raise UserRuntimeError("migrations.app_device_missing")
    db.execute(m.group(1))


def _sequence_label_default_037(db: sqlite3.Connection) -> None:
    """Migration 6 (0.3.7, iPhone app): exhibit_sequence.short_label and .is_default plus the partial unique index
    (one default deck per slide set). The index lives only here, not in schema.sql (migrations 1–3 run schema.sql
    before the columns exist). Idempotent."""
    cols = _columns(db, "exhibit_sequence")
    if "short_label" not in cols:
        db.execute("ALTER TABLE exhibit_sequence ADD COLUMN short_label TEXT")
    if "is_default" not in cols:
        db.execute("ALTER TABLE exhibit_sequence ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_exhibit_sequence_default ON exhibit_sequence(set_id) WHERE is_default = 1")


def _exhibit_speaker_notes_037(db: sqlite3.Connection) -> None:
    """Migration 7 (0.3.7, iPhone app): exhibit.speaker_notes (per slide, not per version). Idempotent."""
    if "speaker_notes" not in _columns(db, "exhibit"):
        db.execute("ALTER TABLE exhibit ADD COLUMN speaker_notes TEXT")


MIGRATIONS: list[Migration] = [
    Migration(1, "baseline-0.3.0", _baseline_030),
    Migration(2, "schema-sql-refresh", _schema_refresh),
    Migration(3, "teams-0.3.5", _teams_035),
    Migration(4, "self-review-0.3.6", _self_review_036),
    Migration(5, "app-device", _app_device_037),
    Migration(6, "sequence-label-default", _sequence_label_default_037),
    Migration(7, "exhibit-speaker-notes", _exhibit_speaker_notes_037),
]


def _as_connection(db) -> tuple[sqlite3.Connection, sqlite3.Connection | None]:
    """Accept a connection or a path; return (connection, connection to close afterwards or None)."""
    if isinstance(db, sqlite3.Connection):
        return db, None
    con = sqlite3.connect(str(db), timeout=30)
    return con, con


def current(db) -> int:
    """The schema version of the database: PRAGMA user_version (0 before the first migration)."""
    con, close = _as_connection(db)
    try:
        return int(con.execute("PRAGMA user_version").fetchone()[0])
    finally:
        if close:
            close.close()


def pending(db) -> list[Migration]:
    cur = current(db)
    return [m for m in MIGRATIONS if m.version > cur]


def migrate(db, db_path: Path | None, backup: bool = True, log=print) -> dict:
    """Run the pending migrations in order, each in its own transaction (apply, then PRAGMA user_version, commit).
    Before the first migration the database file is copied with the sqlite backup API. Returns
    {"from": cur, "to": LATEST, "applied": [names], "backup": str(path) or None}."""
    cur = current(db)
    if cur > LATEST:
        raise UserRuntimeError("migrations.newer_schema", current=cur, latest=LATEST)
    todo = [m for m in MIGRATIONS if m.version > cur]
    if not todo:
        return {"from": cur, "to": cur, "applied": [], "backup": None}
    backup_path = None
    if (backup and db_path and str(db_path) != ":memory:"
            and db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone()):
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        dst = Path(db_path).parent / f"backup-before-migration-v{cur}-to-v{LATEST}-{stamp}.sqlite"
        dest = sqlite3.connect(dst)
        try:
            db.backup(dest)
        finally:
            dest.close()
        backup_path = str(dst)
        log(f"Sicherung vor der Migration: {dst}")
    applied = []
    for m in todo:
        try:
            m.apply(db)
            # PRAGMA user_version cannot be set inside some transaction modes – set it right after apply, then commit
            db.execute(f"PRAGMA user_version = {m.version}")
            db.commit()
        except Exception as e:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
            raise UserRuntimeError("migrations.failed", version=m.version, name=m.name, type=type(e).__name__, error=e) from e
        applied.append(m.name)
        log(f"Migration v{m.version} ({m.name}) angewendet")
    return {"from": cur, "to": LATEST, "applied": applied, "backup": backup_path}