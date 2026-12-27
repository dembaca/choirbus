"""The tests' signer and context: a P-256 key made at runtime, never a key file in the repo."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from acpx.nonces import NonceStore
from acpx.signed import SessionContext, prompt_digest, verify_start
from choirbus.approvals import key_id
from choirbus.signedobj import b64u, canonical
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

HOST = "lab-host"
SESSION = "sess-0001abcd"
ROOT = "/work/repo"
CWD = ROOT + "/sub"
ACP_SESSION = "acp-1"
NOW = 1_800_000_000
TEXT = "the secret prompt text"


class Signer:
    def __init__(self, anchor: str = "owner") -> None:
        self.anchor = anchor
        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.spki = self.priv.public_key().public_bytes(serialization.Encoding.DER,
                                                        serialization.PublicFormat.SubjectPublicKeyInfo)
        self.kid = key_id(self.spki)

    def sign(self, raw: bytes) -> bytes:
        r, s = decode_dss_signature(self.priv.sign(raw, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    def envelope(self, obj: dict[str, Any], *, raw: bytes | None = None, signature: bytes | None = None) -> str:
        raw = canonical(obj) if raw is None else raw
        sig = self.sign(raw) if signature is None else signature
        return canonical({"v": 1, "kind": "envelope", "object": b64u(raw),
                          "proofs": {"signature": b64u(sig)}}).decode()


def nonce() -> str:
    return b64u(os.urandom(16))


class Clock:
    def __init__(self, now: int = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_ctx(state: Path, signer: Signer, *, clock: Clock | None = None, boot: int = NOW - 10_000,
             logs: list[dict[str, Any]] | None = None) -> SessionContext:
    return SessionContext(HOST, SESSION, {"code": ROOT}, {signer.anchor: (signer.spki,)},
                          NonceStore(state, boot=boot), clock=clock or Clock(),
                          log=(logs.append if logs is not None else (lambda r: None)))


def start_obj(who: Signer, **kw: Any) -> dict[str, Any]:
    obj = {"v": 1, "kind": "acp-start", "host": HOST, "session": SESSION, "template": "code", "use": "prompt",
           "cwd": CWD, "signer": who.anchor, "key": who.kid, "iat": NOW, "exp": NOW + 300, "nonce": nonce()}
    obj.update(kw)
    return obj


def prompt_params() -> dict[str, Any]:
    return {"sessionId": ACP_SESSION, "prompt": [{"type": "text", "text": TEXT}]}


def prompt_obj(who: Signer, start: str | None, params: dict[str, Any], **kw: Any) -> dict[str, Any]:
    obj = {"v": 1, "kind": "acp-prompt", "host": HOST, "session": SESSION, "acp_session": ACP_SESSION,
           "start": start, "seq": 1, "digest": prompt_digest(params), "signer": who.anchor, "key": who.kid,
           "iat": NOW, "exp": NOW + 300, "nonce": nonce()}
    obj.update(kw)
    return obj


def prompt_msg(envelope: str, params: dict[str, Any], msg_id: Any = 1) -> dict[str, Any]:
    params = dict(params)
    params["_meta"] = {**params.get("_meta", {}), "choirbus/signed": envelope}
    return {"jsonrpc": "2.0", "id": msg_id, "method": "session/prompt", "params": params}


def signed_prompt(who: Signer, ctx: SessionContext, msg_id: Any = 1,
                  **kw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """(frame, object) of a valid prompt under `ctx`'s current start."""
    params = prompt_params()
    obj = prompt_obj(who, ctx.start_nonce, params, **kw)
    return prompt_msg(who.envelope(obj), params, msg_id), obj


def started(ctx: SessionContext, signer: Signer) -> dict[str, Any]:
    """A signed start passed in `ctx`, and the agent's session known (as its answer to session/new makes it)."""
    reply = verify_start(signer.envelope(start_obj(signer)), ctx)
    assert reply["ok"], reply
    ctx.acp_sessions.add(ACP_SESSION)
    return reply

