"""Hybrid post-quantum cryptography for Fundus Cloud (0.3.5). Nothing here touches the network.

Why hybrid: the asymmetric parts of Fundus Cloud (X25519, Ed25519) could be broken by a future quantum computer
("harvest now, decrypt later"). Every key exchange therefore combines X25519 with ML-KEM-768 (FIPS 203) and every
signature combines Ed25519 with ML-DSA-65 (FIPS 204). An attacker has to break both. Pattern as Signal PQXDH / X-Wing.
The symmetric parts (XChaCha20-Poly1305, 256-bit keys, HKDF-SHA256, Argon2id) are already quantum-safe.

- Keys: ML-KEM-768 and ML-DSA-65 key pairs are stored as their seeds (64 resp. 32 bytes, FIPS 203/204 seed format).
- Seal (hybrid KEM): ephemeral X25519 + ML-KEM encapsulation to the recipient; the two shared secrets are combined with
  HKDF-SHA256 over a transcript that binds the context, both public keys of the recipient and both ciphertexts; the
  payload (a 32-byte key) is wrapped with XChaCha20-Poly1305 (IETF AEAD), the context as associated data.
- Sign (dual): Ed25519 over the message and ML-DSA-65 over the message with a context string; a signature is valid only
  when BOTH verify.
- PQ binding: the new public keys are signed with the account's existing Ed25519 key, so contacts whose classic
  fingerprint was compared take them over without a new comparison.
- PQ secret storage (format 2, 0.3.7.2): the PQ seeds are wrapped with XChaCha20-Poly1305 under a subkey of the
  password-derived wrap_key (HKDF info "fundus-cloud pq wrap v2"), the account uid bound as associated data; stored as
  cloud_users.wrapped_pq_pw = "v2:" + base64(nonce ‖ ciphertext). Previous ML-KEM secrets (after a rotation) travel in the
  same blob as kem_sk_prev, so seals made to an older ML-KEM key (team epoch keys, packages in flight) still open.
  Format 1 (0.3.5–0.3.7.1, field wrapped_pq) wrapped the seeds under a key derived from the X25519 secret key – a quantum
  attacker who recovers that scalar from the public box_pk would have unwrapped the PQ seeds too, so the hybrid scheme
  collapsed to the classic one (security finding M3). Format 1 is only read (to rotate away from it), never written.
"""
from __future__ import annotations

import hashlib
import json
import secrets

import nacl.bindings as sb
from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem
from cryptography.exceptions import InvalidSignature
from nacl.exceptions import BadSignatureError, CryptoError as NaclCryptoError
from nacl.public import PrivateKey
from nacl.secret import SecretBox
from nacl.signing import SigningKey, VerifyKey

from fundus.cloud_crypto import CryptoError, CryptoUserError, b64, hkdf, unb64, words
from fundus.i18n import UserError

SEAL_VERSION = 2               # 1 = classic SealedBox (cloud_crypto.seal_key), 2 = hybrid X25519 + ML-KEM-768
SIG_ALG = "ed25519+mldsa65"
KEM_ALG = "x25519+mlkem768"
_SEAL_LABEL = b"fundus-hybrid-seal-v2\0"
_SIG_LABEL = b"fundus-hybrid-sig-v2"


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _lp(b: bytes) -> bytes:
    """Length-prefixed field for transcripts (no ambiguity between adjacent fields)."""
    return len(b).to_bytes(4, "big") + b


# ---------------------------------------------------------------- keys
def new_pq_keys() -> dict:
    """Fresh ML-KEM-768 and ML-DSA-65 key pairs: {kem_sk, kem_pk, dsa_seed, dsa_pk} (base64)."""
    kem = mlkem.MLKEM768PrivateKey.generate()
    dsa = mldsa.MLDSA65PrivateKey.generate()
    return {"kem_sk": b64(kem.private_bytes_raw()), "kem_pk": b64(kem.public_key().public_bytes_raw()),
            "dsa_seed": b64(dsa.private_bytes_raw()), "dsa_pk": b64(dsa.public_key().public_bytes_raw())}


def pq_public_from_secret(kem_sk: str, dsa_seed: str) -> dict:
    kem = mlkem.MLKEM768PrivateKey.from_seed_bytes(unb64(kem_sk))
    dsa = mldsa.MLDSA65PrivateKey.from_seed_bytes(unb64(dsa_seed))
    return {"kem_pk": b64(kem.public_key().public_bytes_raw()), "dsa_pk": b64(dsa.public_key().public_bytes_raw())}


