"""Cryptography for shared projects (Fundus 0.3.5, CONCEPT §6). Nothing here touches the network.

- Project key: 32 random bytes per team and epoch. Sealed for every member with the hybrid post-quantum seal
  (pq_crypto.seal, context "fundus-team-v1|team|epoch|uid"). Removing a member starts a new epoch with a new key.
- Version file: one encrypted file per checked-in version of a slide/deck/set (a zip with image, HTML, script and small
  source references). Key = HKDF(project key, "version|team|gid|n"); XChaCha20-Poly1305 secretstream like packages; the
  header (team, gid, version, epoch, author, size, sha256 …) carries the author's dual signature (Ed25519 + ML-DSA-65)
  and is bound to every chunk as associated data.
- Metadata (title, set, order, sha of the plaintext): SecretBox with HKDF(project key, "meta|team|gid").
- Register head: the author signs (team, gid, version, path, size, epoch, at) – other members verify before they load.

File format (.bin):  MAGIC | u32 header length | header JSON | u32 signature length | signature JSON | stream
"""
from __future__ import annotations

import hashlib
import json
import secrets
import struct
from pathlib import Path

from nacl.exceptions import CryptoError as NaclCryptoError
from nacl.secret import SecretBox

from fundus import cloud_crypto as cc
from fundus import pq_crypto as pq
from fundus.cloud_crypto import CryptoError, CryptoUserError, b64, hkdf, unb64
from fundus.i18n import UserError

MAGIC = b"FUNDUSTEAM1\n"
FORMAT = 1


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def new_project_key() -> bytes:
    return secrets.token_bytes(32)


def new_team_id() -> str:
    return secrets.token_urlsafe(16)


# ---------------------------------------------------------------- project key per member
def _key_context(team: str, epoch: int, uid: str) -> bytes:
    return f"fundus-team-v1|{team}|{int(epoch)}|{uid}".encode()


def seal_project_key(key: bytes, member: dict, team: str, epoch: int) -> str:
    """member: {uid, box_pk, kem_pk}. Returns the seal as JSON string (stored in cloud_teams/{team}.keys[uid][epoch])."""
    if not member.get("kem_pk") or not member.get("box_pk"):
        raise CryptoUserError("team_crypto.member_no_pq", uid=member.get('uid'))
    if len(key) != 32:
        raise UserError("team_crypto.project_key_length")
    return json.dumps(pq.seal(key, member, _key_context(team, epoch, member["uid"])))


def open_project_key(sealed: str, ident: dict, team: str, epoch: int) -> bytes:
    try:
        obj = json.loads(sealed)
    except (ValueError, TypeError) as e:
        raise CryptoUserError("team_crypto.project_key_unreadable") from e
    key = pq.open_sealed(obj, ident, _key_context(team, epoch, ident["uid"]))
    if len(key) != 32:
        raise CryptoUserError("team_crypto.project_key_wrong_length")
    return key


# ---------------------------------------------------------------- metadata
def _meta_key(key: bytes, team: str, gid: str) -> bytes:
    return hkdf(key, f"meta|{team}|{gid}".encode())


def encrypt_meta(key: bytes, team: str, gid: str, obj: dict) -> str:
    return b64(bytes(SecretBox(_meta_key(key, team, gid)).encrypt(_canon(obj))))


def decrypt_meta(key: bytes, team: str, gid: str, blob: str) -> dict:
    try:
        return json.loads(SecretBox(_meta_key(key, team, gid)).decrypt(unb64(blob)))
    except (NaclCryptoError, ValueError, TypeError) as e:
        raise CryptoUserError("team_crypto.meta_undecryptable") from e


# ---------------------------------------------------------------- versions
def _version_key(key: bytes, team: str, gid: str, version: int) -> bytes:
    return hkdf(key, f"version|{team}|{gid}|{int(version)}".encode())


def encrypt_version(src, dst, key: bytes, ident: dict, *, team: str, gid: str, version: int, epoch: int, kind: str,
                    extra: dict | None = None) -> dict:
    """Encrypt the plain version file src to dst. Returns the signed header (with size and sha256 of the plaintext)."""
    if not pq.has_pq(ident):
        raise CryptoUserError("team_crypto.own_pq_missing")
    src, dst = Path(src), Path(dst)
    size = src.stat().st_size
    hdr = {"t": "fundus-team-version", "format": FORMAT, "team": team, "gid": gid, "version": int(version),
           "epoch": int(epoch), "kind": kind, "author_uid": ident["uid"], "size": size, "sha256": cc.sha256_file(src),
           "alg": {"kem": pq.KEM_ALG, "sig": pq.SIG_ALG}, **(extra or {})}
    hbytes = _canon(hdr)
    sig = _canon(pq.sign(hbytes, ident, "team-version"))
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(MAGIC + struct.pack(">I", len(hbytes)) + hbytes + struct.pack(">I", len(sig)) + sig)
        cc.stream_encrypt(fin, fout, _version_key(key, team, gid, version), hashlib.sha256(hbytes).digest(), size)
    return hdr


