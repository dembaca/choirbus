"""The signing side of `signed`: a P-256 test key that signs `acp-start` and `acp-prompt` (#1473).

It stands in for both the owner's passkey gesture at a start and the session key at a prompt (see
`signed`). The private key lives in a file of its own (PKCS#8 PEM, 0600, never overwritten); its pin
is one line `<anchor> <b64u SPKI>` of the host's `--signer-file`. No key is ever kept in the repo:
`python -m acpx.client keygen` makes one where its user says, and the tests make theirs at runtime.
"""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path
from typing import Any

from choirbus.approvals import key_id
from choirbus.signedobj import b64u, canonical
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from .methods import SIGNED_META
from .signed import prompt_digest

#: how long a signed word counts, well inside `signed.LIFE`
WORD_LIFE = 300


class KeyFileError(ValueError):
    pass


def _private_open(path: Path) -> int:
    """A new file only for its owner: never an existing one, never through a link."""
    try:
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise KeyFileError(f"{path} exists already; a key file is never overwritten") from None


class Signer:
    def __init__(self, anchor: str = "owner", priv: ec.EllipticCurvePrivateKey | None = None) -> None:
        self.anchor = anchor
        self.priv = priv or ec.generate_private_key(ec.SECP256R1())
        self.spki = self.priv.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.kid = key_id(self.spki)

    # -- files ---------------------------------------------------------------------------------

    def pin_line(self) -> str:
        return f"{self.anchor} {b64u(self.spki)}\n"

    def save(self, path: Path) -> None:
        pem = self.priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())
        fd = _private_open(path)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem)

    @classmethod
    def load(cls, path: Path, anchor: str = "owner") -> Signer:
        """The key of `path`; refused when anyone but its owner may read or write it."""
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            if stat.S_IMODE(os.fstat(fh.fileno()).st_mode) & 0o077:
                raise KeyFileError(f"{path}: readable or writable by others than its owner")
            priv = serialization.load_pem_private_key(fh.read(), password=None)
        if not isinstance(priv, ec.EllipticCurvePrivateKey) or not isinstance(priv.curve, ec.SECP256R1):
            raise KeyFileError(f"{path}: not a P-256 key")
        return cls(anchor, priv)

    # -- signed words --------------------------------------------------------------------------

    def envelope(self, obj: dict[str, Any]) -> str:
        """ADR-022's envelope of `obj`, signed raw r||s, as `signed.parse_envelope` reads it."""
        raw = canonical(obj)
        r, s = decode_dss_signature(self.priv.sign(raw, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return str(canonical({"v": 1, "kind": "envelope", "object": b64u(raw),
                              "proofs": {"signature": b64u(sig)}}).decode())

    def common(self, host: str, session: str, nonce: str | None = None,
               now: int | None = None) -> dict[str, Any]:
        now = int(time.time()) if now is None else now
        return {"v": 1, "host": host, "session": session, "signer": self.anchor, "key": self.kid,
                "iat": now, "exp": now + WORD_LIFE, "nonce": nonce or b64u(os.urandom(16))}

    def start(self, host: str, session: str, template: str, cwd: str,
              nonce: str | None = None) -> tuple[str, str]:
        """(envelope, its nonce) of a start of `template` in `cwd`."""
        obj = {**self.common(host, session, nonce), "kind": "acp-start", "template": template,
               "use": "prompt", "cwd": cwd}
        return self.envelope(obj), str(obj["nonce"])

    def prompt(self, params: dict[str, Any], host: str, session: str, start: str, seq: int,
               nonce: str | None = None) -> dict[str, Any]:
        """`params` with the signed acp-prompt in `_meta`, bound to the start `start`."""
        obj = {**self.common(host, session, nonce), "kind": "acp-prompt", "start": start, "seq": seq,
               "acp_session": params["sessionId"], "digest": prompt_digest(params)}
        return {**params, "_meta": {SIGNED_META: self.envelope(obj)}}