def has_pq(d: dict | None) -> bool:
    return bool(d and d.get("kem_pk") and d.get("dsa_pk"))


def fingerprint2(box_pk: str, sign_pk: str, kem_pk: str, dsa_pk: str) -> str:
    """Six words over all four public keys (fingerprint version 2, compared by phone by new contacts)."""
    h = hashlib.sha256(b"fundus-cloud fingerprint v2\0" + b"".join(_lp(unb64(k)) for k in (box_pk, sign_pk, kem_pk, dsa_pk))).digest()
    w = words()
    return " ".join(w[b] for b in h[:6])


# ---------------------------------------------------------------- PQ secret storage
PQ_WRAP_PREFIX = "v2:"
_PQ_WRAP_LABEL = b"fundus-pq-v2"
MAX_PREV_KEM = 4               # older ML-KEM secrets kept for opening old seals (rotations are rare)


def _pq_wrap_key_v2(wrap_key: bytes) -> bytes:
    if not isinstance(wrap_key, (bytes, bytearray)) or len(wrap_key) != 32:
        raise UserError("pq_crypto.wrap_key_length")
    return hkdf(bytes(wrap_key), b"fundus-cloud pq wrap v2")


def _pq_wrap_ad(uid: str) -> bytes:
    return _lp(_PQ_WRAP_LABEL) + _lp((uid or "").encode())


def prev_kem(ident: dict) -> list[str]:
    """The older ML-KEM secrets of an identity (newest first, at most MAX_PREV_KEM, never the current one)."""
    cur = ident.get("kem_sk")
    out = []
    for k in ident.get("kem_sk_prev") or []:
        if isinstance(k, str) and k and k != cur and k not in out:
            out.append(k)
    return out[:MAX_PREV_KEM]


def wrap_pq_pw(ident: dict, wrap_key: bytes, uid: str) -> str:
    """Format 2: the PQ seeds (+ older ML-KEM secrets) under a subkey of the password-derived wrap_key, uid as AD."""
    d = {"kem_sk": ident["kem_sk"], "dsa_seed": ident["dsa_seed"]}
    if prev_kem(ident):
        d["kem_sk_prev"] = prev_kem(ident)
    nonce = secrets.token_bytes(24)
    ct = sb.crypto_aead_xchacha20poly1305_ietf_encrypt(_canon(d), _pq_wrap_ad(uid), nonce, _pq_wrap_key_v2(wrap_key))
    return PQ_WRAP_PREFIX + b64(nonce + ct)


def unwrap_pq_pw(blob: str, wrap_key: bytes, uid: str) -> dict:
    """{kem_sk, kem_pk, dsa_seed, dsa_pk[, kem_sk_prev]} from wrap_pq_pw output. Wrong password/uid → CryptoError."""
    try:
        if not isinstance(blob, str) or not blob.startswith(PQ_WRAP_PREFIX):
            raise CryptoUserError("pq_crypto.unknown_key_format")
        raw = unb64(blob[len(PQ_WRAP_PREFIX):])
        if len(raw) < 24 + 16:
            raise CryptoUserError("pq_crypto.keys_damaged")
        d = json.loads(sb.crypto_aead_xchacha20poly1305_ietf_decrypt(raw[24:], _pq_wrap_ad(uid), raw[:24],
                                                                     _pq_wrap_key_v2(wrap_key)))
        out = {"kem_sk": d["kem_sk"], "dsa_seed": d["dsa_seed"], **pq_public_from_secret(d["kem_sk"], d["dsa_seed"])}
        if d.get("kem_sk_prev"):
            out["kem_sk_prev"] = [k for k in d["kem_sk_prev"] if isinstance(k, str)][:MAX_PREV_KEM]
        return out
    except CryptoError:
        raise
    except Exception as e:                      # noqa: BLE001 – libsodium/JSON/key parsing raise various types
        raise CryptoUserError("pq_crypto.unwrap_failed_password") from e


def _legacy_wrap_key(box_sk: str) -> bytes:
    return hkdf(unb64(box_sk), b"fundus-cloud pq wrap v1")


