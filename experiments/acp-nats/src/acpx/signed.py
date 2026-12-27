"""Only a signed start and a signed prompt count (ADR-034 points 5 and 6).

Two kinds, kept here only (`choirbus.signedobj.APPROVAL_SCHEMAS` stays untouched):

- `acp-start`: `host`, `session`, `template`, `use` (`prompt`), `cwd`, `signer`, `key`, `iat`, `exp`,
  `nonce`. Its envelope is the body of the control request.
- `acp-prompt`: `host`, `session`, `acp_session` (the `sessionId` the agent gave this tunnel), `start`
  (the nonce of the signed start that opened the current epoch), `seq` (above the session's last),
  `digest` (SHA-256 hex of the canonical bytes of `params` without `_meta["choirbus/signed"]`, see
  `methods.unsigned_params`), `signer`, `key`, `iat`, `exp`, `nonce`. Its envelope travels as text in
  `params._meta["choirbus/signed"]`; `Gate.rewrite` strips it before forwarding.

The envelope is ADR-022's form, `{"v":1,"kind":"envelope","object":<b64u>,"proofs":{"signature":<b64u>}}`,
in canonical bytes; the signature is ECDSA P-256 with SHA-256, raw r||s, over the object's bytes, by a key
whose id (`key`: b64u(SHA-256(SPKI))) is pinned for `signer` in the `--signer-file`. In the trial one such
key stands in for both the start's passkey gesture and the session key.

The checks run in the plan's order: envelope (size, strict parse), kind, schema, the bindings against the
host's own facts and the digest against the frame, the times by the host's clock, the pinned key, the
signature, `seq`, and the nonce last, so a refused word spends none. A refused start answers
`{"ok":false,"error":"refused","rule":...}`; a refused prompt the JSON-RPC error -32010 (-32011 for
`nonce-unfinished`) with `data.rule`. Each refusal logs one JSON line: the kind, the rule, the session,
the key id and the first 8 characters of the nonce, never content.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import stat
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from choirbus.approvals import key_id
from choirbus.signedobj import (
    APPROVAL_LIFE,
    INT_MAX,
    MAX_OBJECT_BYTES,
    SKEW_SEC,
    V,
    SignedObjectError,
    canonical,
    loads,
    unb64u,
)
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from .methods import PASS, REFUSED, SIGNED_META, UNFINISHED, Verdict, error_reply, id_key, log_line, unsigned_params
from .nonces import NonceStore

LIFE = APPROVAL_LIFE  # 600 s: exp - iat at most
SESSION_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")  # the tunnel's session id; its form is 3znh's to fix
SIGNER_FILE_MAX = 64 * 1024

Check = Callable[[Any], None]

# --- the schema checks: copied from choirbus.signedobj (private there), trimmed -------------------

_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})


def _bad(text: str) -> SignedObjectError:
    return SignedObjectError("schema", text)


def _int(lo: int = 0, hi: int = INT_MAX) -> Check:
    def check(v: Any) -> None:
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise _bad(f"an integer from {lo} to {hi} is needed")
    return check


def _str(maxlen: int, minlen: int = 1) -> Check:
    def check(v: Any) -> None:
        if not isinstance(v, str) or not minlen <= len(v) <= maxlen:
            raise _bad(f"a text of {minlen} to {maxlen} characters is needed")
        if any(unicodedata.category(c) in _REFUSED_CATEGORIES for c in v):
            raise _bad("a control, format, line-separator or unpaired surrogate character")
    return check


def _bytes(n: int) -> Check:
    def check(v: Any) -> None:
        if len(unb64u(v)) != n:
            raise _bad("a byte string of the wrong length")
    return check


def _hex64(v: Any) -> None:
    if not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v):
        raise _bad("a SHA-256 digest in 64 lower-case hex characters is needed")


def _enum(*values: str) -> Check:
    def check(v: Any) -> None:
        if not isinstance(v, str) or v not in values:
            raise _bad(f"one of {', '.join(values)} is needed")
    return check


def _session(v: Any) -> None:
    if not isinstance(v, str) or not SESSION_RE.fullmatch(v):
        raise _bad("a session id is needed")


def _abspath(v: Any) -> None:
    _str(4096)(v)
    if not v.startswith("/") or os.path.normpath(v) != v or v.startswith("//"):
        raise _bad("an absolute, normalized path is needed")


def _fit(v: dict[str, Any], schema: Mapping[str, Check]) -> None:
    if (extra := set(v) - set(schema)):
        raise _bad(f"a key the kind does not have: {sorted(extra)[0]}")
    if (missing := set(schema) - set(v)):
        raise _bad(f"a key is missing: {sorted(missing)[0]}")
    for k, check in schema.items():
        check(v[k])


_COMMON: dict[str, Check] = {"host": _str(128), "session": _session, "signer": _str(128), "key": _bytes(32),
                             "iat": _int(), "exp": _int(), "nonce": _bytes(16)}
SCHEMAS: dict[str, dict[str, Check]] = {
    "acp-start": {**_COMMON, "template": _str(64), "use": _enum("prompt"), "cwd": _abspath},
    "acp-prompt": {**_COMMON, "acp_session": _str(128), "start": _bytes(16), "seq": _int(1),
                   "digest": _hex64},
}


# --- the session's context -----------------------------------------------------------------------

@dataclass
class SessionContext:
    """What the host knows of itself and this tunnel. `templates`: name -> root directory; `signers`:
    anchor -> the SPKIs pinned for it (`load_signers`). The rest the checks and `methods.Gate` fill in."""
    host: str
    session: str
    templates: Mapping[str, str]
    signers: Mapping[str, tuple[bytes, ...]]
    nonces: NonceStore
    clock: Callable[[], float] = time.time
    log: Callable[[dict[str, Any]], None] = log_line
    start_nonce: str | None = None
    template: str | None = None
    cwd: str | None = None
    last_seq: int = 0
    acp_sessions: set[str] = field(default_factory=set)
    prompt_nonces: dict[str, str] = field(default_factory=dict)  # id of a forwarded prompt -> its nonce


# --- the envelope and the object -----------------------------------------------------------------

@dataclass(frozen=True)
class Signed:
    kind: str
    obj: dict[str, Any]
    raw: bytes
    signature: bytes


def parse_object(raw: bytes) -> tuple[str, dict[str, Any]]:
    """(kind, object) of an object's bytes: strict, canonical, exactly its kind's keys."""
    obj = loads(raw)
    if not isinstance(obj, dict):
        raise _bad("an object is needed")
    if obj.get("v") != V or isinstance(obj.get("v"), bool):
        raise SignedObjectError("version", "an unknown v")
    kind = obj.get("kind")
    if not isinstance(kind, str) or kind not in SCHEMAS:
        raise SignedObjectError("kind", "an unknown kind")
    _fit({k: v for k, v in obj.items() if k not in ("v", "kind")}, SCHEMAS[kind])
    if canonical(obj) != bytes(raw):
        raise SignedObjectError("not-canonical", "the object is not in canonical bytes")
    return kind, obj


def parse_envelope(raw: bytes) -> Signed:
    """The envelope, strictly (after `choirbus.approvals.parse_envelope`, with this trial's one proof)."""
    env = loads(raw, MAX_OBJECT_BYTES)
    if not isinstance(env, dict) or set(env) != {"v", "kind", "object", "proofs"} \
            or env["v"] != V or isinstance(env["v"], bool) or env["kind"] != "envelope":
        raise SignedObjectError("envelope", "not an envelope of v 1")
    if canonical(env) != bytes(raw):
        raise SignedObjectError("not-canonical", "the envelope is not in canonical bytes")
    obj_raw = unb64u(env["object"])
    kind, obj = parse_object(obj_raw)
    proofs = env["proofs"]
    if not isinstance(proofs, dict) or set(proofs) != {"signature"}:
        raise SignedObjectError("proof", "the proofs are exactly a signature")
    signature = unb64u(proofs["signature"])
    return Signed(kind, obj, obj_raw, signature)


def _envelope_bytes(envelope: Any) -> bytes:
    if isinstance(envelope, str) and envelope:
        return envelope.encode("utf-8")
    if isinstance(envelope, (bytes, bytearray)) and envelope:
        return bytes(envelope)
    raise SignedObjectError("unsigned", "no envelope")


def _verify_signature(spki: bytes, raw: bytes, signature: bytes) -> None:
    """ECDSA P-256 with SHA-256 over `raw`, raw r||s. Copied from
    `choirbus.approvals._verify_session_signature` (private there), with this module's rule words."""
    try:
        key = serialization.load_der_public_key(spki)
    except (ValueError, TypeError):
        raise SignedObjectError("key", "the pinned key is not SPKI") from None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise SignedObjectError("key", "the pinned key is not a P-256 key")
    if len(signature) != 64:
        raise SignedObjectError("signature", "not a raw r||s of 64 bytes")
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    try:
        key.verify(encode_dss_signature(r, s), raw, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise SignedObjectError("signature", "the signature does not verify") from None


# --- the checks ----------------------------------------------------------------------------------

def _want(signed: Signed, kind: str) -> None:
    if signed.kind != kind:
        raise SignedObjectError("kind", f"a {kind} is needed")


def _same(rule: str, got: Any, want: Any) -> None:
    if want is None or got != want:
        raise SignedObjectError(rule, f"not this host's {rule}")


def _under(cwd: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return cwd == root or cwd.startswith(root if root == "/" else root + "/")


def _bind_start(obj: Mapping[str, Any], ctx: SessionContext) -> None:
    _same("host", obj["host"], ctx.host)
    _same("session", obj["session"], ctx.session)
    root = ctx.templates.get(obj["template"])
    if root is None:
        raise SignedObjectError("template", "no template of this host")
    if not _under(obj["cwd"], root) or not _under(os.path.realpath(obj["cwd"]), os.path.realpath(root)):
        # Both the path as signed and the path the agent would really run in: a symlink under the
        # root must not lead out of it.
        raise SignedObjectError("cwd", "the directory is not under the template's root")


def prompt_digest(params: Mapping[str, Any]) -> str:
    """What a prompt's `digest` must be: SHA-256 hex of canonical(params without the signed envelope)."""
    return hashlib.sha256(canonical(unsigned_params(dict(params)))).hexdigest()


def _bind_prompt(obj: Mapping[str, Any], params: Mapping[str, Any], ctx: SessionContext) -> None:
    _same("host", obj["host"], ctx.host)
    _same("session", obj["session"], ctx.session)
    if ctx.start_nonce is None:
        raise SignedObjectError("no-start", "no signed start in this tunnel")
    _same("wrong-start", obj["start"], ctx.start_nonce)
    if obj["acp_session"] not in ctx.acp_sessions or params.get("sessionId") != obj["acp_session"]:
        raise SignedObjectError("acp-session", "not the agent's session of this tunnel")
    if not hmac.compare_digest(obj["digest"].encode(), prompt_digest(params).encode()):
        raise SignedObjectError("digest", "the digest is not that of this prompt")


def _check_times(obj: Mapping[str, Any], now: int) -> None:
    if obj["iat"] > now + SKEW_SEC:
        raise SignedObjectError("iat-future", "signed in the future")
    if obj["exp"] <= now:
        raise SignedObjectError("expired", "expired")
    if obj["exp"] <= obj["iat"] or obj["exp"] - obj["iat"] > LIFE:
        raise SignedObjectError("life", f"exp must be after iat, at most {LIFE} s")


def _pinned(obj: Mapping[str, Any], ctx: SessionContext) -> bytes:
    keys = ctx.signers.get(obj["signer"])
    if not keys:
        raise SignedObjectError("signer", "the signer is not pinned")
    spki = next((k for k in keys if hmac.compare_digest(key_id(k), obj["key"])), None)
    if spki is None:
        raise SignedObjectError("key", "the key is none of the signer's pinned keys")
    return spki


def _refused(ctx: SessionContext, kind: str, rule: str, info: Mapping[str, Any]) -> None:
    ctx.log({"kind": kind, "rule": rule, "session": ctx.session, "key": info.get("key"),
             "nonce": info.get("nonce")})


def _signed_part(signed: Signed, ctx: SessionContext, now: int) -> None:
    """Times, pinned key, signature: the same for both kinds."""
    _check_times(signed.obj, now)
    _verify_signature(_pinned(signed.obj, ctx), signed.raw, signed.signature)


def _check_start(envelope: Any, ctx: SessionContext, info: dict[str, Any]) -> dict[str, Any]:
    signed = parse_envelope(_envelope_bytes(envelope))
    obj = signed.obj
    info.update(key=obj["key"], nonce=obj["nonce"][:8])
    _want(signed, "acp-start")
    _bind_start(obj, ctx)
    now = int(ctx.clock())
    _signed_part(signed, ctx, now)
    ctx.nonces.spend(obj["nonce"], iat=obj["iat"], exp=obj["exp"], now=now, wait=False)
    return obj


def verify_start(envelope: bytes | str | None, ctx: SessionContext) -> dict[str, Any]:
    """The reply to a start's control request. On success the start opens a new epoch in `ctx` (its nonce,
    template and cwd; `seq` and the agent's sessions start over) and the reply names the nonces a crashed
    host left `unfinished`."""
    info: dict[str, Any] = {}
    try:
        obj = _check_start(envelope, ctx, info)
    except SignedObjectError as exc:
        _refused(ctx, "acp-start", exc.rule, info)
        return {"ok": False, "error": "refused", "rule": exc.rule}
    ctx.start_nonce, ctx.template, ctx.cwd = obj["nonce"], obj["template"], obj["cwd"]
    ctx.last_seq = 0
    ctx.acp_sessions.clear()
    return {"ok": True, "unfinished": ctx.nonces.unfinished(int(ctx.clock()))}


def _prompt_envelope(msg: Any) -> tuple[dict[str, Any], str]:
    params = msg.get("params") if isinstance(msg, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    envelope = meta.get(SIGNED_META) if isinstance(meta, dict) else None
    if not isinstance(envelope, str) or not envelope:
        raise SignedObjectError("unsigned", "no envelope in _meta")
    assert isinstance(params, dict)
    return params, envelope


def _check_prompt(msg: Any, ctx: SessionContext, info: dict[str, Any]) -> dict[str, Any]:
    params, envelope = _prompt_envelope(msg)
    signed = parse_envelope(_envelope_bytes(envelope))
    obj = signed.obj
    info.update(key=obj["key"], nonce=obj["nonce"][:8])
    _want(signed, "acp-prompt")
    _bind_prompt(obj, params, ctx)
    now = int(ctx.clock())
    _signed_part(signed, ctx, now)
    if obj["seq"] <= ctx.last_seq:
        raise SignedObjectError("seq", "not above the session's last")
    if id_key(msg.get("id")) is None:
        raise SignedObjectError("bad-id", "a prompt is a request with an id")
    ctx.nonces.spend(obj["nonce"], iat=obj["iat"], exp=obj["exp"], now=now, wait=True)
    return obj


def verify_prompt(msg: Any, ctx: SessionContext) -> Verdict:
    """Whether a `session/prompt` from the client counts. On success its nonce is spent (`open` until the
    agent's response to this id passes back through `Gate.rewrite`) and `seq` is the session's last."""
    info: dict[str, Any] = {}
    try:
        obj = _check_prompt(msg, ctx, info)
    except SignedObjectError as exc:
        _refused(ctx, "acp-prompt", exc.rule, info)
        code = UNFINISHED if exc.rule == "nonce-unfinished" else REFUSED
        msg_id = msg.get("id") if isinstance(msg, dict) else None
        return Verdict(False, exc.rule, error_reply(msg_id, code, "refused", exc.rule))
    ctx.last_seq = obj["seq"]
    key = id_key(msg["id"])
    assert key is not None
    ctx.prompt_nonces[key] = obj["nonce"]
    return PASS


# --- the signer file -----------------------------------------------------------------------------

class SignerFileError(ValueError):
    pass


def _p256(spki: bytes) -> None:
    try:
        key = serialization.load_der_public_key(spki)
    except (ValueError, TypeError):
        raise SignerFileError("a key is not SPKI") from None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise SignerFileError("a key is not a P-256 key")


def _read_signer_file(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise SignerFileError(f"not readable ({exc.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SignerFileError("not a regular file")
        if st.st_mode & 0o022:
            raise SignerFileError("writable by group or world")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as fh:
            return fh.read(SIGNER_FILE_MAX + 1)
    finally:
        os.close(fd)


def load_signers(path: Path | str) -> dict[str, tuple[bytes, ...]]:
    """The pins of `--signer-file`: lines `<anchor> <b64u SPKI>` (P-256), blank lines and `#` comments
    allowed. Refused: a link, a file writable by group or world, a malformed line, no key at all. The host
    never writes it."""
    text = _read_signer_file(Path(path))
    if len(text) > SIGNER_FILE_MAX:
        raise SignerFileError("too long")
    out: dict[str, list[bytes]] = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split()
        try:
            if len(parts) != 2:
                raise SignerFileError("a line is <anchor> <b64u SPKI>")
            _str(128)(parts[0])
            spki = unb64u(parts[1])
        except SignedObjectError as exc:
            raise SignerFileError(f"line {n}: {exc.rule}") from None
        _p256(spki)
        out.setdefault(parts[0], []).append(spki)
    if not out:
        raise SignerFileError("no key")
    return {anchor: tuple(keys) for anchor, keys in out.items()}
