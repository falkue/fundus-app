"""Device tokens for the iPhone app (0.3.7, docs/v0.3.7/CONCEPT.md 5.2).

A device token is `fdk_` + 32 random bytes in Base32 without padding (52 characters A–Z, 2–7). It is shown exactly once,
when Falk creates it (portal Verwaltung → Geräte, or `fundus devices create` in his own terminal); the database keeps only
its sha256 (hex, UNIQUE) in `app_device.token_hash`. 256 bits of entropy make a fast hash enough (no password hashing);
lookup goes through the unique hash index, so the token itself is never compared character by character, and the stored
hash is compared once more with `hmac.compare_digest`.

`authenticate()` guards every `/api/app/v1/*` route except `hello` (wired in S3). It raises `AuthError(code)` with
code `token_missing | token_invalid | token_revoked`; the route answers 401 with `WWW-Authenticate: Bearer`.

Rules: the token or its hash never go into the changelog, logs or return values other than `create()`'s single answer.
Claude sessions never create tokens (the token would end up in the transcript)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fundus.i18n import UserError, UserLookupError
from fundus.store import Store

PREFIX = "fdk_"
TOKEN_RE = re.compile(r"^fdk_[A-Z2-7]{52}$")
TOUCH_EVERY = 300            # seconds: last_seen_at is written at most this often (no write per image request)
NAME_MAX = 80
SCOPES = ("all",)            # reserved for later: 'projects:<a>,<b>'
CODES = ("token_missing", "token_invalid", "token_revoked")
PUBLIC_COLS = "id, name, scope, created_at, created_by, last_seen_at, revoked_at, revoked_by"


class AuthError(Exception):
    """Authentication failed. `code` is one of CODES (English, for the JSON `error` field); `message` is the text for
    people (German unless the request sent X-Fundus-Lang)."""

    def __init__(self, code: str):
        if code not in CODES:
            raise UserError("devices.unknown_auth_code", value=repr(code))
        super().__init__(code)
        self.code = code

    @property
    def message(self) -> str:
        """Text for people in the active language (fundus/locales: devices.<code>; the app shows its own wording)."""
        from fundus import i18n
        return i18n.tr(f"devices.{self.code}")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime) -> str:
    """SQLite time text in UTC, like exhibits._now()."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def new_token() -> str:
    """A fresh device token: fdk_ + Base32 (no padding) of 32 bytes from `secrets` = 52 characters."""
    return PREFIX + base64.b32encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")


def pair_link(base_url: str, token: str) -> str:
    """The link the portal shows as „In der App öffnen“: fundus://pair?u=<base url>&t=<token>."""
    return f"fundus://pair?u={quote(base_url.rstrip('/'), safe='')}&t={quote(token, safe='')}"


def _public(row) -> dict:
    d = {k: row[k] for k in row.keys() if k != "token_hash"}
    d["status"] = "revoked" if d.get("revoked_at") else "active"
    return d


def create(store: Store, name: str, actor: str = "cli", scope: str = "all", base_url: str | None = None) -> dict:
    """Create a device and return {"id", "name", "scope", "token", "pair_path"} – the ONLY time the token is returned.
    `pair_path` is the pairing link (pair_link) for `base_url` (default: the configured public URL)."""
    name = " ".join(str(name or "").split())
    if not name:
        raise UserError("devices.name_missing")
    if len(name) > NAME_MAX:
        raise UserError("devices.name_too_long", max=NAME_MAX)
    if scope not in SCOPES:
        raise UserError("devices.scope", scopes=', '.join(SCOPES))
    token = new_token()
    with store.batch(actor):
        cur = store.db.execute("INSERT INTO app_device(name, token_hash, scope, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
                               (name, _hash(token), scope, _ts(_utcnow()), actor))
        did = cur.lastrowid
        store.log("app_device", did, "create", {"name": name, "scope": scope})      # never the token or its hash
    if base_url is None:
        from fundus import config
        base_url = config.public_url()
    return {"id": did, "name": name, "scope": scope, "token": token, "pair_path": pair_link(base_url, token)}