def legacy_wrap_pq(ident: dict) -> str:
    """Format 1 (0.3.5–0.3.7.1, insecure, see module doc). Only for tests that simulate an old account – never written."""
    blob = _canon({"kem_sk": ident["kem_sk"], "dsa_seed": ident["dsa_seed"]})
    return b64(bytes(SecretBox(_legacy_wrap_key(ident["box_sk"])).encrypt(blob)))


def legacy_unwrap_pq(blob: str, box_sk: str) -> dict:
    """{kem_sk, kem_pk, dsa_seed, dsa_pk} from a format-1 wrapped_pq – read once, then the keys are rotated."""
    try:
        d = json.loads(SecretBox(_legacy_wrap_key(box_sk)).decrypt(unb64(blob)))
        return {"kem_sk": d["kem_sk"], "dsa_seed": d["dsa_seed"], **pq_public_from_secret(d["kem_sk"], d["dsa_seed"])}
    except (NaclCryptoError, ValueError, KeyError) as e:
        raise CryptoUserError("pq_crypto.unwrap_failed") from e


def binding_payload(uid: str, box_pk: str, sign_pk: str, kem_pk: str, dsa_pk: str) -> bytes:
    return _canon({"t": "fundus-pq-binding-v1", "uid": uid, "box_pk": box_pk, "sign_pk": sign_pk, "kem_pk": kem_pk,
                   "dsa_pk": dsa_pk})


def make_binding(ident: dict, uid: str) -> str:
    """Ed25519 signature (existing classic key) over the four public keys and the uid; plus ML-DSA self-signature so the
    PQ key proves possession. Returned as JSON string {ed, ml}."""
    msg = binding_payload(uid, ident["box_pk"], ident["sign_pk"], ident["kem_pk"], ident["dsa_pk"])
    return json.dumps(sign(msg, ident, "binding"))


def verify_binding(uid: str, pub: dict) -> None:
    """Raise CryptoError unless pub['pq_binding'] is a valid dual signature by pub's sign_pk/dsa_pk over its four keys."""
    if not has_pq(pub) or not pub.get("pq_binding"):
        raise CryptoUserError("pq_crypto.keys_missing_or_unsigned")
    try:
        sig = json.loads(pub["pq_binding"])
    except (ValueError, TypeError) as e:
        raise CryptoUserError("pq_crypto.binding_unreadable") from e
    verify(binding_payload(uid, pub["box_pk"], pub["sign_pk"], pub["kem_pk"], pub["dsa_pk"]), sig, pub, "binding")


# ---------------------------------------------------------------- hybrid seal (KEM)
def seal(payload: bytes, recipient: dict, context: bytes) -> dict:
    """Seal a short secret (≤ 64 bytes, normally a 32-byte key) to recipient {box_pk, kem_pk}. context binds the use
    (e.g. b"team|<id>|<epoch>|<uid>"). Returns {v, alg, epk, ct, nonce, box} (base64)."""
    if len(payload) > 64:
        raise UserError("pq_crypto.seal_short_only")
    rx = unb64(recipient["box_pk"])
    rk = unb64(recipient["kem_pk"])
    esk = PrivateKey.generate()
    epk = bytes(esk.public_key)
    x_ss = sb.crypto_scalarmult(bytes(esk), rx)
    k_ss, ct = mlkem.MLKEM768PublicKey.from_public_bytes(rk).encapsulate()
    key = _seal_key(x_ss, k_ss, context, epk, ct, rx, rk)
    nonce = secrets.token_bytes(24)
    box = sb.crypto_aead_xchacha20poly1305_ietf_encrypt(payload, _lp(_SEAL_LABEL) + _lp(context), nonce, key)
    return {"v": SEAL_VERSION, "alg": KEM_ALG, "epk": b64(epk), "ct": b64(ct), "nonce": b64(nonce), "box": b64(box)}


def _seal_key(x_ss, k_ss, context, epk, ct, rx, rk) -> bytes:
    if x_ss == b"\0" * 32:
        raise CryptoUserError("pq_crypto.x25519_invalid")
    transcript = b"".join(_lp(p) for p in (_SEAL_LABEL, context, epk, ct, rx, rk))
    return hkdf(x_ss + k_ss, transcript, 32, salt=hashlib.sha256(_SEAL_LABEL).digest())


