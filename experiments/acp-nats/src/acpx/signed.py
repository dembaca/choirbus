"""Signed start and prompt (#1473) — stub until 3syn's module lands.

Same interface as 3syn's `signed.py`: `SessionContext`, `verify_start(envelope, ctx) -> dict`
(the start's reply; on success a new epoch in `ctx`), `verify_prompt(msg, ctx) -> Verdict`
(on success the nonce is spent `open` and remembered for the prompt's id), `prompt_digest`,
`load_signers(path)`. The envelope is ADR-022's form, `{"v":1,"kind":"envelope","object":<b64u>,
"proofs":{"signature":<b64u>}}`; a prompt's travels in `params._meta["choirbus/signed"]`.
The stub checks kind, bindings, digest, seq and the nonce in 3syn's order, but no schema, no
times, no canonical form and NO SIGNATURE.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from choirbus.signedobj import SignedObjectError, canonical, unb64u

from .methods import PASS, REFUSED, SIGNED_META, UNFINISHED, Verdict, error_reply, id_key, unsigned_params
from .nonces import NonceStore

SESSION_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


@dataclass
class SessionContext:
    host: str
    session: str
    templates: Mapping[str, str]          # template -> root directory
    signers: Mapping[str, tuple[bytes, ...]]
    nonces: NonceStore
    clock: Callable[[], float] = time.time
    log: Callable[[dict[str, Any]], None] = lambda record: None
    start_nonce: str | None = None
    template: str | None = None
    cwd: str | None = None
    last_seq: int = 0
    acp_sessions: set[str] = field(default_factory=set)
    prompt_nonces: dict[str, str] = field(default_factory=dict)  # prompt id -> its nonce


def prompt_digest(params: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(unsigned_params(dict(params)))).hexdigest()


def _object(envelope: Any, kind: str) -> dict[str, Any]:  # stub until 3syn's module lands
    try:
        obj = json.loads(unb64u(json.loads(envelope)["object"]))
    except (TypeError, ValueError, KeyError, SignedObjectError):
        raise SignedObjectError("unsigned", "no envelope") from None
    if not isinstance(obj, dict) or obj.get("kind") != kind:
        raise SignedObjectError("kind", f"a {kind} is needed")
    return obj


def _same(rule: str, got: Any, want: Any) -> None:
    if want is None or got != want:
        raise SignedObjectError(rule, f"not this host's {rule}")


def _under(cwd: Any, root: str | None) -> bool:
    if not isinstance(cwd, str) or root is None:
        return False
    real, base = os.path.realpath(cwd), os.path.realpath(root)
    return real == base or real.startswith(base.rstrip("/") + "/")


def verify_start(envelope: Any, ctx: SessionContext) -> dict[str, Any]:  # stub until 3syn's module lands
    try:
        obj = _object(envelope, "acp-start")
        _same("host", obj.get("host"), ctx.host)
        _same("session", obj.get("session"), ctx.session)
        if obj.get("template") not in ctx.templates:
            raise SignedObjectError("template", "no template of this host")
        if not _under(obj.get("cwd"), ctx.templates[obj["template"]]):
            raise SignedObjectError("cwd", "the directory is not under the template's root")
        if obj.get("signer") not in ctx.signers:
            raise SignedObjectError("signer", "the signer is not pinned")
        now = int(ctx.clock())
        ctx.nonces.spend(obj["nonce"], iat=obj["iat"], exp=obj["exp"], now=now, wait=False)
    except SignedObjectError as exc:
        return {"ok": False, "error": "refused", "rule": exc.rule}
    ctx.start_nonce, ctx.template, ctx.cwd = obj["nonce"], obj["template"], obj["cwd"]
    ctx.last_seq = 0
    ctx.acp_sessions.clear()
    return {"ok": True, "unfinished": ctx.nonces.unfinished(now)}


def _check_prompt(msg: dict[str, Any], ctx: SessionContext) -> dict[str, Any]:
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    obj = _object(meta.get(SIGNED_META), "acp-prompt")
    _same("host", obj.get("host"), ctx.host)
    _same("session", obj.get("session"), ctx.session)
    if ctx.start_nonce is None:
        raise SignedObjectError("no-start", "no signed start in this tunnel")
    _same("wrong-start", obj.get("start"), ctx.start_nonce)
    if obj.get("acp_session") not in ctx.acp_sessions or params.get("sessionId") != obj.get("acp_session"):
        raise SignedObjectError("acp-session", "not the agent's session of this tunnel")
    if obj.get("digest") != prompt_digest(params):
        raise SignedObjectError("digest", "the digest is not that of this prompt")
    if not isinstance(obj.get("seq"), int) or obj["seq"] <= ctx.last_seq:
        raise SignedObjectError("seq", "not above the session's last")
    if id_key(msg.get("id")) is None:
        raise SignedObjectError("bad-id", "a prompt is a request with an id")
    ctx.nonces.spend(obj["nonce"], iat=obj["iat"], exp=obj["exp"], now=int(ctx.clock()), wait=True)
    return obj


def verify_prompt(msg: Any, ctx: SessionContext) -> Verdict:  # stub until 3syn's module lands
    try:
        obj = _check_prompt(msg, ctx)
    except SignedObjectError as exc:
        code = UNFINISHED if exc.rule == "nonce-unfinished" else REFUSED
        return Verdict(False, exc.rule, error_reply(msg.get("id"), code, "refused", exc.rule))
    ctx.last_seq = obj["seq"]
    ctx.prompt_nonces[str(id_key(msg["id"]))] = obj["nonce"]
    return PASS


def load_signers(path: Path | str) -> dict[str, tuple[bytes, ...]]:  # stub until 3syn's module lands
    """Lines `<anchor> <b64u SPKI>`; the stub checks neither the file's mode nor the keys."""
    out: dict[str, list[bytes]] = {}
    for line in Path(path).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            anchor, spki = line.split()
            out.setdefault(anchor, []).append(unb64u(spki))
    return {anchor: tuple(keys) for anchor, keys in out.items()}
