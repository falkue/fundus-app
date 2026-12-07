"""Fundus Cloud cryptography (libsodium via PyNaCl, Argon2id via argon2-cffi). Nothing here touches the network.

Design (see README "Fundus Cloud"):
- Password: Argon2id(password, salt = SHA-256(lowercase email)) → 32 bytes; HKDF-SHA256 splits it into auth_secret (sent to
  Firebase as the account password, so Google never sees the real one) and wrap_key (encrypts the private keys).
- Identity: X25519 (encryption) + Ed25519 (signing), generated locally. The private keys are wrapped (secretbox) once with
  wrap_key and once with a recovery key (128 random bits, shown once as base32).
- Fingerprint: 6 words (German wordlist, 256 words = 1 byte each) from SHA-256 of both public keys.
- Packages: random key K; XChaCha20-Poly1305 secretstream over the file in chunks; K sealed (SealedBox) to each recipient;
  the header (package id, sender uid/email/fingerprint, created, size, sha256 of the plaintext, recipients) is signed with
  Ed25519 and bound to every chunk as additional data.

File format (.bin):  MAGIC | u32 header length | header JSON | 64-byte signature | 24-byte stream header |
                     chunks: u32 ciphertext length | ciphertext (last chunk tagged FINAL)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
from pathlib import Path

import nacl.bindings as sb
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.secret import SecretBox
from nacl.signing import SigningKey, VerifyKey
from nacl.exceptions import BadSignatureError, CryptoError as NaclCryptoError

from fundus import i18n
from fundus.i18n import UserError, UserRuntimeError

MAGIC = b"FUNDUSCLOUD1\n"
MAGIC2 = b"FUNDUSCLOUD2\n"     # format 2 (0.3.5): hybrid post-quantum seal + dual signature, see fundus/pq_crypto.py
CHUNK = 64 * 1024
# Argon2id parameters per version. Raise by adding a version; accounts keep theirs (stored in the cloud record and the
# local identity), sign-in tries the newest first and then the older ones.
KDF_VERSIONS = {1: {"alg": "argon2id", "v": 1, "t": 3, "m": 131072, "p": 1}}   # ~0.4 s on the Spark, 128 MiB
KDF_CURRENT = 1
WORDS_FILE = Path(__file__).resolve().parent / "cloud_words_de.txt"


class CryptoError(Exception):
    """Decryption, unwrapping or verification failed (wrong key, tampered or truncated data, bad signature)."""


class CryptoUserError(i18n.CodedError, CryptoError):
    """A CryptoError with a stable code (0.3.8): the text comes from fundus/locales in the active language."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        CryptoError.__init__(self, self.text())


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def unb64(s: str) -> bytes:
    return base64.b64decode(s)


def norm_email(email: str) -> str:
    e = (email or "").strip().lower()
    if "@" not in e or len(e) > 254 or any(c.isspace() for c in e):
        raise UserError("cloud_crypto.invalid_email", email=email)
    return e


def email_hash(email: str) -> str:
    """Document id of the address book entry: hex SHA-256 of the lowercase email."""
    return hashlib.sha256(norm_email(email).encode()).hexdigest()


