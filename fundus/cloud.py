"""Fundus Cloud: local Fundus installations exchange slide packages end-to-end encrypted (one package per send).

The Firebase project fundus-review is only a mailbox and an address book; it never sees content or real passwords.
Only end-user auth is used here (Firebase Auth REST with the public web API key, then Firestore/Storage REST under the
security rules) – never the service account, so other people's Fundus installations can use the same code.

Local state lives in <data dir>/cloud/ (next to the database; FUNDUS_CLOUD_DIR overrides), never in git:
  identity.json   own key pairs and kdf parameters (0600)
  session.json    Firebase refresh token (0600)
  cloud.sqlite    contacts (trust on first use, confirmed by comparing the 6 fingerprint words by phone), package log, meta
  tmp/            working files of a running send or pickup

Firestore (rules in review-app/firestore.rules, all require a password sign-in):
  cloud_users/{uid}                 email, public keys, private keys wrapped twice (password, recovery code), kdf params
  cloud_directory/{sha256(email)}   uid and public keys – get only (no listing), to find a recipient by email
  cloud_packages/{id}               from_uid/from_email, to_uids, created, expires (+30 days, TTL), size, path, sealed keys
                                    per uid, ready, picked_up {uid: time}
Storage: cloud_packages/{id}.bin (the encrypted package; lifecycle deletes after 30 days).

Crypto: fundus/cloud_crypto.py. Packages: fundus/package.py (export/receive/record_sent; imported lazily).
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fundus import cloud_crypto as cc
from fundus import pq_crypto as pq
from fundus import firebase as fb
from fundus import i18n
from fundus.i18n import UserError, UserLookupError, UserPermissionError

# Public Firebase web API key of fundus-review (same as review-app/public/config.js; public by design – it only names the
# project, access is governed by the security rules).
API_KEY = os.environ.get("FUNDUS_CLOUD_API_KEY", "AIzaSyB-xNgMJxcCWYo1ogcL0sUvqKkp89hSac8")
PROJECT = os.environ.get("FUNDUS_CLOUD_PROJECT", fb.PROJECT)
BUCKET = os.environ.get("FUNDUS_CLOUD_BUCKET", fb.BUCKET)
TTL_DAYS = 30
MAX_BYTES = 2 * 1024 * 1024 * 1024   # 2 GiB; same limit in review-app/storage.rules and firestore.rules (500 MB until 18 Nov 2026)
MAX_RECIPIENTS = 20
# Packages from a sender whose fingerprint has not been confirmed (compared by phone) are fetched automatically only up to
# this size; bigger ones wait as 'held_unconfirmed' until the contact is confirmed (security review Dec 2026).
UNCONFIRMED_MAX_BYTES = int(os.environ.get("FUNDUS_CLOUD_UNCONFIRMED_MAX_BYTES", str(50 * 1024 * 1024)))
POLL_SECONDS = int(os.environ.get("FUNDUS_CLOUD_POLL_SECONDS", "180"))
ID_TK = "https://identitytoolkit.googleapis.com/v1/accounts:"
SECURE_TOKEN = "https://securetoken.googleapis.com/v1/token"
FS = "https://firestore.googleapis.com/v1/"
ST = "https://firebasestorage.googleapis.com/v0/b/"


class CloudError(RuntimeError):
    pass


class CloudUserError(i18n.CodedError, CloudError):
    """A CloudError with a stable code (0.3.8): the text comes from fundus/locales in the active language."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        CloudError.__init__(self, self.text())


class HttpError(CloudError):
    def __init__(self, code: int, message: str, payload=None):
        super().__init__(f"HTTP {code}: {message}")
        self.code, self.message, self.payload = code, message, payload