def open_sealed(sealed: dict, ident: dict, context: bytes) -> bytes:
    """Open a hybrid seal with the own identity (box_sk, kem_sk). Raises CryptoError on any mismatch.
    After a PQ key rotation, seals made to an older ML-KEM key (team epoch keys sealed before, packages in flight, senders
    with a stale contact row) are opened with the older secrets in ident['kem_sk_prev'] – the transcript binds the ML-KEM
    public key, so a wrong key always fails the AEAD and the next one is tried."""
    if not isinstance(sealed, dict) or sealed.get("v") != SEAL_VERSION or sealed.get("alg") != KEM_ALG:
        raise CryptoUserError("pq_crypto.seal_format")
    err = None
    for kem_sk in [ident.get("kem_sk")] + prev_kem(ident):
        try:
            return _open_with(sealed, ident["box_sk"], kem_sk, context)
        except CryptoError as e:
            err = err or e
    raise err or CryptoUserError("pq_crypto.seal_invalid")


def _open_with(sealed: dict, box_sk: str, kem_sk: str, context: bytes) -> bytes:
    try:
        sk = PrivateKey(unb64(box_sk))
        kem = mlkem.MLKEM768PrivateKey.from_seed_bytes(unb64(kem_sk))
        epk, ct = unb64(sealed["epk"]), unb64(sealed["ct"])
        if len(epk) != 32 or len(ct) != 1088:
            raise CryptoUserError("pq_crypto.seal_damaged")
        x_ss = sb.crypto_scalarmult(bytes(sk), epk)
        k_ss = kem.decapsulate(ct)        # implicit rejection: wrong ct gives a random secret → AEAD fails below
        rx, rk = bytes(sk.public_key), kem.public_key().public_bytes_raw()
        key = _seal_key(x_ss, k_ss, context, epk, ct, rx, rk)
        return sb.crypto_aead_xchacha20poly1305_ietf_decrypt(unb64(sealed["box"]), _lp(_SEAL_LABEL) + _lp(context),
                                                              unb64(sealed["nonce"]), key)
    except CryptoError:
        raise
    except (NaclCryptoError, ValueError, KeyError, TypeError) as e:
        raise CryptoUserError("pq_crypto.seal_not_for_recipient") from e
    except Exception as e:                      # noqa: BLE001 – libsodium/OpenSSL raise various types
        raise CryptoUserError("pq_crypto.seal_invalid") from e


# ---------------------------------------------------------------- dual signatures
def _ctx(context: str) -> bytes:
    c = (_SIG_LABEL.decode() + "|" + context).encode()
    if len(c) > 255:
        raise UserError("pq_crypto.context_too_long")
    return c


def sign(message: bytes, ident: dict, context: str) -> dict:
    """{alg, ed, ml}: Ed25519 over (context ‖ message), ML-DSA-65 over message with the FIPS 204 context string."""
    c = _ctx(context)
    ed = SigningKey(unb64(ident["sign_seed"])).sign(_lp(c) + message).signature
    ml = mldsa.MLDSA65PrivateKey.from_seed_bytes(unb64(ident["dsa_seed"])).sign(message, c)
    return {"alg": SIG_ALG, "ed": b64(ed), "ml": b64(ml)}


def verify(message: bytes, sig: dict, pub: dict, context: str) -> None:
    """Raise CryptoError unless BOTH signatures are valid for pub {sign_pk, dsa_pk}."""
    if not isinstance(sig, dict) or sig.get("alg") != SIG_ALG or not sig.get("ed") or not sig.get("ml"):
        raise CryptoUserError("pq_crypto.signature_incomplete")
    if not pub.get("dsa_pk"):
        raise CryptoUserError("pq_crypto.sender_key_missing")
    c = _ctx(context)
    try:
        VerifyKey(unb64(pub["sign_pk"])).verify(_lp(c) + message, unb64(sig["ed"]))
    except (BadSignatureError, ValueError) as e:
        raise CryptoUserError("pq_crypto.ed25519_invalid") from e
    try:
        mldsa.MLDSA65PublicKey.from_public_bytes(unb64(pub["dsa_pk"])).verify(unb64(sig["ml"]), message, c)
    except (InvalidSignature, ValueError) as e:
        raise CryptoUserError("pq_crypto.mldsa_invalid") from e