# ---------------------------------------------------------------- password derivation
def hkdf(ikm: bytes, info: bytes, length: int = 32, salt: bytes = b"") -> bytes:
    """HKDF-SHA256 (RFC 5869)."""
    prk = hmac.new(salt or b"\0" * 32, ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def derive(password: str, email: str, params: dict | None = None) -> tuple[str, bytes]:
    """(auth_secret, wrap_key) for a password. auth_secret is the Firebase password (base64url, 43 chars)."""
    from argon2.low_level import Type, hash_secret_raw
    if not password:
        raise UserError("cloud_crypto.password_missing")
    p = params or KDF_VERSIONS[KDF_CURRENT]
    if p.get("alg") != "argon2id":
        raise UserError("cloud_crypto.unknown_kdf", alg=p.get('alg'))
    salt = hashlib.sha256(norm_email(email).encode()).digest()
    master = hash_secret_raw(password.encode("utf-8"), salt, time_cost=int(p["t"]), memory_cost=int(p["m"]),
                             parallelism=int(p["p"]), hash_len=32, type=Type.ID)
    auth = hkdf(master, b"fundus-cloud auth v1")
    wrap = hkdf(master, b"fundus-cloud wrap v1")
    return base64.urlsafe_b64encode(auth).decode().rstrip("="), wrap


# ---------------------------------------------------------------- identity
def new_identity(pq: bool = True) -> dict:
    """Fresh key pairs (private parts as base64). Since 0.3.5 with the post-quantum pairs (ML-KEM-768, ML-DSA-65)."""
    box, sign = PrivateKey.generate(), SigningKey.generate()
    pub = {"box_pk": b64(bytes(box.public_key)), "sign_pk": b64(bytes(sign.verify_key))}
    ident = {"box_sk": b64(bytes(box)), "sign_seed": b64(bytes(sign)), **pub, "fingerprint": fingerprint(pub["box_pk"], pub["sign_pk"])}
    return add_pq(ident) if pq else ident


def add_pq(ident: dict, keys: dict | None = None) -> dict:
    """ident with post-quantum keys (new ones unless keys given) and the version-2 fingerprint over all four keys."""
    from fundus import pq_crypto
    k = keys or pq_crypto.new_pq_keys()
    out = {**ident, **{n: k[n] for n in ("kem_sk", "kem_pk", "dsa_seed", "dsa_pk")}}
    out["fingerprint_pq"] = pq_crypto.fingerprint2(out["box_pk"], out["sign_pk"], out["kem_pk"], out["dsa_pk"])
    return out


def public_part(ident: dict) -> dict:
    return {k: ident[k] for k in ("box_pk", "sign_pk", "fingerprint", "kem_pk", "dsa_pk", "fingerprint_pq") if k in ident}


def _secret_blob(ident: dict) -> bytes:
    return json.dumps({"box_sk": ident["box_sk"], "sign_seed": ident["sign_seed"]}, sort_keys=True).encode()


def _from_blob(blob: bytes) -> dict:
    d = json.loads(blob)
    box, sign = PrivateKey(unb64(d["box_sk"])), SigningKey(unb64(d["sign_seed"]))
    pub = {"box_pk": b64(bytes(box.public_key)), "sign_pk": b64(bytes(sign.verify_key))}
    return {**d, **pub, "fingerprint": fingerprint(pub["box_pk"], pub["sign_pk"])}


def wrap(ident: dict, key: bytes) -> str:
    """Private keys encrypted with a 32-byte key (secretbox: XSalsa20-Poly1305, random nonce), base64."""
    return b64(bytes(SecretBox(key).encrypt(_secret_blob(ident))))


def unwrap(blob: str, key: bytes) -> dict:
    try:
        return _from_blob(SecretBox(key).decrypt(unb64(blob)))
    except (NaclCryptoError, ValueError, KeyError) as e:
        raise CryptoUserError("cloud_crypto.unwrap_failed") from e


def new_recovery_code() -> str:
    """128 random bits as base32 in groups of four (shown once)."""
    raw = base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=")    # 26 characters
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def recovery_key(code: str) -> bytes:
    s = "".join(c for c in (code or "").upper() if c.isalnum())
    s = s.replace("0", "O").replace("1", "I").replace("8", "B")            # common misreadings (base32 has no 0/1/8)
    if len(s) != 26:
        raise UserError("cloud_crypto.recovery_code_length")
    try:
        raw = base64.b32decode(s + "=" * 6)
    except ValueError as e:
        raise UserError("cloud_crypto.recovery_code_invalid") from e
    return hkdf(raw, b"fundus-cloud recovery v1")


# ---------------------------------------------------------------- fingerprint
_words: list[str] | None = None


def words() -> list[str]:
    global _words
    if _words is None:
        w = [x.strip() for x in WORDS_FILE.read_text(encoding="utf-8").splitlines() if x.strip()]
        if len(w) != 256 or len({x.lower() for x in w}) != 256:
            raise UserRuntimeError("cloud_crypto.word_list")
        _words = w
    return _words


def fingerprint(box_pk: str, sign_pk: str) -> str:
    """Six words from SHA-256 over both public keys (48 bits) – compared by phone before 'Kontakt bestätigen'."""
    h = hashlib.sha256(b"fundus-cloud fingerprint v1\0" + unb64(box_pk) + unb64(sign_pk)).digest()
    w = words()
    return " ".join(w[b] for b in h[:6])


# ---------------------------------------------------------------- packages
def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def seal_key(key: bytes, box_pk: str) -> str:
    return b64(SealedBox(PublicKey(unb64(box_pk))).encrypt(key))


def open_key(sealed: str, ident: dict) -> bytes:
    try:
        return SealedBox(PrivateKey(unb64(ident["box_sk"]))).decrypt(unb64(sealed))
    except (NaclCryptoError, ValueError) as e:
        raise CryptoUserError("cloud_crypto.key_not_for_recipient") from e


def _pkg_seal_context(pid: str, uid: str) -> bytes:
    return f"fundus-pkg-v2|{pid}|{uid}".encode()


def stream_encrypt(fin, fout, key: bytes, ad: bytes, size: int, progress=None) -> None:
    """XChaCha20-Poly1305 secretstream over fin in CHUNK blocks: writes stream header + (u32 length | ciphertext)*."""
    state = sb.crypto_secretstream_xchacha20poly1305_state()
    fout.write(sb.crypto_secretstream_xchacha20poly1305_init_push(state, key))
    done = 0
    chunk = fin.read(CHUNK)
    while True:
        nxt = fin.read(CHUNK) if chunk else b""
        tag = (sb.crypto_secretstream_xchacha20poly1305_TAG_FINAL if not nxt
               else sb.crypto_secretstream_xchacha20poly1305_TAG_MESSAGE)
        ct = sb.crypto_secretstream_xchacha20poly1305_push(state, chunk, ad, tag)
        fout.write(struct.pack(">I", len(ct)) + ct)
        done += len(chunk)
        if progress:
            progress(done, size)
        if not nxt:
            break
        chunk = nxt


def stream_decrypt(fin, fout, key: bytes, ad: bytes, size: int | None, progress=None) -> str:
    """Counterpart of stream_encrypt (fin positioned at the stream header). Returns the hex SHA-256 of the plaintext;
    raises CryptoError on tampering, truncation or trailing data."""
    state = sb.crypto_secretstream_xchacha20poly1305_state()
    h = hashlib.sha256()
    done, final = 0, False
    sheader = fin.read(sb.crypto_secretstream_xchacha20poly1305_HEADERBYTES)
    try:
        sb.crypto_secretstream_xchacha20poly1305_init_pull(state, sheader, key)
    except Exception as e:                       # noqa: BLE001 – libsodium raises various types
        raise CryptoUserError("cloud_crypto.stream_header_invalid") from e
    while True:
        lb = fin.read(4)
        if not lb:
            break
        if final:
            raise CryptoUserError("cloud_crypto.data_after_last_block")
        (n,) = struct.unpack(">I", lb)
        if n > CHUNK + sb.crypto_secretstream_xchacha20poly1305_ABYTES:
            raise CryptoUserError("cloud_crypto.block_too_large")
        ct = fin.read(n)
        try:
            pt, tag = sb.crypto_secretstream_xchacha20poly1305_pull(state, ct, ad)
        except Exception as e:                   # noqa: BLE001
            raise CryptoUserError("cloud_crypto.block_altered") from e
        fout.write(pt)
        h.update(pt)
        done += len(pt)
        if progress:
            progress(done, size or done)
        final = tag == sb.crypto_secretstream_xchacha20poly1305_TAG_FINAL
    if not final:
        raise CryptoUserError("cloud_crypto.package_incomplete")
    if size is not None and done != size:
        raise CryptoUserError("cloud_crypto.checksum_mismatch")
    return h.hexdigest()


def encrypt_file(src, dst, header: dict, ident: dict, recipients: dict, progress=None) -> dict:
    """Encrypt src to dst. header: package id, sender uid/email, created … (sha256, size, fingerprint and recipients are
    added here). recipients: {uid: box_pk} (classic) or {uid: {box_pk, kem_pk}}. When the sender and EVERY recipient have
    post-quantum keys the package is format 2 (hybrid seal per recipient, Ed25519 + ML-DSA-65 signature); otherwise
    format 1 as before. Returns {"header", "signature", "sealed": {uid: sealed K}} (format 2: sealed K is a JSON string)."""
    from fundus import pq_crypto as pq
    src, dst = Path(src), Path(dst)
    size = src.stat().st_size
    pubs = {uid: (r if isinstance(r, dict) else {"box_pk": r}) for uid, r in recipients.items()}
    fmt = 2 if pq.has_pq(ident) and all(p.get("kem_pk") for p in pubs.values()) else 1
    hdr = {**header, "size": size, "sha256": sha256_file(src), "sender_fingerprint": ident["fingerprint"],
           "recipients": sorted(recipients), "chunk": CHUNK, "format": fmt}
    if fmt == 2:
        hdr["alg"] = {"kem": pq.KEM_ALG, "sig": pq.SIG_ALG}
    hbytes = _canon(hdr)
    if fmt == 2:
        sigobj = pq.sign(hbytes, ident, "package")
        sig = _canon(sigobj)
        prefix = MAGIC2 + struct.pack(">I", len(hbytes)) + hbytes + struct.pack(">I", len(sig)) + sig
    else:
        sig = SigningKey(unb64(ident["sign_seed"])).sign(hbytes).signature
        prefix = MAGIC + struct.pack(">I", len(hbytes)) + hbytes + sig
    key = sb.crypto_secretstream_xchacha20poly1305_keygen()
    ad = hashlib.sha256(hbytes).digest()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(prefix)
        stream_encrypt(fin, fout, key, ad, size, progress)
    pid = str(header.get("package_id") or "")
    if fmt == 2:
        sealed = {uid: json.dumps(pq.seal(key, p, _pkg_seal_context(pid, uid))) for uid, p in pubs.items()}
        signature = sig.decode()
    else:
        sealed = {uid: seal_key(key, p["box_pk"]) for uid, p in pubs.items()}
        signature = b64(sig)
    return {"header": hdr, "signature": signature, "sealed": sealed}


def read_header(path) -> tuple[dict, bytes, bytes]:
    """(header, header bytes, signature) of an encrypted package, without verifying. Format 1: signature = 64 raw bytes;
    format 2: signature = canonical JSON of the dual signature."""
    hdr, hbytes, sig, _ = _read_prefix(path)
    return hdr, hbytes, sig


def _read_prefix(path) -> tuple[dict, bytes, bytes, int]:
    with open(path, "rb") as f:
        magic = f.read(len(MAGIC))
        if magic not in (MAGIC, MAGIC2):
            raise CryptoUserError("cloud_crypto.not_a_package")
        (n,) = struct.unpack(">I", f.read(4))
        if n > 1 << 20:
            raise CryptoUserError("cloud_crypto.header_too_large")
        hbytes = f.read(n)
        if magic == MAGIC2:
            (m,) = struct.unpack(">I", f.read(4))
            if m > 1 << 16:
                raise CryptoUserError("cloud_crypto.signature_too_large")
            sig = f.read(m)
        else:
            sig = f.read(64)
        pos = f.tell()
    try:
        hdr = json.loads(hbytes)
    except ValueError as e:
        raise CryptoUserError("cloud_crypto.header_unreadable") from e
    if hdr.get("format", 1) != (2 if magic == MAGIC2 else 1):
        raise CryptoUserError("cloud_crypto.format_mismatch")
    return hdr, hbytes, sig, pos


def verify_header(hbytes: bytes, sig: bytes, sign_pk: str) -> None:
    try:
        VerifyKey(unb64(sign_pk)).verify(hbytes, sig)
    except (BadSignatureError, ValueError) as e:
        raise CryptoUserError("cloud_crypto.signature_invalid") from e


def decrypt_file(src, dst, ident: dict, sealed_key: str, sender, progress=None) -> dict:
    """Verify the header signature, decrypt src to dst, check size and SHA-256. Returns the header. sender: the sender's
    sign_pk (classic) or its public keys {sign_pk, dsa_pk?}. A sender with post-quantum keys must send format 2 – a format-1
    package from such a sender is refused (downgrade). On any failure dst is removed and CryptoError raised."""
    from fundus import pq_crypto as pq
    src, dst = Path(src), Path(dst)
    pub = sender if isinstance(sender, dict) else {"sign_pk": sender}
    hdr, hbytes, sig, pos = _read_prefix(src)
    fmt = hdr.get("format", 1)
    if fmt == 2:
        try:
            sigobj = json.loads(sig)
        except ValueError as e:
            raise CryptoUserError("cloud_crypto.signature_unreadable") from e
        pq.verify(hbytes, sigobj, pub, "package")
        try:
            sealed = json.loads(sealed_key)
        except (ValueError, TypeError) as e:
            raise CryptoUserError("cloud_crypto.key_unreadable") from e
        key = pq.open_sealed(sealed, ident, _pkg_seal_context(str(hdr.get("package_id") or ""), str(ident.get("uid") or "")))
    else:
        if pub.get("dsa_pk"):
            raise CryptoUserError("cloud_crypto.downgrade")
        verify_header(hbytes, sig, pub["sign_pk"])
        key = open_key(sealed_key, ident)
    ad = hashlib.sha256(hbytes).digest()
    try:
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            fin.seek(pos)
            sha = stream_decrypt(fin, fout, key, ad, hdr.get("size"), progress)
        if sha != hdr.get("sha256"):
            raise CryptoUserError("cloud_crypto.checksum_mismatch")
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return hdr


def write_private(path, data: dict) -> None:
    """JSON file readable only by the owner (0600), written atomically."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