# ---------------------------------------------------------------- HTTP (the one place tests replace)
def http(method: str, url: str, *, body=None, data=None, headers: dict | None = None, out=None, timeout: int = 120,
         max_bytes: int | None = None):
    """One request. body → JSON; data: bytes or a file object (then pass Content-Length); out: path to stream the response
    into (max_bytes: stop with CloudError once more arrives). Returns the parsed JSON (or {} / None for out). Raises
    HttpError with the server's error message."""
    h = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if out is not None:
                n = 0
                with open(out, "wb") as f:
                    for chunk in iter(lambda: r.read(1 << 20), b""):
                        n += len(chunk)
                        if max_bytes is not None and n > max_bytes:
                            raise CloudUserError("cloud.download_too_large", max_bytes=max_bytes)
                        f.write(chunk)
                return None
            raw = r.read()
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        err = payload.get("error") if isinstance(payload, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or raw[:300]
        raise HttpError(e.code, str(msg), payload) from None
    except urllib.error.URLError as e:
        raise CloudUserError("cloud.no_connection", host=urllib.parse.urlsplit(url).netloc, reason=e.reason) from None
    return json.loads(raw) if raw else {}


# ---------------------------------------------------------------- local state
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(cdir: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(cdir), threading.Lock())


def cloud_dir(store_or_path) -> Path:
    if os.environ.get("FUNDUS_CLOUD_DIR"):
        return Path(os.environ["FUNDUS_CLOUD_DIR"])
    p = getattr(store_or_path, "path", store_or_path)
    return Path(p).parent / "cloud"


SCHEMA = """
CREATE TABLE IF NOT EXISTS contact (
  email TEXT PRIMARY KEY, uid TEXT NOT NULL, box_pk TEXT NOT NULL, sign_pk TEXT NOT NULL, fingerprint TEXT NOT NULL,
  first_seen TEXT NOT NULL, confirmed_at TEXT,
  new_box_pk TEXT, new_sign_pk TEXT, new_fingerprint TEXT, new_uid TEXT, key_changed_at TEXT,   -- directory shows other keys
  note TEXT,
  kem_pk TEXT, dsa_pk TEXT,              -- post-quantum keys (0.3.5), taken over when signed with the known Ed25519 key
  fp_version INTEGER NOT NULL DEFAULT 1, -- which fingerprint was stored/compared: 1 classic, 2 over all four keys
  new_fp_version INTEGER
);
CREATE TABLE IF NOT EXISTS package (
  id TEXT PRIMARY KEY, direction TEXT NOT NULL,          -- 'out' | 'in'
  peer TEXT NOT NULL,                                    -- sender email (in) or JSON list of recipient emails (out)
  created TEXT, size INTEGER, state TEXT NOT NULL,       -- out: uploading|sent|delivered|expired|failed;
                                                         -- in: received|held_key|held_unconfirmed|pending|failed
  confirmed INTEGER, title TEXT, slides INTEGER, sent_id INTEGER, received_id INTEGER, error TEXT, attempts INTEGER DEFAULT 0,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _db(cdir: Path) -> sqlite3.Connection:
    cdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cdir, 0o700)
    except OSError:
        pass
    con = sqlite3.connect(cdir / "cloud.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(contact)")}
    for col, typ in (("kem_pk", "TEXT"), ("dsa_pk", "TEXT"), ("fp_version", "INTEGER NOT NULL DEFAULT 1"),
                     ("new_fp_version", "INTEGER")):
        if col not in cols:                       # cloud.sqlite created before 0.3.5
            con.execute(f"ALTER TABLE contact ADD COLUMN {col} {typ}")
    return con


def _meta(cdir: Path, key: str, value=None):
    with _db(cdir) as con:
        if value is None:
            r = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return r[0] if r else None
        con.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)))


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _log(cdir: Path, pid: str, direction: str, peer: str, state: str, **kw) -> None:
    cols = {"created": None, "size": None, "confirmed": None, "title": None, "slides": None, "sent_id": None,
            "received_id": None, "error": None}
    cols.update({k: v for k, v in kw.items() if k in cols})
    with _db(cdir) as con:
        old = con.execute("SELECT * FROM package WHERE id = ?", (pid,)).fetchone()
        if old:
            sets = {k: v for k, v in kw.items() if k in cols}
            sets["state"], sets["updated"] = state, _now()
            if kw.get("attempt"):
                con.execute("UPDATE package SET attempts = attempts + 1 WHERE id = ?", (pid,))
            con.execute(f"UPDATE package SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), pid))
        else:
            con.execute("INSERT INTO package(id, direction, peer, state, updated, attempts, " + ", ".join(cols) + ") VALUES ("
                        + ", ".join("?" * (6 + len(cols))) + ")",
                        (pid, direction, peer, state, _now(), 1 if kw.get("attempt") else 0, *cols.values()))


# ---------------------------------------------------------------- Firebase Auth
def _auth(op: str, body: dict) -> dict:
    try:
        return http("POST", f"{ID_TK}{op}?key={API_KEY}", body=body)
    except HttpError as e:
        raise HttpError(e.code, e.message.split(" : ")[0].strip(), e.payload) from None


class Session:
    """Signed-in Firebase user; refreshes the ID token from the stored refresh token."""

    def __init__(self, cdir: Path, uid: str, email: str, refresh_token: str, id_token: str | None = None, expires_in=0):
        self.cdir, self.uid, self.email, self.refresh_token = cdir, uid, email, refresh_token
        self.id_token, self.exp = id_token, time.time() + int(expires_in or 0)

    @classmethod
    def from_auth(cls, cdir: Path, r: dict) -> "Session":
        s = cls(cdir, r["localId"], r.get("email", ""), r["refreshToken"], r["idToken"], r.get("expiresIn", 3600))
        s.save()
        return s

    @classmethod
    def load(cls, cdir: Path) -> "Session | None":
        d = _read_json(cdir / "session.json")
        return cls(cdir, d["uid"], d["email"], d["refresh_token"]) if d and d.get("refresh_token") else None

    def save(self) -> None:
        cc.write_private(self.cdir / "session.json", {"uid": self.uid, "email": self.email, "refresh_token": self.refresh_token})

    def token(self) -> str:
        if not self.id_token or time.time() > self.exp - 120:
            try:
                r = http("POST", f"{SECURE_TOKEN}?key={API_KEY}",
                         data=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.refresh_token}).encode(),
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            except HttpError as e:
                raise CloudUserError("cloud.session_expired", message=e.message) from None
            self.id_token, self.exp = r["id_token"], time.time() + int(r.get("expires_in", 3600))
            if r.get("refresh_token") and r["refresh_token"] != self.refresh_token:
                self.refresh_token = r["refresh_token"]
                self.save()
        return self.id_token

    # ------------------------------------------------------------ Firestore REST (rules apply)
    def _doc_url(self, path: str) -> str:
        return f"{FS}projects/{PROJECT}/databases/(default)/documents/{path}"

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.token()}"}

    def get(self, path: str) -> dict | None:
        try:
            d = http("GET", self._doc_url(path), headers=self._h())
        except HttpError as e:
            if e.code == 404:
                return None
            raise
        return fb.from_doc(d)

    def get_doc(self, path: str) -> tuple[dict | None, str | None]:
        """(document, updateTime) – the updateTime is the precondition for a compare-and-set put."""
        try:
            d = http("GET", self._doc_url(path), headers=self._h())
        except HttpError as e:
            if e.code == 404:
                return None, None
            raise
        return fb.from_doc(d), d.get("updateTime")

    def list(self, path: str, page_size: int = 300) -> list[dict]:
        """All documents of a (sub)collection, e.g. 'cloud_teams/<t>/items'."""
        out, token = [], None
        while True:
            q = f"?pageSize={page_size}" + (f"&pageToken={urllib.parse.quote(token)}" if token else "")
            r = http("GET", self._doc_url(path) + q, headers=self._h()) or {}
            out += [fb.from_doc(d) for d in r.get("documents", [])]
            token = r.get("nextPageToken")
            if not token:
                return out

    def put(self, path: str, data: dict, must_exist: bool | None = None, mask: list[str] | None = None,
            update_time: str | None = None) -> None:
        """PATCH a document. update_time: only if the document still has this updateTime (compare-and-set; Firestore
        answers FAILED_PRECONDITION otherwise)."""
        if update_time:     # via :commit – the emulator misreads the PATCH query precondition; production accepts both
            w = {"update": {"name": self._doc_url(path).split("/v1/", 1)[1], "fields": fb.fields(data)},
                 "currentDocument": {"updateTime": update_time}}
            if mask:
                w["updateMask"] = {"fieldPaths": list(mask)}
            http("POST", f"{FS}projects/{PROJECT}/databases/(default)/documents:commit", body={"writes": [w]}, headers=self._h())
            return
        q = []
        if must_exist is not None:
            q.append(f"currentDocument.exists={'true' if must_exist else 'false'}")
        for f in mask or []:
            q.append("updateMask.fieldPaths=" + urllib.parse.quote(f, safe=""))
        http("PATCH", self._doc_url(path) + ("?" + "&".join(q) if q else ""), body={"fields": fb.fields(data)}, headers=self._h())

    def delete(self, path: str) -> None:
        try:
            http("DELETE", self._doc_url(path), headers=self._h())
        except HttpError as e:
            if e.code != 404:
                raise

    def query(self, collection: str, field: str, op: str, value) -> list[dict]:
        body = {"structuredQuery": {"from": [{"collectionId": collection}],
                                    "where": {"fieldFilter": {"field": {"fieldPath": field}, "op": op, "value": fb.enc(value)}}}}
        rows = http("POST", f"{FS}projects/{PROJECT}/databases/(default)/documents:runQuery", body=body, headers=self._h()) or []
        return [fb.from_doc(r["document"]) for r in rows if r.get("document")]

    # ------------------------------------------------------------ Storage REST (rules apply)
    def _obj(self, name: str) -> str:
        return f"{ST}{BUCKET}/o/{urllib.parse.quote(name, safe='')}"

    def _sh(self) -> dict:
        return {"Authorization": f"Firebase {self.token()}"}

    def upload(self, name: str, path: Path, progress=None) -> None:
        size = path.stat().st_size

        class Reader:                       # file object that reports progress while urllib reads it
            def __init__(self, f):
                self.f, self.n = f, 0

            def read(self, k=-1):
                b = self.f.read(1 << 20 if k is None or k < 0 else k)
                self.n += len(b)
                if progress:
                    progress(self.n, size)
                return b

        with open(path, "rb") as f:
            http("POST", f"{ST}{BUCKET}/o?name={urllib.parse.quote(name, safe='')}", data=Reader(f), timeout=1800,
                 headers={**self._sh(), "Content-Type": "application/octet-stream", "Content-Length": str(size)})

    def download(self, name: str, dst: Path, max_bytes: int | None = None) -> None:
        kw = {"max_bytes": max_bytes} if max_bytes is not None else {}
        http("GET", self._obj(name) + "?alt=media", headers=self._sh(), out=dst, timeout=1800, **kw)

    def remove(self, name: str) -> None:
        try:
            http("DELETE", self._obj(name), headers=self._sh())
        except HttpError as e:
            if e.code != 404:
                raise


# ---------------------------------------------------------------- connect / disconnect / status
def _identity(cdir: Path) -> dict | None:
    return _read_json(cdir / "identity.json")


def _require(cdir: Path) -> tuple[Session, dict]:
    sess, ident = Session.load(cdir), _identity(cdir)
    if not sess or not ident or ident.get("uid") != sess.uid:
        raise CloudUserError("cloud.not_connected")
    return sess, ident


def _ts(dt: datetime) -> datetime:
    return dt.replace(microsecond=0)


def _put_account(sess, path: str, data: dict, **kw) -> None:
    """Write the own account or address-book record. Fundus Cloud answers 403 when the record does not match its rules –
    in practice an installation older than the rules (e.g. 0.3.5–0.3.7.1 since the PQ format 2 of 0.3.7.2): say so."""
    try:
        sess.put(path, data, **kw)
    except HttpError as e:
        if e.code == 403:
            raise CloudUserError("cloud.account_refused") from None
        raise


def connect(cdir, email: str, password: str) -> dict:
    """Sign in with email + password, or create the account if it does not exist. Returns email, uid, fingerprint, created
    and – only for a new account – the recovery code (show it once, it is not stored anywhere)."""
    cdir = Path(cdir)
    email = cc.norm_email(email)
    if not password or len(password) < 10:
        raise UserError("cloud.password_too_short")
    with _lock(cdir):
        derived = {}
        r = None
        for ver in sorted(cc.KDF_VERSIONS, reverse=True):
            derived[ver] = cc.derive(password, email, cc.KDF_VERSIONS[ver])
            try:
                r = _auth("signInWithPassword", {"email": email, "password": derived[ver][0], "returnSecureToken": True})
                kdf_ver = ver
                break
            except HttpError as e:
                if e.message not in ("INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "EMAIL_NOT_FOUND"):
                    raise CloudUserError("cloud.sign_in_failed", message=e.message) from None
        created = False
        if r is None:
            kdf_ver = cc.KDF_CURRENT
            try:
                r = _auth("signUp", {"email": email, "password": derived[kdf_ver][0], "returnSecureToken": True})
            except HttpError as e:
                if e.message == "EMAIL_EXISTS":
                    raise UserPermissionError("cloud.account_exists") from None
                raise CloudUserError("cloud.sign_up_failed", message=e.message) from None
            created = True
        wrap_key = derived[kdf_ver][1]
        sess = Session.from_auth(cdir, r)
        rec, rec_ut = sess.get_doc(f"cloud_users/{sess.uid}")
        code = None
        pq_change = None
        if rec and rec.get("wrapped_pw"):
            ident = cc.unwrap(rec["wrapped_pw"], wrap_key)
            if ident["box_pk"] != rec.get("box_pk") or ident["sign_pk"] != rec.get("sign_pk"):
                raise CloudUserError("cloud.account_keys_mismatch")
            ident, pq_change = _load_pq(rec, ident, wrap_key, sess.uid)
            if pq_change:
                # rotate (legacy format 1) or add (account from before 0.3.5): new PQ keys, only format 2 is stored, and
                # the format-1 field is removed (in the mask, absent from the data → Firestore deletes it). Compare-and-set
                # on the record so two installations connecting at the same moment cannot publish different keys.
                try:
                    _put_account(sess, f"cloud_users/{sess.uid}", _pq_record(ident, sess.uid, wrap_key), update_time=rec_ut,
                             mask=["kem_pk", "dsa_pk", "pq_binding", "fingerprint_pq", "wrapped_pq_pw", "wrapped_pq"])
                except HttpError as e:
                    if e.code in (409, 412) or any(w in (e.message or "") for w in ("FAILED_PRECONDITION", "ABORTED")):
                        raise CloudUserError("cloud.account_changed_elsewhere") from None
                    raise
        else:
            ident = cc.new_identity()
            code = cc.new_recovery_code()
            _put_account(sess, f"cloud_users/{sess.uid}", {
                "email": email, "box_pk": ident["box_pk"], "sign_pk": ident["sign_pk"], "fingerprint": ident["fingerprint"],
                "wrapped_pw": cc.wrap(ident, wrap_key), "wrapped_recovery": cc.wrap(ident, cc.recovery_key(code)),
                "kdf": cc.KDF_VERSIONS[kdf_ver], "created": _ts(datetime.now(timezone.utc)), "app": "fundus",
                **_pq_record(ident, sess.uid, wrap_key)})
        pqr = _pq_record(ident, sess.uid, wrap_key)
        _put_account(sess, f"cloud_directory/{cc.email_hash(email)}", {
            "uid": sess.uid, "box_pk": ident["box_pk"], "sign_pk": ident["sign_pk"], "fingerprint": ident["fingerprint"],
            **{k: pqr[k] for k in ("kem_pk", "dsa_pk", "pq_binding", "fingerprint_pq")},
            "updated": _ts(datetime.now(timezone.utc))})
        cc.write_private(cdir / "identity.json", {**ident, "email": email, "uid": sess.uid, "kdf": cc.KDF_VERSIONS[kdf_ver],
                                                  "connected_at": _now()})
        _meta(cdir, "last_error", "")
    out = {"connected": True, "created": created, "email": email, "uid": sess.uid, **shown_fingerprints(ident)}
    if pq_change:
        out["pq_keys"] = pq_change          # 'rotated' (format 1 replaced) or 'added' (account from before 0.3.5)
    if code:
        out["recovery_code"] = code
    return out


def shown_fingerprints(ident: dict) -> dict:
    """What people compare by phone: since 0.3.5 the fingerprint over all four keys; the classic one stays available for
    contacts that compared it before (their contact row has fp_version 1)."""
    if pq.has_pq(ident) and ident.get("fingerprint_pq"):
        return {"fingerprint": ident["fingerprint_pq"], "fingerprint_classic": ident["fingerprint"], "post_quantum": True}
    return {"fingerprint": ident["fingerprint"], "post_quantum": False}


def _load_pq(rec: dict, ident: dict, wrap_key: bytes, uid: str) -> tuple[dict, str | None]:
    """ident with its post-quantum keys from the account record, and what has to be written back:
    - wrapped_pq_pw (format 2) and no wrapped_pq → keys as stored, nothing to write (None);
    - a format-1 wrapped_pq (0.3.5–0.3.7.1, wrapped under the X25519 secret key – finding M3) → 'rotated': the old seeds
      count as exposed, so fresh ML-KEM/ML-DSA keys replace them; the old ML-KEM secret moves to kem_sk_prev so seals made
      to it before (team epoch keys, packages in flight) still open. The new keys are bound with the unchanged Ed25519
      key, so contacts take them over without a new phone comparison (_trust);
    - neither (account from before 0.3.5) → 'added': fresh PQ keys.
    A record field set to null counts as absent."""
    def check(k: dict) -> dict:
        if k["kem_pk"] != rec.get("kem_pk") or k["dsa_pk"] != rec.get("dsa_pk"):
            raise CloudUserError("cloud.account_pq_mismatch")
        return k
    if rec.get("wrapped_pq_pw"):
        cur = pq.unwrap_pq_pw(rec["wrapped_pq_pw"], wrap_key, uid)
        if not rec.get("wrapped_pq"):
            return {**cc.add_pq(ident, check(cur)), "kem_sk_prev": cur.get("kem_sk_prev") or []}, None
    else:
        cur = None
    if rec.get("wrapped_pq"):
        try:
            legacy = pq.legacy_unwrap_pq(rec["wrapped_pq"], ident["box_sk"])
        except cc.CryptoError:
            if cur is None:
                raise
            legacy = None                    # unreadable leftover next to a valid format-2 copy: rotate away from both
        if not any(k and (k["kem_pk"], k["dsa_pk"]) == (rec.get("kem_pk"), rec.get("dsa_pk")) for k in (cur, legacy)):
            check(legacy or cur)                                     # raises: the record's public keys match neither copy
        prev = ([legacy["kem_sk"]] if legacy else []) + ([cur["kem_sk"]] + (cur.get("kem_sk_prev") or []) if cur else [])
        new = cc.add_pq(ident)
        new["kem_sk_prev"] = pq.prev_kem({"kem_sk": new["kem_sk"], "kem_sk_prev": prev})
        return new, "rotated"
    return {**cc.add_pq(ident), "kem_sk_prev": []}, "added"


def _pq_record(ident: dict, uid: str, wrap_key: bytes) -> dict:
    """Post-quantum fields of the account record: public keys, binding (signed with the classic Ed25519 key), the version-2
    fingerprint and the PQ seeds wrapped under the password-derived wrap_key (format 2, pq_crypto.wrap_pq_pw). The old
    format-1 field wrapped_pq is never written (finding M3).
    Recovery: a restore flow with the recovery code (not built yet) has the classic keys only – it must give the account
    fresh PQ keys (cc.add_pq) and publish them with this function under the new password's wrap_key; contacts take them
    over through the Ed25519 binding."""
    return {"kem_pk": ident["kem_pk"], "dsa_pk": ident["dsa_pk"], "pq_binding": pq.make_binding(ident, uid),
            "fingerprint_pq": ident["fingerprint_pq"], "wrapped_pq_pw": pq.wrap_pq_pw(ident, wrap_key, uid)}


def disconnect(cdir) -> dict:
    """Forget the session and the local copy of the keys (they stay wrapped in the cloud; connecting again restores them).
    Contacts and the package log stay."""
    cdir = Path(cdir)
    with _lock(cdir):
        for n in ("session.json", "identity.json"):
            (cdir / n).unlink(missing_ok=True)
    return {"connected": False}


def status(cdir) -> dict:
    cdir = Path(cdir)
    ident, sess = _identity(cdir), Session.load(cdir)
    connected = bool(ident and sess and ident.get("uid") == sess.uid)
    out = {"connected": connected, "project": PROJECT}
    if connected:
        out.update({k: ident.get(k) for k in ("email", "uid", "connected_at")})
        out.update(shown_fingerprints(ident))
        out["post_quantum"] = pq.has_pq(ident)
    if (cdir / "cloud.sqlite").exists():
        with _db(cdir) as con:
            out["contacts"] = con.execute("SELECT COUNT(*) FROM contact").fetchone()[0]
            out["key_changes"] = con.execute("SELECT COUNT(*) FROM contact WHERE key_changed_at IS NOT NULL").fetchone()[0]
            out["packages"] = {f"{r[0]}_{r[1]}": r[2] for r in con.execute(
                "SELECT direction, state, COUNT(*) FROM package GROUP BY direction, state")}
        out["last_poll"] = _meta(cdir, "last_poll")
        out["last_error"] = _meta(cdir, "last_error") or None
    out["poll_seconds"] = POLL_SECONDS
    return out


# ---------------------------------------------------------------- contacts
def _contact_row(r) -> dict:
    d = dict(r)
    d["confirmed"] = bool(d.get("confirmed_at"))
    d["key_changed"] = bool(d.get("key_changed_at"))
    d["post_quantum"] = bool(d.get("kem_pk") and d.get("dsa_pk"))
    for k in ("box_pk", "sign_pk", "new_box_pk", "new_sign_pk", "new_uid", "kem_pk", "dsa_pk", "new_fp_version"):
        d.pop(k, None)
    return d


def contacts(cdir) -> dict:
    with _db(Path(cdir)) as con:
        return {"contacts": [_contact_row(r) for r in con.execute("SELECT * FROM contact ORDER BY email")]}


def set_contact(cdir, email: str, action: str) -> dict:
    """action: confirm (after comparing the 6 words by phone) | unconfirm | accept_key (take the new key the directory shows;
    resets the confirmation) | remove."""
    email = cc.norm_email(email)
    with _db(Path(cdir)) as con:
        row = con.execute("SELECT * FROM contact WHERE email = ?", (email,)).fetchone()
        if not row:
            raise UserLookupError("cloud.no_contact", email=email)
        if action == "confirm":
            if row["key_changed_at"]:
                raise UserError("cloud.key_changed_accept_first")
            con.execute("UPDATE contact SET confirmed_at = ? WHERE email = ?", (_now(), email))
            # packages held because the sender was not confirmed are picked up with the next poll
            con.execute("UPDATE package SET state = 'pending', error = NULL WHERE direction = 'in' AND peer = ? "
                        "AND state = 'held_unconfirmed'", (email,))
        elif action == "unconfirm":
            con.execute("UPDATE contact SET confirmed_at = NULL WHERE email = ?", (email,))
        elif action == "accept_key":
            if not row["key_changed_at"]:
                raise UserError("cloud.no_changed_key")
            con.execute("UPDATE contact SET box_pk = new_box_pk, sign_pk = new_sign_pk, fingerprint = new_fingerprint, "
                        "uid = new_uid, new_box_pk = NULL, new_sign_pk = NULL, new_fingerprint = NULL, new_uid = NULL, "
                        "key_changed_at = NULL, kem_pk = NULL, dsa_pk = NULL, "
                        "fp_version = COALESCE(new_fp_version, 1), new_fp_version = NULL, "
                        "confirmed_at = NULL, note = ? WHERE email = ?", (f"neuer Schlüssel angenommen {_now()}", email))
            con.execute("UPDATE package SET state = 'pending', error = NULL WHERE direction = 'in' AND peer = ? AND state = 'held_key'",
                        (email,))
        elif action == "remove":
            con.execute("DELETE FROM contact WHERE email = ?", (email,))
            return {"removed": email}
        else:
            raise UserError("cloud.contact_action")
        return _contact_row(con.execute("SELECT * FROM contact WHERE email = ?", (email,)).fetchone())


def _directory(sess: Session, email: str) -> dict | None:
    d = sess.get(f"cloud_directory/{cc.email_hash(email)}")
    if not d:
        return None
    if cc.fingerprint(d["box_pk"], d["sign_pk"]) != d.get("fingerprint"):
        raise CloudUserError("cloud.directory_inconsistent", email=email)
    if d.get("kem_pk") or d.get("dsa_pk") or d.get("pq_binding"):
        try:
            pq.verify_binding(d["uid"], d)
        except cc.CryptoError as e:
            raise CloudUserError("cloud.directory_pq_unsigned", email=email, error=e) from None
        if pq.fingerprint2(d["box_pk"], d["sign_pk"], d["kem_pk"], d["dsa_pk"]) != d.get("fingerprint_pq"):
            raise CloudUserError("cloud.directory_inconsistent_v2", email=email)
    else:
        d = {k: v for k, v in d.items() if k not in ("kem_pk", "dsa_pk", "fingerprint_pq")}
    return d


def _trust(cdir: Path, email: str, d: dict) -> dict:
    """Trust on first use: store a new contact; if the directory now shows other keys than at first contact, keep the old
    keys, note the new ones and mark the contact 'key changed' (nothing is sent to or accepted from it until accepted)."""
    with _db(cdir) as con:
        row = con.execute("SELECT * FROM contact WHERE email = ?", (email,)).fetchone()
        if not row:
            v2 = pq.has_pq(d)       # new contacts compare the fingerprint over all four keys
            con.execute("INSERT INTO contact(email, uid, box_pk, sign_pk, fingerprint, first_seen, kem_pk, dsa_pk, fp_version) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (email, d["uid"], d["box_pk"], d["sign_pk"], d["fingerprint_pq"] if v2 else d["fingerprint"], _now(),
                         d.get("kem_pk"), d.get("dsa_pk"), 2 if v2 else 1))
        elif (row["box_pk"], row["sign_pk"], row["uid"]) != (d["box_pk"], d["sign_pk"], d["uid"]):
            if (row["new_sign_pk"], row["new_box_pk"], row["new_uid"]) != (d["sign_pk"], d["box_pk"], d["uid"]):
                con.execute("UPDATE contact SET new_box_pk = ?, new_sign_pk = ?, new_fingerprint = ?, new_uid = ?, key_changed_at = ?, "
                            "new_fp_version = ? WHERE email = ?",
                            (d["box_pk"], d["sign_pk"], d["fingerprint_pq"] if pq.has_pq(d) else d["fingerprint"],
                             d["uid"], _now(), 2 if pq.has_pq(d) else 1, email))
        else:
            if row["key_changed_at"]:
                con.execute("UPDATE contact SET new_box_pk = NULL, new_sign_pk = NULL, new_fingerprint = NULL, new_uid = NULL, "
                            "key_changed_at = NULL, new_fp_version = NULL WHERE email = ?", (email,))
            # classic keys unchanged: post-quantum keys signed by this (known) Ed25519 key are taken over without a new
            # comparison (_directory verified the binding). A contact that once had PQ keys never silently loses them.
            if pq.has_pq(d) and (row["kem_pk"], row["dsa_pk"]) != (d["kem_pk"], d["dsa_pk"]):
                con.execute("UPDATE contact SET kem_pk = ?, dsa_pk = ? WHERE email = ?", (d["kem_pk"], d["dsa_pk"], email))
                # a contact that compared the version-2 fingerprint sees the new one after a PQ key rotation (0.3.7.2) –
                # same trust, as the binding is signed with the known Ed25519 key; the confirmation stays
                if (row["fp_version"] or 1) == 2 and d.get("fingerprint_pq"):
                    con.execute("UPDATE contact SET fingerprint = ? WHERE email = ?", (d["fingerprint_pq"], email))
        return dict(con.execute("SELECT * FROM contact WHERE email = ?", (email,)).fetchone())


def lookup(cdir, emails: list[str]) -> dict:
    """Which addresses have a Fundus Cloud account – with fingerprint and the local trust state."""
    cdir = Path(cdir)
    sess, ident = _require(cdir)
    out = []
    for raw in emails or []:
        try:
            email = cc.norm_email(raw)
        except ValueError as e:
            out.append({"email": raw, "registered": False, "error": str(e)})
            continue
        if email == ident["email"]:
            out.append({"email": email, "registered": True, "self": True, **shown_fingerprints(ident)})
            continue
        d = _directory(sess, email)
        if not d:
            out.append({"email": email, "registered": False})
            continue
        c = _trust(cdir, email, d)
        out.append({"email": email, "registered": True, "fingerprint": c["fingerprint"], "confirmed": bool(c["confirmed_at"]),
                    "key_changed": bool(c["key_changed_at"]), "new_fingerprint": c["new_fingerprint"], "first_seen": c["first_seen"]})
    return {"recipients": out}


def contact_pub(c) -> dict:
    """Public keys of a contact row for encryption/verification: {uid, box_pk, sign_pk[, kem_pk, dsa_pk]}."""
    c = dict(c)
    out = {"uid": c["uid"], "box_pk": c["box_pk"], "sign_pk": c["sign_pk"]}
    if c.get("kem_pk") and c.get("dsa_pk"):
        out.update(kem_pk=c["kem_pk"], dsa_pk=c["dsa_pk"])
    return out


# ---------------------------------------------------------------- send
def _package():
    from fundus import package    # team member B's module; imported lazily
    return package


def check_share(store, refs: list[str]) -> dict:
    """What would be sent: internal slides with reasons (they need an explicit confirmation)."""
    if not refs:
        raise UserError("cloud.refs_missing")
    rep = _package().internal_report(store, refs)
    return {"refs": refs, "internal": rep.get("internal", []), "internal_count": rep.get("count", len(rep.get("internal", [])))}


def _recipients(cdir: Path, sess: "Session", ident: dict, recipients) -> dict:
    """{email: contact row} for every recipient – each must have an account and an unchanged key."""
    emails = list(dict.fromkeys(cc.norm_email(e) for e in recipients or []))
    if not emails:
        raise UserError("cloud.recipients_missing")
    if len(emails) > MAX_RECIPIENTS:
        raise UserError("cloud.too_many_recipients", max=MAX_RECIPIENTS)
    to = {}
    for email in emails:
        if email == ident["email"]:
            raise UserError("cloud.send_to_self")
        d = _directory(sess, email)
        if not d:
            raise UserLookupError("cloud.no_account", email=email)
        c = _trust(cdir, email, d)
        if c["key_changed_at"]:
            raise UserPermissionError("cloud.key_changed_since_first", email=email, old=c['fingerprint'],
                                      new=c['new_fingerprint'])
        to[email] = c
    return to


def _encrypt_upload(cdir: Path, sess: "Session", ident: dict, to: dict, pid: str, tmp: Path, plain: Path, title, count: int,
                    say, kind: str | None = None) -> dict:
    """Encrypt the plain package for every recipient, put the mailbox entry and upload it. Returns package facts."""
    if plain.stat().st_size > MAX_BYTES:
        raise UserError("cloud.package_too_large", size=plain.stat().st_size // 1_000_000, max=MAX_BYTES // 1_000_000)
    emails = list(to)
    created = datetime.now(timezone.utc).replace(microsecond=0)
    header = {"package_id": pid, "sender_uid": sess.uid, "sender_email": ident["email"], "created": created.isoformat(),
              "title": title, "slides": count, **({"kind": kind} if kind else {})}
    enc = cc.encrypt_file(plain, tmp / "package.bin", header, ident, {c["uid"]: contact_pub(c) for c in to.values()},
                          progress=lambda d, t: say("encrypt", d, t))
    size = (tmp / "package.bin").stat().st_size
    path = f"cloud_packages/{pid}.bin"
    _log(cdir, pid, "out", json.dumps(emails), "uploading", created=_now(), size=size, title=title, slides=count)
    sess.put(f"cloud_packages/{pid}", {
        "from_uid": sess.uid, "from_email": ident["email"], "to_uids": [c["uid"] for c in to.values()],
        "created": created, "expires": created + timedelta(days=TTL_DAYS), "size": size, "path": path,
        "sealed": enc["sealed"], "ready": False, "picked_up": {}}, must_exist=False)
    say("upload", 0, size)
    try:
        sess.upload(path, tmp / "package.bin", progress=lambda d, t: say("upload", d, t))
        sess.put(f"cloud_packages/{pid}", {"ready": True}, mask=["ready"])
    except Exception:
        try:
            sess.delete(f"cloud_packages/{pid}")
        except CloudError:
            pass
        raise
    return {"package_id": pid, "size": size, "sha256": enc["header"]["sha256"],
            "expires": (created + timedelta(days=TTL_DAYS)).isoformat(),
            "recipients": [{"email": e, "fingerprint": c["fingerprint"], "confirmed": bool(c["confirmed_at"])} for e, c in to.items()]}


def _failed(cdir: Path, pid: str, e: Exception) -> None:
    with _db(cdir) as con:
        if con.execute("SELECT 1 FROM package WHERE id = ?", (pid,)).fetchone():
            con.execute("UPDATE package SET state = 'failed', error = ?, updated = ? WHERE id = ?", (str(e)[:500], _now(), pid))


def share(store, refs: list[str], recipients: list[str], confirm_internal: bool = False, actor: str = "portal",
          progress=None) -> dict:
    """Export the slides, encrypt for every recipient, upload, record the send. Internal slides need confirm_internal=True
    (otherwise returns needs_confirmation with the report). progress(phase, done, total)."""
    cdir = cloud_dir(store)
    sess, ident = _require(cdir)
    say = progress or (lambda *a: None)
    if not refs:
        raise UserError("cloud.refs_missing")
    given = list(dict.fromkeys(cc.norm_email(e) for e in recipients or []))
    if not given:
        raise UserError("cloud.recipients_missing")
    if len(given) > MAX_RECIPIENTS:
        raise UserError("cloud.too_many_recipients", max=MAX_RECIPIENTS)
    say("check", 0, 0)
    rep = check_share(store, refs)
    if rep["internal_count"] and not confirm_internal:
        return {"needs_confirmation": True, **rep}
    to = _recipients(cdir, sess, ident, recipients)
    emails = list(to)
    pid = secrets.token_urlsafe(16)
    tmp = cdir / "tmp" / pid
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        say("export", 0, 0)
        res = _package().export(store, refs, str(tmp / "package.zip"), actor=actor)
        plain = Path(res.get("path") or tmp / "package.zip")
        manifest = res.get("manifest") or {}
        count = manifest.get("slides") if isinstance(manifest.get("slides"), int) else len(manifest.get("slides") or [])
        out = _encrypt_upload(cdir, sess, ident, to, pid, tmp, plain, manifest.get("title"), count, say)
        say("record", 0, 0)
        sent_id = _package().record_sent(store, manifest, emails, transport="cloud")
        _log(cdir, pid, "out", json.dumps(emails), "sent", sent_id=sent_id)
        say("done", out["size"], out["size"])
        return {**out, "sent_id": sent_id, "internal_count": rep["internal_count"], "title": manifest.get("title"), "slides": count}
    except Exception as e:
        _failed(cdir, pid, e)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def send_file(store, plain, recipients: list[str], title: str | None, count: int, kind: str, progress=None) -> dict:
    """Send an already built plain package file (e.g. a media folder package, fundus.media_share) end-to-end encrypted to
    the recipients. kind goes into the signed header, so the recipient knows which importer takes it."""
    cdir = cloud_dir(store)
    sess, ident = _require(cdir)
    say = progress or (lambda *a: None)
    to = _recipients(cdir, sess, ident, recipients)
    pid = secrets.token_urlsafe(16)
    tmp = cdir / "tmp" / pid
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        out = _encrypt_upload(cdir, sess, ident, to, pid, tmp, Path(plain), title, count, say, kind=kind)
        _log(cdir, pid, "out", json.dumps(list(to)), "sent")
        return out
    except Exception as e:
        _failed(cdir, pid, e)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- receive
def _expired(d: dict) -> bool:
    exp = d.get("expires")
    return isinstance(exp, datetime) and exp < datetime.now(timezone.utc)


def _receive_one(store, cdir: Path, sess: Session, ident: dict, d: dict) -> dict:
    pid, sender = d["_id"], cc.norm_email(d.get("from_email") or "")
    entry = {"package_id": pid, "from": sender}
    dirent = _directory(sess, sender)
    if not dirent or dirent["uid"] != d.get("from_uid"):
        raise CloudUserError("cloud.sender_not_in_directory", sender=sender)
    c = _trust(cdir, sender, dirent)
    if c["key_changed_at"]:
        _log(cdir, pid, "in", sender, "held_key", created=_now(), size=d.get("size"),
             error=f"WARNUNG: Schlüssel von {sender} geändert (früher {c['fingerprint']}, jetzt {c['new_fingerprint']})")
        return {**entry, "state": "held_key", "warning": i18n.tr("cloud.key_changed_held", sender=sender),
                "old_fingerprint": c["fingerprint"], "new_fingerprint": c["new_fingerprint"]}
    sealed = (d.get("sealed") or {}).get(sess.uid)
    if not sealed:
        raise CloudUserError("cloud.no_key_for_me")
    confirmed = bool(c["confirmed_at"])
    if not confirmed:
        size = d.get("size")
        if not isinstance(size, int) or size > UNCONFIRMED_MAX_BYTES:
            return _hold_unconfirmed(cdir, entry, pid, sender, size,
                                     i18n.tr("cloud.unconfirmed_too_large", sender=sender,
                                             mb=UNCONFIRMED_MAX_BYTES // (1024 * 1024)))
    tmp = cdir / "tmp" / f"in-{pid}"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        sess.download(d["path"], tmp / "package.bin", max_bytes=None if confirmed else UNCONFIRMED_MAX_BYTES)
        if not confirmed and (tmp / "package.bin").stat().st_size > UNCONFIRMED_MAX_BYTES:
            raise CloudUserError("cloud.unconfirmed_larger_than_stated", sender=sender)
        hdr = cc.decrypt_file(tmp / "package.bin", tmp / "package.zip", ident, sealed, contact_pub(c))
        if hdr.get("package_id") != pid or hdr.get("sender_uid") != d.get("from_uid") or sess.uid not in hdr.get("recipients", []) \
                or cc.norm_email(hdr.get("sender_email") or "") != sender:
            raise cc.CryptoUserError("cloud.header_mismatch")
        if hdr.get("kind") == "media":         # a media folder package (fundus.media_share), not slides
            if not confirmed:
                # media of an unconfirmed sender would land in the Mediathek right away: wait (the package stays in the
                # mailbox, nothing is filed) until the contact is confirmed in the portal
                return _hold_unconfirmed(cdir, entry, pid, sender, d.get("size"),
                                         i18n.tr("cloud.unconfirmed_media", sender=sender), title=hdr.get("title"))
            from fundus import media_share
            r = media_share.receive(store, str(tmp / "package.zip"), sender=sender, sender_fingerprint=c["fingerprint"],
                                    confirmed=confirmed)
        else:
            r = _package().receive(store, str(tmp / "package.zip"), sender=sender, sender_fingerprint=c["fingerprint"])
        sess.put(f"cloud_packages/{pid}", {"picked_up": {sess.uid: datetime.now(timezone.utc).replace(microsecond=0)}},
                 mask=[f"picked_up.`{sess.uid}`"])
        _log(cdir, pid, "in", sender, "received", created=hdr.get("created"), size=hdr.get("size"), confirmed=int(confirmed),
             title=hdr.get("title"), slides=hdr.get("slides"), received_id=(r or {}).get("received_id"), error=None)
        return {**entry, "state": "received", "confirmed": confirmed, "fingerprint": c["fingerprint"],
                "received_id": (r or {}).get("received_id"), "title": hdr.get("title"),
                **({} if confirmed else {"warning": i18n.tr("cloud.sender_unconfirmed", sender=sender)})}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _hold_unconfirmed(cdir: Path, entry: dict, pid: str, sender: str, size, msg: str, title=None) -> dict:
    """Keep a package of an unconfirmed sender in the mailbox (not picked up, nothing filed); poll skips it until the
    contact is confirmed (set_contact 'confirm' sets it back to 'pending')."""
    _log(cdir, pid, "in", sender, "held_unconfirmed", created=_now(), size=size if isinstance(size, int) else None,
         confirmed=0, title=title, error=msg)
    return {**entry, "state": "held_unconfirmed", "confirmed": False, "warning": msg}


def _contact_confirmed(cdir: Path, email: str) -> bool:
    with _db(cdir) as con:
        r = con.execute("SELECT confirmed_at, key_changed_at FROM contact WHERE email = ?", (cc.norm_email(email),)).fetchone()
    return bool(r and r["confirmed_at"] and not r["key_changed_at"])


def poll(store) -> dict:
    """Pick up every new package addressed to me (download, verify, decrypt, package.receive, mark picked up) and delete my
    own packages once every recipient has them or they expired."""
    cdir = cloud_dir(store)
    sess, ident = _require(cdir)
    lk = _lock(cdir)
    if not lk.acquire(timeout=1):
        return {"busy": True}
    out = {"received": [], "held": [], "errors": [], "cleaned": 0}
    try:
        with _db(cdir) as con:
            seen = {r["id"]: dict(r) for r in con.execute("SELECT id, state, attempts FROM package WHERE direction = 'in'")}
        for d in sess.query("cloud_packages", "to_uids", "ARRAY_CONTAINS", sess.uid):
            pid = d["_id"]
            if sess.uid in (d.get("picked_up") or {}) or not d.get("ready") or _expired(d):
                continue
            s = seen.get(pid)
            if s and (s["state"] == "received" or (s["state"] == "failed" and s["attempts"] >= 3)):
                continue
            if s and s["state"] == "held_unconfirmed" and not _contact_confirmed(cdir, d.get("from_email") or ""):
                continue                # waits for the confirmation; no new download every poll
            try:
                r = _receive_one(store, cdir, sess, ident, d)
                (out["held"] if r["state"] in ("held_key", "held_unconfirmed") else out["received"]).append(r)
            except Exception as e:      # noqa: BLE001 – one bad package must not stop the others
                msg = str(e) if isinstance(e, (CloudError, cc.CryptoError, ValueError, LookupError)) else f"{type(e).__name__}: {e}"
                _log(cdir, pid, "in", d.get("from_email") or "?", "failed", size=d.get("size"), error=msg[:500], attempt=True)
                out["errors"].append({"package_id": pid, "from": d.get("from_email"), "error": msg})
        for d in sess.query("cloud_packages", "from_uid", "EQUAL", sess.uid):
            picked = set((d.get("picked_up") or {}).keys())
            done = set(d.get("to_uids") or []) <= picked
            if done or _expired(d):
                try:
                    sess.remove(d.get("path") or f"cloud_packages/{d['_id']}.bin")
                    sess.delete(f"cloud_packages/{d['_id']}")
                    _log(cdir, d["_id"], "out", "[]", "delivered" if done else "expired")
                    out["cleaned"] += 1
                except CloudError as e:
                    out["errors"].append({"package_id": d["_id"], "error": i18n.tr("cloud.cleanup_error", error=e)})
        _meta(cdir, "last_poll", _now())
        _meta(cdir, "last_error", "; ".join(e["error"] for e in out["errors"])[:500])
        return out
    finally:
        lk.release()


def inbox(cdir, limit: int = 100) -> dict:
    """Local log of sent and received packages (newest first)."""
    with _db(Path(cdir)) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM package ORDER BY updated DESC LIMIT ?", (int(limit),))]
    for r in rows:
        if r["direction"] == "out":
            try:
                r["peer"] = json.loads(r["peer"])
            except ValueError:
                pass
        r["confirmed"] = None if r["confirmed"] is None else bool(r["confirmed"])
    return {"packages": rows}


def connected(cdir) -> bool:
    cdir = Path(cdir)
    return (cdir / "session.json").exists() and (cdir / "identity.json").exists()