def listing(store: Store) -> list[dict]:
    """All devices, newest first, without token hashes; `status` = active | revoked."""
    rows = store.db.execute(f"SELECT {PUBLIC_COLS} FROM app_device ORDER BY id DESC").fetchall()
    return [_public(r) for r in rows]


def get(store: Store, device_id: int) -> dict:
    r = store.db.execute(f"SELECT {PUBLIC_COLS} FROM app_device WHERE id = ?", (int(device_id),)).fetchone()
    if not r:
        raise UserLookupError("devices.not_found", device_id=device_id)
    return _public(r)


def revoke(store: Store, device_id: int, actor: str = "cli") -> dict:
    """Revoke a device: its token stops working at once. Revoking twice changes nothing (`already: true`)."""
    try:
        did = int(device_id)
    except (TypeError, ValueError):
        raise UserError("devices.id_number") from None
    dev = get(store, did)
    if dev["revoked_at"]:
        return {**dev, "already": True}
    with store.batch(actor):
        store.db.execute("UPDATE app_device SET revoked_at = ?, revoked_by = ? WHERE id = ? AND revoked_at IS NULL",
                         (_ts(_utcnow()), actor, did))
        store.log("app_device", did, "revoke", {"name": dev["name"]})
    return {**get(store, did), "already": False}


def _bearer(header: str | None) -> str:
    """The credentials of an `Authorization: Bearer <token>` header. The scheme is case-insensitive (RFC 7235: "bearer"
    works too); surrounding and repeated spaces are tolerated. No header / blank / "Bearer" without a token →
    token_missing; another scheme ("Basic …") or more than one word after the scheme → token_invalid."""
    parts = (header or "").split()
    if not parts:
        raise AuthError("token_missing")
    if parts[0].lower() != "bearer":
        raise AuthError("token_invalid")
    if len(parts) == 1:
        raise AuthError("token_missing")
    if len(parts) != 2:
        raise AuthError("token_invalid")
    return parts[1]


def authenticate(store: Store, authorization_header: str | None, *, now: datetime | None = None,
                 touch_seen: bool = True) -> dict:
    """Check the Authorization header and return the device (public fields, without hash). Raises AuthError
    (token_missing | token_invalid | token_revoked). With `touch_seen` the device's last_seen_at is updated at most every
    TOUCH_EVERY seconds (`now` injectable for tests)."""
    token = _bearer(authorization_header)
    if not TOKEN_RE.match(token):
        raise AuthError("token_invalid")
    h = _hash(token)
    r = store.db.execute(f"SELECT token_hash, {PUBLIC_COLS} FROM app_device WHERE token_hash = ?", (h,)).fetchone()
    if r is None or not hmac.compare_digest(r["token_hash"], h):
        raise AuthError("token_invalid")
    if r["revoked_at"]:
        raise AuthError("token_revoked")
    dev = _public(r)
    if touch_seen and touch(store, dev["id"], now=now):
        dev["last_seen_at"] = _ts(now or _utcnow())
    return dev


def touch(store: Store, device_id: int, now: datetime | None = None) -> bool:
    """Set last_seen_at = now unless it was set within the last TOUCH_EVERY seconds. Returns True when it wrote.
    Not in the changelog (it is a heartbeat). A busy database never fails the request: the write is skipped."""
    now = now or _utcnow()
    limit = _ts(now - timedelta(seconds=TOUCH_EVERY))
    try:
        cur = store.db.execute("UPDATE app_device SET last_seen_at = ? WHERE id = ? AND revoked_at IS NULL "
                               "AND (last_seen_at IS NULL OR last_seen_at <= ?)", (_ts(now), int(device_id), limit))
        store.db.commit()
        return cur.rowcount > 0
    except sqlite3.OperationalError:
        store.db.rollback()
        return False