def read_version_header(path) -> tuple[dict, bytes, dict, int]:
    with open(path, "rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise CryptoUserError("team_crypto.not_a_version")
        (n,) = struct.unpack(">I", f.read(4))
        if n > 1 << 20:
            raise CryptoUserError("team_crypto.header_too_large")
        hbytes = f.read(n)
        (m,) = struct.unpack(">I", f.read(4))
        if m > 1 << 16:
            raise CryptoUserError("team_crypto.signature_too_large")
        sbytes = f.read(m)
        pos = f.tell()
    try:
        return json.loads(hbytes), hbytes, json.loads(sbytes), pos
    except ValueError as e:
        raise CryptoUserError("team_crypto.header_unreadable") from e


def decrypt_version(src, dst, key: bytes, author: dict, *, team: str, gid: str, version: int, epoch: int) -> dict:
    """Verify (dual signature of author {uid, sign_pk, dsa_pk}; team, gid, version, epoch as expected from the register)
    and decrypt. On any failure dst is removed and CryptoError raised."""
    src, dst = Path(src), Path(dst)
    hdr, hbytes, sig, pos = read_version_header(src)
    pq.verify(hbytes, sig, author, "team-version")
    want = {"team": team, "gid": gid, "version": int(version), "epoch": int(epoch), "author_uid": author["uid"]}
    got = {k: hdr.get(k) for k in want}
    if got != want or hdr.get("format") != FORMAT or hdr.get("t") != "fundus-team-version":
        raise CryptoUserError("team_crypto.header_mismatch", want=want, got=got)
    try:
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            fin.seek(pos)
            sha = cc.stream_decrypt(fin, fout, _version_key(key, team, gid, version), hashlib.sha256(hbytes).digest(),
                                    hdr.get("size"))
        if sha != hdr.get("sha256"):
            raise CryptoUserError("team_crypto.checksum_mismatch")
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return hdr


# ---------------------------------------------------------------- register head and invitations
def head_payload(team: str, gid: str, head: dict) -> bytes:
    return _canon({"t": "fundus-team-head", "team": team, "gid": gid,
                   **{k: head.get(k) for k in ("version", "path", "size", "epoch", "author_uid", "at", "kind")}})


def sign_head(team: str, gid: str, head: dict, ident: dict) -> str:
    return json.dumps(pq.sign(head_payload(team, gid, head), ident, "team-head"))


def verify_head(team: str, gid: str, head: dict, author: dict) -> None:
    try:
        sig = json.loads(head.get("sig") or "")
    except ValueError as e:
        raise CryptoUserError("team_crypto.head_unsigned") from e
    if head.get("author_uid") != author.get("uid"):
        raise CryptoUserError("team_crypto.head_author")
    pq.verify(head_payload(team, gid, head), sig, author, "team-head")


def invite_payload(team: str, inviter_uid: str, invitee_uid: str, epoch: int, project_title: str | None) -> bytes:
    return _canon({"t": "fundus-team-invite", "team": team, "from": inviter_uid, "to": invitee_uid, "epoch": int(epoch),
                   "title": project_title})


def sign_invite(team, inviter_ident, invitee_uid, epoch, project_title) -> str:
    return json.dumps(pq.sign(invite_payload(team, inviter_ident["uid"], invitee_uid, epoch, project_title), inviter_ident,
                              "team-invite"))


def verify_invite(team, inviter: dict, invitee_uid, epoch, project_title, sig: str) -> None:
    try:
        obj = json.loads(sig or "")
    except ValueError as e:
        raise CryptoUserError("team_crypto.invitation_unsigned") from e
    pq.verify(invite_payload(team, inviter["uid"], invitee_uid, epoch, project_title), obj, inviter, "team-invite")


def members_payload(team: str, epoch: int, members: list[str], owner_uid: str) -> bytes:
    return _canon({"t": "fundus-team-members", "team": team, "epoch": int(epoch), "members": sorted(members), "owner": owner_uid})


def sign_members(team, epoch, members, owner_ident) -> str:
    """The owner signs the member list of every epoch (epoch changes, CONCEPT §6)."""
    return json.dumps(pq.sign(members_payload(team, epoch, members, owner_ident["uid"]), owner_ident, "team-members"))


def verify_members(team, epoch, members, owner: dict, sig: str) -> None:
    try:
        obj = json.loads(sig or "")
    except ValueError as e:
        raise CryptoUserError("team_crypto.members_unsigned") from e
    pq.verify(members_payload(team, epoch, members, owner["uid"]), obj, owner, "team-members")
